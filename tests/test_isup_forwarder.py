import tempfile
import unittest
from pathlib import Path
from gateway.isup_forwarder import database, enqueue, flush_one

class ForwarderTests(unittest.TestCase):
    def test_dedup_and_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"queue.db")
            for _ in range(2):
                enqueue(path,"D1","1001","2026-12-12T09:00:00+03:00")
            with database(path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],1)
    def test_naive_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                enqueue(str(Path(d)/"queue.db"),"D1","1001","2026-12-12T09:00:00")
    def test_insecure_endpoint_rejected(self):
        with self.assertRaises(ValueError):
            flush_one("unused.db","http://localhost","x"*40)

if __name__=="__main__":
    unittest.main()
