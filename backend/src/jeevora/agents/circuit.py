import threading
import time
from collections.abc import Callable


class CircuitOpenError(RuntimeError):
    """The provider failed repeatedly; calls are refused until the reset period passes."""


class CircuitBreaker:
    """Opens after `threshold` consecutive failures, then lets one trial call through after `reset_seconds`."""

    def __init__(self, threshold: int, reset_seconds: float, now: Callable[[], float] = time.monotonic) -> None:
        self._threshold = threshold
        self._reset = reset_seconds
        self._now = now
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._opened_at is not None

    def before_call(self) -> None:
        with self._lock:
            if self._opened_at is None:
                return
            if self._now() - self._opened_at < self._reset or self._trial_in_flight:
                raise CircuitOpenError("AI provider circuit is open")
            self._trial_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._trial_in_flight = False

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            self._trial_in_flight = False
            if self._opened_at is not None or self._failures >= self._threshold:
                self._opened_at = self._now()
