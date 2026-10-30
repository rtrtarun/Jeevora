from pathlib import Path

from fastapi.testclient import TestClient

from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.main import create_app
from jeevora.runtime import build_runtime
from tests.conftest import PASSWORD, make_settings

AUTH = ("coordinator1", PASSWORD)


def test_versioned_api_is_not_marked_deprecated(client: TestClient) -> None:
    r = client.get("/api/v1/cases", auth=AUTH)
    assert r.status_code == 200
    assert "deprecation" not in r.headers


def test_legacy_alias_still_works_and_is_marked_deprecated(client: TestClient) -> None:
    r = client.get("/api/cases", auth=AUTH)
    assert r.status_code == 200
    assert r.headers["deprecation"] == "true"
    assert r.headers["link"] == '</api/v1/cases>; rel="successor-version"'


def test_legacy_alias_can_be_switched_off(tmp_path: Path) -> None:
    rt = build_runtime(make_settings(tmp_path, legacy_api_alias=False))
    upgrade_schema(rt.engine)
    with TestClient(create_app(runtime=rt)) as c:
        assert c.get("/api/cases", auth=AUTH).status_code == 404
        assert c.get("/api/v1/me", auth=AUTH).status_code == 200


def test_created_case_location_uses_the_versioned_path(client: TestClient) -> None:
    r = client.post(
        "/api/v1/cases",
        json={
            "syntheticPatientId": "SYN-9001",
            "resultCategory": "ACTIONABLE_RESULT_A",
            "sourceSystem": "SYNTHETIC-LAB",
            "externalEventId": "VERSIONING-1",
        },
        auth=("integration1", PASSWORD),
    )
    assert r.status_code == 201
    assert r.headers["location"].startswith("/api/v1/cases/")
