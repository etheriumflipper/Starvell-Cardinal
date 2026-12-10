import asyncio, sqlite3, tempfile, unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch
from bot.features.order_delivery import OrderDelivery

class DeliveryTest(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
  self.delivery=type('Delivery',(),{'products_dir':self.root})()
  self.star=AsyncMock(); self.star.last_user_info={'user':{'id':7}}
  self.star.get_order_details.return_value={'pageProps':{'order':{'id':'o1','status':'CREATED','sellerId':7},'chat':{'id':'c'}}}
  self.svc=OrderDelivery(self.delivery,self.star); self.svc.db_path=self.root/'state.db'; self.svc._send_once=AsyncMock()
  self.lot={'name':'test','products_file':'goods.txt','response_text':'Hello $product','created_at':(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()}
  self.order={'id':'o1','status':'CREATED','quantity':2,'createdAt':datetime.now(timezone.utc).isoformat()}
  (self.root/'goods.txt').write_text('one\ntwo\nthree\n',encoding='utf-8')
 async def asyncTearDown(self): self.tmp.cleanup()
 async def test_success_and_duplicate_after_restart(self):
  await self.svc.process(self.order,self.lot); self.assertEqual((self.root/'goods.txt').read_text(),'three\n'); self.svc._send_once.assert_awaited_once_with('c','Hello one\ntwo')
  svc=OrderDelivery(self.delivery,self.star); svc.db_path=self.svc.db_path; svc._send_once=self.svc._send_once; await svc.process(self.order,self.lot); self.assertEqual(self.svc._send_once.await_count,1)
 async def test_uncertain_does_not_repeat(self):
  self.svc._send_once.side_effect=TimeoutError(); await self.svc.process(self.order,self.lot); await self.svc.process(self.order,self.lot); self.assertEqual(self.svc._send_once.await_count,1)
  with sqlite3.connect(self.svc.db_path) as db: self.assertEqual(db.execute('select state from deliveries').fetchone()[0],'uncertain')
 async def test_out_of_stock_no_send(self):
  self.order['quantity']=4; await self.svc.process(self.order,self.lot); self.svc._send_once.assert_not_awaited()
 async def test_owner_mismatch(self):
  self.star.last_user_info={'user':{'id':8}}
  with self.assertRaises(ValueError): await self.svc.process(self.order,self.lot)
  self.assertEqual((self.root/'goods.txt').read_text(),'one\ntwo\nthree\n')

 async def test_preparing_crash_recovers_without_double_reserve(self):
  raw=(self.root/'goods.txt').read_bytes(); rest=b'three\n'
  with self.svc._db() as db:
   db.execute('INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?)',('o1','preparing','goods.txt',self.svc._hash(raw),self.svc._hash(rest),rest,'Hello one\ntwo','c')); db.commit()
  await self.svc.process(self.order,self.lot)
  self.assertEqual((self.root/'goods.txt').read_bytes(),rest)
  self.svc._send_once.assert_awaited_once_with('c','Hello one\ntwo')
 async def test_preparing_changed_stock_blocks(self):
  raw=(self.root/'goods.txt').read_bytes(); rest=b'three\n'
  with self.svc._db() as db:
   db.execute('INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?)',('o1','preparing','goods.txt',self.svc._hash(raw),self.svc._hash(rest),rest,'Hello','c')); db.commit()
  (self.root/'goods.txt').write_text('external change',encoding='utf-8')
  with self.assertRaises(RuntimeError): await self.svc.process(self.order,self.lot)
  self.svc._send_once.assert_not_awaited()
