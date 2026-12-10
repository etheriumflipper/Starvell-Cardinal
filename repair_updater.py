#!/usr/bin/env python3
"""One-time updater repair for an installation that cannot update itself."""
from pathlib import Path
from datetime import datetime
import os
import shutil
import subprocess
import sys
import tempfile


def main():
    root = Path.cwd()
    target = root / 'bot' / 'features' / 'auto_update.py'
    if not (root / 'main.py').is_file() or not (root / '.git').exists() or not target.is_file():
        raise RuntimeError('Запустите из папки Starvell Cardinal с Git-репозиторием.')
    def git(*args):
        p = subprocess.run(['git', '-c', 'safe.directory=' + str(root.resolve()), *args], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        if p.returncode:
            raise RuntimeError(p.stderr.decode('utf-8', 'replace')[:1000])
        return p.stdout
    git('fetch', 'origin', 'main')
    data = git('show', 'FETCH_HEAD:bot/features/auto_update.py')
    compile(data, str(target), 'exec')
    backups = root / 'backups' / 'updater-repair'
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / ('auto_update-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.py')
    shutil.copy2(str(target), str(backup))
    fd, temp = tempfile.mkstemp(prefix='.auto-update-', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        shutil.copymode(str(target), temp)
        os.replace(temp, str(target))
    finally:
        if os.path.exists(temp): os.unlink(temp)
    print('Обновлятор исправлен. Прежний файл сохранён:', backup)
    print('Перезапустите бота и нажмите «Обновить сейчас».')

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Ошибка восстановления:', exc, file=sys.stderr)
        sys.exit(1)
