"""把「短文字提示 + 通知图片」组织进同一条通知正文。"""

from __future__ import annotations

import html


def build_image_notification_html(
    *,
    title: str,
    caption: str,
    image_id: str,
    alt: str,
) -> str:
    """生成聚合了文字提示与图片引用的 HTML 正文。"""
    return (
        "<div style=\"font-family:inherit;\">"
        f"<p style=\"margin:0 0 6px;\"><b>{html.escape(title)}</b></p>"
        f"<p style=\"margin:0 0 10px;color:#64748b;\">{html.escape(caption)}</p>"
        "<p style=\"margin:0;\">"
        f"<img src=\"notify-image://{image_id}\" alt=\"{html.escape(alt, quote=True)}\" "
        "style=\"max-width:100%;height:auto\"></p></div>"
    )


__all__ = ["build_image_notification_html"]