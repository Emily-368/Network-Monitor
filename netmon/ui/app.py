"""The dashboard itself.

Layout, for the 5" 800x480 DSI panel (DFRobot DFR0550-V2):

    +----------------------------------------------------------------+
    | VERDICT (what is wrong and whose problem)  detail  | window clock |
    +------------------+------------------+--------------------------+
    | PI HEALTH + SD   | LATENCY          | CELLULAR (RUT200)        |
    | user@host, IP    |                  | RSSI RSRP RSRQ SINR      |
    +------------------+------------------+--------------------------+
    | JITTER | PACKET LOSS | DNS | HTTP | HTTPS | LINK + errors      |
    +----------------------------------------------------------------+
    | per-target table + latest event                                |
    +----------------------------------------------------------------+

Built as a field-testing kit: the Pi is plugged into a Teltonika RUT200, and the
screen answers "is this a good spot for the gateway?". The cellular tile rates
the RUT200's signal; latency, loss and the HTTP/HTTPS checks show whether that
signal actually carries traffic. A survey run from the command line shows in the
header while it records.

Tap the header for the touch menu; tap anywhere else to change the time window.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk

from .. import signal_quality as Q
from ..survey import marker_path, read_marker
from ..util import (fmt_avail, fmt_clock, fmt_duration, fmt_mbps, fmt_ms,
                    fmt_pct, fmt_rate)
from ..verdict import diagnose
from . import theme as T
from .theme import Theme
from .widgets import (BarChart, CapacityMeter, LineChart, Panel, SignalTable,
                      StatRow, TargetTable, Tile, set_label)

log = logging.getLogger(__name__)

MENU_TIMEOUT_MS = 15000     # an unattended kiosk must not stay stuck on the menu
TAP_DEBOUNCE_S = 0.6        # one finger should not count as two taps


def _fmt_window(seconds: int) -> str:
    if seconds >= 3600:
        return f"{seconds // 3600}h"
    if seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _human_bytes(n: int) -> str:
    if n <= 0:
        return "0B"
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}T"


class Dashboard:
    """Builds the widget tree once, then only pushes values into it."""

    def __init__(self, root: tk.Tk, cfg, state, collector=None):
        self.root = root
        self.cfg = cfg
        self.state = state
        self.collector = collector
        self.th = cfg.thresholds
        self.windows = list(cfg.ui.windows)
        self.window_s = cfg.ui.window_seconds
        self.theme = Theme(root, cfg.ui.height)
        self._after_id = None
        self._closing = False
        # How long a line may bridge missing columns before it breaks. Tied to
        # each probe's cadence, so a real gap in the data still reads as a gap.
        self.gap_ping = cfg.probes.ping.interval * 3.0
        self.gap_dns = cfg.probes.dns.interval * 2.5
        self.gap_web = cfg.probes.web.interval * 2.5
        self.survey_marker = marker_path(cfg)
        self._menu_after = None
        self._last_tap = float("-inf")

        root.configure(bg=T.PAGE)
        root.title("netmon")
        self._build()
        self._build_menu()
        self._bind_keys()

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #

    def _build(self) -> None:
        th = self.theme
        outer = tk.Frame(self.root, bg=T.PAGE)
        outer.pack(fill="both", expand=True, padx=4, pady=4)
        # The charts take whatever the fixed-height rows leave over.
        # Tall enough to stay an easy target: tapping the header opens the menu.
        outer.grid_rowconfigure(0, weight=0, minsize=30)
        outer.grid_rowconfigure(1, weight=1, minsize=150)
        outer.grid_rowconfigure(2, weight=0)
        outer.grid_rowconfigure(3, weight=0)
        outer.grid_columnconfigure(0, weight=1)

        # -- header ----------------------------------------------------- #
        head = tk.Frame(outer, bg=T.PAGE)
        self.head = head
        head.grid(row=0, column=0, sticky="nsew", pady=(0, 4))
        head.grid_columnconfigure(0, weight=1)

        mid = tk.Frame(head, bg=T.PAGE)
        mid.grid(row=0, column=0, sticky="w")
        self.hdr_state = tk.Label(mid, text="", bg=T.PAGE, fg=T.INK2, font=th.verdict,
                                  bd=0, pady=0)
        self.hdr_state.pack(side="left")
        self.hdr_detail = tk.Label(mid, text="", bg=T.PAGE, fg=T.INK2, font=th.label,
                                   bd=0, pady=0)
        self.hdr_detail.pack(side="left", padx=(10, 0))

        right = tk.Frame(head, bg=T.PAGE)
        right.grid(row=0, column=1, sticky="e")
        self.hdr_survey = tk.Label(right, text="", bg=T.PAGE, fg=T.STATUS["warn"],
                                   font=th.chip)
        self.hdr_survey.pack(side="left", padx=(0, 10))
        self.hdr_window = tk.Label(right, text="", bg=T.PAGE, fg=T.MUTED, font=th.label)
        self.hdr_window.pack(side="left", padx=(0, 8))
        self.hdr_clock = tk.Label(right, text="", bg=T.PAGE, fg=T.INK, font=th.clock)
        self.hdr_clock.pack(side="left")

        # -- primary row ------------------------------------------------ #
        prime = tk.Frame(outer, bg=T.PAGE)
        prime.grid(row=1, column=0, sticky="nsew")
        prime.grid_rowconfigure(0, weight=1)
        for col in range(3):
            prime.grid_columnconfigure(col, weight=1, uniform="p")

        self.t_latency = Tile(prime, th, "Latency", unit="ms")
        self.t_latency.grid(row=0, column=1, sticky="nsew", padx=4)
        self.c_latency = LineChart(self.t_latency.body, th,
                                   [("rtt", T.SERIES["blue"])], height=60)
        self.c_latency.pack(fill="both", expand=True)

        self.t_pi = Tile(prime, th, "Pi health", unit="°C", hero_font=th.hero_sm)
        self.t_pi.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        # Above the readings, and big enough to read off the panel to type into ssh.
        who = tk.Frame(self.t_pi.inner, bg=T.PANEL)
        who.pack(fill="x", padx=6, before=self.t_pi.value_lbl.master)
        who_top = tk.Frame(who, bg=T.PANEL)
        who_top.pack(fill="x")
        self.pi_conn = tk.Label(who_top, text="", bg=T.PANEL, fg=T.INK2, font=th.label,
                                anchor="e", bd=0, pady=0)
        self.pi_conn.pack(side="right")
        self.pi_host = tk.Label(who_top, text="", bg=T.PANEL, fg=T.INK2, font=th.host,
                                anchor="w", bd=0, pady=0)
        self.pi_host.pack(side="left")
        self.pi_ip = tk.Label(who, text="", bg=T.PANEL, fg=T.INK, font=th.address,
                              anchor="w", bd=0, pady=0)
        self.pi_ip.pack(fill="x")
        pi_color = T.SERIES["magenta"]
        self.m_pi = CapacityMeter(
            self.t_pi.body, th,
            [("cpu", pi_color), ("ram", pi_color), ("sd", pi_color), ("wear est", pi_color)],
            warn_pct=[90.0, self.th.ram_warn_pct, self.th.sd_used_warn_pct,
                      self.th.sd_wear_warn_pct],
            label_w=52, value_w=70)
        self.m_pi.pack(fill="x")
        self.r_pi_written = StatRow(self.t_pi.body, th, "SD written")
        self.r_pi_written.pack(fill="x", padx=2, pady=(2, 0))

        self.t_cell = Tile(prime, th, "Cellular", hero_font=th.hero_sm)
        self.t_cell.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        self.cell_table = SignalTable(self.t_cell.body, th)
        self.cell_table.pack(fill="x")
        self.r_cell_speed = StatRow(self.t_cell.body, th, "speed")
        self.r_cell_speed.pack(fill="x", padx=2, pady=(4, 0))

        # -- compact row ------------------------------------------------ #
        row2 = tk.Frame(outer, bg=T.PAGE)
        row2.grid(row=2, column=0, sticky="nsew", pady=4)
        row2.grid_rowconfigure(0, weight=1)
        for col in range(6):
            row2.grid_columnconfigure(col, weight=1, uniform="s")

        def compact(col: int, title: str, unit: str, chart_color: str | None):
            tile = Tile(row2, th, title, unit=unit, compact=True,
                        hero_font=th.hero_xs)
            tile.grid(row=0, column=col, sticky="nsew",
                      padx=(0 if col == 0 else 4, 0))
            chart = None
            if chart_color:
                chart = LineChart(tile.body, th, [(title, chart_color)],
                                  height=26, show_axis=False)
                chart.pack(fill="both", expand=True)
            return tile, chart

        self.t_jitter, self.c_jitter = compact(0, "Jitter", "ms", T.SERIES["aqua"])
        self.t_loss, _ = compact(1, "Packet loss", "%", None)
        self.c_loss = BarChart(self.t_loss.body, th, T.SERIES["blue"], height=26,
                               show_axis=False)
        self.c_loss.pack(fill="both", expand=True)
        self.t_dns, self.c_dns = compact(2, "DNS", "ms", T.SERIES["yellow"])
        # The first two configured web checks; normally HTTP then HTTPS.
        names = [t.name for t in self.cfg.probes.web.targets] + ["HTTP", "HTTPS"]
        self.t_web1, self.c_web1 = compact(3, names[0], "ms", T.SERIES["orange"])
        self.t_web2, self.c_web2 = compact(4, names[1], "ms", T.SERIES["green"])
        self.t_link, _ = compact(5, "Link", "Mbps", None)

        self.r_link_err = StatRow(self.t_link.body, th, "errors")
        self.r_link_err.pack(fill="x")
        self.r_link_total = StatRow(self.t_link.body, th, "total")
        self.r_link_total.pack(fill="x")

        # -- table ------------------------------------------------------ #
        bottom = Panel(outer, th, "Targets")
        bottom.grid(row=3, column=0, sticky="nsew")
        # Footer first, so a short panel eats into the table rather than
        # clipping the status line off the bottom of the screen.
        self.footer = tk.Label(bottom.body, text="", bg=T.PANEL, fg=T.MUTED,
                               font=th.label, anchor="w", justify="left", bd=0, pady=0)
        self.footer.pack(fill="x", side="bottom", pady=(2, 0))
        self.table = TargetTable(bottom.body, th, rows=len(self.cfg.targets))
        self.table.pack(fill="x", side="top", expand=False)

    def _build_menu(self) -> None:
        """The touch menu: everything a keyboard does, for a panel without one."""
        self.menu = tk.Frame(self.root, bg=T.AXIS, bd=0)
        inner = tk.Frame(self.menu, bg=T.PANEL)
        inner.pack(fill="both", expand=True, padx=2, pady=2)
        for text, action in (("Run speed test (uses data)", self._menu_bandwidth),
                             ("Exit dashboard", self.quit),
                             ("Close", self.hide_menu)):
            tk.Button(inner, text=text, command=action, font=self.theme.menu,
                      bg=T.PANEL_ALT, fg=T.INK, activebackground=T.AXIS,
                      activeforeground=T.INK, bd=0, highlightthickness=0,
                      pady=14).pack(fill="x", padx=8, pady=6)

    # ------------------------------------------------------------------ #
    # Input
    # ------------------------------------------------------------------ #

    def _bind_keys(self) -> None:
        r = self.root
        r.bind("<Escape>", lambda e: self.quit())
        r.bind("<q>", lambda e: self.quit())
        r.bind("<f>", lambda e: self.toggle_fullscreen())
        r.bind("<b>", lambda e: self.run_bandwidth_now())
        r.bind("<Button-1>", self._on_tap)
        r.bind("<Right>", lambda e: self.cycle_window(1))
        r.bind("<Left>", lambda e: self.cycle_window(-1))
        for i, seconds in enumerate(self.windows[:9], start=1):
            r.bind(str(i), lambda e, s=seconds: self.set_window(s))

    def _on_tap(self, event) -> None:
        if self.menu.winfo_ismapped():
            return      # the buttons handle their own taps
        now = time.monotonic()
        if now - self._last_tap < TAP_DEBOUNCE_S:
            return
        self._last_tap = now
        header_bottom = self.head.winfo_rooty() + self.head.winfo_height()
        if event.y_root < header_bottom:
            self.show_menu()
        else:
            self.cycle_window()

    def show_menu(self) -> None:
        self.menu.place(relx=0.5, rely=0.5, anchor="center", width=340)
        self._menu_after = self.root.after(MENU_TIMEOUT_MS, self.hide_menu)

    def hide_menu(self) -> None:
        if self._menu_after is not None:
            self.root.after_cancel(self._menu_after)
            self._menu_after = None
        self.menu.place_forget()

    def _menu_bandwidth(self) -> None:
        self.hide_menu()
        self.run_bandwidth_now()

    def set_window(self, seconds: int) -> None:
        self.window_s = seconds
        self.refresh()

    def cycle_window(self, step: int = 1) -> None:
        try:
            idx = self.windows.index(self.window_s)
        except ValueError:
            idx = 0
        self.set_window(self.windows[(idx + step) % len(self.windows)])

    def toggle_fullscreen(self) -> None:
        current = bool(self.root.attributes("-fullscreen"))
        self.root.attributes("-fullscreen", not current)
        self.root.configure(cursor="none" if (not current and self.cfg.ui.hide_cursor)
                            else "")

    def run_bandwidth_now(self) -> None:
        if self.collector is None:
            return
        if self.collector.request_bandwidth():
            self.footer.configure(text="speed test requested")

    def quit(self) -> None:
        self._closing = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self.root.quit()

    # ------------------------------------------------------------------ #
    # The refresh loop
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        # Once the event loop is running, so the charts have a size to draw into.
        self._after_id = self.root.after(200, self.refresh)

    def refresh(self) -> None:
        if self._closing:
            return
        # Called on a tap as well as by the timer: there must only ever be one
        # pending timer, or every tap would add another permanent redraw loop.
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None
        try:
            snap = self.state.snapshot(self.window_s)
            self._render(snap)
        except tk.TclError:
            return                      # window went away mid-update
        except Exception:               # noqa: BLE001 - a UI bug must not kill the Pi
            log.exception("dashboard refresh failed")
        if not self._closing:
            self._after_id = self.root.after(self.cfg.ui.refresh_ms, self.refresh)

    # -- rendering ------------------------------------------------------ #

    def _render(self, snap: dict) -> None:
        now = snap["now"]
        t1 = now
        t0 = now - self.window_s
        stale = snap["stale"]
        primary = snap["primary"] or {}
        iface = snap["iface"]
        bw = snap["bandwidth"]

        spans = bw["spans"]
        self._render_header(snap)
        self._render_latency(primary, t0, t1, stale, spans)
        self._render_loss(primary, t0, t1, stale, spans)
        self._render_cell(snap, stale)
        self._render_compact(primary, iface, snap, t0, t1, stale)
        self._render_table(snap)
        self._render_pi(snap, stale)
        self._render_footer(snap)

    def _render_header(self, snap) -> None:
        set_label(self.hdr_clock, text=fmt_clock(snap["now"]))
        set_label(self.hdr_window, text=_fmt_window(self.window_s))

        survey = read_marker(self.survey_marker)
        if survey and snap["now"] < survey["end"] + 30:
            left = int(survey["end"] - snap["now"])
            set_label(self.hdr_survey, text=f"● SURVEY {str(survey['location'])[:16]}  "
                                            + (f"{left}s" if left > 0 else "saving"))
        else:
            set_label(self.hdr_survey, text="")

        lv, headline, detail = diagnose(snap, self.th)
        set_label(self.hdr_state, text=f"● {headline}",
                  fg=T.MUTED if lv == "none" else T.status_color(lv))
        set_label(self.hdr_detail, text=detail)

    def _render_latency(self, p, t0, t1, stale, spans) -> None:
        th = self.th
        tile = self.t_latency
        if stale or not p:
            tile.set_level("none")
            tile.set_value("--", "collector not reporting")
            return

        lv = T.level(p.get("rtt_avg"), th.latency_warn_ms, th.latency_crit_ms)
        lv = T.worst(lv, T.level(p.get("rtt_p95"), th.latency_crit_ms,
                                 th.latency_crit_ms * 2))
        # One missed echo is a warning; only an outage is critical.
        if p.get("outage_since"):
            lv = "crit"
        elif p.get("has_data") and not p.get("alive"):
            lv = T.worst(lv, "warn")
        tile.set_level(lv)
        tile.set_value(
            fmt_ms(p.get("rtt")),
            sub=(f"avg {fmt_ms(p.get('rtt_avg'))}  p95 {fmt_ms(p.get('rtt_p95'))}  "
                 f"max {fmt_ms(p.get('rtt_max'))}"),
            aux=f"{p.get('name', '')}",
        )
        lost_ts = [t for t, l in zip(p["ts"], p["lost_series"]) if l > 0]
        self.c_latency.draw(
            [p["ts"]], [p["rtt_series"]], t0, t1,
            y_floor=max(10.0, th.latency_warn_ms / 2),
            fmt=lambda v: f"{v:g}", lost_ts=lost_ts, max_gap_s=self.gap_ping,
            spans=spans,
        )

    def _render_loss(self, p, t0, t1, stale, spans) -> None:
        th = self.th
        tile = self.t_loss
        if stale or not p:
            tile.set_level("none")
            tile.set_value("--")
            return

        loss = p.get("loss_pct")
        lv = T.level(loss, th.loss_warn_pct, th.loss_crit_pct)
        tile.set_level(lv, show_text=False)
        tile.set_value(
            fmt_pct(loss),
            sub=f"{p.get('loss_window_lost', 0)} lost in {_fmt_window(self.window_s)}",
        )
        values = [l * 100.0 for l in p["lost_series"]]
        self.c_loss.draw(p["ts"], values, t0, t1, y_floor=max(1.0, th.loss_warn_pct),
                         spans=spans)

    def _render_cell(self, snap, stale) -> None:
        """The RUT200's signal, rated, plus the last on-demand speed test."""
        tile = self.t_cell
        cell = snap["cell"]
        bw = snap["bandwidth"]

        if bw.get("running"):
            speed = "running..."
        elif bw.get("down_mbps"):
            age = fmt_duration(bw.get("age_s")) if bw.get("age_s") else "now"
            speed = f"{fmt_mbps(bw['down_mbps'])}↓ {fmt_mbps(bw.get('up_mbps'))}↑ · {age}"
        else:
            speed = "tap header to test"
        self.r_cell_speed.set(speed)

        quality = Q.assess(cell, self.th)
        if not cell["enabled"]:
            tile.set_level("none")
            tile.set_value("off", sub="probes.cellular is disabled")
        elif stale:
            tile.set_level("none")
            tile.set_value("--", sub="collector not reporting")
        elif not cell["fresh"]:
            tile.set_level("none")
            tile.set_value("--", sub=cell["error"] or "waiting for the RUT200")
        elif cell["no_signal"]:
            tile.set_level("crit")
            tile.set_value("No signal", sub=cell["operator"] or "no operator",
                           aux=cell["network"])
        else:
            tile.set_level(Q.level(quality["overall"]))
            tile.set_value(Q.word(quality["overall"]),
                           sub=cell["operator"] or "operator unknown", aux=cell["network"])

        for i, (metric, unit) in enumerate(zip(Q.METRICS, ("dBm", "dBm", "dB", "dB"))):
            value = cell[metric]
            self.cell_table.set_row(i, "--" if value is None else f"{value:.0f} {unit}",
                                    Q.word(quality[metric]) if value is not None else "",
                                    Q.level(quality[metric]))

    def _render_web(self, tile, chart, w, stale, t0, t1) -> None:
        th = self.th
        if stale or w is None:
            tile.set_level("none")
            tile.set_value("--", sub="" if stale else "not configured")
            return
        if not w["attempts"]:
            lv = "none"
        elif w["failing"]:
            lv = "crit"
        elif w["error"]:
            lv = "warn"
        else:
            lv = T.level(w["ms"], th.web_warn_ms, th.web_crit_ms)
        tile.set_level(lv, show_text=False)
        if w["error"]:
            sub = w["error"]
        elif w["status"]:
            sub = f"{w['status']} OK"
        else:
            sub = "waiting"
        tile.set_value("--" if w["error"] else fmt_ms(w["ms"], 0), sub=sub)
        chart.draw([w["ts"]], [w["series"]], t0, t1, y_floor=200.0,
                   max_gap_s=self.gap_web)

    def _render_compact(self, p, iface, snap, t0, t1, stale) -> None:
        th = self.th

        # Jitter
        if stale or not p:
            self.t_jitter.set_level("none")
            self.t_jitter.set_value("--")
        else:
            lv = T.level(p.get("jitter"), th.jitter_warn_ms, th.jitter_crit_ms)
            self.t_jitter.set_level(lv, show_text=False)
            self.t_jitter.set_value(fmt_ms(p.get("jitter")),
                                    sub=f"peak {fmt_ms(p.get('jitter_max'))} ms")
            self.c_jitter.draw([p["ts"]], [p["jitter_series"]], t0, t1,
                               y_floor=max(2.0, th.jitter_warn_ms / 2),
                               max_gap_s=self.gap_ping)

        # DNS lookup
        dns = snap["dns"]
        if stale or not dns["enabled"]:
            self.t_dns.set_level("none")
            self.t_dns.set_value("--", sub="" if stale else "disabled")
        else:
            failed = dns["attempts"] and dns["ms"] is None
            self.t_dns.set_level("crit" if dns["failing"]
                                 else "warn" if failed
                                 else T.level(dns["ms"], th.tcp_warn_ms, th.tcp_crit_ms),
                                 show_text=False)
            self.t_dns.set_value(fmt_ms(dns["ms"]),
                                 sub=f"failed {fmt_pct(100.0 * dns['fails'] / dns['attempts'])}%"
                                 if dns["attempts"] else "")
            self.c_dns.draw([dns["ts"]], [dns["series"]], t0, t1,
                            y_floor=50.0, max_gap_s=self.gap_dns)

        web = snap["web"] + [None, None]
        self._render_web(self.t_web1, self.c_web1, web[0], stale, t0, t1)
        self._render_web(self.t_web2, self.c_web2, web[1], stale, t0, t1)

        # The link itself, and the errors on it
        self._render_link(iface, stale)

    def _render_link(self, iface, stale) -> None:
        th = self.th
        tile = self.t_link
        if stale:
            tile.set_level("none")
            tile.set_value("--")
            return

        up, signal, speed = iface["link_up"], iface["signal_dbm"], iface["speed_mbps"]
        lv = T.level(iface.get("err_rate"), th.err_warn_rate, th.err_crit_rate)
        if up is False:
            hero, unit = "DOWN", ""
            lv = "crit"
        elif signal is not None:
            hero, unit = f"{signal:.0f}", "dBm"
            lv = T.worst(lv, T.level(signal, th.signal_warn_dbm, th.signal_crit_dbm,
                                     lower_is_better=False))
        elif speed:
            hero, unit = f"{speed:.0f}", "Mbps"
            # Ethernet that has fallen back to 10 Mbps is nearly always the cable.
            lv = T.worst(lv, "warn" if speed < 100 else "ok")
        else:
            hero, unit = "UP" if up else "--", ""
        tile.set_level(lv, show_text=False)
        tile.set_unit(unit)
        tile.set_value(hero, sub=iface["name"] or "")
        self.r_link_err.set(f"{fmt_rate(iface.get('err_rate'))}/s")
        self.r_link_total.set(str(iface.get("errors_total", 0)
                                  + iface.get("drops_total", 0)))

    def _render_table(self, snap) -> None:
        th = self.th
        for i, t in enumerate(snap["targets"]):
            lv = T.worst(
                T.level(t.get("rtt_avg"), th.latency_warn_ms, th.latency_crit_ms),
                T.level(t.get("loss_pct"), th.loss_warn_pct, th.loss_crit_pct),
                T.level(t.get("jitter"), th.jitter_warn_ms, th.jitter_crit_ms),
            )
            if t.get("outage_since"):
                lv = "crit"
                state = "DOWN " + fmt_duration(snap["now"] - t["outage_since"])
            elif snap["stale"]:
                lv = "none"
                state = "--"
            elif not t.get("has_data"):
                lv = "none"
                state = "WAITING"
            elif not t.get("alive"):
                lv = T.worst(lv, "warn")
                state = "NO REPLY"
            else:
                state = T.status_text(lv)
            self.table.set_row(i, [
                t.get("name", "?"),
                t.get("host", "?"),
                fmt_ms(t.get("rtt")),
                fmt_ms(t.get("rtt_avg")),
                fmt_ms(t.get("rtt_p95")),
                fmt_ms(t.get("jitter")),
                fmt_pct(t.get("loss_pct")),
                fmt_avail(t.get("avail_1h")),
                fmt_avail(t.get("avail_24h")),
                state,
            ], lv, primary=bool(t.get("primary")))

    def _render_pi(self, snap, stale) -> None:
        th = self.th
        tile = self.t_pi
        system = snap["system"]

        # Shown even if the collector stalls: that is when you need to ssh in.
        ip = snap["iface"]["ip"]
        set_label(self.pi_host, text=f"{snap['username']}@{snap['hostname']}")
        set_label(self.pi_conn, text=snap["iface"]["connection"])
        set_label(self.pi_ip, text=ip or "no IP address",
                  fg=T.INK if ip else T.STATUS["warn"])

        if stale:
            tile.set_level("none")
            tile.set_value("--")
            return

        temp, cpu, ram = system["temp_c"], system["cpu_pct"], system["ram_pct"]
        used, wear = system["sd_used_pct"], system["sd_wear_pct"]
        errors = system["sd_errors"]

        # The signs of a card actually failing, as opposed to one merely wearing.
        if system["sd_readonly"]:
            sd_level, sd_text = "crit", "SD READ-ONLY"
        elif errors:
            sd_level, sd_text = "warn", f"SD {errors} errors"
        else:
            sd_level, sd_text = "none" if errors is None else "ok", "SD OK"

        tile.set_level(T.worst(T.level(temp, th.temp_warn_c, th.temp_crit_c),
                               system["power_level"] or "none",
                               T.level(ram, th.ram_warn_pct, th.ram_crit_pct),
                               T.level(used, th.sd_used_warn_pct, th.sd_used_crit_pct),
                               T.level(wear, th.sd_wear_warn_pct, th.sd_wear_crit_pct),
                               sd_level))
        power = system["power_text"] or "power unknown"
        tile.set_value("--" if temp is None else f"{temp:.0f}",
                       sub=power if errors is None and sd_level != "crit"
                       else f"{power} · {sd_text}",
                       aux=f"up {fmt_duration(system['uptime_s'])}"
                       if system["uptime_s"] is not None else "")

        def pct(value, digits=0):
            return "--" if value is None else f"{value:.{digits}f}%"

        free = system["sd_free_bytes"]
        self.m_pi.draw([cpu, ram, used, wear],
                       [pct(cpu), pct(ram),
                        "--" if free is None else f"{_human_bytes(free)} free",
                        pct(wear, 1)])
        written, per_day = system["sd_written_bytes"], system["sd_written_per_day"]
        self.r_pi_written.set("--" if written is None else
                              f"{_human_bytes(written)}, {_human_bytes(per_day or 0)}/day")

    def _render_footer(self, snap) -> None:
        bits = []
        if snap["stale"]:
            age = snap["now"] - (snap["collector_ts"] or snap["now"])
            bits.append(f"collector silent for {age:.0f}s")
        if snap["db_error"]:
            bits.append(f"db: {snap['db_error'][:48]}")
        if snap["errors"]:
            bits.append(snap["errors"][-1][:64])
        if snap["events"]:
            ev = snap["events"][-1]
            bits.append(f"{time.strftime('%H:%M', time.localtime(ev['ts']))} "
                        f"{ev['detail'][:48]}")
        if not bits:
            bits.append(f"history {_human_bytes(snap['db_bytes'])}"
                        f"   tap header for menu"
                        f"   survey a spot: bash scripts/survey.sh \"Name\"")
        set_label(self.footer, text="     ".join(bits))


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def run_dashboard(cfg, state, collector=None) -> None:
    """Create the Tk root, run the dashboard, and return when the window closes."""
    root = tk.Tk()
    root.geometry(f"{cfg.ui.width}x{cfg.ui.height}")
    # A smaller panel would just clip the layout, with no error to say why.
    screen = (root.winfo_screenwidth(), root.winfo_screenheight())
    if screen[0] < cfg.ui.width or screen[1] < cfg.ui.height:
        log.warning("screen is %dx%d but the layout needs %dx%d: text will be cut off",
                    screen[0], screen[1], cfg.ui.width, cfg.ui.height)
    root.minsize(640, 400)
    if cfg.ui.fullscreen:
        try:
            root.attributes("-fullscreen", True)
        except tk.TclError:
            log.warning("fullscreen not supported by this window manager")
    if cfg.ui.hide_cursor:
        root.configure(cursor="none")

    dash = Dashboard(root, cfg, state, collector)
    root.protocol("WM_DELETE_WINDOW", dash.quit)
    dash.start()
    try:
        root.mainloop()
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
