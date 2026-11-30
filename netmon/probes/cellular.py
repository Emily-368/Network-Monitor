"""Cellular signal from the Teltonika RUT200 the Pi is plugged into.

The router's modem is read with Teltonika's ``gsmctl`` command, run over SSH:

  * ``-q`` RSSI, ``-W`` RSRP, ``-M`` RSRQ, ``-Z`` SINR (the last three on 4G only)
  * ``-o`` operator, ``-t`` network type (LTE, WCDMA, ...)

Newer firmware prints several labelled values for ``-q`` alone; the parser
takes labelled values wherever it finds them and falls back to the bare number
each flag prints, so both styles work.

The password comes from a file outside the repository (``password_file``),
handed to ``sshpass`` through the environment so it never appears in a process
listing. With no password file, plain key-based SSH is tried instead.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path

from ..util import default_route

log = logging.getLogger(__name__)

# One SSH session runs every query. "@q" and so on mark where each one starts.
FLAGS = (("q", "rssi"), ("W", "rsrp"), ("M", "rsrq"), ("Z", "sinr"),
         ("o", "operator"), ("t", "network"))
REMOTE = ("for f in " + " ".join(f for f, _ in FLAGS)
          + '; do echo "@$f"; gsmctl -$f 2>&1; done')

# Readings outside these are an error message that happens to contain a number.
PLAUSIBLE = {"rssi": (-125, -20), "rsrp": (-156, -30), "rsrq": (-40, 0), "sinr": (-30, 50)}
_NOT_A_VALUE = re.compile(r"error|invalid|usage|unknown|not supported|n/a|timeout", re.I)
_LABELLED = re.compile(r"\b(RSSI|RSRP|RSRQ|SINR)\b\s*[:=]?\s*(-?\d+(?:\.\d+)?)", re.I)
_NUMBER = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\b")

FAILING_AFTER = 3       # failed reads before it counts as an event


def parse_gsmctl(text: str) -> dict:
    """Pull signal values, operator and network type out of the remote output."""
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        stripped = line.strip()
        if len(stripped) == 2 and stripped.startswith("@"):
            current = stripped[1]
            sections[current] = []
        elif current is not None and stripped:
            sections[current].append(stripped)

    out = {key: None for _, key in FLAGS}
    for name, value in _LABELLED.findall(text):
        key = name.lower()
        if out[key] is None:
            out[key] = float(value)
    for flag, key in FLAGS:
        lines = sections.get(flag) or []
        first = lines[0] if lines else ""
        if key in PLAUSIBLE:
            if out[key] is None and not _NOT_A_VALUE.search(first):
                m = _NUMBER.match(first)
                if m:
                    out[key] = float(m.group(1))
            low, high = PLAUSIBLE[key]
            if out[key] is not None and not low <= out[key] <= high:
                out[key] = None
        elif first and not _NOT_A_VALUE.search(first):
            out[key] = first[:24]
    return out


def describe_ssh_error(returncode: int | None, stderr: str) -> str:
    """A short, actionable reason for a failed read."""
    text = stderr.lower()
    if returncode is None:
        return "router not answering"
    if "permission denied" in text or returncode == 5:
        return "SSH login refused: check the password"
    if "connection refused" in text:
        return "SSH is off on the router"
    if "host key verification failed" in text or "remote host identification" in text:
        return "router's SSH key changed"
    if "no route" in text or "timed out" in text or "unreachable" in text:
        return "router not reachable"
    if "not found" in text and "gsmctl" in text:
        return "gsmctl missing: not a Teltonika?"
    return (stderr.strip().splitlines() or [f"ssh exit {returncode}"])[-1][:48]


class CellularProbe:
    name = "cellular"

    def __init__(self, cfg, state, storage):
        self.ccfg = cfg.probes.cellular
        self.state = state
        self.storage = storage
        self.interval = self.ccfg.interval
        self.enabled = bool(self.ccfg.enabled)
        self.data_dir = cfg.db_file().parent
        self._consec_fail = 0
        self._network = None
        self._warned_perms = False
        with state.lock:
            state.cell.enabled = self.enabled

    def _host(self) -> str | None:
        if self.ccfg.host and self.ccfg.host != "auto":
            return self.ccfg.host
        return default_route()[1]       # the router is the default gateway

    def _password(self) -> str | None:
        path = Path(os.path.expanduser(self.ccfg.password_file or ""))
        if not self.ccfg.password_file or not path.is_file():
            return None
        if path.stat().st_mode & 0o077 and not self._warned_perms:
            log.warning("%s can be read by other users: chmod 600 it", path)
            self._warned_perms = True
        return path.read_text(encoding="utf-8").strip() or None

    def command(self, host: str, password: str | None) -> tuple[list[str], dict]:
        """The ssh command line and environment for one read."""
        ssh = ["ssh", "-p", str(int(self.ccfg.port)),
               "-o", "StrictHostKeyChecking=accept-new",
               "-o", f"UserKnownHostsFile={self.data_dir / 'rut200_known_hosts'}",
               "-o", "ConnectTimeout=5",
               "-o", "LogLevel=ERROR"]
        env = dict(os.environ)
        if password is None:
            ssh += ["-o", "BatchMode=yes"]
        else:
            ssh = ["sshpass", "-e"] + ssh + [
                "-o", "PreferredAuthentications=password,keyboard-interactive",
                "-o", "PubkeyAuthentication=no",
                "-o", "NumberOfPasswordPrompts=1"]
            env["SSHPASS"] = password
        return ssh + [f"{self.ccfg.user}@{host}", REMOTE], env

    async def _read(self) -> tuple[dict | None, str | None]:
        host = self._host()
        if not host:
            return (None, "no route to the router")
        try:
            password = self._password()
        except OSError as exc:
            return (None, f"password file: {exc.strerror}")
        if password is not None and not shutil.which("sshpass"):
            return (None, "sshpass missing: sudo apt install sshpass")
        argv, env = self.command(host, password)

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.ccfg.timeout)
        except asyncio.TimeoutError:
            if proc is not None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()   # reap it, or every timeout leaves a zombie
            return (None, describe_ssh_error(None, ""))
        except OSError as exc:
            return (None, f"cannot run ssh: {exc.strerror}")

        text = out.decode("utf-8", "replace")
        if proc.returncode != 0 and "@q" not in text:
            return (None, describe_ssh_error(proc.returncode, err.decode("utf-8", "replace")))
        return (parse_gsmctl(text), None)

    async def tick(self) -> None:
        if not self.enabled:
            return
        reading, error = await self._read()
        now = time.time()

        events = []
        with self.state.lock:
            st = self.state.cell
            st.attempts += 1
            st.error = error
            if reading is None:
                st.fails += 1
                self._consec_fail += 1
                if self._consec_fail == FAILING_AFTER:
                    events.append(("modem", f"cannot read the RUT200: {error}"))
            else:
                if self._consec_fail >= FAILING_AFTER:
                    events.append(("modem", "RUT200 readings back"))
                self._consec_fail = 0
                st.record(now, reading)
                network = reading["network"]
                if self._network and network and network != self._network:
                    events.append(("modem", f"cell network {self._network} -> {network}"))
                if network:
                    self._network = network

        if reading is not None:
            self.storage.add_cell(now, reading["rssi"], reading["rsrp"], reading["rsrq"],
                                  reading["sinr"], reading["operator"], reading["network"])
        for kind, detail in events:
            self.state.note_event(now, kind, "RUT200", detail)
            self.storage.add_event(now, kind, "RUT200", detail)
            log.info("%s", detail)
        if error:
            self.state.note_error(f"cellular: {error}")
