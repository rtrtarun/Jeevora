import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jeevora.application.outreach import case_needs_outreach
from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CASE_OPEN, ApprovalStatus, CaseStatus, ShadowKind, TaskStatus, TaskType
from jeevora.infrastructure.models import CaseRecord, Communication, Organization, TaskItem
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime

log = logging.getLogger(__name__)

R_OVERDUE = "R-OVERDUE"
R_UNASSIGNED = "R-UNASSIGNED"
R_ESCALATION = "R-ESCALATION"
R_OUTREACH = "R-OUTREACH"
_ADVISORY_LOCK_KEY = 7_414_001  # arbitrary, stable key for the single gap-detection lease


@dataclass
class RunSummary:
    evaluated: int = 0
    state_changes: int = 0
    raised: int = 0
    resolved: int = 0
    conflicts: int = 0
    timed_out: bool = False
    suppressed: int = 0  # shadow mode: actions recorded as "would have done" instead of done


class GapDetectionService:
    """Deterministic missing / overdue / stalled / unassigned detection.

    Safe to run repeatedly: exception tasks are keyed by case and rule, so a rule raises at most one open task
    per case and resolves when it clears. Each case is evaluated in its own transaction so one conflict cannot
    block the rest of the run. Scheduled runs take a PostgreSQL advisory lock so replicas do not double-escalate.
    """

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def run_scheduled(self) -> RunSummary | None:
        if self.rt.engine.dialect.name != "postgresql":
            return self.run_once()
        with self.rt.engine.connect() as lease:
            got = lease.execute(text("select pg_try_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}).scalar()
            if not got:
                log.info("Gap detection skipped: another instance holds the lease")
                return None
            try:
                return self.run_once()
            finally:
                lease.execute(text("select pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
                lease.commit()

    def _organisation_ids(self) -> list[uuid.UUID]:
        """Organisations are not tenant data, so listing them needs no cross-organisation read of cases."""
        with self.rt.session_factory() as s:
            return list(
                s.scalars(select(Organization.id).where(Organization.active.is_(True)).order_by(Organization.code))
            )

    def run_once(self) -> RunSummary:
        summary = RunSummary()
        settings = self.rt.settings
        deadline = time.monotonic() + settings.worker_run_timeout_seconds
        for org_id in self._organisation_ids():
            with scope_session(self.rt.session_factory(), org_id) as s:
                case_ids = list(s.scalars(select(CaseRecord.id).where(CaseRecord.closure_status == CASE_OPEN)))
            for case_id in case_ids:
                if time.monotonic() > deadline:
                    summary.timed_out = True
                    log.error(
                        "Gap detection run exceeded its %ss budget; the rest waits for the next run",
                        settings.worker_run_timeout_seconds,
                    )
                    log.info("Gap detection run: %s", summary)
                    return summary
                with scope_session(self.rt.session_factory(), org_id) as s:
                    try:
                        self._limit_statement_time(s)
                        self._evaluate(Services(s, self.rt), s, case_id, summary)
                        s.commit()
                    except Exception as e:
                        s.rollback()
                        summary.conflicts += 1
                        log.info("Skipped case %s this run: %s", case_id, type(e).__name__)
        log.info("Gap detection run: %s", summary)
        return summary

    def _limit_statement_time(self, s: Session) -> None:
        """A case that makes the database stall is abandoned (and retried next run) instead of blocking the worker."""
        ms = self.rt.settings.worker_case_timeout_ms
        if ms and self.rt.engine.dialect.name == "postgresql":
            s.execute(text("select set_config('statement_timeout', :ms, true)"), {"ms": str(ms)})

    def _evaluate(self, svc: Services, s: Session, case_id: uuid.UUID, summary: RunSummary) -> None:
        c = s.get(CaseRecord, case_id)
        if c is None or c.is_closed:
            return
        now = self.rt.clock.now()
        summary.evaluated += 1
        if svc.flags.shadow:
            self._evaluate_shadow(svc, c, summary, now)
            return
        overdue = c.next_action_due_at is not None and c.next_action_due_at < now
        system = Actor.system(c.org_id)

        if overdue and c.status == CaseStatus.ACKNOWLEDGEMENT_PENDING:
            c = svc.workflow.transition(
                c, CaseStatus.OPEN_ACTION_REQUIRED, system, f"Acknowledgement overdue (due {c.next_action_due_at})"
            )
            summary.state_changes += 1
            overdue = False
            for m in s.scalars(
                select(Communication).where(
                    Communication.case_id == c.id, Communication.approval_status == ApprovalStatus.APPROVED
                )
            ):
                m.human_outreach_required = True  # an unacknowledged message needs a person, not another send
        elif overdue and c.status == CaseStatus.REFERRAL_SENT:
            c = svc.workflow.transition(
                c, CaseStatus.REFERRAL_STALLED, system, f"Referral response overdue (due {c.next_action_due_at})"
            )
            summary.state_changes += 1
            overdue = False

        overdue = overdue or (c.next_action_due_at is not None and c.next_action_due_at < now)
        self._reconcile(svc, s, c, R_OVERDUE, overdue, f"Next action overdue: {c.next_action_type}", summary, now)
        no_owner = c.owner_id is None or svc.directory.find(c.owner_id) is None  # a leaver's cases need a new owner
        unassigned = no_owner and c.owner_team_id is None
        reason = (
            "No owner or team assigned" if c.owner_id is None else "Owner is no longer active and no team is assigned"
        )
        self._reconcile(svc, s, c, R_UNASSIGNED, unassigned, reason, summary, now)
        self._reconcile(
            svc,
            s,
            c,
            R_OUTREACH,
            case_needs_outreach(s, c.id),
            "Human outreach to the patient is required",
            summary,
            now,
        )
        self._escalate(svc, s, c, summary, now)

    def _evaluate_shadow(self, svc: Services, c: CaseRecord, summary: RunSummary, now: datetime) -> None:
        """The same checks as an active run, but nothing changes: each rule that would fire is recorded once per case
        and state as a shadow action, which is what the gap report is made of."""
        system = Actor.system(c.org_id)
        due = c.next_action_due_at
        overdue = due is not None and due < now

        def would(kind: ShadowKind, rule: str, text: str, extra: dict[str, object] | None = None) -> None:
            if svc.shadow.record(c.id, kind, text, f"{kind}:{c.id}:{rule}:{c.status}", system, extra):
                summary.suppressed += 1

        if overdue and c.status == CaseStatus.ACKNOWLEDGEMENT_PENDING:
            would(
                ShadowKind.STATE_CHANGE,
                "ack-overdue",
                f"Would have moved the case to OPEN_ACTION_REQUIRED: acknowledgement overdue (due {due})",
            )
        elif overdue and c.status == CaseStatus.REFERRAL_SENT:
            would(
                ShadowKind.STATE_CHANGE,
                "referral-overdue",
                f"Would have moved the case to REFERRAL_STALLED: referral response overdue (due {due})",
            )
        if overdue:
            would(
                ShadowKind.EXCEPTION,
                R_OVERDUE,
                f"Would have raised: next action overdue: {c.next_action_type}",
                {"rule": R_OVERDUE},
            )
        no_owner = c.owner_id is None or svc.directory.find(c.owner_id) is None
        if no_owner and c.owner_team_id is None:
            would(
                ShadowKind.EXCEPTION,
                R_UNASSIGNED,
                "Would have raised: no owner or team assigned",
                {"rule": R_UNASSIGNED},
            )
        if due is not None and overdue:
            overdue_hours = (now - due).total_seconds() / 3600
            for step in svc.workflow.policy_for(c).escalation_ladder(c.status):
                if overdue_hours >= step.after_hours:
                    _, label = svc.ownership.escalation_assignee(c, step)
                    would(
                        ShadowKind.ESCALATION,
                        f"{R_ESCALATION}-{step.level}",
                        f"Would have escalated to {label} (level {step.level}): {c.next_action_type} is overdue",
                        {"level": step.level, "destination": label},
                    )

    def _escalate(self, svc: Services, s: Session, c: CaseRecord, summary: RunSummary, now: datetime) -> None:
        """Walks the stage's escalation ladder. Each rung raises one task for its destination while the action is
        that overdue, and clears itself when the case moves on. Ownership is never changed by escalation."""
        ladder = svc.workflow.policy_for(c).escalation_ladder(c.status)
        overdue_hours = (
            0.0 if c.next_action_due_at is None or c.next_action_due_at >= now
            else (now - c.next_action_due_at).total_seconds() / 3600
        )  # fmt: skip
        reached = 0
        for step in ladder:
            active = c.next_action_due_at is not None and overdue_hours >= step.after_hours and overdue_hours > 0
            assignee, label = svc.ownership.escalation_assignee(c, step)
            description = f"Escalation level {step.level} to {label}: {c.next_action_type} is overdue"
            self._reconcile(
                svc, s, c, f"{R_ESCALATION}-{step.level}", active, description, summary, now,
                assignee=assignee, extra={"level": step.level, "destination": label, "assignee": assignee},
            )  # fmt: skip
            if active:
                reached = step.level
        if reached != c.escalation_level:
            c.escalation_level = reached

    def _reconcile(
        self,
        svc: Services,
        s: Session,
        c: CaseRecord,
        rule: str,
        condition: bool,
        description: str,
        summary: RunSummary,
        now: datetime,
        assignee: str | None = None,
        extra: dict[str, object] | None = None,
    ) -> None:
        key = f"{c.id}:{rule}"
        open_task = s.scalar(select(TaskItem).where(TaskItem.open_key == key))
        system = Actor.system(c.org_id)
        if condition and open_task is None:
            s.add(
                TaskItem(
                    id=uuid.uuid4(), case_id=c.id, task_type=TaskType.EXCEPTION, rule_id=rule, description=description,
                    assigned_owner_id=assignee or c.owner_id, due_at=now, status=TaskStatus.OPEN, created_at=now,
                    open_key=key,
                )
            )  # fmt: skip
            details = {"rule": rule, "reason": description, **(extra or {})}
            svc.workflow.record_event(c.id, "EXCEPTION_RAISED", system, "gap-detection", details)
            if extra and "level" in extra:
                svc.workflow.record_event(c.id, "ESCALATED", system, "gap-detection", details)
            svc.audit.record(c.id, system, "EXCEPTION_RAISED", None, details, description)
            summary.raised += 1
        elif not condition and open_task is not None:
            open_task.status = TaskStatus.DONE
            open_task.completed_at = now
            open_task.completion_evidence_reference = "condition cleared"
            open_task.open_key = None
            details = {"rule": rule}
            svc.workflow.record_event(c.id, "EXCEPTION_RESOLVED", system, "gap-detection", details)
            svc.audit.record(c.id, system, "EXCEPTION_RESOLVED", None, details, None)
            summary.resolved += 1
