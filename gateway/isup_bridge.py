"""Relay normalized attendance callbacks from a local native Hikvision ISUP SDK adapter.
Not an ISUP binary listener. Adapter must authenticate devices using vendor SDK.
JSON lines stdin: device_id, employee_id, timestamp (offset aware), major, minor.
Only configured, verified attendance event codes are accepted.
"""
import os
import sys
import json
import sqlite3
import hashlib
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
import requests

def normalize(event, devices):
    dev=event["device_id"]
    cfg=devices[dev]
    if (int(event["major"]),int(event["minor"])) not in {tuple(x) for x in cfg["codes"]}:
        return None
    pin=event["employee_id"]
    if not isinstance(pin,str) or not 1<=len(pin)<=64: raise ValueError("Invalid employee ID")
    stamp=datetime.fromisoformat(event["timestamp"].replace("Z","+00:00"))
    if stamp.tzinfo is None: raise ValueError("Timestamp requires offset")
    if stamp>datetime.now(timezone.utc)+timedelta(minutes=5): raise ValueError("Future event")
    stamp=stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
    return cfg["serial"],pin,stamp

def enqueue(db,event,devices):
    row=normalize(event,devices)
    if row is None: return False
    serial,pin,stamp=row
    key=hashlib.sha256(json.dumps(row).encode()).hexdigest()
    with db:
        db.execute("INSERT OR IGNORE INTO pending VALUES (?,?,?,?)",(key,serial,pin,stamp))
    return True

def deliver(db,devices,target,http):
    failed=False
    for cfg in devices.values():
        serial=cfg["serial"]
        rows=db.execute("SELECT id,pin,stamp FROM pending WHERE serial=? ORDER BY stamp LIMIT 100",(serial,)).fetchall()
        if not rows: continue
        try:
            r=http.post(target+"/api/gateway/events",headers={"Authorization":"Bearer "+cfg["token"]},
                        json={"serial":serial,"events":[{"employee_id":p,"timestamp":t} for _,p,t in rows]},
                        timeout=30,allow_redirects=False)
            if r.status_code==200 and r.json().get("ok"):
                with db: db.executemany("DELETE FROM pending WHERE id=?",[(i,) for i,_,_ in rows])
            else:
                failed=True
                print("Delivery rejected: HTTP",r.status_code,"batch size",len(rows),file=sys.stderr,flush=True)
        except (requests.RequestException,ValueError):
            failed=True
            print("Delivery unavailable; queue retained",file=sys.stderr,flush=True)
    return not failed

def queue_status(db):
    return [{"serial":serial,"pending":count,"oldest":oldest}
            for serial,count,oldest in db.execute("SELECT serial,count(*),min(stamp) FROM pending GROUP BY serial ORDER BY serial")]

def main():
    target=os.environ["ZIGTECH_URL"].rstrip("/")
    if urlsplit(target).scheme!="https": raise RuntimeError("HTTPS required")
    with open(os.environ["ISUP_DEVICE_MAP"],encoding="utf-8") as f: devices=json.load(f)
    serials=[v["serial"] for v in devices.values()]
    if len(serials)!=len(set(serials)): raise ValueError("Duplicate serial mapping")
    for v in devices.values():
        if len(v["token"])<32 or not v["codes"]: raise ValueError("Device key and verified codes required")
    os.umask(0o077)
    with sqlite3.connect(os.environ["ISUP_QUEUE_DB"]) as db, requests.Session() as http:
        db.execute("CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY,serial TEXT,pin TEXT,stamp TEXT)")
        # Run flush periodically using scheduler, independently of SDK callbacks.
        if sys.argv[1:]==["status"]:
            print(json.dumps(queue_status(db)))
            return
        if sys.argv[1:]==["flush"]:
            if not deliver(db,devices,target,http): sys.exit(1)
            return
        for line in sys.stdin:
            try:
                enqueue(db,json.loads(line),devices)
                print("ACK",flush=True)
            except (ValueError,KeyError,TypeError): print("REJECT",flush=True)
            try: deliver(db,devices,target,http)
            except requests.RequestException: pass

if __name__=="__main__":
    main()
