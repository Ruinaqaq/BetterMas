"""signflow 引擎：调度、状态迁移、重试退避、崩溃恢复与并发控制。

状态机（每个 target 每个周期一条记录）：

    pending ──▶ running ──▶ done
                   │
                   ├─ 可重试失败 ──▶ failed（nextRetryAt 到点自动重试；次数耗尽后为 null）
                   ├─ 登录态失效 ──▶ waiting(waitKind=login)
                   ├─ 人机验证 ────▶ waiting(waitKind=captcha, waitUntil=周期结束)
                   └─ 不可恢复 ────▶ blocked

调度采用「算下次到期 + 事件唤醒」：不轮询秒表，读取账本按需计算 due/retry 时间，
最长 60 秒重新校一次表，防止系统休眠或改时间导致错过触发。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import store as store_mod
from .state import (
    DEFAULT_DAILY_TIME,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_RESET_HOUR,
    ERR_AUTH,
    ERR_CAPTCHA,
    ERR_INTERRUPTED,
    ERR_NO_PROVIDER,
    ERR_PLATFORM,
    MAX_CONCURRENT,
    MAX_ERROR_LENGTH,
    OK_STATUSES,
    RESULT_RISK,
    STATE_BLOCKED,
    STATE_DONE,
    STATE_FAILED,
    STATE_PENDING,
    STATE_RUNNING,
    STATE_WAITING,
    STATES,
    SUCCESS_STATUSES,
    WAIT_CAPTCHA,
    WAIT_KINDS,
    WAIT_LOGIN,
    GameResult,
    Outcome,
    SignError,
    Target,
    backoff_seconds,
    clamp_attempts,
    clamp_reset_hour,
    due_at,
    iso,
    normalize_hhmm,
    now_utc8,
    parse_iso,
    period_end,
    period_key,
    required_failed,
)

logger = logging.getLogger("bettermas.signflow.engine")


class SignFlowBusyError(ValueError):
    """目标正在执行中，拒绝重复触发。"""


@dataclass(slots=True)
class SignFlowSettings:
    """从插件配置投影出来的 signflow 运行期设置。

    每日签到时间 / 重置小时已从设置页移除：签到改由启动 AUTO-MAS、脚本开始运行
    或手动点击触发；``daily_time`` 仅保留给显式配置了 ``target.time`` 的旧自定义
    目标，内置 Provider 的 target 不带时间，因此不会按时刻自动签到。
    """

    enabled: bool = False
    daily_time: str = DEFAULT_DAILY_TIME
    reset_hour: int = DEFAULT_RESET_HOUR
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    notify: bool = True
    auto_on_startup: bool = False
    auto_on_script_run: bool = False
    miyoushe_coin: bool = False
    kuro_coin: bool = False
    taygedo_coin: bool = False

    def normalized(self) -> "SignFlowSettings":
        auto_startup = bool(self.auto_on_startup)
        auto_script = bool(self.auto_on_script_run) and not auto_startup
        return SignFlowSettings(
            enabled=bool(self.enabled),
            daily_time=normalize_hhmm(self.daily_time),
            reset_hour=clamp_reset_hour(self.reset_hour),
            max_attempts=clamp_attempts(self.max_attempts),
            notify=bool(self.notify),
            auto_on_startup=auto_startup,
            auto_on_script_run=auto_script,
            miyoushe_coin=bool(self.miyoushe_coin),
            kuro_coin=bool(self.kuro_coin),
            taygedo_coin=bool(self.taygedo_coin),
        )


class SignFlowEngine:
    """签到账本状态机与调度核心。不依赖宿主 SDK，测试可直接注入 runner / 时钟。"""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        targets_provider: Callable[[], Iterable[Target]] | None = None,
        runners: Mapping[str, Callable[[Target], Any]] | None = None,
        settings_provider: Callable[[], SignFlowSettings] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._targets_provider = targets_provider or (lambda: ())
        self._runners = dict(runners or {})
        self._settings_provider = settings_provider or SignFlowSettings
        self._clock = clock or now_utc8
        self._store = store_mod.load_store(self._data_dir)
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(MAX_CONCURRENT)
        self._inflight: dict[str, asyncio.Task[None]] = {}
        # 凭据更新时仍在执行的目标：等旧任务收尾后若因登录失效停下，再重置为新 Token 的 pending。
        self._reset_after_inflight: set[str] = set()
        self._wake = asyncio.Event()
        self._closed = False

    # ── 基础访问 ────────────────────────────────────────────────────────────

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def settings(self) -> SignFlowSettings:
        try:
            return self._settings_provider().normalized()
        except Exception:
            logger.exception("bettermas.signflow: 读取签到设置失败，按关闭处理")
            return SignFlowSettings()

    def targets(self) -> list[Target]:
        """读取当前可调度的 target 列表（去重、保持来源顺序）。"""

        try:
            raw = list(self._targets_provider() or ())
        except Exception:
            logger.exception("bettermas.signflow: 读取签到目标失败")
            return []
        out: list[Target] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, Target) or not item.id or item.id in seen:
                continue
            seen.add(item.id)
            out.append(item)
        return out

    def register_runner(self, provider: str, runner: Callable[[Target], Any]) -> None:
        self._runners[str(provider)] = runner

    def runner_names(self) -> list[str]:
        return sorted(self._runners)

    # ── 唤醒 ────────────────────────────────────────────────────────────────

    def wake(self) -> None:
        """配置变更 / 手动触发 / 登录完成后唤醒调度循环。"""

        self._wake.set()

    def clear_wake(self) -> None:
        self._wake.clear()

    async def wait_wake(self, timeout: float) -> bool:
        """等待唤醒事件或超时；返回是否被唤醒。"""

        try:
            await asyncio.wait_for(self._wake.wait(), timeout=max(0.0, float(timeout)))
            return True
        except asyncio.TimeoutError:
            return False

    # ── 生命周期 ────────────────────────────────────────────────────────────

    def recover(self, now: datetime | None = None) -> int:
        """启动 / 停用后恢复：把遗留的 running 记成 interrupted，等待立即补跑。"""

        now = now or self._clock()
        changed = 0
        for target_id, record in list(self._store["targets"].items()):
            if not isinstance(record, dict) or target_id in self._inflight:
                continue
            if record.get("state") != STATE_RUNNING:
                continue
            self._recover_running_locked(record, now)
            changed += 1
        if changed:
            self._store["updatedAt"] = iso(now)
            store_mod.save_store(self._data_dir, self._store)
        return changed

    def _recover_running_locked(self, record: dict[str, Any], now: datetime) -> None:
        record["state"] = STATE_FAILED
        record["errorCode"] = ERR_INTERRUPTED
        record["error"] = "上次执行被中断"
        record["finishedAt"] = iso(now)
        record["runId"] = ""
        if int(record.get("attempt") or 0) < int(record.get("maxAttempts") or 1):
            record["nextRetryAt"] = iso(now)
        else:
            record["nextRetryAt"] = None

    async def stop(self) -> None:
        """停用插件：取消在途执行，并把中断记成 interrupted。"""

        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 停用不能被残留异常挡住
                logger.debug("bettermas.signflow: 停止在途任务时异常", exc_info=True)
        self._inflight.clear()
        try:
            self.recover()
        except Exception:  # noqa: BLE001 - 停用收尾失败不阻塞插件停用
            logger.exception("bettermas.signflow: 停用后恢复 running 记录失败")

    async def wait_idle(self) -> None:
        """等待所有在途执行结束（测试 / 收尾用）。"""

        tasks = [task for task in self._inflight.values() if not task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ── 记录与周期 ──────────────────────────────────────────────────────────

    def _ensure_record_locked(
        self, target: Target, now: datetime, settings: SignFlowSettings
    ) -> tuple[dict[str, Any], bool]:
        period = period_key(now, settings.reset_hour)
        current = self._store["targets"].get(target.id)
        updated = store_mod.roll_record(current, period, settings.max_attempts, now)
        changed = current != updated

        if updated.get("state") == STATE_WAITING and updated.get("waitUntil"):
            until = parse_iso(updated.get("waitUntil"))
            if until is not None and now >= until:
                # waiting 超时：本周期不再自动重试，等手动重试或下个周期
                updated["state"] = STATE_FAILED
                updated["nextRetryAt"] = None
                updated["finishedAt"] = iso(now)
                updated["errorCode"] = updated.get("errorCode") or ERR_CAPTCHA
                changed = True

        if updated.get("state") == STATE_RUNNING and target.id not in self._inflight:
            # 进程外遗留的 running（未经过 recover）：按中断处理
            self._recover_running_locked(updated, now)
            changed = True

        if changed:
            self._store["targets"][target.id] = updated
        return updated, changed

    def _due(
        self,
        record: Mapping[str, Any],
        target: Target,
        settings: SignFlowSettings,
        now: datetime,
    ) -> bool:
        state = record.get("state")
        if state == STATE_PENDING:
            if not str(target.time or "").strip():
                # 未显式指定时刻的目标不再按每日时间自动执行，只由触发入口启动。
                return False
            try:
                due = due_at(
                    str(record["period"]),
                    target.time or settings.daily_time,
                    settings.reset_hour,
                )
            except (ValueError, KeyError):
                return False
            return now >= due
        if state == STATE_FAILED:
            if int(record.get("attempt") or 0) >= int(record.get("maxAttempts") or 1):
                return False
            retry_at = parse_iso(record.get("nextRetryAt"))
            return retry_at is not None and now >= retry_at
        return False

    def _begin_run_locked(self, record: dict[str, Any], now: datetime) -> str:
        run_id = uuid.uuid4().hex
        record.update(
            {
                "state": STATE_RUNNING,
                "attempt": int(record.get("attempt") or 0) + 1,
                "runId": run_id,
                "startedAt": iso(now),
                "finishedAt": None,
                "nextRetryAt": None,
                "waitKind": "",
                "waitUntil": None,
                "errorCode": "",
                "error": "",
                "results": [],
            }
        )
        return run_id

    async def _persist_locked(self, now: datetime) -> None:
        self._store["updatedAt"] = iso(now)
        await asyncio.to_thread(store_mod.save_store, self._data_dir, self._store)

    def _live_record_locked(
        self, target_id: str, run_id: str
    ) -> dict[str, Any] | None:
        record = self._store["targets"].get(target_id)
        if (
            not isinstance(record, dict)
            or record.get("runId") != run_id
            or record.get("state") != STATE_RUNNING
        ):
            return None
        return record

    # ── 调度触发 ────────────────────────────────────────────────────────────

    def _triggerable(
        self,
        record: Mapping[str, Any],
        settings: SignFlowSettings,
    ) -> bool:
        """触发式签到的可执行判断：未签到 / 还有重试次数 / 等待重新登录（有次数上限）。"""

        state = record.get("state")
        if state == STATE_PENDING:
            return True
        if state == STATE_FAILED:
            return int(record.get("attempt") or 0) < int(
                record.get("maxAttempts") or settings.max_attempts
            )
        if state == STATE_WAITING and record.get("waitKind") == WAIT_LOGIN:
            return (
                not record.get("waitUntil")
                and int(record.get("attempt") or 0)
                < int(record.get("maxAttempts") or settings.max_attempts)
            )
        return False

    def _manual_eligible(
        self,
        record: Mapping[str, Any],
        target: Target,
        settings: SignFlowSettings,
        now: datetime,
    ) -> bool:
        """普通手动执行（force=False）的可执行判断。

        - pending 目标可直接手动执行（内置 Provider 不带每日时刻）；
        - failed 仍遵守退避与最大尝试次数；
        - waiting(login) 仍受最大尝试次数限制；
        - done / blocked 与风控等待不执行，需强制重跑或等待周期结束/重置。
        """

        state = record.get("state")
        if state == STATE_PENDING:
            return True
        if self._due(record, target, settings, now):
            return True
        if state == STATE_WAITING and record.get("waitKind") == WAIT_LOGIN:
            return self._triggerable(record, settings)
        return False

    async def trigger_all(self, now: datetime | None = None) -> list[str]:
        """触发一次签到：启动本周期尚未完成的目标（已签到、风控等待与执行中的跳过）。

        供「启动 AUTO-MAS 自动签到一次」「脚本运行时自动签到一次」和手动触发共用；
        同一周期内目标进入 done 后不会再次执行，保证每天最多签到一次。
        """

        settings = self.settings()
        if not settings.enabled:
            return []
        now = now or self._clock()
        started: list[tuple[Target, str]] = []
        async with self._lock:
            dirty = False
            for target in self.targets():
                record, changed = self._ensure_record_locked(target, now, settings)
                dirty = dirty or changed
                if target.id in self._inflight:
                    continue
                if not self._triggerable(record, settings):
                    continue
                run_id = self._begin_run_locked(record, now)
                self._store["targets"][target.id] = record
                started.append((target, run_id))
                dirty = True
            if dirty:
                await self._persist_locked(now)
        for target, run_id in started:
            self._launch(target, run_id)
        return [target.id for target, _ in started]

    async def trigger_cleanup(self, now: datetime | None = None) -> list[str]:
        """运行结束时收尾补签：只重跑仍可签到的目标，不碰验证/凭证过期目标。

        可重跑：本周期未到时刻的 pending（仅内置无时间目标）与可重试的 failed；
        跳过且留给通知说明：waiting(login/captcha)、blocked、已 done。
        即使 failed 已用尽自动尝试次数，只要不是登录/风控问题，收尾仍补跑一次。
        """

        settings = self.settings()
        if not settings.enabled:
            return []
        now = now or self._clock()
        started: list[tuple[Target, str]] = []
        async with self._lock:
            dirty = False
            for target in self.targets():
                record, changed = self._ensure_record_locked(target, now, settings)
                dirty = dirty or changed
                if target.id in self._inflight:
                    continue
                state = record.get("state")
                code = str(record.get("errorCode") or "")
                wait_kind = str(record.get("waitKind") or "")
                if state == STATE_PENDING:
                    if str(target.time or "").strip():
                        try:
                            due = due_at(
                                str(record["period"]),
                                target.time or settings.daily_time,
                                settings.reset_hour,
                            )
                        except (ValueError, KeyError):
                            due = now
                        if due > now:
                            continue
                elif state == STATE_FAILED:
                    if code in (ERR_AUTH, ERR_CAPTCHA) or wait_kind in WAIT_KINDS:
                        continue
                else:
                    continue
                run_id = self._begin_run_locked(record, now)
                self._store["targets"][target.id] = record
                started.append((target, run_id))
                dirty = True
            if dirty:
                await self._persist_locked(now)
        for target, run_id in started:
            self._launch(target, run_id)
        return [target.id for target, _ in started]

    async def wait_idle(self) -> None:
        """等待当前所有执行中的签到任务结束（供通知附送使用）。"""

        while True:
            tasks = [task for task in self._inflight.values() if not task.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run_due(self, now: datetime | None = None) -> int:
        """巡检一轮：换日滚动、到点执行、失败重试到点执行；返回启动的任务数。"""

        settings = self.settings()
        if not settings.enabled:
            return 0
        now = now or self._clock()
        started: list[tuple[Target, str]] = []

        async with self._lock:
            dirty = False
            for target in self.targets():
                record, changed = self._ensure_record_locked(target, now, settings)
                dirty = dirty or changed
                if target.id in self._inflight:
                    continue
                if not self._due(record, target, settings, now):
                    continue
                run_id = self._begin_run_locked(record, now)
                self._store["targets"][target.id] = record
                started.append((target, run_id))
                dirty = True
            if dirty:
                await self._persist_locked(now)

        for target, run_id in started:
            self._launch(target, run_id)
        return len(started)

    def _launch(self, target: Target, run_id: str) -> asyncio.Task[None]:
        task = asyncio.create_task(
            self._execute(target, run_id), name=f"signflow-{target.id}"
        )
        self._inflight[target.id] = task
        return task

    def _find_target(self, target_id: str) -> Target:
        target = next((item for item in self.targets() if item.id == target_id), None)
        if target is None:
            raise KeyError(f"未找到签到目标：{target_id}")
        return target

    async def _arm_target(
        self, target: Target, *, force: bool, now: datetime
    ) -> tuple[dict[str, Any], asyncio.Task[None] | None]:
        """准备一次执行：总开关/等待状态检查 + 到期检查 + 写 running 记录 + 启动任务。"""

        settings = self._require_enabled()
        async with self._lock:
            if target.id in self._inflight:
                raise SignFlowBusyError("签到正在执行中，请稍后重试")
            record, changed = self._ensure_record_locked(target, now, settings)
            if record.get("state") == STATE_WAITING and record.get("waitKind") == WAIT_CAPTCHA:
                # 风控等待绝不允许通过 force 绕过；需等待周期结束或手动重置。
                if changed:
                    await self._persist_locked(now)
                raise SignFlowBusyError(
                    "本期已触发人机验证，请等待周期结束或手动重置后再试"
                )
            eligible = force or self._manual_eligible(record, target, settings, now)
            if not eligible:
                if changed:
                    await self._persist_locked(now)
                return dict(record), None
            run_id = self._begin_run_locked(record, now)
            self._store["targets"][target.id] = record
            await self._persist_locked(now)
        return dict(record), self._launch(target, run_id)

    def _require_enabled(self) -> SignFlowSettings:
        """手动执行入口的统一总开关校验；关闭时直接拒绝并抛出 ValueError。"""

        settings = self.settings()
        if not settings.enabled:
            raise ValueError("签到功能未启用，请先开启签到总开关")
        return settings

    async def run_target(
        self, target_id: str, *, force: bool = False, now: datetime | None = None
    ) -> dict[str, Any]:
        """手动执行单个目标并等待完成；force=True 时忽略到期 / 完成状态直接重跑。"""

        self._require_enabled()
        now = now or self._clock()
        target = self._find_target(target_id)
        record, task = await self._arm_target(target, force=force, now=now)
        if task is None:
            return record
        await task
        async with self._lock:
            return dict(self._store["targets"].get(target_id) or {})

    async def start_target(
        self, target_id: str, *, force: bool = False, now: datetime | None = None
    ) -> dict[str, Any]:
        """手动触发单个目标后立即返回当前记录（不等待执行完成，供接口 / 面板使用）。"""

        self._require_enabled()
        now = now or self._clock()
        target = self._find_target(target_id)
        record, task = await self._arm_target(target, force=force, now=now)
        if task is None:
            return record
        await asyncio.sleep(0)
        async with self._lock:
            return dict(self._store["targets"].get(target_id) or {})

    async def run_all(
        self, *, force: bool = False, now: datetime | None = None
    ) -> list[str]:
        """手动执行全部目标（跳过正在执行的）；返回已触发的目标 id 列表。"""

        self._require_enabled()
        triggered: list[str] = []
        for target in self.targets():
            try:
                await self.run_target(target.id, force=force, now=now)
            except SignFlowBusyError:
                continue
            except KeyError:
                continue
            triggered.append(target.id)
        return triggered

    async def start_all(
        self, *, force: bool = False, now: datetime | None = None
    ) -> list[str]:
        """手动触发全部目标后立即返回（不等待各目标执行完成）。"""

        self._require_enabled()
        triggered: list[str] = []
        for target in self.targets():
            try:
                await self.start_target(target.id, force=force, now=now)
            except SignFlowBusyError:
                continue
            except KeyError:
                continue
            triggered.append(target.id)
        return triggered

    # ── 状态迁移 ────────────────────────────────────────────────────────────

    async def _execute(self, target: Target, run_id: str) -> None:
        try:
            async with self._sem:
                outcome = await self._run_runner(target)
        except asyncio.CancelledError:
            await asyncio.shield(
                self._settle_error(
                    target.id,
                    run_id,
                    SignError("执行被中断", code=ERR_INTERRUPTED, retryable=True),
                )
            )
            raise
        except SignError as error:
            await self._settle_error(target.id, run_id, error)
        except Exception as error:  # noqa: BLE001 - runner 未归类的异常按可重试处理
            logger.exception("bettermas.signflow: %s 执行异常", target.id)
            await self._settle_error(
                target.id,
                run_id,
                SignError(
                    str(error) or type(error).__name__,
                    code=ERR_PLATFORM,
                    retryable=True,
                ),
            )
        else:
            await self._settle_outcome(target.id, run_id, outcome)
        finally:
            self._inflight.pop(target.id, None)
            if target.id in self._reset_after_inflight:
                self._reset_after_inflight.discard(target.id)
                await self._apply_deferred_reset(target.id)
            # 结束后唤醒调度循环，让下次重试 / 等待过期能被及时重新计算
            self._wake.set()

    async def _run_runner(self, target: Target) -> Outcome:
        runner = self._runners.get(target.provider)
        if runner is None:
            raise SignError(
                f"尚未注册平台协议：{target.provider or '未知'}",
                code=ERR_NO_PROVIDER,
                retryable=False,
            )
        outcome = runner(target)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        if isinstance(outcome, Outcome):
            return outcome
        if isinstance(outcome, list):
            return Outcome(
                results=[
                    item if isinstance(item, GameResult) else GameResult.from_dict(item)
                    for item in outcome
                    if isinstance(item, (GameResult, dict))
                ]
            )
        raise SignError("平台协议返回了无法识别的结果", code=ERR_PLATFORM, retryable=True)

    async def _settle_outcome(
        self, target_id: str, run_id: str, outcome: Outcome
    ) -> None:
        now = self._clock()
        results = [result.to_dict() for result in outcome.results]
        async with self._lock:
            record = self._live_record_locked(target_id, run_id)
            if record is None:
                return
            record["results"] = results
            record["finishedAt"] = iso(now)
            if not results:
                self._fail_locked(
                    record,
                    now,
                    code=ERR_PLATFORM,
                    message="平台未返回签到结果",
                    retryable=True,
                )
            else:
                failed = required_failed(results)
                if not failed:
                    record["state"] = STATE_DONE
                    record["errorCode"] = ""
                    record["error"] = ""
                    record["nextRetryAt"] = None
                    record["waitKind"] = ""
                    record["waitUntil"] = None
                    if any(
                        row.get("status") in SUCCESS_STATUSES for row in results
                    ):
                        record["lastSuccessAt"] = iso(now)
                else:
                    first = failed[0]
                    if first.get("status") == RESULT_RISK:
                        reset_hour = self.settings().reset_hour
                        self._wait_locked(
                            record,
                            WAIT_CAPTCHA,
                            period_end(str(record["period"]), reset_hour),
                            ERR_CAPTCHA,
                            str(first.get("reason") or "触发人机验证 / 风控"),
                        )
                    else:
                        self._fail_locked(
                            record,
                            now,
                            code=ERR_PLATFORM,
                            message=str(
                                first.get("reason")
                                or f"{first.get('name') or '签到'}失败"
                            ),
                            retryable=True,
                        )
            await self._persist_locked(now)

    async def _settle_error(
        self, target_id: str, run_id: str, error: SignError
    ) -> None:
        now = self._clock()
        settings = self.settings()
        async with self._lock:
            record = self._live_record_locked(target_id, run_id)
            if record is None:
                return
            record["finishedAt"] = iso(now)
            code = error.code
            message = str(error) or code
            wait_kind = error.wait_kind or (
                WAIT_LOGIN
                if code == ERR_AUTH
                else WAIT_CAPTCHA
                if code == ERR_CAPTCHA
                else ""
            )
            if wait_kind == WAIT_LOGIN:
                attempt = int(record.get("attempt") or 0)
                max_attempts = int(record.get("maxAttempts") or 1)
                if attempt >= max_attempts:
                    # 登录失效重试达到上限：转 blocked，等待用户更新 Token 或手动重置。
                    self._fail_locked(
                        record,
                        now,
                        code=code,
                        message=message,
                        retryable=False,
                    )
                else:
                    self._wait_locked(record, WAIT_LOGIN, None, code, message)
            elif wait_kind == WAIT_CAPTCHA:
                self._wait_locked(
                    record,
                    WAIT_CAPTCHA,
                    period_end(str(record["period"]), settings.reset_hour),
                    code,
                    message,
                )
            elif code == ERR_INTERRUPTED:
                record["state"] = STATE_FAILED
                record["errorCode"] = ERR_INTERRUPTED
                record["error"] = message[:MAX_ERROR_LENGTH]
                record["waitKind"] = ""
                record["waitUntil"] = None
                if int(record.get("attempt") or 0) < int(
                    record.get("maxAttempts") or 1
                ):
                    record["nextRetryAt"] = iso(now)
                else:
                    record["nextRetryAt"] = None
            else:
                self._fail_locked(
                    record,
                    now,
                    code=code,
                    message=message,
                    retryable=error.retryable,
                )
            await self._persist_locked(now)

    def _wait_locked(
        self,
        record: dict[str, Any],
        wait_kind: str,
        until: datetime | None,
        code: str,
        message: str,
    ) -> None:
        record["state"] = STATE_WAITING
        record["waitKind"] = wait_kind
        record["waitUntil"] = iso(until)
        record["nextRetryAt"] = None
        record["errorCode"] = str(code)[:32]
        record["error"] = str(message)[:MAX_ERROR_LENGTH]

    def _fail_locked(
        self,
        record: dict[str, Any],
        now: datetime,
        *,
        code: str,
        message: str,
        retryable: bool,
    ) -> None:
        record["errorCode"] = str(code)[:32]
        record["error"] = str(message)[:MAX_ERROR_LENGTH]
        record["finishedAt"] = iso(now)
        record["nextRetryAt"] = None
        record["waitKind"] = ""
        record["waitUntil"] = None
        if not retryable:
            record["state"] = STATE_BLOCKED
            return
        record["state"] = STATE_FAILED
        attempt = int(record.get("attempt") or 1)
        if attempt < int(record.get("maxAttempts") or 1):
            delay = backoff_seconds(attempt)
            record["nextRetryAt"] = iso(now + timedelta(seconds=delay))

    # ── 手动重置与面板投影 ──────────────────────────────────────────────────

    @staticmethod
    def _is_login_failure_record(record: dict[str, Any]) -> bool:
        state = record.get("state")
        is_wait_login = (
            state == STATE_WAITING and record.get("waitKind") == WAIT_LOGIN
        )
        is_auth_blocked = (
            state == STATE_BLOCKED and record.get("errorCode") == ERR_AUTH
        )
        return is_wait_login or is_auth_blocked

    @staticmethod
    def _reset_target_record(record: dict[str, Any]) -> None:
        record.update(
            {
                "state": STATE_PENDING,
                "attempt": 0,
                "runId": "",
                "startedAt": None,
                "finishedAt": None,
                "nextRetryAt": None,
                "waitKind": "",
                "waitUntil": None,
                "errorCode": "",
                "error": "",
                "results": [],
            }
        )

    async def _apply_deferred_reset(self, target_id: str) -> None:
        """在途旧任务结束后补做凭据更新触发的重置（仅当它以登录失效收尾）。"""

        async with self._lock:
            record = self._store["targets"].get(target_id)
            if not isinstance(record, dict) or not self._is_login_failure_record(
                record
            ):
                return
            self._reset_target_record(record)
            await self._persist_locked(self._clock())
        self._wake.set()

    async def reset_account_targets(
        self,
        uid: str,
        *,
        providers: set[str] | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        """凭据更新后重置该账号因登录失效而 waiting/blocked 的目标回 pending。

        ``providers`` 为 None 时重置该账号全部登录失效目标；传入 Provider 名称集合时
        只重置对应平台，避免只更新森空岛 Token 却把米游社目标也用旧 Token 重试。
        仍在执行的目标会登记延迟重置：旧任务若以登录失效收尾，结束后自动转为 pending，
        不会被旧凭据的失败结果覆盖成 waiting/blocked。
        """

        clean_uid = str(uid or "").strip()
        if not clean_uid:
            return []
        if providers is not None and not providers:
            return []
        now = now or self._clock()
        reset_ids: list[str] = []
        async with self._lock:
            for target in self.targets():
                if target.account_uid != clean_uid:
                    continue
                if providers is not None and target.provider not in providers:
                    continue
                if target.id in self._inflight:
                    self._reset_after_inflight.add(target.id)
                    continue
                record = self._store["targets"].get(target.id)
                if not isinstance(record, dict) or not self._is_login_failure_record(
                    record
                ):
                    continue
                self._reset_target_record(record)
                self._reset_after_inflight.discard(target.id)
                reset_ids.append(target.id)
            if reset_ids:
                await self._persist_locked(now)
        if reset_ids:
            self._wake.set()
        return reset_ids

    async def cancel_account_targets(self, uid: str) -> list[str]:
        """取消并等待某个账号所有在途签到任务结束（删除账号前调用）。"""

        clean_uid = str(uid or "").strip()
        if not clean_uid:
            return []
        target_ids = {
            target.id for target in self.targets() if target.account_uid == clean_uid
        }
        tasks = [
            (target_id, task)
            for target_id, task in list(self._inflight.items())
            if target_id in target_ids and not task.done()
        ]
        for _, task in tasks:
            task.cancel()
        for _, task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 取消收尾异常不阻塞删除
                logger.debug(
                    "bettermas.signflow: 取消账号 %s 在途任务时异常",
                    clean_uid,
                    exc_info=True,
                )
        return [target_id for target_id, _ in tasks]

    async def reset_target(
        self, target_id: str, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """手动重置：本周期回到 pending，清空尝试次数、错误与结果。"""

        now = now or self._clock()
        async with self._lock:
            if target_id in self._inflight:
                raise SignFlowBusyError("签到正在执行中，请稍后重试")
            record = self._store["targets"].get(target_id)
            if record is None:
                raise KeyError(f"未找到签到记录：{target_id}")
            record.update(
                {
                    "state": STATE_PENDING,
                    "attempt": 0,
                    "runId": "",
                    "startedAt": None,
                    "finishedAt": None,
                    "nextRetryAt": None,
                    "waitKind": "",
                    "waitUntil": None,
                    "errorCode": "",
                    "error": "",
                    "results": [],
                }
            )
            await self._persist_locked(now)
            return dict(record)

    def seconds_to_next_due(self, now: datetime | None = None) -> float | None:
        """距离下一次需要巡检的最短秒数；没有待触发项时返回 None。"""

        settings = self.settings()
        if not settings.enabled:
            return None
        now = now or self._clock()
        period = period_key(now, settings.reset_hour)
        candidates: list[float] = []

        for target in self.targets():
            record = self._store["targets"].get(target.id)
            if not isinstance(record, dict) or record.get("period") != period:
                if str(target.time or "").strip():
                    due = due_at(
                        period,
                        target.time or settings.daily_time,
                        settings.reset_hour,
                    )
                    candidates.append(max(0.0, (due - now).total_seconds()))
                continue
            state = record.get("state")
            if state == STATE_PENDING:
                if str(target.time or "").strip():
                    due = due_at(
                        period,
                        target.time or settings.daily_time,
                        settings.reset_hour,
                    )
                    candidates.append(max(0.0, (due - now).total_seconds()))
            elif state == STATE_FAILED and int(record.get("attempt") or 0) < int(
                record.get("maxAttempts") or 1
            ):
                retry_at = parse_iso(record.get("nextRetryAt"))
                if retry_at is not None:
                    candidates.append(max(0.0, (retry_at - now).total_seconds()))
            elif state == STATE_WAITING:
                until = parse_iso(record.get("waitUntil"))
                if until is not None:
                    candidates.append(max(0.0, (until - now).total_seconds()))
        return min(candidates) if candidates else None

    def _public_target(
        self,
        target: Target,
        record: Mapping[str, Any],
        settings: SignFlowSettings,
        now: datetime,
    ) -> dict[str, Any]:
        due = None
        if str(target.time or "").strip():
            try:
                due = due_at(
                    str(record["period"]),
                    target.time or settings.daily_time,
                    settings.reset_hour,
                )
            except (ValueError, KeyError):
                due = None
        return {
            "id": target.id,
            "name": target.name or target.id,
            "provider": target.provider,
            "accountUid": target.account_uid,
            "accountName": target.account_name,
            "period": record.get("period"),
            "state": record.get("state"),
            "attempt": record.get("attempt", 0),
            "maxAttempts": record.get("maxAttempts", settings.max_attempts),
            "dueAt": iso(due),
            "nextRetryAt": record.get("nextRetryAt"),
            "waitKind": record.get("waitKind", ""),
            "waitUntil": record.get("waitUntil"),
            "startedAt": record.get("startedAt"),
            "finishedAt": record.get("finishedAt"),
            "errorCode": record.get("errorCode", ""),
            "error": record.get("error", ""),
            "results": list(record.get("results") or []),
            "lastSuccessAt": record.get("lastSuccessAt"),
            "history": list(record.get("history") or []),
        }

    async def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """返回面板 / 接口用的状态投影（顺带完成换日滚动与等待超时）。"""

        settings = self.settings()
        now = now or self._clock()
        async with self._lock:
            changed = False
            items: list[dict[str, Any]] = []
            summary: dict[str, int] = {state: 0 for state in STATES}
            for target in self.targets():
                record, record_changed = self._ensure_record_locked(
                    target, now, settings
                )
                changed = changed or record_changed
                view = self._public_target(target, record, settings, now)
                items.append(view)
                summary[view["state"]] = summary.get(view["state"], 0) + 1
            if changed:
                await self._persist_locked(now)
            return {
                "enabled": settings.enabled,
                "dailyTime": settings.daily_time,
                "resetHour": settings.reset_hour,
                "maxAttempts": settings.max_attempts,
                "notify": settings.notify,
                "autoOnStartup": settings.auto_on_startup,
                "autoOnScriptRun": settings.auto_on_script_run,
                "miyousheCoin": settings.miyoushe_coin,
                "kuroCoin": settings.kuro_coin,
                "taygedoCoin": settings.taygedo_coin,
                "updatedAt": self._store.get("updatedAt"),
                "migrations": dict(self._store.get("migrations") or {}),
                "providers": self.runner_names(),
                "summary": {**summary, "total": len(items)},
                "targets": items,
                "nextDueIn": self.seconds_to_next_due(now),
            }