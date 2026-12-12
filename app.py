import sqlite3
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
from datetime import datetime, date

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
    query("CREATE TABLE IF NOT EXISTS zig_admin (id INTEGER PRIMARY KEY, password_hash TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS zig_login_attempts (bucket INTEGER PRIMARY KEY, count INTEGER NOT NULL)")
    query("""CREATE TABLE IF NOT EXISTS zig_tenants (id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL, domain TEXT NOT NULL UNIQUE COLLATE NOCASE, port INTEGER NOT NULL, plan TEXT NOT NULL CHECK(plan IN ('fixed','life')), starts TEXT NOT NULL, ends TEXT, enabled INTEGER NOT NULL DEFAULT 1, CHECK((plan='life' AND ends IS NULL) OR (plan='fixed' AND ends IS NOT NULL)))""")
    query("CREATE TABLE IF NOT EXISTS zig_tenant_audit (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, action TEXT NOT NULL, created TEXT NOT NULL)")
    query("CREATE TABLE IF NOT EXISTS tenant_branches (tenant_id TEXT NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(tenant_id,code))")
    query("CREATE TABLE IF NOT EXISTS tenant_employees (tenant_id TEXT NOT NULL, pin TEXT NOT NULL, name TEXT NOT NULL, department TEXT NOT NULL, branch TEXT NOT NULL, PRIMARY KEY(tenant_id,pin))")
    query("CREATE TABLE IF NOT EXISTS tenant_devices (sn TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, branch TEXT NOT NULL, last_seen TEXT, enabled INTEGER NOT NULL DEFAULT 1)")
    query("CREATE TABLE IF NOT EXISTS tenant_punches (tenant_id TEXT NOT NULL, sn TEXT NOT NULL, pin TEXT NOT NULL, ts TEXT NOT NULL, status TEXT NOT NULL, verify TEXT NOT NULL, PRIMARY KEY(tenant_id,sn,pin,ts,status,verify))")
    query("CREATE INDEX IF NOT EXISTS tenant_punches_report ON tenant_punches(tenant_id,ts,pin)")
    query("CREATE TABLE IF NOT EXISTS tenant_shifts (tenant_id TEXT NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT NOT NULL, grace INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(tenant_id,code))")
    query("CREATE TABLE IF NOT EXISTS tenant_shift_assignments (tenant_id TEXT NOT NULL, pin TEXT NOT NULL, shift_code TEXT NOT NULL, PRIMARY KEY(tenant_id,pin))")
    query("CREATE TABLE IF NOT EXISTS tenant_leaves (tenant_id TEXT NOT NULL, id TEXT NOT NULL, pin TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(tenant_id,id))")

_initialized = False
@app.before_request
def protect_routes():
    global _initialized
    if os.getenv("VERCEL") and not cloud_ready():
        return Response("ZIGTech setup pending: configure Turso.",503)
    if (os.getenv("VERCEL") or os.getenv("ZIGTECH_PRODUCTION") == "1") and len(os.getenv("ZIGTECH_SESSION_SECRET","")) < 32:
        return Response("Configure an independent ZIGTECH_SESSION_SECRET (32+ characters).",503)
    secret = os.getenv("ZIGTECH_ADMIN_PASSWORD","")
    device_request = request.path.startswith("/iclock/")
    if device_request:
        if os.getenv("ZIGTECH_DEVICE_TEST_MODE") != "1":
            abort(503)
        if os.getenv("VERCEL") and not request.is_secure and request.headers.get("X-Forwarded-Proto") != "https":
            abort(403)
    else:
        if len(secret) < 8:
            return Response("Configure ZIGTECH_ADMIN_PASSWORD (8+ characters).",503)
        if request.path == "/login" and request.method == "GET":
            return None
        if request.path != "/login" and not (session.get("admin") or session.get("tenant")):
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
    if device_request:
        sn=request.args.get("SN","")
        device=query("SELECT tenant_id,enabled FROM tenant_devices WHERE sn=?",(sn,))
        if device:
            tenant=tenant_by_id(device[0][0])
            # ADMS serial and Host are routing identifiers, NOT authentication.
            # Tenant device traffic is test-only until a secure gateway is configured.
            if not tenant or not int(device[0][1]) or not int(tenant[9]) or request.host.split(":")[0].lower()!=tenant[4]: abort(403)
            from flask import g
            g.tenant_device=tenant[0]
            return None
        allowed = {x.strip() for x in os.getenv("ZIGTECH_DEVICE_SERIALS","").split(",") if x.strip()}
        allowed.update(x[0] for x in query("SELECT sn FROM zig_devices"))
        if request.args.get("SN","") not in allowed:
            abort(403)
    elif request.path != "/login":
        if session.get("tenant") and not session.get("admin"):
            tenant = tenant_by_id(session["tenant"])
            if not tenant or session.get("version") != tenant_version(tenant):
                session.clear()
                return redirect(url_for("login"))
            # Fail closed: never expose legacy global employee/device/report routes to tenants.
            if request.path not in ("/workspace", "/logout", "/workspace/manage", "/workspace/report.csv", "/workspace/monthly.xlsx", "/workspace/policies"):
                if request.path == "/" and request.method == "GET": return redirect("/workspace")
                abort(403)
            if request.path not in ("/workspace", "/logout") and tenant_state(tenant)!="Active": abort(403)
            return None
        if session.get("version") != admin_version():
            session.clear()
            return redirect(url_for("login"))

@app.after_request
def no_cache(response):
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    return response

def heartbeat(sn):
    from flask import g
    tenant=getattr(g,"tenant_device",None)
    if tenant:
        query("UPDATE tenant_devices SET last_seen=? WHERE tenant_id=? AND sn=?",(datetime.now(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d %H:%M:%S"),tenant,sn))
        return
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
        from flask import g
        tenant=getattr(g,"tenant_device",None)
        for i in range(0,len(rows),50):
            chunk=rows[i:i+50]
            if tenant:
                query("INSERT OR IGNORE INTO tenant_punches(tenant_id,sn,pin,ts,status,verify) VALUES "+",".join(["(?,?,?,?,?,?)"]*len(chunk)),tuple(v for row in chunk for v in (tenant,)+row))
            else:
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

@app.route("/api/devices")
def devices():
    return jsonify([{"serial":sn,"last_seen":seen} for sn,seen in query("SELECT sn,last_seen FROM terminals ORDER BY sn")])

def records(day):
    date.fromisoformat(day)
    rows=query("""WITH daily AS (SELECT pin,MIN(ts) AS first,MAX(ts) AS last FROM punches WHERE ts>=? AND ts<? GROUP BY pin),
    pins AS (SELECT pin FROM staff UNION SELECT pin FROM daily)
    SELECT pins.pin,COALESCE(staff.name,pins.pin),COALESCE(staff.department,''),daily.first,daily.last
    FROM pins LEFT JOIN staff ON staff.pin=pins.pin LEFT JOIN daily ON daily.pin=pins.pin ORDER BY pins.pin""",(day+" 00:00:00",day+" 23:59:59~"))
    return [{"pin":p,"name":n,"dept":d,"time_in":a[11:] if a else "--:--","time_out":b[11:] if b and b!=a else "--:--","status":"Present" if a else "Absent"} for p,n,d,a,b in rows]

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
    cw.writerow(["Date","ID","Employee","Department","Clock In","Clock Out","Status"])
    for day in days:
        for r in records(day):
            cw.writerow([csv_safe(v) for v in [day,r["pin"],r["name"],r["dept"],r["time_in"],r["time_out"],r["status"]]])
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
:root{--navy:#09233e;--ink:#13253b;--orange:#f26022;--muted:#64748b;--line:#e3e8ee;--bg:#f7f9fb}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 'Cairo',Tahoma,Arial,sans-serif}
a{text-decoration:none;color:inherit}button,input,select{font:inherit}button{cursor:pointer}
.layout{display:grid;grid-template-columns:245px minmax(0,1fr);min-height:100vh}
aside{background:var(--navy);color:white;padding:24px 18px}aside a{display:block;padding:11px 14px;border-radius:8px;margin:5px 0;color:#dce7f2}aside a:hover,aside a.active{background:#ffffff18;color:white;border-inline-start:3px solid var(--orange)}
.brand{font-size:24px;font-weight:800;letter-spacing:1px}.brand b{color:var(--orange)}small{color:var(--muted)}aside small{color:#b5c9dc}
main{min-width:0;padding:26px}header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:20px}
h1,h2,p{margin:0 0 12px}h1{font-size:26px}h2{font-size:17px}.panel{background:white;border:1px solid var(--line);border-radius:12px;padding:20px;margin:16px 0;box-shadow:0 2px 8px #09233e08}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.kpi{background:white;border:1px solid var(--line);border-top:3px solid var(--orange);border-radius:10px;padding:16px}.kpi strong{font-size:30px;display:block}
form.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;align-items:end}label{display:block;font-size:13px;font-weight:bold}input,select{width:100%;min-width:0;border:1px solid #ccd7e2;border-radius:7px;padding:10px;background:white;color:var(--ink)}button,.btn{display:inline-block;background:var(--orange);color:white;border:0;border-radius:7px;padding:10px 16px;font-weight:bold}.secondary{background:var(--navy)}.outline{background:white;color:var(--navy);border:1px solid var(--line)}
.table{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:start;padding:12px;border-bottom:1px solid var(--line)}th{background:#eff3f7;font-size:13px}tr:hover td{background:#fbfcfd}
.notice{padding:12px;border-radius:8px;background:#fff1e8;border:1px solid #fed7bd;margin-bottom:12px}.status{font-weight:bold}.foot{margin-top:24px;color:var(--muted);font-size:12px;text-align:center}
.login{max-width:430px;margin:7vh auto;padding:32px;background:white;border:1px solid var(--line);border-radius:18px}.login label{margin-top:16px}.login button{width:100%;margin-top:22px}
@media(max-width:850px){.layout{grid-template-columns:1fr}aside{padding:12px}aside nav{display:flex;overflow:auto;gap:5px}aside nav a{white-space:nowrap}main{padding:14px}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.login{margin:24px 14px}}
"""
STYLE += """
html{min-width:0}body{font-style:normal;line-height:1.7;font-weight:500}body,main,.panel,.cards,.layout{min-width:0} .layout{grid-template-columns:236px minmax(0,1fr)} aside{position:sticky;top:0;height:100dvh;overflow:auto} aside a{font-size:14px;font-weight:600;line-height:1.6;border-inline-start:3px solid transparent} .brand{letter-spacing:0;line-height:1.35} main{padding:32px;max-width:1700px;width:100%;margin:auto;align-self:start} header{margin-bottom:24px} h1{font-size:25px;font-weight:800;overflow-wrap:anywhere} .panel{overflow:hidden;padding:22px;border-radius:10px;box-shadow:0 2px 5px #09233e06} .cards{gap:16px}.kpi{border-top:1px solid var(--line);border-inline-start:3px solid var(--orange);padding:20px}.kpi strong{font-variant-numeric:tabular-nums;line-height:1.4}.kpi small{font-size:13px}.fields{grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))!important} .fields label{min-width:0;overflow-wrap:anywhere} input,select{display:block;margin-top:5px;min-height:44px;font-style:normal} input:focus,select:focus,button:focus-visible,a:focus-visible{outline:2px solid #f26022;outline-offset:2px} button,.btn{min-height:44px;text-align:center;font-size:13px;display:inline-flex;align-items:center;justify-content:center;white-space:normal} .table{max-width:100%;overscroll-behavior-inline:contain} th,td{font-size:13px;line-height:1.6;white-space:nowrap} th{background:#edf2f7;color:#09233e;font-weight:700} tbody tr:nth-child(even){background:#fafbfd} .table tbody tr:hover td{background:#eef4f8} .login-wrap{min-height:100dvh;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.login-side{background:#09233e;color:white;padding:clamp(28px,6vw,90px);display:flex;flex-direction:column;justify-content:center;gap:16px}.login-side h1{font-size:clamp(28px,4vw,48px)}.login-side p{color:#b8ccdc;max-width:470px}.login{width:min(100% - 32px,440px);margin:auto;padding:34px;box-shadow:0 8px 30px #09233e0a}.login .brand{margin-bottom:10px}.login button{display:flex}.foot{overflow-wrap:anywhere}.mobile-nav{display:none}
@media(max-width:850px){.layout{grid-template-columns:minmax(0,1fr)} aside{position:static;height:auto;overflow:visible;padding:14px} aside nav{display:none;flex-direction:column;max-height:60vh;overflow:auto;margin-top:10px} aside details[open] nav{display:flex} .mobile-nav{display:block;cursor:pointer;color:white;font-size:14px;padding:8px 0}main{padding:16px}.panel{padding:14px}.cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.kpi{padding:14px}.kpi strong{font-size:25px}.login-wrap{grid-template-columns:minmax(0,1fr)}.login-side{padding:24px;min-height:180px}.login-side h1{font-size:24px}.login{margin:24px auto}.fields{grid-template-columns:repeat(auto-fit,minmax(min(100%,145px),1fr))!important}}
@media(min-width:851px){aside details>summary{display:none}aside details>nav{display:block!important}}
@media(max-width:420px){main{padding:12px}.panel{padding:10px}.fields{grid-template-columns:minmax(0,1fr)!important}header h1{font-size:20px}.login{padding:22px}.kpi small{font-size:11px}}
"""
STYLE += """
:root{--navy:#081725;--ink:#101d2b;--orange:#b84d12;--muted:#43586c;--line:#a8b8c7;--bg:#c5cfd9}
body{font-size:13px;color:var(--ink);background:var(--bg)}.layout{grid-template-columns:minmax(0,1fr)}aside{height:auto;position:sticky;top:0;z-index:10;padding:10px 20px;background:#081725;display:flex;align-items:center;gap:18px;flex-wrap:wrap}aside .brand{font-size:20px;white-space:nowrap}aside details{flex:1;min-width:0}aside a{font-size:12px;margin:0;padding:8px 10px;border-radius:4px;white-space:nowrap;border-inline-start:0}aside a.active{background:#b84d12;border-inline-start:0}main{padding:18px;max-width:1800px}header{margin-bottom:12px;padding-bottom:10px}h1{font-size:18px}h2{font-size:15px}.panel{background:#dce4ec;border-radius:6px;padding:14px;margin:10px 0;box-shadow:none}.cards{gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr))}.kpi{background:#203c57;color:white;border:0;border-radius:6px;padding:12px}.kpi:nth-child(2){background:#195345}.kpi:nth-child(3){background:#70343e}.kpi:nth-child(4){background:#79502a}.kpi:nth-child(5){background:#394569}.kpi:nth-child(6){background:#285160}.kpi small{color:#e0eaf3;font-size:12px}.kpi strong{font-size:24px}input,select{background:#edf2f6;border-color:#a8b8c7;min-height:38px;padding:7px}button,.btn{min-height:38px;padding:7px 12px;border-radius:4px}th{background:#aebfce;color:#10283d}td,th{font-size:12px;padding:8px}tbody tr:nth-child(even){background:#c9d5e0}.table tbody tr:hover td{background:#bfcfdd}.login{background:#dce4ec;border-radius:10px}.login-side{background:#081725}.login-side h1{font-size:clamp(24px,3vw,38px)}.login label{font-size:13px}.foot{font-size:11px}
@media(min-width:851px){aside details>nav{display:flex!important;flex-wrap:wrap;gap:4px}aside small{display:none}}
@media(max-width:850px){aside{position:static;display:block;padding:12px}aside details>nav{max-height:50vh}main{padding:12px}.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.kpi strong{font-size:22px}.panel{padding:10px}}
"""
STYLE += """
:root{--navy:#070708;--ink:#151821;--orange:#435dda;--muted:#646b7a;--line:#d9dde5;--bg:#e8eaef}
aside{background:#070708}aside a.active{background:#435dda}.panel,.login{background:#fff;border-radius:16px}.cards .kpi{background:#fff;color:#151821;border:1px solid var(--line);border-radius:16px}.kpi small{color:var(--muted)}.kpi strong{color:var(--ink)}input,select{background:#f0f2f6;border-color:var(--line)}th{background:#e8eaef}tbody tr:nth-child(even){background:#f0f2f6}.login-side{background:#070708}.btn.outline{background:var(--bg);color:var(--ink)}.brand b{color:#839bff}
html[data-theme=dark]{--navy:#070708;--ink:#f5f6f8;--orange:#839bff;--muted:#9b9da8;--line:#28282e;--bg:#121214}
html[data-theme=dark] .panel,html[data-theme=dark] .login,html[data-theme=dark] .cards .kpi{background:#070708;color:var(--ink)}html[data-theme=dark] input,html[data-theme=dark] select,html[data-theme=dark] th,html[data-theme=dark] tbody tr:nth-child(even){background:#17171b;color:var(--ink)}html[data-theme=dark] .table tbody tr:hover td{background:#222228}html[data-theme=dark] .notice{background:#272127;border-color:#4b414b;color:#f5f6f8}html[data-theme=dark] button:not(.secondary),html[data-theme=dark] .btn:not(.secondary):not(.outline){color:#080a14}
.theme-switch{position:fixed;bottom:12px;inset-inline-end:12px;z-index:20;background:var(--navy);color:white!important;border:1px solid var(--line);padding:8px 12px;border-radius:12px}
"""
SHELL = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ZIGTech Time Attends</title><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800&display=swap" rel="stylesheet"><style>{{style|safe}}</style><script>try{document.documentElement.dataset.theme=localStorage.getItem("zig-theme")||"dark"}catch(e){document.documentElement.dataset.theme="dark"}</script></head><body><button type="button" class="theme-switch" aria-label="Toggle light and dark mode" onclick="const h=document.documentElement;h.dataset.theme=h.dataset.theme===\'dark\'?\'light\':\'dark\';try{localStorage.setItem(\'zig-theme\',h.dataset.theme)}catch(e){}">☀ / ☾</button>
{% if logged %}<div class="layout"><aside><div class="brand"><b>ZIG</b>TECH</div><small>TIME ATTENDS / ADMS</small><details open><summary class="mobile-nav">القائمة الرئيسية / Menu</summary><nav>
{% for key,title in nav %}<a class="{{'active' if page==key else ''}}" href="/?page={{key}}">{{title}}</a>{% endfor %}
</nav></details></aside><main><header><div><small>ZIGTech / {{title}}</small><h1>{{title}}</h1></div><form method="post" action="/logout"><input type="hidden" name="csrf" value="{{token}}"><button class="secondary">تسجيل الخروج</button></form></header>
{% for message in get_flashed_messages() %}<div class="notice">{{message}}</div>{% endfor %}
{{body|safe}}<div class="foot">Developed by naderelsayed · ZIGTech · Based on ZKTeco ADMS Attendance Dashboard (MIT)</div></main></div>
{% else %}<div class="login-wrap"><section class="login-side"><div class="brand"><b>ZIG</b>TECH · YAQOUB</div><h1>إدارة الحضور والانصراف</h1><p>منصة موحدة لإدارة الموظفين والفروع وأجهزة البصمة.</p><p dir="ltr">Workforce management · ADMS cloud</p></section><div class="login"><div class="brand"><b>ZIG</b>TECH</div><small>TIME ATTENDS</small><h1>تسجيل الدخول</h1><p>نظام إدارة الحضور والانصراف</p>{% for message in get_flashed_messages() %}<div class="notice">{{message}}</div>{% endfor %}
<form method="post"><input type="hidden" name="csrf" value="{{token}}"><label>اسم المستخدم<input name="username" autocomplete="username" required></label><label>كلمة المرور<input name="password" type="password" autocomplete="current-password" required></label><button>دخول النظام</button></form><div class="foot">Developed by naderelsayed</div></div></div>{% endif %}</body></html>"""
NAV=[("dashboard","لوحة التحكم"),("employees","الموظفون"),("companies","الشركات"),("branches","الفروع"),("shifts","الدوام والشيفتات"),("leaves","الإجازات"),("devices","أجهزة البصمة"),("transactions","سجلات البصمة"),("reports","التقارير"),("settings","الإعدادات")]
def shell(page,body="",logged=True):
    nav=[("workspace","لوحة الشركة / Workspace")] if session.get("tenant") and not session.get("admin") else NAV + [("tenants","إدارة حسابات الشركات")]
    return render_template_string(SHELL,style=STYLE,logged=logged,nav=nav,page=page,title=dict(nav).get(page,""),body=body,token=csrf())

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
        username=request.form.get("username","").strip().lower()[:120]
        if username!="admin":
            found=query("SELECT id,name,username,password_hash,domain,port,plan,starts,ends,enabled FROM zig_tenants WHERE username=?",(username,))
            if found and check_password_hash(found[0][3],request.form.get("password","")[:256]):
                tenant=found[0]
                session.clear()
                session["tenant"]=tenant[0]
                session["version"]=tenant_version(tenant)
                session.permanent=True
                csrf()
                return redirect("/workspace")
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

def report_rows(day):
    rows=records(day)
    assignments={p:(b,s) for p,b,s in query("SELECT pin,branch,shift FROM zig_assignments")}
    shifts={n:(a,b) for n,a,b in query("SELECT name,starts,ends FROM zig_shifts")}
    leaves={p for (p,) in query("SELECT DISTINCT pin FROM zig_leaves WHERE starts<=? AND ends>=?",(day,day))}
    for r in rows:
        r["branch"],r["shift"]=assignments.get(r["pin"],("",""))
        r["hours"]="—"
        r["late"]="—"
        a,b=r["time_in"],r["time_out"]
        if a!="--:--" and b!="--:--":
            secs=(datetime.strptime(b,"%H:%M:%S")-datetime.strptime(a,"%H:%M:%S")).total_seconds()
            r["hours"]="%d:%02d"%(secs//3600,(secs%3600)//60)
        if a!="--:--" and b=="--:--":
            r["status"]="Missing punch"
        if r["pin"] in leaves and r["status"]=="Absent":
            r["status"]="Leave"
        if a!="--:--" and r["shift"] in shifts:
            start,_=shifts[r["shift"]]
            r["late"]=str(max(0,int((datetime.strptime(a,"%H:%M:%S")-datetime.strptime(start,"%H:%M")).total_seconds()//60)))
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
            if datetime.strptime(b,"%H:%M")<=datetime.strptime(a,"%H:%M"):
                raise ValueError("الشيفت الليلي غير مدعوم في هذه النسخة")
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
            ip=value("ip",45,False)
            if ip: ip=str(ipaddress.ip_address(ip))
            port=value("port",5,False) or "443"
            if not port.isdigit() or not 1<=int(port)<=65535: raise ValueError("Invalid port")
            query("INSERT INTO zig_devices(sn,name,branch) VALUES (?,?,?) ON CONFLICT(sn) DO UPDATE SET name=excluded.name,branch=excluded.branch",(s,n,b))
            query("INSERT INTO zig_device_network(sn,ip,port) VALUES (?,?,?) ON CONFLICT(sn) DO UPDATE SET ip=excluded.ip,port=excluded.port",(s,ip,port))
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
    keys=["pin","name","dept","branch","shift","time_in","time_out","hours","late","status"]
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
    employees=query("SELECT s.pin,s.name,s.department FROM staff s JOIN zig_assignments a ON a.pin=s.pin WHERE a.branch=? ORDER BY s.pin",(branch,))
    # Scope both staff and source device to the selected branch.
    logs=query("""SELECT p.pin,substr(p.ts,1,10),MIN(p.ts),MAX(p.ts) FROM punches p
       JOIN zig_devices d ON p.sn=d.sn JOIN zig_assignments a ON a.pin=p.pin
       WHERE d.branch=? AND a.branch=? AND p.ts>=? AND p.ts<? GROUP BY p.pin,substr(p.ts,1,10)""",
       (branch,branch,first.isoformat(),end.isoformat()))
    lookup={(p,d):(a,b) for p,d,a,b in logs}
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
                z.value="="+y.coordinate+"-"+x.coordinate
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
    if page=="tenants": return redirect("/admin/tenants")
    if page=="workspace": return redirect("/workspace")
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
            body=render_template_string('<div class="cards">{% for title,n in cards %}<div class="kpi"><small>{{title}}</small><strong>{{n}}</strong></div>{% endfor %}</div>',cards=[("الموظفون",len(report)),("الحضور",sum(r["status"] in ("Present","Missing punch") for r in report)),("لا توجد بصمة",sum(r["status"]=="Absent" for r in report)),("التأخير",sum(r["late"].isdigit() and int(r["late"])>0 for r in report)),("الإجازات",sum(r["status"]=="Leave" for r in report)),("الأجهزة المسجلة",devices_count)])
        body+=panel(render_template_string("""<form method="get" class="fields"><input type="hidden" name="page" value="{{page}}"><label>تاريخ التقرير<input type="date" name="date" value="{{day}}"></label><label>الفرع<select name="branch"><option value="">جميع الفروع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><button>عرض</button><a class="btn secondary" href="/reports/export?date={{day}}">تصدير يومي CSV</a><a class="btn outline" href="/api/export_month?month={{day[:7]}}">تصدير شهري CSV</a></form>""",page=page,day=day,branches=branches,branch_filter=branch_filter))
        if page=="reports":
            body+=panel(render_template_string("""<h2>التقرير الشهري المجمع / Monthly report</h2><form class="fields" method="get" action="/reports/monthly.xlsx"><label>الفرع<select required name="branch"><option value="">اختر الفرع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><label>الشهر<input type="month" name="month" value="{{day[:7]}}" required></label><label>لغة التقرير<select name="lang"><option value="ar">العربية</option><option value="en">English</option></select></label><button>تصدير Excel (.xlsx)</button></form><small>يتم احتساب المدة بين أول وآخر بصمة من أجهزة الفرع. لا يتم افتراض الغياب في أيام الراحة غير المحددة.</small>""",branches=branches,branch_filter=branch_filter,day=day))
        headers=["الرقم","الموظف","القسم","الفرع","الشيفت","أول بصمة","آخر بصمة","المدة","تأخير (دقيقة)","الحالة"]
        keys=["pin","name","dept","branch","shift","time_in","time_out","hours","late","status"]
        rows=[[r[k] for k in keys] for r in report]
    elif page=="employees":
        fields=[("pin","رقم الموظف","text",[]),("name","الاسم","text",[]),("department","القسم","text",[]),("branch","الفرع","select",branches),("shift","الشيفت","select",shifts)]
        headers=["رقم الموظف","الاسم","القسم","الفرع","الشيفت"]
        rows=query("SELECT staff.pin,name,department,COALESCE(branch,''),COALESCE(shift,'') FROM staff LEFT JOIN zig_assignments ON staff.pin=zig_assignments.pin ORDER BY staff.pin")
    elif page=="companies":
        fields=[("id","كود الشركة","text",[]),("name_ar","اسم الشركة بالعربية","text",[]),("name_en","Company name","text",[]),("logo","شعار الشركة (اختياري)","file",[])]
        headers=["الكود","الاسم بالعربية","English name","Logo"]
        rows=query("SELECT c.id,c.name_ar,c.name_en,CASE WHEN l.company_id IS NULL THEN '—' ELSE '✓' END FROM zig_companies c LEFT JOIN zig_company_logos l ON c.id=l.company_id ORDER BY c.id")
    elif page=="branches":
        fields=[("branch_key","كود الفرع (فريد)","text",[]),("name","اسم الفرع","text",[]),("company","كود الشركة","select",[r[0] for r in query("SELECT id FROM zig_companies ORDER BY id")])]
        headers=["كود الفرع","الفرع","الشركة"]
        rows=query("SELECT z.name,COALESCE(b.display_name,z.name),COALESCE(c.name_ar,'') FROM zig_branches z LEFT JOIN zig_branch_company b ON z.name=b.branch LEFT JOIN zig_companies c ON b.company_id=c.id ORDER BY z.name")
    elif page=="shifts":
        fields=[("name","اسم الشيفت","text",[]),("starts","بداية الدوام","time",[]),("ends","نهاية الدوام","time",[])]
        headers=["الشيفت","البداية","النهاية"];rows=query("SELECT name,starts,ends FROM zig_shifts")
    elif page=="leaves":
        fields=[("pin","رقم الموظف","select",[r[0] for r in query("SELECT pin FROM staff")]),("starts","من","date",[]),("ends","إلى","date",[]),("kind","نوع الإجازة","text",[])]
        headers=["الموظف","من","إلى","النوع"];rows=query("SELECT pin,starts,ends,kind FROM zig_leaves ORDER BY starts DESC")
    elif page=="devices":
        fields=[("sn","Serial Number","text",[]),("name","اسم الجهاز","text",[]),("branch","الفرع","select",branches),("ip","IP Address","text",[]),("port","Port","number",[])]
        headers=["السيريال","الاسم","الفرع","IP Address","Port","آخر اتصال (الرياض)"]
        rows=query("SELECT d.sn,d.name,d.branch,COALESCE(n.ip,''),COALESCE(n.port,''),COALESCE(t.last_seen,'لم يتصل') FROM zig_devices d LEFT JOIN terminals t ON d.sn=t.sn LEFT JOIN zig_device_network n ON d.sn=n.sn")
        body=panel("ADMS: استخدم عنوان الاستضافة والمنفذ 443 إذا كان الجهاز يدعم HTTPS. التسجيل متاح بدون حد ترخيص برمجي؛ استقبال البيانات في وضع الاختبار فقط حتى اعتماد مصادقة الأجهزة.")
    elif page=="transactions":
        branch_filter=request.args.get("branch","")
        body=panel(render_template_string("""<form method="get" class="fields"><input type="hidden" name="page" value="transactions"><label>التاريخ<input type="date" name="date" value="{{day}}"></label><label>الفرع<select name="branch"><option value="">جميع الفروع</option>{% for b in branches %}<option value="{{b}}" {% if b==branch_filter %}selected{% endif %}>{{b}}</option>{% endfor %}</select></label><button>عرض الحركات</button></form><small>أحدث 1000 حركة في التاريخ المحدد</small>""",day=day,branches=branches,branch_filter=branch_filter))
        headers=["التوقيت","رقم الموظف","الموظف","الفرع","الجهاز","الحالة"]
        rows=query("SELECT p.ts,p.pin,COALESCE(s.name,p.pin),COALESCE(d.branch,''),p.sn,p.status FROM punches p LEFT JOIN zig_devices d ON p.sn=d.sn LEFT JOIN staff s ON p.pin=s.pin WHERE p.ts>=? AND p.ts<? AND (?='' OR d.branch=?) ORDER BY p.ts DESC LIMIT 1000",(day+" 00:00:00",day+" 23:59:59~",branch_filter,branch_filter))
    elif page=="settings":
        fields=[("current","الباسورد الحالي","password",[]),("new","الباسورد الجديد","password",[]),("confirm","تأكيد الباسورد","password",[])]
    if fields:
        body+=panel(render_template_string(FIELDS,page=page,fields=fields,token=csrf()))
    if headers: body+=panel(table(headers,rows))
    return shell(page,body)


# Tenant provisioning is deliberately isolated from the legacy single-admin tables.
def tenant_by_id(key):
    rows=query("SELECT id,name,username,password_hash,domain,port,plan,starts,ends,enabled FROM zig_tenants WHERE id=?",(key,))
    return rows[0] if rows else None

def tenant_version(row):
    return hashlib.sha256(row[3].encode()).hexdigest()

def tenant_state(row):
    now=today_sa().isoformat()
    if not int(row[9]): return "Suspended"
    if row[7]>now: return "Pending"
    if row[6]=="fixed" and row[8]<now: return "Expired"
    return "Active"

def require_super_admin():
    if not session.get("admin") or session.get("tenant"): abort(403)

def audit_tenant(key,action):
    query("INSERT INTO zig_tenant_audit(id,tenant_id,action,created) VALUES (?,?,?,?)",(secrets.token_hex(16),key,action,datetime.now(ZoneInfo("Asia/Riyadh")).isoformat()))

def license_fields():
    plan=value("plan",10)
    if plan not in ("fixed","life"): raise ValueError("Invalid plan")
    starts=date.fromisoformat(value("starts",10)).isoformat()
    ends=date.fromisoformat(value("ends",10)).isoformat() if plan=="fixed" else None
    if ends and ends<starts: raise ValueError("End date precedes start date")
    return plan,starts,ends

def domain_fields():
    import re
    domain=value("domain",100).lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.duckdns\.org",domain): raise ValueError("Enter a registered DuckDNS hostname")
    port=int(value("port",5))
    if not 1<=port<=65535: raise ValueError("Invalid port")
    return domain,port

TENANT_ADMIN = """
<section class="panel"><h2>إنشاء حساب شركة / New company</h2>
<form class="fields" method="post" action="/admin/tenants">
<input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="create">
<label>اسم الشركة<input name="name" required maxlength="120"></label>
<label>Username<input name="username" required maxlength="64" autocomplete="off"></label>
<label>كلمة المرور المؤقتة<input type="password" name="password" minlength="12" maxlength="128" required autocomplete="new-password"></label>
<label>DuckDNS domain<input name="domain" placeholder="company.duckdns.org" required></label>
<label>ADMS Port<input type="number" name="port" min="1" max="65535" value="443" required></label>
<label>الترخيص<select name="plan"><option value="life">مدى الحياة</option><option value="fixed">مدة محددة</option></select></label>
<label>بداية الترخيص<input type="date" name="starts" value="{{today}}" required></label>
<label>الانتهاء (للمدة المحددة)<input type="date" name="ends"></label>
<button>إنشاء الحساب</button>
</form><p><small>الدومين يضاف يدويًا؛ لا يتم إنشاؤه أو اختباره تلقائيًا.</small></p></section>
<div class="cards">{% for label,n in counts %}<div class="kpi"><small>{{label}}</small><strong>{{n}}</strong></div>{% endfor %}</div>
{% for c,state in tenants %}
<section class="panel"><h2>{{c[1]}} · {{c[2]}} · {{state}}</h2><p dir="ltr">{{c[4]}}:{{c[5]}} | {{c[6]}} | {{c[8] or 'Lifetime'}}</p>
<form class="fields" method="post" action="/admin/tenants"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="update"><input type="hidden" name="id" value="{{c[0]}}">
<label>Domain<input name="domain" value="{{c[4]}}" required></label>
<label>Port<input type="number" name="port" value="{{c[5]}}" min="1" max="65535" required></label>
<label>Plan<select name="plan"><option value="life" {% if c[6]=='life' %}selected{% endif %}>Lifetime</option><option value="fixed" {% if c[6]=='fixed' %}selected{% endif %}>Fixed</option></select></label>
<label>Starts<input type="date" name="starts" value="{{c[7]}}" required></label><label>Ends<input type="date" name="ends" value="{{c[8] or ''}}"></label>
<label>Status<select name="enabled"><option value="1" {% if c[9]|int %}selected{% endif %}>Enabled</option><option value="0" {% if not c[9]|int %}selected{% endif %}>Suspended</option></select></label>
<button>حفظ الترخيص والاتصال</button></form>
<form class="fields" method="post" action="/admin/tenants"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="reset"><input type="hidden" name="id" value="{{c[0]}}"><label>كلمة مرور جديدة<input type="password" name="password" minlength="12" maxlength="128" required autocomplete="new-password"></label><button class="secondary">إعادة تعيين كلمة المرور</button></form></section>
{% endfor %}
"""

@app.route("/admin/tenants",methods=["GET","POST"])
def tenant_admin():
    require_super_admin()
    if request.method=="POST":
        try:
            action=value("action",16)
            if action=="create":
                import re
                username=value("username",64).lower()
                if username=="admin" or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}",username): raise ValueError("Invalid or reserved username")
                name=value("name")
                password=value("password",128)
                if len(password)<12: raise ValueError("Password must be at least 12 characters")
                domain,port=domain_fields()
                plan,starts,ends=license_fields()
                if query("SELECT 1 FROM zig_tenants WHERE username=? OR domain=?",(username,domain)): raise ValueError("Username or domain already exists")
                key=secrets.token_hex(16)
                query("INSERT INTO zig_tenants(id,name,username,password_hash,domain,port,plan,starts,ends,enabled) VALUES (?,?,?,?,?,?,?,?,?,1)",(key,name,username,generate_password_hash(password),domain,port,plan,starts,ends))
                audit_tenant(key,"create")
            elif action in ("update","reset"):
                key=value("id",64)
                if not tenant_by_id(key): abort(404)
                if action=="update":
                    domain,port=domain_fields()
                    plan,starts,ends=license_fields()
                    enabled=value("enabled",1)
                    if enabled not in ("0","1"): raise ValueError("Invalid status")
                    if query("SELECT 1 FROM zig_tenants WHERE domain=? AND id<>?",(domain,key)): raise ValueError("Domain already exists")
                    query("UPDATE zig_tenants SET domain=?,port=?,plan=?,starts=?,ends=?,enabled=? WHERE id=?",(domain,port,plan,starts,ends,int(enabled),key))
                else:
                    password=value("password",128)
                    if len(password)<12: raise ValueError("Password must be at least 12 characters")
                    query("UPDATE zig_tenants SET password_hash=? WHERE id=?",(generate_password_hash(password),key))
                audit_tenant(key,action)
            else: abort(400)
            flash("تم الحفظ")
        except ValueError as exc: flash(str(exc))
        except (sqlite3.IntegrityError,RuntimeError): flash("تعذر الحفظ. راجع تكرار اسم المستخدم أو الدومين.")
        return redirect("/admin/tenants")
    tenants=query("SELECT id,name,username,NULL,domain,port,plan,starts,ends,enabled FROM zig_tenants ORDER BY name")
    states=[(c,tenant_state(c)) for c in tenants]
    counts=[("الشركات",len(states)),("نشطة",sum(x[1]=="Active" for x in states)),("مدى الحياة",sum(x[0][6]=="life" for x in states)),("غير نشطة",sum(x[1]!="Active" for x in states))]
    return shell("tenants",render_template_string(TENANT_ADMIN,token=csrf(),today=today_sa().isoformat(),tenants=states,counts=counts))

TENANT_WORKSPACE = """
<div class="cards"><div class="kpi"><small>الشركة / Company</small><strong>{{c[1]}}</strong></div><div class="kpi"><small>License status</small><strong>{{state}}</strong></div><div class="kpi"><small>License type</small><strong>{{'Lifetime' if c[6]=='life' else 'Fixed'}}</strong></div><div class="kpi"><small>Remaining days</small><strong>{{remaining}}</strong></div></div>
<section class="panel"><h2>الترخيص / License &amp; Connection</h2><div class="table"><table><tbody>
<tr><th>License ID</th><td>{{c[0]}}</td></tr><tr><th>Username</th><td>{{c[2]}}</td></tr><tr><th>Activated / starts</th><td>{{c[7]}}</td></tr><tr><th>Expires</th><td>{{c[8] or 'Lifetime'}}</td></tr><tr><th>ADMS Domain</th><td dir="ltr">{{c[4]}}</td></tr><tr><th>Port</th><td>{{c[5]}}</td></tr>
</tbody></table></div>
{% if state=='Active' %}<h2>إعداد جهاز البصمة</h2><pre id="adms-config" dir="ltr">Server Mode: ADMS
Enable Domain Name: ON
Server Address: {{c[4]}}
Server Port: {{c[5]}}
Proxy: OFF</pre><button type="button" onclick="navigator.clipboard.writeText(document.getElementById('adms-config').textContent).then(()=>this.textContent='تم النسخ').catch(()=>this.textContent='انسخ النص يدويًا')">نسخ بيانات الربط</button>
<p><small>الدومين والبورت مخصصان من الإدارة، ولم يتم التحقق من اتصال الجهاز.</small></p>{% else %}<p class="notice">الترخيص غير نشط. تواصل مع إدارة ZIGTech.</p>{% endif %}
</section>
"""
@app.get("/workspace")
def tenant_workspace():
    if session.get("admin"): return redirect("/admin/tenants")
    c=tenant_by_id(session.get("tenant",""))
    if not c: abort(403)
    state=tenant_state(c)
    remaining="∞" if c[6]=="life" else max(0,(date.fromisoformat(c[8])-today_sa()).days)
    body=render_template_string(TENANT_WORKSPACE,c=c,state=state,remaining=remaining)
    if state=="Active":
        key=c[0]
        branches=query("SELECT code,name FROM tenant_branches WHERE tenant_id=? ORDER BY name",(key,))
        employees=query("SELECT pin,name,department,branch FROM tenant_employees WHERE tenant_id=? ORDER BY pin",(key,))
        devices=query("SELECT sn,name,branch,COALESCE(last_seen,'—'),enabled FROM tenant_devices WHERE tenant_id=? ORDER BY sn",(key,))
        day=request.args.get("date",today_sa().isoformat())
        try: day=date.fromisoformat(day).isoformat()
        except ValueError: abort(400)
        rows=tenant_report(key,day)
        body+=tenant_policy_panel(key)
        body+=render_template_string(TENANT_OPERATIONS,token=csrf(),branches=branches,employees=employees,devices=devices,rows=rows,day=day,counts=[("الموظفون",len(employees)),("لديهم بصمة",sum(bool(x[3]) for x in rows)),("لا توجد بصمة",sum(not x[3] for x in rows)),("الأجهزة",len(devices))])
    return shell("workspace",body)


def tenant_context():
    c=tenant_by_id(session.get("tenant",""))
    if session.get("admin") or not c or tenant_state(c)!="Active": abort(403)
    return c[0]

def tenant_report(key,day):
    # The tenant_id is always derived from the authenticated session, never a form.
    from datetime import timedelta
    end=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    return query("""SELECT e.pin,e.name,e.branch,MIN(p.ts),MAX(p.ts)
        FROM tenant_employees e LEFT JOIN tenant_punches p
        ON p.tenant_id=e.tenant_id AND p.pin=e.pin AND p.ts>=? AND p.ts<?
        WHERE e.tenant_id=? GROUP BY e.pin,e.name,e.branch ORDER BY e.pin""",(day,end,key))

TENANT_OPERATIONS = """
<div class="cards">{% for label,n in counts %}<div class="kpi"><small>{{label}}</small><strong>{{n}}</strong></div>{% endfor %}</div>
<section class="panel"><h2>الفروع / Branches</h2><form class="fields" method="post" action="/workspace/manage"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="branch"><label>Code<input name="code" required></label><label>اسم الفرع<input name="name" required></label><button>حفظ الفرع</button></form><div class="table"><table><thead><tr><th>Code</th><th>Name</th></tr></thead><tbody>{% for b in branches %}<tr><td>{{b[0]}}</td><td>{{b[1]}}</td></tr>{% endfor %}</tbody></table></div></section>
<section class="panel"><h2>الموظفون / Employees</h2><form class="fields" method="post" action="/workspace/manage"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="employee"><label>Employee PIN<input name="pin" required></label><label>الاسم<input name="name" required></label><label>Department<input name="department"></label><label>Branch<select name="branch" required>{% for b in branches %}<option value="{{b[0]}}">{{b[1]}}</option>{% endfor %}</select></label><button>حفظ الموظف</button></form><div class="table"><table><thead><tr><th>PIN</th><th>Name</th><th>Department</th><th>Branch</th></tr></thead><tbody>{% for e in employees %}<tr>{% for v in e %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</tbody></table></div></section>
<section class="panel"><h2>الأجهزة / Devices</h2><p><small>تسجيل السيريال للتجربة فقط؛ مصادقة الأجهزة والإنتاج لم تعتمد بعد.</small></p><form class="fields" method="post" action="/workspace/manage"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="device"><label>Serial number<input name="sn" required></label><label>اسم الجهاز<input name="name" required></label><label>Branch<select name="branch" required>{% for b in branches %}<option value="{{b[0]}}">{{b[1]}}</option>{% endfor %}</select></label><button>تسجيل جهاز</button></form><div class="table"><table><thead><tr><th>Serial</th><th>Name</th><th>Branch</th><th>Last seen (Riyadh)</th><th>Enabled</th></tr></thead><tbody>{% for d in devices %}<tr>{% for v in d %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</tbody></table></div></section>
<section class="panel"><h2>الحضور اليومي / Daily attendance</h2><form class="fields" method="get" action="/workspace"><label>Date<input type="date" name="date" value="{{day}}" required></label><button>عرض</button><a class="btn outline" href="/workspace/report.csv?date={{day}}">CSV</a></form><div class="table"><table><thead><tr><th>PIN</th><th>Name</th><th>Branch</th><th>First punch</th><th>Last punch</th></tr></thead><tbody>{% for r in rows %}<tr><td>{{r[0]}}</td><td>{{r[1]}}</td><td>{{r[2]}}</td><td>{{r[3] or '—'}}</td><td>{{r[4] if r[4]!=r[3] else '—'}}</td></tr>{% endfor %}</tbody></table></div><small>أول وآخر بصمة حسب اليوم التقويمي؛ الشيفتات الليلية لم تعتمد بعد.</small></section>
"""

@app.post("/workspace/manage")
def tenant_manage():
    key=tenant_context()
    try:
        action=value("action",16)
        name=value("name")
        if action=="branch":
            code=value("code",64)
            query("INSERT INTO tenant_branches(tenant_id,code,name) VALUES (?,?,?) ON CONFLICT(tenant_id,code) DO UPDATE SET name=excluded.name",(key,code,name))
        elif action in ("employee","device"):
            branch=value("branch",64)
            if not query("SELECT 1 FROM tenant_branches WHERE tenant_id=? AND code=?",(key,branch)): raise ValueError("Invalid branch")
            if action=="employee":
                pin=value("pin",64)
                dept=value("department",120,False)
                query("INSERT INTO tenant_employees(tenant_id,pin,name,department,branch) VALUES (?,?,?,?,?) ON CONFLICT(tenant_id,pin) DO UPDATE SET name=excluded.name,department=excluded.department,branch=excluded.branch",(key,pin,name,dept,branch))
            else:
                sn=value("sn",100)
                # Do not let a client claim existing legacy devices.
                if query("SELECT 1 FROM zig_devices WHERE sn=?",(sn,)) or sn in {x.strip() for x in os.getenv("ZIGTECH_DEVICE_SERIALS","").split(",")}: raise ValueError("Serial unavailable")
                query("INSERT INTO tenant_devices(sn,tenant_id,name,branch) VALUES (?,?,?,?) ON CONFLICT(sn) DO NOTHING",(sn,key,name,branch))
                if not query("SELECT 1 FROM tenant_devices WHERE sn=? AND tenant_id=?",(sn,key)): raise ValueError("Serial unavailable")
        else: abort(400)
        flash("تم الحفظ")
    except ValueError as exc: flash(str(exc))
    except (sqlite3.IntegrityError,RuntimeError): flash("تعذر الحفظ")
    return redirect("/workspace")

@app.get("/workspace/report.csv")
def tenant_csv():
    key=tenant_context()
    try: day=date.fromisoformat(request.args.get("date",today_sa().isoformat())).isoformat()
    except ValueError: abort(400)
    out=StringIO()
    out.write("\ufeff")
    writer=csv.writer(out)
    writer.writerow(["PIN","Employee","Branch","First punch","Last punch"])
    for pin,name,branch,a,b in tenant_report(key,day):
        writer.writerow([csv_safe(x or "") for x in (pin,name,branch,a,b if b!=a else None)])
    return Response(out.getvalue(),mimetype="text/csv",headers={"Content-Disposition":'attachment; filename="attendance-'+day+'.csv"'})


def tenant_policy_panel(key):
    shifts=query("SELECT code,name,starts,ends,grace FROM tenant_shifts WHERE tenant_id=? ORDER BY code",(key,))
    employees=query("SELECT pin,name FROM tenant_employees WHERE tenant_id=? ORDER BY pin",(key,))
    assignments=query("SELECT pin,shift_code FROM tenant_shift_assignments WHERE tenant_id=? ORDER BY pin",(key,))
    leaves=query("SELECT pin,starts,ends,kind FROM tenant_leaves WHERE tenant_id=? ORDER BY starts DESC",(key,))
    return render_template_string("""
<section class="panel"><h2>الشيفتات / Shifts</h2>
<form class="fields" method="post" action="/workspace/policies"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="shift">
<label>Code<input name="code" required></label><label>Name<input name="name" required></label><label>Start<input type="time" name="starts" required></label><label>End<input type="time" name="ends" required></label><label>Grace (minutes)<input type="number" name="grace" min="0" max="120" value="0" required></label><button>حفظ الشيفت</button></form>
<table><thead><tr><th>Code</th><th>Name</th><th>Start</th><th>End</th><th>Grace</th></tr></thead><tbody>{% for row in shifts %}<tr>{% for v in row %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</tbody></table>
<form class="fields" method="post" action="/workspace/policies"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="assign"><label>Employee<select name="pin" required>{% for e in employees %}<option value="{{e[0]}}">{{e[1]}}</option>{% endfor %}</select></label><label>Shift<select name="code" required>{% for x in shifts %}<option value="{{x[0]}}">{{x[1]}}</option>{% endfor %}</select></label><button>تعيين الشيفت</button></form>
<p>{% for a in assignments %}{{a[0]}} → {{a[1]}} · {% endfor %}</p></section>
<section class="panel"><h2>الإجازات / Leaves</h2><form class="fields" method="post" action="/workspace/policies"><input type="hidden" name="csrf" value="{{token}}"><input type="hidden" name="action" value="leave"><label>Employee<select name="pin" required>{% for e in employees %}<option value="{{e[0]}}">{{e[1]}}</option>{% endfor %}</select></label><label>From<input type="date" name="starts" required></label><label>To<input type="date" name="ends" required></label><label>Type<input name="kind" required></label><button>تسجيل إجازة</button></form>
<table><tbody>{% for row in leaves %}<tr>{% for v in row %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</tbody></table></section>
<section class="panel"><h2>التقرير الشهري / Monthly Excel</h2><form class="fields" method="get" action="/workspace/monthly.xlsx"><label>Month<input type="month" name="month" value="{{month}}" required></label><label>Branch<select name="branch"><option value="">All branches</option>{% for b in branches %}<option value="{{b[0]}}">{{b[1]}}</option>{% endfor %}</select></label><button>Excel</button></form><small>حساب أول وآخر بصمة، التأخير والإضافي التقديري؛ لا يعتبر كشف رواتب معتمدًا.</small></section>
""",token=csrf(),shifts=shifts,employees=employees,assignments=assignments,leaves=leaves,month=today_sa().strftime("%Y-%m"),branches=query("SELECT code,name FROM tenant_branches WHERE tenant_id=? ORDER BY name",(key,)))

@app.post("/workspace/policies")
def tenant_policies():
    key=tenant_context()
    try:
        action=value("action",16)
        if action=="shift":
            code=value("code",64);name=value("name")
            starts=datetime.strptime(value("starts",5),"%H:%M").strftime("%H:%M")
            ends=datetime.strptime(value("ends",5),"%H:%M").strftime("%H:%M")
            grace=int(value("grace",3))
            if starts==ends or not 0<=grace<=120: raise ValueError("Invalid shift")
            query("INSERT INTO tenant_shifts(tenant_id,code,name,starts,ends,grace) VALUES (?,?,?,?,?,?) ON CONFLICT(tenant_id,code) DO UPDATE SET name=excluded.name,starts=excluded.starts,ends=excluded.ends,grace=excluded.grace",(key,code,name,starts,ends,grace))
        elif action in ("assign","leave"):
            pin=value("pin",64)
            if not query("SELECT 1 FROM tenant_employees WHERE tenant_id=? AND pin=?",(key,pin)): raise ValueError("Unknown employee")
            if action=="assign":
                code=value("code",64)
                if not query("SELECT 1 FROM tenant_shifts WHERE tenant_id=? AND code=?",(key,code)): raise ValueError("Unknown shift")
                query("INSERT INTO tenant_shift_assignments(tenant_id,pin,shift_code) VALUES (?,?,?) ON CONFLICT(tenant_id,pin) DO UPDATE SET shift_code=excluded.shift_code",(key,pin,code))
            else:
                starts=date.fromisoformat(value("starts",10)).isoformat();ends=date.fromisoformat(value("ends",10)).isoformat()
                if ends<starts: raise ValueError("Invalid dates")
                if query("SELECT 1 FROM tenant_leaves WHERE tenant_id=? AND pin=? AND starts<=? AND ends>=?",(key,pin,ends,starts)): raise ValueError("Overlapping leave")
                query("INSERT INTO tenant_leaves(tenant_id,id,pin,starts,ends,kind) VALUES (?,?,?,?,?,?)",(key,secrets.token_hex(16),pin,starts,ends,value("kind",64)))
        else: abort(400)
        flash("تم الحفظ")
    except (ValueError,sqlite3.IntegrityError,RuntimeError): flash("راجع البيانات المدخلة")
    return redirect("/workspace")

@app.get("/workspace/monthly.xlsx")
def tenant_monthly_xlsx():
    from datetime import timedelta
    from bisect import bisect_left
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    key=tenant_context()
    try: first=datetime.strptime(request.args.get("month",today_sa().strftime("%Y-%m")),"%Y-%m").date().replace(day=1)
    except ValueError: abort(400)
    days=calendar.monthrange(first.year,first.month)[1]
    last=first+timedelta(days=days)
    branch=request.args.get("branch","")
    if branch and not query("SELECT 1 FROM tenant_branches WHERE tenant_id=? AND code=?",(key,branch)): abort(400)
    employees=query("""SELECT e.pin,e.name,e.branch,s.starts,s.ends,s.grace FROM tenant_employees e LEFT JOIN tenant_shift_assignments a ON a.tenant_id=e.tenant_id AND a.pin=e.pin LEFT JOIN tenant_shifts s ON s.tenant_id=a.tenant_id AND s.code=a.shift_code WHERE e.tenant_id=? AND (?='' OR e.branch=?) ORDER BY e.pin""",(key,branch,branch))
    punches={}
    for pin,ts in query("SELECT pin,ts FROM tenant_punches WHERE tenant_id=? AND ts>=? AND ts<? ORDER BY ts",(key,first.isoformat(),(last+timedelta(days=1)).isoformat())):
        punches.setdefault(pin,[]).append(datetime.fromisoformat(ts))
    leaves={}
    for pin,a,b in query("SELECT pin,starts,ends FROM tenant_leaves WHERE tenant_id=? AND starts<? AND ends>=?",(key,last.isoformat(),first.isoformat())):
        leaves.setdefault(pin,[]).append((a,b))
    wb=Workbook();ws=wb.active;ws.title="Attendance"
    ws.append(["PIN","Employee","Branch","Date","First punch","Last punch","Worked min","Late min","Overtime min","Status"])
    totals=wb.create_sheet("Totals");totals.append(["PIN","Employee","Branch","Worked min","Late min","Overtime min","Present days","Leave days","No punch days","Missing punch days"])
    for pin,name,b,start,end,grace in employees:
        times=punches.get(pin,[]);work=late=extra=present=leave_days=absent=missing=0
        for i in range(days):
            d=first+timedelta(days=i);mid=datetime.combine(d,datetime.min.time());nextmid=mid+timedelta(days=1)
            scheduled=bool(start and end)
            if scheduled:
                sh=datetime.combine(d,datetime.strptime(start,"%H:%M").time());en=datetime.combine(d,datetime.strptime(end,"%H:%M").time())
                if en<=sh: en+=timedelta(days=1)
                # Partition consecutive shifts at the midpoint of the off-duty gap to avoid double counting.
                lo=sh-(sh-(en-timedelta(days=1)))/2;hi=en+((sh+timedelta(days=1))-en)/2
            else: lo,hi=mid,nextmid
            vals=times[bisect_left(times,lo):bisect_left(times,hi)]
            a=vals[0] if vals else None;z=vals[-1] if len(set(vals))>1 else None
            w=int((z-a).total_seconds()//60) if z else 0
            l=max(0,int((a-sh).total_seconds()//60)-int(grace or 0)) if a and scheduled else 0
            o=max(0,int((z-en).total_seconds()//60)) if z and scheduled else 0
            onleave=any(x<=d.isoformat()<=y for x,y in leaves.get(pin,[]))
            status="Present" if z else "Missing punch" if a else "Leave" if onleave else "No punch"
            if d>today_sa() and not a: status="Future"
            present+=status=="Present";leave_days+=status=="Leave";absent+=status=="No punch";missing+=status=="Missing punch"
            work+=w;late+=l;extra+=o
            ws.append([csv_safe(pin),csv_safe(name),csv_safe(b),d.isoformat(),a.isoformat(sep=" ") if a else "",z.isoformat(sep=" ") if z else "",w,l,o,status])
        totals.append([csv_safe(pin),csv_safe(name),csv_safe(b),work,late,extra,present,leave_days,absent,missing])
    for sheet in (ws,totals):
        sheet.freeze_panes="A2";sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]: cell.font=Font(bold=True,color="FFFFFF");cell.fill=PatternFill("solid",fgColor="435DDA")
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width=min(34,max(12,max(len(str(c.value or "")) for c in col)+2))
    buf=BytesIO();wb.save(buf)
    return Response(buf.getvalue(),mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":'attachment; filename="attendance-'+first.strftime("%Y-%m")+'.xlsx"'})

if __name__=="__main__":
    app.run(host=os.getenv("HOST","0.0.0.0"),port=int(os.getenv("PORT",8000)))
