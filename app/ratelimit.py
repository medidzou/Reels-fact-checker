"""Sliding-window rate limiter kept in memory (one process on Render's free plan)."""

import threading
import time
from typing import Optional


class RateLimiter:
    def __init__(self, limits: list[tuple[int, int]]) -> None:
        """`limits` is a list of (max_requests, window_seconds)."""
        self.limits = [(count, window) for count, window in limits if count > 0]
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> Optional[int]:
        """Record a hit for `key`. Returns None when allowed, else the seconds to wait."""
        if not self.limits:
            return None
        now = time.time()
        longest = max(window for _, window in self.limits)
        with self._lock:
            for stale in [k for k, hits in self._hits.items() if not hits or now - hits[-1] >= longest]:
                del self._hits[stale]
            hits = [t for t in self._hits.get(key, []) if now - t < longest]
            for count, window in self.limits:
                recent = [t for t in hits if now - t < window]
                if len(recent) >= count:
                    return max(1, int(window - (now - min(recent))) + 1)
            hits.append(now)
            self._hits[key] = hits
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
