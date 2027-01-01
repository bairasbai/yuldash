"""Выдача приватного изображения после проверки прав в маршруте."""

from collections.abc import Iterator
from typing import BinaryIO

from fastapi.responses import FileResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from .errors import herr
from .services import _detect_image_ext
from .storage import Storage, StorageError

_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_IMAGE_TYPES = {
    "jpg": "image/jpeg", "png": "image/png", "webp": "image/webp",
    "gif": "image/gif", "heic": "image/heic",
}
_CHUNK_SIZE = 64 * 1024


class _PrivateImageStream(StreamingResponse):
    def __init__(self, body: BinaryIO, prefix: bytes, media_type: str):
        self._body = body
        super().__init__(self._chunks(prefix), media_type=media_type, headers=_PRIVATE_HEADERS)

    def _chunks(self, prefix: bytes) -> Iterator[bytes]:
        yield prefix
        try:
            while chunk := self._body.read(_CHUNK_SIZE):
                yield chunk
        except Exception:
            raise StorageError("Private image transfer interrupted") from None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._body.close()


def private_image_response(storage: Storage, key: str, local_path: str) -> FileResponse | StreamingResponse:
    if not storage.is_remote:
        if not storage.exists(key):
            raise herr(404, "Файл не найден", "Файл табылманы")
        return FileResponse(local_path, headers=_PRIVATE_HEADERS)

    try:
        body = storage.open(key)
    except FileNotFoundError:
        raise herr(404, "Файл не найден", "Файл табылманы") from None

    prefix = b""
    try:
        while len(prefix) < 12:
            chunk = body.read(12 - len(prefix))
            if not chunk:
                break
            prefix += chunk
    except Exception:
        body.close()
        raise StorageError("Could not read private image") from None

    image_type = _IMAGE_TYPES.get(_detect_image_ext(prefix) or "")
    if image_type is None:
        body.close()
        raise herr(415, "Не удалось открыть изображение", "Һүрәтте асып булманы")
    return _PrivateImageStream(body, prefix, image_type)
