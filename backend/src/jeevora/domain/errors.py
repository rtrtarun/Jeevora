from typing import Any


class ApiError(Exception):
    """Application error with a stable, non-sensitive code and the HTTP status it maps to."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers

    @classmethod
    def not_found(cls, what: str) -> "ApiError":
        return cls(404, "NOT_FOUND", f"{what} not found")

    @classmethod
    def conflict(cls, code: str, message: str) -> "ApiError":
        return cls(409, code, message)

    @classmethod
    def rule(cls, code: str, message: str, details: dict[str, Any] | None = None) -> "ApiError":
        return cls(422, code, message, details)

    @classmethod
    def forbidden(cls, message: str) -> "ApiError":
        return cls(403, "FORBIDDEN", message)

    @classmethod
    def rate_limited(cls, retry_after_seconds: int) -> "ApiError":
        return cls(
            429,
            "RATE_LIMITED",
            "Too many requests; slow down and retry later",
            headers={"Retry-After": str(retry_after_seconds)},
        )

    @classmethod
    def bad_request(cls, code: str, message: str) -> "ApiError":
        return cls(400, code, message)
