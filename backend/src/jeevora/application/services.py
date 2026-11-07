from functools import cached_property

from sqlalchemy.orm import Session

from jeevora.application.actions import CaseActionService
from jeevora.application.ai import AiOrchestrator
from jeevora.application.analytics import AnalyticsService
from jeevora.application.appointments import AppointmentService
from jeevora.application.audit import AuditService
from jeevora.application.cases import CaseService
from jeevora.application.closure import ClosureService, ClosureValidator
from jeevora.application.consent import ConsentService
from jeevora.application.drafts import DraftService
from jeevora.application.evidence import EvidenceService
from jeevora.application.features import FeatureFlags
from jeevora.application.outbox import OperationsService, OutboxService
from jeevora.application.outreach import OutreachService
from jeevora.application.ownership import OwnershipService
from jeevora.application.queries import CaseQueryService
from jeevora.application.referrals import ReferralService
from jeevora.application.shadow import ShadowService
from jeevora.application.workflows import WorkflowCatalogue
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory
from jeevora.workflows.engine import WorkflowService


class Services:
    """Request-scoped bundle: every service shares one session, so a request is one transaction."""

    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    @cached_property
    def audit(self) -> AuditService:
        return AuditService(self.session, self.rt)

    @cached_property
    def directory(self) -> UserDirectory:
        return UserDirectory(self.session)

    @cached_property
    def consent(self) -> ConsentService:
        return ConsentService(self.session, self.rt, self.audit)

    @cached_property
    def outreach(self) -> OutreachService:
        return OutreachService(self.session, self.rt, self.audit)

    @cached_property
    def ownership(self) -> OwnershipService:
        return OwnershipService(self.session, self.rt, self.directory, self.audit)

    @cached_property
    def workflow(self) -> WorkflowService:
        return WorkflowService(self.session, self.rt, self.audit, self.directory, self.ownership)

    @cached_property
    def evidence(self) -> EvidenceService:
        return EvidenceService(self.session, self.rt, self.workflow, self.audit)

    @cached_property
    def closure_validator(self) -> ClosureValidator:
        return ClosureValidator(self.evidence, self.rt)

    @cached_property
    def cases(self) -> CaseService:
        return CaseService(self.session, self.rt, self.workflow, self.audit, self.directory, self.consent)

    @cached_property
    def actions(self) -> CaseActionService:
        return CaseActionService(self.session, self.workflow, self.evidence)

    @cached_property
    def queries(self) -> CaseQueryService:
        return CaseQueryService(self.session, self.rt, self.closure_validator, self.consent)

    @cached_property
    def ai(self) -> AiOrchestrator:
        return AiOrchestrator(self.session, self.rt, self.evidence, self.audit, self.consent)

    @cached_property
    def outbox(self) -> OutboxService:
        return OutboxService(self.session, self.rt, self.audit)

    @cached_property
    def flags(self) -> FeatureFlags:
        return FeatureFlags(self.session, self.rt)

    @cached_property
    def shadow(self) -> ShadowService:
        return ShadowService(self.session, self.rt)

    @cached_property
    def operations(self) -> OperationsService:
        return OperationsService(self.session, self.rt, self.outbox)

    @cached_property
    def drafts(self) -> DraftService:
        return DraftService(
            self.session, self.rt, self.ai, self.workflow, self.evidence, self.audit, self.consent, self.outbox
        )

    @cached_property
    def appointments(self) -> AppointmentService:
        return AppointmentService(self.session, self.rt, self.workflow, self.evidence, self.audit)

    @cached_property
    def referrals(self) -> ReferralService:
        return ReferralService(self.session, self.rt, self.workflow, self.evidence, self.audit, self.appointments)

    @cached_property
    def closure(self) -> ClosureService:
        return ClosureService(self.session, self.rt, self.closure_validator, self.workflow, self.audit)

    @cached_property
    def analytics(self) -> AnalyticsService:
        return AnalyticsService(self.session, self.rt)

    @cached_property
    def workflows(self) -> WorkflowCatalogue:
        return WorkflowCatalogue(self.session, self.rt)
