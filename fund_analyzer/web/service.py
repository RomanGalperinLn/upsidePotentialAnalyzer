"""Report cache, build queue, and abuse limits for the website.

Rules, in order, for a request for (kind, ticker):
1. A fresh cached report is served instantly and costs nothing.
2. A build already running for that ticker is shared — duplicates never queue.
3. A recent failure is remembered briefly so a bad ticker can't be hammered.
4. Otherwise a NEW build is started, only if the visitor's hourly allowance,
   the global daily cap, and the queue length all allow it.

State is in memory, so run ONE server process (uvicorn, no multi-worker).
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .builder import KINDS, BuildResult, build_report_file

log = logging.getLogger("fund_analyzer.web.service")


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Limits:
    """Conservative defaults; loosen via env after watching real usage."""
    ttl_seconds: int = 6 * 3600
    failure_ttl_seconds: int = 10 * 60
    max_concurrent: int = 1
    max_queue: int = 6
    builds_per_ip_per_hour: int = 5
    daily_build_cap: int = 150
    build_timeout: int = 900

    @classmethod
    def from_env(cls) -> "Limits":
        return cls(
            ttl_seconds=_env_int("REPORT_TTL_HOURS", 6) * 3600,
            max_concurrent=max(1, _env_int("MAX_CONCURRENT_BUILDS", 1)),
            max_queue=_env_int("MAX_QUEUED_BUILDS", 6),
            builds_per_ip_per_hour=_env_int("BUILDS_PER_IP_PER_HOUR", 5),
            daily_build_cap=_env_int("DAILY_BUILD_CAP", 150),
        )


@dataclass
class Job:
    kind: str
    ticker: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "queued"          # queued | running | done | failed
    created: float = field(default_factory=time.time)
    finished: float | None = None


@dataclass
class Outcome:
    state: str                      # ready | building | failed | limited
    path: Path | None = None
    job: Job | None = None
    message: str = ""
    retry_after: int = 0


class ReportService:
    def __init__(
        self,
        cache_dir: Path,
        limits: Limits | None = None,
        builder: Callable[[str, str, Path, float], BuildResult] = build_report_file,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.limits = limits or Limits()
        self._builder = builder
        self._clock = clock
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=self.limits.max_concurrent, thread_name_prefix="report")
        self._inflight: dict[tuple[str, str], Job] = {}
        self._failed: dict[tuple[str, str], float] = {}
        self._ip_hits: dict[str, deque[float]] = defaultdict(deque)
        self._day = ""
        self.stats = {"served_cached": 0, "builds_started": 0, "builds_ok": 0,
                      "builds_failed": 0, "limited": 0, "builds_today": 0}

    # -- public --------------------------------------------------------------

    def path_for(self, kind: str, ticker: str) -> Path:
        return self.cache_dir / kind / f"{ticker}.html"

    def request(self, kind: str, ticker: str, ip: str) -> Outcome:
        assert kind in KINDS
        key = (kind, ticker)
        now = self._clock()
        with self._lock:
            path = self.path_for(kind, ticker)
            if path.exists() and now - path.stat().st_mtime < self.limits.ttl_seconds:
                self.stats["served_cached"] += 1
                return Outcome("ready", path=path)
            if key in self._inflight:
                return Outcome("building", job=self._inflight[key])
            failed_at = self._failed.get(key)
            if failed_at and now - failed_at < self.limits.failure_ttl_seconds:
                return Outcome("failed", message=f"No report could be built for {ticker}.")
            denial = self._check_limits(ip, now)
            if denial:
                self.stats["limited"] += 1
                # A stale copy beats nothing when we're at capacity.
                if path.exists():
                    return Outcome("ready", path=path)
                return denial
            self._ip_hits[ip].append(now)
            self.stats["builds_started"] += 1
            self.stats["builds_today"] += 1
            job = Job(kind, ticker)
            self._inflight[key] = job
        self._pool.submit(self._run, job)
        return Outcome("building", job=job)

    def snapshot(self) -> dict:
        with self._lock:
            return {**self.stats, "in_flight": [f"{j.kind}:{j.ticker}:{j.status}" for j in self._inflight.values()],
                    "limits": self.limits.__dict__}

    # -- internals -----------------------------------------------------------

    def _check_limits(self, ip: str, now: float) -> Outcome | None:
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        if today != self._day:
            self._day, self.stats["builds_today"] = today, 0
        if self.stats["builds_today"] >= self.limits.daily_build_cap:
            return Outcome("limited", message="The site has reached today's limit for new reports. "
                           "Reports already built are still available; new ones resume tomorrow (UTC).",
                           retry_after=3600)
        if len(self._inflight) >= self.limits.max_concurrent + self.limits.max_queue:
            return Outcome("limited", message="The server is busy building other reports. Try again in a minute.",
                           retry_after=60)
        hits = self._ip_hits[ip]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= self.limits.builds_per_ip_per_hour:
            wait = int(3600 - (now - hits[0])) + 1
            return Outcome("limited", message=f"You've requested {len(hits)} new reports in the last hour. "
                           f"Try again in about {max(1, wait // 60)} min — cached reports stay available.",
                           retry_after=wait)
        return None

    def _run(self, job: Job) -> None:
        key = (job.kind, job.ticker)
        job.status = "running"
        try:
            result = self._builder(job.kind, job.ticker, self.path_for(job.kind, job.ticker), self.limits.build_timeout)
        except Exception as exc:          # builder bug — never leave a job stuck "running"
            log.exception("report build crashed for %s:%s", *key)
            result = BuildResult(False, 0.0, repr(exc))
        with self._lock:
            job.finished = self._clock()
            job.status = "done" if result.ok else "failed"
            self._inflight.pop(key, None)
            if result.ok:
                self.stats["builds_ok"] += 1
                self._failed.pop(key, None)
            else:
                self.stats["builds_failed"] += 1
                self._failed[key] = self._clock()
        log.info("build %s:%s %s in %.1fs %s", job.kind, job.ticker, job.status, result.seconds, result.detail)
