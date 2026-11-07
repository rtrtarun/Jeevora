import statistics
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.queries import EXCEPTION_STATUSES
from jeevora.application.views import (
    AnalyticsSummary,
    ChannelStats,
    JourneyAnalytics,
    PatientMeasures,
    ReferralStats,
    Timing,
)
from jeevora.domain.enums import (
    AcceptanceStatus,
    AppointmentStatus,
    ApprovalStatus,
    CaseStatus,
    DeliveryStatus,
    OutcomeStatus,
    UnderstandingStatus,
)
from jeevora.infrastructure.models import AuditEvent, CaseEvent, CaseRecord, Communication, Referral, TaskItem
from jeevora.runtime import Runtime

_MILESTONES: dict[str, CaseStatus] = {
    "notificationSent": CaseStatus.NOTIFICATION_SENT,
    "acknowledged": CaseStatus.ACKNOWLEDGED,
    "clinicalDecision": CaseStatus.ACTION_DEFINED,
    "referralAccepted": CaseStatus.REFERRAL_ACCEPTED,
    "closed": CaseStatus.CLOSED,
}

# The pitch's time-to-X list, first time a case reached each stage.
_JOURNEY_MILESTONES: dict[str, CaseStatus] = {
    "clinicalReview": CaseStatus.CLINICAL_REVIEW_PENDING,
    "confirmation": CaseStatus.CONFIRMATION_PENDING,
    "consultation": CaseStatus.CONSULTATION_COMPLETED,
    "appointment": CaseStatus.APPOINTMENT_COMPLETED,
    "careDecision": CaseStatus.CARE_DECISION_PENDING,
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
        created, first_reached = self._timeline()
        out: dict[str, float] = {}
        for label, status in _MILESTONES.items():
            samples = _samples(created, first_reached, status)
            if samples:
                out[label] = round(statistics.median(samples) * 10) / 10
        return out

    def _timeline(self) -> tuple[dict[uuid.UUID, datetime], dict[uuid.UUID, dict[str, datetime]]]:
        created: dict[uuid.UUID, datetime] = {}
        for e in self.session.scalars(select(CaseEvent).where(CaseEvent.event_type == "CASE_CREATED")):
            created.setdefault(e.case_id, e.event_timestamp)
        first_reached: dict[uuid.UUID, dict[str, datetime]] = {}
        for e in self.session.scalars(select(CaseEvent).where(CaseEvent.event_type == "STATE_CHANGED")):
            to = str((e.structured_details or {}).get("to"))
            reached = first_reached.setdefault(e.case_id, {})
            if to not in reached or e.event_timestamp < reached[to]:
                reached[to] = e.event_timestamp
        return created, first_reached

    def journey(self) -> JourneyAnalytics:
        now = self.rt.clock.now()
        cases = list(self.session.scalars(select(CaseRecord)))
        open_cases = [c for c in cases if not c.is_closed]
        closed = [c for c in cases if c.is_closed]
        created, first_reached = self._timeline()

        timings: dict[str, Timing] = {}
        for label, status in _JOURNEY_MILESTONES.items():
            samples = sorted(_samples(created, first_reached, status))
            if samples:
                timings[label] = Timing(
                    count=len(samples),
                    p50_hours=_round(_percentile(samples, 50)),
                    p90_hours=_round(_percentile(samples, 90)),
                )

        overdue_by_stage: dict[str, int] = {}
        for c in open_cases:
            if c.next_action_due_at is not None and c.next_action_due_at < now:
                overdue_by_stage[c.status.value] = overdue_by_stage.get(c.status.value, 0) + 1
        reasons = dict(
            self.session.execute(
                select(TaskItem.rule_id, func.count()).where(TaskItem.rule_id.is_not(None)).group_by(TaskItem.rule_id)
            )
            .tuples()
            .all()
        )
        reached_stage = {s.value: sum(1 for r in first_reached.values() if s.value in r) for s in CaseStatus}
        covered = sum(1 for c in open_cases if c.owner_id is not None or c.owner_team_id is not None)
        complete = sum(1 for c in closed if c.closure_outcome != "CLOSED_WITH_OVERRIDE")
        return JourneyAnalytics(
            synthetic=True,
            note="Synthetic data only; illustrative, not evidence of clinical outcomes.",
            time_from_result=timings,
            ownership_coverage=None if not open_cases else _round(100 * covered / len(open_cases)),
            closure_completeness=None if not closed else _round(100 * complete / len(closed)),
            overdue_by_stage=overdue_by_stage,
            delay_reasons={str(k): int(v) for k, v in reasons.items()},
            reached_stage={k: v for k, v in reached_stage.items() if v},
            patient=self._patient_measures(),
        )

    def _patient_measures(self) -> PatientMeasures:
        sent = [
            m
            for m in self.session.scalars(
                select(Communication).where(Communication.approval_status == ApprovalStatus.APPROVED)
            )
            if m.sent_at is not None
        ]
        acknowledged = [m for m in sent if m.acknowledgement_status == "ACKNOWLEDGED"]
        understanding = {s.value: 0 for s in UnderstandingStatus}
        channels: dict[str, ChannelStats] = {}
        per_case: dict[uuid.UUID, int] = {}
        for m in sent:
            understanding[m.understanding_status.value] += 1
            per_case[m.case_id] = per_case.get(m.case_id, 0) + 1
            ch = channels.setdefault(m.channel, ChannelStats(sent=0, delivered=0, acknowledged=0))
            ch.sent += 1
            ch.delivered += m.delivery_status == DeliveryStatus.DELIVERED
            ch.acknowledged += m.acknowledgement_status == "ACKNOWLEDGED"
        return PatientMeasures(
            messages_sent=len(sent),
            acknowledged=len(acknowledged),
            acknowledgement_rate=None if not sent else _round(100 * len(acknowledged) / len(sent)),
            understanding=understanding,
            support_requested=sum(1 for m in sent if m.support_requested),
            human_outreach_open=sum(1 for m in sent if m.human_outreach_required),
            repeat_outreach_cases=sum(1 for n in per_case.values() if n > 1),
            by_channel=channels,
        )


def _samples(
    created: dict[uuid.UUID, datetime], first_reached: dict[uuid.UUID, dict[str, datetime]], status: CaseStatus
) -> list[float]:
    return sorted(
        int((at - start).total_seconds() // 60) / 60.0
        for case_id, reached in first_reached.items()
        if (start := created.get(case_id)) is not None and (at := reached.get(status.value)) is not None
    )


def _percentile(sorted_samples: list[float], p: int) -> float:
    """Nearest-rank percentile of a non-empty ascending list."""
    rank = max(1, -(-p * len(sorted_samples) // 100))
    return sorted_samples[rank - 1]


def _round(value: float) -> float:
    return round(value * 10) / 10
