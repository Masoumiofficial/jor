"""Domain errors with stable, locale-translatable codes."""

from __future__ import annotations


class DomainError(Exception):
    def __init__(self, code: str, message_key: str | None = None, **params: object) -> None:
        super().__init__(code)
        self.code = code
        self.message_key = message_key or f"error.{code}"
        self.params = params


class ValidationError(DomainError):
    pass


class UnderageError(ValidationError):
    """Raised when a birth year proves the user is under 18."""

    def __init__(self) -> None:
        super().__init__("underage")
