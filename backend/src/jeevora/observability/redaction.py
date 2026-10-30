"""Log and trace redaction (plan item P1.7).

Logs must never carry case notes, tokens, prompts, patient identifiers or credentials. Three layers, because no single
one is enough:

1. Convention: application code logs identifiers and outcomes, never content (asserted by the canary tests).
2. An allowlist on the way out: the JSON formatter emits a fixed set of fields, and this filter drops every other
   record attribute (`extra=`), so a new field cannot reach the log until someone adds it to `ALLOWED_EXTRA`.
   Records from libraries that print statement parameters or URLs (`sqlalchemy.engine`, `httpx`) are dropped below
   WARNING, and exception messages are replaced by the exception type (frames stay, so failures remain debuggable).
3. Pattern redaction of whatever text is left: bearer and basic credentials, JWTs, URL passwords, `password=...`
   style assignments, e-mail addresses, synthetic patient identifiers and URL query strings.

`redact` and `sanitize_attributes` are the same rules for traces: span attributes go through them as well (P2.4).
"""

import logging
import re
import traceback
from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import Any

REDACTED = "[REDACTED]"

# Record attributes that may leave the process besides the standard ones.
ALLOWED_EXTRA = frozenset({"correlation_id", "error_type"})
_STANDARD_ATTRIBUTES = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "taskName",
}
# Libraries whose routine records contain statement parameters, URLs or payloads: only warnings and errors pass.
_QUIET_BELOW_WARNING = ("sqlalchemy.engine", "httpx", "httpcore", "multipart", "urllib3")

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), "[REDACTED-TOKEN]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+@"), r"\1" + REDACTED + "@"),
    (
        re.compile(
            r"""(?ix)\b(password|passwd|pwd|secret|client_secret|token|access_token|api[_-]?key|authorization)\b
                (["']?\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s,;&]+)"""
        ),
        r"\1\2" + REDACTED,
    ),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[REDACTED-EMAIL]"),
    (re.compile(r"\bSYN-[A-Za-z0-9_-]+"), "[REDACTED-PATIENT]"),
    (re.compile(r"(/[\w./~%-]*)\?[^\s\"']+"), r"\1?" + REDACTED),
)


def redact(text: str, extra_patterns: Iterable[re.Pattern[str]] = ()) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    for pattern in extra_patterns:
        text = pattern.sub("[REDACTED-CUSTOM]", text)
    return text


def sanitize_attributes(attributes: Mapping[str, Any], allowed: Iterable[str]) -> dict[str, Any]:
    """Trace-span attributes: only allowlisted keys survive, and string values are redacted."""
    keep = frozenset(allowed)
    return {k: redact(v) if isinstance(v, str) else v for k, v in attributes.items() if k in keep}


def safe_traceback(exc_type: type[BaseException], tb: TracebackType | None) -> str:
    """Frames and the exception type, without the message (messages can quote case content)."""
    frames = "".join(traceback.format_tb(tb)) if tb is not None else ""
    return f"Traceback (most recent call last):\n{frames}{exc_type.__name__}: <message omitted>"


class RedactingFilter(logging.Filter):
    """Apply to every handler that writes logs anywhere (see `observability/logging.py`)."""

    def __init__(self, extra_patterns: Iterable[re.Pattern[str]] = ()) -> None:
        super().__init__()
        self._extra = tuple(extra_patterns)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING and record.name.startswith(_QUIET_BELOW_WARNING):
            return False
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg, record.args = redact(message, self._extra), ()
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, _, tb = record.exc_info
            record.error_type = exc_type.__name__
            record.exc_text = safe_traceback(exc_type, tb)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text, self._extra)
        for name in [n for n in vars(record) if n not in _STANDARD_ATTRIBUTES and n not in ALLOWED_EXTRA]:
            delattr(record, name)
        return True
