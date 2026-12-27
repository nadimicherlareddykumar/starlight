"""Rolling timestamp-based PERCLOS (% of valid observed time eyes are closed)."""

from collections import deque
import time


class PerclosTracker:
    """Computes standard rolling PERCLOS over `window_seconds`.

    Missing/uncalibrated observations are excluded from the valid denominator.
    """

    def __init__(
        self,
        window_seconds: float = 60.0,
        min_valid_seconds: float = 10.0,
        max_gap_seconds: float = 0.5,
    ):
        self.window_seconds = float(window_seconds)
        self.min_valid_seconds = float(min_valid_seconds)
        self.max_gap_seconds = float(max_gap_seconds)
        self._intervals: deque[tuple[float, float, bool]] = deque()
        self._last_time: float | None = None
        self._last_closed: bool | None = None
        self.value: float | None = None
        self.valid: bool = False

    def update(self, closed: bool | None, timestamp: float | None = None) -> tuple[float | None, bool]:
        now = time.monotonic() if timestamp is None else float(timestamp)
        if self._last_time is not None and self._last_closed is not None and closed is not None:
            dt = now - self._last_time
            if 0.0 < dt <= self.max_gap_seconds:
                self._intervals.append((self._last_time, now, bool(closed and self._last_closed)))
        self._last_time = now
        self._last_closed = closed

        cutoff = now - self.window_seconds
        while self._intervals and self._intervals[0][1] <= cutoff:
            self._intervals.popleft()

        valid_dur = 0.0
        closed_dur = 0.0
        for start, end, is_closed in self._intervals:
            d = max(0.0, end - max(start, cutoff))
            valid_dur += d
            if is_closed:
                closed_dur += d

        self.valid = valid_dur >= self.min_valid_seconds
        self.value = round(100.0 * closed_dur / valid_dur, 1) if self.valid else None
        return self.value, self.valid

    def reset(self):
        self._intervals.clear()
        self._last_time = None
        self._last_closed = None
        self.value = None
        self.valid = False
