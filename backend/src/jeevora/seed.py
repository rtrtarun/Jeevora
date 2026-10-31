import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.commands import (
    ActionCommand,
    BookAppointmentCommand,
    CloseCommand,
    ConsentInput,
    CreateCaseCommand,
    CreateReferralCommand,
    OverrideDecisionCommand,
    OverrideRequestCommand,
    ReferralEventCommand,
)
from jeevora.application.outbox_dispatcher import OutboxDispatcher
from jeevora.application.services import Services
from jeevora.domain.actor import Actor
from jeevora.domain.enums import (
    ActionType,
    CareDecision,
    ConsentPurpose,
    ConsultationKind,
    EvidenceType,
    Pathway,
    ReferralEventType,
    Role,
)
from jeevora.domain.errors import ApiError
from jeevora.domain.tenancy import DEFAULT_ORG_ID, PATHWAY_A_V1_ID
from jeevora.infrastructure.models import CaseRecord, Team, TeamMember
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory
from jeevora.workflows.gap_detection import GapDetectionService

log = logging.getLogger(__name__)

_COORD = Actor.of("coordinator1", Role.COORDINATOR)
_CLIN = Actor.of("clinician1", Role.CLINICIAN)
_INTEG = Actor.of("integration1", Role.INTEGRATION)
_ADMIN = Actor.of("admin1", Role.ADMIN)


class SyntheticDataSeeder:
    """Creates fictional cases covering the happy path and the exception paths.

    Calls the real services on a backdated clock. Every identifier is synthetic (SYN-...). Idempotent: skips
    if cases already exist.
    """

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def run(self) -> int:
        with scope_session(self.rt.session_factory(), DEFAULT_ORG_ID) as s:
            UserDirectory(s).ensure_demo_users(self.rt.clock.now())
            self._ensure_teams(s)
            s.commit()
            if (s.scalar(select(func.count()).select_from(CaseRecord)) or 0) > 0:
                return 0
        try:
            self._seed()
        finally:
            self.rt.clock.reset()
        GapDetectionService(self.rt).run_once()
        self._seed_after_gap_detection()
        with scope_session(self.rt.session_factory(), DEFAULT_ORG_ID) as s:
            count = s.scalar(select(func.count()).select_from(CaseRecord)) or 0
        log.info("Seeded %d synthetic cases", count)
        return count

    def _ensure_teams(self, s: Session) -> None:
        """Demo teams: a coordination team and a clinical team, each with a lead."""
        if s.scalar(select(func.count()).select_from(Team)) or 0:
            return
        now = self.rt.clock.now()
        layout = (
            ("COORDINATION", "Care coordination", Role.COORDINATOR, (("coordinator1", False), ("coordinator2", True))),
            ("CLINICAL", "Clinical review", Role.CLINICIAN, (("clinician1", True), ("clinician2", False))),
        )
        for code, name, role, members in layout:
            team = Team(id=uuid.uuid4(), code=code, name=name, handles_role=role.value, created_at=now)
            s.add(team)
            s.flush()
            for username, lead in members:
                s.add(
                    TeamMember(team_id=team.id, username=username, team_role="LEAD" if lead else "MEMBER", added_at=now)
                )

    @contextmanager
    def _uow(self) -> Iterator[Services]:
        with scope_session(self.rt.session_factory(), DEFAULT_ORG_ID) as session:
            try:
                yield Services(session, self.rt)
                session.commit()
            except Exception:
                session.rollback()
                raise

    def _seed(self) -> None:
        # 1. New result, nobody owns it (flagged as unassigned by gap detection).
        c1 = self._create("SYN-1001", 0.05, None)
        self._unassign(c1)

        # 2. Awaiting a notification draft (use the review workspace).
        self._create("SYN-1002", 0.1, "coordinator1")

        # 3. Notification approved but delivery failed.
        c3 = self._create("SYN-1003", 1.0, "coordinator1")
        self._notify(c3, 0.9, False)

        # 4. Notified, acknowledgement overdue -> escalated by gap detection.
        c4 = self._create("SYN-1004", 6.0, "coordinator2")
        self._notify(c4, 5.9, True)

        # 5. Acknowledged, waiting for clinical review.
        c5 = self._create("SYN-1005", 3.0, "coordinator1")
        self._notify(c5, 2.9, True)
        self._acknowledge(c5, 1.0)

        # 6. Clinician chose referral; referral not created yet.
        c6 = self._create("SYN-1006", 4.0, "coordinator1")
        self._to_decision(c6, 4.0, Pathway.REFERRAL, 0.8)

        # 7. Referral sent, within SLA.
        c7 = self._create("SYN-1007", 4.0, "coordinator2")
        self._to_decision(c7, 4.0, Pathway.REFERRAL, 1.5)
        self._refer(c7, 1.0, "PROVIDER-NORTH")

        # 8. Referral sent long ago, no response -> stalled by gap detection.
        c8 = self._create("SYN-1008", 9.0, "coordinator2")
        self._to_decision(c8, 9.0, Pathway.REFERRAL, 7.0)
        self._refer(c8, 6.5, "PROVIDER-EAST")

        # 9. Referral rejected -> needs a human to re-refer.
        c9 = self._create("SYN-1009", 6.0, "coordinator1")
        self._to_decision(c9, 6.0, Pathway.REFERRAL, 4.0)
        r9 = self._refer(c9, 3.0, "PROVIDER-WEST")
        self._referral_event(r9, ReferralEventType.REJECTED, 2.0, "EXT-9-REJ")

        # 10. Referral accepted, appointment pending.
        c10 = self._create("SYN-1010", 7.0, "coordinator1")
        self._to_decision(c10, 7.0, Pathway.REFERRAL, 5.0)
        r10 = self._refer(c10, 4.0, "PROVIDER-NORTH")
        self._referral_event(r10, ReferralEventType.ACCEPTED, 3.0, "EXT-10-ACC")
        self._referral_event(r10, ReferralEventType.APPOINTMENT_BOOKED, 2.5, "EXT-10-BOOK")

        # 11. Appointment attended but outcome missing: closure will be blocked.
        c11 = self._create("SYN-1011", 10.0, "coordinator2")
        self._to_decision(c11, 10.0, Pathway.REFERRAL, 8.0)
        r11 = self._refer(c11, 7.0, "PROVIDER-EAST")
        self._referral_event(r11, ReferralEventType.ACCEPTED, 6.0, "EXT-11-ACC")
        self._referral_event(r11, ReferralEventType.ATTENDED, 0.3, "EXT-11-ATT")
        self._care_decision(c11, 0.25)

        # 12. All evidence present: ready for an authorised clinician to close.
        c12 = self._create("SYN-1012", 12.0, "coordinator1")
        self._to_decision(c12, 12.0, Pathway.REFERRAL, 10.0)
        r12 = self._refer(c12, 9.0, "PROVIDER-WEST")
        self._referral_event(r12, ReferralEventType.ACCEPTED, 8.0, "EXT-12-ACC")
        self._referral_event(r12, ReferralEventType.ATTENDED, 0.4, "EXT-12-ATT")
        self._referral_event(r12, ReferralEventType.OUTCOME_RECEIVED, 0.3, "EXT-12-OUT")
        self._care_decision(c12, 0.2)

        # 13. Confirmation pathway, waiting for patient confirmation.
        c13 = self._create("SYN-1013", 3.0, "coordinator2")
        self._to_decision(c13, 3.0, Pathway.CONFIRMATION, 1.0)

        # 14. Confirmation pathway, fully evidenced and closed.
        c14 = self._create("SYN-1014", 14.0, "coordinator1")
        self._to_decision(c14, 14.0, Pathway.CONFIRMATION, 12.0)
        self._step(c14, 11.0, ActionType.RECORD_CONFIRMATION, "confirmation:call-log-14", _COORD)
        self._step(c14, 10.0, ActionType.RECORD_FOLLOW_UP, "follow-up:visit-note-14", _COORD)
        self._at(9.5)
        with self._uow() as svc:
            svc.closure.close(
                c14, CloseCommand(expected_version=self._version(svc, c14), note="All required evidence present"), _CLIN
            )

        self._seed_edge_cases()

    def _seed_edge_cases(self) -> None:
        """The pitch's Phase 1 edge-case catalogue; each case is labelled in docs/EDGE_CASES.md."""
        # 15. Missed appointment: rebooking required, follow-up task for the owner.
        c15 = self._create("SYN-1015", 12.0, "coordinator2")
        self._to_decision(c15, 12.0, Pathway.REFERRAL, 10.0)
        r15 = self._refer(c15, 9.0, "PROVIDER-NORTH")
        self._referral_event(r15, ReferralEventType.ACCEPTED, 8.0, "EXT-15-ACC")
        self._book(r15, 7.0, 3.0)
        self._referral_event(r15, ReferralEventType.MISSED, 2.0, "EXT-15-MISS")

        # 16. Workflow rule change: started under pathway-a v1, so it keeps v1 rules next to v2 cases.
        c16 = self._create("SYN-1016", 5.0, "coordinator1")
        self._pin_to_version_1(c16)
        self._notify(c16, 4.9, True)
        self._acknowledge(c16, 4.0)

        # 17. Duplicate result: the same source event is delivered twice and creates one case.
        self._create("SYN-1017", 0.3, "coordinator2")
        self._create("SYN-1017", 0.2, "coordinator2")

        # 19. Consultation requested, waiting for the outcome.
        c19 = self._create("SYN-1019", 4.0, "coordinator1")
        self._to_review(c19, 4.0)
        self._clinician_action(
            c19, 0.5, ActionType.REQUEST_CONSULTATION, consultation_kind=ConsultationKind.CLINICIAN_TO_CLINICIAN,
            note="Synthetic discussion with a specialist",
        )  # fmt: skip

        # 20. Confirmatory test ordered, waiting for the result.
        c20 = self._create("SYN-1020", 4.0, "coordinator2")
        self._to_review(c20, 4.0)
        self._clinician_action(c20, 0.5, ActionType.ORDER_CONFIRMATORY_TEST, note="Synthetic repeat sample")

        # 21. The receiving provider asked for more information.
        c21 = self._create("SYN-1021", 6.0, "coordinator1")
        self._to_decision(c21, 6.0, Pathway.REFERRAL, 4.0)
        r21 = self._refer(c21, 3.0, "PROVIDER-WEST")
        self._referral_event(r21, ReferralEventType.INFO_REQUESTED, 1.0, "EXT-21-INFO")

        # 22. Closed on an approved override: outcome letter never arrived (an authorised, audited decision).
        c22 = self._create("SYN-1022", 14.0, "coordinator2")
        self._to_decision(c22, 14.0, Pathway.REFERRAL, 12.0)
        r22 = self._refer(c22, 11.0, "PROVIDER-EAST")
        self._referral_event(r22, ReferralEventType.ACCEPTED, 10.0, "EXT-22-ACC")
        self._referral_event(r22, ReferralEventType.ATTENDED, 2.0, "EXT-22-ATT")
        self._care_decision(c22, 1.9)
        self._close_with_override(c22, 1.5)

        # 12 (continued). A coordinator tries to close a case: refused, and the denial is audited.
        self._unauthorised_close_attempt("SYN-1012")

    def _seed_after_gap_detection(self) -> None:
        # 18. Late event: a referral was already stalled when the provider's acceptance finally arrived.
        c18 = self._create("SYN-1018", 9.0, "coordinator2")
        self._to_decision(c18, 9.0, Pathway.REFERRAL, 7.0)
        r18 = self._refer(c18, 6.5, "PROVIDER-EAST")
        self.rt.clock.reset()
        GapDetectionService(self.rt).run_once()  # stalls the referral
        self._referral_event(r18, ReferralEventType.ACCEPTED, 0.1, "EXT-18-LATE-ACC")

    def _create(self, patient_id: str, days_ago: float, owner: str | None) -> uuid.UUID:
        self._at(days_ago)
        with self._uow() as svc:
            cmd = CreateCaseCommand(
                synthetic_patient_id=patient_id,
                result_category="ACTIONABLE_RESULT_A",
                source_system="SYNTHETIC-LAB",
                external_event_id=f"SEED-{patient_id}",
                owner_id=owner,
                consents=[
                    ConsentInput(purpose=ConsentPurpose.NOTIFICATION),
                    ConsentInput(purpose=ConsentPurpose.AI_ASSISTANCE),
                ],
            )
            return svc.cases.create(cmd, _INTEG).record.id

    def _to_review(self, case_id: uuid.UUID, created_days_ago: float) -> None:
        self._notify(case_id, created_days_ago - 0.05, True)
        self._acknowledge(case_id, created_days_ago - 0.1)

    def _clinician_action(self, case_id: uuid.UUID, days_ago: float, action: ActionType, **fields: object) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            cmd = ActionCommand(action=action, expected_version=self._version(svc, case_id), **fields)  # type: ignore[arg-type]
            svc.actions.perform(case_id, cmd, _CLIN)

    def _book(self, referral_id: uuid.UUID, days_ago: float, days_ahead: float) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            when = self.rt.clock.now() + timedelta(days=days_ago - days_ahead)
            svc.appointments.book_for_referral(referral_id, BookAppointmentCommand(scheduled_at=when), _COORD)

    def _pin_to_version_1(self, case_id: uuid.UUID) -> None:
        with self._uow() as svc:
            c = svc.session.get(CaseRecord, case_id)
            assert c is not None
            c.workflow_definition_id = PATHWAY_A_V1_ID
            c.workflow_version = "pathway-a-v1"

    def _close_with_override(self, case_id: uuid.UUID, days_ago: float) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            version = self._version(svc, case_id)
            request = svc.closure.request_override(
                case_id,
                OverrideRequestCommand(
                    expected_version=version,
                    reason="Synthetic: the outcome letter was never sent; the clinician accepts the documented plan.",
                    waived_evidence=[EvidenceType.OUTCOME_RECEIVED],
                ),
                _CLIN,
            )
            svc.session.flush()
            svc.closure.decide_override(request.id, OverrideDecisionCommand(approve=True, note="Agreed"), _ADMIN)
            svc.closure.close(
                case_id,
                CloseCommand(
                    expected_version=version, note="Closed on approved override", override_request_id=request.id
                ),
                _CLIN,
            )

    def _unauthorised_close_attempt(self, patient_id: str) -> None:
        with scope_session(self.rt.session_factory(), DEFAULT_ORG_ID) as s:
            case_id = s.scalar(select(CaseRecord.id).where(CaseRecord.synthetic_patient_id == patient_id))
        assert case_id is not None
        with self._uow() as svc:
            try:
                svc.closure.close(case_id, CloseCommand(expected_version=self._version(svc, case_id)), _COORD)
            except ApiError:
                svc.audit.record_standalone(
                    case_id, _COORD.id, "ACCESS_DENIED", f"POST /api/v1/cases/{case_id}/close (synthetic attempt)"
                )

    def _unassign(self, case_id: uuid.UUID) -> None:
        with self._uow() as svc:
            c = svc.session.get(CaseRecord, case_id)
            assert c is not None
            c.owner_id = None
            c.owner_team_id = None  # truly unassigned: neither a person nor a team

    def _notify(self, case_id: uuid.UUID, days_ago: float, delivered: bool) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            draft = svc.drafts.create_draft(case_id, _COORD)
            svc.session.flush()
            svc.drafts.approve(draft.id, None if delivered else "FAILED", _COORD)
        OutboxDispatcher(self.rt).drain(DEFAULT_ORG_ID, case_id)  # the send is queued; deliver it now

    def _acknowledge(self, case_id: uuid.UUID, days_ago: float) -> None:
        self._step(case_id, days_ago, ActionType.RECORD_ACKNOWLEDGEMENT, f"ack:call-log-{str(case_id)[:8]}", _COORD)

    def _to_decision(
        self, case_id: uuid.UUID, created_days_ago: float, pathway: Pathway, decided_days_ago: float
    ) -> None:
        self._notify(case_id, created_days_ago - 0.05, True)
        ack_days = created_days_ago - 0.1 if created_days_ago - 0.1 > decided_days_ago else decided_days_ago + 0.05
        self._acknowledge(case_id, ack_days)
        self._at(decided_days_ago)
        with self._uow() as svc:
            cmd = ActionCommand(
                action=ActionType.RECORD_CLINICAL_DECISION,
                expected_version=self._version(svc, case_id),
                note=f"Synthetic clinical decision: proceed with {pathway} pathway",
                decision=pathway,
            )
            svc.actions.perform(case_id, cmd, _CLIN)

    def _refer(self, case_id: uuid.UUID, days_ago: float, provider: str) -> uuid.UUID:
        self._at(days_ago)
        with self._uow() as svc:
            cmd = CreateReferralCommand(expected_version=self._version(svc, case_id), receiving_provider_id=provider)
            referral = svc.referrals.create(case_id, cmd, _COORD)
            svc.session.flush()
            return referral.id

    def _referral_event(
        self, referral_id: uuid.UUID, kind: ReferralEventType, days_ago: float, external_id: str
    ) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            svc.referrals.apply_event(
                referral_id, ReferralEventCommand(external_event_id=external_id, type=kind), _INTEG
            )

    def _care_decision(self, case_id: uuid.UUID, days_ago: float) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            cmd = ActionCommand(
                action=ActionType.RECORD_CARE_DECISION,
                expected_version=self._version(svc, case_id),
                reference=f"doc:synthetic-care-plan-{str(case_id)[:8]}",
                care_decision=CareDecision.SURVEILLANCE_PLAN,
            )
            svc.actions.perform(case_id, cmd, _CLIN)

    def _step(self, case_id: uuid.UUID, days_ago: float, action: ActionType, reference: str, actor: Actor) -> None:
        self._at(days_ago)
        with self._uow() as svc:
            cmd = ActionCommand(action=action, expected_version=self._version(svc, case_id), reference=reference)
            svc.actions.perform(case_id, cmd, actor)

    @staticmethod
    def _version(svc: Services, case_id: uuid.UUID) -> int:
        c = svc.session.get(CaseRecord, case_id)
        assert c is not None
        return c.version

    def _at(self, days_ago: float) -> None:
        self.rt.clock.set_offset(timedelta(minutes=int(-days_ago * 24 * 60)))
