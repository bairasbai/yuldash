"""Ordinary camera formats stay readable; incomplete JPEGs are not published."""
import base64
import io

import pytest
from PIL import Image


@pytest.mark.parametrize("progressive", [False, True])
@pytest.mark.parametrize("multipart", [False, True])
def test_jpeg_upload_removes_metadata_and_preserves_pixels(client, user_factory, progressive, multipart):
    who = user_factory("JpegPhoto")
    image = Image.new("RGB", (29, 19), "red")
    image.putpixel((12, 11), (30, 70, 120))
    exif = Image.Exif()
    exif[270] = "synthetic photo label"
    data = io.BytesIO()
    image.save(data, "JPEG", progressive=progressive, exif=exif)
    raw = data.getvalue()
    with Image.open(io.BytesIO(raw)) as source:
        expected = source.tobytes()
        assert source.getexif().get(270) == "synthetic photo label"
    kwargs = (
        {"files": {"file": ("photo.jpg", raw, "image/jpeg")}}
        if multipart else {"json": {"photo_b64": base64.b64encode(raw).decode()}}
    )

    uploaded = client.post("/upload/chat-photo", headers=who["auth"], **kwargs)
    assert uploaded.status_code == 200, uploaded.text
    fetched = client.get(uploaded.json()["url"])
    assert fetched.status_code == 200
    with Image.open(io.BytesIO(fetched.content)) as result:
        assert result.size == (29, 19)
        assert result.tobytes() == expected
        assert not result.getexif()
    assert b"synthetic photo label" not in fetched.content


def test_incomplete_jpeg_is_not_published(client, user_factory):
    who = user_factory("IncompleteJpeg")
    data = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(data, "JPEG")
    raw = data.getvalue()[:-2]  # ordinary interrupted upload
    reply = client.post(
        "/upload/chat-photo", headers=who["auth"], files={"file": ("photo.jpg", raw, "image/jpeg")},
    )
    assert reply.status_code == 400
    assert reply.json()["detail"]["code"] == "image_jpeg_invalid"
