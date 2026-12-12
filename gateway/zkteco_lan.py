"""Read-only collector for compatible ZKTeco devices on a trusted LAN."""
import os
import json
import time
import ipaddress
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
import requests
from zk import ZK

def poll():
    host=str(ipaddress.ip_address(os.environ["ZK_DEVICE_IP"]))
    serial=os.environ["ZK_SERIAL"]
    target=os.environ["ZIGTECH_URL"].rstrip("/")
    if urlsplit(target).scheme!="https": raise RuntimeError("HTTPS required")
    headers={"Authorization":"Bearer "+os.environ["ZIGTECH_GATEWAY_TOKEN"]}
    zone=ZoneInfo(os.getenv("ZK_TIMEZONE","Asia/Riyadh"))
    path=Path(os.environ["ZK_CHECKPOINT_FILE"])
    end=datetime.now(zone)
    start=end-timedelta(days=int(os.getenv("ZK_LOOKBACK_DAYS","7")))
    if path.exists():
        state=json.loads(path.read_text())
        if state["serial"]!=serial: raise RuntimeError("Checkpoint serial mismatch")
        start=min(end,datetime.fromisoformat(state["through"]).astimezone(zone))-timedelta(minutes=2)
    conn=ZK(host,port=int(os.getenv("ZK_PORT","4370")),timeout=15,password=int(os.getenv("ZK_COMM_KEY","0")),ommit_ping=True).connect()
    try:
        if str(conn.get_serialnumber()).strip()!=serial: raise RuntimeError("Device serial mismatch")
        events=[]
        for row in conn.get_attendance():
            stamp=row.timestamp.replace(tzinfo=zone) if row.timestamp.tzinfo is None else row.timestamp.astimezone(zone)
            if start<=stamp<=end:
                events.append({"employee_id":str(row.user_id),"timestamp":stamp.isoformat()})
    finally:
        conn.disconnect()
    events.sort(key=lambda e:e["timestamp"])
    with requests.Session() as http:
        for i in range(0,max(1,len(events)),100):
            r=http.post(target+"/api/gateway/events",headers=headers,json={"serial":serial,"events":events[i:i+100]},timeout=30,allow_redirects=False)
            if r.status_code!=200 or not r.json().get("ok"): raise RuntimeError("Cloud rejected batch: "+str(r.status_code))
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps({"serial":serial,"through":end.isoformat()}))
    tmp.replace(path)

if __name__=="__main__":
    while True:
        try:
            poll()
            print("Poll completed",flush=True)
        except Exception as exc:
            print("Poll failed:",type(exc).__name__,flush=True)
        time.sleep(60)
