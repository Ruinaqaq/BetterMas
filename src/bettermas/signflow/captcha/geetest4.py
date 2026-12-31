from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from .consts import DEFAULT_HEADERS, KURO_CAPTCHA_ID
from .errors import CaptchaError
from .image import open_captcha_image
from .utils import geetest_m, get_current_timestamp, get_guid

logger = logging.getLogger("bettermas.signflow.captcha.geetest4")

_LOAD_URL = "https://gcaptcha4.geetest.com/load"
_VERIFY_URL = "https://gcaptcha4.geetest.com/verify"
_STATIC_HOST = "static.geetest.com"
_MAX_BACKGROUND_SIDE = (640, 400)
_MAX_IMAGE_BYTES = 2_000_000
_MIN_CONFIDENCE = 0.15


def create_client(
    proxy: str | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 20.0,
) -> httpx.AsyncClient:
    """给极验用的客户端：固定 UA，忽略环境变量代理。"""

    if transport is not None:
        return httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=timeout, transport=transport, trust_env=False
        )
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS, timeout=timeout, proxy=proxy, trust_env=False
    )


# ==================== 极验 v4 图片处理 ====================


async def download_image(client: httpx.AsyncClient, path: str) -> bytes:
    """只允许从极验静态域下载图片，其余来源一律拒绝。"""

    url = urljoin(f"https://{_STATIC_HOST}/", path)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != _STATIC_HOST:
        raise ValueError("验证码图片来源不受支持")
    if parts.port not in (None, 443):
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


def _check_slide_size(size: tuple[int, int]) -> None:
    width, height = size
    if not (
        2 <= width <= _MAX_BACKGROUND_SIDE[0] and 2 <= height <= _MAX_BACKGROUND_SIDE[1]
    ):
        raise ValueError("当前滑块图片尺寸需要人工验证")


def _distance_with_cv2(background: bytes, target: bytes) -> int:
    """用 Canny 边缘加归一化互相关找缺口横向位置。"""

    import cv2
    import numpy as np

    bg = cv2.imdecode(np.frombuffer(background, np.uint8), cv2.IMREAD_COLOR)
    tp = cv2.imdecode(np.frombuffer(target, np.uint8), cv2.IMREAD_COLOR)
    if bg is None or tp is None:
        raise ValueError("滑块图片格式无效")
    _check_slide_size((bg.shape[1], bg.shape[0]))
    _check_slide_size((tp.shape[1], tp.shape[0]))
    if tp.shape[1] > bg.shape[1]:
        raise ValueError("滑块尺寸不能大于背景")
    edge_bg = cv2.Canny(bg, 100, 200)
    edge_tp = cv2.Canny(tp, 100, 200)
    result = cv2.matchTemplate(edge_bg, edge_tp, cv2.TM_CCOEFF_NORMED)
    _, max_value, _, max_loc = cv2.minMaxLoc(result)
    if float(max_value) < _MIN_CONFIDENCE and float(edge_tp.mean()) > 0:
        # 极验 v4 的切片带透明阴影时置信度可能偏低，仍返回最佳匹配位置
        return int(max_loc[0])
    return int(max_loc[0])


def _distance_with_numpy(background: bytes, target: bytes) -> int:
    """没有 opencv 时的纯 numpy 兜底：梯度边缘图加 FFT 互相关。"""

    import numpy as np

    with open_captcha_image(background) as bg_image:
        bg = np.asarray(bg_image.convert("L"), dtype=np.float64)
    with open_captcha_image(target) as tp_image:
        tp = np.asarray(tp_image.convert("L"), dtype=np.float64)
    _check_slide_size((bg.shape[1], bg.shape[0]))
    _check_slide_size((tp.shape[1], tp.shape[0]))
    if tp.shape[0] > bg.shape[0] or tp.shape[1] > bg.shape[1]:
        raise ValueError("滑块尺寸不能大于背景")

    def edges(image: Any) -> Any:
        dy, dx = np.gradient(image)
        return np.hypot(dx, dy)

    background_edges = edges(bg)
    target_edges = edges(tp)
    if float(target_edges.std()) < 1:
        raise ValueError("滑块图片缺少有效特征")

    height, width = target_edges.shape
    shape = (
        1 << (background_edges.shape[0] + height - 2).bit_length(),
        1 << (background_edges.shape[1] + width - 2).bit_length(),
    )
    kernel = target_edges - target_edges.mean()
    correlation = np.fft.irfft2(
        np.fft.rfft2(background_edges, shape) * np.fft.rfft2(kernel[::-1, ::-1], shape),
        s=shape,
    )
    correlation = correlation[
        height - 1 : background_edges.shape[0], width - 1 : background_edges.shape[1]
    ]

    def window_sum(values: Any) -> Any:
        integral = np.pad(values.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return (
            integral[height:, width:]
            - integral[:-height, width:]
            - integral[height:, :-width]
            + integral[:-height, :-width]
        )

    energy = np.maximum(
        window_sum(background_edges * background_edges)
        - window_sum(background_edges) ** 2 / target_edges.size,
        1.0,
    )
    score = correlation / np.sqrt(energy * float((kernel * kernel).sum()))
    if float(score.max()) < _MIN_CONFIDENCE:
        raise ValueError("滑块匹配置信度不足，请人工验证")
    return int(np.unravel_index(score.argmax(), score.shape)[1])


def calculate_slide_distance(background: bytes, target: bytes) -> int:
    """同步识别缺口位置；优先 opencv，缺依赖时退回 numpy。"""

    try:
        return _distance_with_cv2(background, target)
    except ImportError:
        return _distance_with_numpy(background, target)


async def _slide_distance(client: httpx.AsyncClient, info: dict[str, Any]) -> int:
    background_path = str(info.get("bg") or "")
    slice_path = str(info.get("slice") or "")
    if not background_path or not slice_path:
        raise ValueError("极验未返回滑块图片")
    background, target = await asyncio.gather(
        download_image(client, background_path),
        download_image(client, slice_path),
    )
    try:
        return await asyncio.to_thread(calculate_slide_distance, background, target)
    except ImportError as error:
        raise CaptchaError("本地缺少滑块识别依赖，请使用人工验证") from error


def slide_track(info: dict[str, Any], message: str, sign: str, distance: int) -> dict[str, Any]:
    """拼出极验 v4 滑块题的 w 轨迹。"""

    return {
        "setLeft": distance,
        "passtime": 1718,
        "userresponse": distance / 1.0059466666666665 + 2,
        "device_id": "",
        "lot_number": info["lot_number"],
        "pow_msg": message,
        "pow_sign": sign,
        "geetest": "captcha",
        "lang": "zh",
        "ep": "123",
        "biht": "1426265548",
        "dRjQ": "738u",
        "em": {"ph": 0, "cp": 0, "ek": "11", "wd": 1, "nt": 0, "si": 0, "sc": 0},
    }


async def build_slide_track(
    client: httpx.AsyncClient, info: dict[str, Any], message: str, sign: str
) -> dict[str, Any]:
    distance = await _slide_distance(client, info)
    return slide_track(info, message, sign, distance)


def _local_icon_ready() -> bool:
    """本地图标识别依赖与模型是否就绪（失败不抛异常）。"""

    try:
        from .icon import icon_solver_ready
    except Exception:  # noqa: BLE001 - 缺少可选依赖时回退手动验证
        return False
    try:
        return bool(icon_solver_ready())
    except Exception:  # noqa: BLE001
        return False


def _local_icon_failure_reason(error: Exception) -> str:
    name = type(error).__name__
    if name == "LocalIconUnavailable":
        return "本地识别组件不可用"
    if name == "UnsupportedQuestionError":
        return "本地模型暂不支持该图标题型"
    if name == "UnsupportedModelError":
        return "本地识别模型版本不匹配"
    return "本地图标识别未成功"


def _looks_like_icon_path(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    return "/" in text or text.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".svg"))


def _icon_question_paths(info: dict[str, Any]) -> list[str]:
    """提取题目图标路径：优先 ``ques``（极验官方字段），回退旧版 ``icons``。"""

    for key in ("ques", "icons"):
        raw = info.get(key)
        if not isinstance(raw, list) or not raw:
            continue
        paths: list[str] = []
        for item in raw:
            candidate = ""
            if isinstance(item, str):
                candidate = item.strip()
            elif isinstance(item, dict):
                for field in ("icon", "img", "src", "url", "path"):
                    value = item.get(field)
                    if isinstance(value, str) and value.strip():
                        candidate = value.strip()
                        break
            if not candidate or not _looks_like_icon_path(candidate):
                paths = []
                break
            paths.append(candidate)
        if len(paths) == len(raw) and paths:
            return paths
    return []


def _icon_track_payload(
    points: list[tuple[float, float]],
    width: int,
    height: int,
    info: dict[str, Any],
    message: str,
    sign: str,
) -> dict[str, Any]:
    response: list[list[int]] = []
    for x, y in points:
        if not (0 <= x <= width and 0 <= y <= height):
            raise ValueError("图标识别返回坐标超出验证图片范围")
        response.append([round(x / width * 10000), round(y / height * 10000)])

    return {
        "passtime": 2098,
        "userresponse": response,
        "device_id": "",
        "lot_number": info["lot_number"],
        "pow_msg": message,
        "pow_sign": sign,
        "geetest": "captcha",
        "lang": "zh",
        "ep": "123",
        "biht": "1426265548",
        "HufC": "hxdr",
        "d229": {"543fa0": "24e1b527"},
        "em": {"ph": 0, "cp": 0, "ek": "11", "wd": 1, "nt": 0, "si": 0, "sc": 0},
    }


async def build_icon_track(
    client: httpx.AsyncClient,
    info: dict[str, Any],
    message: str,
    sign: str,
) -> dict[str, Any]:
    """图标点选题：使用内置本地模型离线识别，按百分比口径回填。"""

    questions = info.get("ques")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 5:
        raise ValueError("当前图标验证码暂不支持")
    background_path = str(info.get("imgs") or "")
    icon_paths = _icon_question_paths(info)
    if not background_path or not icon_paths:
        raise ValueError("极验未返回图标验证图片")
    if not _local_icon_ready():
        raise CaptchaError("本地识别组件不可用，请手动完成验证")

    background, *icons = await asyncio.gather(
        download_image(client, background_path),
        *(download_image(client, str(path)) for path in icon_paths),
    )
    with open_captcha_image(background) as image:
        width, height = image.size

    try:
        from .icon import detect_icon_type, solve_icon

        points = await asyncio.to_thread(
            solve_icon,
            background,
            icons,
            detect_icon_type(icon_paths),
        )
    except Exception as error:  # noqa: BLE001 - 本地识别失败回退手动验证
        logger.debug("icon local solver failed: %s", error)
        reason = _local_icon_failure_reason(error)
        raise CaptchaError(f"{reason}，请重试或手动完成验证") from error

    pixel_points = [(float(x) * width, float(y) * height) for x, y in points]
    return _icon_track_payload(pixel_points, width, height, info, message, sign)


# ==================== 极验 v4 流程 ====================


class Geetest4:
    """一次极验 v4 挑战的完整生命周期：load → pow → 轨迹 → verify。"""

    def __init__(
        self,
        captcha_id: str,
        *,
        client: httpx.AsyncClient | None = None,
        proxy: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        extra_params: dict[str, str] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.captcha_id = str(captcha_id or "").strip()
        self.proxy = proxy
        self.extra_params = {
            str(key): str(value)
            for key, value in (extra_params or {}).items()
            if str(value or "").strip()
        }
        self._owned = client is None
        self.client = client or create_client(proxy, transport=transport, timeout=timeout)
        self.callback_sig = f"geetest_{get_current_timestamp()}"
        self.geetest_info: dict[str, Any] = {}

    async def __aenter__(self) -> "Geetest4":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owned:
            await self.client.aclose()

    def _convert_callback(self, context: str) -> dict[str, Any]:
        text = str(context or "").strip().removesuffix(";").strip()
        prefix = f"{self.callback_sig}("
        if text.startswith(prefix) and text.endswith(")"):
            text = text[len(prefix) : -1]
        try:
            payload = json.loads(text)
        except ValueError as error:
            raise CaptchaError("极验返回的验证数据格式无效，请重试") from error
        if not isinstance(payload, dict):
            raise CaptchaError("极验返回的验证数据格式无效，请重试")
        return payload

    async def _send_load(self) -> None:
        params = {
            "callback": self.callback_sig,
            "captcha_id": self.captcha_id,
            "client_type": "web",
            "pt": "1",
            "lang": "zho",
            **self.extra_params,
        }
        try:
            response = await self.client.get(_LOAD_URL, params=params)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise CaptchaError("极验加载失败，请检查网络后重试") from error

        payload = self._convert_callback(response.text)
        if payload.get("status") != "success":
            raise CaptchaError("极验未能创建验证挑战，请重试")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise CaptchaError("极验返回的挑战数据无效，请重试")
        self.geetest_info = data

    def _get_pow(self) -> tuple[str, str]:
        try:
            detail = self.geetest_info["pow_detail"]
            bits = int(detail["bits"])
            hash_func = str(detail["hashfunc"]).lower()
            timestamp = str(detail["datetime"])
        except (KeyError, TypeError, ValueError) as error:
            raise CaptchaError("极验返回的挑战数据无效，请重试") from error

        if bits != 0 or hash_func not in {"md5", "sha1", "sha256"}:
            raise CaptchaError("当前验证码需要人工验证")

        message = "|".join(
            [
                str(self.geetest_info.get("version", "")),
                str(bits),
                hash_func,
                timestamp,
                str(self.captcha_id),
                str(self.geetest_info["lot_number"]),
                get_guid(),
            ]
        )
        digest = hashlib.new(hash_func)
        digest.update(message.encode("utf-8"))
        return message, digest.hexdigest()

    async def _fetch_track(self, message: str, sign: str) -> dict[str, Any]:
        captcha_type = str(self.geetest_info.get("captcha_type") or "")
        if captcha_type == "slide":
            return await build_slide_track(self.client, self.geetest_info, message, sign)
        if captcha_type == "icon":
            if not _local_icon_ready():
                raise CaptchaError(
                    "当前为图标验证码，本地识别组件不可用，请手动完成验证"
                )
            return await build_icon_track(
                self.client,
                self.geetest_info,
                message,
                sign,
            )
        raise CaptchaError("当前验证码类型不支持自动识别，请使用人工验证")

    async def _verify(self, w: str) -> dict[str, Any]:
        params = {
            "callback": self.callback_sig,
            "captcha_id": self.captcha_id,
            "client_type": "web",
            "lot_number": str(self.geetest_info.get("lot_number", "")),
            "payload": str(self.geetest_info.get("payload", "")),
            "process_token": str(self.geetest_info.get("process_token", "")),
            "payload_protocol": "1",
            "pt": "1",
            "w": w,
        }
        try:
            response = await self.client.get(_VERIFY_URL, params=params)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise CaptchaError("极验校验请求失败，请检查网络后重试") from error

        payload = self._convert_callback(response.text)
        data = payload.get("data")
        if payload.get("status") != "success" or not isinstance(data, dict):
            raise CaptchaError("极验未通过本次识别结果，请重试或使用人工验证")
        if data.get("result") != "success":
            raise CaptchaError("极验未通过本次识别结果，请重试或使用人工验证")

        proof = data.get("seccode")
        if not isinstance(proof, dict) or proof.get("captcha_id") != self.captcha_id:
            raise CaptchaError("极验未返回完整验证凭证，请重新验证")
        for key in ("lot_number", "pass_token", "gen_time", "captcha_output"):
            value = proof.get(key)
            if not isinstance(value, str) or not value:
                raise CaptchaError("极验未返回完整验证凭证，请重新验证")
        return dict(proof)

    async def fetch_proof(self) -> dict[str, Any]:
        """跑完整条链路，返回 seccode 凭证字典。"""

        stage = "极验加载"
        try:
            await self._send_load()
            stage = "验证码图片识别"
            message, sign = self._get_pow()
            track = await self._fetch_track(message, sign)
            w = await asyncio.to_thread(geetest_m, track)
            stage = "极验校验"
            proof = await self._verify(w)
        except CaptchaError:
            raise
        except httpx.HTTPError as error:
            raise CaptchaError(f"{stage}网络请求失败，请重试或使用人工验证") from error
        except ValueError as error:
            raise CaptchaError(f"{stage}未完成：{error}") from error
        return proof

    async def fetch_sec_code(self) -> str:
        """兼容旧接口：返回 JSON 字符串形态的 seccode。"""

        return json.dumps(await self.fetch_proof(), ensure_ascii=False)


async def solve_geetest4(
    captcha_id: str,
    *,
    extra_params: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    async with Geetest4(
        captcha_id,
        extra_params=extra_params,
        transport=transport,
        proxy=proxy,
        timeout=timeout,
    ) as solver:
        return await solver.fetch_proof()


__all__ = [
    "Geetest4",
    "KURO_CAPTCHA_ID",
    "calculate_slide_distance",
    "create_client",
    "download_image",
    "solve_geetest4",
]
