"""Keep versioned payout tokens separate from the ordinary driver profile."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from sqlmodel import Session

from .models import User, UserRole
from .rideshare_bank_models import RideshareBankRecipient, RideshareBankRecipientSetup
from .security import lock_refresh_user
from .timeutil import utcnow


BANK_RECIPIENT_RECEIPT_WINDOW = timedelta(hours=24)


class BankRecipientUnavailable(ValueError):
    """The driver or the exact confirmed recipient is no longer available."""


@dataclass(frozen=True)
class BankRecipientScope:
    test_mode: bool
    provider_account_id: str | None

    def envelope_prefix(self, user_id: int, version: str) -> bytes:
        binding = json.dumps([user_id, version, self.test_mode, self.provider_account_id], separators=(",", ":"))
        return b"rideshare-recipient-v1\0" + binding.encode("ascii") + b"\0"


@dataclass(frozen=True)
class BankRecipientState:
    version: str
    configured: bool
    updated_at: datetime


def _state(recipient: RideshareBankRecipient) -> BankRecipientState:
    return BankRecipientState(recipient.version, recipient.token_ciphertext is not None, recipient.updated_at)


def _open(cipher: Fernet, scope: BankRecipientScope, recipient: RideshareBankRecipient) -> str:
    ciphertext = recipient.token_ciphertext
    if ciphertext is None:
        raise BankRecipientUnavailable("Bank payout recipient requires confirmation")
    prefix = scope.envelope_prefix(recipient.user_id, recipient.version)
    try:
        envelope = cipher.decrypt(ciphertext)
        if not envelope.startswith(prefix) or len(envelope) == len(prefix):
            raise BankRecipientUnavailable("Bank payout recipient requires confirmation")
        return envelope[len(prefix):].decode("utf-8")
    except (InvalidToken, UnicodeDecodeError):
        raise BankRecipientUnavailable("Bank payout token cannot be read") from None


def recipient_matches_scope(cipher: Fernet, scope: BankRecipientScope, recipient: RideshareBankRecipient) -> bool:
    try:
        _open(cipher, scope, recipient)
    except BankRecipientUnavailable:
        return False
    return True


def _lock_driver(session: Session, user_id: int) -> None:
    driver = lock_refresh_user(session, user_id)
    if driver is None or driver.role != UserRole.driver:
        raise BankRecipientUnavailable("Bank payout recipient is unavailable")


def save_bank_recipient(session: Session, user_id: int, token: str | None, *, expected_version: str | None,
                        cipher: Fernet | None = None, scope: BankRecipientScope | None = None) -> BankRecipientState | None:
    """Write the authenticated driver's confirmed token or revoke it. The caller commits."""
    if token is not None and (not isinstance(token, str) or not 0 < len(token) <= 2048 or
                              token.isdecimal() or any(char.isspace() or ord(char) < 32 for char in token)):
        raise ValueError("Invalid bank payout token")
    if token is not None and (cipher is None or scope is None):
        raise BankRecipientUnavailable("Bank payout recipient binding is unavailable")
    _lock_driver(session, user_id)
    current = session.get(RideshareBankRecipient, user_id, populate_existing=True)
    ciphertext = current.token_ciphertext if current is not None else None
    if token is None and ciphertext is None:
        return _state(current) if current is not None else None
    if (current.version if current is not None else None) != expected_version:
        raise BankRecipientUnavailable("Bank payout recipient version has changed")

    if current is None:
        current = RideshareBankRecipient(user_id=user_id)
    else:
        current.version = uuid4().hex
        current.updated_at = utcnow()
    current.token_ciphertext = (
        cipher.encrypt(scope.envelope_prefix(user_id, current.version) + token.encode("utf-8"))
        if token is not None else None
    )
    session.add(current)
    session.flush()
    return _state(current)


def bank_recipient_token(session: Session, user_id: int, confirmed_version: str, *,
                         cipher: Fernet, scope: BankRecipientScope, consent_at: datetime | None = None) -> str:
    """Resolve the confirmed version and hold the driver lock until the snapshot commits."""
    _lock_driver(session, user_id)
    recipient = session.get(RideshareBankRecipient, user_id, populate_existing=True)
    if (recipient is None or recipient.version != confirmed_version or recipient.token_ciphertext is None
            or (consent_at is not None and consent_at < recipient.updated_at)):
        raise BankRecipientUnavailable("Bank payout recipient requires confirmation")
    return _open(cipher, scope, recipient)


_WIDGET_TICKET_PREFIX = b"rideshare-recipient-widget-ticket-v1\0"
_WIDGET_TOKEN_PREFIX = b"rideshare-recipient-widget-token-v1\0"
_VERIFIED_WIDGET_TICKET_PREFIX = b"rideshare-recipient-verified-widget-ticket-v1\0"


@dataclass(frozen=True)
class WidgetLogin:
    user_id: int
    sid: str = field(repr=False)
    auth_epoch: int
    valid_from: str | None

    @classmethod
    def current(cls, user: User, sid: str) -> "WidgetLogin":
        valid_from = user.tokens_valid_from.isoformat() if user.tokens_valid_from else None
        return cls(user.id, sid, user.auth_epoch, valid_from)

    def issue_widget_ticket(self, cipher: Fernet, setup_id: str, *, verified_shop: bool = False) -> str:
        payload = json.dumps([setup_id, self.user_id, self.sid, self.auth_epoch, self.valid_from],
                             separators=(",", ":")).encode("ascii")
        prefix = _VERIFIED_WIDGET_TICKET_PREFIX if verified_shop else _WIDGET_TICKET_PREFIX
        return cipher.encrypt(prefix + payload).decode("ascii")


def read_widget_ticket(cipher: Fernet, setup_id: str, ticket: str, lifetime: timedelta, *,
                       verified_shop: bool = False) -> WidgetLogin | None:
    prefix = _VERIFIED_WIDGET_TICKET_PREFIX if verified_shop else _WIDGET_TICKET_PREFIX
    try:
        data = cipher.decrypt(ticket.encode("ascii"), ttl=int(lifetime.total_seconds()))
        if not data.startswith(prefix):
            return None
        target, user_id, sid, epoch, valid_from = json.loads(data[len(prefix):])
        if (target != setup_id or type(user_id) is not int or user_id <= 0 or
                not isinstance(sid, str) or len(sid) != 64 or type(epoch) is not int or
                (valid_from is not None and not isinstance(valid_from, str))):
            return None
        return WidgetLogin(user_id, sid, epoch, valid_from)
    except (InvalidToken, ValueError, TypeError):
        return None


def _widget_token_prefix(attempt: RideshareBankRecipientSetup) -> bytes:
    return _WIDGET_TOKEN_PREFIX + attempt.id.encode("ascii") + b"\0"


def seal_widget_token(cipher: Fernet, attempt: RideshareBankRecipientSetup, token: str) -> bytes:
    return cipher.encrypt(_widget_token_prefix(attempt) + token.encode("utf-8"))


def open_widget_token(cipher: Fernet, attempt: RideshareBankRecipientSetup) -> str:
    prefix = _widget_token_prefix(attempt)
    if attempt.widget_token_ciphertext is not None:
        try:
            data = cipher.decrypt(attempt.widget_token_ciphertext)
            if data.startswith(prefix) and len(data) > len(prefix):
                return data[len(prefix):].decode("utf-8")
        except (InvalidToken, UnicodeDecodeError):
            pass
    raise BankRecipientUnavailable("Captured payout token is unavailable")
