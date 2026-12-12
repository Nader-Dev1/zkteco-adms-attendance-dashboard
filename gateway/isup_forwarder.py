"""Adapter boundary for an external licensed ISUP SDK listener.
Not a native ISUP listener. The listener calls enqueue() only after authenticating
the device and validating that the event represents successful attendance.
"""
import os
import sqlite3
import json
import time
import urllib.request
import urllib.error
from datetime import datetime
from urllib.parse import urlsplit

def database(path):
    conn=sqlite3.connect(path,timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS outbox (
        id INTEGER PRIMARY KEY, serial TEXT NOT NULL, employee TEXT NOT NULL,
        stamp TEXT NOT NULL, UNIQUE(serial,employee,stamp))""")
    return conn

def enqueue(path, serial, employee, stamp):
    if not isinstance(serial,str) or not 1<=len(serial)<=100: raise ValueError("serial")
    if not isinstance(employee,str) or not 1<=len(employee)<=64: raise ValueError("employee")
    dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
    if dt.tzinfo is None: raise ValueError("timestamp offset required")
    with database(path) as db:
        db.execute("INSERT OR IGNORE INTO outbox(serial,employee,stamp) VALUES (?,?,?)",(serial,employee,dt.isoformat()))

def flush_one(path, endpoint, token):
    if urlsplit(endpoint).scheme!="https" or len(token)<32: raise ValueError("HTTPS and strong token required")
    with database(path) as db:
        row=db.execute("SELECT id,serial,employee,stamp FROM outbox ORDER BY id LIMIT 1").fetchone()
        if row is None: return False
        ident,serial,employee,stamp=row
    payload=json.dumps({"serial":serial,"events":[{"employee_id":employee,"timestamp":stamp}]}).encode()
    req=urllib.request.Request(endpoint.rstrip("/")+"/api/gateway/events",data=payload,
        headers={"Content-Type":"application/json","Authorization":"Bearer "+token},method="POST")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as response:
        if response.status!=200 or not json.load(response).get("ok"): raise RuntimeError("Gateway rejected event")
    with database(path) as db:
        db.execute("DELETE FROM outbox WHERE id=?",(ident,))
    return True

if __name__=="__main__":
    path=os.getenv("ISUP_OUTBOX_PATH","isup-outbox.db")
    endpoint=os.environ["ZIGTECH_URL"]
    token=os.environ["ZIGTECH_GATEWAY_TOKEN"]
    while True:
        try:
            if not flush_one(path,endpoint,token): time.sleep(2)
        except Exception as exc:
            print("Forwarding delayed:",type(exc).__name__,flush=True)
            time.sleep(30)
