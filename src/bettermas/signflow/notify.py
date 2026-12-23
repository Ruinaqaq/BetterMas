"""BetterMas 签到结果通知：随 AUTO-MAS 通知渠道附送签到摘要。"""

from __future__ import annotations

import asyncio
import html
import logging
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger("bettermas.signflow.notify")

_STATUS_TEXT = {
    "success": "成功",
    "already": "已完成",
    "skipped": "跳过",
    "failed": "失败",
    "risk": "风控",
}

_DEFAULT_PROVIDER_LABELS = {
    "miyoushe": "米游社",
    "skland": "森空岛",
    "kuro": "库街区",
    "taygedo": "塔吉多",
    "cloud_genshin": "云原神",
    "cloud_starrail": "云·星穹铁道",
}


def _collect_rows(
    targets: Iterable[Mapping[str, Any]],
    target_ids: set[str] | None,
    provider_labels: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for target in targets:
        if not isinstance(target, Mapping):
            continue
        target_id = str(target.get("id") or "")
        if target_ids is not None and target_id not in target_ids:
            continue
        account_name = str(
            target.get("accountName") or target.get("account_name") or target.get("name") or ""
        ).strip()
        provider_id = str(target.get("provider") or "").strip()
        provider_label = str(
            target.get("providerLabel")
            or target.get("provider_label")
            or (provider_labels or {}).get(provider_id)
            or _DEFAULT_PROVIDER_LABELS.get(provider_id)
            or ""
        ).strip()
        results = target.get("results") or []
        if not isinstance(results, list) or not results:
            state = str(target.get("state") or "").strip().lower()
            error_code = str(target.get("errorCode") or "").strip().lower()
            wait_kind = str(target.get("waitKind") or "").strip().lower()
            error = str(target.get("error") or "").strip()
            if state not in ("waiting", "blocked", "failed"):
                continue
            if error_code == "auth" or wait_kind == "login":
                status = "failed"
                reason = error or "登录凭据已失效，请重新登录后再试"
            elif error_code == "captcha" or wait_kind == "captcha":
                status = "risk"
                reason = error or "需要人机验证 / 风控，请稍后重试或手动重置"
            else:
                status = "failed"
                reason = error or "签到未成功"
            label = provider_label or "签到"
            rows.append(
                {
                    "account": account_name,
                    "platform": provider_label,
                    "name": label,
                    "status": status,
                    "statusText": _STATUS_TEXT.get(status, status),
                    "detail": reason,
                }
            )
            continue
        for result in results:
            if not isinstance(result, Mapping):
                continue
            status = str(result.get("status") or "failed").strip().lower()
            if result.get("optional") and status == "skipped":
                continue
            label = str(result.get("name") or result.get("key") or "").strip() or provider_label
            reward = str(result.get("reward") or "").strip()
            reason = str(result.get("reason") or "").strip()
            if status in ("success", "already") and reward:
                detail = reward
            elif status in ("failed", "risk"):
                detail = reason or reward
            else:
                detail = reason or reward
            rows.append(
                {
                    "account": account_name,
                    "platform": provider_label,
                    "name": label,
                    "status": status,
                    "statusText": _STATUS_TEXT.get(status, status),
                    "detail": detail,
                }
            )
    return rows


def build_signflow_notification(
    snapshot: Mapping[str, Any], target_ids: Iterable[str] | None = None
) -> dict[str, Any]:
    """根据 engine snapshot 构造通知标题、纯文本与简易 HTML。"""

    id_filter = {str(item) for item in target_ids} if target_ids is not None else None
    targets = snapshot.get("targets") or []
    provider_labels = snapshot.get("providerLabels")
    if not isinstance(provider_labels, Mapping):
        provider_labels = {}
    rows = _collect_rows(
        targets if isinstance(targets, list) else [], id_filter, provider_labels
    )
    date_text = str(snapshot.get("today") or snapshot.get("period") or "").strip()
    title = "签到结果"
    if not rows:
        return {"empty": True, "title": title, "text": "本次没有需要通知的签到结果。", "html": "", "rows": []}

    success = sum(1 for row in rows if row["status"] in ("success", "already"))
    failed = sum(1 for row in rows if row["status"] in ("failed", "risk"))
    lines: list[str] = []
    html_lines: list[str] = []
    if date_text:
        lines.append(f"日期：{date_text}")
        html_lines.append(f"<p>日期：{html.escape(date_text)}</p>")
    lines.append(f"成功 {success} 项，失败/风控 {failed} 项")
    current_account = None
    for row in rows:
        account = row["account"] or "未命名账号"
        if account != current_account:
            current_account = account
            lines.append(f"【{account}】")
            html_lines.append(f"<p><b>【{html.escape(account)}】</b></p>")
        detail = f"：{row['detail']}" if row["detail"] else ""
        prefix = f"{row['platform']}·" if row["platform"] and row["platform"] not in row["name"] else ""
        line = f"- {prefix}{row['name']} [{row['statusText']}]{detail}"
        lines.append(line)
        html_lines.append(f"<div>{html.escape(line)}</div>")
    return {
        "empty": False,
        "title": f"{title}（成功 {success} / 失败 {failed}）",
        "text": "\n".join(lines),
        "html": "<div>" + "".join(html_lines) + "</div>",
        "rows": rows,
        "success": success,
        "failed": failed,
    }


async def send_signflow_notification(
    snapshot: Mapping[str, Any],
    target_ids: Iterable[str] | None = None,
    *,
    attempts: int = 1,
) -> dict[str, Any]:
    """通过宿主全局通知渠道发送签到结果；失败返回原因而不抛异常。"""

    summary = build_signflow_notification(snapshot, target_ids)
    if summary.get("empty"):
        return {"ok": False, "skipped": True, "reason": "empty", "title": summary["title"]}
    try:
        from auto_mas_core.notify import Notify, NotifyPayload  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "skipped": False,
            "title": summary["title"],
            "message": f"签到通知发送失败：通知模块不可用（{type(exc).__name__}: {exc}）",
        }
    payload = NotifyPayload(title=summary["title"], text=summary["text"], html=summary["html"])
    try:
        dispatch = await Notify.send_global(
            payload,
            include_system=False,
            empty_policy="skip",
            attempts=max(1, int(attempts)),
            retry_delay=1.0,
        )
    except Exception as exc:  # noqa: BLE001 - 通知异常不影响签到主流程
        logger.warning("bettermas.signflow: 发送签到通知失败：%s", exc)
        return {
            "ok": False,
            "skipped": False,
            "title": summary["title"],
            "message": f"签到通知发送失败：{type(exc).__name__}: {exc}",
        }
    sent = len(getattr(dispatch, "succeeded", ()) or ())
    attempted = int(getattr(dispatch, "attempted", 0) or 0)
    if sent <= 0:
        reason = "未配置可用的通知渠道" if attempted <= 0 else "通知渠道均发送失败"
        return {
            "ok": False,
            "skipped": False,
            "title": summary["title"],
            "sent": sent,
            "attempted": attempted,
            "message": f"签到通知发送失败：{reason}",
        }
    return {
        "ok": True,
        "title": summary["title"],
        "sent": sent,
        "attempted": attempted,
        "rows": len(summary["rows"]),
    }


async def send_signflow_test_notification() -> dict[str, Any]:
    """发送一条带虚假签到结果图片的测试通知，用于验证通知效果；不触发真实签到。"""

    from .notify_preview import build_signflow_test_snapshot, render_signflow_test_image

    snapshot = build_signflow_test_snapshot()
    summary = build_signflow_notification(snapshot)
    if summary.get("empty"):
        return {"ok": False, "message": "测试通知没有可展示的签到行"}
    try:
        from auto_mas_core.notify import (  # type: ignore
            NotificationImage,
            Notify,
            NotifyPayload,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "title": "签到结果（测试通知）",
            "message": f"测试通知发送失败：通知模块不可用（{type(exc).__name__}: {exc}）",
        }
    try:
        image_bytes = await asyncio.to_thread(
            render_signflow_test_image,
            summary["rows"],
            date_text=str(snapshot.get("today") or ""),
            success=int(summary.get("success") or 0),
            failed=int(summary.get("failed") or 0),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("bettermas.signflow: 生成测试通知图片失败：%s", exc)
        return {
            "ok": False,
            "title": "签到结果（测试通知）",
            "message": f"测试通知发送失败：生成图片失败（{type(exc).__name__}: {exc}）",
        }

    title = "签到结果（测试通知）"
    note = (
        "这是一条 BetterMas 签到测试通知，以下为虚假签到数据，不会触发真实签到；"
        "附带的图片仅用于测试通知效果，真实签到通知只发送文字结果。"
    )
    image_id = "bettermas-signflow-test"
    text = f"{note}\n\n{summary['text']}"
    lines_html = "".join(
        f"<div>{html.escape(line)}</div>" for line in text.splitlines() if line.strip()
    )
    body_html = (
        "<div style=\"font-family:inherit;\">"
        f"<p style=\"margin:0 0 8px;\"><b>{html.escape(title)}</b></p>"
        f"{lines_html}"
        "<p style=\"margin:10px 0 0;\">"
        f"<img src=\"notify-image://{image_id}\" alt=\"虚假签到结果\" "
        "style=\"max-width:100%;height:auto\"></p></div>"
    )
    payload = NotifyPayload(
        title=title,
        text=text,
        html=body_html,
        images=(
            NotificationImage(
                id=image_id,
                data=image_bytes,
                alt="虚假签到结果",
                mime_type="image/png",
            ),
        ),
    )
    try:
        dispatch = await Notify.send_global(
            payload,
            include_system=False,
            empty_policy="skip",
            attempts=1,
            retry_delay=1.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("bettermas.signflow: 发送测试通知失败：%s", exc)
        return {"ok": False, "title": title, "message": f"测试通知发送失败：{type(exc).__name__}: {exc}"}
    sent = len(getattr(dispatch, "succeeded", ()) or ())
    attempted = int(getattr(dispatch, "attempted", 0) or 0)
    if sent <= 0:
        reason = "未配置可用的通知渠道" if attempted <= 0 else "通知渠道均发送失败"
        return {
            "ok": False,
            "title": title,
            "sent": sent,
            "attempted": attempted,
            "message": f"测试通知发送失败：{reason}",
        }
    return {
        "ok": True,
        "title": title,
        "sent": sent,
        "attempted": attempted,
        "message": "测试通知已发送",
        "imageBytes": len(image_bytes),
        "rows": len(summary["rows"]),
    }