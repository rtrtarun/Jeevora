"""In-process request budgets (plan item P1.5).

Token buckets, one per (budget, identity): a budget of N per minute allows a burst of N and then N/60 per second.
Budgets are separate, so a busy integration feed cannot starve people and an AI loop cannot starve everything else:

* `user`        signed-in people, per user
* `integration` the INTEGRATION role (result feeds, referral systems), per identity
* `ai`          endpoints that call the model gateway, per user, on top of `user`
* `anonymous`   every request, per client address, before authentication
* `auth_fail`   failed sign-ins, per client address (brute-force brake)

The state is per process. With several replicas the effective limit is the budget times the replica count; the
gateway or WAF in `infra/gateway/` enforces the global limit. Limits never depend on the case or patient content.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

_IDLE_SECONDS = 300.0
_SWEEP_EVERY = 2048


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after_seconds: int = 0


class RateLimiter:
    def __init__(self, budgets_per_minute: dict[str, int], clock: Callable[[], float] = time.monotonic) -> None:
        self._budgets = dict(budgets_per_minute)
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._calls = 0

    def check(self, budget: str, key: str, cost: float = 1.0) -> Decision:
        """Spends `cost` tokens from the bucket of `key`; when it is empty says how long until it has them."""
        per_minute = self._budgets[budget]
        rate = per_minute / 60.0
        now = self._clock()
        with self._lock:
            self._calls += 1
            if self._calls % _SWEEP_EVERY == 0:
                self._sweep(now)
            tokens, last = self._buckets.get((budget, key), (float(per_minute), now))
            tokens = min(float(per_minute), tokens + (now - last) * rate)
            if tokens >= cost:
                self._buckets[(budget, key)] = (tokens - cost, now)
                return Decision(True)
            self._buckets[(budget, key)] = (tokens, now)
            return Decision(False, max(1, int((cost - tokens) / rate) + 1))

    def peek(self, budget: str, key: str) -> Decision:
        """Whether a token is available, without spending one."""
        per_minute = self._budgets[budget]
        rate = per_minute / 60.0
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get((budget, key), (float(per_minute), now))
            tokens = min(float(per_minute), tokens + (now - last) * rate)
        if tokens >= 1.0:
            return Decision(True)
        return Decision(False, max(1, int((1.0 - tokens) / rate) + 1))

    def _sweep(self, now: float) -> None:
        """Forgets buckets that have been idle long enough to be full again, so memory stays bounded."""
        stale = [k for k, (_, last) in self._buckets.items() if now - last > _IDLE_SECONDS]
        for k in stale:
            del self._buckets[k]
