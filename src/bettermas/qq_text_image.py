"""把 QQ 查询回复渲染成图片，避免信息较多的文字消息在聊天窗口里难以阅读。"""

from __future__ import annotations

import base64
import io
import os
from datetime import datetime
from typing import Any

IMAGE_WIDTH = 960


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


def _normalize_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("✅", "√")
        .replace("⛔", "×")
        .replace("⚠️", "!")
        .replace("⚠", "!")
    )


def _wrap_line(draw, line: str, font, max_width: float) -> list[str]:
    if not line:
        return [""]
    parts: list[str] = []
    current = ""
    for char in line:
        trial = current + char
        if not current or draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            parts.append(current)
            current = char
    if current or not parts:
        parts.append(current)
    return parts


def render_qq_text_image(
    title: str,
    text: str,
    *,
    subtitle: str = "",
) -> bytes:
    """把标题与多行文本绘制成白底卡片风格的 PNG 图片。"""

    from PIL import Image, ImageDraw  # type: ignore

    margin = 32
    header_h = 96
    card_top = margin + header_h + 18
    body_font = _load_font(21)
    line_height = 34
    max_text_width = IMAGE_WIDTH - margin * 2 - 60

    raw_lines = _normalize_text(text).splitlines()
    if not raw_lines:
        raw_lines = ["（无内容）"]

    probe = Image.new("RGB", (10, 10), "#ffffff")
    probe_draw = ImageDraw.Draw(probe)
    wrapped: list[str] = []
    for line in raw_lines:
        wrapped.extend(_wrap_line(probe_draw, line, body_font, max_text_width))

    card_padding = 26
    card_h = card_padding * 2 + len(wrapped) * line_height
    total_height = card_top + card_h + margin

    canvas = Image.new("RGB", (IMAGE_WIDTH, total_height), "#f2f5f9")
    draw = ImageDraw.Draw(canvas)

    # 顶部标题栏
    draw.rounded_rectangle(
        (margin, margin, IMAGE_WIDTH - margin, margin + header_h),
        radius=18,
        fill="#203a5c",
    )
    title_font = _load_font(30, bold=True)
    subtitle_font = _load_font(16)
    draw.text((margin + 26, margin + 16), title, font=title_font, fill="#ffffff")
    sub_text = subtitle or datetime.now().strftime("%Y-%m-%d %H:%M")
    draw.text((margin + 28, margin + 60), sub_text, font=subtitle_font, fill="#c9dbf2")

    # 内容卡片
    draw.rounded_rectangle(
        (margin, card_top, IMAGE_WIDTH - margin, card_top + card_h),
        radius=16,
        fill="#ffffff",
        outline="#e2e8f0",
        width=1,
    )
    y = card_top + card_padding
    for line in wrapped:
        draw.text((margin + 30, y), line, font=body_font, fill="#1f2937")
        y += line_height

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _truncate_to_width(draw, text: str, font, max_width: float) -> str:
    text = str(text or "")
    if max_width <= 0:
        return ""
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
    foreground: str,
    background: str,
    height: int,
    padding: int = 8,
    radius: int = 6,
) -> float:
    width = draw.textlength(text, font=font) + padding * 2
    draw.rounded_rectangle(
        (x, y, x + width, y + height),
        radius=radius,
        fill=background,
    )
    box = draw.textbbox((0, 0), text, font=font)
    text_h = box[3] - box[1]
    draw.text(
        (x + padding, y + (height - text_h) / 2 - box[1]),
        text,
        font=font,
        fill=foreground,
    )
    return width


def _decode_png_base64(value: Any):
    from PIL import Image  # type: ignore

    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        return Image.open(io.BytesIO(base64.b64decode(raw))).convert("RGBA")
    except Exception:  # noqa: BLE001
        return None


def _paste_plugin_icon(canvas, draw, icon_data: Any, name: str, x: int, y: int, size: int) -> None:
    from PIL import Image, ImageDraw  # type: ignore

    icon = _decode_png_base64(icon_data)
    if icon is not None:
        try:
            icon = icon.resize((size, size), Image.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, size - 1, size - 1), radius=11, fill=255
            )
            canvas.paste(icon, (x, y), mask)
            return
        except Exception:  # noqa: BLE001
            pass

    # 无头像时使用首字占位块
    draw.rounded_rectangle(
        (x, y, x + size, y + size),
        radius=11,
        fill="#eaf4ff",
    )
    label = (str(name or "?").strip() or "?")[:1]
    font = _load_font(24, bold=True)
    box = draw.textbbox((0, 0), label, font=font)
    draw.text(
        (x + (size - (box[2] - box[0])) / 2 - box[0], y + (size - (box[3] - box[1])) / 2 - box[1]),
        label,
        font=font,
        fill="#1677ff",
    )


def render_plugin_cards_image(
    cards: list[dict[str, Any]],
    *,
    subtitle: str = "",
) -> bytes:
    """把插件列表渲染成两列卡片图（头像、名称、版本、描述与启用开关）。"""

    from PIL import Image, ImageDraw  # type: ignore

    cards = list(cards)
    if not cards:
        raise ValueError("插件列表为空")

    width = 1280
    margin = 24
    gap = 14
    card_w = (width - margin * 2 - gap) // 2
    card_h = 104
    header_h = 76
    rows = (len(cards) + 1) // 2
    total_height = margin + header_h + rows * card_h + max(0, rows - 1) * gap + margin

    canvas = Image.new("RGB", (width, total_height), "#f5f6f8")
    draw = ImageDraw.Draw(canvas)

    title_font = _load_font(27, bold=True)
    subtitle_font = _load_font(16)
    name_font = _load_font(21, bold=True)
    meta_font = _load_font(15)
    desc_font = _load_font(15)
    tag_font = _load_font(13, bold=True)
    status_font = _load_font(13, bold=True)

    enabled_count = sum(1 for card in cards if card.get("enabled"))
    draw.text((margin, margin + 4), "AUTO-MAS 插件", font=title_font, fill="#1f2937")
    summary = f"共 {len(cards)} 个 · 已启用 {enabled_count} 个"
    summary_w = draw.textlength(summary, font=subtitle_font)
    draw.text((width - margin - summary_w, margin + 12), summary, font=subtitle_font, fill="#6b7280")
    if subtitle:
        stamp = subtitle
    else:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    stamp_w = draw.textlength(stamp, font=_load_font(13))
    draw.text((width - margin - stamp_w, margin + 38), stamp, font=_load_font(13), fill="#9ca3af")

    grid_top = margin + header_h
    for index, card in enumerate(cards):
        row = index // 2
        col = index % 2
        x0 = margin + col * (card_w + gap)
        y0 = grid_top + row * (card_h + gap)

        enabled = bool(card.get("enabled"))
        draw.rounded_rectangle(
            (x0, y0, x0 + card_w, y0 + card_h),
            radius=14,
            fill="#ffffff",
            outline="#e5e7eb",
            width=1,
        )

        _paste_plugin_icon(canvas, draw, card.get("icon_png"), card.get("name", ""), x0 + 16, y0 + 26, 52)

        # 右侧状态标签与开关
        toggle_w = 44
        toggle_h = 24
        toggle_x = x0 + card_w - 16 - toggle_w
        status_text = "已启用" if enabled else "已停用"
        status_w = draw.textlength(status_text, font=status_font) + 16
        status_x = toggle_x - 10 - status_w
        text_x = x0 + 82
        text_right = status_x - 12
        text_width = max(40, text_right - text_x)

        title_y = y0 + 15
        desc_y = y0 + 55

        name = str(card.get("name") or "未知插件").strip() or "未知插件"
        version = str(card.get("version") or "").strip()
        tag_label = ""
        if card.get("local"):
            tag_label = "本地"
        elif card.get("official"):
            tag_label = "官方"
        tag_w = (draw.textlength(tag_label, font=tag_font) + 14) if tag_label else 0
        version_w = (draw.textlength(version, font=meta_font) + 8) if version else 0
        name_max = text_width - version_w - (tag_w + 8 if tag_w else 0)
        display_name = _truncate_to_width(draw, name, name_font, max(40, name_max))
        cursor = text_x
        draw.text((cursor, title_y), display_name, font=name_font, fill="#1f2937")
        cursor += draw.textlength(display_name, font=name_font)
        if version:
            draw.text((cursor + 8, title_y + 5), version, font=meta_font, fill="#8c8c8c")
            cursor += 8 + draw.textlength(version, font=meta_font)
        if tag_label:
            _draw_pill(
                draw,
                cursor + 8,
                title_y + 2,
                tag_label,
                tag_font,
                foreground="#1677ff" if tag_label == "官方" else "#6b7280",
                background="#e6f4ff" if tag_label == "官方" else "#f0f2f5",
                height=22,
                padding=7,
                radius=5,
            )

        description = str(card.get("description") or "").strip()
        description = " ".join(
            part.strip() for part in description.replace("\r", "\n").split("\n") if part.strip()
        )
        if not description:
            description = "暂无描述"
        description = _truncate_to_width(draw, description, desc_font, text_width)
        draw.text((text_x, desc_y), description, font=desc_font, fill="#8a94a6")

        # 状态标签
        _draw_pill(
            draw,
            status_x,
            y0 + card_h // 2 - 14,
            status_text,
            status_font,
            foreground="#16a34a" if enabled else "#8c8c8c",
            background="#eaf8ef" if enabled else "#f2f3f5",
            height=28,
            padding=8,
            radius=14,
        )

        # 开关
        toggle_y = y0 + card_h // 2 - toggle_h // 2
        track_color = "#1677ff" if enabled else "#d7dce3"
        draw.rounded_rectangle(
            (toggle_x, toggle_y, toggle_x + toggle_w, toggle_y + toggle_h),
            radius=toggle_h // 2,
            fill=track_color,
        )
        knob_size = 18
        knob_x = (
            toggle_x + toggle_w - knob_size - 3
            if enabled
            else toggle_x + 3
        )
        draw.ellipse(
            (knob_x, toggle_y + 3, knob_x + knob_size, toggle_y + 3 + knob_size),
            fill="#ffffff",
        )

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
