import unittest
from unittest.mock import patch
from werkzeug.security import generate_password_hash
from test_tenants import TenantTests
import app as service

class MobileIntegrationTests(unittest.TestCase):
    setUp=TenantTests.setUp
    tearDown=TenantTests.tearDown

    def test_mobile_location_and_tenant_boundary(self):
        service.query("INSERT INTO zig_mobile_accounts VALUES (?,?,?,1)",("A","EA",generate_password_hash("employee-test-123")))
        service.query("INSERT INTO zig_mobile_sites VALUES (?,?,?,?,?)",("A","BA","24.7","46.7",100))
        self.client.get("/mobile/login")
        with self.client.session_transaction() as sess: token=sess["csrf"]
        self.assertEqual(self.client.post("/mobile/login",data={"company":"A","pin":"EA","password":"employee-test-123","csrf":token}).status_code,302)
        with self.client.session_transaction() as sess: token=sess["csrf"]
        payload={"csrf":token,"lat":"24.7","lon":"46.7","accuracy":"10","kind":"in"}
        self.assertEqual(self.client.post("/mobile/punch",data=dict(payload,lat="25")).status_code,403)
        self.assertEqual(self.client.post("/mobile/punch",data=dict(payload,accuracy="nan")).status_code,400)
        self.assertEqual(self.client.post("/mobile/punch",data=payload).status_code,302)
        self.assertEqual(self.client.post("/mobile/punch",data=payload).status_code,409)
        self.assertEqual(service.query("SELECT company,pin,branch FROM zig_mobile_events"),[("A","EA","BA")])
        self.assertEqual(self.client.get("/company").status_code,302)
        service.query("UPDATE zig_mobile_accounts SET active=0 WHERE company='A' AND pin='EA'")
        self.assertEqual(self.client.get("/mobile").status_code,302)

    def test_mobile_report_scope_and_archive(self):
        service.query("INSERT INTO zig_mobile_events VALUES (?,?,?,?,?,?,?,?)",("event1","A","EA","BA","2026-12-12 18:00:00","out",0,10))
        a=service.records("2026-12-12","A")
        self.assertEqual(a[0]["last_ts"],"2026-12-12 18:00:00")
        self.assertEqual(service.records("2026-12-12","B")[0]["pin"],"EB")
        service.query("INSERT INTO zig_archives VALUES (?,?,?,?)",("A","employee","EA","2026-12-13"))
        self.assertEqual(len(service.records("2026-12-12","A")),1)
        self.assertEqual(service.records("2026-12-13","A"),[])
