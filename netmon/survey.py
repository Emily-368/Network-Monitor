"""A survey: record a named spot for a while, then save one summary row.

    python -m netmon --survey "Pump room" [--duration 60]

It needs the dashboard (or ``--headless``) to be running, because that is what
takes the measurements. The survey itself only marks a time window, waits, and
then summarises what the running collector wrote to the database in that window.
That keeps one process probing the network, rather than two competing.

While it runs, a small marker file tells the dashboard to show the survey in
its header. Each result is appended to a CSV for the site report.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import time
from pathlib import Path

from . import signal_quality as Q
from .util import mean, percentile

FLUSH_GRACE_S = 7.0     # the collector commits every 5 s
FRESH_S = 20.0          # newest sample must be this recent, or nothing is running
RATING = {"ok": "Good", "warn": "Fair", "crit": "Poor", "none": "Unknown"}
ADVICE = {
    "Good": "suitable for the gateway",
    "Fair": "usable; a better spot or an external antenna would help",
    "Poor": "not suitable; try another spot or an external antenna",
    "Unknown": "no cellular readings; check the RUT200 connection",
}


def marker_path(cfg) -> Path:
    return cfg.db_file().parent / "survey.json"


def read_marker(path: Path) -> dict | None:
    """The survey in progress, if there is one."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            marker = json.load(fh)
        return marker if {"location", "start", "end"} <= marker.keys() else None
    except (OSError, ValueError):
        return None


def _worst(*levels: str) -> str:
    order = ["none", "ok", "warn", "crit"]
    known = [lv for lv in levels if lv != "none"]
    return max(known, key=order.index) if known else "none"


def summarise(conn: sqlite3.Connection, cfg, start: float, end: float) -> dict:
    """Everything the collector recorded between ``start`` and ``end``."""
    th = cfg.thresholds
    primary = cfg.primary_target.name
    rows = conn.execute(
        "SELECT rtt_ms, sent, lost, jitter_ms FROM ping_raw "
        "WHERE target = ? AND ts >= ? AND ts < ?", (primary, start, end)).fetchall()
    rtts = [r[0] for r in rows if r[0] is not None]
    sent = sum(r[1] for r in rows)
    lost = sum(r[2] for r in rows)

    cell_rows = conn.execute(
        "SELECT rssi, rsrp, rsrq, sinr, operator, network FROM cell_sample "
        "WHERE ts >= ? AND ts < ? ORDER BY ts", (start, end)).fetchall()
    cell = {m: mean([r[i] for r in cell_rows]) for i, m in enumerate(Q.METRICS)}
    cell["operator"] = next((r[4] for r in reversed(cell_rows) if r[4]), "")
    cell["network"] = next((r[5] for r in reversed(cell_rows) if r[5]), "")

    web = {}
    for target in cfg.probes.web.targets:
        w = conn.execute(
            "SELECT ok, ms FROM web_sample WHERE name = ? AND ts >= ? AND ts < ?",
            (target.name, start, end)).fetchall()
        web[target.name] = {
            "checks": len(w),
            "ok_pct": 100.0 * sum(r[0] for r in w) / len(w) if w else None,
            "avg_ms": mean([r[1] for r in w if r[0]]),
        }

    s = {
        "pings": sent,
        "latency_avg_ms": mean(rtts),
        "latency_p95_ms": percentile(rtts, 95) if rtts else None,
        "jitter_ms": mean([r[3] for r in rows]),
        "loss_pct": 100.0 * lost / sent if sent else None,
        "cell_samples": len(cell_rows),
        "cell": cell,
        "web": web,
    }

    quality = Q.assess(cell, th)
    s["cell_rating"] = Q.word(quality["overall"])
    levels = [Q.level(quality["overall"])]
    if s["loss_pct"] is not None:
        levels.append("crit" if s["loss_pct"] >= th.loss_crit_pct
                      else "warn" if s["loss_pct"] >= th.loss_warn_pct else "ok")
    if s["latency_avg_ms"] is not None:
        levels.append("crit" if s["latency_avg_ms"] >= th.latency_crit_ms
                      else "warn" if s["latency_avg_ms"] >= th.latency_warn_ms else "ok")
    for w in web.values():
        if w["ok_pct"] is not None:
            levels.append("ok" if w["ok_pct"] == 100 else "warn" if w["ok_pct"] >= 80 else "crit")
    # No cell data means no verdict on the spot, however good the pings look.
    s["rating"] = RATING[_worst(*levels)] if quality["overall"] is not None else "Unknown"
    s["advice"] = ADVICE[s["rating"]]
    return s


def _round(value, digits=1):
    if value is None:
        return ""
    return round(value) if digits == 0 else round(value, digits)


def write_csv(path: Path, location: str, start: float, duration: int, s: dict, cfg) -> None:
    names = [t.name for t in cfg.probes.web.targets]
    header = (["date", "time", "location", "duration_s", "rating", "advice",
               "operator", "network", "rssi_dbm", "rsrp_dbm", "rsrq_db", "sinr_db",
               "cell_rating", "cell_samples", "latency_avg_ms", "latency_p95_ms",
               "jitter_ms", "loss_pct", "pings"]
              + [f"{n.lower()}_{k}" for n in names for k in ("ok_pct", "avg_ms")])
    c = s["cell"]
    row = ([time.strftime("%Y-%m-%d", time.localtime(start)),
            time.strftime("%H:%M:%S", time.localtime(start)),
            location, duration, s["rating"], s["advice"], c["operator"], c["network"],
            _round(c["rssi"]), _round(c["rsrp"]), _round(c["rsrq"]), _round(c["sinr"]),
            s["cell_rating"], s["cell_samples"], _round(s["latency_avg_ms"]),
            _round(s["latency_p95_ms"]), _round(s["jitter_ms"]), _round(s["loss_pct"], 2),
            s["pings"]]
           + [v for n in names for v in (_round(s["web"][n]["ok_pct"], 0),
                                         _round(s["web"][n]["avg_ms"], 0))])
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if new:
            writer.writerow(header)
        writer.writerow(row)


def _fmt(value, unit="", digits=1):
    return "--" if value is None else f"{value:.{digits}f}{unit}"


def report(location: str, s: dict) -> str:
    c = s["cell"]
    lines = [
        f"Survey: {location}",
        f"  rating      {s['rating']} - {s['advice']}",
        f"  cellular    {c['operator'] or '?'} {c['network'] or ''}   "
        f"{s['cell_rating']} ({s['cell_samples']} readings)",
        f"              RSSI {_fmt(c['rssi'], ' dBm')}   RSRP {_fmt(c['rsrp'], ' dBm')}   "
        f"RSRQ {_fmt(c['rsrq'], ' dB')}   SINR {_fmt(c['sinr'], ' dB')}",
        f"  latency     avg {_fmt(s['latency_avg_ms'], ' ms')}   "
        f"p95 {_fmt(s['latency_p95_ms'], ' ms')}   jitter {_fmt(s['jitter_ms'], ' ms')}",
        f"  packet loss {_fmt(s['loss_pct'], ' %', 2)} of {s['pings']} pings",
    ]
    for name, w in s["web"].items():
        lines.append(f"  {name:<11} {_fmt(w['ok_pct'], '% ok', 0)}   "
                     f"avg {_fmt(w['avg_ms'], ' ms', 0)}   ({w['checks']} checks)")
    return "\n".join(lines)


def run_survey(cfg, location: str, duration: int | None = None,
               out=print, sleep=time.sleep, clock=time.time) -> int:
    duration = int(duration or cfg.survey.seconds)
    db = cfg.db_file()
    if not db.exists():
        out(f"no readings yet: {db} does not exist. Start the dashboard first.")
        return 1
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        newest = conn.execute("SELECT MAX(ts) FROM ping_raw").fetchone()[0]
        if newest is None or clock() - newest > FRESH_S:
            out("netmon is not running, so there is nothing to record. "
                "Start the dashboard (or --headless) and try again.")
            return 1

        start = clock()
        marker = marker_path(cfg)
        marker.write_text(json.dumps({"location": location, "start": start,
                                      "end": start + duration}), encoding="utf-8")
        try:
            out(f"Recording '{location}' for {duration} s. Keep the kit still. Ctrl-C to cancel.")
            last_note = None
            while clock() < start + duration:
                left = int(start + duration - clock())
                if left % 10 == 0 and left != last_note:
                    out(f"  {left} s left")
                    last_note = left
                sleep(0.5)
            out("  saving...")
            sleep(FLUSH_GRACE_S)
            s = summarise(conn, cfg, start, start + duration)
        except KeyboardInterrupt:
            out("cancelled; nothing saved")
            return 130
        finally:
            try:
                marker.unlink()
            except OSError:
                pass

        csv_path = Path(os.path.expanduser(cfg.survey.csv_path))
        write_csv(csv_path, location, start, duration, s, cfg)
        out("")
        out(report(location, s))
        out(f"\nsaved to {csv_path}")
        return 0
    finally:
        conn.close()
