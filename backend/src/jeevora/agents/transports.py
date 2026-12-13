import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class ProviderError(RuntimeError):
    """A request the provider will not accept (bad key, bad request); retrying will not help."""


class TransientProviderError(ProviderError):
    """Timeout, rate limit or server error; worth a bounded retry."""


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class Transport(Protocol):
    def complete(self, system: str, user: str, *, timeout: float) -> Completion: ...


PostJson = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def post_json(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Messages carry the error class and status only: a URL, header or body could hold the API key or case facts."""
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310  # nosec B310  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected - https enforced in production
            parsed = json.loads(response.read())
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise TransientProviderError(f"provider returned HTTP {e.code}") from None
        raise ProviderError(f"provider returned HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransientProviderError(f"provider unreachable: {type(e).__name__}") from None
    except ValueError:
        raise ProviderError("provider returned invalid JSON") from None
    if not isinstance(parsed, dict):
        raise ProviderError("provider returned an unexpected response")
    return parsed


class _OpenAiShaped:
    def __init__(self, url: str, headers: dict[str, str], model: str | None, max_tokens: int, post: PostJson) -> None:
        self._url, self._headers, self._model, self._max_tokens, self._post = url, headers, model, max_tokens, post

    def complete(self, system: str, user: str, *, timeout: float) -> Completion:
        body: dict[str, Any] = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": self._max_tokens,
        }
        if self._model:
            body["model"] = self._model
        data = self._post(self._url, self._headers, body, timeout)
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("provider response has no message") from None
        usage = data.get("usage") or {}
        return Completion(str(text), int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))


def openai_transport(
    api_key: str, model: str, endpoint: str | None, max_tokens: int, post: PostJson = post_json
) -> Transport:
    base = (endpoint or "https://api.openai.com/v1").rstrip("/")
    return _OpenAiShaped(f"{base}/chat/completions", {"Authorization": f"Bearer {api_key}"}, model, max_tokens, post)


def azure_openai_transport(
    api_key: str, deployment: str, endpoint: str, api_version: str, max_tokens: int, post: PostJson = post_json
) -> Transport:
    url = f"{endpoint.rstrip('/')}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
    return _OpenAiShaped(url, {"api-key": api_key}, None, max_tokens, post)


class _Anthropic:
    def __init__(self, api_key: str, model: str, endpoint: str | None, max_tokens: int, post: PostJson) -> None:
        self._url = f"{(endpoint or 'https://api.anthropic.com').rstrip('/')}/v1/messages"
        self._headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        self._model, self._max_tokens, self._post = model, max_tokens, post

    def complete(self, system: str, user: str, *, timeout: float) -> Completion:
        body = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "temperature": 0,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        data = self._post(self._url, self._headers, body, timeout)
        try:
            text = "".join(b["text"] for b in data["content"] if b.get("type") == "text")
        except (KeyError, TypeError):
            raise ProviderError("provider response has no text") from None
        usage = data.get("usage") or {}
        return Completion(text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))


def anthropic_transport(
    api_key: str, model: str, endpoint: str | None, max_tokens: int, post: PostJson = post_json
) -> Transport:
    return _Anthropic(api_key, model, endpoint, max_tokens, post)
