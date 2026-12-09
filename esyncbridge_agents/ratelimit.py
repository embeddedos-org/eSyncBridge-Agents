"""In-process token-bucket rate limiting.

Each caller (an identity string such as an API key fingerprint or "ip:203.0.113.7") gets a bucket that holds up to
`burst` tokens and refills at `per_minute` tokens per minute. A request takes one token; an empty bucket means
"retry in N seconds".

Memory stays bounded: a bucket that has refilled completely carries no information (it is identical to a new one),
so it is dropped. Buckets are kept in least-recently-used order, and since every bucket in one limiter refills at
the same rate, the least recently used ones are always the first to be full; eviction only looks at the front.
If more than `max_buckets` callers are active at once, the least recently used bucket is dropped early (that
caller starts again with a full bucket), so memory never exceeds `max_buckets` entries per limiter.

State lives in this process. Several gateway instances each enforce their own limits; put a rate-limiting proxy
in front if you need one global limit.
"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from . import config

Clock = Callable[[], float]


class RateLimiter:
    """Thread-safe token buckets keyed by caller identity."""

    def __init__(self, per_minute: float, burst: int, max_buckets: int = 10_000, clock: Clock = time.monotonic):
        if per_minute <= 0 or burst < 1 or max_buckets < 1:
            raise ValueError("per_minute must be > 0, burst and max_buckets >= 1")
        self.rate = per_minute / 60.0  # tokens per second
        self.burst = float(burst)
        self.max_buckets = max_buckets
        self.clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()  # identity -> (tokens, updated_at)
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._buckets)

    def _evict(self, now: float) -> None:
        """Drop buckets that have refilled completely (front = least recently used), then enforce the cap."""
        while self._buckets:
            tokens, updated = next(iter(self._buckets.values()))
            if tokens + (now - updated) * self.rate < self.burst:
                break
            self._buckets.popitem(last=False)
        while len(self._buckets) > self.max_buckets:
            self._buckets.popitem(last=False)

    def acquire(self, identity: str) -> float:
        """Take one token. Returns 0.0 when allowed, otherwise the seconds until a token is available (> 0)."""
        with self._lock:
            now = self.clock()
            tokens, updated = self._buckets.pop(identity, (self.burst, now))
            tokens = min(self.burst, tokens + max(0.0, now - updated) * self.rate)
            if tokens >= 1.0:
                tokens -= 1.0
                wait = 0.0
            else:
                wait = (1.0 - tokens) / self.rate
            self._buckets[identity] = (tokens, now)  # re-inserted at the end: most recently used
            self._evict(now)
            return wait


def retry_after(wait: float) -> int:
    """Seconds for a Retry-After header: whole seconds, rounded up, at least 1."""
    return max(1, math.ceil(wait))


# Route classes: which budget a request draws from.
AI, DEFAULT, WEBHOOK = "ai", "default", "webhook"

# (per-minute env, default, burst env, default)
_SETTINGS = {
    AI: ("RATE_LIMIT_PER_MINUTE", 60, "RATE_LIMIT_BURST", 10),
    DEFAULT: ("RATE_LIMIT_DEFAULT_PER_MINUTE", 600, "RATE_LIMIT_DEFAULT_BURST", 100),
    WEBHOOK: ("RATE_LIMIT_WEBHOOK_PER_MINUTE", 1200, "RATE_LIMIT_WEBHOOK_BURST", 200),
}


def _number(name: str, default: float) -> float:
    raw = config.env(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


@dataclass
class RateLimits:
    """One limiter per route class; a class whose limiter is None is not limited."""

    limiters: dict[str, RateLimiter | None]

    @classmethod
    def from_env(cls, clock: Clock = time.monotonic) -> RateLimits:
        """RATE_LIMIT_ENABLED=false turns everything off; a per-minute value of 0 turns off that class."""
        if not config.env_bool("RATE_LIMIT_ENABLED", True):
            return cls({})
        max_buckets = max(1, int(_number("RATE_LIMIT_MAX_BUCKETS", 10_000)))
        limiters: dict[str, RateLimiter | None] = {}
        for name, (rate_env, rate_default, burst_env, burst_default) in _SETTINGS.items():
            rate = _number(rate_env, rate_default)
            burst = max(1, int(_number(burst_env, burst_default)))
            limiters[name] = RateLimiter(rate, burst, max_buckets, clock) if rate > 0 else None
        return cls(limiters)

    def check(self, route_class: str, identity: str) -> float:
        """0.0 = allowed; otherwise seconds to wait."""
        limiter = self.limiters.get(route_class)
        return limiter.acquire(identity) if limiter is not None else 0.0
