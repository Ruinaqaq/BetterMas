"""签到测试通知用的虚假快照与结果图片渲染。"""

from __future__ import annotations

import io
import os
from typing import Any, Mapping

_WIDTH = 860
_MARGIN = 24
_HEADER_H = 124
_CARD_TOP = 100
_ROW_H = 70

_BACKGROUND = "#f2f5f9"
_HEADER_BG = "#203a5c"
_HEADER_MUTED = "#c9dbf2"
_CARD_BG = "#ffffff"
_CARD_BORDER = "#e2e8f0"
_DIVIDER = "#eef2f7"
_TEXT = "#1f2937"
_TEXT_MUTED = "#64748b"

_STATUS_COLORS = {
    "success": ("#15803d", "#dcfce7"),
    "already": ("#1d4ed8", "#dbeafe"),
    "skipped": ("#475569", "#e2e8f0"),
    "failed": ("#b91c1c", "#fee2e2"),
    "risk": ("#b45309", "#fef3c7"),
}


def _load_font(size: int, *, bold: bool = False):
    from PIL import ImageFont  # type: ignore

    candidates = []
    if bold:
        candidates.append(r"C:\Windows\Fonts\msyhbd.ttc")
    candidates.extend(
        [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
            if bold
            else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for candidate in candidates:
        try:
            if os.path.exists(candidate):
                return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _draw_text(
    draw,
    x: float,
    y: float,
    text: str,
    font,
    fill: str,
    *,
    align: str = "left",
    valign: str = "top",
) -> None:
    if not text:
        return
    box = draw.textbbox((0, 0), text, font=font)
    width = box[2] - box[0]
    height = box[3] - box[1]
    if align == "center":
        draw_x = x - width / 2
    elif align == "right":
        draw_x = x - width
    else:
        draw_x = x
    if valign == "middle":
        draw_y = y - height / 2
    elif valign == "bottom":
        draw_y = y - height
    else:
        draw_y = y
    draw.text((draw_x - box[0], draw_y - box[1]), text, font=font, fill=fill)


def _truncate(draw, text: str, font, max_width: float) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    result = text
    while result and draw.textlength(result + ellipsis, font=font) > max_width:
        result = result[:-1]
    return (result + ellipsis) if result else ellipsis


def _draw_pill(
    draw,
    x: float,
    y: float,
    text: str,
    font,
    *,
    fg: str,
    bg: str,
    height: int = 26,
    pad_x: int = 10,
) -> float:
    width = draw.textlength(text, font=font) + pad_x * 2
    draw.rounded_rectangle((x, y, x + width, y + height), radius=height / 2, fill=bg)
    _draw_text(
        draw,
        x + width / 2,
        y + height / 2,
        text,
        font,
        fg,
        align="center",
        valign="middle",
    )
    return width


def build_signflow_test_snapshot() -> dict[str, Any]:
    """构造一份只有展示用途的虚假签到快照，绝不触发真实签到。"""

    return {
        "today": "2026-12-23",
        "providerLabels": {
            "miyoushe": "米游社",
            "skland": "森空岛",
            "kuro": "库街区",
            "taygedo": "塔吉多",
        },
        "targets": [
            {
                "id": "test-miyoushe",
                "accountName": "墨巧云",
                "provider": "miyoushe",
                "providerLabel": "米游社",
                "results": [
                    {
                        "key": "ys",
                        "name": "原神",
                        "status": "success",
                        "reward": "原石 +60",
                    },
                    {
                        "key": "sr",
                        "name": "崩坏：星穹铁道",
                        "status": "success",
                        "reward": "星琼 +40",
                    },
                    {
                        "key": "zzz",
                        "name": "绝区零",
                        "status": "already",
                        "reward": "今日奖励已领取",
                    },
                ],
            },
            {
                "id": "test-skland",
                "accountName": "测试账号",
                "provider": "skland",
                "providerLabel": "森空岛",
                "results": [
                    {
                        "key": "arknights",
                        "name": "明日方舟",
                        "status": "success",
                        "reward": "合成玉 ×200",
                    },
                    {
                        "key": "endfield",
                        "name": "明日方舟：终末地",
                        "status": "failed",
                        "reason": "登录凭据已过期",
                    },
                ],
            },
            {
                "id": "test-kuro",
                "accountName": "测试账号",
                "provider": "kuro",
                "providerLabel": "库街区",
                "results": [
                    {
                        "key": "wuthering_waves",
                        "name": "鸣潮",
                        "status": "risk",
                        "reason": "需要完成安全验证",
                    },
                ],
            },
            {
                "id": "test-taygedo",
                "accountName": "测试账号",
                "provider": "taygedo",
                "providerLabel": "塔吉多",
                "results": [
                    {
                        "key": "tower_of_fantasy",
                        "name": "幻塔",
                        "status": "success",
                        "reward": "墨晶 ×100",
                    },
                ],
            },
        ],
    }


def render_signflow_test_image(
    rows: list[Mapping[str, Any]],
    *,
    date_text: str = "",
    success: int | None = None,
    failed: int | None = None,
) -> bytes:
    """把签到行渲染成 PNG 图片，用于测试通知里的虚假签到情况展示。"""

    from PIL import Image, ImageDraw  # type: ignore

    normalized = [dict(row) for row in rows]
    if success is None:
        success = sum(
            1 for row in normalized if str(row.get("status")) in ("success", "already")
        )
    if failed is None:
        failed = sum(
            1 for row in normalized if str(row.get("status")) in ("failed", "risk")
        )

    row_count = max(1, len(normalized))
    card_h = 20 + row_count * _ROW_H + 10
    card_bottom = _CARD_TOP + card_h
    footer_y = card_bottom + 24
    height = footer_y + 42

    image = Image.new("RGB", (_WIDTH, height), _BACKGROUND)
    draw = ImageDraw.Draw(image)

    title_font = _load_font(30, bold=True)
    subtitle_font = _load_font(16)
    pill_font = _load_font(18, bold=True)
    main_font = _load_font(22, bold=True)
    sub_font = _load_font(15)
    detail_font = _load_font(17)
    footer_font = _load_font(15)

    # 顶部标题栏
    draw.rectangle((0, 0, _WIDTH, _HEADER_H), fill=_HEADER_BG)
    _draw_text(draw, 32, 28, "BetterMas 签到结果（测试）", title_font, "#ffffff")
    subtitle_parts = []
    if date_text:
        subtitle_parts.append(f"日期：{date_text}")
    subtitle_parts.append(f"成功 {success} 项")
    subtitle_parts.append(f"失败/风控 {failed} 项")
    _draw_text(
        draw,
        32,
        78,
        "  ·  ".join(subtitle_parts),
        subtitle_font,
        _HEADER_MUTED,
    )

    # 结果卡片
    draw.rounded_rectangle(
        (_MARGIN, _CARD_TOP, _WIDTH - _MARGIN, card_bottom),
        radius=18,
        fill=_CARD_BG,
        outline=_CARD_BORDER,
        width=2,
    )

    if not normalized:
        _draw_text(
            draw,
            _WIDTH / 2,
            _CARD_TOP + card_h / 2,
            "暂无签到结果",
            main_font,
            _TEXT_MUTED,
            align="center",
            valign="middle",
        )
    else:
        for index, row in enumerate(normalized):
            row_top = _CARD_TOP + 14 + index * _ROW_H
            status = str(row.get("status") or "failed").strip().lower()
            fg, bg = _STATUS_COLORS.get(status, ("#475569", "#e2e8f0"))
            status_text = str(row.get("statusText") or row.get("status_text") or status)
            _draw_pill(
                draw,
                44,
                row_top + 20,
                status_text,
                pill_font,
                fg=fg,
                bg=bg,
                height=28,
                pad_x=10,
            )

            platform = str(row.get("platform") or "").strip()
            name = str(row.get("name") or "").strip() or "未知项目"
            heading = f"{platform} · {name}" if platform and platform not in name else name
            heading = _truncate(draw, heading, main_font, 390)
            _draw_text(draw, 140, row_top + 12, heading, main_font, _TEXT)

            account = str(row.get("account") or "").strip() or "未命名账号"
            account = _truncate(draw, account, sub_font, 260)
            _draw_text(draw, 140, row_top + 42, account, sub_font, _TEXT_MUTED)

            detail = str(row.get("detail") or "").strip()
            if detail:
                detail = _truncate(draw, detail, detail_font, 250)
                _draw_text(
                    draw,
                    _WIDTH - 44,
                    row_top + 35,
                    detail,
                    detail_font,
                    fg,
                    align="right",
                    valign="middle",
                )

            if index < len(normalized) - 1:
                line_y = row_top + _ROW_H - 6
                draw.line((44, line_y, _WIDTH - 44, line_y), fill=_DIVIDER, width=1)

    _draw_text(
        draw,
        _WIDTH / 2,
        footer_y,
        "此图片仅用于测试通知展示虚假签到数据，不会触发真实签到；真实签到通知不附图片。",
        footer_font,
        _TEXT_MUTED,
        align="center",
    )

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()