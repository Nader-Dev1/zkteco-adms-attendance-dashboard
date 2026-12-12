"""Experimental roster synchronization on authorized attendance terminals only."""
import os
import ipaddress
from urllib.parse import urlsplit
import requests
from zk import ZK

def plan_users(employees,existing):
    ids={str(u.user_id) for u in existing}
    used={int(u.uid) for u in existing}
    planned=[]
    for row in employees:
        pin=str(row["employee_id"])
        if pin in ids: continue
        if not pin.isascii() or not pin.isdigit() or len(pin)>9:
            raise ValueError("Unsupported employee ID for conservative device compatibility")
        uid=next((i for i in range(1,65535) if i not in used),None)
        if uid is None: raise RuntimeError("No free user slots")
        name=str(row["name"])
        if not name or len(name.encode("utf-8"))>24: raise ValueError("Name exceeds conservative device limit")
        planned.append((uid,pin,name))
        used.add(uid)
        ids.add(pin)
    return planned

def run():
    serial=os.environ["ZK_SERIAL"]
    target=os.environ["ZIGTECH_URL"].rstrip("/")
    if urlsplit(target).scheme!="https": raise RuntimeError("HTTPS required")
    r=requests.get(target+"/api/gateway/roster",params={"serial":serial},headers={"Authorization":"Bearer "+os.environ["ZIGTECH_GATEWAY_TOKEN"]},timeout=30,allow_redirects=False)
    if r.status_code!=200: raise RuntimeError("Roster unavailable")
    data=r.json()
    if data["serial"]!=serial: raise RuntimeError("Roster serial mismatch")
    conn=ZK(str(ipaddress.ip_address(os.environ["ZK_DEVICE_IP"])),port=int(os.getenv("ZK_PORT","4370")),timeout=15,password=int(os.getenv("ZK_COMM_KEY","0")),ommit_ping=True).connect()
    try:
        if str(conn.get_serialnumber()).strip()!=serial: raise RuntimeError("Device serial mismatch")
        planned=plan_users(data["employees"],conn.get_users())
        print("Missing users:",len(planned))
        if os.getenv("ZK_ROSTER_APPLY")!="1": return
        if os.getenv("ZK_ATTENDANCE_ONLY_CONFIRMED")!="1": raise RuntimeError("Confirm attendance-only terminal before writing")
        for uid,pin,name in planned:
            current=conn.get_users()
            if any(str(u.user_id)==pin or int(u.uid)==uid for u in current):
                raise RuntimeError("Roster changed; rerun preview")
            conn.set_user(uid=uid,name=name,privilege=0,password="",group_id="",user_id=pin,card=0)
        print("Created records:",len(planned))
    finally:
        conn.disconnect()

if __name__=="__main__":
    run()
