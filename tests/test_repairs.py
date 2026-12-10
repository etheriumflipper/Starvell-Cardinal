import asyncio, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from datetime import datetime, timezone
from bot.core.config import ConfigManager
from bot.features.auto_delivery import AutoDeliveryService
from bot.features.auto_response import AutoResponseService

class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_lot_persistence(self):
  with tempfile.TemporaryDirectory() as d:
   config=ConfigManager(str(Path(d)/'config.cfg'))
   with patch('bot.features.auto_delivery.get_config_manager',return_value=config):
    svc=AutoDeliveryService(); await svc.add_lot('test.name','hello'); await svc.update_lot_setting('test.name','response_text','updated')
    self.assertEqual((await svc.get_lots())[0]['response_text'],'updated')
    loaded=ConfigManager(str(Path(d)/'config.cfg')); self.assertEqual(loaded.get('AutoDelivery.test.name','response_text'),'updated')
 async def test_review_from_order_details(self):
  star=AsyncMock(); star.api=AsyncMock(); star.get_order_details.return_value={'pageProps':{'review':{'id':'r','createdAt':datetime.now(timezone.utc).isoformat(),'reviewResponse':None}}}
  svc=AutoResponseService(star,None); svc._review_started_at=datetime(2000,1,1,tzinfo=timezone.utc)
  with patch('bot.features.auto_response.BotConfig.REVIEW_RESPONSE_TEXT',return_value='thanks'):
   await svc._check_review_response({'id':'o','status':'COMPLETED'})
  star.api.create_review_response.assert_awaited_once(); self.assertIn('o',svc._reviewed_orders)
 async def test_existing_reply_skipped(self):
  star=AsyncMock(); star.api=AsyncMock(); star.get_order_details.return_value={'pageProps':{'review':{'id':'r','reviewResponse':{'id':'x'}}}}
  svc=AutoResponseService(star,None); await svc._check_review_response({'id':'o'})
  star.api.create_review_response.assert_not_awaited()
if __name__=='__main__': unittest.main()
