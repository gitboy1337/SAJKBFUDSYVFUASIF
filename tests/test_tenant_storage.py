import asyncio, tempfile, unittest
from pathlib import Path
from storage import Store

class TenantStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_mirror_gets_separate_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            first=Store(root/'mirror-a'/'offers.sqlite3')
            second=Store(root/'mirror-b'/'offers.sqlite3')
            await first.open(); await second.open()
            try:
                await first.set_user_language(777,'ru')
                self.assertEqual(await first.get_user_language(777),'ru')
                self.assertIsNone(await second.get_user_language(777))
            finally:
                await first.close(); await second.close()

if __name__=='__main__': unittest.main()
