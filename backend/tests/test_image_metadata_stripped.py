# -*- coding: utf-8 -*-
"""Метаданные фото: срезаны, а картинка цела.

Откуда взялось. Телефон пишет в снимок координаты съёмки. Фото профиля видно каждому, кто
открыл карточку поездки, и качается по прямой ссылке без токена — то есть адрес дома человека
лежал в открытом доступе (аудит 2026-08-08, волна 21). Проверено пробой: файл возвращался
байт-в-байт вместе с GPS-тегом.

Здесь две половины, и обе обязательны: метаданные должны исчезнуть, а картинка — остаться
валидной. Чистка, которая ломает фото, хуже, чем её отсутствие.
"""
from io import BytesIO
import struct

from PIL import Image, PngImagePlugin
import pytest

from app.imagemeta import strip_image_metadata
from app.services import _detect_image_ext


def _exif_app1(payload: bytes = b"GPS-\x88\x25-\xde\xad") -> bytes:
    """APP1-сегмент с EXIF-подписью (внутри — что угодно: мы его целиком выкидываем)."""
    body = b"Exif\x00\x00" + payload
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def _jpeg(with_exif: bool = True) -> bytes:
    """Минимальный валидный JPEG: SOI, [APP1], DQT, SOF0, SOS + данные, EOI."""
    parts = [b"\xff\xd8"]
    if with_exif:
        parts.append(_exif_app1())
        comment = "комментарий".encode()          # COM-сегмент: тоже метаданные, тоже режем
        parts.append(b"\xff\xfe" + struct.pack(">H", 2 + len(comment)) + comment)
    parts.append(b"\xff\xdb\x00\x43" + bytes(65))                       # DQT
    parts.append(b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00")  # SOF0
    parts.append(b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00")           # SOS
    parts.append(b"\x00\x11\x22\x33")                                   # «пиксели»
    parts.append(b"\xff\xd9")                                           # EOI
    return b"".join(parts)


def _picture() -> Image.Image:
    image = Image.new("RGB", (3, 2))
    image.putdata([(250, 15, 15), (10, 240, 15), (20, 60, 230),
                   (70, 80, 90), (120, 50, 160), (210, 220, 80)])
    return image


def _description() -> Image.Exif:
    exif = Image.Exif()
    exif[270] = "synthetic description"
    return exif


def _png(with_meta: bool = True) -> bytes:
    buffer = BytesIO()
    with _picture() as image:
        if with_meta:
            pnginfo = PngImagePlugin.PngInfo()
            pnginfo.add_text("Comment", "snyato doma")
            image.save(buffer, format="PNG", pnginfo=pnginfo, exif=_description())
        else:
            image.save(buffer, format="PNG")
    return buffer.getvalue()


def _webp(with_exif: bool = True) -> bytes:
    buffer = BytesIO()
    with _picture() as image:
        if with_exif:
            image.save(buffer, format="WEBP", lossless=True, exif=_description(),
                       xmp=b"<x:xmpmeta/>")
        else:
            image.save(buffer, format="WEBP", lossless=True)
    return buffer.getvalue()


# ----------------------------- метаданные исчезают -----------------------------
@pytest.mark.parametrize("ext,make", [("jpg", _jpeg), ("png", _png), ("webp", _webp)])
def test_метаданные_срезаются(ext, make):
    cleaned = strip_image_metadata(make(True), ext)
    assert b"Exif\x00\x00" not in cleaned, "EXIF остался — координаты съёмки уедут с фото"
    assert b"snyato doma" not in cleaned
    assert b"xmpmeta" not in cleaned


@pytest.mark.parametrize("ext,make", [("jpg", _jpeg), ("png", _png), ("webp", _webp)])
def test_картинка_остаётся_валидной(ext, make):
    """Вторая половина обещания: чистка не должна ломать фото."""
    cleaned = strip_image_metadata(make(True), ext)
    assert _detect_image_ext(cleaned) == ext, "после чистки файл перестал быть картинкой"
    if ext == "jpg":
        assert cleaned.endswith(b"\xff\xd9"), "потерян конец файла"
        assert b"\xff\xda" in cleaned, "потеряны сами данные картинки (SOS)"
        assert b"\x00\x11\x22\x33" in cleaned, "изменены пиксели — так нельзя"
    else:
        expected_format = {"png": "PNG", "webp": "WEBP"}[ext]
        with Image.open(BytesIO(make(True))) as original:
            assert original.getexif().get(270) == "synthetic description"
        with Image.open(BytesIO(cleaned)) as decoded, _picture() as expected:
            decoded.load()
            assert decoded.format == expected_format
            assert decoded.size == expected.size
            assert decoded.convert("RGB").tobytes() == expected.tobytes()
            assert not decoded.getexif()
            assert "Comment" not in decoded.info and "xmp" not in decoded.info
        if ext == "webp":
            # Размер в заголовке RIFF обязан совпасть с фактическим, иначе файл битый.
            assert struct.unpack("<I", cleaned[4:8])[0] == len(cleaned) - 8


@pytest.mark.parametrize("ext,make", [("jpg", _jpeg), ("png", _png), ("webp", _webp)])
def test_фото_без_метаданных_не_меняется(ext, make):
    """Чистое фото проходит насквозь: лишних правок не вносим."""
    original = make(False)
    assert strip_image_metadata(original, ext) == original


# ----------------------------- не ломаемся на мусоре -----------------------------
def test_битый_файл_не_роняет_загрузку():
    """Обрезанный/кривой файл — не повод отказать человеку в загрузке."""
    broken = _jpeg()[:14]                       # оборвали посреди сегмента
    assert strip_image_metadata(broken, "jpg")  # что-то вернули, не упали
    assert strip_image_metadata(b"", "jpg") == b""
    assert strip_image_metadata(b"\xff\xd8\xff\xff\xff", "jpg")


@pytest.mark.parametrize("ext,make,chunk", [("png", _png, b"IDAT"), ("webp", _webp, b"VP8L")])
@pytest.mark.parametrize("chunk_bytes", [6, 10], ids=["partial-header", "partial-payload"])
def test_обрезанная_картинка_не_роняет_очистку(ext, make, chunk, chunk_bytes):
    original = make(False)
    type_offset = original.index(chunk)
    header_start = type_offset - 4 if ext == "png" else type_offset
    broken = original[:header_start + chunk_bytes]
    cleaned = strip_image_metadata(broken, ext)

    assert isinstance(cleaned, bytes) and cleaned
    for candidate in (broken, cleaned):
        with pytest.raises(OSError), Image.open(BytesIO(candidate)) as image:
            image.load()


def test_чужие_форматы_не_трогаем():
    """Голосовое сообщение (не картинка) через эту дорогу не ходит и меняться не должно."""
    audio = b"OggS\x00\x02" + bytes(40)
    assert strip_image_metadata(audio, "ogg") == audio
