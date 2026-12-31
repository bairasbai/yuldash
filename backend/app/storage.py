"""Абстракция хранилища медиа Юлдаша: локальный диск (по умолчанию) или S3.

Зачем: фото машин/документов/чеков раньше лежали ТОЛЬКО на диске сервера —
при переезде/масштабировании (несколько воркеров, новый сервер) файлы терялись.
Здесь единая точка «сохранить/прочитать/удалить/отдать» — а КУДА (диск или облако)
решает конфиг.

Правила:
- Без ключей S3 → локальный диск, поведение 1:1 как раньше (полный фолбэк, прод не ломается).
- S3-совместимое хранилище (Timeweb/VK Cloud/Selectel/AWS) — endpoint и ключи из .env,
  секреты НЕ в git. boto3 импортируется лениво: без S3-конфига он на рантайме не нужен.
- Ключ (`key`) — путь внутри хранилища: `voice/<файл>`, `chat/<файл>` (публичные),
  `docs/<файл>` (приватные документы водителя, 152-ФЗ).

Внешние URL приложения (`/media/...`, `/secure/docs/...`) НЕ меняются: загрузка по-прежнему
возвращает стабильный app-URL (см. services.public_media_url/secure_docs_url).
При S3 маршруты /secure/carphoto и /secure/evidence отдают изображение с адреса API,
остальная выдача использует подписанные URL. Ссылки в БД и проверки прав сохраняются.
"""
from __future__ import annotations

import io
import os
from abc import ABC, abstractmethod
from typing import BinaryIO

from .config import settings
from .services import (MEDIA_DIR, PRIVATE_DIR, public_media_url, secure_carphoto_url,
                       secure_docs_url, secure_evidence_url)

# Первый сегмент ключа, который считается приватным (лежит вне публичного /media).
PRIVATE_AREAS = {"docs", "evidence", "carphoto"}


class StorageError(Exception):
    """Хранилище недоступно (напр. S3 отвалился/таймаут). Роутеры ловят и отдают мягкую 503,
    а не 500 — чтобы сбой провайдера не выглядел как краш при отправке фото/голоса/документов."""


def _sanitize(key: str) -> list[str]:
    """Ключ → безопасные сегменты пути (анти path-traversal). Пустое/'.'/'..' выкидываем."""
    parts = [p for p in (key or "").split("/") if p not in ("", ".", "..")]
    if not parts:
        raise ValueError("Пустой ключ хранилища")
    return parts


def _is_private(key: str) -> bool:
    return _sanitize(key)[0] in PRIVATE_AREAS


class Storage(ABC):
    """Единый контракт хранилища. Реализации: LocalStorage, S3Storage."""

    #: True — файлы лежат в облаке.
    is_remote: bool = False

    @abstractmethod
    def save(self, key: str, data: bytes) -> None:
        """Записать байты по ключу (перезаписывает)."""

    @abstractmethod
    def load(self, key: str) -> bytes:
        """Прочитать байты. Нет объекта → FileNotFoundError."""

    def open(self, key: str) -> BinaryIO:
        """Открыть чтение объекта. Поток закрывает вызывающий."""
        return io.BytesIO(self.load(key))

    @abstractmethod
    def exists(self, key: str) -> bool:
        ...

    @abstractmethod
    def delete(self, key: str) -> None:
        """Удалить (best-effort: отсутствие объекта — не ошибка)."""

    def iter_old(self, prefixes: list[str], older_than_ts: float):
        """Итерировать (key, size_bytes) объектов старше older_than_ts под указанными
        префиксами — для ретеншен-чистки. БЕЗ удаления: удаляет вызывающий через delete()
        (уважая dry-run). Работает и с приватными областями (evidence): что именно чистить,
        решает `cleanup._clean_media` по списку живых ссылок, а не хранилище. Не abstractmethod —
        чтобы частичные/тестовые реализации Storage не ломались; по умолчанию перечислять нечего."""
        return iter(())

    def iter_owned(self, areas: list[str], user_id: int):
        """Ключи файлов, которые загрузил ЭТОТ человек. Имя даёт сервер: `{user_id}_{uuid}.{ext}`.

        Нужен удалению аккаунта. Каскад по БД находит только те снимки, ссылка на которые
        где-то сохранена (документы, споры, доставки). Файл, который человек загрузил и
        передумал прикладывать, не значится нигде — и переживал удаление аккаунта, а уходил
        лишь ночной чисткой через месяц (аудит 2026-08-08, волна 15).

        По умолчанию нечего перечислять — чтобы частичные реализации Storage не ломались.
        """
        return iter(())

    @abstractmethod
    def url(self, key: str) -> str:
        """URL, по которому клиент реально забирает файл.

        Локально — стабильный app-URL (его отдаёт StaticFiles/FileResponse).
        S3 — подписанный (presigned) URL объекта с коротким TTL.
        """


class LocalStorage(Storage):
    """Диск сервера (поведение как до абстракции). Публичные ключи → MEDIA_DIR,
    приватные (`docs/`) → PRIVATE_DIR."""

    is_remote = False

    def _path(self, key: str) -> str:
        parts = _sanitize(key)
        base = PRIVATE_DIR if parts[0] in PRIVATE_AREAS else MEDIA_DIR
        return os.path.join(base, *parts)

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def load(self, key: str) -> bytes:
        with open(self._path(key), "rb") as f:
            return f.read()

    def exists(self, key: str) -> bool:
        return os.path.isfile(self._path(key))

    def delete(self, key: str) -> None:
        try:
            path = self._path(key)
        except ValueError:
            return
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    def iter_old(self, prefixes: list[str], older_than_ts: float):
        for prefix in prefixes:
            # Базовый каталог — по тому же правилу, что в `_path`: приватные области лежат
            # отдельно от публичных. Раньше здесь стоял жёсткий MEDIA_DIR, и обход приватных
            # префиксов молча не находил НИЧЕГО: файл есть, а чистка его не видит
            # (аудит 2026-08-08, волна 11 — из-за этого фото доказательств копились вечно).
            base = PRIVATE_DIR if prefix in PRIVATE_AREAS else MEDIA_DIR
            d = os.path.join(base, prefix)
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                path = os.path.join(d, name)
                try:
                    if os.path.isfile(path) and os.path.getmtime(path) < older_than_ts:
                        yield (f"{prefix}/{name}", os.path.getsize(path))
                except OSError:
                    pass

    def iter_owned(self, areas: list[str], user_id: int):
        want = f"{user_id}_"
        for area in areas:
            base = PRIVATE_DIR if area in PRIVATE_AREAS else MEDIA_DIR
            d = os.path.join(base, area)
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if name.startswith(want) and os.path.isfile(os.path.join(d, name)):
                    yield f"{area}/{name}"

    def url(self, key: str) -> str:
        # Локально файлы отдаёт StaticFiles(/media) и /secure/{docs,evidence} — метод для симметрии.
        if _is_private(key):
            parts = _sanitize(key)
            if parts[0] == "evidence":
                return secure_evidence_url(parts[-1])
            if parts[0] == "carphoto":
                return secure_carphoto_url(parts[-1])
            return secure_docs_url(parts[-1])
        return public_media_url("/".join(_sanitize(key)))


class S3Storage(Storage):
    """S3-совместимое хранилище (boto3). Endpoint/регион/бакет/ключи — из .env.

    `client` можно передать явно (для тестов — мок boto3-клиента, реального S3 в CI нет).
    По умолчанию собираем boto3-клиент лениво из настроек."""

    is_remote = True

    def __init__(
        self,
        *,
        bucket: str,
        client=None,
        endpoint_url: str = "",
        region: str = "",
        access_key: str = "",
        secret_key: str = "",
        signed_ttl: int = 3600,
    ) -> None:
        if not bucket:
            raise ValueError("S3Storage: не задан бакет (S3_BUCKET)")
        self.bucket = bucket
        self.signed_ttl = signed_ttl
        if client is None:
            import boto3  # ленивый импорт: без S3-конфига boto3 на рантайме не нужен
            from botocore.config import Config
            # Таймауты + лимит ретраев: без них дефолт botocore = 60с × попытки, и зависший
            # провайдер (Timeweb/VK Cloud) держал бы поток воркера до минуты.
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region or None,
                aws_access_key_id=access_key or None,
                aws_secret_access_key=secret_key or None,
                config=Config(connect_timeout=3, read_timeout=5,
                              retries={"max_attempts": 2, "mode": "standard"}),
            )
        self.client = client

    @staticmethod
    def _key(key: str) -> str:
        return "/".join(_sanitize(key))

    def save(self, key: str, data: bytes) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._key(key), Body=data)
        except Exception as e:  # boto3 ClientError/EndpointConnectionError → S3 недоступен, не 500
            raise StorageError(str(e)) from e

    def load(self, key: str) -> bytes:
        try:
            resp = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
            return resp["Body"].read()          # .read() тоже под try — обрыв чтения не 500
        except Exception as e:  # NoSuchKey → «нет файла»; прочее (таймаут/5xx) → StorageError (503, не 500)
            if _is_not_found(e):
                raise FileNotFoundError(key) from e
            raise StorageError(str(e)) from e

    def open(self, key: str) -> BinaryIO:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"]
        except Exception as exc:
            if _is_not_found(exc):
                raise FileNotFoundError(key) from None
            raise StorageError("Could not open stored object") from None

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except Exception as e:
            if _is_not_found(e):
                return False
            raise StorageError(str(e)) from e   # флап S3 на чтении → 503, не поток 500 + спам-алертов

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        except Exception:
            pass  # best-effort, как и на диске

    def iter_owned(self, areas: list[str], user_id: int):
        # То же для облака: перечисляем по префиксу ключа `{area}/{user_id}_`.
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for area in areas:
                for page in paginator.paginate(Bucket=self.bucket, Prefix=f"{area}/{user_id}_"):
                    for obj in page.get("Contents", []):
                        yield obj["Key"]
        except Exception:           # список не отдался — удаление аккаунта важнее, идём дальше
            return

    def iter_old(self, prefixes: list[str], older_than_ts: float):
        # Сметаем ретеншеном и облако: без этого при S3 старые фото/голос оставались бы в бакете
        # навсегда (счёт растёт). Пагинатор — на случай >1000 объектов под префиксом.
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for prefix in prefixes:
                for page in paginator.paginate(Bucket=self.bucket, Prefix=f"{prefix}/"):
                    for obj in page.get("Contents", []):
                        lm = obj.get("LastModified")
                        ts = lm.timestamp() if lm is not None else 0.0
                        if ts < older_than_ts:
                            yield (obj["Key"], obj.get("Size", 0))
        except Exception as e:      # S3 недоступен/список упал → чистка медиа пропускается, не крашится
            raise StorageError(str(e)) from e

    def url(self, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": self._key(key)},
            ExpiresIn=self.signed_ttl,
        )


def _is_not_found(exc: Exception) -> bool:
    """boto3 ClientError с кодом 404/NoSuchKey → объект отсутствует."""
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        err = resp.get("Error", {})
        if str(err.get("Code")) in ("404", "NoSuchKey", "NotFound"):
            return True
        if str(resp.get("ResponseMetadata", {}).get("HTTPStatusCode")) == "404":
            return True
    return False


# ----------------------------- Фабрика (синглтон) -----------------------------
_storage: Storage | None = None


def _build_storage() -> Storage:
    if settings.storage_is_s3:
        return S3Storage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            signed_ttl=settings.s3_signed_url_ttl,
        )
    return LocalStorage()


def get_storage() -> Storage:
    """Текущее хранилище (по конфигу). Кэшируется на процесс."""
    global _storage
    if _storage is None:
        _storage = _build_storage()
    return _storage


def reset_storage(storage: Storage | None = None) -> None:
    """Сбросить/подменить синглтон (для тестов)."""
    global _storage
    _storage = storage
