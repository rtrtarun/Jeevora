import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from jeevora.domain.enums import CaseStatus
from jeevora.domain.tenancy import PATHWAY_A_V1_ID
from jeevora.infrastructure.models import (
    EvidenceRule,
    WorkflowDefinition,
    WorkflowStage,
    WorkflowTransition,
)
from jeevora.runtime import Runtime
from tests.conftest import PASSWORD
from tests.support.policies import SEEDS, policy_from_seed


def _definition_id(rt: Runtime, version: int) -> object:
    with rt.session_factory() as s:
        row = s.scalars(select(WorkflowDefinition).where(WorkflowDefinition.version == version)).one()
        return row.id


@pytest.mark.parametrize("version", [1, 2])
def test_stored_rows_equal_the_frozen_seed(rt: Runtime, version: int) -> None:
    seed = SEEDS[version]
    definition_id = _definition_id(rt, version)
    with rt.session_factory() as s:
        stages = {
            (x.status, x.owner_role, x.next_action_type, x.sla_hours, x.auto_next, x.auto_reason, x.terminal)
            for x in s.scalars(select(WorkflowStage).where(WorkflowStage.definition_id == definition_id))
        }
        edges = {
            (x.from_status, x.to_status)
            for x in s.scalars(select(WorkflowTransition).where(WorkflowTransition.definition_id == definition_id))
        }
        evidence = {
            (x.pathway, x.evidence_type)
            for x in s.scalars(select(EvidenceRule).where(EvidenceRule.definition_id == definition_id))
        }
    assert stages == set(seed.STAGES)
    assert edges == set(seed.TRANSITIONS)
    assert evidence == set(seed.EVIDENCE)


@pytest.mark.parametrize("version", [1, 2])
def test_policy_loaded_from_the_database_equals_the_snapshot_policy(rt: Runtime, version: int) -> None:
    loaded = rt.policies.by_id(_definition_id(rt, version))  # type: ignore[arg-type]
    expected = policy_from_seed(version)
    assert loaded.version == expected.version
    for status in CaseStatus:
        assert loaded.has_state(status) == expected.has_state(status)
        assert loaded.successors(status) == expected.successors(status)
        assert loaded.owner_role(status) == expected.owner_role(status)
        assert loaded.next_action_type(status) == expected.next_action_type(status)
        assert loaded.auto_next(status) == expected.auto_next(status)
        assert loaded.sla(status) == expected.sla(status)


def test_new_cases_start_under_the_highest_published_version_and_v1_is_retired(rt: Runtime) -> None:
    assert rt.policy.definition_version == 2
    with rt.session_factory() as s:
        statuses = {d.version: d.status for d in s.scalars(select(WorkflowDefinition))}
    assert statuses == {1: "RETIRED", 2: "PUBLISHED"}
    assert rt.policies.by_id(PATHWAY_A_V1_ID).definition_version == 1  # existing cases keep their pinned rules


def test_workflow_definitions_are_listed_read_only(client: TestClient) -> None:
    auth = ("coordinator1", PASSWORD)
    listed = client.get("/api/v1/workflows", auth=auth).json()
    assert [(w["version"], w["status"], w["current"]) for w in listed] == [
        (2, "PUBLISHED", True),
        (1, "RETIRED", False),
    ]
    detail = client.get(f"/api/v1/workflows/{listed[0]['id']}", auth=auth).json()
    assert detail["summary"]["stages"] == len(detail["stages"]) == 27
    assert "CARE_DECISION_DOCUMENTED" in detail["closureEvidence"]["REFERRAL"]
    assert {r["level"] for r in detail["escalationLadder"]} == {1, 2}
    assert client.get("/api/v1/workflows", auth=("integration1", PASSWORD)).status_code == 403
    assert client.post("/api/v1/workflows", json={}, auth=auth).status_code in (404, 405)
