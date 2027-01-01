from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .consts import DEFAULT_HEADERS, RSA_KEY_E, RSA_KEY_N
from .errors import CaptchaError

_V3_AES_KEY = b"1234567890123456"
_V3_AES_IV = b"0000000000000000"
_GT_B64 = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789()"
_GT_MASKS = (7274496, 9483264, 19220, 235)
_MAX_IMAGE_BYTES = 2_000_000

# 极验 v3 背景图还原置换表（312×160 被打乱为 52 块 10×80 的片段）
_UT = [
    39, 38, 48, 49, 41, 40, 46, 47, 35, 34, 50, 51, 33, 32, 28, 29, 27, 26,
    36, 37, 31, 30, 44, 45, 43, 42, 12, 13, 23, 22, 14, 15, 21, 20, 8, 9, 25,
    24, 6, 7, 3, 2, 0, 1, 11, 10, 4, 5, 19, 18, 16, 17,
]

_SLIDE_GAP_MIN_RUN = 36
_SLIDE_GAP_MIN_COLUMNS = 20


def _v3_client(
    *, transport: httpx.AsyncBaseTransport | None = None, proxy: str | None = None, timeout: float = 20.0
) -> httpx.AsyncClient:
    if transport is not None:
        return httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            trust_env=False,
        )
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        timeout=timeout,
        proxy=proxy,
        follow_redirects=True,
        trust_env=False,
    )


def _callback() -> str:
    return f"geetest_{time.time_ns()}"


def _unwrap(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict) and (
        "result" in data or "c" in data or "challenge" in data or "bg" in data
    ):
        return data
    return payload


async def _get_jsonp(
    client: httpx.AsyncClient, url: str, params: dict[str, str]
) -> dict[str, Any]:
    cb = _callback()
    query = dict(params)
    query["callback"] = cb
    response = await client.get(url, params=query)
    response.raise_for_status()
    body = str(response.text or "").strip()
    prefix = cb + "("
    if body.startswith(prefix):
        body = body[len(prefix) :].strip()
    elif "(" in body:
        body = body[body.index("(") + 1 :].strip()
    if body.endswith(";"):
        body = body[:-1].strip()
    if body.endswith(")"):
        body = body[:-1].strip()
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise CaptchaError("极验返回的验证数据格式无效，请重试") from error
    if not isinstance(payload, dict):
        raise CaptchaError("极验返回的验证数据格式无效，请重试")
    return payload


def _to_bytes(values: Any) -> bytes:
    if not isinstance(values, (list, tuple)):
        return b""
    out = bytearray()
    for item in values:
        try:
            out.append(int(item) & 0xFF)
        except (TypeError, ValueError):
            continue
    return bytes(out)


async def _fetch_init_params(
    client: httpx.AsyncClient, gt: str, challenge: str
) -> tuple[bytes, str]:
    for server in ("https://api.geetest.com", "https://api.geevisit.com"):
        try:
            payload = _unwrap(
                await _get_jsonp(
                    client, f"{server}/get.php", {"gt": gt, "challenge": challenge}
                )
            )
        except Exception:  # noqa: BLE001
            continue
        c = _to_bytes(payload.get("c"))
        s = str(payload.get("s") or "")
        if c and s:
            return c, s
    return b"", ""


async def _fetch_type(client: httpx.AsyncClient, gt: str, challenge: str) -> str:
    try:
        payload = _unwrap(
            await _get_jsonp(
                client, "https://api.geevisit.com/ajax.php", {"gt": gt, "challenge": challenge}
            )
        )
    except Exception:  # noqa: BLE001
        return ""
    return str(payload.get("result") or "").strip().lower()


async def _fetch_fullpage(
    client: httpx.AsyncClient, gt: str, challenge: str, kind: str
) -> dict[str, Any]:
    params = {
        "gt": gt,
        "challenge": challenge,
        "is_next": "true",
        "offline": "false",
        "isPC": "true",
        "lang": "zh-cn",
        "type": kind if kind in ("slide3", "fullpage") else "slide",
        "https": "true",
        "protocol": "https://",
        "product": "embed",
        "api_server": "api.geevisit.com",
        "autoReset": "true",
        "width": "100%",
    }
    last_error: Exception | None = None
    for server in ("https://api.geevisit.com", "https://api.geetest.com"):
        try:
            payload = _unwrap(
                await _get_jsonp(client, f"{server}/get.php", params)
            )
        except Exception as error:  # noqa: BLE001
            last_error = error
            continue
        if payload.get("bg") or payload.get("fullbg"):
            return payload
    if last_error is not None:
        raise CaptchaError("极验滑块加载失败，请检查网络后重试") from last_error
    raise CaptchaError("极验未返回滑块验证数据，请重试")


def _image_url(path: Any, payload: dict[str, Any]) -> str:
    value = str(path or "").strip()
    if not value:
        return ""
    if value.startswith("//"):
        return "https:" + value
    if value.startswith("https://") or value.startswith("http://"):
        return value.replace("http://", "https://", 1)
    servers = payload.get("static_servers")
    host = "static.geetest.com"
    if isinstance(servers, list):
        for item in servers:
            text = str(item or "").strip().replace("https://", "").replace("http://", "").strip("/")
            if text:
                host = text
                break
    return f"https://{host}/{value.lstrip('/')}"


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or not parts.hostname.endswith("geetest.com"):
        raise ValueError("验证码图片来源不受支持")
    chunks: list[bytes] = []
    total = 0
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > _MAX_IMAGE_BYTES:
                raise ValueError("验证码图片过大")
            chunks.append(chunk)
    return b"".join(chunks)


# ==================== 极验 v3 滑块识别 ====================


def _restore(image: Any) -> Any:
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    sx = width / 312.0
    half = max(1, height // 2)
    out_w = int(round(260 * sx))
    out_h = max(1, half) * 2
    out = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    for index in range(52):
        source_x = int(round((_UT[index] % 26 * 12 + 1) * sx))
        source_y = half if _UT[index] > 25 else 0
        block_w = max(1, int(round(10 * sx)))
        block = image[source_y : source_y + half, source_x : source_x + block_w]
        if block.size == 0:
            continue
        target_y = half if index > 25 else 0
        target_x = int(round(index % 26 * 10 * sx))
        out[target_y : target_y + block.shape[0], target_x : target_x + block.shape[1]] = block
    return out


def _hole_left(background: Any, fullbackground: Any) -> int:
    import numpy as np

    diff = np.abs(background.astype(np.int16) - fullbackground.astype(np.int16)).sum(axis=2)
    mask = diff > 50
    height, width = mask.shape
    longest_runs: list[int] = []
    for x in range(width):
        run = 0
        longest = 0
        for value in mask[:, x]:
            if value:
                run += 1
                if run > longest:
                    longest = run
            else:
                run = 0
        longest_runs.append(longest)
    qualified = [item >= _SLIDE_GAP_MIN_RUN for item in longest_runs]
    best_start = -1
    best_length = 0
    start = -1
    for index, flag in enumerate(qualified + [False]):
        if flag and start < 0:
            start = index
        elif not flag and start >= 0:
            if index - start > best_length:
                best_start, best_length = start, index - start
            start = -1
    if best_start >= 0 and best_length >= _SLIDE_GAP_MIN_COLUMNS:
        return int(best_start)
    # 兜底：按列统计明显差异像素数量，取最左侧超过阈值的列
    columns = mask.sum(axis=0)
    threshold = max(3, int(height * 0.05))
    xs = np.where(columns > threshold)[0]
    if len(xs) == 0:
        return -1
    return int(xs[0])


def _slice_left(bytes_slice: bytes) -> int:
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(bytes_slice, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        return 0
    if image.ndim == 2 or image.shape[2] < 4:
        return 0
    alpha = image[:, :, 3]
    columns = np.where((alpha > 16).any(axis=0))[0]
    if len(columns) == 0:
        return 0
    return int(columns[0])


def calculate_slide_distance(bg: bytes, fullbg: bytes, slice_image: bytes) -> int:
    """还原两张背景图并定位缺口，返回滑块需要拖动的像素距离。"""

    import cv2
    import numpy as np

    decoded_bg = cv2.imdecode(np.frombuffer(bg, np.uint8), cv2.IMREAD_COLOR)
    decoded_full = cv2.imdecode(np.frombuffer(fullbg, np.uint8), cv2.IMREAD_COLOR)
    if decoded_bg is None or decoded_full is None:
        raise ValueError("滑块图片格式无效")
    restored_bg = _restore(decoded_bg)
    restored_full = _restore(decoded_full)
    if restored_bg.shape != restored_full.shape:
        raise ValueError("滑块背景图片尺寸不一致")
    hole_left = _hole_left(restored_bg, restored_full)
    if hole_left < 0:
        raise ValueError("未找到滑块缺口")
    piece_left = _slice_left(slice_image)
    distance = int(hole_left - piece_left)
    if distance <= 0:
        raise ValueError("滑块缺口位置无效")
    return distance


# ==================== 极验 v3 w 参数 ====================


def _gt_base64(data: bytes) -> str:
    def pick(base: int, mask: int) -> int:
        result = 0
        for bit in range(23, -1, -1):
            if (mask >> bit) & 1:
                result = (result << 1) | ((base >> bit) & 1)
        return result

    out = bytearray()
    for offset in range(0, len(data), 3):
        chunk = data[offset : offset + 3]
        base = chunk[0] << 16
        if len(chunk) > 1:
            base |= chunk[1] << 8
        if len(chunk) > 2:
            base |= chunk[2]
        out.append(_GT_B64[pick(base, _GT_MASKS[0])])
        out.append(_GT_B64[pick(base, _GT_MASKS[1])])
        out.append(_GT_B64[pick(base, _GT_MASKS[2])] if len(chunk) >= 2 else ord("."))
        out.append(_GT_B64[pick(base, _GT_MASKS[3])] if len(chunk) == 3 else ord("."))
    return out.decode("ascii")


def _rsa_encrypt(plain: bytes) -> bytes:
    from Crypto.Cipher import PKCS1_v1_5
    from Crypto.PublicKey import RSA

    key = RSA.construct((RSA_KEY_N, RSA_KEY_E))
    return PKCS1_v1_5.new(key).encrypt(plain)


def _encrypt_payload(payload: dict[str, Any]) -> str:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    cipher_text = AES.new(_V3_AES_KEY, AES.MODE_CBC, _V3_AES_IV).encrypt(
        pad(body, 16, "pkcs7")
    )
    return _gt_base64(cipher_text) + _rsa_encrypt(_V3_AES_KEY).hex()


def _rp(gt: str, challenge: str, passtime: int) -> str:
    prefix = challenge[:-2] if len(challenge) > 2 else challenge
    return hashlib.md5(f"{gt}{prefix}{passtime}".encode("utf-8")).hexdigest()


def _environment(now_ms: int) -> dict[str, Any]:
    return {
        "v": "9.1.8-bfget5",
        "$_E_": False,
        "me": True,
        "ven": "Google Inc. (Intel)",
        "ren": "ANGLE (Intel, Intel(R) HD Graphics 520 Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "fp": ["move", 483, 149, now_ms - 300, "pointermove"],
        "lp": ["up", 657, 100, now_ms, "pointerup"],
        "em": {"ph": 0, "cp": 0, "ek": "11", "wd": 1, "nt": 0, "si": 0, "sc": 0},
        "tm": {
            "a": now_ms - 500, "b": now_ms - 308, "c": now_ms - 308,
            "d": 0, "e": 0, "f": now_ms - 496, "g": now_ms - 474,
            "h": now_ms - 474, "i": now_ms - 474, "j": now_ms - 414,
            "k": now_ms - 447, "l": now_ms - 414, "m": now_ms - 317,
            "n": now_ms - 313, "o": now_ms - 305, "p": now_ms - 27,
            "q": now_ms - 27, "r": now_ms - 22, "s": now_ms - 21,
            "t": now_ms - 21, "u": now_ms - 21,
        },
        "dnf": "dnf",
        "by": 0,
    }


def _obfuscate_track(track: str, c: bytes, s: str) -> str:
    if len(c) < 5 or not s or not track:
        return track
    original_length = len(track.encode("utf-8"))
    if original_length == 0:
        return track
    out = bytearray(track.encode("utf-8"))
    for index in range(0, len(s) - 1, 2):
        try:
            value = int(s[index : index + 2], 16)
        except ValueError:
            continue
        position = (c[0] * value * value + c[2] * value + c[4]) % original_length
        out[position:position] = chr(value).encode("utf-8")
    return out.decode("utf-8", "replace")


def _user_response(distance: int, challenge: str) -> str:
    if len(challenge) < 2:
        return ""

    remaining = distance + 36 * int(challenge[-2], 36) + int(challenge[-1], 36)
    buckets: list[list[str]] = [[], [], [], [], []]
    seen: set[str] = set()
    index = 0
    for char in challenge[:-2]:
        if char not in seen:
            seen.add(char)
            buckets[index].append(char)
            index = (index + 1) % len(buckets)
    weights = (1, 2, 5, 10, 50)
    wi = len(weights) - 1
    out: list[str] = []
    while remaining > 0:
        if remaining >= weights[wi] and buckets[wi]:
            out.append(buckets[wi][0])
            remaining -= weights[wi]
        elif wi == 0:
            break
        else:
            wi -= 1
    return "".join(out)


_TRACK_ALPHABET = "()*,-./0123456789:?@ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqr"
_SHORTHAND = {
    (1, 0): "s", (2, 0): "t", (1, -1): "u", (1, 1): "v", (0, 1): "w",
    (0, -1): "x", (3, 0): "y", (2, -1): "z", (2, 1): "~",
}


def _encode_value(value: int) -> str:
    base = len(_TRACK_ALPHABET)
    magnitude = abs(value)
    quotient = min(magnitude // base, base - 1)
    out = "!" if value < 0 else ""
    if quotient > 0:
        out += "$" + _TRACK_ALPHABET[quotient]
    return out + _TRACK_ALPHABET[magnitude % base]


def _make_track(distance: int) -> list[tuple[int, int, int]]:
    track = [(random.randint(-50, -10), random.randint(-50, -10), 0), (0, 0, 0)]
    count = 30 + distance // 2
    timestamp = random.randint(50, 100)
    last_x = 0
    for index in range(count):
        progress = index / count
        x = int(math.floor((1.0 - 2.0 ** (-10.0 * progress)) * distance + 0.5))
        timestamp += random.randint(10, 20)
        if x == last_x:
            continue
        track.append((x, 0, timestamp))
        last_x = x
    if track:
        track.append(track[-1])
    return track


def _encode_track(track: list[tuple[int, int, int]]) -> str:
    if len(track) < 2:
        return ""
    steps: list[tuple[int, int, int]] = []
    carried = 0
    for prev, current in zip(track, track[1:]):
        dx, dy, dt = current[0] - prev[0], current[1] - prev[1], current[2] - prev[2]
        if dx == 0 and dy == 0 and dt == 0:
            continue
        if dx == 0 and dy == 0:
            carried += dt
        else:
            steps.append((dx, dy, dt + carried))
            carried = 0
    if carried and steps:
        dx, dy, _ = steps[-1]
        steps.append((dx, dy, carried))
    h_parts: list[str] = []
    v_parts: list[str] = []
    t_parts: list[str] = []
    for dx, dy, dt in steps:
        short = _SHORTHAND.get((dx, dy))
        if short is not None:
            v_parts.append(short)
        else:
            h_parts.append(_encode_value(dx))
            v_parts.append(_encode_value(dy))
        t_parts.append(_encode_value(dt))
    return "{}!!{}!!{}".format("".join(h_parts), "".join(v_parts), "".join(t_parts))


def build_v3_w(
    distance: int, gt: str, challenge: str, c: bytes, s: str
) -> str:
    """构造极验 v3 滑块验证的 w 参数。"""

    now_ns = time.time_ns()
    pass_time = 1500 + now_ns % 500
    now_ms = int(time.time() * 1000)
    track = _encode_track(_make_track(distance))
    payload = {
        "lang": "zh-cn",
        "userresponse": _user_response(distance, challenge),
        "passtime": pass_time,
        "imgload": 100 + now_ns % 100,
        "aa": _obfuscate_track(track, c, s),
        "ep": _environment(now_ms),
        "rp": _rp(gt, challenge, pass_time),
    }
    return _encrypt_payload(payload)


# ==================== 极验 v3 完整流程 ====================


async def solve_geetest3(
    gt: str,
    challenge: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> dict[str, str]:
    """完成一次极验 v3 滑块验证，返回 {geetest_challenge, geetest_validate, geetest_seccode}。"""

    gt_value = str(gt or "").strip()
    challenge_value = str(challenge or "").strip()
    if not gt_value or not challenge_value:
        raise CaptchaError("极验滑块挑战数据不完整")
    try:
        async with _v3_client(transport=transport, proxy=proxy, timeout=timeout) as client:
            params_c, params_s = await _fetch_init_params(client, gt_value, challenge_value)
            kind = await _fetch_type(client, gt_value, challenge_value)
            data = await _fetch_fullpage(client, gt_value, challenge_value, kind)
            new_challenge = str(data.get("challenge") or challenge_value).strip()
            c_bytes = _to_bytes(data.get("c")) or params_c
            s_value = str(data.get("s") or params_s or "")
            if not c_bytes or not s_value:
                raise CaptchaError("极验未返回滑块轨迹参数，请重试")
            bg_url = _image_url(data.get("bg"), data)
            fullbg_url = _image_url(data.get("fullbg"), data)
            slice_url = _image_url(data.get("slice"), data)
            if not bg_url or not fullbg_url or not slice_url:
                raise CaptchaError("极验未返回完整滑块图片")
            bg, fullbg, slice_image = await asyncio.gather(
                _download(client, bg_url),
                _download(client, fullbg_url),
                _download(client, slice_url),
            )
            distance = await asyncio.to_thread(
                calculate_slide_distance, bg, fullbg, slice_image
            )
            w = await asyncio.to_thread(
                build_v3_w, distance, gt_value, new_challenge, c_bytes, s_value
            )
            verify_payload = _unwrap(
                await _get_jsonp(
                    client,
                    "https://api.geevisit.com/ajax.php",
                    {"gt": gt_value, "challenge": new_challenge, "w": w},
                )
            )
    except CaptchaError:
        raise
    except httpx.HTTPError as error:
        raise CaptchaError("极验滑块验证网络请求失败，请重试或使用人工验证") from error
    except ValueError as error:
        raise CaptchaError(f"极验滑块识别未完成：{error}") from error

    validate = str(verify_payload.get("validate") or "").strip()
    if not validate:
        message = str(verify_payload.get("message") or "").strip()
        if message in ("forbidden",):
            raise CaptchaError("极验滑块校验被风控拦截，请稍后重试或使用人工验证")
        raise CaptchaError("极验滑块校验未通过，请重试或使用人工验证")
    return {
        "geetest_challenge": new_challenge,
        "geetest_validate": validate,
        "geetest_seccode": f"{validate}|jordan",
    }


__all__ = [
    "build_v3_w",
    "calculate_slide_distance",
    "solve_geetest3",
]
