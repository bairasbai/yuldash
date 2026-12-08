"""Recover photo and voice uploads after a failed or lost storage response."""
from datetime import timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from fastapi.security import HTTPAuthorizationCredentials
from sqlmodel import Session, select

from .config import settings
from .errors import herr
from .idempotency import REPLAY_HOURS
from .models import ChatMediaUpload
from .security import lock_authenticated_user
from .services import enforce_upload_quota
from .storage import StorageError, get_storage
from .timeutil import utcnow


def chat_media_retry_enabled() -> bool:
    return settings.rideshare_enabled and settings.rideshare_chat_media_retry_enabled


def store_chat_media(
    session: Session,
    credentials: HTTPAuthorizationCredentials,
    area: Literal["chat", "voice"],
    key: str,
    data: bytes,
    extension: str,
) -> str:
    # Match the encoding after standard upload validation and metadata removal.
    content_hash = sha256(data).digest()
    fingerprint = sha256(extension.encode("ascii") + b"\x00" + content_hash).hexdigest()

    # Recheck the login under the same lock as logout and account deletion.
    session.rollback()
    user, _ = lock_authenticated_user(credentials, session)
    query = select(ChatMediaUpload).where(
        ChatMediaUpload.user_id == user.id,
        ChatMediaUpload.area == area,
        ChatMediaUpload.request_key == key,
    )
    reservation = session.exec(query).one_or_none()
    if reservation is None:
        enforce_upload_quota(session, user.id, commit=False)
        session.add(ChatMediaUpload(
            user_id=user.id, area=area, request_key=key,
            name=f"{user.id}_{uuid4().hex}.{extension}", payload_hash=fingerprint,
        ))
    session.commit()

    # The address must survive a lost PUT response. Reacquire the lock before
    # touching storage so a deleted account cannot acquire a late file.
    lock_authenticated_user(credentials, session)
    reservation = session.exec(query).one()
    if reservation.created_at <= utcnow() - timedelta(hours=REPLAY_HOURS):
        raise herr(409, "Срок повтора истёк. Прикрепи файл заново.",
                   "Ҡабатлау ваҡыты үтте. Файлды яңынан беркет.", code="chat_media_upload_expired")
    if reservation.payload_hash != fingerprint:
        raise herr(409, "Файл изменился. Прикрепи его заново.",
                   "Файл үҙгәрҙе. Уны яңынан беркет.", code="idempotency_key_reused")

    path = f"{area}/{reservation.name}"
    storage = get_storage()
    try:
        existing = storage.load(path) if storage.exists(path) else None
    except FileNotFoundError:
        existing = None
    except OSError as exc:
        raise StorageError(type(exc).__name__) from exc
    if existing is None or sha256(existing).digest() != content_hash:
        try:
            storage.save(path, data)
        except OSError as exc:
            raise StorageError(type(exc).__name__) from exc
    session.commit()
    return path
