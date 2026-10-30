from jeevora.domain.errors import ApiError
from jeevora.infrastructure.models import CaseRecord


def require_version(c: CaseRecord, expected: int | None) -> None:
    if expected is None or expected != c.version:
        raise ApiError.conflict(
            "STALE_VERSION",
            f"The case changed since it was loaded (expected version {expected}, current {c.version})",
        )


def require_open(c: CaseRecord) -> None:
    if c.is_closed:
        raise ApiError.rule("CASE_CLOSED", "The case is closed")


def require_text(value: str | None, field: str) -> str:
    if value is None or not value.strip():
        raise ApiError.bad_request("VALIDATION_FAILED", f"{field} is required")
    return value.strip()
