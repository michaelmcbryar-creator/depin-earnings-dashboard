#!/usr/bin/env python3
"""Self-hosted passive income earnings dashboard (pure Python stdlib).

Polls Storj, Honeygain, Grass, EarnApp, and Traffmonetizer on a configurable
interval, stores history in SQLite, and serves a dark-mode web UI.
"""
import datetime as dt
import ipaddress
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(APP_DIR / "data")))
DB_PATH = DATA_DIR / "earnings.db"
ENV_PATH = Path(os.environ.get("ENV_FILE", str(APP_DIR / ".env")))
HTML_PATH = APP_DIR / "index.html"

LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8787"))
TZ = ZoneInfo(os.environ.get("TZ", "UTC"))
POLL_INTERVAL = max(60, int(os.environ.get("POLL_INTERVAL_SECONDS", "300")))

DEFAULT_CIDRS = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
ALLOWED_NETS = [
    ipaddress.ip_network(c.strip(), strict=False)
    for c in os.environ.get("ALLOWED_CIDRS", DEFAULT_CIDRS).split(",")
    if c.strip()
]

SOURCES = ["storj", "honeygain", "grass", "earnapp", "traffmonetizer"]
SOURCE_META = {
    "storj": {"label": "Storj", "color": "#38bdf8", "mode": "Live LAN API"},
    "honeygain": {"label": "Honeygain", "color": "#facc15", "mode": "Live Cloud API"},
    "grass": {"label": "Grass", "color": "#4ade80", "mode": "Live Cloud API"},
    "earnapp": {"label": "EarnApp", "color": "#a78bfa", "mode": "Live Cloud API"},
    "traffmonetizer": {"label": "Traffmonetizer", "color": "#f472b6", "mode": "Live Cloud API"},
}

DB_LOCK = threading.Lock()
HG_TOKEN_CACHE = {"token": None, "ts": 0.0}


def load_env():
    env = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in os.environ.items():
        if v:
            env[k] = v
    return env


def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL, date_local TEXT NOT NULL, month_local TEXT NOT NULL,
                source TEXT NOT NULL, daily_usd REAL NOT NULL, monthly_usd REAL NOT NULL,
                all_time_usd REAL NOT NULL, detail_json TEXT NOT NULL)"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_snap_src_date ON snapshots(source, date_local, id)")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS manual_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_utc TEXT NOT NULL, date_local TEXT NOT NULL, month_local TEXT NOT NULL,
                source TEXT NOT NULL, daily_usd REAL NOT NULL, monthly_usd REAL NOT NULL,
                all_time_usd REAL NOT NULL, notes TEXT NOT NULL DEFAULT '')"""
        )
        conn.commit()
        conn.close()


def now_parts():
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_loc = now_utc.astimezone(TZ)
    return now_utc.isoformat(), now_loc.strftime("%Y-%m-%d"), now_loc.strftime("%Y-%m")


def fetch_storj():
    storj_url = load_env().get("STORJ_URL", "").strip().rstrip("/")
    if not storj_url:
        return None
    sno = json.loads(urllib.request.urlopen(f"{storj_url}/api/sno/", timeout=10).read())
    ep = json.loads(urllib.request.urlopen(f"{storj_url}/api/sno/estimated-payout", timeout=10).read())
    cm, pm = ep.get("currentMonth", {}), ep.get("previousMonth", {})
    cm_p, cm_h = float(cm.get("payout", 0.0)) / 100.0, float(cm.get("held", 0.0)) / 100.0
    pm_p, pm_h = float(pm.get("payout", 0.0)) / 100.0, float(pm.get("held", 0.0)) / 100.0
    monthly_usd = round(cm_p + cm_h, 4)
    all_time_usd = round(monthly_usd + pm_p + pm_h, 4)
    _, today_str, _ = now_parts()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT all_time_usd FROM snapshots WHERE source=? AND date_local=? ORDER BY id ASC LIMIT 1",
            ("storj", today_str),
        ).fetchone()
        conn.close()
    if row is not None:
        daily_usd = round(max(0.0, all_time_usd - float(row[0])), 4)
    else:
        daily_usd = round(monthly_usd / max(1, dt.datetime.now(TZ).day), 4)
    return {
        "daily_usd": daily_usd,
        "monthly_usd": monthly_usd,
        "all_time_usd": all_time_usd,
        "detail": {
            "payout_usd": round(cm_p, 4),
            "held_usd": round(cm_h, 4),
            "satellites": len(sno.get("satellites", [])),
        },
    }


def get_hg_token(env):
    now = time.time()
    if HG_TOKEN_CACHE["token"] and (now - HG_TOKEN_CACHE["ts"]) < 3600:
        return HG_TOKEN_CACHE["token"]
    req = urllib.request.Request(
        "https://dashboard.honeygain.com/api/v1/users/tokens",
        data=json.dumps({"email": env["HONEYGAIN_EMAIL"], "password": env["HONEYGAIN_PASSWORD"]}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    tok = json.loads(urllib.request.urlopen(req, timeout=12).read())["data"]["access_token"]
    HG_TOKEN_CACHE["token"], HG_TOKEN_CACHE["ts"] = tok, now
    return tok


def fetch_honeygain():
    env = load_env()
    if not env.get("HONEYGAIN_EMAIL") or not env.get("HONEYGAIN_PASSWORD"):
        return None
    tok = get_hg_token(env)
    try:
        bal = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(
                    "https://dashboard.honeygain.com/api/v1/users/balances",
                    headers={"Authorization": f"Bearer {tok}", "User-Agent": "Mozilla/5.0"},
                ),
                timeout=12,
            ).read()
        )["data"]
        payouts = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(
                    "https://dashboard.honeygain.com/api/v1/payouts",
                    headers={"Authorization": f"Bearer {tok}", "User-Agent": "Mozilla/5.0"},
                ),
                timeout=12,
            ).read()
        ).get("data", [])
    except urllib.error.HTTPError as e:
        if e.code == 401:
            HG_TOKEN_CACHE["token"] = None
        raise
    rt = float(bal.get("realtime", {}).get("credits", 0.0)) / 1000.0
    pb = float(bal.get("payout", {}).get("credits", 0.0)) / 1000.0
    paid = sum(float(p.get("amount", 0.0)) for p in payouts if isinstance(p, dict))
    bonus = float(env.get("HONEYGAIN_BONUS_USD", "0.0") or 0.0)
    all_time_usd = round(max(0.0, pb + rt + paid - bonus), 4)
    _, _, month_str = now_parts()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT all_time_usd FROM snapshots WHERE source=? AND month_local<? ORDER BY id DESC LIMIT 1",
            ("honeygain", month_str),
        ).fetchone()
        conn.close()
    monthly_usd = round(max(0.0, all_time_usd - float(row[0])), 4) if row is not None else all_time_usd
    return {
        "daily_usd": round(rt, 4),
        "monthly_usd": monthly_usd,
        "all_time_usd": all_time_usd,
        "detail": {
            "realtime_credits": bal.get("realtime", {}).get("credits", 0),
            "payout_credits": bal.get("payout", {}).get("credits", 0),
        },
    }


def fetch_earnapp():
    tok = load_env().get("EARNAPP_REFRESH_TOKEN", "").strip()
    if not tok:
        return None
    req = urllib.request.Request(
        "https://earnapp.com/dashboard/api/money?appid=earnapp_dashboard",
        headers={
            "Cookie": f"auth=1; auth-method=google; oauth-refresh-token={tok}",
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://earnapp.com/dashboard",
        },
    )
    data = json.loads(urllib.request.urlopen(req, timeout=12).read())
    all_time_usd = round(float(data.get("earnings_total", data.get("balance", 0.0))), 4)
    balance_usd = round(float(data.get("balance", 0.0)), 4)
    _, today_str, month_str = now_parts()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        r_day = conn.execute(
            "SELECT all_time_usd FROM snapshots WHERE source=? AND date_local=? ORDER BY id ASC LIMIT 1",
            ("earnapp", today_str),
        ).fetchone()
        r_mon = conn.execute(
            "SELECT all_time_usd FROM snapshots WHERE source=? AND month_local<? ORDER BY id DESC LIMIT 1",
            ("earnapp", month_str),
        ).fetchone()
        conn.close()
    daily_usd = round(max(0.0, all_time_usd - float(r_day[0])), 4) if r_day is not None else 0.0
    monthly_usd = round(max(0.0, all_time_usd - float(r_mon[0])), 4) if r_mon is not None else all_time_usd
    return {
        "daily_usd": daily_usd,
        "monthly_usd": monthly_usd,
        "all_time_usd": all_time_usd,
        "detail": {"balance_usd": balance_usd, "multiplier": data.get("multiplier", 1)},
    }


def fetch_grass():
    tok = load_env().get("GRASS_ACCESS_TOKEN", "").strip()
    if not tok:
        return None
    ep = json.loads(
        urllib.request.urlopen(
            urllib.request.Request(
                "https://api.getgrass.io/epochEarnings?input=%7B%22limit%22:5%7D",
                headers={"Authorization": tok, "User-Agent": "Mozilla/5.0"},
            ),
            timeout=12,
        ).read()
    )
    rows = ep.get("result", {}).get("data", {}).get("data", [])
    total_pts = round(sum(float(r.get("totalPoints", 0.0)) for r in rows), 2)
    epoch_name = rows[0].get("epochName", "Epoch") if rows else "Epoch"
    _, today_str, _ = now_parts()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        r_day = conn.execute(
            "SELECT detail_json FROM snapshots WHERE source=? AND date_local=? ORDER BY id ASC LIMIT 1",
            ("grass", today_str),
        ).fetchone()
        conn.close()
    daily_pts = 0.0
    if r_day:
        try:
            prev_pts = float(json.loads(r_day[0]).get("total_points", total_pts))
            daily_pts = round(max(0.0, total_pts - prev_pts), 2)
        except Exception:
            pass
    return {
        "daily_usd": 0.0,
        "monthly_usd": 0.0,
        "all_time_usd": 0.0,
        "detail": {"total_points": total_pts, "daily_points": daily_pts, "epoch": epoch_name},
    }


def fetch_traffmonetizer():
    tok = load_env().get("TRAFFMONETIZER_AUTH_TOKEN", "").strip()
    if not tok:
        return None
    req = urllib.request.Request(
        "https://data.traffmonetizer.io/api/app_user/get_balance",
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
    )
    payload = json.loads(urllib.request.urlopen(req, timeout=12).read())
    data = payload.get("data", {})
    bal = float(data.get("balance", 0.0))
    payments = float(data.get("payments_sum", 0.0))
    day_earn = float(data.get("day_earning", 0.0))
    month_earn = float(data.get("last_month_earned", 0.0))
    return {
        "daily_usd": round(day_earn, 4),
        "monthly_usd": round(max(month_earn, bal), 4),
        "all_time_usd": round(bal + payments, 4),
        "detail": {
            "balance_usd": round(bal, 4),
            "day_traffic": data.get("day_traffic_format", ""),
            "total_traffic": data.get("traffic_format", ""),
        },
    }


def save_snapshot(source, data):
    ts_utc, date_local, month_local = now_parts()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "INSERT INTO snapshots (ts_utc, date_local, month_local, source, daily_usd, monthly_usd, all_time_usd, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts_utc,
                date_local,
                month_local,
                source,
                float(data["daily_usd"]),
                float(data["monthly_usd"]),
                float(data["all_time_usd"]),
                json.dumps(data.get("detail", {})),
            ),
        )
        conn.commit()
        conn.close()


def poll_once():
    for src, fn in (
        ("storj", fetch_storj),
        ("honeygain", fetch_honeygain),
        ("earnapp", fetch_earnapp),
        ("grass", fetch_grass),
        ("traffmonetizer", fetch_traffmonetizer),
    ):
        try:
            res = fn()
            if res is not None:
                save_snapshot(src, res)
        except Exception as exc:
            print(f"[poll:{src}] {exc}", flush=True)


def poller_loop():
    while True:
        poll_once()
        time.sleep(POLL_INTERVAL)


def get_summary():
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        sources_data = {}
        for src in SOURCES:
            meta = SOURCE_META[src]
            snap = conn.execute(
                "SELECT * FROM snapshots WHERE source=? ORDER BY id DESC LIMIT 1", (src,)
            ).fetchone()
            man = conn.execute(
                "SELECT * FROM manual_entries WHERE source=? ORDER BY id DESC LIMIT 1", (src,)
            ).fetchone()
            if snap is not None and (man is None or snap["ts_utc"] >= man["ts_utc"]):
                sources_data[src] = {
                    "source": src,
                    "label": meta["label"],
                    "color": meta["color"],
                    "mode": meta["mode"],
                    "daily_usd": float(snap["daily_usd"]),
                    "monthly_usd": float(snap["monthly_usd"]),
                    "all_time_usd": float(snap["all_time_usd"]),
                    "updated_utc": snap["ts_utc"],
                    "detail": json.loads(snap["detail_json"]),
                }
            elif man is not None:
                sources_data[src] = {
                    "source": src,
                    "label": meta["label"],
                    "color": meta["color"],
                    "mode": "Manual entry",
                    "daily_usd": float(man["daily_usd"]),
                    "monthly_usd": float(man["monthly_usd"]),
                    "all_time_usd": float(man["all_time_usd"]),
                    "updated_utc": man["ts_utc"],
                    "notes": man["notes"],
                    "detail": {},
                }
            else:
                sources_data[src] = {
                    "source": src,
                    "label": meta["label"],
                    "color": meta["color"],
                    "mode": "Not configured",
                    "daily_usd": 0.0,
                    "monthly_usd": 0.0,
                    "all_time_usd": 0.0,
                    "updated_utc": None,
                    "detail": {},
                }
        dates = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT date_local FROM (SELECT date_local FROM snapshots UNION SELECT date_local FROM manual_entries) ORDER BY date_local DESC LIMIT 14"
            ).fetchall()
        ]
        dates.reverse()
        history = []
        for d in dates:
            entry = {"date": d}
            for src in SOURCES:
                r = conn.execute(
                    "SELECT daily_usd FROM snapshots WHERE source=? AND date_local=? ORDER BY id DESC LIMIT 1",
                    (src, d),
                ).fetchone()
                if r is None:
                    r = conn.execute(
                        "SELECT daily_usd FROM manual_entries WHERE source=? AND date_local=? ORDER BY id DESC LIMIT 1",
                        (src, d),
                    ).fetchone()
                entry[src] = float(r[0]) if r else 0.0
            history.append(entry)
        conn.close()
    totals = {
        "daily_usd": round(sum(v["daily_usd"] for v in sources_data.values()), 4),
        "monthly_usd": round(sum(v["monthly_usd"] for v in sources_data.values()), 4),
        "all_time_usd": round(sum(v["all_time_usd"] for v in sources_data.values()), 4),
    }
    return {"totals": totals, "sources": [sources_data[s] for s in SOURCES], "history": history}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _allowed(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
            return any(ip in net for net in ALLOWED_NETS)
        except ValueError:
            return False

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._allowed():
            return self._send(403, "Forbidden", "text/plain")
        path = urlsplit(self.path).path
        if path == "/":
            return self._send(200, HTML_PATH.read_text(encoding="utf-8"))
        if path == "/api/summary":
            return self._send(200, json.dumps(get_summary()), "application/json")
        if path == "/healthz":
            return self._send(200, "ok\n", "text/plain")
        return self._send(404, "Not Found", "text/plain")

    def do_POST(self):
        if not self._allowed():
            return self._send(403, "Forbidden", "text/plain")
        path = urlsplit(self.path).path
        if path == "/api/refresh":
            poll_once()
            return self._send(200, json.dumps({"ok": True}), "application/json")
        if path == "/api/manual":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
            src = body.get("source")
            if src not in SOURCES:
                return self._send(400, json.dumps({"error": "invalid source"}), "application/json")
            ts_utc, date_local, month_local = now_parts()
            with DB_LOCK:
                conn = sqlite3.connect(DB_PATH)
                conn.execute(
                    "INSERT INTO manual_entries (ts_utc, date_local, month_local, source, daily_usd, monthly_usd, all_time_usd, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ts_utc,
                        date_local,
                        month_local,
                        src,
                        float(body.get("daily_usd", 0.0)),
                        float(body.get("monthly_usd", 0.0)),
                        float(body.get("all_time_usd", 0.0)),
                        str(body.get("notes", ""))[:120],
                    ),
                )
                conn.commit()
                conn.close()
            return self._send(200, json.dumps({"ok": True}), "application/json")
        return self._send(404, "Not Found", "text/plain")


if __name__ == "__main__":
    init_db()
    threading.Thread(target=poller_loop, daemon=True).start()
    print(f"Serving Passive Income Dashboard on {LISTEN_HOST}:{LISTEN_PORT} (TZ={TZ})", flush=True)
    ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler).serve_forever()
