import unittest
from datetime import datetime
from app import attendance_alerts

class AlertTests(unittest.TestCase):
    def test_overnight_absence_not_premature(self):
        rows=[{"pin":"1","name":"Employee","branch":"A","shift":"Night","status":"Absent","late":"—"}]
        shifts={"Night":("22:00","06:00")}
        self.assertEqual(attendance_alerts("2026-12-12",rows,shifts,datetime(2026,12,13,5,59)),[])
        self.assertEqual(attendance_alerts("2026-12-12",rows,shifts,datetime(2026,12,13,6,1))[0][0],"غياب")

    def test_leave_and_missing(self):
        base={"pin":"1","name":"Employee","branch":"A","shift":"Day","late":"15"}
        shifts={"Day":("09:00","17:00")}
        self.assertEqual(attendance_alerts("2026-12-12",[dict(base,status="Leave")],shifts,datetime(2026,12,12,18)),[])
        alerts=attendance_alerts("2026-12-12",[dict(base,status="Missing punch")],shifts,datetime(2026,12,12,18))
        self.assertEqual({r[0] for r in alerts},{"بصمة ناقصة","تأخير"})
