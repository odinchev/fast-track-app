"""A fixed number of Ask engine slots that are only freed when the work REALLY finishes.

Per process: the pool (like the rate limiters) is in memory, so the supported deployment is ONE
worker process.
"""

from __future__ import annotations

import threading


class SlotTicket:
    """One acquired slot. Releasing is idempotent; `begin()` marks that the worker thread runs.

    The route releases the ticket if the thread never started (the request was cancelled before
    anyio ran the job); the thread releases it when the engine really ends. Whoever comes second
    finds it released, so a double release is a no-op and a slot can neither leak nor be freed
    while its engine still runs.
    """

    def __init__(self, pool: SlotPool) -> None:
        self._pool = pool
        self._lock = threading.Lock()
        self._started = False
        self._released = False

    def begin(self) -> bool:
        """Called first thing in the worker thread. False: the route already gave the slot up."""
        with self._lock:
            if self._released:
                return False
            self._started = True
            return True

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._pool._free()

    def release_if_unstarted(self) -> None:
        with self._lock:
            if self._started or self._released:
                return
            self._released = True
        self._pool._free()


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

    def try_acquire(self) -> SlotTicket | None:
        with self._lock:
            if self._used >= self._capacity:
                return None
            self._used += 1
        return SlotTicket(self)

    def _free(self) -> None:
        with self._lock:
            self._used = max(0, self._used - 1)

    @property
    def in_use(self) -> int:
        with self._lock:
            return self._used
