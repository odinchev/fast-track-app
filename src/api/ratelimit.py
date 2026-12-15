"""In-memory sliding-window rate limiter, keyed by an opaque string. PER PROCESS (single worker)."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    """At most `limit` hits per `window` seconds per key (LLM06 unbounded consumption).

    State is per process and dies on restart, which is acceptable for a single-process demo. The
    The Ask route keys it on the ROLE, so logging out and in again cannot reset the budget (the
    limit is shared by everyone holding that role). Never an e-mail, a person or a question.
    """

    def __init__(
        self, limit: int, window: float = 60.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> int | None:
        """Record a hit. Returns None when allowed, else the seconds until a slot frees up."""
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if len(hits) >= self._limit:
                return max(1, int(hits[0] + self._window - now) + 1)
            hits.append(now)
            if len(self._hits) > 1024:  # drop idle keys so the table cannot grow without bound
                for stale in [
                    k for k, v in self._hits.items() if not v or v[-1] <= now - self._window
                ]:
                    del self._hits[stale]
            return None
