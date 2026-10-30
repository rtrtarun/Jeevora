from typing import Protocol

from jeevora.agents.types import CaseContext, DraftResult, SummaryResult


class ModelGateway(Protocol):
    """Isolation boundary for model providers.

    Implementations may summarise and draft; they never change state, ownership or closure. A provider
    (for example Microsoft Foundry) is added as another implementation registered under its name and
    selected with JEEVORA_AI_PROVIDER; none is wired in this prototype.
    """

    name: str

    def summarize(self, context: CaseContext) -> SummaryResult: ...

    def draft_communication(self, context: CaseContext) -> DraftResult: ...
