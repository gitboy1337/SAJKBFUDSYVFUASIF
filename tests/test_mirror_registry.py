import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from mirror_platform.registry import Registry

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.reg=Registry(Path(self.tmp.name)/'platform.sqlite3')
        self.user=SimpleNamespace(id=42,username='owner',first_name='Owner')
        self.reg.upsert_user(self.user)
    def tearDown(self): self.reg.close(); self.tmp.cleanup()
    def test_user_and_mirror_unique_bot_id(self):
        bot=SimpleNamespace(id=100,username='copy_bot',first_name='Copy')
        mid=self.reg.add_mirror(42,bot,'encrypted','secret','hook')
        self.assertEqual(self.reg.mirror(mid)['owner_telegram_id'],42)
        with self.assertRaises(Exception): self.reg.add_mirror(42,bot,'enc2','sec2','hook2')
    def test_block_unblock_preserves_admin_suspension(self):
        bot=SimpleNamespace(id=100,username='copy_bot',first_name='Copy')
        mid=self.reg.add_mirror(42,bot,'encrypted','secret','hook')
        self.reg.update_status(mid,active=False,suspended=True,admin=True)
        self.reg.block(42,'abuse')
        self.reg.unblock(42)
        self.assertEqual(self.reg.mirror(mid)['is_suspended'],1)
    def test_block_unblock_restores_non_admin_suspension(self):
        bot=SimpleNamespace(id=100,username='copy_bot',first_name='Copy')
        mid=self.reg.add_mirror(42,bot,'encrypted','secret','hook')
        self.reg.block(42,'abuse'); self.reg.unblock(42)
        self.assertEqual(self.reg.mirror(mid)['is_suspended'],0)
    def test_update_idempotency(self):
        bot=SimpleNamespace(id=100,username='copy_bot',first_name='Copy')
        mid=self.reg.add_mirror(42,bot,'encrypted','secret','hook')
        self.assertFalse(self.reg.is_processed(mid,10))
        self.assertTrue(self.reg.mark_update(mid,10))
        self.assertFalse(self.reg.mark_update(mid,10))
        # Webhook requests may arrive concurrently; a lower, unseen update is still processed.
        self.assertTrue(self.reg.mark_update(mid,9))
        self.assertEqual(self.reg.mirror(mid)['total_updates'],2)

if __name__=='__main__': unittest.main()
