from jeevora.agents.types import CaseContext, DraftResult, Fact, SummaryResult

NAME = "template"


class TemplateGateway:
    """Deterministic, non-model assistant.

    Both the default provider and the safe fallback when another provider is unavailable or its output
    fails validation. It makes no clinical statements.
    """

    name = NAME

    def summarize(self, context: CaseContext) -> SummaryResult:
        facts: list[Fact] = []
        for e in context.events:
            date = e.at.date().isoformat()
            match e.event_type:
                case "CASE_CREATED":
                    facts.append(
                        Fact(
                            text=f"Result received on {date} (category {context.result_category})", source_event_id=e.id
                        )
                    )
                case "STATE_CHANGED":
                    facts.append(Fact(text=f"Moved to {e.to_status} on {date}", source_event_id=e.id))
                case "REFERRAL_SENT":
                    facts.append(Fact(text=f"Referral sent on {date}", source_event_id=e.id))
                case "CASE_CLOSED":
                    facts.append(Fact(text=f"Case closed on {date}", source_event_id=e.id))
        return SummaryResult(facts=facts, missing_information=_missing(context), generated_by=NAME)

    def draft_communication(self, context: CaseContext) -> DraftResult:
        text = (
            "This is a message from your care team about a recent screening (reference "
            f"{context.synthetic_patient_id}). Your care team needs to speak with you about next steps. "
            "Please contact the care team or reply to this message to confirm you have received it. "
            "This message does not include any result details."
        )
        support = [
            Fact(text="Result received; patient not yet notified", source_event_id=e.id)
            for e in context.events
            if e.event_type == "CASE_CREATED"
        ][:1]
        return DraftResult(
            channel="SMS_SIMULATED",
            text=text,
            supporting_facts=support,
            missing_information=_missing(context),
            generated_by=NAME,
        )


def _missing(context: CaseContext) -> list[str]:
    missing: list[str] = []
    if context.owner_id is None:
        missing.append("No owner is assigned")
    if context.pathway is None:
        missing.append("Clinical decision has not been recorded")
    missing.extend(f"Evidence not yet recorded: {t}" for t in context.evidence_missing)
    return missing
