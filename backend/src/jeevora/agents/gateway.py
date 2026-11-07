from typing import Protocol

from jeevora.agents.types import CaseContext, DraftResult, SummaryResult


class ModelGateway(Protocol):
    """Isolation boundary for model providers.

    Implementations may summarise and draft; they never change state, ownership or closure. Providers
    (`LlmGateway` for openai, azure_openai, anthropic) are registered under their name in `Runtime.gateways`
    and selected with JEEVORA_AI_PROVIDER; `template` is the default and the fallback.
    """

    name: str

    def summarize(self, context: CaseContext) -> SummaryResult: ...

    def draft_communication(self, context: CaseContext) -> DraftResult: ...
