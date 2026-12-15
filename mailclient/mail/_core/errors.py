"""Domain errors for Frappe Mailclient."""

from __future__ import annotations


class MailClientError(Exception):
    code: str = "MAILCLIENT_ERROR"
    http_status: int = 400

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, object] = details or {}


class ValidationError(MailClientError):
    code = "VALIDATION_ERROR"
    http_status = 400


class AccountAccessDeniedError(MailClientError):
    code = "ACCOUNT_ACCESS_DENIED"
    http_status = 403


class DocTypePermissionError(MailClientError):
    code = "DOCTYPE_PERMISSION_DENIED"
    http_status = 403


class PolicyDeniedError(MailClientError):
    code = "AGENT_POLICY_DENIED"
    http_status = 403


class HumanSealRequiredError(MailClientError):
    code = "HUMAN_SEAL_REQUIRED"
    http_status = 403


class SealMismatchError(MailClientError):
    code = "SEAL_MISMATCH"
    http_status = 409


class CollisionBlockedError(MailClientError):
    code = "COLLISION_BLOCKED"
    http_status = 409


class StaleRevisionError(MailClientError):
    code = "STALE_REVISION"
    http_status = 409


class UndoConflictError(MailClientError):
    code = "UNDO_CONFLICT"
    http_status = 409


class HandoffLeaseError(MailClientError):
    code = "HANDOFF_LEASE_INVALID"
    http_status = 409


class NotFoundError(MailClientError):
    code = "NOT_FOUND"
    http_status = 404


class TransactionLostError(Exception):
    """The database dropped the whole transaction; its caller must fail so the work is retried."""
