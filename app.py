import sqlite3
import math
import json
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import hmac
import ipaddress
import base64
from io import BytesIO
import hashlib
import secrets
import time
from flask import session, redirect, url_for, flash
from werkzeug.security import generate_password_hash, check_password_hash
from flask import abort
import csv
import calendar
import os
from io import StringIO
from flask import Flask, request, jsonify, render_template_string, Response
from datetime import datetime, date, timedelta

app = Flask(__name__)
app.secret_key = os.getenv("ZIGTECH_SESSION_SECRET") or hashlib.sha256(("zigtech-session:" + os.getenv("TURSO_AUTH_TOKEN", "") + ":" + os.getenv("ZIGTECH_ADMIN_PASSWORD", "")).encode()).hexdigest()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=bool(os.getenv("VERCEL")), SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=28800)

DB_PATH = os.getenv("DATABASE_PATH", "attendance.db")
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

def cloud_ready():
    return bool(os.getenv("TURSO_DATABASE_URL") and os.getenv("TURSO_AUTH_TOKEN"))

def query(sql, args=()):
    if cloud_ready():
        url = os.environ["TURSO_DATABASE_URL"].strip().replace("libsql://", "https://", 1)
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".turso.io"):
            raise ValueError("Invalid Turso endpoint")
        values = [{"type":"null"} if x is None else {"type":"integer","value":str(x)} if isinstance(x,int) else {"type":"text","value":str(x)} for x in args]
        payload = {"requests":[{"type":"execute","stmt":{"sql":sql,"args":values}},{"type":"close"}]}
        req = urllib.request.Request(url.rstrip("/")+"/v2/pipeline", data=json.dumps(payload).encode(), headers={"Content-Type":"application/json","Authorization":"Bearer "+os.environ["TURSO_AUTH_TOKEN"].strip()})
        with urllib.request.urlopen(req, timeout=15) as response:
            result = json.load(response)["results"][0]
        if result["type"] != "ok":
            raise RuntimeError("Database statement failed")
        return [tuple(v.get("value") for v in row) for row in result["response"]["result"].get("rows",[])]
    if os.getenv("VERCEL"):
        raise RuntimeError("Cloud storage not configured")
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(sql,args).fetchall()

def today_sa():
    return datetime.now(ZoneInfo("Asia/Riyadh")).date()

# Original MIT project adapted for durable cloud storage.
def init_db():
    query("""CREATE TABLE IF NOT EXISTS punches (
        sn TEXT NOT NULL, pin TEXT NOT NULL, ts TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT '', verify TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(sn,pin,ts,status,verify))""")
    query("""CREATE TABLE IF NOT EXISTS terminals (
        sn TEXT PRIMARY KEY, last_seen TEXT NOT NULL)""")
    query("""CREATE TABLE IF NOT EXISTS staff (
        pin TEXT PRIMARY KEY, name TEXT NOT NULL, department TEXT NOT NULL DEFAULT '')""")
    query("CREATE INDEX IF NOT EXISTS punches_ts ON punches(ts,pin)")
    query("CREATE TABLE IF NOT EXISTS zig_branches (name TEXT PRIMARY KEY)")
    query("CREATE TABLE IF NOT EXISTS zig_companies (id TEXT PRIMARY KEY, name_ar TEXT NOT NULL, name_en TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_company_logos (company_id TEXT PRIMARY KEY, png_base64 TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_branch_company (branch TEXT PRIMARY KEY, company_id TEXT NOT NULL, display_name TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_device_network (sn TEXT PRIMARY KEY, ip TEXT NOT NULL, port TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_shifts (name TEXT PRIMARY KEY, starts TEXT NOT NULL, ends TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_assignments (pin TEXT PRIMARY KEY, branch TEXT NOT NULL DEFAULT '', shift TEXT NOT NULL DEFAULT '')")
    query("CREATE TABLE IF NOT EXISTS zig_leaves (id TEXT PRIMARY KEY, pin TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT NOT NULL, kind TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_devices (sn TEXT PRIMARY KEY, name TEXT NOT NULL, branch TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_device_protocol (sn TEXT PRIMARY KEY, protocol TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_company_users (username TEXT PRIMARY KEY, company_id TEXT NOT NULL, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)")
    query("CREATE TABLE IF NOT EXISTS zig_company_roles (username TEXT PRIMARY KEY, role TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_company_attempts (bucket INTEGER PRIMARY KEY, count INTEGER NOT NULL)")
    query("""CREATE TABLE IF NOT EXISTS zig_scoped_staff (
        company TEXT NOT NULL, pin TEXT NOT NULL, branch TEXT NOT NULL,
        name TEXT NOT NULL, department TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(company,pin))""")
    query("""CREATE TABLE IF NOT EXISTS zig_subscriptions (
        company TEXT PRIMARY KEY, plan TEXT NOT NULL, expires TEXT NOT NULL,
        max_employees INTEGER NOT NULL CHECK(max_employees>=0),
        max_devices INTEGER NOT NULL CHECK(max_devices>=0), active INTEGER NOT NULL)""")
    query("""CREATE TABLE IF NOT EXISTS zig_registration_requests (
        id TEXT PRIMARY KEY, company TEXT NOT NULL, branch TEXT NOT NULL,
        kind TEXT NOT NULL, ident TEXT NOT NULL, name TEXT NOT NULL,
        department TEXT NOT NULL, protocol TEXT NOT NULL)""")
    query("""CREATE TRIGGER IF NOT EXISTS zig_register_employee_v1
        AFTER INSERT ON zig_registration_requests WHEN NEW.kind='employee'
        BEGIN
          SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM zig_branch_company WHERE branch=NEW.branch AND company_id=NEW.company)
            OR EXISTS (SELECT 1 FROM staff WHERE pin=NEW.ident)
            OR EXISTS (SELECT 1 FROM zig_assignments WHERE pin=NEW.ident)
            OR EXISTS (SELECT 1 FROM punches WHERE pin=NEW.ident)
            THEN RAISE(ABORT,'Registration rejected') END;
          INSERT INTO staff(pin,name,department) VALUES (NEW.ident,NEW.name,NEW.department);
          INSERT INTO zig_assignments(pin,branch,shift) VALUES (NEW.ident,NEW.branch,'');
        END""")
    query("""CREATE TRIGGER IF NOT EXISTS zig_register_device_v1
        AFTER INSERT ON zig_registration_requests WHEN NEW.kind='device'
        BEGIN
          SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM zig_branch_company WHERE branch=NEW.branch AND company_id=NEW.company)
            OR EXISTS (SELECT 1 FROM zig_devices WHERE sn=NEW.ident)
            OR EXISTS (SELECT 1 FROM terminals WHERE sn=NEW.ident)
            OR EXISTS (SELECT 1 FROM punches WHERE sn=NEW.ident)
            OR EXISTS (SELECT 1 FROM zig_device_protocol WHERE sn=NEW.ident)
            OR EXISTS (SELECT 1 FROM zig_device_network WHERE sn=NEW.ident)
            THEN RAISE(ABORT,'Registration rejected') END;
          INSERT INTO zig_devices(sn,name,branch) VALUES (NEW.ident,NEW.name,NEW.branch);
          INSERT INTO zig_device_protocol(sn,protocol) VALUES (NEW.ident,NEW.protocol);
        END""")
    query("""CREATE TRIGGER IF NOT EXISTS zig_quota_scoped_v1 BEFORE INSERT ON zig_scoped_staff
        WHEN EXISTS (SELECT 1 FROM zig_subscriptions q WHERE q.company=NEW.company AND
        (q.active=0 OR (q.expires<>'' AND q.expires<date('now','+3 hours')) OR
        (q.max_employees>0 AND q.max_employees <=
        (SELECT COUNT(*) FROM zig_scoped_staff WHERE company=NEW.company)+
        (SELECT COUNT(*) FROM zig_assignments a JOIN staff s ON s.pin=a.pin JOIN zig_branch_company b ON b.branch=a.branch WHERE b.company_id=NEW.company))))
        BEGIN SELECT RAISE(ABORT,'Employee quota or subscription'); END""")
    query("""CREATE TRIGGER IF NOT EXISTS zig_quota_registration_v1 BEFORE INSERT ON zig_registration_requests
        WHEN EXISTS (SELECT 1 FROM zig_subscriptions q WHERE q.company=NEW.company AND
        (q.active=0 OR (q.expires<>'' AND q.expires<date('now','+3 hours')) OR
        (NEW.kind='employee' AND q.max_employees>0 AND q.max_employees <=
        (SELECT COUNT(*) FROM zig_scoped_staff WHERE company=NEW.company)+
        (SELECT COUNT(*) FROM zig_assignments a JOIN staff s ON s.pin=a.pin JOIN zig_branch_company b ON b.branch=a.branch WHERE b.company_id=NEW.company)) OR
        (NEW.kind='device' AND q.max_devices>0 AND q.max_devices <=
        (SELECT COUNT(*) FROM zig_devices d JOIN zig_branch_company b ON b.branch=d.branch WHERE b.company_id=NEW.company))))
        BEGIN SELECT RAISE(ABORT,'Registration quota or subscription'); END""")
    query("CREATE TABLE IF NOT EXISTS zig_gateway_keys (sn TEXT PRIMARY KEY, token_hash TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_audit (id TEXT PRIMARY KEY, company TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL, ts TEXT NOT NULL)")
    query("""CREATE TABLE IF NOT EXISTS zig_mobile_accounts (
        company TEXT NOT NULL,pin TEXT NOT NULL,password_hash TEXT NOT NULL,active INTEGER NOT NULL,
        PRIMARY KEY(company,pin))""")
    query("""CREATE TABLE IF NOT EXISTS zig_mobile_sites (
        company TEXT NOT NULL,branch TEXT NOT NULL,lat TEXT NOT NULL,lon TEXT NOT NULL,radius INTEGER NOT NULL,
        PRIMARY KEY(company,branch))""")
    query("""CREATE TABLE IF NOT EXISTS zig_mobile_events (
        id TEXT PRIMARY KEY,company TEXT NOT NULL,pin TEXT NOT NULL,branch TEXT NOT NULL,
        ts TEXT NOT NULL,kind TEXT NOT NULL,distance INTEGER NOT NULL,accuracy INTEGER NOT NULL,
        UNIQUE(company,pin,ts))""")
    query("CREATE TABLE IF NOT EXISTS zig_mobile_attempts (bucket INTEGER PRIMARY KEY,count INTEGER NOT NULL)")
    query("""CREATE TABLE IF NOT EXISTS zig_company_shifts (
        id TEXT PRIMARY KEY, company TEXT NOT NULL,name TEXT NOT NULL,starts TEXT NOT NULL,ends TEXT NOT NULL,
        UNIQUE(company,name))""")
    query("""CREATE TABLE IF NOT EXISTS zig_company_schedules (
        company TEXT NOT NULL,pin TEXT NOT NULL,shift TEXT NOT NULL,PRIMARY KEY(company,pin))""")
    query("""CREATE TABLE IF NOT EXISTS zig_company_leaves (
        id TEXT PRIMARY KEY,company TEXT NOT NULL,pin TEXT NOT NULL,starts TEXT NOT NULL,ends TEXT NOT NULL,kind TEXT NOT NULL)""")
    query("""CREATE TABLE IF NOT EXISTS zig_schedule_history (
        company TEXT NOT NULL,pin TEXT NOT NULL,effective TEXT NOT NULL,shift TEXT NOT NULL,
        PRIMARY KEY(company,pin,effective))""")
    query("""CREATE TABLE IF NOT EXISTS zig_shift_versions (
        id TEXT PRIMARY KEY,company TEXT NOT NULL,name TEXT NOT NULL,starts TEXT NOT NULL,ends TEXT NOT NULL)""")
    query("""INSERT OR IGNORE INTO zig_shift_versions SELECT id,company,name,starts,ends FROM zig_company_shifts""")
    query("""INSERT OR IGNORE INTO zig_schedule_history SELECT company,pin,'0001-01-01',shift FROM zig_company_schedules""")
    query("""CREATE TABLE IF NOT EXISTS zig_company_holidays (
        company TEXT NOT NULL,day TEXT NOT NULL,name TEXT NOT NULL,PRIMARY KEY(company,day))""")
    query("""CREATE TABLE IF NOT EXISTS zig_archives (
        company TEXT NOT NULL,kind TEXT NOT NULL,ident TEXT NOT NULL,day TEXT NOT NULL,
        PRIMARY KEY(company,kind,ident))""")
    query("""CREATE TABLE IF NOT EXISTS zig_login_limits (
        scope TEXT NOT NULL,bucket INTEGER NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(scope,bucket))""")
    query("""CREATE TABLE IF NOT EXISTS zig_push_subscriptions (
        endpoint TEXT PRIMARY KEY,company TEXT NOT NULL,pin TEXT NOT NULL,p256dh TEXT NOT NULL,auth TEXT NOT NULL)""")
    query("CREATE TABLE IF NOT EXISTS zig_admin (id INTEGER PRIMARY KEY, password_hash TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_login_attempts (bucket INTEGER PRIMARY KEY, count INTEGER NOT NULL)")

_initialized = False
@app.before_request
def protect_routes():
    global _initialized
    if request.path=="/mobile/sw.js" and request.method=="GET": return None
    if os.getenv("VERCEL") and not cloud_ready():
        return Response("ZIGTech setup pending: configure Turso.",503)
    secret = os.getenv("ZIGTECH_ADMIN_PASSWORD","")
    device_request = request.path.startswith("/iclock/")
    gateway_request = request.path in ("/api/gateway/events","/api/gateway/roster")
    tenant_request = request.path in ("/company/login","/company","/company/logout","/company/export","/company/monthly.xlsx","/company/manage","/company/print","/company/audit","/company/mobile","/company/alerts","/company/schedules","/company/archives")
    mobile_request = request.path in ("/mobile/login","/mobile","/mobile/punch","/mobile/logout","/mobile/push")
    if tenant_request or mobile_request:
        if request.method == "POST" and (not session.get("csrf") or not hmac.compare_digest(str(session["csrf"]),str(request.form.get("csrf","")))): abort(403)
    elif gateway_request:
        authorization=request.headers.get("Authorization","")
        if not authorization.startswith("Bearer ") or len(authorization)>512: abort(403)
        if os.getenv("VERCEL") and not request.is_secure and request.headers.get("X-Forwarded-Proto") != "https": abort(403)
    elif device_request:
        if os.getenv("ZIGTECH_DEVICE_TEST_MODE") != "1":
            abort(503)
        if os.getenv("VERCEL") and not request.is_secure and request.headers.get("X-Forwarded-Proto") != "https":
            abort(403)
    else:
        if len(secret) < 8:
            return Response("Configure ZIGTECH_ADMIN_PASSWORD (8+ characters).",503)
        if request.path == "/login" and request.method == "GET":
            return None
        if request.path != "/login" and not session.get("admin"):
            return redirect(url_for("login"))
        if request.method == "POST" and not hmac.compare_digest(str(session.get("csrf","")),str(request.form.get("csrf",""))) :
            abort(403)
        if request.method == "POST" and not session.get("csrf"):
            abort(403)
    if not _initialized:
        try:
            init_db()
            _initialized = True
        except urllib.error.HTTPError as exc:
            app.logger.error("Turso initialization HTTP status: %s", exc.code)
            hint = "Check database URL and database auth token." if exc.code in (401, 403, 404) else "Database service returned an HTTP error."
            return Response("Database setup failed (HTTP %s). %s" % (exc.code, hint), 503, mimetype="text/plain")
        except ValueError:
            app.logger.error("Turso initialization: invalid endpoint or response")
            return Response("Database setup failed: check TURSO_DATABASE_URL and database response.", 503, mimetype="text/plain")
        except (urllib.error.URLError, TimeoutError):
            app.logger.error("Turso initialization: network connection failed")
            return Response("Database setup failed: connection unavailable.", 503, mimetype="text/plain")
        except Exception as exc:
            app.logger.error("Turso initialization failed: %s", type(exc).__name__)
            return Response("Database setup failed: schema or database response error. Check runtime logs.", 503, mimetype="text/plain")
    if gateway_request:
        payload=request.get_json(silent=True) if request.method=="POST" else None
        sn=payload.get("serial") if isinstance(payload,dict) else request.args.get("serial","")
        if not isinstance(sn,str) or not 1<=len(sn)<=100: abort(400)
        if device_archived(sn): abort(403)
        supplied=authorization[7:]
        keys=query("SELECT token_hash FROM zig_gateway_keys WHERE sn=?",(sn,))
        if keys:
            if not hmac.compare_digest(keys[0][0],hashlib.sha256(supplied.encode()).hexdigest()): abort(403)
        else:
            key=os.getenv("ZIGTECH_GATEWAY_TOKEN","")
            if request.path=="/api/gateway/roster" or query("SELECT 1 FROM zig_device_protocol WHERE sn=? AND protocol='ADMS'",(sn,)) or len(key)<32 or not hmac.compare_digest(supplied.encode(),key.encode()): abort(403)
    elif device_request:
        allowed = {x.strip() for x in os.getenv("ZIGTECH_DEVICE_SERIALS","").split(",") if x.strip()}
        allowed.update(x[0] for x in query("SELECT sn FROM zig_devices"))
        if request.args.get("SN","") not in allowed:
            abort(403)
        if device_archived(request.args["SN"]): abort(403)
        protocol = query("SELECT protocol FROM zig_device_protocol WHERE sn=?", (request.args["SN"],))
        if protocol and protocol[0][0] != "ADMS": abort(403)
    elif mobile_request:
        if request.path!="/mobile/login":
            if not 0<=time.time()-session.get("mobile_issued",0)<=43200:
                session.clear()
                return redirect("/mobile/login")
            row=query("SELECT password_hash FROM zig_mobile_accounts WHERE company=? AND pin=? AND active=1",(session.get("mobile_company",""),session.get("mobile_pin","")))
            if not row or session.get("mobile_version")!=hashlib.sha256(row[0][0].encode()).hexdigest():
                session.clear()
                return redirect("/mobile/login")
    elif tenant_request:
        if request.path != "/company/login":
            user = query("SELECT company_id,password_hash FROM zig_company_users WHERE username=? AND active=1",(session.get("company_user",""),))
            if not user or session.get("company_version") != hashlib.sha256(user[0][1].encode()).hexdigest() or session.get("company_id") != user[0][0]:
                session.clear()
                return redirect("/company/login")
    elif not gateway_request and request.path != "/login":
        if session.get("version") != admin_version():
            session.clear()
            return redirect(url_for("login"))

@app.after_request
def no_cache(response):
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["Permissions-Policy"]="geolocation=(self), camera=(self), microphone=()"
    if request.is_secure or os.getenv("VERCEL"): response.headers["Strict-Transport-Security"]="max-age=31536000"
    return response

def device_status(seen,now=None):
    if not seen or seen=="—" or seen=="لم يتصل": return "Never connected"
    try:
        current=now or datetime.now(ZoneInfo("Asia/Riyadh")).replace(tzinfo=None)
        age=(current-datetime.fromisoformat(seen)).total_seconds()
        return "Online" if 0<=age<=300 else "Offline"
    except (ValueError,TypeError): return "Unknown"

def audit_event(company,action,target):
    query("INSERT INTO zig_audit VALUES (?,?,?,?,?,?)",(secrets.token_hex(16),company,session.get("company_user","admin"),action,target,datetime.now(ZoneInfo("Asia/Riyadh")).isoformat(timespec="seconds")))

def heartbeat(sn):
    query("INSERT INTO terminals(sn,last_seen) VALUES (?,?) ON CONFLICT(sn) DO UPDATE SET last_seen=excluded.last_seen WHERE terminals.last_seen < excluded.last_seen",
          (sn,datetime.now(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d %H:%M")))

@app.route("/iclock/cdata",methods=["GET","POST"])
def receive_cdata():
    sn=request.args["SN"]
    try:
        heartbeat(sn)
        if request.method=="GET":
            return Response("OK",mimetype="text/plain")
        if request.args.get("table")!="ATTLOG":
            return Response("Unsupported table",400)
        rows=[]
        for line in request.get_data(as_text=True).splitlines():
            if not line.strip(): continue
            p=line.split("\t")
            if len(p)<2 or not p[0].strip() or len(p[0])>64:
                return Response("Invalid record",400)
            ts=datetime.strptime(p[1].strip(),"%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
            rows.append((sn,p[0].strip(),ts,p[2].strip()[:16] if len(p)>2 else "",p[3].strip()[:16] if len(p)>3 else ""))
        for i in range(0,len(rows),50):
            chunk=rows[i:i+50]
            query("INSERT OR IGNORE INTO punches(sn,pin,ts,status,verify) VALUES "+",".join(["(?,?,?,?,?)"]*len(chunk)),tuple(v for row in chunk for v in row))
        return Response("OK",mimetype="text/plain")
    except ValueError:
        return Response("Invalid timestamp",400)
    except Exception:
        return Response("Storage temporarily unavailable",503)

@app.route("/iclock/getrequest",methods=["GET","POST"])
def get_request():
    heartbeat(request.args["SN"])
    return Response("OK",mimetype="text/plain")

@app.get("/api/gateway/roster")
def gateway_roster():
    sn=request.args.get("serial","")
    device=query("SELECT d.branch FROM zig_devices d JOIN zig_device_protocol p ON p.sn=d.sn WHERE d.sn=? AND p.protocol IN ('ISAPI','ISUP','ADMS')",(sn,))
    if not device: abort(403)
    branch=device[0][0]
    if not branch: abort(403)
    rows=query("""SELECT s.pin,s.name FROM staff s JOIN zig_assignments a ON a.pin=s.pin WHERE a.branch=?
        UNION ALL SELECT s.pin,s.name FROM zig_scoped_staff s JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=s.company WHERE s.branch=? ORDER BY 1""",(branch,branch))
    return jsonify(serial=sn,employees=[{"employee_id":pin,"name":name} for pin,name in rows if not query("""SELECT 1 FROM zig_archives a JOIN zig_branch_company b ON b.company_id=a.company WHERE b.branch=? AND a.kind='employee' AND a.ident=? AND a.day<=?""",(branch,pin,today_sa().isoformat()))])

@app.post("/api/gateway/events")
def gateway_events():
    # Trusted gateway contract; this is not a native ISUP listener.
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict): abort(400)
    sn = payload.get("serial")
    events = payload.get("events")
    if not isinstance(sn, str) or not 1 <= len(sn) <= 100 or not isinstance(events, list) or len(events) > 100: abort(400)
    device = query("SELECT p.protocol,d.branch FROM zig_devices d JOIN zig_device_protocol p ON p.sn=d.sn WHERE d.sn=?", (sn,))
    if not device or device[0][0] not in ("ISUP","ISAPI","ADMS"): abort(403)
    rows = []
    try:
        for event in events:
            if not isinstance(event, dict): abort(400)
            pin = event.get("employee_id")
            stamp = event.get("timestamp")
            if not isinstance(pin,str) or not 1 <= len(pin) <= 64 or not isinstance(stamp,str): abort(400)
            dt = datetime.fromisoformat(stamp.replace("Z","+00:00"))
            if dt.tzinfo is None: abort(400)
            ts = dt.astimezone(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d %H:%M:%S")
            if not query("""SELECT 1 FROM zig_assignments WHERE pin=? AND branch=?
                UNION ALL SELECT 1 FROM zig_scoped_staff s JOIN zig_branch_company b
                ON b.branch=s.branch AND b.company_id=s.company WHERE s.pin=? AND s.branch=?""",
                (pin,device[0][1],pin,device[0][1])): abort(400)
            rows.append((sn,pin,ts,"","ZK_GATEWAY" if device[0][0]=="ADMS" else "HIKVISION"))
    except (ValueError,OverflowError):
        abort(400)
    for i in range(0,len(rows),50):
        chunk=rows[i:i+50]
        query("INSERT OR IGNORE INTO punches(sn,pin,ts,status,verify) VALUES "+",".join(["(?,?,?,?,?)"]*len(chunk)),tuple(v for row in chunk for v in row))
    heartbeat(sn)
    return jsonify(ok=True, processed=len(rows))

@app.route("/api/devices")
def devices():
    return jsonify([{"serial":sn,"last_seen":seen,"status":device_status(seen)} for sn,seen in query("SELECT sn,last_seen FROM terminals ORDER BY sn")])

def records(day, company=None):
    date.fromisoformat(day)
    rows=query("""WITH employees AS (
        SELECT s.pin,s.name,s.department,COALESCE(a.branch,'') branch,COALESCE(cs.id,a.shift,'') shift,'legacy' source
        FROM staff s LEFT JOIN zig_assignments a ON a.pin=s.pin
        LEFT JOIN zig_branch_company b ON b.branch=a.branch
        LEFT JOIN zig_schedule_history sc ON sc.company=b.company_id AND sc.pin=s.pin AND sc.effective=(SELECT MAX(h.effective) FROM zig_schedule_history h WHERE h.company=b.company_id AND h.pin=s.pin AND h.effective<=?)
        LEFT JOIN zig_shift_versions cs ON cs.id=sc.shift AND cs.company=sc.company
        UNION ALL SELECT s.pin,s.name,s.department,s.branch,COALESCE(cs.id,''),'scoped'
        FROM zig_scoped_staff s JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=s.company
        LEFT JOIN zig_schedule_history sc ON sc.company=s.company AND sc.pin=s.pin AND sc.effective=(SELECT MAX(h.effective) FROM zig_schedule_history h WHERE h.company=s.company AND h.pin=s.pin AND h.effective<=?)
        LEFT JOIN zig_shift_versions cs ON cs.id=sc.shift AND cs.company=sc.company
    ), events AS (
        SELECT p.pin,p.ts,d.branch FROM punches p JOIN zig_devices d ON d.sn=p.sn
        UNION ALL SELECT m.pin,m.ts,m.branch FROM zig_mobile_events m
        JOIN zig_branch_company b ON b.branch=m.branch AND b.company_id=m.company
    ), daily AS (
        SELECT e.pin,e.name,e.department,e.branch,e.shift,e.source,MIN(p.ts) first,MAX(p.ts) last
        FROM employees e LEFT JOIN (SELECT name,starts,ends FROM zig_shifts UNION ALL SELECT id,starts,ends FROM zig_shift_versions) z ON z.name=e.shift
        LEFT JOIN events p ON p.pin=e.pin AND p.branch=e.branch AND e.branch<>''
          AND p.ts>=CASE WHEN z.ends<z.starts THEN datetime(? || ' ' || z.starts,'-4 hours') ELSE ? END
          AND p.ts<CASE WHEN z.ends<z.starts THEN datetime(? || ' ' || z.starts,'+20 hours') ELSE ? END
        WHERE (? IS NULL OR EXISTS (SELECT 1 FROM zig_branch_company b WHERE b.branch=e.branch AND b.company_id=?))
        AND NOT EXISTS (SELECT 1 FROM zig_archives a JOIN zig_branch_company b ON b.company_id=a.company AND b.branch=e.branch WHERE a.kind='employee' AND a.ident=e.pin AND a.day<=?)
        GROUP BY e.pin,e.name,e.department,e.branch,e.shift,e.source
    )
    SELECT pin,name,department,first,last,branch,shift,source FROM daily ORDER BY branch,pin""",(day,day,day,day+" 00:00:00",day,day+" 23:59:59~",company,company,day))
    return [{"pin":p,"name":n,"dept":d,"time_in":a[11:] if a else "--:--","time_out":b[11:] if b and b!=a else "--:--","status":"Present" if a else "Absent","branch":branch,"shift":shift,"source":source,"first_ts":a,"last_ts":b if b!=a else None} for p,n,d,a,b,branch,shift,source in rows]

@app.route("/api/report")
def api_report():
    day=request.args.get("date",today_sa().isoformat())
    try: rows=records(day)
    except ValueError: abort(400)
    present=sum(r["status"]=="Present" for r in rows)
    return jsonify(date=day,total_employees=len(rows),present=present,absent=len(rows)-present,records=rows)

def csv_safe(value):
    value=str(value)
    return "'"+value if value.lstrip().startswith(("=","+","-","@")) else value

def export_days(days, filename):
    si=StringIO()
    si.write("\ufeff")
    cw=csv.writer(si,delimiter=";")
    cw.writerow(["Date","ID","Employee","Department","Branch","Clock In","Clock Out","Status"])
    for day in days:
        for r in records(day):
            cw.writerow([csv_safe(v) for v in [day,r["pin"],r["name"],r["dept"],r["branch"],r["time_in"],r["time_out"],r["status"]]])
    return Response(si.getvalue(),mimetype="text/csv",headers={"Content-Disposition":f'attachment; filename="{filename}"'})

@app.route("/api/export")
def api_export():
    try: day=date.fromisoformat(request.args.get("date",today_sa().isoformat())).isoformat()
    except ValueError: abort(400)
    return export_days([day],f"attendance-{day}.csv")

@app.route("/api/export_month")
def api_export_month():
    try:
        month=request.args.get("month",today_sa().strftime("%Y-%m"))
        first=date.fromisoformat(month+"-01")
        days=[date(first.year,first.month,d).isoformat() for d in range(1,calendar.monthrange(first.year,first.month)[1]+1)]
    except ValueError: abort(400)
    return export_days(days,f"attendance-{first:%Y-%m}.csv")


# ZIGTech administration UI. Additive schema; existing raw punches are retained.
def admin_hash():
    rows=query("SELECT password_hash FROM zig_admin WHERE id=1")
    if not rows:
        query("INSERT OR IGNORE INTO zig_admin(id,password_hash) VALUES (1,?)",
              (generate_password_hash(os.environ["ZIGTECH_ADMIN_PASSWORD"]),))
        rows=query("SELECT password_hash FROM zig_admin WHERE id=1")
    return rows[0][0]

def admin_version():
    return hashlib.sha256(admin_hash().encode()).hexdigest()

def csrf():
    if not session.get("csrf"):
        session["csrf"]=secrets.token_urlsafe(32)
    return session["csrf"]

STYLE = """
:root{--navy:#101a3a;--navy2:#202d59;--ink:#17213d;--orange:#ff8a4c;--teal:#32c6b4;--purple:#7a72ec;--muted:#76809b;--line:#e8eaf2;--bg:#f5f6fb;--white:#fff}
*{box-sizing:border-box}html{min-height:100%;background:var(--bg)}body{margin:0;background:radial-gradient(ellipse at 82% -8%,#e7e9ff 0,transparent 36%),var(--bg);color:var(--ink);font:15px/1.7 'Cairo',Tahoma,Arial,sans-serif}
a{text-decoration:none;color:inherit}button,input,select{font:inherit}button{cursor:pointer}
.layout{display:grid;grid-template-columns:258px minmax(0,1fr);min-height:100vh}
aside{background:linear-gradient(175deg,#111a3a 0%,#1c2951 58%,#243567 100%);color:white;padding:25px 17px;position:sticky;top:0;height:100vh;overflow:auto;box-shadow:8px 0 32px #17254d14}
.brand{font-size:24px;font-weight:800;letter-spacing:.4px;display:flex;align-items:center;gap:8px}.brand b{color:var(--orange)}aside>.brand{padding:4px 12px 0}aside>small{display:block;color:#aeb9d6;padding:0 12px 24px;font-size:11px;letter-spacing:1.2px}
aside details{border-top:1px solid #ffffff1c;padding-top:13px}aside summary{display:none}aside nav{display:grid;gap:7px}aside a{display:flex;align-items:center;min-height:44px;padding:10px 14px;border-radius:12px;margin:0;color:#d5def2;transition:.18s;background:transparent}aside a:before{content:"";width:7px;height:7px;border-radius:50%;background:#68759e;margin-inline-end:12px;transition:.18s}aside a:hover,aside a.active{background:linear-gradient(90deg,#ffffff1c,#ffffff0b);color:#fff;box-shadow:inset -3px 0 var(--orange)}aside a.active:before{background:var(--orange);box-shadow:0 0 14px #ff8a4c}
main{min-width:0;padding:28px clamp(18px,3.4vw,50px) 24px;max-width:1700px;width:100%;margin:auto}
header{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;border:1px solid #e9eaf3;background:#ffffffc9;backdrop-filter:blur(12px);padding:15px 20px;margin-bottom:22px;border-radius:18px;box-shadow:0 8px 26px #26325a0a}
header small{color:var(--muted);font-size:12px}h1,h2,p{margin:0 0 10px}h1{font-size:clamp(22px,2.1vw,30px);line-height:1.35}h2{font-size:17px}.panel{background:var(--white);border:1px solid var(--line);border-radius:18px;padding:22px;margin:18px 0;box-shadow:0 9px 28px #2029500a}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:15px}.kpi{position:relative;overflow:hidden;background:white;border:1px solid var(--line);border-radius:18px;padding:19px;box-shadow:0 9px 25px #2029500b}.kpi:after{content:"";position:absolute;inset:auto -22px -38px auto;width:105px;height:105px;border-radius:50%;background:var(--bubble,#f0efff)}.kpi:nth-child(1){--bubble:#e9e9ff}.kpi:nth-child(2){--bubble:#dff8f2}.kpi:nth-child(3){--bubble:#fff0e7}.kpi:nth-child(4){--bubble:#e7f2ff}.kpi small{display:block;color:var(--muted);font-size:13px}.kpi strong{font-size:clamp(26px,3vw,36px);display:block;color:var(--navy);line-height:1.3;margin-top:8px;position:relative;z-index:1}
form.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:13px;align-items:end}label{display:block;font-size:13px;font-weight:700;color:#46516e}input,select{width:100%;min-width:0;border:1px solid #dce1ed;border-radius:11px;padding:11px 13px;background:#fff;color:var(--ink);margin-top:6px;outline:0;transition:.15s}input:focus,select:focus{border-color:#817bf2;box-shadow:0 0 0 3px #817bf21c}
button,.btn{display:inline-flex;justify-content:center;align-items:center;gap:7px;background:linear-gradient(135deg,#ff8a4c,#ff6d66);color:white;border:0;border-radius:11px;padding:11px 17px;font-weight:800;box-shadow:0 7px 15px #ff80512b;transition:.18s}button:hover,.btn:hover{transform:translateY(-1px);filter:saturate(1.08)}.secondary{background:var(--navy2);box-shadow:none}.outline{background:white;color:var(--navy);border:1px solid var(--line);box-shadow:none}
.table{overflow:auto;border:1px solid var(--line);border-radius:14px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:start;padding:13px 15px;border-bottom:1px solid #eef0f5}th{background:#f5f6fb;color:#59637f;font-size:12px}tr:last-child td{border-bottom:0}tr:hover td{background:#fbfbfe}
.notice{padding:13px 16px;border-radius:12px;background:#fff5ec;border:1px solid #ffd7bd;margin:0 0 14px;color:#87451f}.status{font-weight:bold}.foot{margin-top:26px;color:#858da5;font-size:12px;text-align:center}
.dashboard-hero{display:flex;align-items:center;justify-content:space-between;gap:20px;min-height:190px;padding:24px 30px;border-radius:22px;color:white;background:linear-gradient(115deg,#202b5a 5%,#414a91 60%,#7770dc);position:relative;overflow:hidden;box-shadow:0 16px 38px #30396c24}.dashboard-hero:after{content:"";position:absolute;width:260px;height:260px;border-radius:50%;border:1px solid #ffffff20;inset:-120px auto auto -25px;box-shadow:0 0 0 24px #ffffff08,0 0 0 50px #ffffff06}.dashboard-hero h2{font-size:24px;margin-bottom:6px}.dashboard-hero p{color:#dce2ff;max-width:500px;margin:0}.dashboard-hero .art{width:min(36%,270px);min-width:145px;position:relative;z-index:1}.hero-copy{position:relative;z-index:1}.hero-tag{display:inline-flex;background:#ffffff20;padding:5px 11px;border-radius:20px;color:#fff;font-size:11px;margin-bottom:9px}
.login-wrap{min-height:100vh;display:grid;grid-template-columns:minmax(0,1.1fr) minmax(360px,.9fr);align-items:center;gap:clamp(24px,7vw,100px);padding:6vw clamp(22px,9vw,150px);background:radial-gradient(ellipse at 10% 80%,#e4e5ff 0,transparent 45%),var(--bg)}.login-side{padding:20px 0}.login-side .brand{font-size:30px;margin-bottom:30px}.login-side h1{font-size:clamp(32px,4vw,49px);max-width:610px;margin-bottom:14px;color:var(--navy)}.login-side p{font-size:17px;color:#67718f;max-width:510px}.login-art{width:min(100%,520px);height:auto;display:block;margin-top:10px;filter:drop-shadow(0 20px 25px #37417922)}
.login{width:100%;max-width:460px;justify-self:center;padding:38px;background:white;border:1px solid var(--line);border-radius:24px;box-shadow:0 22px 65px #26315d16}.login .brand{font-size:26px}.login>small{color:var(--muted);letter-spacing:1px}.login h1{margin-top:18px}.login p{color:var(--muted)}.login label{margin-top:17px}.login button{width:100%;margin-top:23px;padding:13px}.login .foot{margin-top:24px}
@media(max-width:1050px){.layout{grid-template-columns:220px minmax(0,1fr)}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.login-wrap{padding:5vw}}
@media(max-width:760px){.layout{grid-template-columns:1fr}aside{height:auto;position:relative;padding:13px 15px;overflow:visible}aside>.brand{padding:0 5px;font-size:21px}aside>small{padding:0 6px 10px}aside details{border:0;padding:0}aside summary{display:block;list-style:none;font-size:12px;color:#c8d1e8;padding:8px 5px}aside summary::-webkit-details-marker{display:none}aside nav{display:flex;overflow:auto;gap:6px;padding:2px 0 7px}aside a{min-height:39px;white-space:nowrap;padding:8px 11px;font-size:12px}aside a:before{display:none}main{padding:14px}.cards{gap:10px}.kpi{padding:14px;border-radius:14px}.panel{padding:15px;margin:13px 0;border-radius:15px}header{padding:12px 14px;margin-bottom:14px}.dashboard-hero{padding:20px;min-height:160px}.dashboard-hero h2{font-size:20px}.dashboard-hero .art{width:34%;min-width:115px}.login-wrap{grid-template-columns:1fr;gap:18px;padding:24px 15px}.login-side{text-align:center;padding:8px 0}.login-side .brand{justify-content:center;margin-bottom:14px;font-size:24px}.login-side h1{font-size:27px;margin:0 auto 8px}.login-side p{font-size:14px;margin:0 auto}.login-art{width:min(80%,330px);margin:8px auto}.login{max-width:500px;padding:25px 21px}.fields{grid-template-columns:minmax(0,1fr)!important}header h1{font-size:20px}}
@media(max-width:390px){.cards{grid-template-columns:1fr 1fr}.kpi strong{font-size:24px}.dashboard-hero .art{min-width:92px}.dashboard-hero{gap:6px;padding:16px}.dashboard-hero p{font-size:12px}}

"""
STYLE += """
html{min-width:0}body{font-style:normal;line-height:1.7;font-weight:500}body,main,.panel,.cards,.layout{min-width:0} .layout{grid-template-columns:236px minmax(0,1fr)} aside{position:sticky;top:0;height:100dvh;overflow:auto} aside a{font-size:14px;font-weight:600;line-height:1.6;border-inline-start:3px solid transparent} .brand{letter-spacing:0;line-height:1.35} main{padding:32px;max-width:1700px;width:100%;margin:auto;align-self:start} header{margin-bottom:24px} h1{font-size:25px;font-weight:800;overflow-wrap:anywhere} .panel{overflow:hidden;padding:22px;border-radius:10px;box-shadow:0 2px 5px #09233e06} .cards{gap:16px}.kpi{border-top:1px solid var(--line);border-inline-start:3px solid var(--orange);padding:20px}.kpi strong{font-variant-numeric:tabular-nums;line-height:1.4}.kpi small{font-size:13px}.fields{grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))!important} .fields label{min-width:0;overflow-wrap:anywhere} input,select{display:block;margin-top:5px;min-height:44px;font-style:normal} input:focus,select:focus,button:focus-visible,a:focus-visible{outline:2px solid #f26022;outline-offset:2px} button,.btn{min-height:44px;text-align:center;font-size:13px;display:inline-flex;align-items:center;justify-content:center;white-space:normal} .table{max-width:100%;overscroll-behavior-inline:contain} th,td{font-size:13px;line-height:1.6;white-space:nowrap} th{background:#edf2f7;color:#09233e;font-weight:700} tbody tr:nth-child(even){background:#fafbfd} .table tbody tr:hover td{background:#eef4f8} .login-wrap{min-height:100dvh;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.login-side{background:#09233e;color:white;padding:clamp(28px,6vw,90px);display:flex;flex-direction:column;justify-content:center;gap:16px}.login-side h1{font-size:clamp(28px,4vw,48px)}.login-side p{color:#b8ccdc;max-width:470px}.login{width:min(100% - 32px,440px);margin:auto;padding:34px;box-shadow:0 8px 30px #09233e0a}.login .brand{margin-bottom:10px}.login button{display:flex}.foot{overflow-wrap:anywhere}.mobile-nav{display:none}
@media(max-width:850px){.layout{grid-template-columns:minmax(0,1fr)} aside{position:static;height:auto;overflow:visible;padding:14px} aside nav{display:none;flex-direction:column;max-height:60vh;overflow:auto;margin-top:10px} aside details[open] nav{display:flex} .mobile-nav{display:block;cursor:pointer;color:white;font-size:14px;padding:8px 0}main{padding:16px}.panel{padding:14px}.cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.kpi{padding:14px}.kpi strong{font-size:25px}.login-wrap{grid-template-columns:minmax(0,1fr)}.login-side{padding:24px;min-height:180px}.login-side h1{font-size:24px}.login{margin:24px auto}.fields{grid-template-columns:repeat(auto-fit,minmax(min(100%,145px),1fr))!important}}
@media(min-width:851px){aside details>summary{display:none}aside details>nav{display:block!important}}
@media(max-width:420px){main{padding:12px}.panel{padding:10px}.fields{grid-template-columns:minmax(0,1fr)!important}header h1{font-size:20px}.login{padding:22px}.kpi small{font-size:11px}}
"""
SHELL = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#171f44"><title>ZIGTech Time Attends</title><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800&display=swap" rel="stylesheet"><style>{{style|safe}}</style></head><body>
{% if logged %}<div class="layout"><aside><div class="brand"><b>ZIG</b>TECH</div><small>TIME ATTENDS / ADMS</small><details open><summary class="mobile-nav">القائمة الرئيسية / Menu</summary><nav>
{% for key,title in nav %}<a class="{{'active' if page==key else ''}}" href="/?page={{key}}">{{title}}</a>{% endfor %}
</nav></details></aside><main><header><div><small>ZIGTech / {{title}}</small><h1>{{title}}</h1></div><form method="post" action="/logout"><input type="hidden" name="csrf" value="{{token}}"><button class="secondary">تسجيل الخروج</button></form></header>
{% for message in get_flashed_messages() %}<div class="notice">{{message}}</div>{% endfor %}
{% if page == 'dashboard' %}<section class="dashboard-hero"><div class="hero-copy"><span class="hero-tag">منصة إدارة ذكية · ZIGTech</span><h2>متابعة حضور فريقك، بكل وضوح</h2><p>لوحة واحدة لإدارة الشركات والفروع والموظفين وأجهزة البصمة وتقارير الحضور.</p></div><svg class="art" viewBox="0 0 300 190" role="img" aria-label="رسم توضيحي لإدارة الحضور"><defs><linearGradient id="card" x1="0" x2="1"><stop stop-color="#fff" stop-opacity=".96"/><stop offset="1" stop-color="#e9edff"/></linearGradient></defs><rect x="44" y="24" width="212" height="143" rx="18" fill="url(#card)"/><rect x="61" y="43" width="84" height="11" rx="5" fill="#4e5b9b"/><rect x="61" y="65" width="113" height="7" rx="3" fill="#cdd3e9"/><circle cx="213" cy="62" r="22" fill="#d9f5ef"/><path d="M213 49v14l9 5" fill="none" stroke="#26a994" stroke-width="4" stroke-linecap="round"/><rect x="61" y="91" width="177" height="51" rx="11" fill="#f4f5fc"/><circle cx="82" cy="116" r="13" fill="#ffe3d3"/><path d="M76 115c2-7 11-7 13 0v4H76z" fill="#ff8957"/><rect x="103" y="108" width="69" height="6" rx="3" fill="#8992b5"/><rect x="103" y="120" width="47" height="5" rx="2" fill="#c4c9dc"/><rect x="190" y="108" width="34" height="18" rx="9" fill="#d8f4ed"/><path d="m199 117 4 4 8-9" fill="none" stroke="#20a88f" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/><circle cx="40" cy="145" r="24" fill="#ffb08b"/><path d="M22 143c1-15 31-17 36 0v20H22z" fill="#f98455"/><circle cx="40" cy="135" r="9" fill="#ffe2cd"/><circle cx="261" cy="47" r="17" fill="#ffd36e"/><path d="M255 47h12M261 41v12" stroke="#fff" stroke-width="3" stroke-linecap="round"/></svg></section>{% endif %}
{{body|safe}}<div class="foot">تطوير Nader Elsayed · ZIGTech Time Attends · ZKTeco ADMS</div></main></div>
{% else %}<div class="login-wrap"><section class="login-side"><div class="brand"><b>ZIG</b>TECH · YAQOUB</div><h1>إدارة الحضور والانصراف<br>بشكل أوضح وأسهل</h1><p>منصة موحدة لإدارة الموظفين والفروع وأجهزة البصمة والتقارير اليومية والشهرية.</p><svg class="login-art" viewBox="0 0 520 310" role="img" aria-label="رسم توضيحي لمنصة الحضور"><defs><linearGradient id="lg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#6866d9"/><stop offset="1" stop-color="#282f69"/></linearGradient></defs><circle cx="260" cy="157" r="125" fill="#ecebff"/><circle cx="260" cy="157" r="98" fill="url(#lg)"/><circle cx="260" cy="157" r="75" fill="#fff"/><circle cx="260" cy="157" r="62" fill="#f8f8fd"/><path d="M260 115v45l31 19" fill="none" stroke="#ff8056" stroke-width="10" stroke-linecap="round"/><circle cx="260" cy="157" r="8" fill="#ff8056"/><rect x="48" y="90" width="127" height="85" rx="14" fill="#fff" stroke="#e6e7f3"/><circle cx="78" cy="119" r="14" fill="#d9f4ee"/><path d="m72 119 5 5 9-11" fill="none" stroke="#21aa94" stroke-width="3" stroke-linecap="round"/><rect x="101" y="112" width="53" height="6" rx="3" fill="#7c86a7"/><rect x="101" y="125" width="38" height="5" rx="2" fill="#c9cde0"/><rect x="68" y="145" width="85" height="8" rx="4" fill="#ebeefa"/><rect x="344" y="174" width="130" height="91" rx="16" fill="#fff" stroke="#e6e7f3"/><circle cx="378" cy="205" r="15" fill="#ffe3d5"/><path d="M364 209c2-10 24-10 28 0v8h-28z" fill="#ff8957"/><rect x="403" y="199" width="51" height="6" rx="3" fill="#7c86a7"/><rect x="403" y="212" width="38" height="5" rx="2" fill="#c9cde0"/><rect x="365" y="235" width="88" height="9" rx="4" fill="#def5ef"/><path d="m399 239 5 5 10-12" fill="none" stroke="#21aa94" stroke-width="3" stroke-linecap="round"/><circle cx="411" cy="74" r="18" fill="#ffc96c"/><path d="M404 74h14M411 67v14" stroke="#fff" stroke-width="3" stroke-linecap="round"/></svg><p dir="ltr">Workforce management · ADMS cloud</p></section><div class="login"><div class="brand"><b>ZIG</b>TECH</div><small>TIME ATTENDS</small><h1>تسجيل الدخول</h1><p>سجّل دخولك لمتابعة لوحة الإدارة.</p>{% for message in get_flashed_messages() %}<div class="notice">{{message}}</div>{% endfor %}
<form method="post"><input type="hidden" name="csrf" value="{{token}}"><label>اسم المستخدم<input name="username" autocomplete="username" required></label><label>كلمة المرور<input name="password" type="password" autocomplete="current-password" required></label><button>دخول النظام</button></form><div class="foot">تطوير Nader Elsayed</div></div></div>{% endif %}</body></html>"""
NAV=[("dashboard","لوحة التحكم"),("employees","الموظفون"),("companies","الشركات"),("branches","الفروع"),("shifts","الدوام والشيفتات"),("leaves","الإجازات"),("devices","أجهزة البصمة"),("transactions","سجلات البصمة"),("reports","التقارير"),("settings","الإعدادات")]
def shell(page,body="",logged=True):
    return render_template_string(SHELL,style=STYLE,logged=logged,nav=NAV,page=page,title=dict(NAV).get(page,""),body=body,token=csrf())

@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        bucket=int(time.time())//900
        query("DELETE FROM zig_login_attempts WHERE bucket<?",(bucket-2,))
        counts=query("INSERT INTO zig_login_attempts(bucket,count) VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET count=count+1 RETURNING count",(bucket,))
        if int(counts[0][0])>15:
            flash("محاولات كثيرة. حاول بعد انتهاء فترة الحماية.")
            return shell("login",logged=False),429
        if request.form.get("username")=="admin" and check_password_hash(admin_hash(),request.form.get("password","")[:256]):
            query("DELETE FROM zig_login_attempts WHERE bucket=?",(bucket,))
            session.clear()
            session["admin"]=True
            session["version"]=admin_version()
            session.permanent=True
            csrf()
            return redirect("/")
        flash("بيانات الدخول غير صحيحة")
    return shell("login",logged=False)

@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login")

def value(key,limit=120,required=True):
    v=request.form.get(key,"").strip()
    if len(v)>limit or (required and not v):
        raise ValueError("راجع البيانات المدخلة")
    return v

def valid_choice(table,col,v):
    # Table/column names are supplied only by internal code, not request data.
    if v and not query("SELECT 1 FROM "+table+" WHERE "+col+"=?",(v,)):
        raise ValueError("الاختيار غير موجود")

def shift_metrics(day, first, last, starts=None, ends=None):
    result={"hours":"—","late":"—","early":"—","overtime":"—"}
    a=datetime.fromisoformat(first) if first else None
    b=datetime.fromisoformat(last) if last else None
    if a and b and b>a:
        minutes=int((b-a).total_seconds()//60)
        result["hours"]="%d:%02d"%(minutes//60,minutes%60)
    if starts and ends:
        start=datetime.fromisoformat(day+" "+starts)
        end=datetime.fromisoformat(day+" "+ends)
        if end<start: end+=timedelta(days=1)
        if a: result["late"]=str(max(0,int((a-start).total_seconds()//60)))
        if a and b and b>a:
            result["early"]=str(max(0,int((end-b).total_seconds()//60)))
            result["overtime"]=str(max(0,int((b-max(end,a)).total_seconds()//60)))
    return result

def report_rows(day, company=None):
    rows=records(day, company)
    shifts={n:(a,b) for n,a,b in query("SELECT name,starts,ends FROM zig_shifts UNION ALL SELECT id,starts,ends FROM zig_shift_versions")}
    leaves={p for (p,) in query("SELECT DISTINCT pin FROM zig_leaves WHERE starts<=? AND ends>=?",(day,day))}
    company_leaves={(c,p) for c,p in query("SELECT company,pin FROM zig_company_leaves WHERE starts<=? AND ends>=?",(day,day))}
    owners=dict(query("SELECT branch,company_id FROM zig_branch_company"))
    holidays=dict(query("SELECT company,name FROM zig_company_holidays WHERE day=?",(day,)))
    for r in rows:
        r.update(shift_metrics(day,r["first_ts"],r["last_ts"],*shifts.get(r["shift"],(None,None))))
        if r["first_ts"] and not r["last_ts"]: r["status"]="Missing punch"
        if r["status"]=="Absent" and owners.get(r["branch"]) in holidays: r["status"]="Holiday"
        if r["status"]=="Absent" and ((r["source"]=="legacy" and r["pin"] in leaves) or (owners.get(r["branch"]),r["pin"]) in company_leaves): r["status"]="Leave"
    return rows

FIELDS = """<form method="post" action="/manage/{{page}}" enctype="multipart/form-data" class="fields"><input type="hidden" name="csrf" value="{{token}}">
{% for name,label,typ,choices in fields %}<label>{{label}}{% if typ=='select' %}<select name="{{name}}"><option value="">—</option>{% for option in choices %}<option value="{{option}}">{{option}}</option>{% endfor %}</select>{% elif typ=="file" %}<input name="{{name}}" type="file" accept="image/png,image/jpeg">{% else %}<input name="{{name}}" type="{{typ}}" {% if name not in ['department','ip','port'] %}required{% endif %}></label>{% endif %}{% endfor %}<button>حفظ / تعديل</button></form>"""
TABLE = """<div class="table"><table><thead><tr>{% for h in headers %}<th>{{h}}</th>{% endfor %}</tr></thead><tbody>{% for row in rows %}<tr>{% for cell in row %}<td>{{cell}}</td>{% endfor %}</tr>{% else %}<tr><td colspan="{{headers|length}}">لا توجد بيانات حتى الآن</td></tr>{% endfor %}</tbody></table></div>"""
def table(headers,rows):
    return render_template_string(TABLE,headers=headers,rows=rows)
def panel(content):
    return '<section class="panel">'+content+'</section>'

@app.post("/manage/<page>")
def manage(page):
    try:
        if page=="companies":
            key,ar,en=value("id",64),value("name_ar"),value("name_en")
            upload=request.files.get("logo")
            png=None
            if upload and upload.filename:
                from PIL import Image, ImageOps
                try:
                    with Image.open(upload.stream) as im:
                        if im.format not in ("PNG","JPEG") or im.width*im.height>4000000: raise ValueError("Invalid logo size or format")
                        im=ImageOps.exif_transpose(im).convert("RGBA")
                        im.thumbnail((400,240))
                        buf=BytesIO();im.save(buf,format="PNG",optimize=True)
                        png=base64.b64encode(buf.getvalue()).decode("ascii")
                        if len(png)>300000: raise ValueError("Logo exceeds storage limit")
                except Exception as exc:
                    raise ValueError("استخدم شعار PNG أو JPG صغير الحجم") from exc
            query("INSERT INTO zig_companies(id,name_ar,name_en) VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET name_ar=excluded.name_ar,name_en=excluded.name_en",(key,ar,en))
            if png:
                query("INSERT INTO zig_company_logos(company_id,png_base64) VALUES (?,?) ON CONFLICT(company_id) DO UPDATE SET png_base64=excluded.png_base64",(key,png))
        elif page=="branches":
            key,name,company=value("branch_key",120),value("name"),value("company",64)
            valid_choice("zig_companies","id",company)
            old=query("SELECT company_id FROM zig_branch_company WHERE branch=?",(key,))
            if old and old[0][0]!=company:
                raise ValueError("لا يمكن نقل فرع قائم بين الشركات")
            query("INSERT OR IGNORE INTO zig_branches(name) VALUES (?)",(key,))
            query("INSERT INTO zig_branch_company(branch,company_id,display_name) VALUES (?,?,?) ON CONFLICT(branch) DO UPDATE SET display_name=excluded.display_name",(key,company,name))
        elif page=="shifts":
            n,a,b=value("name"),value("starts",5),value("ends",5)
            if datetime.strptime(b,"%H:%M")==datetime.strptime(a,"%H:%M"):
                raise ValueError("بداية ونهاية الشيفت يجب أن تختلفا")
            query("INSERT INTO zig_shifts(name,starts,ends) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET starts=excluded.starts,ends=excluded.ends",(n,a,b))
        elif page=="employees":
            p,n,d=value("pin",64),value("name"),value("department",120,False)
            branch,shift=value("branch",120,False),value("shift",120,False)
            valid_choice("zig_branches","name",branch);valid_choice("zig_shifts","name",shift)
            query("INSERT INTO staff(pin,name,department) VALUES (?,?,?) ON CONFLICT(pin) DO UPDATE SET name=excluded.name,department=excluded.department",(p,n,d))
            query("INSERT INTO zig_assignments(pin,branch,shift) VALUES (?,?,?) ON CONFLICT(pin) DO UPDATE SET branch=excluded.branch,shift=excluded.shift",(p,branch,shift))
        elif page=="leaves":
            p,a,b,k=value("pin",64),value("starts",10),value("ends",10),value("kind")
            valid_choice("staff","pin",p)
            if date.fromisoformat(a)>date.fromisoformat(b): raise ValueError("تاريخ النهاية قبل البداية")
            query("INSERT INTO zig_leaves(id,pin,starts,ends,kind) VALUES (?,?,?,?,?)",(secrets.token_hex(12),p,a,b,k))
        elif page=="devices":
            s,n,b=value("sn",100),value("name"),value("branch",120,False)
            valid_choice("zig_branches","name",b)
            protocol=value("protocol",16,False) or "ADMS"
            if protocol not in ("ADMS","ISUP","ISAPI"): raise ValueError("Invalid protocol")
            ip=value("ip",45,False)
            if ip: ip=str(ipaddress.ip_address(ip))
            port=value("port",5,False) or "443"
            if not port.isdigit() or not 1<=int(port)<=65535: raise ValueError("Invalid port")
            query("INSERT INTO zig_devices(sn,name,branch) VALUES (?,?,?) ON CONFLICT(sn) DO UPDATE SET name=excluded.name,branch=excluded.branch",(s,n,b))
            query("INSERT INTO zig_device_network(sn,ip,port) VALUES (?,?,?) ON CONFLICT(sn) DO UPDATE SET ip=excluded.ip,port=excluded.port",(s,ip,port))
            query("INSERT INTO zig_device_protocol(sn,protocol) VALUES (?,?) ON CONFLICT(sn) DO UPDATE SET protocol=excluded.protocol",(s,protocol))
        elif page=="settings":
            current=value("current",256)
            new=value("new",256)
            if len(new)<8: raise ValueError("كلمة المرور 8 أحرف على الأقل")
            if not check_password_hash(admin_hash(),current): raise ValueError("كلمة المرور الحالية غير صحيحة")
            if new!=value("confirm",256): raise ValueError("كلمتا المرور غير متطابقتين")
            query("UPDATE zig_admin SET password_hash=? WHERE id=1",(generate_password_hash(new),))
            session["version"]=admin_version()
        else: abort(404)
        flash("تم الحفظ")
    except ValueError as exc:
        flash(str(exc))
    return redirect("/?page="+page)

@app.get("/reports/export")
def enhanced_export():
    day=request.args.get("date",today_sa().isoformat())
    try: date.fromisoformat(day)
    except ValueError: abort(400)
    out=StringIO();out.write("\ufeff");w=csv.writer(out,delimiter=";")
    keys=["pin","name","dept","branch","shift","time_in","time_out","hours","late","early","overtime","status"]
    w.writerow(keys)
    for r in report_rows(day): w.writerow([csv_safe(r[k]) for k in keys])
    return Response(out.getvalue(),mimetype="text/csv",headers={"Content-Disposition":'attachment; filename="zigtech-daily.csv"'})


@app.get("/reports/monthly.xlsx")
def monthly_xlsx():
    from io import BytesIO
    from datetime import timedelta
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.pagebreak import Break
    from flask import send_file
    month=request.args.get("month",today_sa().strftime("%Y-%m"))
    branch=request.args.get("branch","").strip()
    lang=request.args.get("lang","ar")
    ar=lang!="en"
    try:
        first=date.fromisoformat(month+"-01")
        count=calendar.monthrange(first.year,first.month)[1]
        days=[first+timedelta(days=i) for i in range(count)]
        end=days[-1]+timedelta(days=1)
    except (ValueError,OverflowError):
        abort(400)
    if not branch or not query("SELECT 1 FROM zig_branches WHERE name=?",(branch,)):
        return Response("Select a valid branch first.",400)
    employees=query("""SELECT s.pin,s.name,s.department FROM staff s JOIN zig_assignments a ON a.pin=s.pin WHERE a.branch=? UNION ALL SELECT s.pin,s.name,s.department FROM zig_scoped_staff s JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=s.company WHERE s.branch=? ORDER BY 1""",(branch,branch))
    lookup={}
    for workday in days:
        for row in records(workday.isoformat()):
            if row["branch"]==branch and row["first_ts"]:
                lookup[(row["pin"],workday.isoformat())]=(row["first_ts"],row["last_ts"] or row["first_ts"])
    leaves=query("SELECT l.pin,l.starts,l.ends FROM zig_leaves l JOIN zig_assignments a ON a.pin=l.pin WHERE a.branch=? AND l.starts<? AND l.ends>=?",(branch,end.isoformat(),first.isoformat()))
    leave_map={}
    for pin,a,b in leaves:
        leave_map.setdefault(pin,[]).append((a,b))
    wb=Workbook()
    ws=wb.active
    ws.title="Attendance"
    ws.sheet_view.rightToLeft=ar
    ws.sheet_view.showGridLines=False
    navy="09233E";orange="F26022";line="D7E0E8";light="EAF0F5"
    last=4+count*3
    def literal(cell,v):
        cell.value=str(v)
        cell.data_type="s"
    def paint(cell,fill=None,bold=False,white=False,edge=False):
        cell.font=Font(name="Arial",size=10,bold=bold,color="FFFFFF" if white else navy)
        cell.alignment=Alignment(horizontal="center",vertical="center",wrap_text=True)
        if fill: cell.fill=PatternFill("solid",fgColor=fill)
        s=Side(style="thin",color=line)
        cell.border=Border(left=s,right=Side(style="medium",color="8D9BA8") if edge else s,top=s,bottom=s)
    ws.merge_cells(start_row=1,start_column=1,end_row=1,end_column=min(12,last))
    literal(ws.cell(1,1),("كشف الحضور والانصراف الشهري" if ar else "Monthly Attendance Report"))
    ws.cell(1,1).font=Font(name="Arial",size=20,bold=True,color=navy)
    ws.merge_cells("A2:L2")
    company_info=query("SELECT c.name_ar,c.name_en,b.display_name FROM zig_branch_company b JOIN zig_companies c ON c.id=b.company_id WHERE b.branch=?",(branch,))
    company_name,branch_name=(company_info[0][0 if ar else 1],company_info[0][2]) if company_info else ("",branch)
    literal(ws["A2"]," | ".join(x for x in (company_name,branch_name,month) if x))
    ws["A2"].font=Font(name="Arial",size=13,bold=True,color=navy)
    ws.row_dimensions[1].height=32
    ws.row_dimensions[2].height=25
    logo=query("SELECT l.png_base64 FROM zig_company_logos l JOIN zig_branch_company b ON b.company_id=l.company_id WHERE b.branch=?",(branch,))
    if logo:
        from openpyxl.drawing.image import Image as XLImage
        im=XLImage(BytesIO(base64.b64decode(logo[0][0])))
        scale=min(135/im.width,54/im.height,1)
        im.width=int(im.width*scale);im.height=int(im.height*scale)
        ws.add_image(im,"M1")
    for j in range(1,last+1): ws.cell(3,j).fill=PatternFill("solid",fgColor=orange)
    ws.row_dimensions[3].height=4
    for j,h in enumerate((["الرقم","الموظف","القسم"] if ar else ["ID","Employee","Department"]),1):
        ws.merge_cells(start_row=4,start_column=j,end_row=5,end_column=j)
        literal(ws.cell(4,j),h);paint(ws.cell(4,j),navy,True,True)
    weekdays=["الاثنين","الثلاثاء","الأربعاء","الخميس","الجمعة","السبت","الأحد"]
    for i,day in enumerate(days):
        col=4+i*3
        ws.merge_cells(start_row=4,start_column=col,end_row=4,end_column=col+2)
        literal(ws.cell(4,col),day.strftime("%d/%m")+" "+(weekdays[day.weekday()] if ar else day.strftime("%a")))
        paint(ws.cell(4,col),navy,True,True,True)
        for k,h in enumerate(["دخول","خروج","المدة"] if ar else ["IN","OUT","TOTAL"]):
            literal(ws.cell(5,col+k),h);paint(ws.cell(5,col+k),light,True,False,k==2)
    ws.merge_cells(start_row=4,start_column=last,end_row=5,end_column=last)
    literal(ws.cell(4,last),"إجمالي الشهر" if ar else "Monthly total");paint(ws.cell(4,last),navy,True,True)
    for r,(pin,name,dept) in enumerate(employees,6):
        for j,v in enumerate((pin,name,dept),1):
            literal(ws.cell(r,j),v);paint(ws.cell(r,j),"F7F9FB" if r%2==0 else "FFFFFF")
        total_refs=[]
        for i,day in enumerate(days):
            col=4+i*3
            a,b=lookup.get((pin,day.isoformat()),(None,None))
            for k in range(3): paint(ws.cell(r,col+k),light if k==2 else ("F7F9FB" if r%2==0 else "FFFFFF"),k==2,False,k==2)
            x,y,z=(ws.cell(r,col+k) for k in range(3))
            if a:
                x.value=datetime.strptime(a,"%Y-%m-%d %H:%M:%S").time();x.number_format="hh:mm"
            if b and b!=a:
                y.value=datetime.strptime(b,"%Y-%m-%d %H:%M:%S").time();y.number_format="hh:mm"
                z.value="=MOD("+y.coordinate+"-"+x.coordinate+",1)"
                z.number_format="[h]:mm"
                total_refs.append(z.coordinate)
            elif a:
                literal(z,"ناقص" if ar else "Missing");z.fill=PatternFill("solid",fgColor="FFF0DB")
            elif any(start<=day.isoformat()<=stop for start,stop in leave_map.get(pin,[])):
                literal(z,"إجازة" if ar else "Leave")
            elif day>=today_sa():
                literal(z,"—")
            else:
                literal(z,"لا بصمة" if ar else "No punch")
        total_refs=[ws.cell(r,6+i*3).coordinate for i in range(count)]
        total=ws.cell(r,last);total.value="=SUM("+",".join(total_refs)+")" if total_refs else 0;total.number_format="[h]:mm";paint(total,light,True)
        ws.row_dimensions[r].height=25
    footer=6+len(employees)
    ws.merge_cells(start_row=footer,start_column=1,end_row=footer,end_column=3)
    literal(ws.cell(footer,1),"إجمالي الفرع" if ar else "Branch total");paint(ws.cell(footer,1),navy,True,True)
    for j in [6+i*3 for i in range(count)]+[last]:
        cell=ws.cell(footer,j)
        cell.value="=SUM("+get_column_letter(j)+"6:"+get_column_letter(j)+str(footer-1)+")" if employees else 0
        cell.number_format="[h]:mm";paint(cell,navy,True,True)
    for j in range(1,last+1): ws.column_dimensions[get_column_letter(j)].width=12 if j>=4 else (26 if j==2 else 16)
    ws.column_dimensions[get_column_letter(last)].width=18
    ws.freeze_panes="D6"
    ws.print_title_rows="1:5"
    ws.print_title_cols="A:C"
    ws.sheet_properties.pageSetUpPr.fitToPage=True
    ws.page_setup.orientation="landscape"
    ws.page_setup.paperSize=ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth=0
    ws.page_setup.fitToHeight=0
    ws.print_area=f"A1:{get_column_letter(last)}{footer}"
    ws.oddFooter.center.text="ZIGTech | &P / &N"
    out=BytesIO();wb.save(out);out.seek(0)
    return send_file(out,as_attachment=True,download_name="attendance-"+month+".xlsx",mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.route("/")
def dashboard():
    page=request.args.get("page","dashboard")
    if page not in dict(NAV): abort(404)
    day=request.args.get("date",today_sa().isoformat())
    try: date.fromisoformat(day)
    except ValueError: abort(400)
    branches=[r[0] for r in query("SELECT name FROM zig_branches ORDER BY name")]
    shifts=[r[0] for r in query("SELECT name FROM zig_shifts ORDER BY name")]
    fields=[];headers=[];rows=[];body=""
    if page in ("dashboard","reports"):
        branch_filter=request.args.get("branch","")
        report=[r for r in report_rows(day) if not branch_filter or r["branch"]==branch_filter]
        if page=="dashboard":
            devices_count=query("SELECT COUNT(*) FROM zig_devices")[0][0]
            body=render_template_string('<div class="cards">{% for title,n in cards %}<div class="kpi"><small>{{title}}</small><strong>{{n}}</strong></div>{% endfor %}</div>',cards=[("الموظفون",len(report)),("الحضور",sum(r["status"]=="Present" for r in report)),("الغياب",sum(r["status"]=="Absent" for r in report)),("الأجهزة المسجلة",devices_count)])
        body+=panel(render_template_string("""<form method="get" class="fields"><input type="hidden" name="page" value="{{page}}"><label>تاريخ التقرير<input type="date" name="date" value="{{day}}"></label><label>الفرع<select name="branch"><option value="">جميع الفروع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><button>عرض</button><a class="btn secondary" href="/reports/export?date={{day}}">تصدير يومي CSV</a><a class="btn outline" href="/api/export_month?month={{day[:7]}}">تصدير شهري CSV</a></form>""",page=page,day=day,branches=branches,branch_filter=branch_filter))
        if page=="reports":
            body+=panel(render_template_string("""<h2>التقرير الشهري المجمع / Monthly report</h2><form class="fields" method="get" action="/reports/monthly.xlsx"><label>الفرع<select required name="branch"><option value="">اختر الفرع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><label>الشهر<input type="month" name="month" value="{{day[:7]}}" required></label><label>لغة التقرير<select name="lang"><option value="ar">العربية</option><option value="en">English</option></select></label><button>تصدير Excel (.xlsx)</button></form><small>يتم احتساب المدة بين أول وآخر بصمة من أجهزة الفرع. لا يتم افتراض الغياب في أيام الراحة غير المحددة.</small>""",branches=branches,branch_filter=branch_filter,day=day))
        headers=["الرقم","الموظف","القسم","الفرع","الشيفت","أول بصمة","آخر بصمة","المدة","تأخير (دقيقة)","انصراف مبكر (دقيقة)","إضافي تقديري (دقيقة)","الحالة"]
        keys=["pin","name","dept","branch","shift","time_in","time_out","hours","late","early","overtime","status"]
        rows=[[r[k] for k in keys] for r in report]
    elif page=="employees":
        fields=[("pin","رقم الموظف","text",[]),("name","الاسم","text",[]),("department","القسم","text",[]),("branch","الفرع","select",branches),("shift","الشيفت","select",shifts)]
        headers=["رقم الموظف","الاسم","القسم","الفرع","الشيفت"]
        rows=query("SELECT staff.pin,name,department,COALESCE(branch,''),COALESCE(shift,'') FROM staff LEFT JOIN zig_assignments ON staff.pin=zig_assignments.pin ORDER BY staff.pin")
    elif page=="companies":
        body=panel('<a class="btn secondary" href="/admin/company-users">حسابات الشركات / Company accounts</a> <a class="btn secondary" href="/admin/subscriptions">الباقات والاشتراكات</a> <a class="btn outline" href="/company/login">بوابة الشركات</a>')
        fields=[("id","كود الشركة","text",[]),("name_ar","اسم الشركة بالعربية","text",[]),("name_en","Company name","text",[]),("logo","شعار الشركة (اختياري)","file",[])]
        headers=["الكود","الاسم بالعربية","English name","Logo"]
        rows=query("SELECT c.id,c.name_ar,c.name_en,CASE WHEN l.company_id IS NULL THEN '—' ELSE '✓' END FROM zig_companies c LEFT JOIN zig_company_logos l ON c.id=l.company_id ORDER BY c.id")
    elif page=="branches":
        fields=[("branch_key","كود الفرع (فريد)","text",[]),("name","اسم الفرع","text",[]),("company","كود الشركة","select",[r[0] for r in query("SELECT id FROM zig_companies ORDER BY id")])]
        headers=["كود الفرع","الفرع","الشركة"]
        rows=query("SELECT z.name,COALESCE(b.display_name,z.name),COALESCE(c.name_ar,'') FROM zig_branches z LEFT JOIN zig_branch_company b ON z.name=b.branch LEFT JOIN zig_companies c ON b.company_id=c.id ORDER BY z.name")
    elif page=="shifts":
        fields=[("name","اسم الشيفت","text",[]),("starts","بداية الدوام","time",[]),("ends","نهاية الدوام","time",[])]
        headers=["الشيفت","البداية","النهاية"];rows=query("SELECT name,starts,ends FROM zig_shifts UNION ALL SELECT id,starts,ends FROM zig_shift_versions")
    elif page=="leaves":
        fields=[("pin","رقم الموظف","select",[r[0] for r in query("SELECT pin FROM staff")]),("starts","من","date",[]),("ends","إلى","date",[]),("kind","نوع الإجازة","text",[])]
        headers=["الموظف","من","إلى","النوع"];rows=query("SELECT pin,starts,ends,kind FROM zig_leaves ORDER BY starts DESC")
    elif page=="devices":
        fields=[("sn","Serial Number","text",[]),("name","اسم الجهاز","text",[]),("branch","الفرع","select",branches),("protocol","Protocol / البروتوكول","select",["ADMS","ISUP","ISAPI"]),("ip","IP Address","text",[]),("port","Port","number",[])]
        headers=["السيريال","الاسم","الفرع","البروتوكول","IP Address","Port","آخر اتصال (الرياض)","الحالة"]
        rows=query("SELECT d.sn,d.name,d.branch,COALESCE(p.protocol,'ADMS'),COALESCE(n.ip,''),COALESCE(n.port,''),COALESCE(t.last_seen,'لم يتصل') FROM zig_devices d LEFT JOIN terminals t ON d.sn=t.sn LEFT JOIN zig_device_network n ON d.sn=n.sn LEFT JOIN zig_device_protocol p ON d.sn=p.sn")
        rows=[list(d)+[device_status(d[-1])] for d in rows]
        body=panel('<a class="btn secondary" href="/admin/gateway-keys">مفاتيح اتصال الأجهزة</a>')+panel("Hikvision ISUP / ISAPI: واجهة استقبال البوابة متاحة؛ يلزم تشغيل واختبار موصل الجهاز الخارجي. ADMS: استخدم عنوان الاستضافة والمنفذ 443 إذا كان الجهاز يدعم HTTPS. التسجيل متاح بدون حد ترخيص برمجي؛ استقبال البيانات في وضع الاختبار فقط حتى اعتماد مصادقة الأجهزة.")
    elif page=="transactions":
        branch_filter=request.args.get("branch","")
        body=panel(render_template_string("""<form method="get" class="fields"><input type="hidden" name="page" value="transactions"><label>التاريخ<input type="date" name="date" value="{{day}}"></label><label>الفرع<select name="branch"><option value="">جميع الفروع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><button>عرض الحركات</button></form><small>أحدث 1000 حركة في التاريخ المحدد</small>""",day=day,branches=branches,branch_filter=branch_filter))
        headers=["التوقيت","رقم الموظف","الموظف","الفرع","الجهاز","الحالة"]
        rows=query("SELECT p.ts,p.pin,COALESCE(ss.name,s.name,p.pin),COALESCE(d.branch,''),p.sn,p.status FROM punches p LEFT JOIN zig_devices d ON p.sn=d.sn LEFT JOIN zig_assignments a ON a.pin=p.pin AND a.branch=d.branch LEFT JOIN staff s ON s.pin=a.pin LEFT JOIN zig_scoped_staff ss ON ss.pin=p.pin AND ss.branch=d.branch WHERE p.ts>=? AND p.ts<? AND (?='' OR d.branch=?) ORDER BY p.ts DESC LIMIT 1000",(day+" 00:00:00",day+" 23:59:59~",branch_filter,branch_filter))
    elif page=="settings":
        fields=[("current","الباسورد الحالي","password",[]),("new","الباسورد الجديد","password",[]),("confirm","تأكيد الباسورد","password",[])]
    if fields:
        body+=panel(render_template_string(FIELDS,page=page,fields=fields,token=csrf()))
    if headers: body+=panel(table(headers,rows))
    return shell(page,body)

def subscription_open(company):
    rows=query("SELECT active,expires FROM zig_subscriptions WHERE company=?",(company,))
    return not rows or (int(rows[0][0])==1 and (not rows[0][1] or rows[0][1]>=today_sa().isoformat()))

@app.route("/admin/gateway-keys",methods=["GET","POST"])
def gateway_keys():
    token=""
    if request.method=="POST":
        sn=value("serial",100)
        if not query("SELECT 1 FROM zig_devices d JOIN zig_device_protocol p ON p.sn=d.sn WHERE d.sn=? AND p.protocol IN ('ISAPI','ISUP','ADMS')",(sn,)): abort(400)
        token=secrets.token_urlsafe(48)
        query("INSERT INTO zig_gateway_keys VALUES (?,?) ON CONFLICT(sn) DO UPDATE SET token_hash=excluded.token_hash",(sn,hashlib.sha256(token.encode()).hexdigest()))
    rows=query("SELECT d.sn,d.name,CASE WHEN k.sn IS NULL THEN 'Not set' ELSE 'Configured' END FROM zig_devices d JOIN zig_device_protocol p ON p.sn=d.sn LEFT JOIN zig_gateway_keys k ON k.sn=d.sn WHERE p.protocol IN ('ISAPI','ISUP','ADMS')")
    form=render_template_string("""{% if new_key %}<p>انسخ المفتاح الآن، لن يظهر مرة أخرى. إصدار مفتاح جديد يلغي السابق.</p><code>{{new_key}}</code>{% endif %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{csrf}}"><label>الجهاز<select name="serial" required>{% for sn,name,status in rows %}<option value="{{sn}}">{{name}} / {{sn}}</option>{% endfor %}</select></label><button>إصدار / تغيير المفتاح</button></form>""",new_key=token,csrf=csrf(),rows=rows)
    return shell("devices",panel(form)+panel(table(["Serial","Device","Key"],rows)))

@app.route("/admin/subscriptions",methods=["GET","POST"])
def subscriptions():
    if request.method=="POST":
        try:
            company=value("company",64)
            plan=value("plan",80)
            expires=value("expires",10,False)
            if expires: expires=date.fromisoformat(expires).isoformat()
            employees=int(value("employees",9)); devices=int(value("devices",9))
            active=value("active",1)
            if employees<0 or devices<0 or active not in ("0","1"): raise ValueError()
            if not query("SELECT 1 FROM zig_companies WHERE id=?",(company,)): raise ValueError()
            query("INSERT INTO zig_subscriptions VALUES (?,?,?,?,?,?) ON CONFLICT(company) DO UPDATE SET plan=excluded.plan,expires=excluded.expires,max_employees=excluded.max_employees,max_devices=excluded.max_devices,active=excluded.active",(company,plan,expires,employees,devices,int(active)))
            flash("تم حفظ الباقة")
        except ValueError: flash("راجع بيانات الباقة")
        return redirect("/admin/subscriptions")
    rows=query("""SELECT c.id,c.name_ar,COALESCE(q.plan,'Unassigned'),COALESCE(q.expires,''),q.max_employees,q.max_devices,q.active FROM zig_companies c LEFT JOIN zig_subscriptions q ON q.company=c.id ORDER BY c.id""")
    form=render_template_string("""<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><label>الشركة<select name="company" required>{% for row in rows %}<option value="{{row[0]}}">{{row[1]}}</option>{% endfor %}</select></label><label>اسم الباقة<input name="plan" required></label><label>انتهاء الاشتراك<input type="date" name="expires"></label><label>حد الموظفين (0 بلا حد)<input name="employees" type="number" min="0" required></label><label>حد الأجهزة (0 بلا حد)<input name="devices" type="number" min="0" required></label><label>الحالة<select name="active"><option value="1">نشط</option><option value="0">موقوف</option></select></label><button>حفظ الاشتراك</button></form>""",token=csrf(),rows=rows)
    return shell("companies",panel(form)+panel(table(["ID","الشركة","الباقة","الانتهاء","الموظفون","الأجهزة","نشط"],rows)))

@app.route("/admin/company-users", methods=["GET","POST"])
def company_users():
    if request.method=="POST":
        try:
            username=value("username",64).lower()
            company=value("company",64)
            password=value("password",256,False)
            action=value("action",16)
            role=value("role",16,False) or "viewer"
            if role not in ("viewer","manager"): raise ValueError("Invalid role")
            if username=="admin": raise ValueError("Reserved username")
            if action=="disable":
                query("UPDATE zig_company_users SET active=0 WHERE username=? AND company_id=?",(username,company))
            elif action=="save":
                if len(password)<12: raise ValueError("Password must be at least 12 characters")
                if not query("SELECT 1 FROM zig_companies WHERE id=?",(company,)): raise ValueError("Unknown company")
                existing=query("SELECT company_id FROM zig_company_users WHERE username=?",(username,))
                if existing and existing[0][0]!=company: raise ValueError("Username already belongs to another company")
                query("INSERT INTO zig_company_users(username,company_id,password_hash,active) VALUES (?,?,?,1) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,active=1 WHERE zig_company_users.company_id=excluded.company_id",(username,company,generate_password_hash(password)))
                query("INSERT INTO zig_company_roles(username,role) VALUES (?,?) ON CONFLICT(username) DO UPDATE SET role=excluded.role",(username,role))
            else: abort(400)
            flash("تم الحفظ")
        except ValueError as exc: flash(str(exc))
        return redirect("/admin/company-users")
    form=render_template_string("""<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><label>Username<input name="username" required></label><label>Company<select name="company" required>{% for id,name in companies %}<option value="{{id}}">{{name}}</option>{% endfor %}</select></label><label>Role<select name="role"><option value="viewer">Viewer</option><option value="manager">Manager / Export</option></select></label><label>Password (12+)<input type="password" name="password"></label><button name="action" value="save">حفظ</button><button name="action" value="disable">تعطيل</button></form>""",token=csrf(),companies=query("SELECT id,name_ar FROM zig_companies"))
    return shell("companies",panel(form)+panel(table(["Username","Company","Active","Role"],query("SELECT u.username,u.company_id,u.active,COALESCE(r.role,'viewer') FROM zig_company_users u LEFT JOIN zig_company_roles r ON r.username=u.username ORDER BY u.username"))))

@app.route("/company/login",methods=["GET","POST"])
def company_login():
    error=""
    if request.method=="POST":
        bucket=int(time.time())//900
        query("DELETE FROM zig_company_attempts WHERE bucket<?",(bucket-2,))
        count=query("INSERT INTO zig_company_attempts(bucket,count) VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET count=count+1 RETURNING count",(bucket,))
        if int(count[0][0])>30: abort(429)
        username=request.form.get("username","").strip().lower()[:64]
        users=query("SELECT company_id,password_hash FROM zig_company_users WHERE username=? AND active=1",(username,))
        if users and check_password_hash(users[0][1],request.form.get("password","")[:256]):
            session.clear()
            session["company_user"]=username
            session["company_id"]=users[0][0]
            session["company_version"]=hashlib.sha256(users[0][1].encode()).hexdigest()
            session.permanent=True
            csrf()
            return redirect("/company")
        error="Invalid credentials"
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta name="viewport" content="width=device-width, initial-scale=1"><style>{{style|safe}}</style><div class="login"><h1>بوابة الشركات | ZIGTech</h1><p>{{error}}</p><form method="post"><input type="hidden" name="csrf" value="{{token}}"><label>اسم المستخدم<input name="username" required></label><label>كلمة المرور<input type="password" name="password" required></label><button>دخول</button></form></div></html>""",style=STYLE,token=csrf(),error=error)

def tenant_report(company,day):
    # Scope employee assignment AND source terminal independently to tenant.
    return query("""WITH employees AS (SELECT s.pin,s.name,a.branch FROM staff s JOIN zig_assignments a ON a.pin=s.pin JOIN zig_branch_company b ON b.branch=a.branch WHERE b.company_id=? UNION ALL SELECT pin,name,branch FROM zig_scoped_staff WHERE company=?) SELECT s.pin,s.name,b.display_name,MIN(p.ts),MAX(p.ts)
      FROM employees s
      JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=?
      LEFT JOIN punches p ON p.pin=s.pin AND p.ts>=? AND p.ts<?
        AND EXISTS (SELECT 1 FROM zig_devices d JOIN zig_branch_company db ON db.branch=d.branch WHERE d.sn=p.sn AND db.company_id=b.company_id AND d.branch=s.branch)
      GROUP BY s.pin,s.name,b.display_name ORDER BY s.pin""",(company,company,company,day+" 00:00:00",day+" 23:59:59~"))

def company_filters(company):
    branch=request.args.get("branch","")
    pin=request.args.get("pin","").strip()
    if len(pin)>64: abort(400)
    if branch and not query("SELECT 1 FROM zig_branch_company WHERE company_id=? AND branch=?",(company,branch)): abort(403)
    return branch,pin

def company_detail(company,day,branch="",pin=""):
    branches=dict(query("SELECT branch,display_name FROM zig_branch_company WHERE company_id=?",(company,)))
    return [(r["pin"],r["name"],branches[r["branch"]],r["first_ts"],r["last_ts"],
             r["hours"],r["late"],r["early"],r["overtime"],r["status"])
            for r in report_rows(day,company) if r["branch"] in branches and (not branch or r["branch"]==branch) and (not pin or r["pin"]==pin)]

COMPANY_REPORT_HEADERS=["رقم الموظف","الاسم","الفرع","أول بصمة","آخر بصمة","المدة","التأخير (د)","الانصراف المبكر (د)","الإضافي التقديري (د)","الحالة"]

def can_export_company():
    return bool(query("SELECT 1 FROM zig_company_roles WHERE username=? AND role='manager'",(session.get("company_user",""),)))

@app.get("/company")
def company_portal():
    company=session["company_id"]
    day=request.args.get("date",today_sa().isoformat())
    try: date.fromisoformat(day)
    except ValueError: abort(400)
    name=query("SELECT name_ar FROM zig_companies WHERE id=?",(company,))
    if not name: abort(403)
    branch,pin=company_filters(company)
    branches=query("SELECT branch,display_name FROM zig_branch_company WHERE company_id=? ORDER BY display_name",(company,))
    rows=company_detail(company,day,branch,pin)
    devices=query("""SELECT d.sn,d.name,b.display_name,COALESCE(t.last_seen,'—') FROM zig_devices d JOIN zig_branch_company b ON b.branch=d.branch LEFT JOIN terminals t ON t.sn=d.sn WHERE b.company_id=? AND (?=\'\' OR d.branch=?)""",(company,branch,branch))
    ar=request.args.get("lang",session.get("company_lang","ar"))!="en"
    session["company_lang"]="ar" if ar else "en"
    counts={key:sum(1 for row in rows if row[-1]==key) for key in ("Present","Absent","Missing punch","Leave","Holiday")}
    device_rows=[list(d)+["Archived" if device_archived(d[0]) else device_status(d[-1])] for d in devices]
    present=counts["Present"]+counts["Missing punch"]
    online=sum(d[-1]=="Online" for d in device_rows)
    labels={"Present":"حاضر","Absent":"غائب","Missing punch":"بصمة ناقصة","Leave":"إجازة","Holiday":"عطلة","Online":"متصل","Offline":"غير متصل","Never connected":"لم يتصل","Archived":"مؤرشف","Unknown":"غير معروف"}
    if ar:
        rows=[list(row[:-1])+[labels.get(row[-1],row[-1])] for row in rows]
        device_rows=[d[:-1]+[labels.get(d[-1],d[-1])] for d in device_rows]
    cards=[("الموظفون" if ar else "Employees",len(rows),"#09233e"),("الحضور" if ar else "Present",present,"#087f5b"),("الغياب" if ar else "Absent",counts["Absent"],"#b91c1c"),("الإجازات والعطلات" if ar else "Leave & holidays",counts["Leave"]+counts["Holiday"],"#2563eb"),("بصمات ناقصة" if ar else "Missing punches",counts["Missing punch"],"#b45309"),("أجهزة متصلة" if ar else "Online devices",online,"#0e7490")]
    navigation=[("/company/manage","الموظفون والأجهزة","Employees & devices"),("/company/schedules","الشيفتات والإجازات","Shifts & leave"),("/company/mobile","الحضور بالموبايل","Mobile attendance"),("/company/alerts","مركز التنبيهات","Alerts"),("/company/archives","الأرشيف","Archive"),("/company/audit","سجل النشاط","Audit log")]
    return render_template_string("""<!doctype html><html lang="{{'ar' if ar else 'en'}}" dir="{{'rtl' if ar else 'ltr'}}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ZIGTech | {{name}}</title><style>{{style|safe}}
    .tenant-shell{max-width:1440px;margin:auto;padding:clamp(12px,3vw,32px)}.tenant-hero{background:#09233e;color:white;border-radius:18px;padding:24px;margin:12px 0 20px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}.tenant-hero h1{color:white;margin:6px 0}.tenant-hero a{color:white}.tenant-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:16px 0}.tenant-kpi{background:white;color:#09233e;border:1px solid #d7e0e8;border-radius:14px;padding:16px;border-inline-start:4px solid var(--accent)}.tenant-kpi strong{display:block;font-size:28px;margin-top:10px;color:var(--accent)}.tenant-nav{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:16px 0}.tenant-nav a{padding:14px;border:1px solid #d7e0e8;border-radius:10px;background:#f7fafc;color:#09233e;text-decoration:none}.tenant-nav a:focus,.tenant-nav a:hover{background:#eaf0f5}.tenant-shell .panel{border-radius:16px}
    </style><main class="tenant-shell"><header class="tenant-hero"><div><small>ZIGTech Attendance</small><h1>{{name}}</h1><span>{{"لوحة تحكم الشركة" if ar else "Company dashboard"}}</span></div><div><a href="{{url_for(\'company_portal\',date=day,branch=branch,pin=pin,lang=\'ar\')}}">عربي</a> | <a href="{{url_for(\'company_portal\',date=day,branch=branch,pin=pin,lang=\'en\')}}">EN</a><form method="post" action="/company/logout"><input type="hidden" name="csrf" value="{{token}}"><button>{{"خروج" if ar else "Sign out"}}</button></form></div></header><section class="panel"><form method="get" class="fields"><label>{{"تاريخ التقرير" if ar else "Report date"}}<input type="date" name="date" value="{{day}}" required></label><label>{{"الفرع" if ar else "Branch"}}<select name="branch"><option value="">{{"كل الفروع" if ar else "All branches"}}</option>{% for key,label in branches %}<option value="{{key}}" {% if key==branch %}selected{% endif %}>{{label}}</option>{% endfor %}</select></label><label>{{"رقم الموظف" if ar else "Employee ID"}}<input name="pin" value="{{pin}}" maxlength="64"></label><button>{{"عرض" if ar else "View"}}</button>{% if export_allowed %}<a class="btn secondary" href="{{url_for('company_export',date=day,branch=branch,pin=pin)}}">CSV</a>{% endif %}</form></section><section class="tenant-kpis" aria-label="{{'ملخص الحضور' if ar else 'Attendance summary'}}">{% for label,value,color in cards %}<div class="tenant-kpi" style="--accent:{{color}}">{{label}}<strong>{{value}}</strong></div>{% endfor %}</section>{% if export_allowed %}<nav class="tenant-nav">{% for url,arabic,english in navigation %}<a href="{{url}}">{{arabic if ar else english}}</a>{% endfor %}</nav><section class="panel"><form method="get" action="/company/monthly.xlsx" class="fields"><input type="hidden" name="branch" value="{{branch}}"><input type="hidden" name="pin" value="{{pin}}"><label>{{"الشهر" if ar else "Month"}}<input type="month" name="month" value="{{day[:7]}}" required></label><button>{{"Excel شهري" if ar else "Monthly Excel"}}</button><button formaction="/company/print">{{"طباعة / PDF" if ar else "Print / PDF"}}</button></form></section>{% endif %}<section class="panel"><h2>{{"الحضور والانصراف" if ar else "Attendance records"}}</h2>{{report|safe}}</section><section class="panel"><h2>{{"الأجهزة" if ar else "Devices"}}</h2>{{devices|safe}}</section></main></html>""",style=STYLE,name=name[0][0],token=csrf(),day=day,ar=ar,branch=branch,pin=pin,branches=branches,cards=cards,navigation=navigation,export_allowed=can_export_company(),report=table(COMPANY_REPORT_HEADERS if ar else ["Employee ID","Name","Branch","First punch","Last punch","Duration","Late (min)","Early (min)","Estimated OT (min)","Status"],rows),devices=table(["Serial","الاسم","الفرع","آخر اتصال","الحالة"] if ar else ["Serial","Name","Branch","Last seen","Status"],device_rows))

@app.route("/company/manage",methods=["GET","POST"])
def tenant_manage():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    if request.method=="POST":
        if not subscription_open(company): abort(403)
        try:
            kind=value("kind",16)
            # Keep ownership and identifiers immutable in the legacy shared schema.
            # New records and branch reassignment remain Super Admin operations.
            ident=value("identifier",100)
            name=value("name",120)
            if kind=="scoped_employee":
                branch=value("branch",120)
                department=value("department",120,False)
                if len(ident)>64: abort(400)
                result=query("""INSERT INTO zig_scoped_staff(company,pin,branch,name,department)
                    SELECT ?,?,?,?,? WHERE EXISTS (SELECT 1 FROM zig_branch_company WHERE branch=? AND company_id=?)
                    AND NOT EXISTS (SELECT 1 FROM zig_assignments a JOIN zig_branch_company b ON b.branch=a.branch WHERE a.pin=? AND b.company_id=?)
                    ON CONFLICT(company,pin) DO NOTHING RETURNING pin""",
                    (company,ident,branch,name,department,branch,company,ident,company))
                if not result: abort(409)
            elif kind=="scoped_edit":
                department=value("department",120,False)
                query("UPDATE zig_scoped_staff SET name=?,department=? WHERE company=? AND pin=?",(name,department,company,ident))
            elif kind in ("new_employee","new_device"):
                branch=value("branch",120)
                department=value("department",120,False) if kind=="new_employee" else ""
                protocol=value("protocol",16) if kind=="new_device" else ""
                if kind=="new_employee" and len(ident)>64: abort(400)
                if kind=="new_device" and protocol not in ("ADMS","ISUP","ISAPI"): abort(400)
                try:
                    query("INSERT INTO zig_registration_requests VALUES (?,?,?,?,?,?,?,?)",
                        (secrets.token_hex(16),company,branch,kind[4:],ident,name,department,protocol))
                except (sqlite3.IntegrityError,RuntimeError):
                    return Response("Registration rejected or storage unavailable; check identifier and branch.",409)
            elif kind=="employee":
                department=value("department",120,False)
                query("""UPDATE staff SET name=?,department=? WHERE pin=? AND EXISTS
                  (SELECT 1 FROM zig_assignments a JOIN zig_branch_company b ON b.branch=a.branch
                   WHERE a.pin=staff.pin AND b.company_id=?)""",(name,department,ident,company))
            elif kind=="device":
                query("""UPDATE zig_devices SET name=? WHERE sn=? AND EXISTS
                  (SELECT 1 FROM zig_branch_company b WHERE b.branch=zig_devices.branch AND b.company_id=?)""",(name,ident,company))
            else: abort(400)
        except ValueError:
            abort(400)
        except (sqlite3.IntegrityError,RuntimeError):
            return Response("Registration rejected or storage unavailable; check subscription limits.",409)
        audit_event(company,kind,ident)
        return redirect("/company/manage")
    branches=query("SELECT branch,display_name FROM zig_branch_company WHERE company_id=? ORDER BY display_name",(company,))
    staff=query("""SELECT s.pin,s.name,s.department,b.display_name FROM staff s
      JOIN zig_assignments a ON a.pin=s.pin JOIN zig_branch_company b ON b.branch=a.branch WHERE b.company_id=? ORDER BY s.pin""",(company,))
    scoped=query("SELECT s.pin,s.name,s.department,b.display_name FROM zig_scoped_staff s JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=s.company WHERE s.company=? ORDER BY s.pin",(company,))
    devices=query("""SELECT d.sn,d.name,b.display_name FROM zig_devices d JOIN zig_branch_company b ON b.branch=d.branch WHERE b.company_id=? ORDER BY d.sn""",(company,))
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta name="viewport" content="width=device-width, initial-scale=1"><style>{{style|safe}}</style><main><header><h1>إدارة الموظفين والأجهزة</h1><a class="btn secondary" href="/company">رجوع</a></header><p>يمكن إضافة سجلات جديدة وتعديل الأسماء والأقسام. نقل الفروع من الإدارة الرئيسية.</p><section class="panel"><h2>إضافة موظف أو جهاز</h2>{% for kind,title in [('scoped_employee','موظف'),('new_device','جهاز')] %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="{{kind}}"><label>رقم {{title}} / Serial<input name="identifier" required></label><label>الاسم<input name="name" required></label><label>الفرع<select name="branch" required>{% for key,label in branches %}<option value="{{key}}">{{label}}</option>{% endfor %}</select></label>{% if kind=='scoped_employee' %}<label>القسم<input name="department"></label>{% else %}<label>البروتوكول<select name="protocol"><option>ADMS</option><option>ISAPI</option><option>ISUP</option></select></label>{% endif %}<button>إضافة {{title}}</button></form>{% endfor %}</section><section class="panel"><h2>الموظفون (أرقام مستقلة لكل شركة)</h2>{% for pin,name,department,branch in scoped %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="scoped_edit"><input type="hidden" name="identifier" value="{{pin}}"><label>{{pin}} / {{branch}}<input name="name" value="{{name}}" required></label><label>القسم<input name="department" value="{{department}}"></label><button>حفظ</button></form>{% endfor %}<h2>الموظفون السابقون</h2>{% for pin,name,department,branch in staff %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="employee"><input type="hidden" name="identifier" value="{{pin}}"><label>{{pin}} / {{branch}}<input name="name" value="{{name}}" required></label><label>القسم<input name="department" value="{{department}}"></label><button>حفظ</button></form>{% else %}<p>لا يوجد موظفون</p>{% endfor %}</section><section class="panel"><h2>الأجهزة</h2>{% for sn,name,branch in devices %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="device"><input type="hidden" name="identifier" value="{{sn}}"><label>{{sn}} / {{branch}}<input name="name" value="{{name}}" required></label><button>حفظ</button></form>{% else %}<p>لا توجد أجهزة</p>{% endfor %}</section></main></html>""",style=STYLE,token=csrf(),staff=staff,devices=devices,branches=branches,scoped=scoped)

def mobile_employee(company,pin):
    if query("SELECT 1 FROM zig_archives WHERE company=? AND kind='employee' AND ident=? AND day<=?",(company,pin,today_sa().isoformat())): return None
    rows=query("""SELECT s.branch,s.name FROM zig_scoped_staff s JOIN zig_branch_company b ON b.branch=s.branch AND b.company_id=s.company WHERE s.company=? AND s.pin=?
        UNION ALL SELECT a.branch,s.name FROM staff s JOIN zig_assignments a ON a.pin=s.pin JOIN zig_branch_company b ON b.branch=a.branch WHERE b.company_id=? AND s.pin=?""",(company,pin,company,pin))
    return rows[0] if len(rows)==1 else None

def coordinates(lat,lon):
    a,b=float(lat),float(lon)
    if not math.isfinite(a) or not math.isfinite(b) or not -90<=a<=90 or not -180<=b<=180: raise ValueError()
    return a,b

def distance_m(lat,lon,other_lat,other_lon):
    a,b,c,d=map(math.radians,(lat,lon,other_lat,other_lon))
    h=math.sin((c-a)/2)**2+math.cos(a)*math.cos(c)*math.sin((d-b)/2)**2
    return 6371000*2*math.asin(math.sqrt(min(1,max(0,h))))

@app.route("/company/mobile",methods=["GET","POST"])
def mobile_settings():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    if request.method=="POST":
        if not subscription_open(company): abort(403)
        try:
            kind=request.form.get("kind")
            if kind=="site":
                branch=value("branch",120)
                if not query("SELECT 1 FROM zig_branch_company WHERE branch=? AND company_id=?",(branch,company)): abort(403)
                lat,lon=coordinates(request.form.get("lat"),request.form.get("lon"))
                radius=int(value("radius",5))
                if not 25<=radius<=2000: raise ValueError()
                query("INSERT INTO zig_mobile_sites VALUES (?,?,?,?,?) ON CONFLICT(company,branch) DO UPDATE SET lat=excluded.lat,lon=excluded.lon,radius=excluded.radius",(company,branch,str(lat),str(lon),radius))
            elif kind in ("account","disable"):
                pin=value("pin",64)
                if not mobile_employee(company,pin): abort(403)
                if kind=="disable":
                    query("UPDATE zig_mobile_accounts SET active=0 WHERE company=? AND pin=?",(company,pin))
                else:
                    password=value("password",128)
                    if len(password)<12: raise ValueError()
                    query("INSERT INTO zig_mobile_accounts VALUES (?,?,?,1) ON CONFLICT(company,pin) DO UPDATE SET password_hash=excluded.password_hash,active=1",(company,pin,generate_password_hash(password)))
            else: abort(400)
        except (ValueError,TypeError): abort(400)
        return redirect("/company/mobile")
    branches=query("SELECT branch,display_name FROM zig_branch_company WHERE company_id=?",(company,))
    sites=query("SELECT branch,lat,lon,radius FROM zig_mobile_sites WHERE company=?",(company,))
    accounts=query("SELECT pin,active FROM zig_mobile_accounts WHERE company=?",(company,))
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{{style|safe}}</style><main><h1>الحضور بالموبايل</h1><a href="/company">رجوع</a><section class="panel"><h2>موقع الفرع</h2><form class="fields" method="post"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="site"><label>الفرع<select name="branch">{% for key,name in branches %}<option value="{{key}}">{{name}}</option>{% endfor %}</select></label><label>Latitude<input name="lat" required></label><label>Longitude<input name="lon" required></label><label>النطاق بالمتر<input name="radius" type="number" min="25" max="2000" value="100" required></label><button>حفظ</button></form>{{sites|safe}}</section><section class="panel"><h2>حساب الموظف</h2><form class="fields" method="post"><input type="hidden" name="csrf" value="{{token}}"><label>رقم الموظف<input name="pin" required></label><label>كلمة مرور جديدة (12 حرفاً فأكثر)<input type="password" name="password" minlength="12"></label><button name="kind" value="account">تفعيل / تغيير كلمة المرور</button><button name="kind" value="disable">إيقاف</button></form>{{accounts|safe}}<a href="/mobile/login">دخول الموظف</a></section></main></html>""",style=STYLE,token=csrf(),branches=branches,sites=table(["الفرع","Lat","Lon","النطاق"],sites),accounts=table(["الرقم","نشط"],accounts))

def mobile_language():
    lang=request.args.get("lang",session.get("mobile_lang","ar"))
    return lang if lang in ("ar","en") else "ar"

def mobile_notice(ar_text,en_text,status):
    ar=mobile_language()=="ar"
    return render_template_string("""<!doctype html><html lang="{{lang}}" dir="{{direction}}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>{{style|safe}}</style><main style="max-width:620px;margin:auto;padding:16px"><section class="panel"><h1>ZIGTech Attendance</h1><p role="alert">{{message}}</p><a class="btn secondary" href="{{back}}">{{label}}</a></section></main></html>""",lang="ar" if ar else "en",direction="rtl" if ar else "ltr",style=STYLE,message=ar_text if ar else en_text,back="/mobile/login" if request.path=="/mobile/login" else "/mobile",label="رجوع" if ar else "Back"),status

@app.route("/mobile/login",methods=["GET","POST"])
def mobile_login():
    lang=mobile_language()
    session["mobile_lang"]=lang
    ar=lang=="ar"
    if request.method=="POST":
        company=request.form.get("company","")[:64]
        pin=request.form.get("pin","")[:64]
        password=request.form.get("password","")[:128]
        bucket=int(time.time())//300
        scope=hashlib.sha256(json.dumps([company,pin],ensure_ascii=False).encode()).hexdigest()
        attempts=query("INSERT INTO zig_login_limits VALUES (?,?,1) ON CONFLICT(scope,bucket) DO UPDATE SET count=count+1 RETURNING count",(scope,bucket))
        if int(attempts[0][0])>8: abort(429)
        global_attempts=query("INSERT INTO zig_mobile_attempts VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET count=count+1 RETURNING count",(bucket,))
        if int(global_attempts[0][0])>500: abort(429)
        query("DELETE FROM zig_login_limits WHERE bucket<?",(bucket-288,))
        query("DELETE FROM zig_mobile_attempts WHERE bucket<?",(bucket-288,))
        row=query("SELECT password_hash FROM zig_mobile_accounts WHERE company=? AND pin=? AND active=1",(company,pin))
        if not row or not check_password_hash(row[0][0],password) or not mobile_employee(company,pin): return mobile_notice("بيانات الدخول غير صحيحة","Invalid login details",403)
        session.clear()
        session.update(mobile_lang=lang,mobile_company=company,mobile_pin=pin,mobile_version=hashlib.sha256(row[0][0].encode()).hexdigest(),mobile_issued=int(time.time()))
        csrf()
        return redirect("/mobile")
    return render_template_string("""<!doctype html><html lang="{{lang}}" dir="{{'rtl' if ar else 'ltr'}}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>{{style|safe}}</style><main style="max-width:480px;margin:32px auto;padding:16px"><section class="panel" style="border-radius:20px"><nav><a href="/mobile/login?lang=ar">عربي</a> | <a href="/mobile/login?lang=en">EN</a></nav><h1>ZIGTech Attendance</h1><h2>{{"دخول الموظف" if ar else "Employee sign in"}}</h2><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><label>{{"كود الشركة" if ar else "Company code"}}<input name="company" required autocomplete="organization"></label><label>{{"رقم الموظف" if ar else "Employee ID"}}<input name="pin" required autocomplete="username"></label><label>{{"كلمة المرور" if ar else "Password"}}<input name="password" type="password" required autocomplete="current-password"></label><button>{{"دخول" if ar else "Sign in"}}</button></form></section></main></html>""",style=STYLE,token=csrf(),lang=lang,ar=ar)

@app.get("/mobile")
def mobile_home():
    company,pin=session["mobile_company"],session["mobile_pin"]
    employee=mobile_employee(company,pin)
    if not employee: abort(403)
    rows=query("SELECT ts,kind,distance FROM zig_mobile_events WHERE company=? AND pin=? ORDER BY ts DESC LIMIT 30",(company,pin))
    lang=request.args.get("lang",session.get("mobile_lang","ar"))
    if lang not in ("ar","en"): lang="ar"
    session["mobile_lang"]=lang
    ar=lang=="ar"
    t=dict(welcome="مرحباً" if ar else "Welcome",privacy="يُطلب الموقع عند التسجيل فقط." if ar else "Location is requested only when you clock in or out.",clockin="تسجيل الحضور" if ar else "Clock in",clockout="تسجيل الانصراف" if ar else "Clock out",last="آخر حركة بالموبايل" if ar else "Latest mobile punch",empty="لا توجد حركات" if ar else "No punches yet",history="سجل الحركات" if ar else "Punch history",logout="خروج" if ar else "Sign out",locating="جاري تحديد الموقع" if ar else "Locating…",error="تعذر تحديد الموقع، تحقق من الأذونات" if ar else "Location unavailable. Check permissions.")
    labels={"in":t["clockin"],"out":t["clockout"]}
    history=[(ts,labels.get(kind,kind),distance) for ts,kind,distance in rows]
    return render_template_string("""<!doctype html><html lang="{{lang}}" dir="{{'rtl' if ar else 'ltr'}}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#09233e"><title>ZIGTech Attendance</title><style>{{style|safe}}
    .mobile-shell{max-width:620px;margin:auto;padding:16px}.mobile-head{display:flex;justify-content:space-between;align-items:center;gap:12px}.mobile-hero{background:#09233e;color:white;border-radius:20px;padding:24px;margin:16px 0}.mobile-hero h1{color:white;margin:10px 0}.mobile-hero p{color:#e2e8f0}.mobile-actions{display:grid;grid-template-columns:1fr 1fr;gap:12px}.mobile-actions button{min-height:90px;border-radius:16px;font-size:16px;font-weight:bold;background:#087f5b;color:white}.mobile-actions button:last-child{background:#b45309}.mobile-actions button:disabled{opacity:.6}.mobile-footer{margin:20px 0;text-align:center}.mobile-shell .panel{border-radius:18px}.mobile-shell a{padding:8px}
    </style><main class="mobile-shell"><header class="mobile-head"><strong>ZIGTech Attendance</strong><nav><a href="/mobile?lang=ar" lang="ar">عربي</a><a href="/mobile?lang=en" lang="en">EN</a></nav></header><section class="mobile-hero"><h1>{{t.welcome}} {{name}}</h1><p>{{t.last}}</p>{% if history_rows %}<strong>{{history_rows[0][1]}}</strong><p>{{history_rows[0][0]}}</p>{% else %}<p>{{t.empty}}</p>{% endif %}</section><section class="panel">{% for message in get_flashed_messages() %}<p role="status">{{message}}</p>{% endfor %}<p>{{t.privacy}}</p><form id="punch" method="post" action="/mobile/punch"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="lat"><input type="hidden" name="lon"><input type="hidden" name="accuracy"><input type="hidden" name="kind"><div class="mobile-actions"><button type="button" onclick="locate('in')">{{t.clockin}}</button><button type="button" onclick="locate('out')">{{t.clockout}}</button></div></form><p id="message" role="status" aria-live="polite"></p></section><section class="panel">{% if vapid %}<section><button type="button" onclick="pushToggle(true)">{{"تفعيل الإشعارات" if ar else "Enable notifications"}}</button> <button type="button" onclick="pushToggle(false)">{{"إلغاء الإشعارات" if ar else "Disable notifications"}}</button><p id="push-message" role="status"></p></section>{% endif %}<h2>{{t.history}}</h2>{{history|safe}}</section><form class="mobile-footer" method="post" action="/mobile/logout"><input type="hidden" name="csrf" value="{{token}}"><button>{{t.logout}}</button></form></main><script>const messages={{t|tojson}};const vapid={{vapid|tojson}};async function pushToggle(enable){const m=document.getElementById('push-message');try{if(!('serviceWorker' in navigator)||!('PushManager' in window))throw Error();if(enable&&await Notification.requestPermission()!=='granted')throw Error();const reg=await navigator.serviceWorker.register('/mobile/sw.js');let sub=await reg.pushManager.getSubscription();if(enable&&!sub){const k=atob(vapid.replace(/-/g,'+').replace(/_/g,'/')+'='.repeat((4-vapid.length%4)%4));sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:Uint8Array.from(k,c=>c.charCodeAt(0))})}if(sub){const data=sub.toJSON();const form=new URLSearchParams({csrf:{{token|tojson}},action:enable?'add':'remove',endpoint:sub.endpoint,p256dh:data.keys.p256dh,auth:data.keys.auth});const res=await fetch('/mobile/push',{method:'POST',body:form});if(!res.ok)throw Error();if(!enable)await sub.unsubscribe()}m.textContent=enable?{{("تم تفعيل الإشعارات" if ar else "Notifications enabled")|tojson}}:{{("تم إلغاء الإشعارات" if ar else "Notifications disabled")|tojson}}}catch(e){m.textContent={{("تعذر تغيير الإشعارات" if ar else "Unable to change notifications")|tojson}}}}function locate(kind){const f=document.getElementById('punch'),m=document.getElementById('message'),buttons=f.querySelectorAll('button');if(!navigator.geolocation){m.textContent=messages.error;return}buttons.forEach(b=>b.disabled=true);m.textContent=messages.locating;navigator.geolocation.getCurrentPosition(p=>{f.elements.lat.value=p.coords.latitude;f.elements.lon.value=p.coords.longitude;f.elements.accuracy.value=p.coords.accuracy;f.elements.kind.value=kind;f.submit()},()=>{m.textContent=messages.error;buttons.forEach(b=>b.disabled=false)},{enableHighAccuracy:true,maximumAge:0,timeout:15000})}</script></html>""",style=STYLE,vapid=os.getenv("ZIGTECH_VAPID_PUBLIC_KEY",""),lang=lang,ar=ar,t=t,name=employee[1],token=csrf(),history_rows=history,history=table(["التوقيت","الحركة","المسافة (م)"] if ar else ["Time","Action","Distance (m)"],history))

@app.post("/mobile/punch")
def mobile_punch():
    company,pin=session["mobile_company"],session["mobile_pin"]
    if not subscription_open(company): abort(403)
    employee=mobile_employee(company,pin)
    if not employee: abort(403)
    branch=employee[0]
    sites=query("SELECT lat,lon,radius FROM zig_mobile_sites WHERE company=? AND branch=?",(company,branch))
    if not sites: return mobile_notice("لم يتم تحديد موقع الفرع، تواصل مع الإدارة","Branch location not configured. Contact your manager.",409)
    try:
        lat,lon=coordinates(request.form.get("lat"),request.form.get("lon"))
        accuracy=float(request.form.get("accuracy"))
        kind=request.form.get("kind")
        if not math.isfinite(accuracy) or not 0<accuracy<=100 or kind not in ("in","out"): raise ValueError()
    except (ValueError,TypeError): abort(400)
    a,b,r=sites[0]
    distance=distance_m(lat,lon,float(a),float(b))
    if distance+accuracy>int(r): return mobile_notice("أنت خارج نطاق الفرع أو دقة الموقع غير كافية","Outside permitted location or insufficient GPS accuracy",403)
    ts=datetime.now(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d %H:%M:%S")
    result=query("""INSERT INTO zig_mobile_events
        SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (
        SELECT 1 FROM zig_mobile_events WHERE company=? AND pin=? AND ts>=datetime(?,'-60 seconds'))
        ON CONFLICT(company,pin,ts) DO NOTHING RETURNING id""",
        (secrets.token_hex(16),company,pin,branch,ts,kind,int(distance),int(accuracy),company,pin,ts))
    if not result: return mobile_notice("انتظر دقيقة قبل تسجيل حركة أخرى","Please wait before recording another punch",409)
    flash("تم تسجيل الحركة بنجاح" if mobile_language()=="ar" else "Punch recorded successfully")
    return redirect("/mobile")

@app.get("/mobile/sw.js")
def mobile_worker():
    return Response("""self.addEventListener('push',event=>{event.waitUntil(self.registration.showNotification('ZIGTech Attendance',{body:'Open ZIGTech to check your attendance reminders.',tag:'zigtech-reminder'}))});self.addEventListener('notificationclick',event=>{event.notification.close();event.waitUntil(clients.openWindow('/mobile'))});""",mimetype="application/javascript")

@app.post("/mobile/push")
def mobile_push():
    company,pin=session["mobile_company"],session["mobile_pin"]
    if not mobile_employee(company,pin): abort(403)
    endpoint=request.form.get("endpoint","")
    if not endpoint or len(endpoint)>2048: abort(400)
    if request.form.get("action")=="remove":
        query("DELETE FROM zig_push_subscriptions WHERE endpoint=? AND company=? AND pin=?",(endpoint,company,pin))
        return jsonify(ok=True)
    if not os.getenv("ZIGTECH_VAPID_PUBLIC_KEY"): abort(503)
    try:
        parsed=urlsplit(endpoint)
        allowed=("fcm.googleapis.com","updates.push.services.mozilla.com","web.push.apple.com")
        if parsed.scheme!="https" or parsed.username or parsed.password or parsed.port not in (None,443) or parsed.hostname not in allowed: raise ValueError()
        keys=[request.form.get(k,"") for k in ("p256dh","auth")]
        raw=[base64.urlsafe_b64decode(k+"="*(-len(k)%4)) for k in keys if len(k)<=100]
        if len(raw)!=2 or len(raw[0])!=65 or raw[0][0]!=4 or len(raw[1])!=16: raise ValueError()
    except (ValueError,TypeError): abort(400)
    query("INSERT INTO zig_push_subscriptions VALUES (?,?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET company=excluded.company,pin=excluded.pin,p256dh=excluded.p256dh,auth=excluded.auth",(endpoint,company,pin,*keys))
    return jsonify(ok=True)

@app.post("/mobile/logout")
def mobile_logout():
    lang=mobile_language()
    session.clear()
    return redirect("/mobile/login?lang="+lang)

def attendance_alerts(day,rows,shifts,now):
    alerts=[]
    for r in rows:
        if r["shift"] not in shifts: continue
        starts,ends=shifts[r["shift"]]
        start=datetime.fromisoformat(day+" "+starts)
        end=datetime.fromisoformat(day+" "+ends)
        if end<start: end+=timedelta(days=1)
        target=r["pin"]+" / "+r["name"]
        if r["status"] in ("Leave","Holiday"): continue
        if r["status"]=="Absent" and now>=end:
            alerts.append(("غياب",target,r["branch"],"لا توجد حركة حضور"))
        if r["status"]=="Missing punch" and now>=end+timedelta(hours=1):
            alerts.append(("بصمة ناقصة",target,r["branch"],"راجع حركة الانصراف"))
        if r["late"]!="—" and int(r["late"])>0:
            alerts.append(("تأخير",target,r["branch"],r["late"]+" دقيقة"))
    return alerts

@app.route("/company/schedules",methods=["GET","POST"])
def company_schedules():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    if request.method=="POST":
        if not subscription_open(company): abort(403)
        try:
            kind=request.form.get("kind")
            if kind=="shift":
                name=value("name",80)
                a,b=value("starts",5),value("ends",5)
                if datetime.strptime(a,"%H:%M")==datetime.strptime(b,"%H:%M"): raise ValueError()
                query("INSERT INTO zig_shift_versions VALUES (?,?,?,?,?)",("company-shift-"+secrets.token_hex(16),company,name,a,b))
            elif kind=="holiday":
                day=date.fromisoformat(value("day",10)).isoformat()
                if day<today_sa().isoformat(): abort(400)
                query("INSERT INTO zig_company_holidays VALUES (?,?,?) ON CONFLICT(company,day) DO UPDATE SET name=excluded.name",(company,day,value("name",100)))
            elif kind=="holiday_remove":
                day=date.fromisoformat(value("day",10)).isoformat()
                if day<today_sa().isoformat(): abort(400)
                query("DELETE FROM zig_company_holidays WHERE company=? AND day=?",(company,day))
            elif kind in ("assign","leave"):
                pin=value("pin",64)
                if not mobile_employee(company,pin): abort(403)
                if kind=="assign":
                    shift=value("shift",100)
                    if not query("SELECT 1 FROM zig_shift_versions WHERE id=? AND company=?",(shift,company)): abort(403)
                    effective=date.fromisoformat(value("effective",10)).isoformat()
                    if effective<today_sa().isoformat(): abort(400)
                    result=query("INSERT INTO zig_schedule_history VALUES (?,?,?,?) ON CONFLICT(company,pin,effective) DO NOTHING RETURNING pin",(company,pin,effective,shift))
                    if not result: abort(409)
                else:
                    a,b=value("starts",10),value("ends",10)
                    if date.fromisoformat(a)>date.fromisoformat(b): raise ValueError()
                    query("INSERT INTO zig_company_leaves VALUES (?,?,?,?,?,?)",(secrets.token_hex(16),company,pin,a,b,value("leave_kind",80)))
            else: abort(400)
        except ValueError: abort(400)
        audit_event(company,kind,request.form.get("pin") or request.form.get("name",""))
        return redirect("/company/schedules")
    shifts=query("SELECT id,name,starts,ends FROM zig_shift_versions WHERE company=? ORDER BY name,starts,ends",(company,))
    assigned=query("SELECT s.pin,c.name,s.effective,c.starts,c.ends FROM zig_schedule_history s JOIN zig_shift_versions c ON c.id=s.shift AND c.company=s.company WHERE s.company=? ORDER BY s.effective DESC",(company,))
    leaves=query("SELECT pin,starts,ends,kind FROM zig_company_leaves WHERE company=? ORDER BY starts DESC",(company,))
    holidays=query("SELECT day,name FROM zig_company_holidays WHERE company=? ORDER BY day DESC",(company,))
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{{style|safe}}</style><main><h1>الشيفتات والإجازات</h1><a href="/company">رجوع</a><section class="panel"><h2>إضافة شيفت</h2><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="shift"><label>الاسم<input name="name" required></label><label>البداية<input type="time" name="starts" required></label><label>النهاية<input type="time" name="ends" required></label><button>حفظ</button></form>{{shift_table|safe}}</section><section class="panel"><h2>تعيين شيفت</h2><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="assign"><label>رقم الموظف<input name="pin" required></label><label>الشيفت<select name="shift">{% for id,name,a,b in shifts %}<option value="{{id}}">{{name}} ({{a}}–{{b}})</option>{% endfor %}</select></label><label>تاريخ السريان<input type="date" name="effective" min="{{today}}" value="{{today}}" required></label><button>حفظ</button></form>{{assigned|safe}}</section><section class="panel"><h2>تسجيل إجازة</h2><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="leave"><label>الموظف<input name="pin" required></label><label>من<input type="date" name="starts" required></label><label>إلى<input type="date" name="ends" required></label><label>النوع<input name="leave_kind" required></label><button>حفظ</button></form>{{leaves|safe}}</section><section class="panel"><h2>العطلات الرسمية</h2><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="holiday"><label>التاريخ<input type="date" name="day" min="{{today}}" required></label><label>اسم العطلة<input name="name" required></label><button>حفظ</button></form>{% for day,name in holidays %}<form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="kind" value="holiday_remove"><input type="hidden" name="day" value="{{day}}"><span>{{day}} — {{name}}</span>{% if day>=today %}<button>إلغاء العطلة</button>{% endif %}</form>{% endfor %}</section></main></html>""",style=STYLE,token=csrf(),holidays=holidays,shifts=shifts,shift_table=table(["الشيفت","البداية","النهاية"],[x[1:] for x in shifts]),today=today_sa().isoformat(),assigned=table(["الموظف","الشيفت","تاريخ السريان","البداية","النهاية"],assigned),leaves=table(["الموظف","من","إلى","النوع"],leaves))

@app.get("/company/alerts")
def company_alerts():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    day=request.args.get("date",today_sa().isoformat())
    try:
        parsed=date.fromisoformat(day)
        if parsed>today_sa(): abort(400)
    except ValueError: abort(400)
    now=datetime.now(ZoneInfo("Asia/Riyadh")).replace(tzinfo=None)
    shifts={n:(a,b) for n,a,b in query("SELECT name,starts,ends FROM zig_shifts UNION ALL SELECT id,starts,ends FROM zig_shift_versions")}
    alerts=attendance_alerts(day,report_rows(day,company),shifts,now)
    devices=query("""SELECT d.sn,d.name,b.display_name,t.last_seen FROM zig_devices d
        JOIN zig_branch_company b ON b.branch=d.branch
        LEFT JOIN terminals t ON t.sn=d.sn WHERE b.company_id=?""",(company,))
    for sn,name,branch,seen in devices:
        if device_archived(sn): continue
        state=device_status(seen,now)
        if state!="Online": alerts.append(("اتصال الجهاز",sn+" / "+name,branch,state))
    subscription=query("SELECT plan,expires,active FROM zig_subscriptions WHERE company=?",(company,))
    if subscription:
        plan,expires,active=subscription[0]
        if int(active)==0: alerts.append(("اشتراك",plan,"","الاشتراك موقوف"))
        elif expires:
            remaining=(date.fromisoformat(expires)-today_sa()).days
            if remaining<0: alerts.append(("اشتراك",plan,"","الاشتراك منتهي"))
            elif remaining<=14: alerts.append(("اشتراك",plan,"",str(remaining)+" يوم متبقٍ"))
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{{style|safe}}</style><main><header><h1>مركز التنبيهات</h1><a class="btn secondary" href="/company">رجوع</a></header><section class="panel"><form method="get" class="fields"><label>تاريخ الحضور<input type="date" name="date" value="{{day}}" max="{{today}}"></label><button>عرض</button></form><p>تنبيهات الحضور للموظفين المعينين على شيفت فقط؛ حالة الأجهزة والاشتراك لحظية. لا يتم إرسال إشعارات خارجية.</p><h2>{{count}} تنبيه</h2>{{report|safe}}</section></main></html>""",style=STYLE,day=day,today=today_sa().isoformat(),count=len(alerts),report=table(["النوع","الموظف / الجهاز","الفرع","التفاصيل"],alerts))

def device_archived(sn):
    return bool(query("""SELECT 1 FROM zig_archives a JOIN zig_branch_company b ON b.company_id=a.company
        JOIN zig_devices d ON d.branch=b.branch AND d.sn=a.ident WHERE a.kind='device' AND a.ident=? AND a.day<=?""",(sn,today_sa().isoformat())))

@app.route("/company/archives",methods=["GET","POST"])
def company_archives():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    if request.method=="POST":
        if not subscription_open(company): abort(403)
        try:
            kind=value("kind",16)
            ident=value("ident",100)
            if kind=="employee":
                if not mobile_employee(company,ident): abort(403)
            elif kind=="device":
                if not query("SELECT 1 FROM zig_devices d JOIN zig_branch_company b ON b.branch=d.branch WHERE d.sn=? AND b.company_id=?",(ident,company)): abort(403)
            else: abort(400)
            day=(today_sa()+timedelta(days=1)).isoformat() if kind=="employee" else today_sa().isoformat()
            result=query("INSERT INTO zig_archives VALUES (?,?,?,?) ON CONFLICT(company,kind,ident) DO NOTHING RETURNING ident",(company,kind,ident,day))
            if not result: abort(409)
            audit_event(company,"archive_"+kind,ident)
        except ValueError: abort(400)
        return redirect("/company/archives")
    rows=query("SELECT kind,ident,day FROM zig_archives WHERE company=? ORDER BY day DESC",(company,))
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{{style|safe}}</style><main><h1>الأرشيف</h1><a href="/company">رجوع</a><section class="panel"><p>أرشفة الموظف تبدأ غداً بتوقيت الرياض؛ إيقاف استقبال بيانات الجهاز يبدأ اليوم. لا تُحذف البيانات التاريخية. لا يمكن إلغاء الأرشفة من هذه الصفحة.</p><form method="post" class="fields"><input type="hidden" name="csrf" value="{{token}}"><label>النوع<select name="kind"><option value="employee">موظف</option><option value="device">جهاز</option></select></label><label>الرقم / Serial<input name="ident" required></label><button>أرشفة</button></form>{{report|safe}}</section></main></html>""",style=STYLE,token=csrf(),report=table(["النوع","الرقم","تاريخ السريان"],rows))

@app.get("/company/audit")
def company_audit():
    if not can_export_company(): abort(403)
    rows=query("SELECT ts,actor,action,target FROM zig_audit WHERE company=? ORDER BY ts DESC LIMIT 500",(session["company_id"],))
    return render_template_string("""<!doctype html><html dir="rtl" lang="ar"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>{{style|safe}}</style><main><h1>سجل النشاط</h1><a href="/company">رجوع</a>{{report|safe}}</main></html>""",style=STYLE,report=table(["التوقيت","المستخدم","العملية","الرقم"],rows))

@app.get("/company/export")
def company_export():
    if not can_export_company(): abort(403)
    day=request.args.get("date",today_sa().isoformat())
    try: date.fromisoformat(day)
    except ValueError: abort(400)
    out=StringIO();out.write("\\ufeff")
    writer=csv.writer(out)
    writer.writerow(COMPANY_REPORT_HEADERS)
    branch,pin=company_filters(session["company_id"])
    for row in company_detail(session["company_id"],day,branch,pin):
        writer.writerow([csv_safe(v if v is not None else "") for v in row])
    return Response(out.getvalue(),mimetype="text/csv",headers={"Content-Disposition":'attachment; filename="company-attendance.csv"'})

@app.get("/company/monthly.xlsx")
def company_monthly():
    if not can_export_company(): abort(403)
    from flask import send_file
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    month=request.args.get("month",today_sa().strftime("%Y-%m"))
    try:
        first=date.fromisoformat(month+"-01")
        count=calendar.monthrange(first.year,first.month)[1]
    except ValueError: abort(400)
    company=session["company_id"]
    branch,pin=company_filters(company)
    wb=Workbook()
    ws=wb.active
    ws.title="Attendance"
    ws.sheet_view.rightToLeft=True
    ws.append(["التاريخ"]+COMPANY_REPORT_HEADERS)
    for cell in ws[1]:
        cell.font=Font(bold=True,color="FFFFFF")
        cell.fill=PatternFill("solid",fgColor="172554")
    for n in range(1,count+1):
        day=date(first.year,first.month,n).isoformat()
        for row in company_detail(company,day,branch,pin):
            ws.append([day]+[csv_safe(v) if v is not None else "" for v in row])
    ws.freeze_panes="A2"
    ws.auto_filter.ref=ws.dimensions
    for col,width in zip("ABCDEFGHIJK",[15,20,30,25,24,24,15,18,18,18,20]):
        ws.column_dimensions[col].width=width
    out=BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(out,as_attachment=True,download_name="attendance-"+month+".xlsx",mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.get("/company/print")
def company_print():
    if not can_export_company(): abort(403)
    company=session["company_id"]
    month=request.args.get("month",today_sa().strftime("%Y-%m"))
    try:
        first=date.fromisoformat(month+"-01")
        count=calendar.monthrange(first.year,first.month)[1]
    except ValueError: abort(400)
    name=query("SELECT name_ar FROM zig_companies WHERE id=?",(company,))
    if not name: abort(403)
    logos=query("SELECT png_base64 FROM zig_company_logos WHERE company_id=?",(company,))
    filter_branch,filter_pin=company_filters(company)
    totals={}
    for n in range(1,count+1):
        day=date(first.year,first.month,n).isoformat()
        for pin,person,branch,a,b,hours,late,early,ot,status in company_detail(company,day,filter_branch,filter_pin):
            key=(pin,person,branch)
            v=totals.setdefault(key,[0,0,0,0,0])
            if hours!="—":
                h,m=map(int,hours.split(":"));v[0]+=h*60+m
            for i,x in enumerate((late,early,ot),1):
                if x!="—": v[i]+=int(x)
            if status=="Missing punch": v[4]+=1
    rows=[list(k)+["%d:%02d"%(v[0]//60,v[0]%60)]+v[1:] for k,v in totals.items()]
    return render_template_string("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>body{font:14px Arial,sans-serif;color:#172554;padding:24px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd5e0;padding:8px;text-align:right}th{background:#eef2f7}img{max-width:140px;max-height:70px}tr{break-inside:avoid}@page{size:A4 landscape;margin:12mm}@media print{button,a{display:none}body{padding:0}thead{display:table-header-group}}</style><header>{% if logo %}<img src="data:image/png;base64,{{logo}}" alt="Logo">{% endif %}<h1>{{name}}</h1><h2>ملخص الحضور الشهري — {{month}}</h2></header><button onclick="window.print()">طباعة / حفظ PDF</button>{{report|safe}}<p>المدة بين أول وآخر بصمة؛ الإضافي تقديري وليس اعتماداً للرواتب. الأرقام غير المتاحة لا تدخل في المجاميع.</p></html>""",name=name[0][0],month=month,logo=logos[0][0] if logos else "",report=table(["الرقم","الموظف","الفرع","إجمالي المدة","التأخير (د)","المبكر (د)","الإضافي (د)","البصمات الناقصة"],rows))

@app.post("/company/logout")
def company_logout():
    session.clear()
    return redirect("/company/login")

if __name__=="__main__":
    app.run(host=os.getenv("HOST","0.0.0.0"),port=int(os.getenv("PORT",8000)))
