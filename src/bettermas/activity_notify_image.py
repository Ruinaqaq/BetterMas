"""活动日历通知图：把所选游戏的未来 7 天活动提醒合并绘制成一张 PNG。"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any, Mapping

ASSET_DIR = Path(__file__).resolve().parent / "ui" / "assets"

_WIDTH = 1080
_MARGIN = 32
_HEADER_H = 152
_ROW_H = 80
_COVER_W = 96
_COVER_H = 56
_ROW_GAP = 8
_SECTION_HEADER_H = 42
_FOOTER_GAP = 22

_BACKGROUND = "#f2f5f9"
_HEADER_BG = "#203a5c"
_HEADER_MUTED = "#c9dbf2"
_CARD_BG = "#ffffff"
_CARD_BORDER = "#e2e8f0"
_TEXT = "#1f2937"
_TEXT_MUTED = "#64748b"
_ENDING = "#d97706"
_ENDING_BG = "#fff3dc"
_STARTING = "#2563eb"
_STARTING_BG = "#e8f1ff"


def _load_font(size: int, *, bold: bool = False):
    """加载中文字体，找不到时回退到 Pillow 默认字体。"""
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
    """按实际字形外框对齐绘制文字，避免不同字体基线偏移。"""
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
    align: str = "left",
    right_x: float | None = None,
) -> float:
    text_w = draw.textlength(text, font=font)
    width = text_w + pad_x * 2
    x0 = (right_x - width) if right_x is not None else x
    draw.rounded_rectangle(
        (x0, y, x0 + width, y + height), radius=height / 2, fill=bg
    )
    _draw_text(
        draw,
        x0 + width / 2,
        y + height / 2,
        text,
        font,
        fg,
        align="center",
        valign="middle",
    )
    return width


def _paste_game_icon(canvas, draw, code: str, label: str, x: int, y: int, size: int) -> None:
    """把游戏图标裁成圆角方块贴到卡片上；缺失时用首字占位。"""
    from PIL import Image, ImageDraw  # type: ignore

    icon_path = ASSET_DIR / f"game-{code}.webp"
    if icon_path.is_file():
        try:
            with Image.open(icon_path) as source:
                icon = source.convert("RGBA").resize((size, size), Image.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, size - 1, size - 1), radius=max(6, size // 4), fill=255
            )
            canvas.paste(icon, (x, y), mask)
            draw.rounded_rectangle(
                (x, y, x + size, y + size),
                radius=max(6, size // 4),
                outline="#dbe3ee",
                width=1,
            )
            return
        except Exception:
            pass
    radius = max(6, size // 4)
    draw.rounded_rectangle(
        (x, y, x + size, y + size),
        radius=radius,
        fill="#eef2f7",
        outline=_CARD_BORDER,
        width=1,
    )
    font = _load_font(max(13, int(size * 0.46)), bold=True)
    _draw_text(
        draw,
        x + size / 2,
        y + size / 2,
        (str(label or "?").strip() or "?")[:1],
        font,
        "#8a95a5",
        align="center",
        valign="middle",
    )


def _resolve_cover_path(cover_dir: Any, name: Any) -> Path | None:
    """只允许读取封面缓存目录下的单个文件名，避免路径穿越。"""
    text = str(name or "").strip()
    if not cover_dir or not text or "/" in text or "\\" in text:
        return None
    path = Path(cover_dir) / text
    return path if path.is_file() else None


def _paste_cover(
    canvas,
    draw,
    cover_dir: Any,
    name: Any,
    x: int,
    y: int,
    width: int,
    height: int,
    code: str,
    label: str,
) -> None:
    """把活动封面居中裁剪成圆角缩略图；缺失时显示游戏图标占位。"""
    from PIL import Image, ImageDraw, ImageOps  # type: ignore

    path = _resolve_cover_path(cover_dir, name)
    if path is not None:
        try:
            with Image.open(path) as source:
                cover = ImageOps.fit(
                    source.convert("RGB"),
                    (width, height),
                    method=Image.LANCZOS,
                    centering=(0.5, 0.5),
                )
            mask = Image.new("L", (width, height), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, width - 1, height - 1), radius=10, fill=255
            )
            canvas.paste(cover, (x, y), mask)
            draw.rounded_rectangle(
                (x, y, x + width, y + height),
                radius=10,
                outline="#dbe3ee",
                width=1,
            )
            return
        except Exception:
            pass
    draw.rounded_rectangle(
        (x, y, x + width, y + height),
        radius=10,
        fill="#e8eef7",
        outline="#dbe3ee",
        width=1,
    )
    icon_size = 30
    _paste_game_icon(
        canvas,
        draw,
        code,
        label,
        x + (width - icon_size) // 2,
        y + (height - icon_size) // 2,
        icon_size,
    )


def _format_range(summary: Mapping[str, Any]) -> str:
    def _fmt(value: Any) -> str:
        text = str(value or "").strip()
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            return f"{int(text[5:7])}/{int(text[8:10])}"
        return text

    start = _fmt(summary.get("start"))
    end = _fmt(summary.get("end"))
    if start and end:
        return f"{start} — {end}"
    return f"未来 {int(summary.get('days') or 7)} 天"


def _measure_layout(summary: Mapping[str, Any]) -> tuple[int, int, int]:
    """返回：图片高度、即将结束起始 y、即将开始起始 y。"""
    ending = list(summary.get("ending") or [])
    starting = list(summary.get("starting") or [])
    y = _MARGIN + _HEADER_H + 24
    ending_y = y
    if ending:
        y += _SECTION_HEADER_H + len(ending) * _ROW_H + (len(ending) - 1) * _ROW_GAP + 22
    starting_y = y
    if starting:
        y += _SECTION_HEADER_H + len(starting) * _ROW_H + (len(starting) - 1) * _ROW_GAP + 22
    footer_y = y + _FOOTER_GAP
    return footer_y + 22 + _MARGIN, ending_y, starting_y


def _draw_section_header(draw, y: int, title: str, count: int, subtitle: str, color: str, bg: str) -> None:
    draw.rounded_rectangle((_MARGIN, y + 2, _MARGIN + 6, y + 30), radius=3, fill=color)
    title_font = _load_font(24, bold=True)
    _draw_text(draw, _MARGIN + 18, y, title, title_font, _TEXT)
    title_w = draw.textlength(title, font=title_font)
    pill_font = _load_font(14, bold=True)
    _draw_pill(
        draw,
        _MARGIN + 18 + title_w + 12,
        y + 2,
        f"{count} 项",
        pill_font,
        fg=color,
        bg=bg,
        height=26,
    )
    _draw_text(
        draw,
        _WIDTH - _MARGIN,
        y + 6,
        subtitle,
        _load_font(14),
        _TEXT_MUTED,
        align="right",
    )


def _draw_rows(
    canvas,
    draw,
    items: list[Mapping[str, Any]],
    start_y: int,
    *,
    kind: str,
    cover_dir: Any = None,
) -> None:
    color = _ENDING if kind == "ending" else _STARTING
    bg = _ENDING_BG if kind == "ending" else _STARTING_BG
    name_font = _load_font(17, bold=True)
    game_font = _load_font(13)
    time_font = _load_font(15, bold=True)
    chip_font = _load_font(12, bold=True)

    x0 = _MARGIN
    x1 = _WIDTH - _MARGIN
    text_x = x0 + 16 + _COVER_W + 14
    right_x = x1 - 18
    name_max_w = right_x - 190 - text_x
    for index, item in enumerate(items):
        y = start_y + index * (_ROW_H + _ROW_GAP)
        draw.rounded_rectangle(
            (x0, y, x1, y + _ROW_H),
            radius=12,
            fill=_CARD_BG,
            outline=_CARD_BORDER,
            width=1,
        )
        draw.rounded_rectangle(
            (x0 + 1, y + 18, x0 + 5, y + _ROW_H - 18),
            radius=2,
            fill=color,
        )
        code = str(item.get("game") or "")
        label = str(item.get("gameLabel") or code)
        _paste_cover(
            canvas,
            draw,
            cover_dir,
            item.get("coverCache"),
            x0 + 16,
            y + 12,
            _COVER_W,
            _COVER_H,
            code,
            label,
        )

        game_center_y = y + 25
        _paste_game_icon(canvas, draw, code, label, text_x, game_center_y - 10, 20)
        game_text = _truncate(draw, label, game_font, 180)
        _draw_text(
            draw,
            text_x + 26,
            game_center_y,
            game_text,
            game_font,
            _TEXT_MUTED,
            valign="middle",
        )

        name = _truncate(draw, str(item.get("name") or ""), name_font, name_max_w)
        _draw_text(draw, text_x, y + 54, name, name_font, _TEXT, valign="middle")

        at_text = str(item.get("atText") or "").strip()
        if kind == "ending":
            top_text = f"{at_text} 结束".strip()
            days_left = int(item.get("daysLeft") or 0)
            chip = f"剩余 {days_left} 天"
        else:
            top_text = f"{at_text} 开始".strip()
            chip = "即将开始"
        _draw_text(
            draw,
            right_x,
            y + 25,
            top_text,
            time_font,
            color,
            align="right",
            valign="middle",
        )
        _draw_pill(
            draw,
            right_x,
            y + 44,
            chip,
            chip_font,
            fg=color,
            bg=bg,
            height=22,
            pad_x=9,
            align="right",
            right_x=right_x,
        )


def render_activity_notification_image(
    summary: Mapping[str, Any],
    *,
    cover_dir: Any = None,
) -> bytes:
    """把 build_notification_summary 的结果合并渲染为一张 PNG 图片（带活动封面）。"""
    from PIL import Image, ImageDraw  # type: ignore

    ending = list(summary.get("ending") or [])
    starting = list(summary.get("starting") or [])
    height, ending_y, starting_y = _measure_layout(summary)
    canvas = Image.new("RGBA", (_WIDTH, height), _BACKGROUND)
    draw = ImageDraw.Draw(canvas)

    # 顶部标题栏
    header_x0, header_y0 = _MARGIN, _MARGIN
    header_x1, header_y1 = _WIDTH - _MARGIN, _MARGIN + _HEADER_H
    draw.rounded_rectangle(
        (header_x0, header_y0, header_x1, header_y1), radius=20, fill=_HEADER_BG
    )
    _draw_text(
        draw,
        header_x0 + 28,
        header_y0 + 22,
        "BetterMas · 活动日历",
        _load_font(17, bold=True),
        "#9ec5ff",
    )
    _draw_text(
        draw,
        header_x0 + 28,
        header_y0 + 50,
        "未来 7 天活动提醒",
        _load_font(34, bold=True),
        "#ffffff",
    )
    selected_games = list(summary.get("games") or [])
    range_text = _format_range(summary)
    game_count = len(selected_games) if selected_games else 0
    subtitle = f"{range_text} · 已选 {game_count} 款游戏 · 北京时间（UTC+8）"
    _draw_text(
        draw,
        header_x0 + 30,
        header_y0 + 108,
        subtitle,
        _load_font(16),
        _HEADER_MUTED,
    )

    # 右上角统计卡片
    card_left = header_x1 - 28 - 172
    card_right = header_x1 - 28
    metric_font = _load_font(13)
    metric_num_font = _load_font(19, bold=True)
    for offset, (label, count, number_color) in enumerate(
        [
            ("即将结束", len(ending), "#fbbf24"),
            ("即将开始", len(starting), "#93c5fd"),
        ]
    ):
        top = header_y0 + 28 + offset * 54
        draw.rounded_rectangle(
            (card_left, top, card_right, top + 46), radius=12, fill="#2b4f7a"
        )
        _draw_text(
            draw,
            card_left + 16,
            top + 23,
            label,
            metric_font,
            "#dbeafe",
            valign="middle",
        )
        _draw_text(
            draw,
            card_right - 16,
            top + 23,
            f"{count} 项",
            metric_num_font,
            number_color,
            align="right",
            valign="middle",
        )

    if ending:
        _draw_section_header(
            draw,
            ending_y,
            "即将结束",
            len(ending),
            "按结束时间排序",
            _ENDING,
            _ENDING_BG,
        )
        _draw_rows(
            canvas,
            draw,
            ending,
            ending_y + _SECTION_HEADER_H,
            kind="ending",
            cover_dir=cover_dir,
        )

    if starting:
        _draw_section_header(
            draw,
            starting_y,
            "即将开始",
            len(starting),
            "按开始时间排序",
            _STARTING,
            _STARTING_BG,
        )
        _draw_rows(
            canvas,
            draw,
            starting,
            starting_y + _SECTION_HEADER_H,
            kind="starting",
            cover_dir=cover_dir,
        )

    footer_y = height - _MARGIN - 22
    draw.line(
        (_MARGIN, footer_y - _FOOTER_GAP // 2, _WIDTH - _MARGIN, footer_y - _FOOTER_GAP // 2),
        fill="#e2e8f0",
        width=1,
    )
    total = len(ending) + len(starting)
    footer_font = _load_font(13)
    _draw_text(
        draw,
        _MARGIN + 4,
        footer_y,
        f"共 {total} 项活动节点 · {game_count} 款游戏 · 时间均为北京时间（UTC+8）",
        footer_font,
        _TEXT_MUTED,
    )
    _draw_text(
        draw,
        _WIDTH - _MARGIN - 4,
        footer_y,
        "BetterMas 活动日历",
        _load_font(13, bold=True),
        "#94a3b8",
        align="right",
    )

    output = io.BytesIO()
    canvas.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


__all__ = ["render_activity_notification_image"]