"""A fixed number of Ask engine slots that are only freed when the work REALLY finishes."""

from __future__ import annotations

import threading


class SlotPool:
    """Non-blocking slot counter.

    A timed-out Ask request abandons its worker thread, but that thread may still be calling the
    model (and spending). The slot is therefore released by the thread itself, in `finally`, and
    NOT when the request times out: `capacity` bounds the engines that are truly running.
    """

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._used = 0
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            if self._used >= self._capacity:
                return False
            self._used += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._used = max(0, self._used - 1)

    @property
    def in_use(self) -> int:
        with self._lock:
            return self._used
