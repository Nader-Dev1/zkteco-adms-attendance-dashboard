import sqlite3
import json
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import hmac
from flask import abort
import csv
import calendar
import os
from io import StringIO
from flask import Flask, request, jsonify, render_template_string, Response
from datetime import datetime, date

app = Flask(__name__)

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

_initialized = False
@app.before_request
def protect_routes():
    global _initialized
    if os.getenv("VERCEL") and not cloud_ready():
        return Response("ZIGTech setup pending: configure Turso.",503)
    secret = os.getenv("ZIGTECH_ADMIN_PASSWORD","")
    if request.path.startswith("/iclock/"):
        allowed = {x.strip() for x in os.getenv("ZIGTECH_DEVICE_SERIALS","").split(",") if x.strip()}
        if request.args.get("SN","") not in allowed:
            abort(403)
        # Real employee traffic remains disabled until hardware authentication is validated.
        if os.getenv("ZIGTECH_DEVICE_TEST_MODE") != "1":
            abort(503)
        if os.getenv("VERCEL") and not request.is_secure and request.headers.get("X-Forwarded-Proto") != "https":
            abort(403)
    else:
        auth = request.authorization
        if len(secret)<8 or not auth or not hmac.compare_digest((auth.username or "").encode("utf-8"), b"admin") or not hmac.compare_digest((auth.password or "").encode("utf-8"),secret.encode("utf-8")):
            return Response("Authentication required",401,{"WWW-Authenticate":'Basic realm="ZIGTech"'})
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

@app.after_request
def no_cache(response):
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    return response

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

# --- DASHBOARD HTML TEMPLATE ---
DASHBOARD_HTML = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>ZIGTech Time Attends | Attendance Dashboard</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        body { font-family: 'Plus Jakarta Sans', sans-serif; background-color: #f8fafc; }
        .card-shadow { box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.05), 0 1px 2px -1px rgba(0, 0, 0, 0.05); }
    </style>
</head>
<body class="text-slate-800 antialiased p-4 md:p-8">

    <div class="max-w-7xl mx-auto space-y-6">
        
        <header class="bg-white p-6 rounded-2xl border border-slate-200/80 card-shadow flex flex-col lg:flex-row justify-between lg:items-center gap-6">
            <div>
                <div class="flex items-center gap-3">
                    <div class="w-10 h-10 rounded-xl bg-slate-900 text-white font-extrabold flex items-center justify-center text-lg">Z</div>
                    <div>
                        <h1 class="text-xl font-bold text-slate-900 tracking-tight">ZIGTech Time Attends</h1>
                        <p class="text-xs font-semibold text-slate-400">Smart Attendance · ADMS</p>
                    </div>
                </div>
            </div>
            
            <div class="flex flex-wrap items-center gap-3">
                <div class="flex items-center gap-2 bg-slate-50 p-1.5 rounded-xl border border-slate-200">
                    <label class="text-xs font-bold text-slate-500 pl-2">Daily:</label>
                    <input type="date" id="date-picker" class="border border-slate-200 rounded-lg p-1.5 text-xs font-bold bg-white text-slate-800 shadow-sm focus:outline-none" onchange="fetchReport()">
                    <button onclick="exportCSV('day')" class="bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold py-1.5 px-3 rounded-lg shadow-sm transition">
                        📥 Daily Excel
                    </button>
                </div>

                <div class="flex items-center gap-2 bg-slate-50 p-1.5 rounded-xl border border-slate-200">
                    <label class="text-xs font-bold text-slate-500 pl-2">Monthly:</label>
                    <input type="month" id="month-picker" class="border border-slate-200 rounded-lg p-1.5 text-xs font-bold bg-white text-slate-800 shadow-sm focus:outline-none">
                    <button onclick="exportCSV('month')" class="bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-bold py-1.5 px-3 rounded-lg shadow-sm transition">
                        📊 Full Month Excel
                    </button>
                </div>
            </div>
        </header>

        <div class="grid grid-cols-1 md:grid-cols-3 gap-5">
            <div class="bg-white p-6 rounded-2xl border border-slate-200/80 card-shadow">
                <div class="flex items-center justify-between">
                    <p class="text-xs text-slate-400 font-bold uppercase tracking-wider">Total Staff</p>
                    <span class="w-8 h-8 rounded-lg bg-slate-100 flex items-center justify-center text-slate-600 font-bold text-xs">👥</span>
                </div>
                <p id="kpi-total" class="text-3xl font-extrabold text-slate-900 mt-2">0</p>
            </div>
            
            <div class="bg-white p-6 rounded-2xl border border-slate-200/80 card-shadow border-l-4 border-l-emerald-500">
                <div class="flex items-center justify-between">
                    <p class="text-xs text-emerald-600 font-bold uppercase tracking-wider">Present Today</p>
                    <span class="w-8 h-8 rounded-lg bg-emerald-50 flex items-center justify-center text-emerald-600 font-bold text-xs">✅</span>
                </div>
                <p id="kpi-present" class="text-3xl font-extrabold text-emerald-600 mt-2">0</p>
            </div>
            
            <div class="bg-white p-6 rounded-2xl border border-slate-200/80 card-shadow border-l-4 border-l-rose-500">
                <div class="flex items-center justify-between">
                    <p class="text-xs text-rose-600 font-bold uppercase tracking-wider">Absent Today</p>
                    <span class="w-8 h-8 rounded-lg bg-rose-50 flex items-center justify-center text-rose-600 font-bold text-xs">⚠️</span>
                </div>
                <p id="kpi-absent" class="text-3xl font-extrabold text-rose-600 mt-2">0</p>
            </div>
        </div>

        <div class="bg-white rounded-2xl border border-slate-200/80 card-shadow overflow-hidden">
            <div class="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
                <h2 class="text-sm font-bold text-slate-800 uppercase tracking-wide">Attendance Timesheet</h2>
                <span class="text-xs font-semibold text-slate-400 bg-white border border-slate-200 px-2.5 py-1 rounded-full shadow-sm">Auto-refresh (10s)</span>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left border-collapse">
                    <thead>
                        <tr class="text-[11px] font-extrabold uppercase text-slate-400 bg-slate-50 border-b border-slate-200/80">
                            <th class="py-3.5 px-6">Employee</th>
                            <th class="py-3.5 px-4">Department</th>
                            <th class="py-3.5 px-4 text-center">Clock In</th>
                            <th class="py-3.5 px-4 text-center">Clock Out</th>
                            <th class="py-3.5 px-6 text-right">Status</th>
                        </tr>
                    </thead>
                    <tbody id="report-body" class="divide-y divide-slate-100 text-sm bg-white">
                    </tbody>
                </table>
            </div>
        </div>
    </div>

    <script>
        const today = new Date();
        document.getElementById('date-picker').valueAsDate = today;
        document.getElementById('month-picker').value = today.toISOString().slice(0,7);

        function getInitials(name) {
            if (!name) return "??";
            const parts = name.trim().split(" ");
            if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
            return name.substring(0, 2).toUpperCase();
        }

        async function fetchReport() {
            const date = document.getElementById('date-picker').value;
            try {
                const res = await fetch(`/api/report?date=${date}`);
                if (!res.ok) throw new Error('Report unavailable');
                const data = await res.json();

                document.getElementById('kpi-total').innerText = data.total_employees || 0;
                document.getElementById('kpi-present').innerText = data.present || 0;
                document.getElementById('kpi-absent').innerText = data.absent || 0;

                const tbody = document.getElementById('report-body');
                tbody.innerHTML = '';

                if (!data.records || data.records.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="5" class="p-8 text-center text-slate-400 font-medium">No records found for the selected date.</td></tr>';
                    return;
                }

                data.records.forEach(emp => {
                    const isPresent = emp.status === "Present";
                    const esc = v => String(v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
                    const initials = esc(getInitials(emp.name));
                    
                    const statusBadge = isPresent 
                        ? `<span class="inline-flex items-center gap-1.5 bg-emerald-50 text-emerald-700 border border-emerald-200/60 px-3 py-1 rounded-full text-xs font-bold">
                             <span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span> Present
                           </span>`
                        : `<span class="inline-flex items-center gap-1.5 bg-rose-50 text-rose-700 border border-rose-200/60 px-3 py-1 rounded-full text-xs font-bold">
                             <span class="w-1.5 h-1.5 rounded-full bg-rose-500"></span> Absent
                           </span>`;

                    const row = `
                        <tr class="hover:bg-slate-50/80 transition-colors">
                            <td class="py-4 px-6">
                                <div class="flex items-center gap-3">
                                    <div class="w-9 h-9 rounded-full bg-slate-100 border border-slate-200 text-slate-700 font-extrabold text-xs flex items-center justify-center shrink-0">
                                        ${initials}
                                    </div>
                                    <div>
                                        <p class="font-bold text-slate-900">${esc(emp.name)}</p>
                                        <p class="text-[11px] font-mono text-slate-400">ID #${esc(emp.pin)}</p>
                                    </div>
                                </div>
                            </td>
                            <td class="py-4 px-4 font-medium text-slate-500 text-xs">${esc(emp.dept)}</td>
                            <td class="py-4 px-4 text-center font-mono ${emp.time_in !== '--:--' ? 'text-emerald-600 font-bold text-sm' : 'text-slate-300'}">${emp.time_in}</td>
                            <td class="py-4 px-4 text-center font-mono ${emp.time_out !== '--:--' ? 'text-amber-600 font-bold text-sm' : 'text-slate-300'}">${emp.time_out}</td>
                            <td class="py-4 px-6 text-right">${statusBadge}</td>
                        </tr>
                    `;
                    tbody.innerHTML += row;
                });
            } catch (e) {
                console.error("Fetch error:", e);
            }
        }

        function exportCSV(type) {
            if (type === 'day') {
                const date = document.getElementById('date-picker').value;
                window.location.href = `/api/export?date=${date}`;
            } else if (type === 'month') {
                const month = document.getElementById('month-picker').value;
                window.location.href = `/api/export_month?month=${month}`;
            }
        }

        fetchReport();
        setInterval(() => {
            const datePicker = document.getElementById('date-picker');
            const todayStr = new Date().toISOString().split('T')[0];
            if (datePicker.value === todayStr) { fetchReport(); }
        }, 10000);
    </script>
<footer style="text-align:center;padding:24px;color:#64748b;font-size:13px">Developed by naderelsayed · ZIGTech · Based on ZKTeco ADMS Attendance Dashboard (MIT)</footer>
</body>
</html>
'''

@app.route('/')
def dashboard():
    return render_template_string(DASHBOARD_HTML)

if __name__ == '__main__':
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))
    app.run(host=host, port=port)
