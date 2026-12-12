import unittest
import sqlite3
from unittest.mock import Mock
from datetime import datetime, timezone
from gateway.isup_bridge import enqueue, deliver

class ISUPBridgeTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE pending(id TEXT PRIMARY KEY,serial TEXT,pin TEXT,stamp TEXT)")
        self.devices={"D1":{"serial":"S1","token":"x"*40,"codes":[[5,75]]}}
        self.event={"device_id":"D1","employee_id":"123","timestamp":datetime.now(timezone.utc).isoformat(),"major":5,"minor":75}
    def tearDown(self):
        self.db.close()
    def test_filter_and_dedup(self):
        self.assertFalse(enqueue(self.db,dict(self.event,minor=99),self.devices))
        enqueue(self.db,self.event,self.devices)
        enqueue(self.db,self.event,self.devices)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pending").fetchone()[0],1)
        with self.assertRaises(KeyError): enqueue(self.db,dict(self.event,device_id="unknown"),self.devices)
    def test_retry(self):
        enqueue(self.db,self.event,self.devices)
        http=Mock()
        http.post.return_value.status_code=503
        deliver(self.db,self.devices,"https://example.invalid",http)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pending").fetchone()[0],1)
        http.post.return_value.status_code=200
        http.post.return_value.json.return_value={"ok":True}
        deliver(self.db,self.devices,"https://example.invalid",http)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pending").fetchone()[0],0)
