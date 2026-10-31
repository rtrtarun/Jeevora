import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.audit import AuditService
from jeevora.application.features import FeatureFlags
from jeevora.application.ownership import OwnershipService
from jeevora.application.shadow import ShadowService
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CASE_CLOSED, CASE_OPEN, CaseStatus, ShadowKind
from jeevora.domain.errors import ApiError
from jeevora.infrastructure.models import CaseEvent, CaseRecord, SlaRule
from jeevora.observability.correlation import current_correlation_id
from jeevora.observability.metrics import instruments
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory
from jeevora.workflows.policy import WorkflowPolicy


class WorkflowService:
    """The only place case state changes.

    Enforces the transition graph, recomputes the next action and due date, assigns an owner by role, and
    writes an event and an audit record in the same transaction.
    """

    def __init__(
        self, session: Session, rt: Runtime, audit: AuditService, directory: UserDirectory, ownership: OwnershipService
    ) -> None:
        self.session = session
        self.rt = rt
        self.audit = audit
        self.directory = directory
        self.ownership = ownership

    def policy_for(self, c: CaseRecord) -> WorkflowPolicy:
        """The rules of the definition version the case started under."""
        return self.rt.policies.by_id(c.workflow_definition_id)

    def _org_sla_hours(self, c: CaseRecord, policy: WorkflowPolicy, status: CaseStatus) -> int | None:
        return self.session.scalar(
            select(SlaRule.hours).where(SlaRule.definition_id == policy.definition_id, SlaRule.status == status.value)
        )

    def transition(self, c: CaseRecord, to: CaseStatus, actor: Actor, reason: str | None) -> CaseRecord:
        policy = self.policy_for(c)
        frm = c.status
        if not policy.allowed(frm, to):
            raise ApiError.rule("ILLEGAL_TRANSITION", f"Transition {frm} -> {to} is not allowed")
        before = self.snapshot(c)
        now = self.rt.clock.now()
        entered = c.updated_at  # when the case reached the state it is leaving

        if to == CaseStatus.OPEN_ACTION_REQUIRED:
            c.previous_status = frm
            c.exception_reason = reason
        elif frm == CaseStatus.OPEN_ACTION_REQUIRED:
            c.exception_reason = None
        c.status = to
        c.escalation_level = 0
        c.next_action_type = policy.next_action_type(to)
        sla = policy.sla(to, self._org_sla_hours(c, policy, to))
        c.next_action_due_at = None if sla is None else now + sla
        if to == CaseStatus.CLOSED:
            c.closure_status = CASE_CLOSED
            c.next_action_type = None
            c.next_action_due_at = None
        self._assign_owner_for_role(c, to)
        c.updated_at = now
        self.session.flush()

        details: dict[str, Any] = {"from": frm, "to": to}
        if reason is not None:
            details["reason"] = reason
        self.record_event(c.id, "STATE_CHANGED", actor, "workflow", details)
        self.audit.record(c.id, actor, "STATE_CHANGED", before, self.snapshot(c), reason)
        if entered is not None:
            instruments().transition_seconds.record(
                max((now - entered).total_seconds(), 0.0), {"from": str(frm), "to": str(to)}
            )

        nxt = policy.auto_next(to)
        return c if nxt is None else self.transition(c, nxt, Actor.system(c.org_id), policy.auto_reason(to))

    def reopen(self, c: CaseRecord, actor: Actor, reason: str) -> CaseRecord:
        """Returns a closed case to the exception queue. A deliberate exception to the transition graph (closed is
        terminal there): reopening is an authorised, audited decision with a reason, never a workflow step."""
        policy = self.policy_for(c)
        now = self.rt.clock.now()
        before = self.snapshot(c)
        c.previous_status = c.status
        c.status = CaseStatus.OPEN_ACTION_REQUIRED
        c.closure_status = CASE_OPEN
        c.closure_outcome = None
        c.exception_reason = f"Case reopened: {reason}"
        c.escalation_level = 0
        c.next_action_type = policy.next_action_type(c.status)
        sla = policy.sla(c.status, self._org_sla_hours(c, policy, c.status))
        c.next_action_due_at = None if sla is None else now + sla
        self._assign_owner_for_role(c, c.status)
        c.updated_at = now
        self.session.flush()
        details: dict[str, Any] = {"from": CaseStatus.CLOSED, "to": c.status, "reason": c.exception_reason}
        self.record_event(c.id, "STATE_CHANGED", actor, "workflow", details)
        self.audit.record(c.id, actor, "STATE_CHANGED", before, self.snapshot(c), reason)
        return c

    def record_event(
        self, case_id: uuid.UUID, event_type: str, actor: Actor, source: str, details: Mapping[str, Any]
    ) -> CaseEvent:
        event = CaseEvent(
            id=uuid.uuid4(),
            case_id=case_id,
            event_type=event_type,
            event_timestamp=self.rt.clock.now(),
            actor_id=actor.id,
            source=source,
            structured_details=dict(details),
            correlation_id=current_correlation_id(),
        )
        self.session.add(event)
        return event

    @staticmethod
    def snapshot(c: CaseRecord) -> dict[str, Any]:
        return {
            "status": c.status,
            "ownerId": c.owner_id,
            "nextActionType": c.next_action_type,
            "nextActionDueAt": c.next_action_due_at,
            "pathway": c.pathway,
            "closureStatus": c.closure_status,
        }

    def _assign_owner_for_role(self, c: CaseRecord, to: CaseStatus) -> None:
        """Deterministic role-based assignment of a person and the responsible team.

        If the status is owned by a role the current owner does not hold, hand the case to the least-loaded user of
        that role, preferring members of the role's team (ties broken by username). When nobody can take it the case
        stays with the team, so it is in a team queue rather than unowned. Every change is written to the
        ownership history.
        """
        role = self.policy_for(c).owner_role(to)
        if role is None:
            return
        previous_owner, previous_team = c.owner_id, c.owner_team_id
        team = self.ownership.team_for_role(role)
        new_owner = c.owner_id
        if c.owner_id is None or not self.directory.has_role(c.owner_id, role):
            candidates = self.directory.with_role(role)
            members = self.ownership.member_usernames(team.id) if team is not None else set()
            pool = [u for u in candidates if u.username in members] or candidates
            new_owner = (
                min(pool, key=lambda u: (self.ownership.open_load(u.username), u.username)).username if pool else None
            )
        new_team = team.id if team is not None else c.owner_team_id
        if FeatureFlags(self.session, self.rt).shadow:
            if (new_owner, new_team) != (previous_owner, previous_team) and c.id is not None:
                ShadowService(self.session, self.rt).record(
                    c.id, ShadowKind.ASSIGN_OWNER,
                    f"Would have assigned {new_owner or 'the team queue'} for stage {to} (role {role})",
                    f"assign:{c.id}:{to}", Actor.system(c.org_id),
                    {"from": previous_owner, "to": new_owner, "teamId": new_team, "stage": to},
                )  # fmt: skip
            return
        c.owner_id = new_owner
        c.owner_team_id = new_team
        if (c.owner_id, c.owner_team_id) != (previous_owner, previous_team) and c.id is not None:
            basis = {"from": previous_owner, "to": c.owner_id, "basis": f"role:{role}"}
            self.record_event(c.id, "OWNER_ASSIGNED", Actor.system(c.org_id), "workflow", basis)
            self.ownership.record(
                c, previous_owner, previous_team, "ROLE_RULE", Actor.system(c.org_id), f"Stage needs a {role}"
            )
