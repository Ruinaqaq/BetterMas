from __future__ import annotations

import json
import random
import string
import time
from typing import Any

from .consts import RSA_KEY_E, RSA_KEY_N

_ALPHABET = string.ascii_lowercase + string.digits


def random_string(alphabet: str, length: int) -> str:
    return "".join(random.choice(alphabet) for _ in range(length))


def get_current_timestamp(*, is_ms: bool = True) -> int:
    value = time.time() * (1000 if is_ms else 1)
    return int(round(value))


def get_guid() -> str:
    """极验要求的 16 位小写字母数字标识。"""

    return random_string(_ALPHABET, 16)


def geetest_rsa_enc(plaintext: str) -> str:
    """用固定公钥加密明文，返回偶数长度 hex。"""

    from Crypto.Cipher import PKCS1_v1_5
    from Crypto.PublicKey import RSA

    public_key = RSA.construct((RSA_KEY_N, RSA_KEY_E))
    cipher = PKCS1_v1_5.new(public_key)
    encrypted = cipher.encrypt(plaintext.encode("utf-8")).hex()
    return encrypted if len(encrypted) % 2 == 0 else "0" + encrypted


def geetest_m(track: dict[str, Any]) -> str:
    """把轨迹 JSON 压成极验 v4 的 w 参数：AES-CBC 密文 hex + RSA(key) hex。"""

    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad

    key = get_guid()
    rsa_hex = geetest_rsa_enc(key)
    iv = b"0000000000000000"
    payload = json.dumps(track).encode("utf-8")
    aes_hex = (
        AES.new(key=key.encode(), mode=AES.MODE_CBC, iv=iv)
        .encrypt(pad(payload, 16, "pkcs7"))
        .hex()
    )
    return aes_hex + rsa_hex
