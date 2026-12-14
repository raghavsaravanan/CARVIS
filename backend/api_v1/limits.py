"""Request limits, in process (M2 B5b). One API instance is assumed (D-7); a restart starts empty."""
from __future__ import annotations

import time
from collections import deque
from typing import Any

WINDOW_SECONDS = 60.0
MAX_USERS = 10_000


class PerMinute:
    """At most ``limit`` admitted requests per user in any 60 seconds. A refused request does not count."""

    window = WINDOW_SECONDS

    def __init__(self, limit: int, clock=time.monotonic) -> None:
        self.limit, self.clock = limit, clock
        self._times: dict[Any, deque[float]] = {}

    def admit(self, user: Any) -> bool:
        now = self.clock()
        times = self._times.setdefault(user, deque())
        while times and now - times[0] >= self.window:
            times.popleft()
        if len(times) >= self.limit:
            return False
        times.append(now)
        if len(self._times) > MAX_USERS:  # bound memory: forget users who were idle for the window
            for key in [k for k, v in self._times.items() if not v or now - v[-1] >= self.window]:
                del self._times[key]
        return True


class PerSecond(PerMinute):
    """The same for any one second."""

    window = 1.0
