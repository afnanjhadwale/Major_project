"""Smart irrigation server: receives ESP32 telemetry, stores history, evaluates alerts, runs watering schedules,
serves the dashboard and queues commands for the device. The ESP32 keeps working if this server is down.

Required environment variables (the server refuses to start without them):
  DEVICE_KEY      same long random string as DEVICE_KEY in the ESP32's secrets.h
  DASH_PASSWORD   password for the dashboard (needed for any control)
Optional: SECRET_KEY, PORT (5000), IRRIG_DB, LAT, LON, PUMP_ML_PER_S (used only until the device reports its own),
          TELEGRAM_TOKEN + TELEGRAM_CHAT_IDS, DISABLE_BG=1 (tests)
"""
import hmac, io, json, os, secrets, sqlite3, sys, threading, time
from contextlib import contextmanager
from datetime import datetime, timedelta
from flask import Flask, jsonify, render_template, request, send_file, session
import disease

DEVICE_KEY = os.environ.get("DEVICE_KEY", "")
DASH_PASSWORD = os.environ.get("DASH_PASSWORD", "")
if len(DEVICE_KEY) < 16 or not DASH_PASSWORD:
    sys.exit("Set DEVICE_KEY (16+ chars) and DASH_PASSWORD environment variables first. See README.md.")
DB_PATH = os.environ.get("IRRIG_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "irrigation.db"))
LAT, LON = float(os.environ.get("LAT", 13.1007)), float(os.environ.get("LON", 77.5963))
PUMP_ML_PER_S = float(os.environ.get("PUMP_ML_PER_S", 10.0))
OFFLINE_AFTER_S = 60
CMD_TTL_S = 60
MAX_MANUAL_S = 60            # = MAX_MANUAL_S in the firmware
MAX_SCHED_MIN = 10           # = MAX_SCHED_S / 60 in the firmware
LOW_TANK_ML = 150
READING_EVERY_S = 10         # history resolution stored in the database

# Crop table. Thresholds = soil-moisture level at which YOUR training data flips to "water" (fit on the train split
# at 24 C / 70 % RH). Reference only; the model itself decides.
CROPS = {0: ("cotton", 20.9), 1: ("maize", 24.9), 2: ("rice", 35.1), 3: ("soybean", 25.5), 4: ("wheat", 21.6)}

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=12 * 1024 * 1024)
_lock = threading.RLock()
_fails = {}
_cond_since = {}
_last_reading = {"ts": 0, "pump": None}
_cmd_event = threading.Event()          # set whenever a command is queued -> wakes the device's waiting telemetry request
_state_cache = {"t": 0.0, "v": None}
_stats_cache = {"t": 0.0, "v": None}
SCAN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scans")
os.makedirs(SCAN_DIR, exist_ok=True)


# ------------------------------------------------------------------ database
def db():
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    c.row_factory = sqlite3.Row
    return c


@contextmanager
def wdb():
    """Writer: one at a time (so the telemetry from the device is never starved by readers)."""
    with _lock:
        c = db()
        try:
            yield c
            c.commit()
        finally:
            c.close()


@contextmanager
def rdb():
    """Reader: no global lock (SQLite WAL gives a consistent snapshot while the device keeps writing)."""
    c = db()
    try:
        yield c
    finally:
        c.close()


def init_db():
    with wdb() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS readings(ts REAL, soil REAL, soil_raw INT, rain REAL, temp REAL, hum REAL, dist REAL,
          tank_ml REAL, usable_ml REAL, p_water REAL, pump INT, run_total_s REAL, crop INT, mode TEXT);
        CREATE INDEX IF NOT EXISTS ix_readings_ts ON readings(ts);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, text TEXT, level TEXT, notified INT DEFAULT 0);
        CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
        CREATE TABLE IF NOT EXISTS commands(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, cmd TEXT, source TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS hourly(h TEXT PRIMARY KEY, run_s REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS alerts(key TEXT PRIMARY KEY, level TEXT, text TEXT, active INT, acked INT DEFAULT 0, since REAL, resolved_at REAL);
        CREATE TABLE IF NOT EXISTS scans(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, source TEXT, label TEXT, conf REAL, status TEXT, crop_active TEXT, result TEXT);
        CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, start TEXT, minutes INT, days TEXT, crop INT,
          enabled INT DEFAULT 1, last_fired TEXT);
        """)


def kv_get(c, k, default=None):
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(c, k, v):
    c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def add_event(c, text, level="info", ts=None):
    c.execute("INSERT INTO events(ts,text,level) VALUES(?,?,?)", (ts or time.time(), text, level))


def level_of(text):
    t = text.upper()
    if "BROWNOUT" in t or "FAULT" in t or "WARNING" in t or "REFUSED" in t or "NO FLOW" in t:
        return "alert"
    return "info"


def num(d, k):
    v = d.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def require_device():
    return hmac.compare_digest(request.headers.get("X-Device-Key", "").encode(), DEVICE_KEY.encode())


def guard():
    if not session.get("auth"):
        return jsonify(error="login required"), 401
    return None


# ------------------------------------------------------------------ run-time accounting, rate, plan
def add_run(c, delta_s, ts):
    h = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H")
    c.execute("INSERT INTO hourly(h,run_s) VALUES(?,?) ON CONFLICT(h) DO UPDATE SET run_s=run_s+excluded.run_s", (h, delta_s))


def get_rate(c):
    st = kv_get(c, "state", {}) or {}
    return float(st.get("pump_ml_s") or PUMP_ML_PER_S)


def daily_runs(c, days=7):
    start = (datetime.now() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    out = {(start + timedelta(days=i)).strftime("%Y-%m-%d"): 0.0 for i in range(days)}
    for r in c.execute("SELECT substr(h,1,10) d, SUM(run_s) s FROM hourly WHERE h>=? GROUP BY d", (start.strftime("%Y-%m-%d 00"),)):
        if r["d"] in out: out[r["d"]] = r["s"]
    return out


def run_seconds_since(c, hours):
    key = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H")
    return c.execute("SELECT COALESCE(SUM(run_s),0) s FROM hourly WHERE h>=?", (key,)).fetchone()["s"]


def first_reading_ts(c):
    r = c.execute("SELECT MIN(ts) m FROM readings").fetchone()
    return r["m"]


def days_left(c, usable_ml):
    first = first_reading_ts(c)
    override = kv_get(c, "daily_use_ml")
    if usable_ml is None:
        return None
    if override:
        return {"days": round(usable_ml / override, 1), "basis": f"your setting: {override:.0f} mL/day"}
    if first is None:
        return None
    rate = get_rate(c)
    span = max(1.0, min(7.0, (time.time() - first) / 86400))
    total_ml = sum(daily_runs(c, 7).values()) * rate
    if total_ml <= 0:
        return {"days": None, "basis": "no irrigation recorded yet"}
    per_day = total_ml / span
    return {"days": round(usable_ml / per_day, 1), "basis": f"avg {per_day:.0f} mL/day over {span:.1f} day(s) (pump {rate:g} mL/s)"}


def plan_info(c, st):
    plan = kv_get(c, "plan_hours") or 0
    usable = (st or {}).get("usable_ml")
    first = first_reading_ts(c)
    rate = get_rate(c)
    endurance = None
    if usable is not None and first is not None:
        span_h = max(1.0, min(24.0, (time.time() - first) / 3600))
        use_ml_h = run_seconds_since(c, 24) * rate / span_h
        endurance = round(usable / use_ml_h, 1) if use_ml_h > 0 else None
    budget = round(usable / plan, 0) if plan and usable else None
    if not plan: status = "No plan"
    elif endurance is not None and endurance < plan: status = "Tight"
    else: status = "Healthy"
    return {"hours": plan, "endurance_h": endurance, "budget_ml_h": budget, "status": status}


# ------------------------------------------------------------------ alerts
def alert_cond(c, key, cond, level, text, hold_s=0):
    """Activate an alert after `cond` has been true for hold_s seconds; resolve when it turns false."""
    now = time.time()
    r = c.execute("SELECT active,text FROM alerts WHERE key=?", (key,)).fetchone()
    if cond:
        since = _cond_since.setdefault(key, now)
        if now - since < hold_s:
            return
        if not r or not r["active"]:
            c.execute("INSERT OR REPLACE INTO alerts(key,level,text,active,acked,since,resolved_at) VALUES(?,?,?,1,0,?,NULL)", (key, level, text, now))
            add_event(c, text, level)
        elif r["text"] != text:
            c.execute("UPDATE alerts SET text=? WHERE key=?", (text, key))
    else:
        _cond_since.pop(key, None)
        if r and r["active"]:
            c.execute("UPDATE alerts SET active=0, resolved_at=? WHERE key=?", (now, key))
            add_event(c, "Resolved: " + r["text"], "info")


def evaluate_alerts(c, st):
    crop = CROPS.get(st.get("crop"))
    alert_cond(c, "offline", False, "alert", "")
    alert_cond(c, "tank_sensor", st.get("tank_ml") is None, "alert", "Tank sensor has no valid echo – pump blocked. Check the ultrasonic wiring.", 45)
    usable = st.get("usable_ml")
    alert_cond(c, "low_tank", usable is not None and usable < LOW_TANK_ML, "alert", f"Tank low: only {usable:.0f} mL usable." if usable is not None else "Tank low", 0)
    alert_cond(c, "soil_sensor", not st.get("soil_ok", True), "alert", "Soil probe reading is invalid – check the probe wiring.", 45)
    alert_cond(c, "dht", not st.get("dht_ok", True), "alert", "Temperature/humidity sensor reading is invalid.", 45)
    alert_cond(c, "fault", bool(st.get("fault")), "alert", f"Pump fault latched: {st.get('fault')}", 0)
    soil = st.get("soil")
    alert_cond(c, "soil_dry", soil is not None and crop is not None and soil < crop[1], "warn",
               f"Soil below {crop[0]} threshold – {soil:.1f}% < {crop[1]}%." if (soil is not None and crop) else "Soil dry", 0)
    p = plan_info(c, st)
    alert_cond(c, "plan", p["status"] == "Tight", "warn",
               f"Tank may not last the planned {p['hours']:g} h (about {p['endurance_h']} h at the current use)." if p["endurance_h"] else "Tank plan at risk", 0)


# ------------------------------------------------------------------ device -> server
def next_command_text(c):
    row = c.execute("SELECT id,cmd FROM commands WHERE status IN('queued','delivered') ORDER BY id LIMIT 1").fetchone()
    body = "OK\n"
    if row:
        c.execute("UPDATE commands SET status='delivered' WHERE id=?", (row["id"],))
        body += f"{row['id']}|{row['cmd']}\n"
    return body


@app.post("/api/telemetry")
def telemetry():
    if not require_device():
        return ("forbidden", 403)
    d = request.get_json(force=True, silent=True)
    if not isinstance(d, dict):
        return ("bad json", 400)
    now = time.time()
    wait = min(max(request.args.get("wait", default=0.0, type=float), 0.0), 2.5)   # device asks us to hold the reply for a command
    _cmd_event.clear()
    with wdb() as c:
        prev = kv_get(c, "state", {}) or {}
        pump = 1 if d.get("pump") else 0
        if now - _last_reading["ts"] >= READING_EVERY_S or pump != _last_reading["pump"]:
            _last_reading.update(ts=now, pump=pump)
            c.execute("INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                now, num(d, "soil"), d.get("soil_raw"), num(d, "rain"), num(d, "temp"), num(d, "hum"), num(d, "dist"),
                num(d, "tank_ml"), num(d, "usable_ml"), num(d, "p_water"), pump, num(d, "run_total_s"), d.get("crop"), d.get("mode")))
        rt, prt = num(d, "run_total_s"), prev.get("run_total_s")
        if rt is not None and isinstance(prt, (int, float)):
            delta = rt - prt if rt >= prt else rt              # counter restarts after a reboot
            if delta > 0: add_run(c, delta, now)
        kv_set(c, "state", {**d, "_ts": now})
        last_seq = kv_get(c, "last_seq", 0)
        if prev and isinstance(d.get("up"), (int, float)) and d["up"] + 5 < prev.get("up", 0):
            last_seq = 0
        for item in d.get("ev", []):
            try:
                seq, text = int(item[0]), str(item[1])[:200]
            except Exception:
                continue
            if seq > last_seq:
                add_event(c, text, level_of(text))
                last_seq = seq
        kv_set(c, "last_seq", last_seq)
        evaluate_alerts(c, d)
        ack = int(d.get("ack") or 0)
        c.execute("UPDATE commands SET status='done' WHERE id<=? AND status IN('queued','delivered')", (ack,))
        c.execute("UPDATE commands SET status='expired' WHERE status IN('queued','delivered') AND ts<?", (now - CMD_TTL_S,))
        body = next_command_text(c)
    _state_cache["t"] = 0                                     # dashboards see the new reading at once
    if body == "OK\n" and wait > 0:                           # long-poll: answer the moment a command is queued
        _cmd_event.wait(wait)
        with wdb() as c:
            body = next_command_text(c)
    return body, 200, {"Content-Type": "text/plain"}


# ------------------------------------------------------------------ auth
@app.post("/api/login")
def login():
    ip = request.remote_addr or "?"
    cnt, until = _fails.get(ip, (0, 0))
    if time.time() < until:
        return jsonify(error="too many attempts, wait a minute"), 429
    body = request.get_json(silent=True) or {}
    if hmac.compare_digest(str(body.get("password", "")).encode(), DASH_PASSWORD.encode()):
        session["auth"] = True
        _fails.pop(ip, None)
        return jsonify(ok=True)
    cnt += 1
    _fails[ip] = (cnt, time.time() + 60 if cnt >= 5 else 0)
    return jsonify(error="wrong password"), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


# ------------------------------------------------------------------ dashboard data
def state_payload():
    now = time.time()
    if _state_cache["v"] is not None and now - _state_cache["t"] < 0.8:
        return _state_cache["v"]
    v = _state_payload()
    _state_cache.update(t=now, v=v)
    return v


def _state_payload():
    with rdb() as c:
        st = kv_get(c, "state")
        crops = {k: {"name": v[0], "thr": v[1]} for k, v in CROPS.items()}
        if not st:
            return {"online": False, "state": None, "crops": crops}
        age = time.time() - st["_ts"]
        alerts = c.execute("SELECT COUNT(*) n FROM alerts WHERE active=1 AND acked=0").fetchone()["n"]
        if _stats_cache["v"] is None or time.time() - _stats_cache["t"] > 5:      # these need table scans: refresh every 5 s only
            _stats_cache["v"] = {
                "runs_24h": c.execute("SELECT COUNT(*) n FROM events WHERE text LIKE 'PUMP ON%' AND ts>?", (time.time() - 86400,)).fetchone()["n"],
                "last_irrigation_ts": c.execute("SELECT MAX(ts) m FROM events WHERE text LIKE 'PUMP ON%'").fetchone()["m"],
                "readings_24h": c.execute("SELECT COUNT(*) n FROM readings WHERE ts>?", (time.time() - 86400,)).fetchone()["n"],
                "smart_skip": kv_get(c, "smart_skip", True), "daily_use_override": kv_get(c, "daily_use_ml")}
            _stats_cache["t"] = time.time()
        return {"online": age < OFFLINE_AFTER_S, "age_s": round(age), "state": st, "crops": crops,
                "crop_threshold": CROPS.get(st.get("crop"), (None, None))[1], "days_left": days_left(c, st.get("usable_ml")),
                "plan": plan_info(c, st), "alerts_active": alerts, "server_time": time.time(), **_stats_cache["v"]}


@app.get("/api/state")
def state():
    g = guard()
    if g: return g
    return jsonify(state_payload())


@app.get("/api/history")
def history():
    g = guard()
    if g: return g
    hours = min(max(float(request.args.get("hours", 6)), 0.1), 24 * 30)
    n = 160
    now = time.time(); start = now - hours * 3600; step = (now - start) / n
    with rdb() as c:
        rows = c.execute("SELECT ts,soil,temp,hum,rain,tank_ml,p_water,pump FROM readings WHERE ts>=? ORDER BY ts", (start,)).fetchall()
    cols = ["soil", "temp", "hum", "rain", "tank_ml", "p_water", "pump"]
    buckets = [{k: [] for k in cols} for _ in range(n)]
    for r in rows:
        i = min(n - 1, int((r["ts"] - start) / step))
        for k in cols:
            if r[k] is not None: buckets[i][k].append(r[k])
    out = {"t": [start + (i + 0.5) * step for i in range(n)]}
    for k in cols:
        out[k] = [(max(b[k]) if k == "pump" else sum(b[k]) / len(b[k])) if b[k] else None for b in buckets]
    return jsonify(out)


@app.get("/api/events")
def events():
    g = guard()
    if g: return g
    n = min(int(request.args.get("limit", 40)), 200)
    with rdb() as c:
        rows = c.execute("SELECT ts,text,level FROM events ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/pump_activity")
def pump_activity():
    g = guard()
    if g: return g
    hours = min(float(request.args.get("hours", 24)), 24 * 30)
    with rdb() as c:
        rows = c.execute("SELECT ts,text FROM events WHERE (text LIKE 'PUMP ON%' OR text LIKE 'PUMP OFF%') AND ts>=? ORDER BY id DESC LIMIT 40",
                         (time.time() - hours * 3600,)).fetchall()
    return jsonify([{"ts": r["ts"], "kind": "started" if r["text"].startswith("PUMP ON") else "stopped", "text": r["text"]} for r in rows])


@app.get("/api/alerts")
def alerts():
    g = guard()
    if g: return g
    with rdb() as c:
        act = [dict(r) for r in c.execute("SELECT key,level,text,since FROM alerts WHERE active=1 AND acked=0 ORDER BY since DESC")]
        res = [dict(r) for r in c.execute("SELECT key,level,text,since,resolved_at FROM alerts WHERE active=0 ORDER BY resolved_at DESC LIMIT 8")]
    return jsonify(active=act, resolved=res)


@app.post("/api/alerts/clear")
def alerts_clear():
    g = guard()
    if g: return g
    with wdb() as c:
        c.execute("UPDATE alerts SET acked=1 WHERE active=1")
    return jsonify(ok=True)


def weekly_data():
    with rdb() as c:
        runs = daily_runs(c, 7)
        rate = get_rate(c)
        starts = c.execute("SELECT ts FROM events WHERE text LIKE 'PUMP ON%' AND ts>=?", ((datetime.now() - timedelta(days=7)).timestamp(),)).fetchall()
    cycles = {k: 0 for k in runs}
    for r in starts:
        k = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d")
        if k in cycles: cycles[k] += 1
    return [{"date": k, "run_s": round(v), "est_ml": round(v * rate), "cycles": cycles[k]} for k, v in runs.items()]


@app.get("/api/weekly")
def weekly():
    g = guard()
    if g: return g
    return jsonify(weekly_data())


# ------------------------------------------------------------------ commands
def describe(cmd):
    p = cmd.split()
    k, a = p[0], p[1:]
    if k == "on": return "pump_run", {"seconds": int(a[0])}
    if k == "run": return "scheduled_run", {"seconds": int(a[0])}
    if k == "auto": return "set_mode", {"mode": "AUTO"}
    if k == "stop": return "set_mode", {"mode": "HOLD"}
    if k == "crop": return "set_crop", {"crop": CROPS.get(int(a[0]), ("?",))[0]}
    if k == "plan": return "set_tank_plan", {"hours": float(a[0])}
    if k in ("mute", "unmute"): return "speaker", {"state": "off" if k == "mute" else "on"}
    if k == "vol": return "set_volume", {"level": int(a[0])}
    if k == "clear": return "clear_fault", {}
    if k == "cal": return "calibrate_soil", {"point": a[0]}
    return k, {}


def build_command(b):
    cmd = b.get("cmd")
    if cmd == "on":
        s = int(b.get("sec", 0))
        if not 1 <= s <= MAX_MANUAL_S: raise ValueError(f"seconds must be 1..{MAX_MANUAL_S}")
        return f"on {s}"
    if cmd == "run":
        s = int(b.get("sec", 0))
        if not 1 <= s <= MAX_SCHED_MIN * 60: raise ValueError(f"seconds must be 1..{MAX_SCHED_MIN * 60}")
        return f"run {s}"
    if cmd == "mode":
        if b.get("value") not in ("auto", "hold"): raise ValueError("mode must be auto or hold")
        return "auto" if b["value"] == "auto" else "stop"
    if cmd in ("stop", "clear"):
        return cmd
    if cmd == "crop":
        i = int(b.get("id", -1))
        if i not in CROPS: raise ValueError("unknown crop id")
        return f"crop {i}"
    if cmd == "speaker":
        if b.get("value") not in ("on", "off"): raise ValueError("speaker must be on or off")
        return "unmute" if b["value"] == "on" else "mute"
    if cmd == "vol":
        v = int(b.get("value", -1))
        if not 0 <= v <= 100: raise ValueError("volume must be 0..100")
        return f"vol {v}"
    if cmd == "plan":
        h = float(b.get("hours", -1))
        if not 0 <= h <= 168: raise ValueError("plan hours must be 0..168 (0 = off)")
        return f"plan {h:g}"
    if cmd == "cal":
        if b.get("value") not in ("dry", "wet"): raise ValueError("cal must be dry or wet")
        return f"cal {b['value']}"
    raise ValueError("unknown command")


def queue_command(c, text, source):
    cur = c.execute("INSERT INTO commands(ts,cmd,source,status) VALUES(?,?,?,'queued')", (time.time(), text, source))
    _cmd_event.set()
    return cur.lastrowid


@app.post("/api/command")
def command():
    g = guard()
    if g: return g
    if not request.is_json:
        return jsonify(error="json required"), 415
    try:
        text = build_command(request.get_json())
    except (ValueError, TypeError) as e:
        return jsonify(error=str(e)), 400
    with wdb() as c:
        cid = queue_command(c, text, "dashboard")
        add_event(c, f"Dashboard command queued: {text}", "info")
    return jsonify(ok=True, id=cid, cmd=text, note="delivered at the device's next check-in (about 2 s)")


@app.get("/api/command/<int:cid>")
def command_status(cid):
    g = guard()
    if g: return g
    with rdb() as c:
        r = c.execute("SELECT status,cmd FROM commands WHERE id=?", (cid,)).fetchone()
    return jsonify(status=r["status"], cmd=r["cmd"]) if r else (jsonify(error="unknown"), 404)


@app.get("/api/commands")
def commands():
    g = guard()
    if g: return g
    label = {"queued": "pending", "delivered": "delivered", "done": "acked", "expired": "expired"}
    with rdb() as c:
        rows = c.execute("SELECT id,ts,cmd,source,status FROM commands ORDER BY id DESC LIMIT 8").fetchall()
    out = []
    for r in rows:
        kind, args = describe(r["cmd"])
        out.append({"id": r["id"], "ts": r["ts"], "kind": kind, "args": args, "source": r["source"], "status": label.get(r["status"], r["status"])})
    return jsonify(out)


@app.post("/api/plan")
def plan():
    g = guard()
    if g: return g
    try:
        text = build_command({"cmd": "plan", "hours": (request.get_json(silent=True) or {}).get("hours")})
    except (ValueError, TypeError) as e:
        return jsonify(error=str(e)), 400
    with wdb() as c:
        kv_set(c, "plan_hours", float(text.split()[1]))
        _state_cache["t"] = 0
        cid = queue_command(c, text, "dashboard")
        add_event(c, f"Tank plan set: {text.split()[1]} h", "info")
    return jsonify(ok=True, id=cid)


@app.post("/api/settings")
def settings():
    g = guard()
    if g: return g
    b = request.get_json(silent=True) or {}
    with wdb() as c:
        if "daily_use_ml" in b:
            v = b.get("daily_use_ml"); kv_set(c, "daily_use_ml", float(v) if v else None)
        if "smart_skip" in b:
            kv_set(c, "smart_skip", bool(b["smart_skip"]))
    _stats_cache["t"] = 0; _state_cache["t"] = 0
    return jsonify(ok=True)


# ------------------------------------------------------------------ plant disease scans
def run_scan(img_bytes, source):
    """Run the model on a photo, store a thumbnail and the result, return the result dict (with its id)."""
    with rdb() as c:
        st = kv_get(c, "state") or {}
    res, thumb = disease.predict(img_bytes, st.get("cropname"))
    with wdb() as c:
        cur = c.execute("INSERT INTO scans(ts,source,label,conf,status,crop_active,result) VALUES(?,?,?,?,?,?,?)",
                        (time.time(), source, res["best"]["label"], res["best"]["conf"], res["status"], st.get("cropname"), json.dumps(res)))
        sid = cur.lastrowid
        thumb.save(os.path.join(SCAN_DIR, f"{sid}.jpg"), "JPEG", quality=82)
        for r in c.execute("SELECT id FROM scans ORDER BY id DESC LIMIT -1 OFFSET 30").fetchall():      # keep the last 30 only
            c.execute("DELETE FROM scans WHERE id=?", (r["id"],))
            try: os.remove(os.path.join(SCAN_DIR, f"{r['id']}.jpg"))
            except OSError: pass
        b = res["best"]
        add_event(c, f"Leaf scan ({source}): {b['crop']} - {b['disease']} ({b['conf'] * 100:.0f}%)" + (" - not confident" if res["status"] == "not_confident" else ""), "info")
    res["id"] = sid
    return res


@app.post("/api/disease/predict")
def disease_predict():
    g = guard()
    if g: return g
    f = request.files.get("image")
    if not f:
        return jsonify(error="No image received."), 400
    data = f.read()
    if len(data) < 500:
        return jsonify(error="That file is too small to be a photo."), 400
    try:
        return jsonify(run_scan(data, "dashboard"))
    except RuntimeError as e:
        return jsonify(error=str(e)), 503
    except Exception as e:
        return jsonify(error="Could not read this image (" + type(e).__name__ + "). Try a JPEG or PNG photo."), 400


@app.get("/api/disease/info")
def disease_info():
    g = guard()
    if g: return g
    return jsonify(disease.status())


@app.get("/api/disease/scans")
def disease_scans():
    g = guard()
    if g: return g
    with rdb() as c:
        rows = c.execute("SELECT id,ts,source,label,conf,status,crop_active FROM scans ORDER BY id DESC LIMIT 12").fetchall()
    out = []
    for r in rows:
        crop, dis = disease.pretty(r["label"])
        out.append({"id": r["id"], "ts": r["ts"], "source": r["source"], "crop": crop, "disease": dis, "conf": r["conf"], "status": r["status"]})
    return jsonify(out)


@app.get("/api/disease/scan/<int:sid>")
def disease_scan(sid):
    g = guard()
    if g: return g
    with rdb() as c:
        r = c.execute("SELECT result FROM scans WHERE id=?", (sid,)).fetchone()
    if not r: return jsonify(error="unknown scan"), 404
    res = json.loads(r["result"]); res["id"] = sid
    return jsonify(res)


@app.get("/api/disease/image/<int:sid>")
def disease_image(sid):
    g = guard()
    if g: return g
    path = os.path.join(SCAN_DIR, f"{sid}.jpg")
    if not os.path.isfile(path): return jsonify(error="no image"), 404
    return send_file(path, mimetype="image/jpeg", max_age=3600)


# ------------------------------------------------------------------ schedule
def slot_dict(r):
    return {"id": r["id"], "name": r["name"], "start": r["start"], "minutes": r["minutes"],
            "days": [int(x) for x in r["days"].split(",") if x != ""], "crop": r["crop"],
            "crop_name": CROPS.get(r["crop"], ("?",))[0], "enabled": bool(r["enabled"])}


@app.get("/api/schedule")
def schedule_list():
    g = guard()
    if g: return g
    with rdb() as c:
        rows = c.execute("SELECT * FROM schedule ORDER BY start").fetchall()
    return jsonify([slot_dict(r) for r in rows])


@app.post("/api/schedule")
def schedule_add():
    g = guard()
    if g: return g
    b = request.get_json(silent=True) or {}
    try:
        name = (str(b.get("name", "")).strip() or "Watering")[:40]
        start = str(b.get("start", "")); datetime.strptime(start, "%H:%M")
        minutes = int(b.get("minutes"))
        if not 1 <= minutes <= MAX_SCHED_MIN: raise ValueError(f"duration must be 1..{MAX_SCHED_MIN} minutes")
        days = sorted({int(x) for x in b.get("days", [])})
        if not days or any(d < 0 or d > 6 for d in days): raise ValueError("choose at least one day")
        crop = int(b.get("crop"))
        if crop not in CROPS: raise ValueError("unknown crop")
    except (ValueError, TypeError) as e:
        return jsonify(error=str(e) if str(e) else "invalid slot"), 400
    with wdb() as c:
        c.execute("INSERT INTO schedule(name,start,minutes,days,crop,enabled) VALUES(?,?,?,?,?,1)", (name, start, minutes, ",".join(map(str, days)), crop))
    return jsonify(ok=True)


@app.post("/api/schedule/<int:sid>/toggle")
def schedule_toggle(sid):
    g = guard()
    if g: return g
    with wdb() as c:
        c.execute("UPDATE schedule SET enabled=1-enabled WHERE id=?", (sid,))
    return jsonify(ok=True)


@app.delete("/api/schedule/<int:sid>")
def schedule_delete(sid):
    g = guard()
    if g: return g
    with wdb() as c:
        c.execute("DELETE FROM schedule WHERE id=?", (sid,))
    return jsonify(ok=True)


def run_schedules(now=None):
    """Fire due watering slots. Slots only ask the device for a timed run; the device still enforces tank and fault safety."""
    now = now or datetime.now()
    hhmm, today, wd = now.strftime("%H:%M"), now.strftime("%Y-%m-%d"), now.weekday()
    msgs = []
    with wdb() as c:
        for s in c.execute("SELECT * FROM schedule WHERE enabled=1").fetchall():
            if s["start"] != hhmm or s["last_fired"] == today or str(wd) not in s["days"].split(","):
                continue
            c.execute("UPDATE schedule SET last_fired=? WHERE id=?", (today, s["id"]))
            st = kv_get(c, "state") or {}
            name, crop_name, thr = s["name"], CROPS[s["crop"]][0], CROPS[s["crop"]][1]
            skip = None
            if not st or time.time() - st.get("_ts", 0) > OFFLINE_AFTER_S: skip = "device offline"
            elif st.get("crop") != s["crop"]: skip = f"active crop is {st.get('cropname')}, not {crop_name}"
            elif kv_get(c, "smart_skip", True):
                if (st.get("rain") or 0) >= 30: skip = "rain detected"
                elif st.get("soil") is not None and st["soil"] >= thr + 10: skip = f"soil already wet ({st['soil']:.0f}%)"
            if skip:
                m = f"Schedule '{name}' skipped: {skip}"; add_event(c, m, "warn")
            else:
                queue_command(c, f"run {s['minutes'] * 60}", "schedule")
                m = f"Schedule '{name}' started: {s['minutes']} min for {crop_name}"; add_event(c, m, "info")
            msgs.append(m)
    return msgs


# ------------------------------------------------------------------ weather (cached, never blocks the dashboard)
_weather = {"data": None, "ts": 0, "error": None}


def fetch_weather():
    import requests
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={LAT}&longitude={LON}"
           "&current=temperature_2m,relative_humidity_2m,surface_pressure,precipitation,rain,weather_code,wind_speed_10m"
           "&hourly=precipitation_probability&forecast_hours=6"
           "&daily=precipitation_sum,precipitation_probability_max,temperature_2m_max,temperature_2m_min"
           "&past_days=7&forecast_days=7&timezone=Asia%2FKolkata")
    try:
        r = requests.get(url, timeout=8); r.raise_for_status()
        _weather.update(data=r.json(), ts=time.time(), error=None)
    except Exception as e:
        _weather["error"] = str(e)[:120]


@app.get("/api/weather")
def weather():
    g = guard()
    if g: return g
    return jsonify(data=_weather["data"], age_s=round(time.time() - _weather["ts"]) if _weather["ts"] else None,
                   error=_weather["error"], location={"lat": LAT, "lon": LON})


def background():
    while True:
        try:
            if time.time() - _weather["ts"] > 600: fetch_weather()
            with wdb() as c:
                st = kv_get(c, "state")
                if st:
                    off = time.time() - st["_ts"] > OFFLINE_AFTER_S
                    alert_cond(c, "offline", off, "alert", "Device offline – no telemetry in the last 60 s. The pump keeps running its own safe logic.", 0)
            run_schedules()
        except Exception as e:
            print("background error:", e)
        time.sleep(15)


class Core:
    """What the Telegram bot may use (same data and command queue as the dashboard)."""
    def state(self):
        p = state_payload()
        if p.get("state") is None: return {"state": None, "online": False, "crops": p["crops"]}
        return {"state": p["state"], "online": p["online"], "age_s": p["age_s"], "days_left": p["days_left"], "crops": p["crops"]}

    def queue(self, body, source):
        """Queue a device command. Returns (command id, id of the newest event before it) for follow-up reports."""
        text = build_command(body)
        with wdb() as c:
            ev0 = c.execute("SELECT COALESCE(MAX(id),0) m FROM events").fetchone()["m"]
            cid = queue_command(c, text, source)
            add_event(c, f"{source.capitalize()} command queued: {text}", "info")
        return cid, ev0

    def command_result(self, cid, ev0, timeout=20):
        """Wait until the device acknowledged the command (or it expired); return (status, device messages)."""
        end = time.time() + timeout
        status = "queued"
        while time.time() < end:
            with rdb() as c:
                r = c.execute("SELECT status FROM commands WHERE id=?", (cid,)).fetchone()
            status = r["status"] if r else "expired"
            if status in ("done", "expired"): break
            time.sleep(0.3)
        msgs = []
        if status == "done":
            with rdb() as c:
                rows = c.execute("SELECT text FROM events WHERE id>? AND text NOT LIKE '%command queued%' AND text NOT LIKE 'REMOTE CMD%' ORDER BY id LIMIT 4", (ev0,)).fetchall()
            msgs = [r["text"] for r in rows]
        return status, msgs

    def disease(self, img_bytes):
        return run_scan(img_bytes, "telegram")

    def events(self, n):
        with rdb() as c:
            return [dict(r) for r in c.execute("SELECT ts,text,level FROM events ORDER BY id DESC LIMIT ?", (n,)).fetchall()]

    def alerts(self):
        with rdb() as c:
            return [dict(r) for r in c.execute("SELECT level,text,since FROM alerts WHERE active=1 ORDER BY since DESC")]

    def unnotified(self):
        with wdb() as c:
            rows = [dict(r) for r in c.execute("SELECT id,ts,text,level FROM events WHERE notified=0 ORDER BY id").fetchall()]
            c.execute("UPDATE events SET notified=1 WHERE notified=0")
        return rows

    def skip_existing(self):
        with wdb() as c:
            c.execute("UPDATE events SET notified=1")

    def weekly(self):
        return weekly_data()

    def weather(self):
        return {"data": _weather["data"], "error": _weather["error"]}


def start_telegram():
    token = os.environ.get("TELEGRAM_TOKEN", "")
    ids = [x for x in os.environ.get("TELEGRAM_CHAT_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()]
    if not token or not ids:
        print("Telegram bot disabled (set TELEGRAM_TOKEN and TELEGRAM_CHAT_IDS to enable).")
        return None
    import requests, telegram_bot
    bot = telegram_bot.TelegramBot(Core(), token, ids, requests)
    bot.start()
    print(f"Telegram bot started for {len(ids)} chat(s).")
    return bot


@app.get("/")
def index():
    return render_template("index.html")


init_db()
if os.environ.get("DISABLE_BG") != "1":
    threading.Thread(target=background, daemon=True).start()
    threading.Thread(target=disease.load, daemon=True).start()      # load the disease model in the background at start-up
    start_telegram()


def lan_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1)); return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000)); ip = lan_ip()
    print(f"\n  Dashboard:  http://{ip}:{port}\n  Board:      type this in the ESP32 Serial Monitor ->  server http://{ip}:{port}\n")
    try:
        from waitress import serve
        serve(app, host="0.0.0.0", port=port, threads=8)
    except ImportError:
        print("  (tip: pip install waitress  for a sturdier server than Flask's built-in one)\n")
        app.run(host="0.0.0.0", port=port, threaded=True)
