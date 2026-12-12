import unittest
from datetime import datetime
from app import device_status

class StatusTests(unittest.TestCase):
    def test_status(self):
        now=datetime(2026,12,12,12,0)
        self.assertEqual(device_status("2026-12-12 11:56",now),"Online")
        self.assertEqual(device_status("2026-12-12 11:50",now),"Offline")
        self.assertEqual(device_status(None,now),"Never connected")
        self.assertEqual(device_status("invalid",now),"Unknown")
