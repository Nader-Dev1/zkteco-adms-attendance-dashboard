"""Experimental user creation; never deletes or overwrites existing users."""
import os
import uuid
import requests
from requests.auth import HTTPDigestAuth
from urllib.parse import urlsplit

def run():
    target=os.environ["ZIGTECH_URL"].rstrip("/")
    base=os.environ["HIK_DEVICE_URL"].rstrip("/")
    if urlsplit(target).scheme!="https": raise RuntimeError("HTTPS required")
    auth=HTTPDigestAuth(os.environ["HIK_USER"],os.environ["HIK_PASSWORD"])
    headers={"Authorization":"Bearer "+os.environ["ZIGTECH_GATEWAY_TOKEN"]}
    r=requests.get(target+"/api/gateway/roster",params={"serial":os.environ["HIK_SERIAL"]},headers=headers,timeout=30,allow_redirects=False)
    if r.status_code!=200: raise RuntimeError("Roster unavailable")
    employees=r.json()["employees"]
    apply=os.getenv("HIK_ROSTER_APPLY")=="1"
    for employee in employees:
        pin=employee["employee_id"]
        search={"UserInfoSearchCond":{"searchID":uuid.uuid4().hex,"searchResultPosition":0,"maxResults":1,"EmployeeNoList":[{"employeeNo":pin}]}}
        r=requests.post(base+"/ISAPI/AccessControl/UserInfo/Search?format=json",json=search,auth=auth,timeout=20,allow_redirects=False)
        if r.status_code!=200: raise RuntimeError("User search failed")
        data=r.json()["UserInfoSearch"]
        if data.get("UserInfo") or int(data.get("totalMatches",0))>0: continue
        if data.get("responseStatusStrg")!="NO MATCH" and data.get("totalMatches")!=0:
            raise RuntimeError("Unrecognized search response")
        if not apply:
            print("Would add employee",flush=True)
            continue
        # No card, biometric template, door right, or active validity is granted.
        body={"UserInfo":{"employeeNo":pin,"name":employee["name"],"userType":"normal",
                          "Valid":{"enable":False,"beginTime":"2026-01-01T00:00:00","endTime":"2037-12-31T23:59:59","timeType":"local"}}}
        r=requests.post(base+"/ISAPI/AccessControl/UserInfo/Record?format=json",json=body,auth=auth,timeout=20,allow_redirects=False)
        if r.status_code!=200 or int(r.json().get("statusCode",0))!=1: raise RuntimeError("Device rejected user")
        print("Created employee record",flush=True)

if __name__=="__main__":
    run()
