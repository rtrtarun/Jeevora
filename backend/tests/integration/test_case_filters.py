from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jeevora.runtime import Runtime
from tests.support.api import Api

COORD, ADMIN = "coordinator1", "admin1"


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client)


def _ids(api: Api, query: str, user: str = COORD) -> set[str]:
    page = api.get(f"/api/v1/cases?{query}", user)
    return {c["syntheticPatientId"] for c in page["items"]}


def test_free_text_matches_patient_category_and_source_and_treats_wildcards_literally(api: Api) -> None:
    api.new_case("SYN-F-100", "E-F-100")
    api.new_case("SYN-F-200", "E-F-200")
    assert _ids(api, "q=f-100") == {"SYN-F-100"}
    assert _ids(api, "q=actionable_result") == {"SYN-F-100", "SYN-F-200"}
    assert _ids(api, "q=test-lab") == {"SYN-F-100", "SYN-F-200"}
    assert _ids(api, "q=%25") == set()  # a literal % is not a wildcard
    assert _ids(api, "q=nothing-like-this") == set()


def test_team_and_date_range_filters(api: Api) -> None:
    a = api.new_case("SYN-F-300", "E-F-300")
    api.new_case("SYN-F-301", "E-F-301")
    api.post("/api/v1/teams", ADMIN, {"code": "north", "name": "North team"}, 201)
    api.post(f"/api/v1/cases/{a}/assign", ADMIN, {"teamCode": "north", "expectedVersion": api.version(a)})
    assert _ids(api, "team=north") == {"SYN-F-300"}
    assert _ids(api, "team=missing") == set()
    assert _ids(api, "receivedFrom=2999-01-01T00:00:00Z") == set()
    assert _ids(api, "receivedTo=2000-01-01T00:00:00Z") == set()
    assert _ids(api, "receivedFrom=2000-01-01T00:00:00Z&receivedTo=2999-01-01T00:00:00Z") == {"SYN-F-300", "SYN-F-301"}


def test_human_review_queue_lists_cases_with_a_draft_waiting(api: Api) -> None:
    waiting = api.new_case("SYN-F-400", "E-F-400")
    api.new_case("SYN-F-401", "E-F-401")
    draft = api.post(f"/api/v1/cases/{waiting}/draft-communication", COORD, None, 201)
    assert _ids(api, "queue=HUMAN_REVIEW") == {"SYN-F-400"}
    api.post(f"/api/v1/drafts/{draft['id']}/reject", COORD, {"reason": "not needed"})
    assert _ids(api, "queue=HUMAN_REVIEW") == set()


def test_due_soon_and_outreach_and_failed_delivery_queues(api: Api, rt: Runtime) -> None:
    api.new_case("SYN-F-500", "E-F-500")
    assert _ids(api, "queue=DUE_SOON") == {"SYN-F-500"}
    rt.clock.set_offset(timedelta(days=3))
    assert _ids(api, "queue=DUE_SOON") == set()  # overdue is its own queue
    assert _ids(api, "queue=OVERDUE") == {"SYN-F-500"}
    rt.clock.reset()

    cid = api.new_case("SYN-F-501", "E-F-501")
    draft = api.post(f"/api/v1/cases/{cid}/draft-communication", COORD, None, 201)
    api.post(f"/api/v1/drafts/{draft['id']}/approve", COORD, {"simulatedDelivery": "FAILED"})
    assert _ids(api, "queue=OUTREACH") == {"SYN-F-501"}


def test_priority_sort_and_invalid_inputs(api: Api) -> None:
    api.new_case("SYN-F-600", "E-F-600")
    page: dict[str, Any] = api.get("/api/v1/cases?sort=priority", COORD)
    assert page["total"] == 1
    api.get("/api/v1/cases?sort=random", COORD, 400)
    api.get("/api/v1/cases?queue=NOPE", COORD, 400)
    api.get("/api/v1/cases?q=" + "x" * 61, COORD, 400)
    api.get("/api/v1/cases?queue=ESCALATED", COORD)
    api.get("/api/v1/cases?queue=BLOCKED_FROM_CLOSURE", COORD)
    api.get("/api/v1/cases?queue=INTEGRATION_FAILURE", COORD)
    api.get("/api/v1/cases?queue=APPOINTMENT_MISSED", COORD)
