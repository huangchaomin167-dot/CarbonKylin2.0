from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from dftb_bo.store import StateStore


class StoreTests(unittest.TestCase):
    def test_worker_thread_can_save_and_read_creator_store(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory)/"state.sqlite")
            self.addCleanup(store.close)
            def work():
                with store.locked():
                    store.save({"from":"worker"},"event")
                    return store.load()
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(pool.submit(work).result(timeout=5),{"from":"worker"})
            self.assertEqual(store.load(),{"from":"worker"})

    def test_other_thread_cannot_enter_active_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory)/"state.sqlite")
            self.addCleanup(store.close)
            def work():
                with store.locked():
                    self.fail("Concurrent entry was allowed")
            with ThreadPoolExecutor(max_workers=1) as pool, store.locked():
                with self.assertRaises(RuntimeError):
                    pool.submit(work).result(timeout=5)


if __name__ == "__main__":
    unittest.main()
