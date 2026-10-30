from fastapi.testclient import TestClient

from jeevora.application.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, clamp, paginate_list
from tests.conftest import PASSWORD

CASE_BODY = {"resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "TEST-LAB"}


def _get(client: TestClient, url: str, user: str) -> dict[str, object]:
    r = client.get(url, auth=(user, PASSWORD))
    assert r.status_code == 200, r.text
    body: dict[str, object] = r.json()
    return body


def _new_case(client: TestClient) -> str:
    r = client.post(
        "/api/v1/cases",
        json={**CASE_BODY, "syntheticPatientId": "SYN-P-1", "externalEventId": "PAGE-1"},
        auth=("integration1", PASSWORD),
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_clamp_bounds_page_and_size() -> None:
    assert clamp(-3, 0) == (0, 1)
    assert clamp(2, 10_000) == (2, MAX_PAGE_SIZE)
    assert clamp(0, 25, max_size=100) == (0, 25)


def test_paginate_list_returns_a_window_and_the_full_total() -> None:
    page = paginate_list(list(range(7)), 1, 3, str)
    assert page.items == ["3", "4", "5"]
    assert (page.page, page.size, page.total) == (1, 3, 7)


def test_every_collection_endpoint_uses_the_page_envelope_and_caps_size(client: TestClient) -> None:
    case_id = _new_case(client)
    collections = [
        ("/api/v1/cases?size=100000", "coordinator1", 100),
        (f"/api/v1/cases/{case_id}/timeline?size=100000", "coordinator1", MAX_PAGE_SIZE),
        (f"/api/v1/cases/{case_id}/audit?size=100000", "auditor1", MAX_PAGE_SIZE),
        ("/api/v1/drafts?size=100000", "coordinator1", MAX_PAGE_SIZE),
        ("/api/v1/users?size=100000", "coordinator1", MAX_PAGE_SIZE),
    ]
    for url, user, cap in collections:
        body = _get(client, url, user)
        assert set(body) == {"items", "page", "size", "total"}, url
        assert body["size"] == cap, url


def test_collection_endpoints_default_to_a_bounded_page(client: TestClient) -> None:
    case_id = _new_case(client)
    timeline = _get(client, f"/api/v1/cases/{case_id}/timeline", "coordinator1")
    assert timeline["size"] == DEFAULT_PAGE_SIZE
    assert timeline["total"] >= 1  # type: ignore[operator]


def test_timeline_pages_are_ordered_and_do_not_overlap(client: TestClient) -> None:
    case_id = _new_case(client)
    full = _get(client, f"/api/v1/cases/{case_id}/timeline?size=50", "coordinator1")
    total = int(full["total"])  # type: ignore[call-overload]
    assert total >= 2
    first = _get(client, f"/api/v1/cases/{case_id}/timeline?page=0&size=1", "coordinator1")
    second = _get(client, f"/api/v1/cases/{case_id}/timeline?page=1&size=1", "coordinator1")
    assert first["total"] == second["total"] == total
    ids = [first["items"][0]["id"], second["items"][0]["id"]]  # type: ignore[index]
    assert ids == [e["id"] for e in full["items"][:2]]  # type: ignore[index, union-attr]


def test_invalid_page_parameters_are_rejected(client: TestClient) -> None:
    r = client.get("/api/v1/drafts?page=-1", auth=("coordinator1", PASSWORD))
    assert r.status_code == 400
    r = client.get("/api/v1/drafts?size=0", auth=("coordinator1", PASSWORD))
    assert r.status_code == 400
