"""Run from repository root: python -m scripts.send_reminders (every 5 minutes).
Requires VAPID private key path, subject, database configuration and HTTPS push endpoints.
"""
import os
import json
import hashlib
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from pywebpush import webpush, WebPushException
from app import init_db,query,report_rows,mobile_employee,subscription_open

def run():
    key=os.environ["ZIGTECH_VAPID_PRIVATE_KEY"]
    subject=os.environ["ZIGTECH_VAPID_SUBJECT"]
    if not subject.startswith("mailto:"): raise ValueError("VAPID subject must be mailto")
    init_db()
    query("CREATE TABLE IF NOT EXISTS zig_push_sent (id TEXT PRIMARY KEY,day TEXT NOT NULL)")
    now=datetime.now(ZoneInfo("Asia/Riyadh")).replace(tzinfo=None)
    query("DELETE FROM zig_push_sent WHERE day<?",((now.date()-timedelta(days=30)).isoformat(),))
    shifts=dict((n,(a,b)) for n,a,b in query("SELECT name,starts,ends FROM zig_shifts UNION ALL SELECT id,starts,ends FROM zig_shift_versions"))
    subs=query("SELECT s.endpoint,s.company,s.pin,s.p256dh,s.auth FROM zig_push_subscriptions s JOIN zig_mobile_accounts a ON a.company=s.company AND a.pin=s.pin AND a.active=1")
    cache={}
    for endpoint,company,pin,p256dh,auth in subs:
        if not subscription_open(company) or not mobile_employee(company,pin): continue
        parsed=urlsplit(endpoint)
        if parsed.scheme!="https" or parsed.username or parsed.password or parsed.port not in (None,443) or parsed.hostname not in ("fcm.googleapis.com","updates.push.services.mozilla.com","web.push.apple.com"): continue
        for day in (now.date(),now.date()-timedelta(days=1)):
            ds=day.isoformat()
            if (company,ds) not in cache: cache[company,ds]={r["pin"]:r for r in report_rows(ds,company)}
            row=cache[company,ds].get(pin)
            if not row or row["shift"] not in shifts or row["status"] in ("Leave","Holiday"): continue
            if query("SELECT 1 FROM zig_company_holidays WHERE company=? AND day=?",(company,ds)) or query("SELECT 1 FROM zig_company_leaves WHERE company=? AND pin=? AND starts<=? AND ends>=?",(company,pin,ds,ds)): continue
            starts,ends=shifts[row["shift"]]
            start=datetime.fromisoformat(ds+" "+starts)
            end=datetime.fromisoformat(ds+" "+ends)
            if end<start: end+=timedelta(days=1)
            for kind,when in (("in",start),("out",end)):
                if not when-timedelta(minutes=15)<=now<when: continue
                if kind=="in" and row["first_ts"]: continue
                if kind=="out" and (not row["first_ts"] or row["last_ts"]): continue
                ident=hashlib.sha256(json.dumps([company,pin,endpoint,ds,kind]).encode()).hexdigest()
                claimed=query("INSERT INTO zig_push_sent VALUES (?,?) ON CONFLICT(id) DO NOTHING RETURNING id",(ident,ds))
                if not claimed: continue
                try:
                    webpush(subscription_info={"endpoint":endpoint,"keys":{"p256dh":p256dh,"auth":auth}},data="attendance reminder",vapid_private_key=key,vapid_claims={"sub":subject},ttl=900,timeout=10,requests_kwargs={"allow_redirects":False})
                except WebPushException as exc:
                    code=exc.response.status_code if exc.response is not None else 0
                    if code in (404,410):
                        query("DELETE FROM zig_push_subscriptions WHERE endpoint=? AND company=? AND pin=?",(endpoint,company,pin))
                    else:
                        query("DELETE FROM zig_push_sent WHERE id=?",(ident,))
                    print("Push failed",code)
if __name__=="__main__":
    run()
