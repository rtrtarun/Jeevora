from jeevora.agents.circuit import CircuitBreaker
from jeevora.agents.gateway import ModelGateway
from jeevora.agents.llm import LlmGateway
from jeevora.agents.transports import Transport, anthropic_transport, azure_openai_transport, openai_transport
from jeevora.config import Settings


def build_llm_gateway(settings: Settings) -> ModelGateway | None:
    """The gateway for `ai_provider`, or None for `template`. Settings are validated at start-up."""
    provider = settings.ai_provider
    if provider == "template" or settings.ai_api_key is None or not settings.ai_model:
        return None
    key = settings.ai_api_key.get_secret_value()
    model, tokens = settings.ai_model, settings.ai_max_output_tokens
    transport: Transport
    match provider:
        case "openai":
            transport = openai_transport(key, model, settings.ai_endpoint, tokens)
        case "azure_openai":
            assert settings.ai_endpoint is not None
            transport = azure_openai_transport(key, model, settings.ai_endpoint, settings.ai_api_version, tokens)
        case "anthropic":
            transport = anthropic_transport(key, model, settings.ai_endpoint, tokens)
        case _:
            return None
    return LlmGateway(
        provider,
        model,
        transport,
        timeout_seconds=settings.ai_timeout_seconds,
        max_retries=settings.ai_max_retries,
        breaker=CircuitBreaker(settings.ai_breaker_threshold, settings.ai_breaker_reset_seconds),
    )
