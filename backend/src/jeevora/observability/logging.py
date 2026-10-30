import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

from jeevora.observability.correlation import current_correlation_id
from jeevora.observability.redaction import RedactingFilter

_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class _CorrelationFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = current_correlation_id() or "-"
        return True


class _JsonFormatter(logging.Formatter):
    """Emits a fixed set of fields. Anything else on the record never reaches the output."""

    def __init__(self, environment: str) -> None:
        super().__init__()
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "severity": record.levelname,
            "service": "jeevora-api",
            "environment": self.environment,
            "correlationId": getattr(record, "correlation_id", "-"),
            "logger": record.name,
            "message": record.getMessage(),
        }
        # The redacting filter replaces exc_info by the exception type: messages may quote case content.
        error_type = getattr(record, "error_type", None)
        if error_type is None and record.exc_info and record.exc_info[0] is not None:
            error_type = record.exc_info[0].__name__
        if error_type:
            payload["errorType"] = error_type
        return json.dumps(payload)


def configure_logging(level: str, fmt: str, environment: str, stream: TextIO | None = None) -> None:
    """One handler for the root logger and for uvicorn's own loggers, all behind the redacting filter."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.addFilter(_CorrelationFilter())
    handler.addFilter(RedactingFilter())
    if fmt == "json":
        handler.setFormatter(_JsonFormatter(environment))
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)5s [cid=%(correlation_id)s] %(name)s: %(message)s")
        )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # uvicorn installs its own handlers (the access log carries URLs and query strings); route them through ours.
    for name in _UVICORN_LOGGERS:
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
