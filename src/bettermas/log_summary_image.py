"""日志汇总长图：按游戏生成材料汇总图片，并借用 AUTO-MAS 通知发送给已配置的渠道。"""

from __future__ import annotations

import asyncio
import html as html_lib
import io
import os
import re
from pathlib import Path
from typing import Any

from . import item_icons, log_summary

IMAGE_WIDTH = 960
MAX_TILES = 32
GRID_COLUMNS = 4
_TEXT_TOP_ITEMS = 12
_IMAGE_BACKGROUND = "#f2f5f9"
_HEADER_BACKGROUND = "#203a5c"
_CELL_BACKGROUND = "#ffffff"
_CELL_BORDER = "#e2e8f0"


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


def _truncate_text(draw, text: str, font, max_width: float) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    result = text
    while result and draw.textlength(result + ellipsis, font=font) > max_width:
        result = result[:-1]
    return (result + ellipsis) if result else ellipsis


def _paste_icon(
    canvas,
    draw,
    data_dir: str | os.PathLike[str],
    name: str,
    x: int,
    y: int,
    size: int,
    wiki: str = "",
) -> None:
    from PIL import Image  # type: ignore

    icon_path = item_icons.ensure_icon(data_dir, name, allow_download=False, wiki=wiki)
    if icon_path is not None:
        try:
            with Image.open(icon_path) as image:
                icon = image.convert("RGBA").resize((size, size), Image.LANCZOS)
            canvas.paste(icon, (x, y), icon)
            return
        except Exception:
            pass
    # 没有图标时画一个带首字的圆角占位块
    radius = 10
    draw.rounded_rectangle(
        (x, y, x + size, y + size),
        radius=radius,
        fill="#eef2f7",
        outline=_CELL_BORDER,
        width=1,
    )
    font = _load_font(max(14, size // 2), bold=True)
    label = (str(name or "?").strip() or "?")[:1]
    box = draw.textbbox((0, 0), label, font=font)
    text_w = box[2] - box[0]
    text_h = box[3] - box[1]
    draw.text(
        (x + (size - text_w) / 2 - box[0], y + (size - text_h) / 2 - box[1]),
        label,
        font=font,
        fill="#8a95a5",
    )


def render_summary_image(
    game: str,
    materials: list[dict[str, Any]],
    *,
    days: int,
    window_start: str,
    window_end: str,
    data_dir: str | os.PathLike[str],
) -> bytes:
    """把某个游戏的材料按数量排序绘制成一张 PNG 长图。"""
    from PIL import Image, ImageDraw  # type: ignore

    tiles = materials[:MAX_TILES]
    margin = 32
    gap = 12
    cell_w = (IMAGE_WIDTH - margin * 2 - gap * (GRID_COLUMNS - 1)) // GRID_COLUMNS
    cell_h = 84
    header_h = 118
    rows = max(1, (len(tiles) + GRID_COLUMNS - 1) // GRID_COLUMNS)

    grid_y = margin + header_h + 16
    grid_h = rows * cell_h + max(0, rows - 1) * gap
    footer_y = grid_y + grid_h + 20
    height = footer_y + 24 + margin

    canvas = Image.new("RGBA", (IMAGE_WIDTH, height), _IMAGE_BACKGROUND)
    draw = ImageDraw.Draw(canvas)

    # 顶部标题栏
    draw.rounded_rectangle(
        (margin, margin, IMAGE_WIDTH - margin, margin + header_h),
        radius=18,
        fill=_HEADER_BACKGROUND,
    )
    title_font = _load_font(30, bold=True)
    subtitle_font = _load_font(17)
    badge_font = _load_font(18, bold=True)
    draw.text((margin + 26, margin + 22), "BetterMas · 日志汇总", font=title_font, fill="#ffffff")
    subtitle = f"{game} ｜ 最近 {days} 天（{window_start} ~ {window_end}）"
    draw.text((margin + 28, margin + 72), subtitle, font=subtitle_font, fill="#c9dbf2")

    badge = f"共 {len(materials)} 种材料"
    badge_w = draw.textlength(badge, font=badge_font) + 30
    badge_x1 = IMAGE_WIDTH - margin - 24
    badge_x0 = badge_x1 - badge_w
    draw.rounded_rectangle(
        (badge_x0, margin + 24, badge_x1, margin + 24 + 38),
        radius=19,
        fill="#2e5b8f",
    )
    box = draw.textbbox((0, 0), badge, font=badge_font)
    draw.text(
        (badge_x0 + (badge_w - (box[2] - box[0])) / 2, margin + 24 + (38 - (box[3] - box[1])) / 2 - box[1]),
        badge,
        font=badge_font,
        fill="#ffffff",
    )

    name_font = _load_font(17, bold=True)
    qty_font = _load_font(21, bold=True)
    for index, material in enumerate(tiles):
        row = index // GRID_COLUMNS
        col = index % GRID_COLUMNS
        x = margin + col * (cell_w + gap)
        y = grid_y + row * (cell_h + gap)
        draw.rounded_rectangle(
            (x, y, x + cell_w, y + cell_h),
            radius=12,
            fill=_CELL_BACKGROUND,
            outline=_CELL_BORDER,
            width=1,
        )
        _paste_icon(
            canvas,
            draw,
            data_dir,
            str(material.get("name") or ""),
            x + 12,
            y + (cell_h - 56) // 2,
            56,
            game,
        )
        text_x = x + 78
        text_max_w = cell_w - 78 - 10
        name = _truncate_text(draw, str(material.get("name") or ""), name_font, text_max_w)
        draw.text((text_x, y + 14), name, font=name_font, fill="#243b53")
        qty = f"×{int(material.get('qty') or 0):,}"
        draw.text((text_x, y + 42), qty, font=qty_font, fill="#1f5fa8")

    footer_font = _load_font(13)
    draw.text(
        (margin + 4, footer_y),
        "数量按日志统计，掉落与拾取按拾取次数计算",
        font=footer_font,
        fill="#7b8794",
    )
    if len(materials) > MAX_TILES:
        footer_right = f"仅展示数量最高的 {MAX_TILES} 种 · 共 {len(materials)} 种材料"
    else:
        footer_right = f"共 {len(materials)} 种材料"
    right_w = draw.textlength(footer_right, font=footer_font)
    draw.text(
        (IMAGE_WIDTH - margin - 4 - right_w, footer_y),
        footer_right,
        font=footer_font,
        fill="#7b8794",
    )

    output = io.BytesIO()
    canvas.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


def _build_text(game: str, materials: list[dict[str, Any]], days: int, window_start: str, window_end: str) -> str:
    lines = [
        f"【{game}】最近 {days} 天材料汇总（{window_start} ~ {window_end}）",
        f"共收集 {len(materials)} 种材料：",
    ]
    for index, material in enumerate(materials[:_TEXT_TOP_ITEMS], start=1):
        lines.append(f"{index}. {material.get('name')} ×{int(material.get('qty') or 0):,}")
    if len(materials) > _TEXT_TOP_ITEMS:
        lines.append(f"… 另有 {len(materials) - _TEXT_TOP_ITEMS} 种材料，详见附图")
    else:
        lines.append("完整汇总见附图。")
    return "\n".join(lines)


def _build_html(game: str, materials: list[dict[str, Any]], days: int, window_start: str, window_end: str, image_id: str, alt: str) -> str:
    lines = [
        f"<p style=\"margin:0 0 8px;font-weight:600;font-size:15px\">{html_lib.escape(game)} · 最近 {days} 天材料汇总</p>",
        f"<p style=\"margin:0 0 8px;color:#666\">{html_lib.escape(window_start)} ~ {html_lib.escape(window_end)}，共 {len(materials)} 种材料</p>",
    ]
    for material in materials[:_TEXT_TOP_ITEMS]:
        lines.append(
            "<p style=\"margin:0 0 4px\">"
            f"{html_lib.escape(str(material.get('name') or ''))} ×{int(material.get('qty') or 0):,}"
            "</p>"
        )
    if len(materials) > _TEXT_TOP_ITEMS:
        lines.append(f"<p style=\"margin:0 0 4px;color:#888\">… 另有 {len(materials) - _TEXT_TOP_ITEMS} 种材料</p>")
    lines.append(
        f"<p style=\"margin:10px 0 0\"><img src=\"notify-image://{image_id}\" "
        f"alt=\"{html_lib.escape(alt, quote=True)}\" style=\"max-width:100%;height:auto\"></p>"
    )
    return "<div style=\"font-family:sans-serif;font-size:14px;line-height:1.6;color:#333\">" + "".join(lines) + "</div>"


def _safe_software_slug(software: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", str(software or "other")).strip("-") or "other"
    return slug[:32]


def build_summary_specs(
    data_dir: str | os.PathLike[str], days: int
) -> list[dict[str, Any]]:
    """按游戏生成汇总图与通知内容（不发送）。"""
    days = log_summary._clamp_days(days)
    store = log_summary.load_store(data_dir)
    window_start = log_summary._window_start_date(days)
    window_end = log_summary._window_end_date()
    groups = log_summary.group_entries_by_game(store, days)
    ordered = sorted(
        groups.values(),
        key=lambda group: (
            -sum(int(item.get("qty") or 0) for item in group.get("materials") or []),
            str(group.get("game") or ""),
        ),
    )
    specs: list[dict[str, Any]] = []
    image_dir = Path(data_dir) / "summary_images"
    # 先把所有待绘制材料的图标并发补齐（缓存命中时几乎无开销）
    try:
        all_names: list[tuple[str, str]] = []
        for group in ordered:
            software = str(group.get("software") or "").strip()
            game = str(group.get("game") or "").strip()
            hint = f"{software} {game}".strip()
            for material in group.get("materials") or []:
                material_name = str(material.get("name") or "").strip()
                if material_name:
                    all_names.append((material_name, hint))
        item_icons.prefetch_icons(data_dir, all_names)
    except Exception:
        pass
    for group in ordered:
        materials = group.get("materials") or []
        if not materials:
            continue
        software = str(group.get("software") or "other")
        game = str(group.get("game") or software)
        slug = _safe_software_slug(software)
        image_id = f"log-summary-{slug}"
        alt = f"{game}材料汇总"
        png = render_summary_image(
            game,
            materials,
            days=days,
            window_start=window_start,
            window_end=window_end,
            data_dir=data_dir,
        )
        image_path = ""
        try:
            image_dir.mkdir(parents=True, exist_ok=True)
            target = image_dir / f"summary-{slug}.png"
            target.write_bytes(png)
            image_path = str(target)
        except OSError:
            pass
        specs.append(
            {
                "software": software,
                "game": game,
                "title": f"日志汇总 · {game}",
                "text": _build_text(game, materials, days, window_start, window_end),
                "html": _build_html(game, materials, days, window_start, window_end, image_id, alt),
                "imageId": image_id,
                "alt": alt,
                "png": png,
                "imagePath": image_path,
                "materialCount": len(materials),
                "days": days,
                "windowStart": window_start,
                "windowEnd": window_end,
            }
        )
    return specs


async def send_summary_notifications(
    data_dir: str | os.PathLike[str],
    days: int,
    *,
    attempts: int = 2,
    retry_delay: float = 2.0,
) -> dict[str, Any]:
    """为每个游戏生成一张材料汇总图，并通过 AUTO-MAS 全局通知渠道发送。"""
    specs = await asyncio.to_thread(build_summary_specs, data_dir, days)
    if not specs:
        return {"sent": 0, "attempted": 0, "games": [], "empty": True}
    try:
        from auto_mas_core.notify import NotificationImage, Notify, NotifyPayload
    except Exception as exc:  # pragma: no cover - 宿主外独立运行
        return {
            "sent": 0,
            "attempted": 0,
            "games": [],
            "error": f"通知模块不可用: {exc}",
        }

    results: list[dict[str, Any]] = []
    total_attempted = 0
    total_succeeded = 0
    for spec in specs:
        row: dict[str, Any] = {
            "software": spec["software"],
            "game": spec["game"],
            "title": spec["title"],
            "attempted": 0,
            "succeeded": 0,
            "failed": [],
            "imagePath": spec.get("imagePath") or "",
            "error": "",
        }
        try:
            payload = NotifyPayload(
                title=spec["title"],
                text=spec["text"],
                html=spec["html"],
                images=(
                    NotificationImage(
                        id=spec["imageId"],
                        data=spec["png"],
                        alt=spec["alt"],
                        mime_type="image/png",
                    ),
                ),
            )
            dispatch = await Notify.send_global(
                payload,
                include_system=False,
                empty_policy="skip",
                attempts=attempts,
                retry_delay=retry_delay,
            )
            succeeded = len(dispatch.succeeded)
            row["attempted"] = int(dispatch.attempted)
            row["succeeded"] = succeeded
            row["failed"] = list(dispatch.failed)
            if succeeded:
                total_succeeded += 1
            total_attempted += int(dispatch.attempted)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
        results.append(row)
    return {
        "sent": total_succeeded,
        "attempted": total_attempted,
        "games": results,
    }