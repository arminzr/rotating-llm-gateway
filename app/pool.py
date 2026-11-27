"""Proxy pool with per-IP upstream-limit compliance.

Upstream allows 1 request/second, 2 parallel requests and a daily allowance
per IP. The pool rotates across many egress IPs so the gateway multiplies
those limits. Pure asyncio, no external deps.
"""
import asyncio
import json
import random
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

DAILY_MARKERS = ("daily", "allowance", "quota", "10000", "10,000")


@dataclass
class ProxyEntry:
    id: str
    url: str | None = None  # None => direct egress
    enabled: bool = True
    last_used: float = 0.0
    active: int = 0
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    total_requests: int = 0
    total_429: int = 0
    total_errors: int = 0

    @property
    def label(self) -> str:
        return self.url or "direct"


class ProxyPool:
    def __init__(self, path, spacing=1.05, max_parallel=2, max_failures=3,
                 transport=None, now=time.time):
        self.path = Path(path)
        self.spacing = spacing
        self.max_parallel = max_parallel
        self.max_failures = max_failures
        self._transport = transport
        self._now = now
        self.entries: dict[str, ProxyEntry] = {}
        self._seq = 0
        self._lock = asyncio.Lock()
        self.load()

    # ---- persistence -------------------------------------------------
    def load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
        except (ValueError, OSError):
            return
        for e in data.get("proxies", []):
            e.pop("active", None)
            try:
                self.entries[e["id"]] = ProxyEntry(**e)
            except TypeError:
                continue
        self._seq = len(self.entries)

    def save(self):
        data = {"proxies": [asdict(e) for e in self.entries.values()]}
        tmp = self.path.with_suffix(".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.path)

    # ---- management ---------------------------------------------------
    def add(self, url: str | None = None) -> str:
        for e in self.entries.values():
            if e.url == url:
                return e.id
        self._seq += 1
        eid = "p%d" % self._seq
        while eid in self.entries:
            self._seq += 1
            eid = "p%d" % self._seq
        self.entries[eid] = ProxyEntry(id=eid, url=url)
        self.save()
        return eid

    def remove(self, eid: str) -> bool:
        e = self.entries.get(eid)
        if e is None or e.active > 0:
            return False
        self.entries.pop(eid)
        self.save()
        return True

    def set_enabled(self, eid: str, enabled: bool) -> bool:
        e = self.entries.get(eid)
        if e is None:
            return False
        e.enabled = enabled
        if enabled:
            e.consecutive_failures = 0
            e.cooldown_until = 0.0
        self.save()
        return True

    def get(self, eid: str):
        return self.entries.get(eid)

    def stats(self):
        now = self._now()
        out = []
        for e in self.entries.values():
            d = asdict(e)
            d["label"] = e.label
            d["cooling_down"] = e.cooldown_until > now
            out.append(d)
        return out

    # ---- scheduling ----------------------------------------------------
    def _next_midnight(self) -> float:
        now = datetime.fromtimestamp(self._now(), tz=timezone.utc)
        nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return nxt.timestamp()

    async def acquire(self) -> ProxyEntry:
        """Reserve a usable egress; waits for spacing/parallel/cooldown."""
        while True:
            first_wait = None
            async with self._lock:
                now = self._now()
                usable = [e for e in self.entries.values()
                          if e.enabled and e.active < self.max_parallel
                          and e.cooldown_until <= now]
                if usable:
                    usable.sort(key=lambda e: (max(0.0, e.last_used + self.spacing - now), e.last_used))
                    wait = max(0.0, usable[0].last_used + self.spacing - now)
                    if wait <= 0.001:
                        e = usable[0]
                        e.active += 1
                        e.total_requests += 1
                        self.save()
                        return e
                    first_wait = wait
                else:
                    waits = []
                    for e in self.entries.values():
                        if not e.enabled:
                            continue
                        if e.active < self.max_parallel:
                            waits.append(max(e.cooldown_until, e.last_used + self.spacing) - now)
                        else:
                            waits.append(0.5)
                    first_wait = max(0.2, min(waits)) if waits else 1.0
            await asyncio.sleep(min(first_wait, 2.0) + random.uniform(0.0, 0.05))

    def release(self, entry: ProxyEntry):
        entry.active = max(0, entry.active - 1)
        entry.last_used = self._now()
        self.save()

    def note_result(self, entry: ProxyEntry, status: int, body: str = ""):
        if status == 429:
            entry.total_429 += 1
            low = (body or "").lower()
            if any(m in low for m in DAILY_MARKERS):
                entry.cooldown_until = self._next_midnight()
            else:
                entry.cooldown_until = self._now() + 5.0
        elif status >= 500:
            entry.total_errors += 1
            entry.cooldown_until = self._now() + 3.0
        else:
            entry.consecutive_failures = 0
        self.save()

    def note_error(self, entry: ProxyEntry):
        entry.total_errors += 1
        entry.consecutive_failures += 1
        if entry.consecutive_failures >= self.max_failures:
            entry.enabled = False
            entry.cooldown_until = self._now() + 300.0
        else:
            entry.cooldown_until = self._now() + 2.0
        self.save()
