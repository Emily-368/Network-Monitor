"""HTTP and HTTPS: can the site actually reach the web, not just answer pings?

Each target is fetched with a plain GET, timed from the start of the connection
to the first line of the response. HTTPS verifies the certificate, so a captive
portal or a filtering proxy shows up as a certificate error rather than passing.
Only the status line is read, which keeps each check to a few kilobytes - it
matters on a metered SIM.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
import time
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

FAILING_AFTER = 2       # one slow answer is not a fault


async def fetch(url: str, timeout: float) -> tuple[float | None, int | None, str | None]:
    """GET ``url``. Returns ``(ms, status, error)``."""
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    host = parts.hostname or ""
    port = parts.port or (443 if secure else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    context = ssl.create_default_context() if secure else None

    async def go() -> int:
        reader, writer = await asyncio.open_connection(
            host, port, ssl=context, server_hostname=host if secure else None)
        try:
            writer.write((f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                          f"User-Agent: netmon\r\nConnection: close\r\n\r\n").encode())
            await writer.drain()
            line = await reader.readline()
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (OSError, asyncio.TimeoutError, ssl.SSLError):
                pass
        fields = line.decode("latin-1").split()
        if len(fields) < 2 or not fields[1].isdigit():
            raise ValueError("not an HTTP reply")
        return int(fields[1])

    t0 = time.perf_counter()
    try:
        status = await asyncio.wait_for(go(), timeout=timeout)
    except asyncio.TimeoutError:
        return (None, None, "timeout")
    except ssl.SSLCertVerificationError:
        return (None, None, "cert error")       # often a captive portal
    except ssl.SSLError:
        return (None, None, "TLS error")
    except socket.gaierror:
        return (None, None, "DNS failed")
    except ConnectionRefusedError:
        return (None, None, "refused")
    except (OSError, ValueError) as exc:
        return (None, None, str(exc)[:24] or type(exc).__name__)
    ms = (time.perf_counter() - t0) * 1000.0
    if not 200 <= status < 400:
        return (ms, status, f"HTTP {status}")
    return (ms, status, None)


class WebProbe:
    name = "web"

    def __init__(self, cfg, state, storage):
        self.wcfg = cfg.probes.web
        self.state = state
        self.storage = storage
        self.interval = self.wcfg.interval
        self.enabled = bool(self.wcfg.enabled)

    async def tick(self) -> None:
        if not self.enabled:
            return
        targets = list(self.state.web)
        results = await asyncio.gather(
            *(fetch(t.url, self.wcfg.timeout) for t in targets), return_exceptions=True)
        now = time.time()

        events = []
        with self.state.lock:
            for target, res in zip(targets, results):
                if isinstance(res, BaseException):
                    res = (None, None, type(res).__name__)
                ms, status, error = res
                event = target.record(now, ms, status, error)
                if event:
                    events.append((target.name, event))
        for (target, res) in zip(targets, results):
            if isinstance(res, BaseException):
                continue
            ms, status, error = res
            self.storage.add_web(now, target.name, error is None, ms, status, error)
        for name, detail in events:
            kind = "down" if "failing" in detail else "up"
            self.state.note_event(now, kind, name, detail)
            self.storage.add_event(now, kind, name, detail)
            log.info("%s", detail)
