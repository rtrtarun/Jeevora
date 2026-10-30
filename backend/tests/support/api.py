from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import PASSWORD

Json = dict[str, Any]


class Api:
    def __init__(self, client: TestClient) -> None:
        self.c = client

    def call(self, method: str, url: str, user: str | None, body: Any = None, expect: int = 200) -> Any:
        auth = (user, PASSWORD) if user else None
        r = self.c.request(method, url, auth=auth, json=body)
        assert r.status_code == expect, f"{method} {url} as {user}: {r.status_code} {r.text}"
        return r.json() if r.content else None

    def post(self, url: str, user: str | None, body: Any = None, expect: int = 200) -> Any:
        return self.call("POST", url, user, body, expect)

    def get(self, url: str, user: str | None, expect: int = 200) -> Any:
        return self.call("GET", url, user, None, expect)

    def case(self, case_id: str) -> Json:
        return self.get(f"/api/v1/cases/{case_id}", "coordinator1")["caseView"]  # type: ignore[no-any-return]

    def status(self, case_id: str) -> str:
        return str(self.case(case_id)["status"])

    def version(self, case_id: str) -> int:
        return int(self.case(case_id)["version"])

    def new_case(self, patient: str, event_id: str) -> str:
        created = self.post(
            "/api/v1/cases", "integration1",
            {"syntheticPatientId": patient, "resultCategory": "ACTIONABLE_RESULT_A",
             "sourceSystem": "TEST-LAB", "externalEventId": event_id},
            201,
        )  # fmt: skip
        return str(created["id"])

    def act(self, case_id: str, user: str, extra: Json, expect: int = 200) -> None:
        self.post(f"/api/v1/cases/{case_id}/actions", user, {**extra, "expectedVersion": self.version(case_id)}, expect)
