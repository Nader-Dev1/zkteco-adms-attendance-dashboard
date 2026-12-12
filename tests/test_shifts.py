import os
import tempfile
import unittest
from unittest.mock import patch
import app as service

class ShiftTests(unittest.TestCase):
    def test_overnight_metrics(self):
        self.assertEqual(service.shift_metrics("2026-12-12","2026-12-12 22:15:00","2026-12-13 07:00:00","22:00","06:00"),
                         {"hours":"8:45","late":"15","early":"0","overtime":"60"})
    def test_early_and_missing(self):
        self.assertEqual(service.shift_metrics("2026-12-12","2026-12-12 09:00:00","2026-12-12 16:30:00","09:00","17:00")["early"],"30")
        self.assertEqual(service.shift_metrics("2026-12-12","2026-12-12 09:00:00",None,"09:00","17:00")["overtime"],"—")
    def test_overnight_report_window(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{},clear=True):
            old=service.DB_PATH
            try:
                service.DB_PATH=tmp+"/test.db"
                service.init_db()
                service.query("INSERT INTO staff VALUES (?,?,?)",("E1","Employee",""))
                service.query("INSERT INTO zig_assignments VALUES (?,?,?)",("E1","B1","Night"))
                service.query("INSERT INTO zig_shifts VALUES (?,?,?)",("Night","22:00","06:00"))
                service.query("INSERT INTO zig_devices VALUES (?,?,?)",("D1","Device","B1"))
                for stamp in ("2026-12-12 06:00:00","2026-12-12 22:15:00","2026-12-13 07:00:00","2026-12-13 22:00:00"):
                    service.query("INSERT INTO punches VALUES (?,?,?,?,?)",("D1","E1",stamp,"",""))
                row=service.report_rows("2026-12-12")[0]
                self.assertEqual(row["hours"],"8:45")
                self.assertEqual(row["overtime"],"60")
                self.assertEqual(row["last_ts"],"2026-12-13 07:00:00")
            finally:
                service.DB_PATH=old

if __name__=="__main__":
    unittest.main()
