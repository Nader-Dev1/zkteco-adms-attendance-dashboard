import os
import tempfile
import unittest
from unittest.mock import patch
from werkzeug.security import generate_password_hash
import app as service

class TenantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"ZIGTECH_ADMIN_PASSWORD":"admin-test-only-123"}, clear=True)
        self.env.start()
        self.old = service.DB_PATH
        service.DB_PATH = self.tmp.name + "/test.db"
        service._initialized = False
        service.init_db()
        for company, branch, pin, sn in [("A","BA","EA","DA"),("B","BB","EB","DB")]:
            service.query("INSERT INTO zig_companies VALUES (?,?,?)",(company,company,company))
            service.query("INSERT INTO zig_branches VALUES (?)",(branch,))
            service.query("INSERT INTO zig_branch_company VALUES (?,?,?)",(branch,company,branch))
            service.query("INSERT INTO staff VALUES (?,?,?)",(pin,"Employee "+pin,""))
            service.query("INSERT INTO zig_assignments VALUES (?,?,?)",(pin,branch,""))
            service.query("INSERT INTO zig_devices VALUES (?,?,?)",(sn,sn,branch))
            service.query("INSERT INTO punches VALUES (?,?,?,?,?)",(sn,pin,"2026-12-12 09:00:00","",""))
        service.query("INSERT INTO punches VALUES (?,?,?,?,?)",("DB","EA","2026-12-12 08:00:00","",""))
        service.query("INSERT INTO zig_company_users VALUES (?,?,?,1)",("usera","A",generate_password_hash("password-test-123")))
        service.query("INSERT INTO zig_company_roles VALUES (?,?)",("usera","manager"))
        self.client=service.app.test_client()
    def tearDown(self):
        service.DB_PATH=self.old
        service._initialized=False
        self.env.stop()
        self.tmp.cleanup()
    def login(self):
        self.client.get("/company/login")
        with self.client.session_transaction() as sess:
            token=sess["csrf"]
        self.assertEqual(self.client.post("/company/login",data={"username":"usera","password":"password-test-123","csrf":token}).status_code,302)
    def test_scoped_report(self):
        self.assertEqual(service.tenant_report("A","2026-12-12"),[("EA","Employee EA","BA","2026-12-12 09:00:00","2026-12-12 09:00:00")])
    def test_portal_and_admin_boundary(self):
        self.login()
        result=self.client.get("/company/export?date=2026-12-12&company=B")
        self.assertEqual(result.status_code,200)
        self.assertIn(b"Employee EA",result.data)
        self.assertNotIn(b"Employee EB",result.data)
        self.assertEqual(self.client.get("/admin/company-users").status_code,302)
        self.assertEqual(self.client.get("/api/report").status_code,302)
    def test_viewer_cannot_export(self):
        self.login()
        service.query("UPDATE zig_company_roles SET role=? WHERE username=?",("viewer","usera"))
        self.assertEqual(self.client.get("/company/export").status_code,403)
        self.assertEqual(self.client.get("/company/monthly.xlsx").status_code,403)
    def test_monthly(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.login()
        result=self.client.get("/company/monthly.xlsx?month=2026-12&company=B")
        self.assertEqual(result.status_code,200)
        rows=list(load_workbook(BytesIO(result.data)).active.values)
        self.assertEqual(len(rows),32)
        self.assertTrue(all(row[1]=="EA" for row in rows[1:]))
    def test_registration_boundary(self):
        self.login()
        with self.client.session_transaction() as sess:
            token=sess["csrf"]
        def register(kind,ident,branch,protocol="ISAPI"):
            return self.client.post("/company/manage",data={"csrf":token,"kind":kind,"identifier":ident,"branch":branch,"name":"New","protocol":protocol})
        self.assertEqual(register("new_employee","E2","BA").status_code,302)
        self.assertEqual(service.query("SELECT branch FROM zig_assignments WHERE pin='E2'"),[("BA",)])
        self.assertEqual(register("new_employee","EB","BA").status_code,409)
        self.assertEqual(register("new_employee","E3","BB").status_code,409)
        self.assertEqual(register("new_device","D2","BA").status_code,302)
        self.assertEqual(service.query("SELECT protocol FROM zig_device_protocol WHERE sn='D2'"),[("ISAPI",)])
        self.assertEqual(register("new_device","DB","BA").status_code,409)
        self.assertEqual(register("new_device","D3","BB").status_code,409)
    def test_company_scoped_duplicate_pin(self):
        self.login()
        with self.client.session_transaction() as sess:
            token=sess["csrf"]
        data={"csrf":token,"kind":"scoped_employee","identifier":"EB","branch":"BA","name":"Company A EB"}
        self.assertEqual(self.client.post("/company/manage",data=data).status_code,302)
        self.assertEqual(self.client.post("/company/manage",data=data).status_code,409)
        service.query("INSERT INTO punches VALUES (?,?,?,?,?)",("DA","EB","2026-12-12 10:00:00","",""))
        a=service.tenant_report("A","2026-12-12")
        b=service.tenant_report("B","2026-12-12")
        self.assertIn(("EB","Company A EB","BA","2026-12-12 10:00:00","2026-12-12 10:00:00"),a)
        self.assertIn(("EB","Employee EB","BB","2026-12-12 09:00:00","2026-12-12 09:00:00"),b)
    def test_subscription_quota(self):
        self.login()
        service.query("INSERT INTO zig_subscriptions VALUES (?,?,?,?,?,?)",("A","Basic","",1,1,1))
        with self.client.session_transaction() as sess:
            token=sess["csrf"]
        for kind in ("scoped_employee","new_employee","new_device"):
            data={"csrf":token,"kind":kind,"identifier":"NEW","branch":"BA","name":"New","protocol":"ISAPI"}
            self.assertEqual(self.client.post("/company/manage",data=data).status_code,409)
        service.query("UPDATE zig_subscriptions SET max_employees=0,max_devices=0 WHERE company='A'")
        self.assertEqual(self.client.post("/company/manage",data={"csrf":token,"kind":"scoped_employee","identifier":"NEW","branch":"BA","name":"New"}).status_code,302)
        service.query("UPDATE zig_subscriptions SET active=0 WHERE company='A'")
        self.assertEqual(self.client.post("/company/manage",data={"csrf":token,"kind":"scoped_employee","identifier":"NEXT","branch":"BA","name":"New"}).status_code,403)
    def test_disabled_account(self):
        self.login()
        service.query("UPDATE zig_company_users SET active=0 WHERE username=?",("usera",))
        self.assertEqual(self.client.get("/company").status_code,302)
    def test_anonymous(self):
        self.assertEqual(self.client.get("/company/export").status_code,302)

if __name__=="__main__":
    unittest.main()
