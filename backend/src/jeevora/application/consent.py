import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.audit import AuditService
from jeevora.application.commands import ConsentInput, RecordConsentCommand
from jeevora.application.pagination import paginate_query
from jeevora.application.views import ConsentView, PageResponse
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CASE_OPEN, ConsentPurpose, ConsentStatus, TaskStatus, TaskType
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, Consent, TaskItem
from jeevora.runtime import Runtime

OUTREACH_RULE = "R-CONSENT"


@dataclass(frozen=True)
class ConsentDecision:
    allowed: bool
    reason: str


class ConsentService:
    """Patient consent by purpose and channel. The most recent record decides; nothing recorded means no consent.

    With `JEEVORA_CONSENT_MODE=off` (demo and tests only) every check passes. Consent never changes case state: a
    refused contact becomes a human-outreach task so a person decides what to do next.
    """

    def __init__(self, session: Session, rt: Runtime, audit: AuditService) -> None:
        self.session = session
        self.rt = rt
        self.audit = audit

    @property
    def enforced(self) -> bool:
        return self.rt.settings.consent_mode == "enforce"

    def record(self, cmd: RecordConsentCommand, actor: Actor) -> Consent:
        actor.authorize(Permission.MANAGE_CONSENT)
        return self._record(cmd.synthetic_patient_id, cmd, cmd.source, actor)

    def record_for_intake(self, patient_id: str, consents: list[ConsentInput], source: str, actor: Actor) -> None:
        for item in consents:
            self._record(patient_id, item, source, actor)

    def _record(self, patient_id: str, item: ConsentInput, source: str, actor: Actor) -> Consent:
        now = self.rt.clock.now()
        row = Consent(
            id=uuid.uuid4(), synthetic_patient_id=patient_id, purpose=item.purpose, channel=item.channel,
            status=item.status, source=source, recorded_by=actor.id, recorded_at=now,
        )  # fmt: skip
        self.session.add(row)
        details = {"patient": "recorded", "purpose": item.purpose, "channel": item.channel, "status": item.status}
        self.audit.record(None, actor, f"CONSENT_{item.status}", None, details, None)
        if item.status == ConsentStatus.WITHDRAWN and item.purpose == ConsentPurpose.NOTIFICATION:
            self._outreach_for_open_cases(patient_id, f"Patient withdrew consent to {item.purpose.lower()}", now)
        return row

    def check(self, patient_id: str, purpose: ConsentPurpose, channel: str | None = None) -> ConsentDecision:
        if not self.enforced:
            return ConsentDecision(True, "consent checks are off")
        stmt = (
            select(Consent)
            .where(Consent.synthetic_patient_id == patient_id, Consent.purpose == purpose)
            .order_by(Consent.recorded_at.desc(), Consent.id)
        )
        latest = None
        for row in self.session.scalars(stmt):
            if row.channel is None or channel is None or row.channel == channel:
                latest = row
                break
        if latest is None:
            return ConsentDecision(False, f"No {purpose.lower()} consent is recorded for this patient")
        if latest.status != ConsentStatus.GRANTED:
            return ConsentDecision(False, f"The patient has withdrawn {purpose.lower()} consent")
        return ConsentDecision(True, "consent granted")

    def current(self, patient_id: str) -> list[Consent]:
        rows = self.session.scalars(
            select(Consent).where(Consent.synthetic_patient_id == patient_id).order_by(Consent.recorded_at, Consent.id)
        )
        latest: dict[tuple[str, str | None], Consent] = {}
        for row in rows:
            latest[(row.purpose.value, row.channel)] = row
        return list(latest.values())

    def listing(self, patient_id: str | None, page: int, size: int) -> PageResponse[ConsentView]:
        stmt = select(Consent).order_by(Consent.recorded_at.desc(), Consent.id)
        if patient_id:
            stmt = stmt.where(Consent.synthetic_patient_id == patient_id)
        return paginate_query(self.session, stmt, page, size, consent_view)

    def block_contact(self, c: CaseRecord, decision: ConsentDecision, actor: Actor) -> None:
        """Records that a contact was refused for lack of consent and opens one human-outreach task, in their own
        transaction so they survive the request that is being refused."""
        from jeevora.application.audit import write_standalone
        from jeevora.infrastructure.tenancy import scope_session

        write_standalone(self.rt, c.id, actor.id, "SEND_BLOCKED_NO_CONSENT", decision.reason, c.org_id)
        now = self.rt.clock.now()
        key = f"{c.id}:{OUTREACH_RULE}"
        with scope_session(self.rt.session_factory(), c.org_id) as own:
            if own.scalar(select(TaskItem).where(TaskItem.open_key == key)) is None:
                own.add(
                    TaskItem(
                        id=uuid.uuid4(), case_id=c.id, task_type=TaskType.EXCEPTION, rule_id=OUTREACH_RULE,
                        description=f"Human outreach required: {decision.reason}", assigned_owner_id=c.owner_id,
                        due_at=now, status=TaskStatus.OPEN, created_at=now, open_key=key,
                    )
                )  # fmt: skip
            own.commit()

    def _outreach_for_open_cases(self, patient_id: str, reason: str, now: object) -> None:
        cases = self.session.scalars(
            select(CaseRecord).where(
                CaseRecord.synthetic_patient_id == patient_id, CaseRecord.closure_status == CASE_OPEN
            )
        )
        for c in cases:
            key = f"{c.id}:{OUTREACH_RULE}"
            if self.session.scalar(select(TaskItem).where(TaskItem.open_key == key)) is None:
                self.session.add(
                    TaskItem(
                        id=uuid.uuid4(), case_id=c.id, task_type=TaskType.EXCEPTION, rule_id=OUTREACH_RULE,
                        description=f"Human outreach required: {reason}", assigned_owner_id=c.owner_id,
                        due_at=self.rt.clock.now(), status=TaskStatus.OPEN, created_at=self.rt.clock.now(),
                        open_key=key,
                    )
                )  # fmt: skip


def consent_view(c: Consent) -> ConsentView:
    return ConsentView(
        id=c.id, synthetic_patient_id=c.synthetic_patient_id, purpose=c.purpose.value, channel=c.channel,
        status=c.status.value, source=c.source, recorded_by=c.recorded_by, recorded_at=c.recorded_at,
    )  # fmt: skip
