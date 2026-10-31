"""Queue, overdue and outbox-lag gauges, refreshed by the worker from the database (plan item P2.4).

These are the signals the alert rules in `infra/monitoring/alerts.yml` watch. They are summed across organisations (no
organisation label, so no tenant name or count leaves the database through telemetry) and every known state is written
on every refresh, so a state that empties reads 0 instead of keeping its old value.
"""

from sqlalchemy import func, select

from jeevora.domain.enums import CASE_OPEN, CaseStatus, OutboxStatus
from jeevora.infrastructure.models import CaseRecord, Organization, OutboxEvent
from jeevora.infrastructure.tenancy import scope_session
from jeevora.observability.metrics import instruments
from jeevora.runtime import Runtime


def collect_ops_metrics(rt: Runtime) -> None:
    now = rt.clock.now()
    outbox = dict.fromkeys(OutboxStatus, 0)
    open_cases = dict.fromkeys(CaseStatus, 0)
    overdue = dict.fromkeys(CaseStatus, 0)
    oldest = None
    with rt.session_factory() as s:
        orgs = list(s.scalars(select(Organization.id).where(Organization.active.is_(True))))
    for org_id in orgs:
        with scope_session(rt.session_factory(), org_id) as s:
            for ostatus, n in s.execute(select(OutboxEvent.status, func.count()).group_by(OutboxEvent.status)):
                outbox[ostatus] += int(n)
            first = s.scalar(
                select(func.min(OutboxEvent.available_at)).where(OutboxEvent.status == OutboxStatus.PENDING)
            )
            if first is not None and (oldest is None or first < oldest):
                oldest = first
            rows = s.execute(
                select(CaseRecord.status, func.count())
                .where(CaseRecord.closure_status == CASE_OPEN)
                .group_by(CaseRecord.status)
            )
            for cstatus, n in rows:
                open_cases[cstatus] += int(n)
            late = s.execute(
                select(CaseRecord.status, func.count())
                .where(CaseRecord.closure_status == CASE_OPEN, CaseRecord.next_action_due_at < now)
                .group_by(CaseRecord.status)
            )
            for cstatus, n in late:
                overdue[cstatus] += int(n)
            s.rollback()
    m = instruments()
    for outbox_status, n in outbox.items():
        m.outbox_events.set(n, {"status": str(outbox_status)})
    m.outbox_oldest_pending.set(0.0 if oldest is None else max((now - oldest).total_seconds(), 0.0))
    for state in CaseStatus:
        m.open_cases.set(open_cases[state], {"state": str(state)})
        m.overdue_cases.set(overdue[state], {"state": str(state)})
