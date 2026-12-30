"""Фото не должно уносить координаты съёмки.

Почему это важнее, чем кажется. Человек фотографирует документы или посылку дома. В EXIF
снимка лежат координаты — то есть его домашний адрес. Фото документов уходит модератору,
фото посылки видит вторая сторона, аватар вообще скачивается по прямой ссылке кем угодно.
Один снимок «для профиля» превращается в «вот где я живу» (аудит 2026-08-08, волна 21).

Метаданные срезаются в ОДНОЙ точке — `services._validate_upload`, и только когда позвали с
`sniff_image=True`. Обе дороги (multipart и base64) сходятся туда же. Это правильно, но
держится на внимании: добавит кто-нибудь новую ручку с фото и не поставит флаг — координаты
поедут, и никто этого не заметит. Ни один тест такого не ловил.

Сторож проверяет две вещи: чистка реально срезает GPS, и ни одна загрузка КАРТИНКИ не идёт
мимо флага.
"""
from __future__ import annotations

import ast
import base64
import io
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app.config import settings
from app.imagemeta import strip_image_metadata
from app.services import read_upload


def _image_with_gps(image_format="JPEG") -> bytes:
    """Синтетическая фотография с GPS в EXIF.

    Собираем через Pillow (он уже есть в проекте): пишем GPS IFD и сохраняем.
    Сам `strip_image_metadata` намеренно написан БЕЗ Pillow — он режет сегменты руками,
    и проверять его чужой библиотекой правильно: она не разделяет его предположений.
    """
    PILImage = pytest.importorskip("PIL.Image", reason="нет Pillow — собрать фото с EXIF нечем")
    img = PILImage.new("RGB", (8, 8), (120, 200, 160))
    exif = img.getexif()
    gps = {
        1: "N", 2: (52.0, 32.0, 0.0),      # широта — Баймак
        3: "E", 4: (58.0, 19.0, 0.0),      # долгота
    }
    exif[0x8825] = gps                               # GPSInfo IFD
    buf = io.BytesIO()
    img.save(buf, format=image_format, exif=exif.tobytes())
    return buf.getvalue()


def _has_gps(data: bytes) -> bool:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        return bool(im.getexif().get_ifd(0x8825))


def test_координаты_съёмки_из_фото_вырезаются():
    data = _image_with_gps()
    assert _has_gps(data), "тест собрал фото БЕЗ GPS — проверять было бы нечего"
    cleaned = strip_image_metadata(data, "jpg")
    assert not _has_gps(cleaned), (
        "координаты съёмки остались в файле — фото документов или посылки унесёт домашний адрес"
    )


def test_чистка_не_портит_саму_картинку():
    """Режем служебные блоки, а не пиксели: фото после чистки должно открываться и не менять
    размер. Иначе «защита приватности» превратилась бы в порчу того, что человек прислал."""
    from PIL import Image

    cleaned = strip_image_metadata(_image_with_gps(), "jpg")
    with Image.open(io.BytesIO(cleaned)) as im:
        assert im.size == (8, 8), "чистка изменила изображение, а должна была тронуть только метаданные"


@pytest.fixture
def image_upload_client():
    app = FastAPI()

    @app.post("/photo")
    async def upload_photo(request: Request):
        data, ext = await read_upload(request, settings.image_ext_set, "jpg", "фото", sniff_image=True)
        media_type = "image/jpeg" if ext == "jpg" else f"image/{ext}"
        return Response(data, media_type=media_type)

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(("image_format", "media_type"), [
    ("JPEG", "image/jpeg"),
    ("PNG", "image/png"),
    ("WEBP", "image/webp"),
])
@pytest.mark.parametrize("transport", ["multipart", "json", "data-uri"])
def test_загрузка_фото_удаляет_gps(image_upload_client, image_format, media_type, transport):
    from PIL import Image

    photo = _image_with_gps(image_format)
    # Маленький снимок: пережатие пропускается, удаление GPS проверяется отдельно.
    assert _has_gps(photo), "в исходном синтетическом фото должны быть геометки"
    if transport == "multipart":
        response = image_upload_client.post("/photo", files={"file": ("photo.jpg", photo, media_type)})
    else:
        encoded = base64.b64encode(photo).decode("ascii")
        if transport == "data-uri":
            encoded = f"data:{media_type};base64,{encoded}"
        response = image_upload_client.post("/photo", json={"photo_b64": encoded, "ext": "jpg"})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == media_type
    assert not _has_gps(response.content)
    with Image.open(io.BytesIO(response.content)) as image:
        image.load()
        assert image.format == image_format
        assert image.size == (8, 8)


def _argument(call, position, name):
    if position < len(call.args):
        return call.args[position]
    return next((keyword.value for keyword in call.keywords if keyword.arg == name), None)


def _image_uploads_without_sniffing(source):
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        function = call.func
        if isinstance(function, ast.Name):
            name = function.id
        elif isinstance(function, ast.Attribute):
            name = function.attr
        else:
            continue
        if name not in {"read_upload", "decode_upload_b64"}:
            continue
        allowed = _argument(call, 1, "allowed_ext")
        if allowed is None or not any(
            isinstance(part, ast.Attribute) and part.attr == "image_ext_set" for part in ast.walk(allowed)
        ):
            continue
        sniff = _argument(call, 4, "sniff_image")
        if not (isinstance(sniff, ast.Constant) and sniff.value is True):
            yield call.lineno


@pytest.mark.parametrize(("source", "expected"), [
    ("read_upload(req, settings.image_ext_set, 'jpg', 'image')", [1]),
    ("decode_upload_b64(raw, settings.image_ext_set, 'jpg', 'image', False)", [1]),
    ("read_upload(req, allowed_ext=cfg().image_ext_set, default_ext='jpg', kind='image')", [1]),
    ("read_upload(req, settings.image_ext_set, 'jpg', 'image', sniff_image = True)", []),
    ("svc.read_upload(req, settings.image_ext_set, 'jpg', 'image', True)", []),
    ("read_upload(req, settings.audio_ext_set, 'm4a', 'audio')", []),
    ('doc = "read_upload(req, settings.image_ext_set)"', []),
])
def test_сторож_разбирает_вызовы_загрузки(source, expected):
    assert list(_image_uploads_without_sniffing(source)) == expected


def test_ни_одна_загрузка_картинки_не_идёт_мимо_чистки():
    """Все прямые вызовы общих загрузчиков изображений явно включают чистку."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    bad = []
    for path in sorted(app_dir.rglob("*.py")):
        if path == app_dir / "services.py":
            continue  # реализация общего загрузчика и внутренняя передача флага
        bad.extend(
            f"{path.relative_to(app_dir.parent).as_posix()}:{line}"
            for line in _image_uploads_without_sniffing(path.read_text(encoding="utf-8"))
        )
    assert not bad, "Загрузка изображения без sniff_image=True:\n" + "\n".join(bad)
