from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from .errors import CaptchaError
from .geetest3 import solve_geetest3
from .geetest4 import solve_geetest4

_AIGIS_PROOF_KEYS = ("lot_number", "captcha_output", "pass_token", "gen_time")


def build_aigis_header(session_id: str, ticket: dict[str, Any]) -> str:
    """按米游社 x-rpc-aigis 的格式拼回报头值：{session_id};{base64(ticket)}。"""

    body = json.dumps(ticket, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"{session_id};{base64.b64encode(body).decode('ascii')}"


async def solve_challenge(
    challenge: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """把登录流程抛出的人机验证挑战换成可直接重放的凭证。

    - 库街区 geetest4 -> {lot_number, captcha_output, pass_token, gen_time, captcha_id}
    - 森空岛 geetest3 -> {geetest_challenge, geetest_validate, geetest_seccode}
    - 米游社 aigis(v4 / geetest3) -> {"aigis": "{session_id};{base64(ticket)}"}
    """

    if not isinstance(challenge, dict):
        raise CaptchaError("人机验证挑战数据无效")
    mode = str(challenge.get("mode") or "").strip().lower()
    session_id = str(challenge.get("sessionId") or "").strip()
    gt = str(challenge.get("gt") or challenge.get("captchaId") or "").strip()
    raw_challenge = str(challenge.get("challenge") or "").strip()

    if mode == "geetest4":
        proof = await solve_geetest4(
            gt, transport=transport, proxy=proxy, timeout=timeout
        )
        return {
            "lot_number": proof["lot_number"],
            "captcha_output": proof["captcha_output"],
            "pass_token": proof["pass_token"],
            "gen_time": proof["gen_time"],
            "captcha_id": proof["captcha_id"],
        }

    if mode == "geetest3" or (not mode and raw_challenge):
        solved = await solve_geetest3(
            gt, raw_challenge, transport=transport, proxy=proxy, timeout=timeout
        )
        if session_id:
            ticket = {
                "geetest_challenge": solved["geetest_challenge"],
                "geetest_validate": solved["geetest_validate"],
                "geetest_seccode": solved["geetest_seccode"],
            }
            return {"aigis": build_aigis_header(session_id, ticket), "ticket": ticket}
        return solved

    if mode == "aigis" or session_id:
        if not session_id:
            raise CaptchaError("米游社人机验证数据缺少会话标识，请重试")
        risk_type = str(challenge.get("riskType") or "").strip() or "icon"
        proof = await solve_geetest4(
            gt,
            extra_params={
                "risk_type": risk_type,
                "user_info": json.dumps(
                    {"session_id": session_id}, separators=(",", ":")
                ),
            },
            transport=transport,
            proxy=proxy,
            timeout=timeout,
        )
        ticket = {key: proof[key] for key in _AIGIS_PROOF_KEYS}
        ticket["captcha_id"] = proof.get("captcha_id") or gt
        ticket["userInfo"] = {"session_id": session_id}
        return {"aigis": build_aigis_header(session_id, ticket), "ticket": ticket}

    raise CaptchaError("当前人机验证方式暂不支持自动通过，请手动完成验证")


__all__ = ["build_aigis_header", "solve_challenge"]
