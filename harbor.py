#!/usr/bin/env python3
"""Harbor: a local, dependency-free network history monitor (Python 3.9+)."""
import argparse
import concurrent.futures
from contextlib import contextmanager
import csv
import fcntl
import io
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
STATES = {"healthy", "partial", "dns", "offline", "local", "unknown"}
DEFAULTS = {
    "bind": "0.0.0.0", "port": 8787, "interval": 1, "timeout": 3,
    "gateway": "auto", "raw_days": 14,
    "targets": [{"name": "Cloudflare", "ip": "1.1.1.1", "port": 443},
                {"name": "Google", "ip": "8.8.8.8", "port": 443},
                {"name": "Quad9", "ip": "9.9.9.9", "port": 443}],
    "dns_names": ["example.com", "www.apple.com"]
}


def load_config(path):
    conf = dict(DEFAULTS)
    if path and Path(path).exists():
        conf.update(json.loads(Path(path).read_text()))
    if not 1 <= conf["interval"] <= 300 or not 1 <= conf["timeout"] <= 5:
        raise ValueError("Interval must be 1–300 seconds; timeout must be 1–5 seconds")
    if not 1 <= conf["raw_days"] <= 365 or not 1024 <= conf["port"] <= 65535:
        raise ValueError("Invalid retention or port")
    if len(conf["targets"]) < 2 or len(conf["targets"]) > 5:
        raise ValueError("Use 2–5 independent internet targets")
    for target in conf["targets"]:
        ipaddress.IPv4Address(target["ip"])
        if not 1 <= target["port"] <= 65535:
            raise ValueError("Invalid target port")
    if conf["gateway"] != "auto":
        ipaddress.IPv4Address(conf["gateway"])
    if not 1 <= len(conf["dns_names"]) <= 3:
        raise ValueError("Use 1–3 DNS names")
    for name in conf["dns_names"]:
        if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", name):
            raise ValueError("Invalid DNS name")
    return conf


def gateway_address(config):
    if config["gateway"] != "auto":
        return config["gateway"]
    try:
        output = subprocess.run(["/sbin/route", "-n", "get", "default"],
                                capture_output=True, text=True, timeout=2).stdout
        match = re.search(r"gateway:\s+(\d+\.\d+\.\d+\.\d+)", output)
        return match.group(1) if match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def probe_tcp(target, timeout):
    start = time.monotonic()
    try:
        with socket.create_connection((target["ip"], target["port"]), timeout):
            return dict(target, ok=True, ms=round((time.monotonic() - start) * 1000, 1))
    except OSError as exc:
        return dict(target, ok=False, ms=None, error=str(exc)[:160])


def probe_gateway(address, timeout):
    if not address:
        return {"ip": None, "ok": None, "ms": None, "error": "No IPv4 default gateway found"}
    try:
        proc = subprocess.run(["/sbin/ping", "-n", "-c", "1", "-W", str(int(timeout * 1000)), address],
                              capture_output=True, text=True, timeout=timeout + 0.5)
        match = re.search(r"time[=<]([\d.]+)", proc.stdout)
        return {"ip": address, "ok": proc.returncode == 0,
                "ms": float(match.group(1)) if match else None}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ip": address, "ok": False, "ms": None, "error": str(exc)[:160]}


def probe_dns(name, timeout):
    # A child process bounds system-resolver delays without leaking stuck threads.
    start = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, "-c",
                               "import socket,sys; socket.getaddrinfo(sys.argv[1],443)", name],
                              capture_output=True, timeout=timeout)
        return {"name": name, "ok": proc.returncode == 0,
                "ms": round((time.monotonic() - start) * 1000, 1),
                "error": proc.stderr.decode(errors="replace")[-160:] if proc.returncode else None}
    except subprocess.TimeoutExpired:
        return {"name": name, "ok": None, "ms": None, "error": "Check timed out"}
    except OSError as exc:
        return {"name": name, "ok": None, "ms": None, "error": str(exc)[:160]}


class DNSStatus:
    """One bounded background DNS round at a time; never delays WAN samples."""
    def __init__(self, config):
        self.config, self.jobs, self.next_check = config, [], 0
        self.value = [{"name": n, "ok": None, "ms": None} for n in config["dns_names"]]
        self.lock = threading.Lock()

    def snapshot(self, pool):
        with self.lock:
            if self.jobs and all(j.done() for j in self.jobs):
                self.value = [dict(j.result(), checked_at=time.time()) for j in self.jobs]
                self.jobs = []
            if not self.jobs and time.monotonic() >= self.next_check:
                self.jobs = [pool.submit(probe_dns, n, self.config["timeout"]) for n in self.config["dns_names"]]
                self.next_check = time.monotonic() + 15
            return [dict(d) for d in self.value]


def classify(targets, gateway, dns):
    passed = sum(bool(t["ok"]) for t in targets)
    if passed == 0:
        if gateway["ok"] is True:
            return "offline", "All internet targets failed; router responded. Upstream trouble is likely."
        return "offline", "All internet targets failed and the router did not respond. Check the local connection or router first; a router that blocks ping can also give this result."
    if passed < len(targets):
        return "partial", "Some internet targets failed. Connectivity is available, but a destination or route may be impaired."
    return "healthy", "All internet destinations responded."


def collect(config, pool, dns_status=None):
    wan_jobs = [pool.submit(probe_tcp, t, config["timeout"]) for t in config["targets"]]
    dns = dns_status.snapshot(pool) if dns_status else [probe_dns(n, config["timeout"]) for n in config["dns_names"]]
    targets = [job.result() for job in wan_jobs]
    lan = {"ip": None, "ok": None, "ms": None, "skipped": True}
    if not any(t["ok"] for t in targets):
        lan = probe_gateway(gateway_address(config), config["timeout"])
    state, detail = classify(targets, lan, dns)
    successful = [t["ms"] for t in targets if t["ok"]]
    return {"state": state, "detail": detail, "targets": targets, "gateway": lan, "dns": dns,
            "latency": round(sum(successful) / len(successful), 1) if successful else None}


class Store:
    def __init__(self, path, interval, probe_grace=0):
        self.path, self.interval = str(path), interval
        self.probe_grace = probe_grace
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS samples(ts REAL PRIMARY KEY, state TEXT NOT NULL, latency REAL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS periods(id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL,
                    state TEXT NOT NULL, detail TEXT NOT NULL, ended TEXT);
                CREATE INDEX IF NOT EXISTS periods_end ON periods(end);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, ts, sample, new_session=False):
        with self.connect() as db:
            last = db.execute("SELECT * FROM periods ORDER BY id DESC LIMIT 1").fetchone()
            latest = db.execute("SELECT value FROM metadata WHERE key='latest'").fetchone()
            if latest and ts < json.loads(latest[0])["ts"]:
                # Avoid corrupting chronology if the system wall clock moves backwards.
                raise ValueError("System clock moved backwards; waiting for clock to catch up")
            continuous = last and not new_session and ts <= last["end"] + self.interval * 1.5
            if last and not continuous:
                db.execute("UPDATE periods SET ended='unobserved' WHERE id=?", (last["id"],))
                if ts > last["end"]:
                    db.execute("INSERT INTO periods(start,end,state,detail,ended) VALUES(?,?,'unknown',?,'resumed')",
                               (last["end"], ts, "No observations: Mac asleep, powered off, or monitor not running."))
                else:
                    db.execute("UPDATE periods SET end=? WHERE id=?", (ts, last["id"]))
            if continuous and last["state"] == sample["state"]:
                db.execute("UPDATE periods SET end=?,detail=? WHERE id=?",
                           (ts + self.interval, sample["detail"], last["id"]))
            else:
                if continuous:
                    db.execute("UPDATE periods SET end=?,ended='changed' WHERE id=?", (ts, last["id"]))
                db.execute("INSERT INTO periods(start,end,state,detail) VALUES(?,?,?,?)",
                           (ts, ts + self.interval, sample["state"], sample["detail"]))
            db.execute("INSERT INTO samples VALUES(?,?,?,?)", (ts, sample["state"], sample["latency"], json.dumps(sample)))
            db.execute("INSERT OR REPLACE INTO metadata VALUES('latest',?)", (json.dumps(dict(sample, ts=ts)),))

    def prune(self, now, days):
        with self.connect() as db:
            db.execute("DELETE FROM samples WHERE ts < ?", (now - days * 86400,))

    def report(self, start, end, now=None):
        now = time.time() if now is None else now
        end = min(end, now)
        with self.connect() as db:
            meta = db.execute("SELECT value FROM metadata WHERE key='latest'").fetchone()
            latest = json.loads(meta[0]) if meta else None
            rows = [dict(r) for r in db.execute("SELECT * FROM periods WHERE end>? AND start<? ORDER BY start", (start, end))]
            first = db.execute("SELECT MIN(start) FROM periods").fetchone()[0]
            width = max(1, (end - start) / 180)
            points = [dict(r) for r in db.execute(
                "SELECT CAST((ts-?)/? AS INTEGER) bucket, MIN(ts) ts, MAX(ts) last_ts, COUNT(latency) count, AVG(latency) ms FROM samples WHERE ts>=? AND ts<? GROUP BY bucket ORDER BY bucket",
                (start, width, start, end))]
        for point in points:
            point["start"] = start + point["bucket"] * width
            point["end"] = min(end, point["start"] + width)
        if latest and latest["state"] in ("dns", "local"):
            latest["state"], latest["detail"] = classify(latest["targets"], latest["gateway"], latest["dns"])
        segments, cursor = [], start
        for row in rows:
            a, b = max(start, row["start"]), min(end, row["end"])
            if a > cursor:
                segments.append({"start": cursor, "end": a, "state": "unknown"})
            if b > a:
                segments.append({"start": a, "end": b, "state": "healthy" if row["state"] in ("dns", "local") else row["state"]})
            cursor = max(cursor, b)
        if cursor < end:
            segments.append({"start": cursor, "end": end, "state": "unknown"})
        totals = {state: 0 for state in STATES}
        for seg in segments:
            totals[seg["state"]] += seg["end"] - seg["start"]
        observed = sum(totals[s] for s in STATES if s != "unknown")
        incidents = []
        for row in rows:
            if row["state"] in ("healthy", "dns", "local"):
                continue
            ongoing = row["ended"] is None and row["end"] + self.probe_grace >= now
            incidents.append(dict(row, ended=row["ended"] if row["ended"] else (None if ongoing else "unobserved"),
                                  end=None if ongoing else min(row["end"], now), ongoing=ongoing,
                                  duration=max(0, min(row["end"], now) - row["start"]),
                                  window_seconds=max(0, min(row["end"], end) - max(row["start"], start))))
        # Show a current unobserved tail even before the next sample writes its gap.
        if latest and latest["ts"] + self.interval * 2.5 + self.probe_grace < end:
            gap_start = latest["ts"] + self.interval
            if end > max(start, gap_start):
                incidents.append({"id": "current-gap", "start": gap_start, "end": None, "state": "unknown",
                    "detail": "Waiting for new observations. Monitoring may have stopped.", "ended": None,
                    "ongoing": True, "duration": now-gap_start, "window_seconds": end-max(start,gap_start)})
        return {"start": start, "end": end, "now": now, "latest": latest, "first_observation": first,
                "stale": not latest or now - latest["ts"] > self.interval * 2.5 + self.probe_grace,
                "totals": totals, "observed": observed,
                "availability": ((observed-totals["offline"])/observed*100) if observed else None,
                "outages": sum(r["state"] == "offline" for r in incidents),
                "segments": segments, "incidents": list(reversed(incidents)), "latency": points}


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts is not None else ""


def make_handler(store, config):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def reply(self, status, data, mime, attachment=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
            if attachment:
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % attachment)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            static = {"/": ("index.html", "text/html; charset=utf-8"),
                      "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                      "/style.css": ("style.css", "text/css; charset=utf-8")}
            if url.path in static:
                name, mime = static[url.path]
                return self.reply(200, (ROOT / "web" / name).read_bytes(), mime)
            if url.path not in ("/api/report", "/api/export"):
                return self.reply(404, b"Not found", "text/plain")
            try:
                q = parse_qs(url.query)
                end = float(q.get("end", [time.time()])[0])
                start = float(q.get("start", [end - 86400])[0])
                if not (0 <= start < min(end, time.time()) and end <= time.time()+86400) or end-start > 366*86400:
                    raise ValueError("Choose a valid range of up to one year")
                report = store.report(start, end)
                report["config"] = {k: config[k] for k in ("interval", "raw_days", "gateway")}
                if url.path == "/api/report":
                    return self.reply(200, json.dumps(report, allow_nan=False).encode(), "application/json")
                buf = io.StringIO(newline="")
                writer = csv.writer(buf)
                writer.writerow(["type", "started_utc", "ended_utc", "duration_seconds", "seconds_in_selected_range", "status", "evidence"])
                for incident in report["incidents"]:
                    writer.writerow([incident["state"], utc(incident["start"]), utc(incident["end"]),
                                     round(incident["duration"], 1), round(incident["window_seconds"], 1),
                                     "ongoing" if incident["ongoing"] else incident["ended"], incident["detail"]])
                return self.reply(200, buf.getvalue().encode(), "text/csv; charset=utf-8", "harbor-issues.csv")
            except (ValueError, OverflowError):
                return self.reply(400, b"Choose a valid date range of up to one year.", "text/plain")
            except (sqlite3.Error, OSError):
                logging.exception("Dashboard request failed")
                return self.reply(503, b"History temporarily unavailable", "text/plain")
    return Handler


def monitor(store, config, stop, collect_fn=collect):
    """Start a round each interval even when earlier probes await their timeout.

    Commit in launch order so slow failures cannot be overtaken by recovery.
    Bound in-flight work; stalls become unobserved time, never an endless queue.
    """
    dns_status = DNSStatus(config) if collect_fn is collect else None
    if dns_status:
        collect_fn = lambda conf, pool: collect(conf, pool, dns_status)
    first, last_prune = True, 0
    pending = []
    deadline = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=108) as probes, \
            concurrent.futures.ThreadPoolExecutor(max_workers=12) as rounds:
        while not stop.is_set():
            now = time.monotonic()
            if now >= deadline:
                if len(pending) < 12:
                    pending.append((time.time(), rounds.submit(collect_fn, config, probes)))
                deadline += config["interval"]
                if deadline <= now:
                    deadline = now + config["interval"]
            while pending and pending[0][1].done():
                ts, job = pending.pop(0)
                try:
                    store.record(ts, job.result(), new_session=first)
                    first = False
                    if time.time() - last_prune > 3600:
                        store.prune(time.time(), config["raw_days"])
                        last_prune = time.time()
                except Exception:
                    logging.exception("Check failed; this interval remains unobserved")
            stop.wait(max(0.01, min(0.05, deadline - time.monotonic())))


def demo(store, config):
    now = time.time()
    start = now - 86400
    with store.connect() as db:
        if db.execute("SELECT 1 FROM periods LIMIT 1").fetchone():
            return
    demo_interval = store.interval
    store.interval = 15
    for i in range(5761):
        ts = start + i * 15
        if 2300 <= i < 2340:
            continue
        state = "offline" if 1100 <= i < 1122 or 4000 <= i < 4008 else "dns" if 3100 <= i < 3110 else "partial" if 4750 <= i < 4770 else "healthy"
        targets = [dict(t, ok=state != "offline" and not(state == "partial" and n == 2), ms=18+n*4+(i%17)) for n,t in enumerate(config["targets"])]
        lan = {"ip": "192.168.1.1", "ok": True, "ms": 0.8}
        dns = [{"name": name, "ok": state not in ("dns", "offline")} for name in config["dns_names"]]
        _, detail = classify(targets, lan, dns)
        store.record(ts, {"state": state, "detail": detail, "targets": targets, "gateway": lan,
                          "dns": dns, "latency": 24+(i%17) if state != "offline" else None})

    store.interval = demo_interval


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path.home()/"Library/Application Support/Harbor")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--bind")
    parser.add_argument("--port", type=int)
    parser.add_argument("--demo", action="store_true", help="Generate clearly labeled simulated history; never probes network")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.bind:
        config["bind"] = args.bind
    if args.port:
        config["port"] = args.port
    args.data.mkdir(parents=True, exist_ok=True)
    lock = (args.data/"harbor.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error("Harbor is already using this data folder")
    logging.basicConfig(level=logging.INFO, handlers=[RotatingFileHandler(args.data/"harbor.log", maxBytes=1_000_000, backupCount=3)],
                        format="%(asctime)s %(levelname)s %(message)s")
    store = Store(args.data/("demo.sqlite3" if args.demo else "harbor.sqlite3"), config["interval"], probe_grace=2 * config["timeout"] + 3)
    if args.demo:
        demo(store, config)
    stop = threading.Event()
    base = make_handler(store, config)
    if args.demo:
        original_reply = base.reply
        def demo_reply(self, status, data, mime, attachment=None):
            if mime == "application/json":
                payload = json.loads(data)
                payload["demo"] = True
                data = json.dumps(payload).encode()
            original_reply(self, status, data, mime, attachment)
        base.reply = demo_reply
    server = ThreadingHTTPServer((config["bind"], config["port"]), base)
    server.daemon_threads = True
    def shutdown(*_):
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    if not args.demo:
        threading.Thread(target=monitor, args=(store, config, stop), daemon=True).start()
    logging.info("Harbor listening on %s:%s", config["bind"], config["port"])
    print("Harbor: http://localhost:%s%s" % (config["port"], " (simulated demo)" if args.demo else ""), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
