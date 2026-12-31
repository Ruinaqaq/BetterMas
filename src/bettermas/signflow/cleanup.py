from __future__ import annotations

from typing import Any

from .state import (
    ERR_AUTH,
    ERR_CAPTCHA,
    STATE_DONE,
    STATE_FAILED,
    STATE_PENDING,
    WAIT_CAPTCHA,
    WAIT_LOGIN,
    now_utc8,
    parse_iso,
)

def assess_cleanup(
    snapshot: dict[str, Any], *, now: Any = None
) -> tuple[bool, list[str], list[str]]:

    retryable: list[str] = []
    problems: list[str] = []
    abnormal = False
    current = now or now_utc8()
    targets = snapshot.get("targets") if isinstance(snapshot, dict) else None
    for target in targets if isinstance(targets, list) else []:
        if not isinstance(target, dict):
            continue
        state = str(target.get("state") or "").strip().lower()
        if state == STATE_DONE:
            continue
        if state == STATE_PENDING:
            due = parse_iso(target.get("dueAt"))
            if due is not None and due > current:
                continue
        abnormal = True
        target_id = str(target.get("id") or "")
        if not target_id:
            continue
        error_code = str(target.get("errorCode") or "").strip().lower()
        wait_kind = str(target.get("waitKind") or "").strip().lower()
        if state == STATE_PENDING or (
            state == STATE_FAILED
            and error_code not in {ERR_AUTH, ERR_CAPTCHA}
            and wait_kind not in {WAIT_LOGIN, WAIT_CAPTCHA}
        ):
            retryable.append(target_id)
        else:
            problems.append(target_id)
    return abnormal, retryable, problems
