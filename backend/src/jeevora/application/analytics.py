import statistics
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.queries import EXCEPTION_STATUSES
from jeevora.application.views import AnalyticsSummary, ReferralStats
from jeevora.domain.enums import (
    AcceptanceStatus,
    AppointmentStatus,
    CaseStatus,
    OutcomeStatus,
)
from jeevora.infrastructure.models import AuditEvent, CaseEvent, CaseRecord, Referral
from jeevora.runtime import Runtime

_MILESTONES: dict[str, CaseStatus] = {
    "notificationSent": CaseStatus.NOTIFICATION_SENT,
    "acknowledged": CaseStatus.ACKNOWLEDGED,
    "clinicalDecision": CaseStatus.ACTION_DEFINED,
    "referralAccepted": CaseStatus.REFERRAL_ACCEPTED,
    "closed": CaseStatus.CLOSED,
}


class AnalyticsService:
    """Operational metrics computed from recorded cases and events. All figures here are synthetic."""

    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    def summary(self) -> AnalyticsSummary:
        now = self.rt.clock.now()
        cases = list(self.session.scalars(select(CaseRecord)))
        open_cases = [c for c in cases if not c.is_closed]
        by_status = {s.value: 0 for s in CaseStatus}
        for c in cases:
            by_status[c.status.value] += 1

        refs = list(self.session.scalars(select(Referral)))
        sent = len(refs)
        accepted = sum(1 for r in refs if r.acceptance_status == AcceptanceStatus.ACCEPTED)
        stats = ReferralStats(
            sent=sent,
            accepted=accepted,
            rejected=sum(1 for r in refs if r.acceptance_status == AcceptanceStatus.REJECTED),
            appointments_attended=sum(1 for r in refs if r.appointment_status == AppointmentStatus.ATTENDED),
            outcomes_received=sum(1 for r in refs if r.outcome_status == OutcomeStatus.RECEIVED),
            acceptance_rate=None if sent == 0 else round(1000 * accepted / sent) / 10,
        )
        blocked = self.session.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "CLOSURE_BLOCKED")
        )
        return AnalyticsSummary(
            synthetic=True,
            note="Synthetic data only; illustrative, not evidence of clinical outcomes.",
            total_cases=len(cases),
            open_cases=len(open_cases),
            closed_cases=len(cases) - len(open_cases),
            closed_with_override=sum(1 for c in cases if c.closure_outcome == "CLOSED_WITH_OVERRIDE"),
            overdue=sum(1 for c in open_cases if c.next_action_due_at is not None and c.next_action_due_at < now),
            unassigned=sum(1 for c in open_cases if c.owner_id is None and c.owner_team_id is None),
            exceptions=sum(1 for c in open_cases if c.status in EXCEPTION_STATUSES),
            by_status=by_status,
            referrals=stats,
            closure_blocked_attempts=blocked or 0,
            median_hours_from_result=self._medians(),
        )

    def _medians(self) -> dict[str, float]:
        created: dict[uuid.UUID, datetime] = {}
        for e in self.session.scalars(select(CaseEvent).where(CaseEvent.event_type == "CASE_CREATED")):
            created.setdefault(e.case_id, e.event_timestamp)
        first_reached: dict[uuid.UUID, dict[str, datetime]] = {}
        for e in self.session.scalars(select(CaseEvent).where(CaseEvent.event_type == "STATE_CHANGED")):
            to = str((e.structured_details or {}).get("to"))
            reached = first_reached.setdefault(e.case_id, {})
            if to not in reached or e.event_timestamp < reached[to]:
                reached[to] = e.event_timestamp
        out: dict[str, float] = {}
        for label, status in _MILESTONES.items():
            samples = sorted(
                int((at - start).total_seconds() // 60) / 60.0
                for case_id, reached in first_reached.items()
                if (start := created.get(case_id)) is not None and (at := reached.get(status.value)) is not None
            )
            if samples:
                out[label] = round(statistics.median(samples) * 10) / 10
        return out
