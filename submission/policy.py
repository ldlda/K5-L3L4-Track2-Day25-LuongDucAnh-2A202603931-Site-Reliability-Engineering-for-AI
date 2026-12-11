"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls the hooks
below on every request. The starter version runs, but it is naive on purpose:
no retry, no circuit breaker, no per-tenant limit, no load shedding. Measure
it first (`make baseline`, `make chaos`), then improve one hook at a time and
measure again. Keep every change you can justify with a number.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small", # e.g. "fallback-small"; None = no fallback
    "max_attempts": 3,               # total tries per model (1 = no retry)
    "request_timeout_s": 10.0,       # per provider call
    "max_inflight": 1000,            # gateway concurrency cap (C)
    "tenant_rate_per_s": 1000.0,     # token-bucket refill per tenant, requests/s (C)
    "tenant_burst": 1000,            # token-bucket capacity per tenant (C)
    "breaker_failure_threshold": 5,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    `retry_after_s` is the provider's `retry-after` header when it sent a 429,
    else None. Exponential backoff with full jitter, honouring retry-after
    up to a cap so a single retry doesn't blow the 800 ms TTFT SLO.
    """
    base = 0.05
    cap = 0.40
    if retry_after_s is not None:
        return min(max(0.0, retry_after_s), cap)
    window = min(cap, base * (2 ** max(0, attempt - 1)))
    return rng.uniform(0.0, window)


def is_retryable(status: int) -> bool:
    """Retry only transient rate-limit and 5xx server errors."""
    return status == 429 or 500 <= status < 600


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Three-state circuit breaker: closed -> open -> half-open -> closed."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                if now() - self._opened_at >= self.reset_s:
                    self.state = "half-open"
                    self._probe_in_flight = True
                    return True
                return False
            # half-open: allow only one probe at a time
            if not self._probe_in_flight:
                self._probe_in_flight = True
                return True
            return False

    def record(self, success: bool) -> None:
        with self._lock:
            if self.state == "half-open":
                self._probe_in_flight = False
                if success:
                    self.state = "closed"
                    self._failures = 0
                else:
                    self.state = "open"
                    self._opened_at = now()
            elif self.state == "closed":
                if success:
                    self._failures = 0
                else:
                    self._failures += 1
                    if self._failures >= self.failure_threshold:
                        self.state = "open"
                        self._opened_at = now()


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Requests-per-second limit for one tenant. The starter allows everything.
    TODO: refill `rate_per_s` tokens per second up to `burst`; take one per
    request; must be thread-safe (the gateway is multi-threaded)."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.lock = threading.Lock()

    def allow(self) -> bool:
        return True


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Called before a request is admitted. Return True to answer 503 now
    (fast failure) instead of queueing a request that will miss the SLO anyway.
    `inflight` = requests currently inside the gateway; `recent_p95_ttft_ms` =
    p95 TTFT of the last ~50 completed requests (None until enough data).
    TODO: shed on CONFIG["max_inflight"] and/or on latency."""
    return False


def now() -> float:
    return time.monotonic()
