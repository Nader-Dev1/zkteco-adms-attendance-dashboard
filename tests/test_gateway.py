import os
import tempfile
import unittest
from unittest.mock import patch
import app as service

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"ZIGTECH_GATEWAY_TOKEN":"a"*40}, clear=True)
        self.env.start()
        self.old = service.DB_PATH
        service.DB_PATH = self.tmp.name + "/test.db"
        service._initialized = False
        service.init_db()
        service.query("INSERT INTO zig_devices VALUES (?,?,?)",("H1","Hik","B1"))
        service.query("INSERT INTO zig_device_protocol VALUES (?,?)",("H1","ISUP"))
        service.query("INSERT INTO zig_assignments VALUES (?,?,?)",("E1","B1",""))
        self.client = service.app.test_client()
        self.headers = {"Authorization":"Bearer "+"a"*40}
        self.payload = {"serial":"H1","events":[{"employee_id":"E1","timestamp":"2026-12-12T06:00:00Z"}]}
    def tearDown(self):
        service.DB_PATH = self.old
        service._initialized = False
        self.env.stop()
        self.tmp.cleanup()
    def test_auth(self):
        self.assertEqual(self.client.post("/api/gateway/events",json=self.payload).status_code,403)
    def test_replay(self):
        for _ in range(2):
            self.assertEqual(self.client.post("/api/gateway/events",json=self.payload,headers=self.headers).status_code,200)
        self.assertEqual(service.query("SELECT pin,ts FROM punches"),[("E1","2026-12-12 09:00:00")])
    def test_wrong_branch(self):
        self.payload["events"][0]["employee_id"]="unknown"
        self.assertEqual(self.client.post("/api/gateway/events",json=self.payload,headers=self.headers).status_code,400)
    def test_unknown_device(self):
        self.payload["serial"]="unknown"
        self.assertEqual(self.client.post("/api/gateway/events",json=self.payload,headers=self.headers).status_code,403)
    def test_naive_timestamp(self):
        self.payload["events"][0]["timestamp"]="2026-12-12T06:00:00"
        self.assertEqual(self.client.post("/api/gateway/events",json=self.payload,headers=self.headers).status_code,400)

if __name__ == "__main__":
    unittest.main()
