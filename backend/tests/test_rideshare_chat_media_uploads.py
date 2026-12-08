import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import chat_media_uploads, storage
from app.config import settings
from app.db import engine
from app.models import ChatMediaUpload, UploadEvent
from app.timeutil import utcnow
from test_storage import FakeS3Client


PHOTO = b"\x89PNG\r\n\x1a\nfirst-photo"
VOICE = b"\x00\x01\x02audio-bytes"
PHOTO_COMMAND = "/upload/chat-photo/commands/v1"
VOICE_COMMAND = "/voice/commands/v1"
CAPABILITIES = "/upload/chat-media/capabilities"


class FailingS3(FakeS3Client):
    put_failure = None
    read_failure = None

    def put_object(self, Bucket, Key, Body):
        failure, self.put_failure = self.put_failure, None
        if failure == "before":
            raise TimeoutError("synthetic pre-write timeout")
        super().put_object(Bucket, Key, Body)
        if failure == "after":
            raise TimeoutError("synthetic lost write response")

    def head_object(self, Bucket, Key):
        if self.read_failure == "head":
            raise TimeoutError("synthetic HEAD timeout")
        return super().head_object(Bucket, Key)

    def get_object(self, Bucket, Key):
        if self.read_failure == "get":
            raise TimeoutError("synthetic GET timeout")
        return super().get_object(Bucket, Key)


@pytest.fixture
def fake_store(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    monkeypatch.setattr(settings, "rideshare_chat_media_retry_enabled", True)
    fake = FailingS3()
    storage.reset_storage(storage.S3Storage(bucket="synthetic-chat", client=fake))
    yield fake
    storage.reset_storage(None)


def _headers(owner, key=None):
    return {**owner["auth"], "Idempotency-Key": key or uuid4().hex}


def _upload(client, headers, data=PHOTO, path=PHOTO_COMMAND):
    return client.post(path, headers=headers, files={"file": ("photo.png", data, "image/png")})


def _records(owner):
    with Session(engine) as session:
        reservations = session.exec(select(ChatMediaUpload).where(ChatMediaUpload.user_id == owner["id"])).all()
        quota = session.exec(select(UploadEvent).where(UploadEvent.user_id == owner["id"])).all()
        return reservations, quota


@pytest.mark.parametrize("failure", ["before", "after"])
def test_retry_reserves_one_name_and_charges_once(client, user_factory, fake_store, monkeypatch, failure):
    monkeypatch.setattr(settings, "max_uploads_per_day", 1)
    owner = user_factory()
    headers = _headers(owner)
    fake_store.put_failure = failure
    failed = _upload(client, headers)
    assert failed.status_code == 503
    first, quota = _records(owner)
    assert len(first) == len(quota) == 1
    assert len(fake_store.objects) == int(failure == "after")

    saved = client.post(PHOTO_COMMAND, headers=headers, json={
        "photo_b64": base64.b64encode(PHOTO).decode(), "ext": "png",
    })
    replayed = _upload(client, headers)
    assert saved.status_code == replayed.status_code == 200
    assert saved.json() == replayed.json()
    assert saved.json()["url"].endswith("/chat/" + first[0].name)
    assert list(fake_store.objects.values()) == [PHOTO]
    assert sum(call[0] == "put" for call in fake_store.calls) == 1
    assert _upload(client, _headers(owner)).status_code == 429
    reservations, quota = _records(owner)
    assert len(reservations) == len(quota) == 1


@pytest.mark.parametrize("operation", ["head", "get"])
def test_uncertain_read_can_retry_without_overwriting(client, user_factory, fake_store, operation):
    headers = _headers(user_factory())
    first = _upload(client, headers)
    assert first.status_code == 200
    fake_store.read_failure = operation
    assert _upload(client, headers).status_code == 503
    assert sum(call[0] == "put" for call in fake_store.calls) == 1
    fake_store.read_failure = None
    assert _upload(client, headers).json() == first.json()


def test_changed_payload_owner_and_media_kind(client, user_factory, fake_store):
    owner, other = user_factory(), user_factory()
    headers = _headers(owner)
    first = _upload(client, headers)
    assert first.status_code == 200
    conflict = _upload(client, headers, PHOTO + b"changed")
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_key_reused"

    separate = _upload(client, _headers(other, headers["Idempotency-Key"]))
    voice = client.post(VOICE_COMMAND, headers=headers, files={"file": ("note.m4a", VOICE, "audio/mp4")})
    repeated_voice = client.post(VOICE_COMMAND, headers=headers, json={
        "audio_b64": base64.b64encode(VOICE).decode(), "ext": "m4a",
    })
    assert separate.status_code == voice.status_code == repeated_voice.status_code == 200
    assert repeated_voice.json() == voice.json()
    assert len({first.json()["url"], separate.json()["url"], voice.json()["url"]}) == 3
    assert len(fake_store.objects) == 3


def test_gate_key_and_legacy_upload(client, user_factory, fake_store, monkeypatch):
    owner = user_factory()
    headers = _headers(owner)
    assert client.get(CAPABILITIES).json() == {"retry_v1": True}
    assert _upload(client, owner["auth"]).status_code == 422
    monkeypatch.setattr(settings, "rideshare_chat_media_retry_enabled", False)
    assert client.get(CAPABILITIES).json() == {"retry_v1": False}
    assert _upload(client, headers).status_code == 409
    monkeypatch.setattr(settings, "rideshare_chat_media_retry_enabled", True)
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    assert client.get(CAPABILITIES).json() == {"retry_v1": False}
    assert _upload(client, headers).status_code == 409
    assert _records(owner) == ([], [])
    assert _upload(client, owner["auth"], path="/upload/chat-photo").status_code == 200
    assert _records(owner)[0] == []


def test_expired_intent_cannot_restore_cleaned_attachment(client, user_factory, fake_store):
    owner = user_factory()
    headers = _headers(owner)
    assert _upload(client, headers).status_code == 200
    with Session(engine) as session:
        receipt = session.exec(select(ChatMediaUpload).where(ChatMediaUpload.user_id == owner["id"])).one()
        receipt.created_at = utcnow() - timedelta(hours=chat_media_uploads.REPLAY_HOURS)
        session.commit()
    fake_store.objects.clear()
    response = _upload(client, headers)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "chat_media_upload_expired"
    assert not fake_store.objects
    assert len(_records(owner)[1]) == 1


def test_partial_local_file_is_repaired_at_same_url(client, user_factory, fake_store, monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "MEDIA_DIR", str(tmp_path))
    local = storage.LocalStorage()
    storage.reset_storage(local)
    owner = user_factory()
    headers = _headers(owner)
    first = _upload(client, headers)
    assert first.status_code == 200
    reservation = _records(owner)[0][0]
    path = tmp_path / "chat" / reservation.name
    path.write_bytes(PHOTO[:5])
    assert _upload(client, headers).json() == first.json()
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == PHOTO


@pytest.mark.parametrize("changed", [False, True])
def test_concurrent_commands_share_the_reservation(client, user_factory, fake_store, changed):
    owner = user_factory()
    headers = _headers(owner)
    barrier = Barrier(2, timeout=10)

    def submit(data):
        barrier.wait()
        return _upload(client, headers, data)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(submit, PHOTO)
        second = workers.submit(submit, PHOTO + b"changed" if changed else PHOTO)
        outcomes = [first.result(timeout=20), second.result(timeout=20)]

    assert sorted(outcome.status_code for outcome in outcomes) == ([200, 409] if changed else [200, 200])
    if not changed:
        assert outcomes[0].json() == outcomes[1].json()
    reservations, quota = _records(owner)
    assert len(reservations) == len(quota) == len(fake_store.objects) == 1
    assert sum(call[0] == "put" for call in fake_store.calls) == 1


@pytest.mark.parametrize("account_action", ["/me/delete", "/auth/logout"])
def test_closed_account_or_session_cannot_finish_reserved_upload(
    client, user_factory, fake_store, monkeypatch, account_action,
):
    owner = user_factory()
    headers = _headers(owner)
    committed = Event()
    resume = Event()
    real_lock = chat_media_uploads.lock_authenticated_user
    calls = 0

    def pause_before_second_transaction(credentials, session):
        nonlocal calls
        calls += 1
        if calls == 2:
            committed.set()
            assert resume.wait(timeout=12)
        return real_lock(credentials, session)

    monkeypatch.setattr(chat_media_uploads, "lock_authenticated_user", pause_before_second_transaction)
    with ThreadPoolExecutor(max_workers=1) as workers:
        uploading = workers.submit(_upload, client, headers)
        try:
            assert committed.wait(timeout=12)
            result = client.post(account_action, headers=owner["auth"])
            assert result.status_code == 200, result.json()
        finally:
            resume.set()
        assert uploading.result(timeout=20).status_code == 401
    assert not fake_store.objects
    assert _upload(client, headers).status_code == 401
    if account_action == "/me/delete":
        assert _records(owner) == ([], [])
