from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jeevora.main import create_app
from jeevora.security.ratelimit import RateLimiter
from tests.conftest import PASSWORD, make_settings
from tests.support.production import production_settings


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_bucket_allows_a_burst_then_refills_at_the_budgeted_rate() -> None:
    clock = FakeClock()
    limiter = RateLimiter({"user": 60}, clock)
    assert all(limiter.check("user", "a").allowed for _ in range(60))
    blocked = limiter.check("user", "a")
    assert not blocked.allowed and blocked.retry_after_seconds >= 1
    clock.now += 1  # 60 per minute is one token per second
    assert limiter.check("user", "a").allowed
    assert not limiter.check("user", "a").allowed
    clock.now += 3600
    assert all(limiter.check("user", "a").allowed for _ in range(60))
    assert not limiter.check("user", "a").allowed  # the bucket never holds more than the budget


def test_budgets_and_identities_are_independent() -> None:
    limiter = RateLimiter({"user": 2, "ai": 1}, FakeClock())
    assert limiter.check("ai", "a").allowed and not limiter.check("ai", "a").allowed
    assert limiter.check("user", "a").allowed and limiter.check("user", "a").allowed
    assert not limiter.check("user", "a").allowed
    assert limiter.check("user", "b").allowed and limiter.check("ai", "b").allowed


def test_idle_buckets_are_forgotten() -> None:
    clock = FakeClock()
    limiter = RateLimiter({"user": 5}, clock)
    for i in range(3000):
        limiter.check("user", f"client-{i}")
    clock.now += 1000
    for _ in range(2100):
        limiter.check("user", "busy")
    assert len(limiter._buckets) < 100


def _client(tmp_path: Path, **overrides: object) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path, rate_limit_enabled=True, **overrides)))


def test_a_user_who_exceeds_the_budget_gets_a_stable_429_and_others_are_unaffected(tmp_path: Path) -> None:
    with _client(tmp_path, rate_limit_user_per_minute=5) as c:
        codes = [c.get("/api/v1/me", auth=("coordinator1", PASSWORD)).status_code for _ in range(7)]
        assert codes == [200] * 5 + [429] * 2
        limited = c.get("/api/v1/me", auth=("coordinator1", PASSWORD))
        assert limited.json()["code"] == "RATE_LIMITED" and "correlationId" in limited.json()
        assert int(limited.headers["Retry-After"]) >= 1
        assert limited.headers["X-Content-Type-Options"] == "nosniff"
        assert c.get("/api/v1/me", auth=("coordinator2", PASSWORD)).status_code == 200
        assert c.get("/health").status_code == 200  # probes are never limited


def test_integrations_have_their_own_larger_budget(tmp_path: Path) -> None:
    with _client(tmp_path, rate_limit_user_per_minute=2, rate_limit_integration_per_minute=6) as c:
        assert [c.get("/api/v1/me", auth=("integration1", PASSWORD)).status_code for _ in range(7)] == [200] * 6 + [429]
        assert [c.get("/api/v1/me", auth=("auditor1", PASSWORD)).status_code for _ in range(3)] == [200, 200, 429]


def test_model_endpoints_have_a_stricter_budget_on_top(tmp_path: Path) -> None:
    with _client(tmp_path, rate_limit_ai_per_minute=2) as c:
        auth = ("integration1", PASSWORD)
        created = c.post(
            "/api/v1/cases",
            auth=auth,
            json={"syntheticPatientId": "SYN-RL-1", "resultCategory": "ACTIONABLE_RESULT_A",
                  "sourceSystem": "RL", "externalEventId": "E-1"},
        )  # fmt: skip
        case_id = created.json()["id"]
        coordinator = ("coordinator1", PASSWORD)
        codes = [c.post(f"/api/v1/cases/{case_id}/ai-summary", auth=coordinator).status_code for _ in range(4)]
        assert codes == [200, 200, 429, 429]
        assert c.get(f"/api/v1/cases/{case_id}", auth=coordinator).status_code == 200


def test_repeated_failed_sign_ins_from_one_address_are_stopped(tmp_path: Path) -> None:
    with _client(tmp_path, rate_limit_auth_failures_per_minute=3) as c:
        wrong = ("coordinator1", "not-the-password")
        assert [c.get("/api/v1/me", auth=wrong).status_code for _ in range(5)] == [401, 401, 401, 429, 429]
        # The correct password is refused too while the address is being braked, which is what stops guessing.
        assert c.get("/api/v1/me", auth=("coordinator1", PASSWORD)).status_code == 429


def test_every_request_from_one_address_is_capped_before_authentication(tmp_path: Path) -> None:
    with _client(tmp_path, rate_limit_anonymous_per_minute=4) as c:
        assert [c.get("/api/v1/me").status_code for _ in range(6)] == [401, 401, 401, 401, 429, 429]


def test_a_slow_request_is_answered_with_504(tmp_path: Path) -> None:
    import asyncio

    app = create_app(make_settings(tmp_path, request_timeout_seconds=0.2))

    @app.get("/slow-for-test")
    async def slow() -> dict[str, str]:
        await asyncio.sleep(2)
        return {}

    with TestClient(app) as c:
        r = c.get("/slow-for-test")
        assert r.status_code == 504 and r.json()["code"] == "REQUEST_TIMEOUT"
        assert c.get("/health").status_code == 200


def test_production_requires_rate_limiting() -> None:
    from jeevora.config import ConfigurationError

    with pytest.raises(ConfigurationError, match="RATE_LIMIT_ENABLED"):
        production_settings(rate_limit_enabled=False).validate_for_environment()
