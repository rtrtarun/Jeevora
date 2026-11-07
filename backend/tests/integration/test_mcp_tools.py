import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.application.tools import CaseIdArgs, Tool, ToolRegistry
from jeevora.domain.permissions import Permission
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AuditEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from tests.conftest import PASSWORD
from tests.support.api import Api

URL = "/api/v1/mcp"


def _rpc(
    client: TestClient, user: str | None, method: str, params: dict[str, Any] | None = None, rid: int | None = 1
) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        body["id"] = rid
    if params is not None:
        body["params"] = params
    return client.post(URL, json=body, auth=(user, PASSWORD) if user else None)


def _call(client: TestClient, user: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = _rpc(client, user, "tools/call", {"name": name, "arguments": arguments})
    assert reply.status_code == 200, reply.text
    return reply.json()["result"]  # type: ignore[no-any-return]


@pytest.fixture
def enabled(rt: Runtime) -> Runtime:
    object.__setattr__(rt.settings, "mcp_enabled", True)
    return rt


def test_endpoint_is_off_by_default_and_needs_authentication(client: TestClient) -> None:
    assert _rpc(client, "coordinator1", "tools/list").status_code == 404
    assert _rpc(client, None, "tools/list").status_code == 401


def test_initialize_list_and_notifications(enabled: Runtime, client: TestClient) -> None:
    init = _rpc(client, "coordinator1", "initialize").json()["result"]
    assert init["serverInfo"]["name"] == "jeevora" and "tools" in init["capabilities"]
    assert _rpc(client, "coordinator1", "notifications/initialized", rid=None).status_code == 202
    names = {t["name"] for t in _rpc(client, "coordinator1", "tools/list").json()["result"]["tools"]}
    assert names == {"list_cases", "get_case", "check_closure"}
    assert _rpc(client, "coordinator1", "nope").json()["error"]["code"] == -32601
    assert client.post(URL, content=b"{", auth=("coordinator1", PASSWORD)).json()["error"]["code"] == -32700


def test_tools_are_listed_only_when_the_caller_may_use_them(enabled: Runtime, client: TestClient) -> None:
    def names(user: str) -> set[str]:
        return {t["name"] for t in _rpc(client, user, "tools/list").json()["result"]["tools"]}

    assert "check_closure" in names("clinician1")
    assert "list_cases" in names("auditor1")
    assert "check_closure" not in names("auditor1")


def test_calls_run_as_the_caller_and_are_audited(enabled: Runtime, client: TestClient) -> None:
    api = Api(client)
    cid = api.new_case("SYN-M-100", "E-M-100")
    listed = json.loads(
        _call(client, "coordinator1", "list_cases", {"queue": "OPEN", "limit": 5})["content"][0]["text"]
    )
    assert [c["syntheticPatientId"] for c in listed["items"]] == ["SYN-M-100"]
    case = json.loads(_call(client, "coordinator1", "get_case", {"caseId": cid})["content"][0]["text"])
    assert case["status"] == "NOTIFICATION_PENDING"
    with scope_session(enabled.session_factory(), DEFAULT_ORG_ID) as s:
        actions = [a.action for a in s.scalars(select(AuditEvent)) if a.action.startswith("TOOL_")]
    assert actions.count("TOOL_CALLED") == 2


def test_bad_arguments_and_denied_calls_are_errors_not_actions(enabled: Runtime, client: TestClient) -> None:
    api = Api(client)
    cid = api.new_case("SYN-M-200", "E-M-200")
    assert _call(client, "coordinator1", "get_case", {"caseId": "x"})["isError"] is True
    assert _call(client, "coordinator1", "get_case", {"caseId": cid, "extra": 1})["isError"] is True
    assert _call(client, "coordinator1", "no_such_tool", {})["isError"] is True
    denied = _call(client, "auditor1", "check_closure", {"caseId": cid})
    assert denied["isError"] is True and "FORBIDDEN" in denied["content"][0]["text"]
    with scope_session(enabled.session_factory(), DEFAULT_ORG_ID) as s:
        assert any(a.action == "TOOL_DENIED" for a in s.scalars(select(AuditEvent)))
    assert api.status(cid) == "NOTIFICATION_PENDING"


def test_a_tool_that_changes_state_cannot_be_registered() -> None:
    registry = ToolRegistry()
    with pytest.raises(ValueError, match="read-only"):
        registry.register(
            Tool("close_case", "x", Permission.CLOSE_CASE, CaseIdArgs, lambda s, a, x: None, read_only=False)
        )
    registry.register(Tool("get_thing", "x", Permission.READ_CASES, CaseIdArgs, lambda s, a, x: {}))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(Tool("get_thing", "x", Permission.READ_CASES, CaseIdArgs, lambda s, a, x: {}))
    with pytest.raises(ValueError, match="invalid"):
        registry.register(Tool("Bad Name", "x", Permission.READ_CASES, CaseIdArgs, lambda s, a, x: {}))
