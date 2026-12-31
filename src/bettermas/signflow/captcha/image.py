from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

MAX_IMAGE_BYTES = 2_000_000
MAX_IMAGE_SIDE = 2048
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_KEEP = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}
_PNG_ANIMATED = {b"acTL", b"fcTL", b"fdAT"}


def _strip_png(raw: bytes) -> bytes:
    """只保留渲染必需的分块，丢弃可执行的文本与动画帧。"""

    if not raw.startswith(_PNG_MAGIC):
        return raw
    out = bytearray(_PNG_MAGIC)
    offset = len(_PNG_MAGIC)
    while offset + 8 <= len(raw):
        length = int.from_bytes(raw[offset : offset + 4], "big")
        kind = raw[offset + 4 : offset + 8]
        end = offset + 12 + length
        if length < 0 or end > len(raw):
            raise ValueError("验证码 PNG 格式无效")
        if kind in _PNG_ANIMATED:
            raise ValueError("验证码不支持动画图片")
        if kind in _PNG_KEEP:
            out += raw[offset:end]
        offset = end
        if kind == b"IEND":
            break
    return bytes(out)


@contextmanager
def open_captcha_image(raw: bytes) -> Iterator[Any]:
    """把下载到的字节解成图像对象，限制总大小与边长。"""

    from PIL import Image

    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("验证码图片大小无效")
    image = Image.open(io.BytesIO(_strip_png(raw)), formats=("PNG", "JPEG", "WEBP"))
    width, height = image.size
    if not (1 <= width <= MAX_IMAGE_SIDE and 1 <= height <= MAX_IMAGE_SIDE):
        raise ValueError("验证码图片尺寸无效")
    try:
        yield image
    finally:
        image.close()
