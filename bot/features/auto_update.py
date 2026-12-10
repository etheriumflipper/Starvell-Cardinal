"""
Сервис автообновления Starvell Cardinal
"""
from __future__ import annotations

import logging
import asyncio
import aiohttp
import re
from pathlib import Path
from typing import Optional, Tuple
from datetime import datetime, timedelta

# На случай импорта вне main.py (тесты / ручной вызов)
from bot.core import py38_compat  # noqa: F401

from version import VERSION, VERSION_URL, REPOSITORY_URL
from bot.core.config import BotConfig

logger = logging.getLogger("AutoUpdate")

PROTECTED_DIRS = ("configs", "storage", "plugins", "logs", "docs")
GIT_BRANCH = "main"


class AutoUpdateService:
    """
    Сервис автоматического обновления бота
    Проверяет версию в источнике обновлений и уведомляет о доступных обновлениях
    """
    
    def __init__(self, notifier=None):
        self.notifier = notifier
        self.current_version = VERSION
        self.latest_version: Optional[str] = None
        self.update_available = False
        self._running = False
        self._check_interval = 900  # Проверять каждые 15 минут (900 секунд)
        self._last_check: Optional[datetime] = None
        self._notification_sent = False  # Флаг отправки уведомления
        
    async def start(self):
        """Запустить сервис автообновления"""
        self._running = True
        
        # Первая проверка при старте
        logger.debug("Проверка обновлений при запуске...")
        update_available = await self.check_for_updates()
        
        if update_available:
            # Если включено автообновление - устанавливаем сразу
            if BotConfig.AUTO_UPDATE_INSTALL():
                logger.info("🔄 Обнаружено обновление! Запускаю автоматическую установку...")
                
                # Уведомляем админов перед обновлением
                if self.notifier:
                    await self.notifier.notify_all_admins(
                        "update",
                        "🔄 <b>Обнаружено обновление при запуске!</b>\n"
                        f"Версия: {self.current_version} → {self.latest_version}\n\n"
                        "⏳ Начинается автоматическое обновление...",
                        force=True
                    )
                
                # Небольшая задержка для отправки уведомлений
                await asyncio.sleep(2)
                
                # Выполняем обновление
                result = await self.perform_update()
                
                if result["success"]:
                    logger.info("✅ Автообновление при запуске выполнено успешно! Перезапуск...")
                    
                    # Перезапускаем бот
                    import os
                    import sys
                    os.execv(sys.executable, [sys.executable] + sys.argv)
                else:
                    logger.error(f"❌ Ошибка автообновления при запуске: {result['message']}")
                    
                    if self.notifier:
                        await self.notifier.notify_all_admins(
                            "update",
                            f"❌ <b>Ошибка автообновления</b>\n\n{result['message']}",
                            force=True
                        )
            else:
                # Отправляем уведомление один раз
                if self.notifier and not self._notification_sent:
                    await self.notifier.notify_update_available(
                        self.current_version,
                        self.latest_version
                    )
                    self._notification_sent = True
                    logger.info("📨 Отправлено уведомление об обновлении")
        
        # Запускаем фоновую проверку обновлений (всегда активна)
        asyncio.create_task(self._update_check_loop())
        logger.debug("Сервис автообновления запущен (проверка каждые 15 минут)")
    
    async def stop(self):
        """Остановить сервис"""
        self._running = False
        logger.info("⏹️ Сервис автообновления остановлен")
    
    async def _update_check_loop(self):
        """Фоновая проверка обновлений"""
        while self._running:
            try:
                await asyncio.sleep(self._check_interval)
                
                update_available = await self.check_for_updates(notify=False, silent=True)
                
                # Если включено автоматическое обновление
                if update_available and BotConfig.AUTO_UPDATE_INSTALL():
                    logger.info("🔄 Запускаю автоматическое обновление...")
                    
                    # Уведомляем админов перед обновлением
                    if self.notifier:
                        await self.notifier.notify_all_admins(
                            "update",
                            "🔄 <b>Начинается автоматическое обновление...</b>\n"
                            f"Версия: {self.current_version} → {self.latest_version}\n\n"
                            "⏳ Бот будет перезапущен через несколько секунд",
                            force=True
                        )
                    
                    # Выполняем обновление
                    result = await self.perform_update()
                    
                    if result["success"]:
                        logger.info("✅ Автообновление выполнено успешно! Перезапуск...")
                        
                        # Небольшая задержка для отправки уведомлений
                        await asyncio.sleep(2)
                        
                        # Перезапускаем бот
                        import os
                        import sys
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                    else:
                        logger.error(f"❌ Ошибка автообновления: {result['message']}")
                        
                        if self.notifier:
                            await self.notifier.notify_all_admins(
                                "update",
                                f"❌ <b>Ошибка автообновления</b>\n\n{result['message']}",
                                force=True
                            )
                elif update_available and not self._notification_sent:
                    # Отправляем уведомление только один раз
                    if self.notifier:
                        await self.notifier.notify_update_available(
                            self.current_version,
                            self.latest_version
                        )
                        self._notification_sent = True
                        logger.info("📨 Отправлено уведомление об обновлении")
                
            except Exception as e:
                logger.error(f"Ошибка в цикле проверки обновлений: {e}", exc_info=True)
    
    async def check_for_updates(self, notify: bool = False, silent: bool = False) -> bool:
        """
        Проверить наличие обновлений
        
        Args:
            notify: Отправить уведомление если обновление доступно
            silent: Не логировать процесс проверки (для фоновых проверок)
            
        Returns:
            True если обновление доступно
        """
        try:
            if not VERSION_URL:
                if not silent:
                    logger.info("Источник обновлений не настроен; проверка обновлений пропущена")
                return False

            if not silent:
                logger.info(f"🔍 Проверка обновлений... Текущая версия: {self.current_version}")
            
            async with aiohttp.ClientSession() as session:
                async with session.get(VERSION_URL, timeout=10) as response:
                    if response.status != 200:
                        if not silent:
                            logger.warning(f"Не удалось проверить обновления: HTTP {response.status}")
                        return False
                    
                    content = await response.text()
                    
                    # Парсим версию из файла
                    version_match = re.search(r'VERSION\s*=\s*["\']([^"\']+)["\']', content)
                    
                    if not version_match:
                        if not silent:
                            logger.warning("Не удалось распарсить версию из источника обновлений")
                        return False
                    
                    self.latest_version = version_match.group(1)
                    self._last_check = datetime.now()
                    
                    # Сравниваем версии
                    self.update_available = self._compare_versions(
                        self.current_version,
                        self.latest_version
                    )
                    
                    if self.update_available:
                        if not silent:
                            logger.info(
                                f"✨ Доступно обновление! "
                                f"{self.current_version} → {self.latest_version}"
                            )
                        
                        if notify and self.notifier:
                            await self.notifier.notify_update_available(
                                self.current_version,
                                self.latest_version
                            )
                    else:
                        if not silent:
                            logger.info(f"✅ Установлена последняя версия: {self.current_version}")
                    
                    return self.update_available
                    
        except asyncio.TimeoutError:
            if not silent:
                logger.warning("⏱️ Таймаут при проверке обновлений")
            return False
        except Exception as e:
            if not silent:
                logger.error(f"❌ Ошибка проверки обновлений: {e}", exc_info=True)
            return False
    
    def _compare_versions(self, current: str, latest: str) -> bool:
        """
        Сравнить версии (формат: major.minor.patch)
        
        Returns:
            True если latest > current
        """
        try:
            def parse_version(v: str) -> Tuple[int, int, int]:
                parts = v.split('.')
                major = int(parts[0]) if len(parts) > 0 else 0
                minor = int(parts[1]) if len(parts) > 1 else 0
                patch = int(parts[2]) if len(parts) > 2 else 0
                return (major, minor, patch)
            
            current_tuple = parse_version(current)
            latest_tuple = parse_version(latest)
            
            return latest_tuple > current_tuple
            
        except Exception as e:
            logger.error(f"Ошибка сравнения версий: {e}")
            return False
    
    def _repair_git_repository_sync(self, repo_dir: Path) -> tuple[bool, str]:
        """
        Починить установку без .git (zip / rsync install.sh).
        Сохраняет configs, storage, plugins, logs, docs.
        """
        import shutil
        import subprocess

        if (repo_dir / ".git").exists():
            return True, ""

        logger.info("🔧 .git не найден — автоматическая починка репозитория...")

        backup_dir = repo_dir.parent / ".starvell_git_repair_backup"
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        backup_dir.mkdir()

        repo_str = str(repo_dir).replace("\\", "/")

        def raw_git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", "-c", f"safe.directory={repo_str}", *args],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        try:
            for folder in PROTECTED_DIRS:
                src = repo_dir / folder
                if src.exists():
                    shutil.move(str(src), str(backup_dir / folder))
                    logger.info(f"💾 Сохранён {folder}/")

            init = raw_git("init", "-b", GIT_BRANCH)
            if init.returncode != 0:
                return False, init.stderr.strip() or "git init failed"

            remote = raw_git("remote", "get-url", "origin")
            if remote.returncode != 0:
                add = raw_git("remote", "add", "origin", REPOSITORY_URL)
            else:
                add = raw_git("remote", "set-url", "origin", REPOSITORY_URL)
            if add.returncode != 0:
                return False, add.stderr.strip() or "git remote failed"

            fetch = raw_git("fetch", "origin", GIT_BRANCH, "--depth", "1", timeout=180)
            if fetch.returncode != 0:
                return False, fetch.stderr.strip() or "git fetch failed"

            reset = raw_git("reset", "--hard", f"origin/{GIT_BRANCH}")
            if reset.returncode != 0:
                return False, reset.stderr.strip() or "git reset failed"

            for folder in PROTECTED_DIRS:
                src = backup_dir / folder
                dst = repo_dir / folder
                if src.exists():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.move(str(src), str(dst))
                    logger.info(f"📦 Восстановлен {folder}/")

            logger.info("✅ Git-репозиторий восстановлен автоматически")
            return True, ""
        except Exception as e:
            logger.error(f"Ошибка починки git: {e}", exc_info=True)
            return False, str(e)
        finally:
            for folder in PROTECTED_DIRS:
                src = backup_dir / folder
                dst = repo_dir / folder
                if src.exists() and not dst.exists():
                    try:
                        shutil.move(str(src), str(dst))
                        logger.warning(f"♻️ Восстановлен {folder}/ после сбоя починки git")
                    except Exception:
                        pass
            try:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir)
            except Exception:
                pass

    def _ensure_git_remote_sync(self, repo_dir: Path) -> None:
        """Добавить origin, если .git есть, но remote не настроен."""
        import subprocess

        if not (repo_dir / ".git").exists():
            return

        repo_str = str(repo_dir).replace("\\", "/")
        check = subprocess.run(
            ["git", "-c", f"safe.directory={repo_str}", "remote", "get-url", "origin"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if check.returncode != 0:
            subprocess.run(
                ["git", "-c", f"safe.directory={repo_str}", "remote", "add", "origin", REPOSITORY_URL],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                timeout=10,
            )

    async def perform_update(self) -> dict:
        """Preflight the new revision and local edits before updating the live tree."""
        import subprocess
        import sys
        import tempfile

        repo = Path.cwd().resolve()
        base = ["git", "-c", f"safe.directory={repo}", "-C", str(repo)]
        def run(*args, timeout=120):
            return subprocess.run(base + list(args), capture_output=True, text=True, timeout=timeout)
        def result(message, detail=""):
            return {"success": False, "message": message, "output": detail}
        stash = None
        original = None
        updated = False
        try:
            if not (repo / ".git").exists():
                return result("❌ Нет Git-репозитория; требуется восстановление вручную")
            branch = run("symbolic-ref", "--quiet", "--short", "HEAD")
            if branch.returncode or branch.stdout.strip() != GIT_BRANCH:
                return result("❌ Обновление доступно только на ветке main", branch.stderr)
            fetched = run("fetch", "origin", GIT_BRANCH)
            if fetched.returncode:
                return result("❌ Не удалось получить обновление", fetched.stderr)
            target = run("rev-parse", "FETCH_HEAD")
            head = run("rev-parse", "HEAD")
            if target.returncode or head.returncode:
                return result("❌ Не удалось определить версию обновления", target.stderr + head.stderr)
            commit, original = target.stdout.strip(), head.stdout.strip()
            if commit == original:
                return {"success": True, "message": "✅ Уже установлена последняя версия", "output": commit}
            if run("merge-base", "--is-ancestor", original, commit).returncode:
                return result("❌ Локальная ветка разошлась с GitHub; требуется ручное объединение")
            changed = run("diff", "--name-only", original, commit, "--", *PROTECTED_DIRS)
            if changed.returncode or changed.stdout.strip():
                return result("❌ Обновление затрагивает защищённые файлы; требуется ручная проверка", changed.stdout + changed.stderr)
            status = run("status", "--porcelain", "--untracked-files=no")
            if status.returncode:
                return result("❌ Не удалось проверить локальные изменения", status.stderr)
            if status.stdout.strip():
                saved = run("stash", "push", "-m", "Starvell update: local changes")
                if saved.returncode or "No local changes to save" in saved.stdout:
                    return result("❌ Не удалось сохранить локальные изменения", saved.stdout + saved.stderr)
                stash = "refs/stash"
                stash_result = run("rev-parse", "--verify", "refs/stash")
                if stash_result.returncode:
                    return result("❌ Не удалось найти сохранённые изменения", stash_result.stderr)
                stash = stash_result.stdout.strip()

            # The stash is shared across worktrees; a conflicting merge never touches live files.
            with tempfile.TemporaryDirectory(prefix="starvell-update-") as temp:
                checkout = str(Path(temp) / "checkout")
                added = run("worktree", "add", "--detach", checkout, commit)
                if added.returncode:
                    return result("❌ Не удалось подготовить проверку обновления", added.stderr)
                try:
                    if stash:
                        applied = subprocess.run(["git", "-C", checkout, "stash", "apply", "--index", stash], capture_output=True, text=True, timeout=120)
                        if applied.returncode:
                            return result("❌ Локальные изменения конфликтуют с обновлением; они сохранены", applied.stdout + applied.stderr)
                    check = subprocess.run([sys.executable, "-m", "compileall", "-q", "api", "bot", "main.py", "version.py"], cwd=checkout, capture_output=True, text=True, timeout=120)
                    if check.returncode:
                        return result("❌ Проверка обновления не пройдена", check.stdout + check.stderr)
                finally:
                    run("worktree", "remove", "--force", checkout)
            merged = run("merge", "--ff-only", commit)
            if merged.returncode:
                return result("❌ Обновление не применено", merged.stdout + merged.stderr)
            updated = True
            if stash:
                applied = run("stash", "apply", "--index", stash)
                if applied.returncode:
                    # A concurrent change can invalidate preflight. Roll back to the original tree.
                    rollback = run("reset", "--hard", original)
                    restored = run("stash", "apply", "--index", stash) if rollback.returncode == 0 else rollback
                    if restored.returncode == 0:
                        stash = None
                    return result("❌ Обновление отменено; проверьте сохранённые изменения", applied.stdout + applied.stderr + restored.stderr)
                stash = None  # Keep the stash as a recovery backup.
            self.update_available = False
            self._notification_sent = False
            return {"success": True, "message": "✅ Обновление установлено; локальные изменения сохранены", "output": merged.stdout + merged.stderr}
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.exception("Ошибка обновления")
            if stash and updated:
                try:
                    rollback = run("reset", "--hard", original)
                    updated = rollback.returncode != 0
                except (OSError, subprocess.TimeoutExpired):
                    logger.exception("Откат обновления не удался; резервная копия находится в Git stash")
            return result("❌ Ошибка при обновлении; локальные изменения сохранены в Git stash", str(exc))
        finally:
            if stash and not updated:
                try:
                    restored = run("stash", "apply", "--index", stash)
                    if restored.returncode:
                        logger.error("Не удалось восстановить локальные изменения; они сохранены в Git stash %s", stash)
                except (OSError, subprocess.TimeoutExpired):
                    logger.exception("Не удалось восстановить локальные изменения; они сохранены в Git stash %s", stash)

    def get_status(self) -> dict:
        """
        Получить статус обновлений
        
        Returns:
            dict с информацией о версии и обновлениях
        """
        return {
            "current_version": self.current_version,
            "latest_version": self.latest_version,
            "update_available": self.update_available,
            "auto_update_enabled": BotConfig.AUTO_UPDATE_ENABLED(),
            "last_check": self._last_check.isoformat() if self._last_check else None
        }
    
    def reset_notification_flag(self):
        """Сбросить флаг отправки уведомления (например, после обновления)"""
        self._notification_sent = False
        logger.info("🔔 Флаг уведомления сброшен")
