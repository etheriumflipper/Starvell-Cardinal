"""Durable, conservative delivery of configured product-file entries."""
import asyncio
import hashlib
import logging
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from contextlib import contextmanager

from bot.core.config import BotConfig

log = logging.getLogger('AutoDeliveryOrders')

class OrderDelivery:
    def __init__(self, delivery, starvell, notifier=None):
        self.delivery, self.starvell, self.notifier = delivery, starvell, notifier
        self.lock = asyncio.Lock()
        self._reported_uncertain = False
        self.db_path = Path(BotConfig.STORAGE_DIR()) / 'delivery-ledger.sqlite3'

    @contextmanager
    def _db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.db_path), timeout=10)
        os.chmod(str(self.db_path), 0o600)
        db.execute('CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, state TEXT NOT NULL, file TEXT NOT NULL, before_hash TEXT NOT NULL, after_hash TEXT NOT NULL, remaining BLOB NOT NULL, message TEXT NOT NULL, chat TEXT NOT NULL)')
        db.commit()
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _hash(data):
        return hashlib.sha256(data).hexdigest()

    def _file(self, name):
        if not name or Path(name).name != name or name in ('.', '..'):
            raise ValueError('invalid product filename')
        root = self.delivery.products_dir.resolve()
        path = (root / name).resolve()
        if path.parent != root:
            raise ValueError('invalid product path')
        return path

    @staticmethod
    def _replace(path, data):
        fd, tmp = tempfile.mkstemp(prefix='.delivery-', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(data); out.flush(); os.fsync(out.fileno())
            os.replace(tmp, str(path))
        finally:
            if os.path.exists(tmp): os.unlink(tmp)

    def _recover(self, db, row):
        oid, state, filename, before, after, remaining, message, chat = row
        if state != 'preparing': return state
        path = self._file(filename)
        current = path.read_bytes()
        if self._hash(current) == before:
            self._replace(path, remaining)
        elif self._hash(current) != after:
            db.execute("UPDATE deliveries SET state='manual_stock' WHERE id=?", (oid,)); db.commit()
            raise RuntimeError('stock changed during recovery; manual review required')
        db.execute("UPDATE deliveries SET state='reserved' WHERE id=?", (oid,)); db.commit()
        return 'reserved'

    async def _alert(self, oid, message):
        log.error('Заказ %s: %s', oid, message)
        if self.notifier:
            try:
                await self.notifier.notify_all_admins('error', '⚠️ Автовыдача: заказ ' + str(oid) + ': ' + message, force=True)
            except Exception: log.exception('Не удалось уведомить администратора')

    async def scan(self):
        if not BotConfig.AUTO_DELIVERY_ENABLED() or self.lock.locked(): return
        async with self.lock:
            if not self._reported_uncertain:
                with self._db() as db:
                    unresolved = db.execute("SELECT id,state FROM deliveries WHERE state IN ('sending','uncertain','manual_stock')").fetchall()
                for oid, state in unresolved:
                    await self._alert(oid, 'состояние ' + state + ': нужна ручная проверка, повтор заблокирован')
                self._reported_uncertain = True
            lots = [x for x in await self.delivery.get_lots() if x.get('enabled') and x.get('products_file') and x.get('created_at')]
            if not lots: return
            try:
                orders = await self.starvell.api.get_all_orders(enrich=False, recent_only=False)
                for order in orders:
                    if order.get('status') != 'CREATED': continue
                    details = order.get('offerDetails') or {}
                    title = ((details.get('descriptions') or {}).get('rus') or {}).get('briefDescription') or (details.get('description') or {}).get('briefDescription')
                    matches = [lot for lot in lots if lot.get('name') == title]
                    if len(matches) != 1: continue
                    # The separate Anymodel plugin owns those products.
                    if 'anymodel' in str(title).lower(): continue
                    try: await self.process(order, matches[0])
                    except Exception as exc: await self._alert(str(order.get('id')), type(exc).__name__ + ': требуется проверка заказа')
            except Exception: log.exception('Ошибка проверки автовыдачи')

    async def _send_once(self, chat, message):
        from api.rate_limiter import throttle
        api = self.starvell.api
        session = api.session
        if session._session is None:
            await session.start()
        if BotConfig.USE_WATERMARK() and BotConfig.WATERMARK():
            message = str(BotConfig.WATERMARK()) + "\n\n" + message
        headers = session._get_headers(api.config.BASE_URL + '/chat/' + chat, {'content-type': 'application/json'})
        await throttle()
        async with session._session.request('POST', api.config.API_URL + '/messages/send',
                headers=headers, cookies=session._get_cookies(False),
                json={'chatId': chat, 'content': message}) as response:
            if response.status >= 400:
                raise RuntimeError('message request failed: HTTP ' + str(response.status))
            data = await response.json(content_type=None)
            if isinstance(data, dict) and data.get('success') is False:
                raise RuntimeError('message rejected')

    async def process(self, order, lot):
        oid = str(order.get('id') or '')
        if not oid: return
        created = datetime.fromisoformat(str(order.get('createdAt', '')).replace('Z', '+00:00'))
        bound = datetime.fromisoformat(str(lot['created_at']).replace('Z', '+00:00'))
        if created.tzinfo is None or bound.tzinfo is None or created < bound: return
        quantity = order.get('quantity')
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1 or quantity > 100: raise ValueError('invalid quantity')
        details = await self.starvell.get_order_details(oid)
        props = details.get('pageProps') or {}; actual = props.get('order') or {}
        user = self.starvell.last_user_info.get('user') or {}
        if str(actual.get('id')) != oid or actual.get('status') != 'CREATED' or str(actual.get('sellerId')) != str(user.get('id')): raise ValueError('order validation failed')
        chat = str((props.get('chat') or {}).get('id') or '')
        if not chat: raise ValueError('chat missing')
        path = self._file(lot['products_file'])
        with self._db() as db:
            row = db.execute('SELECT id,state,file,before_hash,after_hash,remaining,message,chat FROM deliveries WHERE id=?',(oid,)).fetchone()
            if row:
                state = self._recover(db, row)
                if state != 'reserved': return
                message, chat = row[6], row[7]
            else:
                raw = path.read_bytes(); lines = [x for x in raw.decode('utf-8').splitlines() if x.strip()]
                if len(lines) < quantity: return
                remaining = ('\n'.join(lines[quantity:]) + ('\n' if len(lines)>quantity else '')).encode('utf-8')
                template = str(lot.get('response_text') or '')
                if '$product' not in template: raise ValueError('missing product placeholder')
                buyer = order.get('user') or {}; username = buyer.get('username') or 'Покупатель'
                message = template.replace('$product','\n'.join(lines[:quantity])).replace('$username',str(username)).replace('$order_id',oid)
                db.execute('INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (oid,'preparing',path.name,self._hash(raw),self._hash(remaining),remaining,message,chat)); db.commit()
                row = db.execute('SELECT id,state,file,before_hash,after_hash,remaining,message,chat FROM deliveries WHERE id=?',(oid,)).fetchone()
                self._recover(db,row)
            db.execute("UPDATE deliveries SET state='sending' WHERE id=?",(oid,)); db.commit()
            try:
                await self._send_once(chat, message)
            except Exception:
                db.execute("UPDATE deliveries SET state='uncertain' WHERE id=?",(oid,)); db.commit()
                await self._alert(oid, 'неизвестно, доставлено ли сообщение; повтор заблокирован')
                return
            db.execute("UPDATE deliveries SET state='delivered', message='', remaining=X'' WHERE id=?",(oid,)); db.commit()
            log.info('Автовыдача выполнена для заказа %s', oid)
