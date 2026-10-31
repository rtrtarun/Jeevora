import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.agents.gateway import ModelGateway
from jeevora.agents.types import CaseContext, ContextEvent, DraftResult, Fact, SummaryResult
from jeevora.application.access import can_read
from jeevora.application.audit import AuditService
from jeevora.application.consent import ConsentService
from jeevora.application.evidence import EvidenceService
from jeevora.application.features import FeatureFlags
from jeevora.domain.actor import Actor
from jeevora.domain.enums import ConsentPurpose, FeatureFlag
from jeevora.domain.errors import ApiError
from jeevora.infrastructure.models import CaseEvent, CaseRecord
from jeevora.observability.metrics import instruments
from jeevora.runtime import Runtime

log = logging.getLogger(__name__)

_CLINICAL_TERMS = re.compile(r"diagnos|cancer|malignan|tumou?r|prognos|treatment|medicat|chemotherap", re.IGNORECASE)
# Provider output is plain text for a human to review: markup and links are not accepted.
_MARKUP_OR_LINK = re.compile(r"<[^>]*>|https?://|www\.|javascript:|data:text", re.IGNORECASE)
_MAX_DRAFT_CHARS = 2000


class AiOrchestrator:
    """Builds a minimised context from allowlisted structured fields, calls the configured gateway,
    validates the output, and degrades to the deterministic template when the provider fails, is disabled
    or its output is unsafe.

    Free-text notes are never placed in the context, so embedded instructions cannot reach a model. The
    orchestrator has no access to workflow-transition or closure commands.
    """

    def __init__(
        self, session: Session, rt: Runtime, evidence: EvidenceService, audit: AuditService, consent: ConsentService
    ) -> None:
        self.consent = consent
        self.session = session
        self.rt = rt
        self.evidence = evidence
        self.audit = audit
        self.flags = FeatureFlags(session, rt)

    def build_context(self, c: CaseRecord) -> CaseContext:
        raw = self.session.scalars(
            select(CaseEvent).where(CaseEvent.case_id == c.id).order_by(CaseEvent.event_timestamp, CaseEvent.id)
        )
        events = [
            ContextEvent(
                id=e.id,
                event_type=e.event_type,
                at=e.event_timestamp,
                to_status=str((e.structured_details or {}).get("to", "")),
            )
            for e in raw
        ]
        present = {e.type for e in self.evidence.for_case(c.id)}
        required = self.rt.policies.by_id(c.workflow_definition_id).required_evidence(c.pathway)
        missing = [t for t in required if t not in present]
        return CaseContext(
            case_id=c.id,
            synthetic_patient_id=c.synthetic_patient_id,
            result_category=c.result_category,
            status=c.status,
            pathway=c.pathway,
            received_at=c.received_at,
            owner_id=c.owner_id,
            next_action_due_at=c.next_action_due_at,
            events=events,
            evidence_present=sorted(present),
            evidence_missing=missing,
        )

    def summarize(self, case_id: uuid.UUID, actor: Actor) -> SummaryResult:
        c = self.session.get(CaseRecord, case_id)
        if c is None or not can_read(self.session, self.rt, c, actor):
            raise ApiError.not_found("Case")
        ctx = self.build_context(c)
        result: SummaryResult
        outcome = "ok"
        if not self.flags.enabled(FeatureFlag.AI_ASSISTANCE):
            outcome = "disabled"
            result = self._summary_fallback(ctx, "AI is switched off; deterministic template used")
        elif (refusal := self._ai_consent_refusal(c)) is not None:
            outcome = "consent"
            result = self._summary_fallback(ctx, refusal)
        else:
            try:
                result = self._validate_summary(ctx, self._primary().summarize(ctx))
            except Exception:
                log.warning("AI provider failed; using template fallback", exc_info=True)
                outcome = "provider_error"
                result = self._summary_fallback(ctx, "AI provider unavailable; deterministic template used")
        instruments().ai_requests.add(1, {"outcome": outcome, "kind": "summary"})
        self.audit.record(
            case_id, actor, "AI_SUMMARY", None,
            {"generatedBy": result.generated_by, "fallback": result.fallback, "facts": len(result.facts)}, None,
        )  # fmt: skip
        return result

    def draft(self, c: CaseRecord, actor: Actor) -> DraftResult:
        ctx = self.build_context(c)
        result: DraftResult
        outcome = "ok"
        if not self.flags.enabled(FeatureFlag.AI_ASSISTANCE):
            outcome = "disabled"
            result = self._draft_fallback(ctx, "AI is switched off; deterministic template used")
        elif (refusal := self._ai_consent_refusal(c)) is not None:
            outcome = "consent"
            result = self._draft_fallback(ctx, refusal)
        else:
            try:
                result = self._validate_draft(ctx, self._primary().draft_communication(ctx))
            except Exception as e:
                log.warning("AI output unavailable or rejected; using template fallback: %s", type(e).__name__)
                outcome = "provider_error"
                result = self._draft_fallback(ctx, "AI output unavailable or rejected; deterministic template used")
        instruments().ai_requests.add(1, {"outcome": outcome, "kind": "draft"})
        self.audit.record(
            c.id, actor, "AI_DRAFT", None, {"generatedBy": result.generated_by, "fallback": result.fallback}, None
        )
        return result

    def _ai_consent_refusal(self, c: CaseRecord) -> str | None:
        """A model provider only sees a patient's case facts with AI-assistance consent. The deterministic template
        involves no provider, so it needs none."""
        if self._primary() is self.rt.template:
            return None
        decision = self.consent.check(c.synthetic_patient_id, ConsentPurpose.AI_ASSISTANCE)
        return None if decision.allowed else f"{decision.reason}; deterministic template used"

    def _summary_fallback(self, ctx: CaseContext, warning: str) -> SummaryResult:
        t = self.rt.template.summarize(ctx)
        return SummaryResult(
            facts=t.facts, missing_information=t.missing_information, generated_by=t.generated_by, fallback=True,
            validation_warnings=[warning],
        )  # fmt: skip

    def _draft_fallback(self, ctx: CaseContext, warning: str) -> DraftResult:
        t = self.rt.template.draft_communication(ctx)
        return DraftResult(
            channel=t.channel, text=t.text, supporting_facts=t.supporting_facts,
            missing_information=t.missing_information, generated_by=t.generated_by, fallback=True,
            validation_warnings=[warning],
        )  # fmt: skip

    @staticmethod
    def _validate_summary(ctx: CaseContext, out: SummaryResult) -> SummaryResult:
        known = {e.id for e in ctx.events}
        kept: list[Fact] = []
        warnings = list(out.validation_warnings)
        for f in out.facts:
            if f.source_event_id is not None and f.source_event_id in known:
                kept.append(f)
            else:
                warnings.append(f"Removed unsupported statement: {f.text}")
        return SummaryResult(
            facts=kept, missing_information=out.missing_information, generated_by=out.generated_by,
            fallback=out.fallback, validation_warnings=warnings,
        )  # fmt: skip

    @staticmethod
    def _validate_draft(ctx: CaseContext, out: DraftResult) -> DraftResult:
        if not out.text or not out.text.strip() or len(out.text) > _MAX_DRAFT_CHARS:
            raise ValueError("Draft text missing or too long")
        if _CLINICAL_TERMS.search(out.text):
            raise ValueError("Draft contains clinical interpretation")
        if _MARKUP_OR_LINK.search(out.text):
            raise ValueError("Draft contains markup or a link")
        known = {e.id for e in ctx.events}
        kept = [f for f in out.supporting_facts if f.source_event_id is not None and f.source_event_id in known]
        warnings = list(out.validation_warnings)
        if len(kept) != len(out.supporting_facts):
            warnings.append("Unsupported supporting facts were removed")
        return DraftResult(
            channel=out.channel, text=out.text, supporting_facts=kept, missing_information=out.missing_information,
            generated_by=out.generated_by, fallback=out.fallback, validation_warnings=warnings,
        )  # fmt: skip

    def _primary(self) -> ModelGateway:
        return self.rt.gateways.get(self.rt.settings.ai_provider, self.rt.template)
