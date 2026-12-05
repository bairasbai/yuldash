"""Small decodable camera photo for HTTP tests unrelated to image processing."""
from functools import lru_cache
from io import BytesIO

from PIL import Image


@lru_cache(maxsize=8)
def jpeg_fixture(color: str = "blue") -> bytes:
    with BytesIO() as out:
        Image.new("RGB", (16, 12), color).save(out, "JPEG")
        return out.getvalue()
