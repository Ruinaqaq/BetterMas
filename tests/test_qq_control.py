"""QQ 机器人只读查询：指令解析、管理员校验、挂接生命周期与数据格式化测试。"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
import zipfile
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def qq_module():
    sys.path.insert(0, str(ROOT / "src"))
    existing = {
        name: module
        for name, module in sys.modules.items()
        if name == "bettermas" or name.startswith("bettermas.")
    }
    for name in list(existing):
        sys.modules.pop(name, None)
    package = types.ModuleType("bettermas")
    package.__path__ = [str(ROOT / "src" / "bettermas")]
    sys.modules["bettermas"] = package
    try:
        yield importlib.import_module("bettermas.qq_control")
    finally:
        sys.path.remove(str(ROOT / "src"))
        for name in list(sys.modules):
            if name == "bettermas" or name.startswith("bettermas."):
                sys.modules.pop(name, None)
        sys.modules.update(existing)


class FakeSender:
    def __init__(self, app_id="1905743569", secret="secret", openid="ADMIN_OPENID_0001"):
        self._app_id = app_id
        self._secret = secret
        self._openid = openid
        self._enabled_flag = True
        self._gateway_online = True
        self._command_ids = OrderedDict()
        self.replies = []
        self.original_calls = []
        self.uploads = []
        self._seq = 0

    def _next_msg_seq(self):
        self._seq += 1
        return self._seq

    async def _request_with_token(
        self, *, app_id, client_secret, endpoint, body, operation, timeout
    ):
        self.uploads.append(
            {
                "app_id": app_id,
                "client_secret": client_secret,
                "endpoint": endpoint,
                "body": body,
                "operation": operation,
                "timeout": timeout,
            }
        )
        return {"file_info": f"FILE_INFO_{len(self.uploads)}"}

    def _credentials(self):
        return self._app_id, self._secret, self._openid

    def _enabled(self):
        return self._enabled_flag

    def status(self):
        state = "connected" if self._gateway_online else "reconnecting"
        return SimpleNamespace(state=state, message="已连接", enabled=self._enabled_flag)

    async def _handle_command(self, data, *, group=False):
        self.original_calls.append((data, group))

    async def _send_message_with_token(
        self, *, app_id, client_secret, user_openid, body, group_target=None
    ):
        self.replies.append({"app_id": app_id, "openid": user_openid, "group": group_target, **body})


class FakePanelSender(FakeSender):
    """模拟宿主 QQ Sender 的 access token 与 ``_request_json`` 面板接口。"""

    def __init__(self, app_id="1905743569", secret="secret", openid="ADMIN_OPENID_0001"):
        super().__init__(app_id=app_id, secret=secret, openid=openid)
        self.panels = {}
        self.calls = []
        self.panel_error = None
        self._panel_seq = 0
        self.username = "逗号，"

    async def _ensure_access_token(self, app_id, client_secret):
        assert app_id == self._app_id and client_secret == self._secret
        return "ACCESS_TOKEN"

    def _invalidate_access_token(self):
        pass

    def _get_panel(self, panel_id):
        if panel_id not in self.panels:
            raise RuntimeError(
                "QQ 官方机器人 HTTP 请求失败（状态码 404，QQ 错误码 40030006 指令面板不存在）"
            )
        return self.panels[panel_id]

    async def _request_json(self, method, url, *, body, headers, timeout):
        assert headers["Authorization"] == "QQBot ACCESS_TOKEN"
        assert headers["X-Union-Appid"] == self._app_id
        self.calls.append((method, url, body))
        prefix = "https://api.bot.qq.com"
        assert url.startswith(prefix)
        parsed = urlparse(url[len(prefix) :])
        route = parsed.path
        query = parse_qs(parsed.query)
        if method == "GET" and route.startswith("/v2/users/") and route.endswith("/info"):
            return {
                "username": self.username,
                "avatar": "",
                "allow_proactive_msg": True,
            }
        if self.panel_error is not None:
            raise RuntimeError(self.panel_error)
        if method == "POST" and route == "/v2/panels":
            self._panel_seq += 1
            panel_id = f"p_{self._panel_seq}"
            self.panels[panel_id] = {
                "panel_id": panel_id,
                "scope": body["scope"],
                "target_type": body.get("target_type", "all"),
                "panel": {
                    "items": [dict(item) for item in body["panel"]["items"]],
                    "remark": body["panel"].get("remark", ""),
                },
                "user_openids": list(body.get("user_openids") or []),
                "group_openids": [],
            }
            return {"panel_id": panel_id}
        if method == "GET" and route == "/v2/panels":
            scope = (query.get("scope") or [""])[0]
            records = [
                {
                    "panel_id": panel["panel_id"],
                    "scope": panel["scope"],
                    "target_type": panel["target_type"],
                    "panel": panel["panel"],
                }
                for panel in self.panels.values()
                if panel["scope"] == scope
            ]
            return {"records": records, "next_cursor": "", "is_end": True}
        if route.startswith("/v2/panels/"):
            rest = route[len("/v2/panels/") :]
            if rest.endswith("/target") and method == "PUT":
                panel = self._get_panel(rest[: -len("/target")])
                users = list(panel["user_openids"])
                ids = list(body.get("user_openids") or [])
                if body.get("op") == "add":
                    for item in ids:
                        if item not in users:
                            users.append(item)
                elif body.get("op") == "del":
                    users = [item for item in users if item not in ids]
                panel["user_openids"] = users
                return {}
            if method == "GET":
                panel = self._get_panel(rest)
                detail = dict(panel)
                detail["panel"] = dict(panel["panel"])
                detail["user_openids"] = list(panel["user_openids"])
                return detail
            if method == "PUT":
                panel = self._get_panel(rest)
                panel["panel"] = {
                    "items": [dict(item) for item in body["panel"]["items"]],
                    "remark": body["panel"].get("remark", ""),
                }
                return {"version": 2}
            if method == "DELETE":
                self._get_panel(rest)
                del self.panels[rest]
                return {}
        raise AssertionError(f"unexpected panel API request: {method} {url}")


class FakeProvider:
    def __init__(self):
        self.keys = []

    async def reply_for(self, key):
        self.keys.append(key)
        return f"REPLY:{key}"


class FakeActionExecutor:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply

    async def execute(self, key, argument="", *, sender=None):
        self.calls.append((key, argument))
        return self.reply if self.reply is not None else f"ACTION:{key}:{argument}"


class FakeMediaExecutor(FakeActionExecutor):
    def __init__(self, payload, qq_module, reply=None):
        super().__init__(reply=reply)
        self.payload = payload
        self.qq_module = qq_module
        self.record_calls = []

    async def capture_screenshot(self):
        self.calls.append(("capture_screenshot", ""))
        return self.payload

    def parse_record_seconds(self, argument):
        return self.qq_module.AutoMasQQActionExecutor.parse_record_seconds(argument)

    async def record_screen(self, seconds):
        self.record_calls.append(seconds)
        return self.payload


def _c2c(content, *, openid="ADMIN_OPENID_0001", message_id="msg-1", timestamp=None):
    if timestamp is None:
        timestamp = datetime.now(UTC).isoformat()
    return {
        "id": message_id,
        "content": content,
        "author": {"user_openid": openid},
        "timestamp": timestamp,
    }


def _control(
    qq_module,
    sender,
    *,
    enabled=True,
    provider=None,
    capabilities=None,
    action_executor=None,
):
    control = qq_module.QQControl(
        enabled=lambda: enabled,
        provider=provider or FakeProvider(),
        capabilities=capabilities,
        action_executor=action_executor,
        poll_interval=0.5,
    )
    control._attach(sender)
    return control


def test_parse_query_commands(qq_module):
    parse = qq_module.parse_qq_query_command
    assert parse("状态") == "status"
    assert parse("/状态") == "status"
    assert parse(" /STATUS ") == "status"
    assert parse("任务") == "tasks"
    assert parse("/查任务") == "tasks"
    assert parse("查询 任务") == "tasks"
    assert parse("/q status") == "status"
    assert parse("q queues") == "queues"
    assert parse("托管") == "scripts"
    assert parse("插件") == "plugins"
    assert parse("日志") == "logs"
    assert parse("查询帮助") == "help"
    assert parse("qhelp") == "help"
    assert parse("help") == "help"
    assert parse("/help") == "help"
    assert parse("HELP") == "help"
    assert parse("查询") == "help"
    assert parse("<@!123> /状态") == "status"
    assert parse("/帮助") == "help"
    assert parse("帮助") == "help"
    assert parse("commands") == "help"
    assert parse("?") == "help"
    assert parse("query status") == "status"
    assert parse("/query tasks") == "tasks"
    assert parse("state") == "status"
    assert parse("task_list") == "tasks"
    assert parse("queue_list") == "queues"
    assert parse("script_list") == "scripts"
    assert parse("plugin_list") == "plugins"
    assert parse("logfile") == "logs"
    # 插件管理写法交给动作指令解析，不当作插件查询
    assert parse("plugin enable demo") is None
    assert parse("plugins disable demo") is None
    # 动作与无关消息仍不当作只读查询
    assert parse("重试 某脚本") is None
    assert parse("启动队列 某队列") is None
    assert parse("列表") is None
    assert parse("我的id") is None
    assert parse("") is None
    assert parse("你好") is None


def test_help_text_lists_commands(qq_module):
    text = qq_module.qq_help_text()
    for command in ("/状态", "/任务", "/队列", "/托管", "/插件", "/日志", "/查询帮助"):
        assert command in text
    assert "只读" in text
    assert "/日志 帮助" in text
    assert "参数填写示例" in text


def test_admin_command_replies_without_reaching_original(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        data = _c2c("/状态")
        await sender._handle_command(data)
        assert [row["content"] for row in sender.replies] == ["REPLY:status"]
        assert sender.replies[0]["openid"] == "ADMIN_OPENID_0001"
        assert sender.replies[0]["msg_id"] == "msg-1"
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_non_command_still_reaches_host_original(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        data = _c2c("我的id")
        await sender._handle_command(data)
        assert sender.replies == []
        assert len(sender.original_calls) == 1
        assert sender.original_calls[0][1] is False
        await control.stop()

    asyncio.run(scenario())


def test_group_messages_are_ignored(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        data = _c2c("/状态")
        await sender._handle_command(data, group=True)
        assert sender.replies == []
        assert sender.original_calls == [(data, True)]
        await control.stop()

    asyncio.run(scenario())


def test_non_admin_gets_refusal_and_no_data(qq_module):
    async def scenario():
        sender = FakeSender()
        provider = FakeProvider()
        control = _control(qq_module, sender, provider=provider)
        await sender._handle_command(_c2c("/状态", openid="OTHER_USER"))
        assert len(sender.replies) == 1
        assert "无权限" in sender.replies[0]["content"]
        assert provider.keys == []
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_stale_or_invalid_timestamp_ignored(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        stale = (datetime.now(UTC) - timedelta(seconds=301)).isoformat()
        await sender._handle_command(_c2c("/状态", message_id="m1", timestamp=stale))
        await sender._handle_command(_c2c("/状态", message_id="m2", timestamp="not-a-time"))
        await sender._handle_command(_c2c("/重试 某脚本", message_id="m3", timestamp=stale))
        assert sender.replies == []
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_duplicate_message_is_answered_once(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        data = _c2c("/任务", message_id="dup")
        await sender._handle_command(data)
        await sender._handle_command(data)
        assert len(sender.replies) == 1
        await control.stop()

    asyncio.run(scenario())


def test_stop_restores_original_handler(qq_module):
    async def scenario():
        sender = FakeSender()
        original = sender._handle_command
        control = _control(qq_module, sender)
        assert sender._handle_command is not original
        assert getattr(sender, "_bettermas_qq_owner", None) is control
        await control.stop()
        assert sender._handle_command == original
        assert not hasattr(sender, "_bettermas_qq_owner")
        assert not hasattr(sender, "_bettermas_qq_orig")
        assert not hasattr(sender, "_bettermas_qq_wrapper")

    asyncio.run(scenario())


def test_disabled_control_does_not_intercept(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender, enabled=False)
        # 即使已挂接，关闭开关后也不会处理任何指令
        handled = await control._handle_incoming(_c2c("/状态"))
        assert handled is False
        assert sender.replies == []
        await control.tick()
        assert not hasattr(sender, "_bettermas_qq_owner")
        await control.stop()

    asyncio.run(scenario())


def test_snapshot_masks_credentials(qq_module):
    sender = FakeSender()
    control = qq_module.QQControl(enabled=lambda: True)
    control._sender = sender
    control._attach(sender)
    data = control.snapshot()
    assert data["enabled"] is True
    assert data["supported"] is True
    assert data["hooked"] is True
    assert data["hostBound"] is True
    assert data["hostEnabled"] is True
    assert data["gatewayOnline"] is True
    assert data["appIdMasked"] == "1905…3569"
    assert data["adminMasked"] == "ADMI…0001"
    assert "secret" not in str(data)
    assert [command["key"] for command in data["commands"]] == [
        "status",
        "tasks",
        "queues",
        "scripts",
        "plugins",
        "logs",
        "help",
    ]


def test_split_qq_text_respects_limit(qq_module):
    text = "\n".join(f"第 {index} 行：" + "x" * 40 for index in range(20))
    chunks = qq_module.split_qq_text(text, limit=120)
    assert len(chunks) > 1
    assert all(len(chunk) <= 120 for chunk in chunks)
    assert "\n".join(chunks) == text


def test_long_reply_truncated_to_max_chunks(qq_module):
    async def scenario():
        sender = FakeSender()

        class HugeProvider:
            async def reply_for(self, key):
                return "\n".join("y" * 1000 for _ in range(20))

        control = _control(qq_module, sender, provider=HugeProvider())
        await sender._handle_command(_c2c("/日志"))
        await control._wait_background()
        assert len(sender.replies) == qq_module.MAX_REPLY_CHUNKS
        assert "截断" in sender.replies[-1]["content"]
        assert [row["msg_seq"] for row in sender.replies] == [1, 2, 3, 4]
        await control.stop()

    asyncio.run(scenario())


# ── AutoMasQQDataProvider 数据格式化（使用伪造的宿主模块） ─────────────────


def _install_fake_host(monkeypatch, *, config, task_manager):
    host_core = types.ModuleType("auto_mas_core.host.core")
    host_core.TaskManager = task_manager
    host_pkg = types.ModuleType("auto_mas_core.host")
    host_pkg.__path__ = []
    host_pkg.core = host_core
    core = types.ModuleType("auto_mas_core")
    core.__path__ = []
    core.Config = config
    core.host = host_pkg
    monkeypatch.setitem(sys.modules, "auto_mas_core", core)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host", host_pkg)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host.core", host_core)


def test_provider_status_and_tasks(qq_module, monkeypatch):
    script = SimpleNamespace(
        info=SimpleNamespace(name="日常托管", status="运行中"),
        users=[SimpleNamespace(info=SimpleNamespace(name="账号1"))],
    )
    running_task = SimpleNamespace(
        info=SimpleNamespace(name="测试任务", mode="AutoProxy", trigger="manual", status="running"),
        scripts=[script],
    )
    finished_task = SimpleNamespace(
        task=SimpleNamespace(info=SimpleNamespace(name="旧任务")),
        outcome="success",
        result="完成 2 个账号",
        finishedAt="2026-12-29 10:20:00",
    )
    manager = SimpleNamespace(
        idle=False,
        running_count=1,
        creating_count=0,
        finishing_count=0,
        stopping_all=False,
        task_info={1: running_task},
        get_finished_snapshot=lambda: SimpleNamespace(tasks=[finished_task]),
    )
    config = SimpleNamespace(
        VERSION="v5.10.0-beta.5",
        ScriptConfig=SimpleNamespace(items=lambda: [(1, SimpleNamespace(Info=SimpleNamespace(Name="日常托管")))]),
        QueueConfig=SimpleNamespace(items=lambda: [("q", SimpleNamespace())]),
    )
    _install_fake_host(monkeypatch, config=config, task_manager=manager)
    provider = qq_module.AutoMasQQDataProvider()

    async def scenario():
        status = await provider.reply_for("status")
        tasks = await provider.reply_for("tasks")
        return status, tasks

    status, tasks = asyncio.run(scenario())
    assert "v5.10.0-beta.5" in status
    assert "运行中" in status
    assert "测试任务（自动代理｜手动｜运行中）" in status
    assert "已配置托管 1 个，调度队列 1 个" in status
    assert "运行中任务（1）" in tasks
    assert "测试任务｜自动代理｜手动｜运行中" in tasks
    assert "日常托管（运行中，1 用户）" in tasks
    assert "旧任务｜成功｜2026-12-29 10:20｜完成 2 个账号" in tasks


def test_provider_queues_scripts_plugins_logs(qq_module, monkeypatch, tmp_path):
    today = date.today()
    yesterday = today - timedelta(days=1)
    log_file = tmp_path / "app.log"
    noise = [
        f'{today.isoformat()} 21:14:00.000 | INFO | 主程序 | 今日应用日志',
        f'{today.isoformat()} 21:14:00.500 | INFO | 主程序 | 今日第二条日志',
        f'{yesterday.isoformat()} 09:00:00.000 | INFO | 主程序 | 昨日日志不应发送',
        "log line without date",
    ]
    log_file.write_text("\n".join(noise), encoding="utf-8")

    queue = SimpleNamespace(
        Info=SimpleNamespace(Name="日常队列", CycleEnabled=True, TimeEnabled=True),
        Cycle=SimpleNamespace(NextRunAt=datetime(2026, 12, 29, 14, 30)),
        QueueItem=[1, 2, 3],
    )
    script_entry = SimpleNamespace(
        Info=SimpleNamespace(Name="托管A"),
        UserData=[1, 2],
    )
    record_enabled = SimpleNamespace(
        info=SimpleNamespace(display_name="BetterMas", plugin_name="bettermas", version="0.5.0", enabled=True)
    )
    record_disabled = SimpleNamespace(
        info=SimpleNamespace(display_name="", plugin_name="demo", version="0.1.0", enabled=False)
    )
    overview_row = SimpleNamespace(scriptId="abc", scheduled=True, lastRunAt=datetime(2026, 12, 29, 9, 0), lastFailed=False)

    async def overview():
        return [overview_row]

    def script_items():
        return [("abc", script_entry)]

    config = SimpleNamespace(
        QueueConfig=SimpleNamespace(items=lambda: [("q1", queue)], __len__=lambda self: 1),
        ScriptConfig=SimpleNamespace(items=script_items, __len__=lambda self: 1),
        plugin_registry=SimpleNamespace(values=lambda: [record_enabled, record_disabled]),
        get_script_status_overview=overview,
        log_path=log_file,
    )
    _install_fake_host(monkeypatch, config=config, task_manager=SimpleNamespace())
    provider = qq_module.AutoMasQQDataProvider()

    async def scenario():
        return (
            await provider.reply_for("queues"),
            await provider.reply_for("scripts"),
            await provider.reply_for("plugins"),
            await provider.reply_for("logs"),
        )

    queues, scripts, plugins, logs = asyncio.run(scenario())
    assert "日常队列｜循环触发：开（下次 12-29 14:30）｜定时触发：开｜3 项" in queues
    assert "1. 托管A｜已排期｜最近 12-29 09:00 成功｜2 个账号" in scripts
    assert "AUTO-MAS 插件（2 个，已启用 1 个）" in plugins
    assert "✅ BetterMas 0.5.0" in plugins
    assert "⛔ demo 0.1.0（未启用）" in plugins
    assert isinstance(logs, qq_module.QQMediaPayload)
    assert logs.kind == "file"
    assert logs.filename == f"app-{today.isoformat()}.log"
    log_text = logs.data.decode("utf-8")
    assert "今日应用日志" in log_text and "今日第二条日志" in log_text
    assert "昨日日志不应发送" not in log_text
    assert "log line without date" not in log_text


def test_log_query_arguments_and_files(qq_module, monkeypatch, tmp_path):
    today = date.today()
    yesterday = today - timedelta(days=1)
    log_dir = tmp_path / "debug"
    log_dir.mkdir()
    app_log = log_dir / "app.log"
    app_log.write_text(
        f"{today.isoformat()} 10:00:00.000 | INFO | 主程序 | 今日应用日志\n"
        f"{yesterday.isoformat()} 09:00:00.000 | INFO | 主程序 | 昨日当前文件\n",
        encoding="utf-8",
    )
    archive_path = log_dir / f"app.{today.isoformat()}_12-00-00_000000.log.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            f"app.{today.isoformat()}_12-00-00_000000.log",
            f"{yesterday.isoformat()} 08:00:00.000 | INFO | 主程序 | 昨日归档日志\n"
            f"{today.isoformat()} 08:00:00.000 | INFO | 主程序 | 今日旧段\n",
        )

    script_root = tmp_path / "BetterGI"
    script_log_dir = script_root / "log"
    script_log_dir.mkdir(parents=True)
    today_script = script_log_dir / f"better-genshin-impact{today:%Y%m%d}.log"
    today_script.write_text("today script log\n", encoding="utf-8")
    yesterday_script = script_log_dir / f"better-genshin-impact{yesterday:%Y%m%d}.log"
    yesterday_script.write_text("yesterday script log\n", encoding="utf-8")

    script_entry = SimpleNamespace(
        Info=SimpleNamespace(Name="BetterGI", RootPath=str(script_root)),
        Script=SimpleNamespace(
            LogPath=r"C:\脚本根目录\log\better-genshin-impact20260804.log",
            LogPathFormat="better-genshin-impact%Y%m%d",
        ),
    )
    config = SimpleNamespace(
        log_path=app_log,
        ScriptConfig=SimpleNamespace(items=lambda: [("s1", script_entry)]),
    )
    _install_fake_host(monkeypatch, config=config, task_manager=SimpleNamespace())
    provider = qq_module.AutoMasQQDataProvider()

    async def scenario():
        return {
            "no_arg": await provider.reply_for("logs"),
            "today": await provider.reply_for("logs", today.isoformat()),
            "yesterday": await provider.reply_for("logs", yesterday.isoformat()),
            "script_today": await provider.reply_for("logs", "BetterGI"),
            "script_date": await provider.reply_for(
                "logs", f"BetterGI {yesterday:%Y-%m-%d}"
            ),
            "date_script": await provider.reply_for(
                "logs", f"{today:%Y%m%d} BetterGI"
            ),
            "invalid_date": await provider.reply_for("logs", "2026-13-40"),
            "future": await provider.reply_for(
                "logs", (today + timedelta(days=1)).isoformat()
            ),
            "missing_script": await provider.reply_for("logs", "不存在"),
            "missing_date": await provider.reply_for(
                "logs", f"BetterGI {(today - timedelta(days=100)).isoformat()}"
            ),
        }

    results = asyncio.run(scenario())
    assert results["no_arg"].filename == f"app-{today.isoformat()}.log"
    no_arg_text = results["no_arg"].data.decode("utf-8")
    assert "今日应用日志" in no_arg_text and "今日旧段" in no_arg_text
    assert "昨日" not in no_arg_text
    assert results["today"].filename == f"app-{today.isoformat()}.log"
    today_text = results["today"].data.decode("utf-8")
    assert "今日应用日志" in today_text and "今日旧段" in today_text
    assert "昨日" not in today_text
    yesterday_payload = results["yesterday"]
    assert yesterday_payload.filename == f"app-{yesterday.isoformat()}.log"
    yesterday_text = yesterday_payload.data.decode("utf-8")
    assert "昨日当前文件" in yesterday_text and "昨日归档日志" in yesterday_text
    assert "今日" not in yesterday_text
    assert results["script_today"].filename == today_script.name
    assert results["script_today"].data == today_script.read_bytes()
    assert results["script_date"].filename == yesterday_script.name
    assert results["script_date"].data == yesterday_script.read_bytes()
    assert results["date_script"].filename == today_script.name
    assert "日期格式无效" in results["invalid_date"]
    assert "未来日期" in results["future"]
    assert "未找到名为" in results["missing_script"]
    assert "最近有日志的日期" in results["missing_date"]
    assert "BetterGI" in results["missing_date"]


def test_wildcard_log_format_filters_backups_and_lists_recent_dates(
    qq_module, monkeypatch, tmp_path
):
    today = date.today()
    missing_day = today - timedelta(days=100)
    root = tmp_path / "BetterGI"
    log_dir = root / "log"
    log_dir.mkdir(parents=True)

    exact = log_dir / f"game{today:%Y%m%d}.log"
    exact.write_text("REAL LOG\n", encoding="utf-8")
    (log_dir / f"game{today:%Y%m%d}.log.bak").write_text(
        "BACKUP LOG\n", encoding="utf-8"
    )
    (log_dir / f"game{today:%Y%m%d}_extra.log").write_text(
        "EXTRA LOG\n", encoding="utf-8"
    )
    (log_dir / f"game{today:%Y%m%d}.tmp").write_text("TMP\n", encoding="utf-8")
    (log_dir / f"game{missing_day:%Y%m%d}.log.bak").write_text(
        "OLD BACKUP\n", encoding="utf-8"
    )
    extra_only = log_dir / f"run{today:%Y%m%d}_extra.log"
    extra_only.write_text("EXTRA ONLY\n", encoding="utf-8")
    (log_dir / f"run{today:%Y%m%d}_extra.log.bak").write_text(
        "EXTRA BACKUP\n", encoding="utf-8"
    )

    def script(name, log_path, log_format):
        return SimpleNamespace(
            Info=SimpleNamespace(Name=name, RootPath=str(root)),
            Script=SimpleNamespace(
                LogPath=str(log_path), LogPathFormat=log_format
            ),
        )

    entries = [
        (
            "s1",
            script(
                "测试",
                log_dir / f"game{today:%Y%m%d}.log",
                "game%Y%m%d******",
            ),
        ),
        (
            "s2",
            script(
                "模糊",
                extra_only,
                "run%Y%m%d******",
            ),
        ),
        ("s3", script("坏通配", log_dir / "bad.log", "%Q******")),
        ("s4", script("坏普通", log_dir / "bad.log", "%Q%Y")),
    ]
    config = SimpleNamespace(
        log_path=tmp_path / "app.log",
        ScriptConfig=SimpleNamespace(items=lambda: entries),
    )
    _install_fake_host(monkeypatch, config=config, task_manager=SimpleNamespace())
    provider = qq_module.AutoMasQQDataProvider()

    async def scenario():
        return {
            "exact": await provider.reply_for("logs", f"测试 {today.isoformat()}"),
            "recent": await provider.reply_for(
                "logs", f"测试 {missing_day.isoformat()}"
            ),
            "fallback": await provider.reply_for(
                "logs", f"模糊 {today.isoformat()}"
            ),
            "bad_wildcard": await provider.reply_for(
                "logs", f"坏通配 {today.isoformat()}"
            ),
            "bad_plain": await provider.reply_for(
                "logs", f"坏普通 {today.isoformat()}"
            ),
        }

    results = asyncio.run(scenario())
    exact_payload = results["exact"]
    assert isinstance(exact_payload, qq_module.QQMediaPayload)
    assert exact_payload.filename == exact.name
    assert exact_payload.data == exact.read_bytes()

    recent_reply = results["recent"]
    assert isinstance(recent_reply, str)
    assert "未找到脚本「测试」" in recent_reply
    assert "最近有日志的日期：" in recent_reply
    assert today.isoformat() in recent_reply
    assert "BACKUP" not in recent_reply

    fallback_payload = results["fallback"]
    assert isinstance(fallback_payload, qq_module.QQMediaPayload)
    assert fallback_payload.filename == extra_only.name
    assert fallback_payload.data == extra_only.read_bytes()

    assert results["bad_wildcard"] == "托管日志文件名格式无效。"
    assert results["bad_plain"] == "托管日志文件名格式无效。"
    assert qq_module._is_valid_strftime_format("%Y%m%d") is True
    assert qq_module._is_valid_strftime_format("%Y%%%m") is True
    assert qq_module._is_valid_strftime_format("%Q%Y") is False
    assert qq_module._is_valid_strftime_format("%Y%") is False


def test_log_help_and_relative_dates(qq_module, monkeypatch, tmp_path):
    today = date.today()
    yesterday = today - timedelta(days=1)
    script_entry = SimpleNamespace(
        Info=SimpleNamespace(Name="BetterGI", RootPath=str(tmp_path)),
        Script=SimpleNamespace(LogPath="", LogPathFormat=""),
    )
    config = SimpleNamespace(
        log_path=tmp_path / "app.log",
        ScriptConfig=SimpleNamespace(items=lambda: [("s1", script_entry)]),
    )
    _install_fake_host(monkeypatch, config=config, task_manager=SimpleNamespace())
    provider = qq_module.AutoMasQQDataProvider()

    async def scenario():
        return (
            await provider.reply_for("logs", "帮助"),
            await provider.reply_for("logs", "help"),
            await provider.reply_for("logs", "?"),
        )

    help_reply, help_en, question = asyncio.run(scenario())
    for reply in (help_reply, help_en, question):
        assert "用法：/日志 [日期] [脚本名称]" in reply
        assert "BetterGI" in reply
        assert "今天 / 昨天" in reply
    assert qq_module.AutoMasQQDataProvider._parse_log_query("今天") == ("", today, None)
    assert qq_module.AutoMasQQDataProvider._parse_log_query("昨天") == (
        "",
        yesterday,
        None,
    )
    assert qq_module.AutoMasQQDataProvider._parse_log_query("BetterGI 昨天") == (
        "BetterGI",
        yesterday,
        None,
    )


def test_plugin_cards_data_and_image(qq_module, monkeypatch, tmp_path):
    records = [
        SimpleNamespace(
            info=SimpleNamespace(
                display_name="BetterGI 专项",
                plugin_name="bettergi_adapter",
                package_name="auto-mas-bettergi-adapter",
                version="2.0.5",
                description="使用 BetterGI 运行原神一条龙，管理账号配置和备份。",
                author="AUTO-MAS Team",
                enabled=True,
                is_local=False,
                source="installed",
            ),
            iconPng="",
        ),
        SimpleNamespace(
            info=SimpleNamespace(
                display_name="更好的MAS",
                plugin_name="bettermas",
                package_name="AutoMas-BetterMas",
                version="0.5.0",
                description="● 活动日历\n● 日志汇总",
                author="Ruinaqaq",
                enabled=True,
                is_local=False,
                source="installed",
            ),
            iconPng="",
        ),
        SimpleNamespace(
            info=SimpleNamespace(
                display_name="AUTO-MAS 核心",
                plugin_name="auto_mas_core",
                package_name="auto_mas_core",
                version="5.10.0b5",
                description="核心系统插件",
                author="",
                enabled=False,
                is_local=True,
                source="local",
            ),
            iconPng="",
        ),
    ]
    config = SimpleNamespace(plugin_registry=SimpleNamespace(items=lambda: [(f"u{i}", r) for i, r in enumerate(records)]))
    _install_fake_host(monkeypatch, config=config, task_manager=SimpleNamespace())
    provider = qq_module.AutoMasQQDataProvider()

    cards = asyncio.run(provider.plugin_cards())
    assert [card["name"] for card in cards] == [
        "BetterGI 专项",
        "更好的MAS",
        "AUTO-MAS 核心",
    ]
    assert cards[0]["official"] is True
    assert cards[0]["local"] is False
    assert cards[0]["enabled"] is True
    assert cards[1]["official"] is False
    assert cards[2]["local"] is True
    assert cards[2]["official"] is False
    image = qq_module.render_plugin_cards_image(cards)
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(image) > 1000

    class PluginCardProvider:
        async def reply_for(self, key):
            return "AUTO-MAS 插件（3 个，已启用 2 个）\n" + "\n".join(f"插件 {i}" for i in range(8))

        async def plugin_cards(self):
            return cards

    async def scenario():
        sender = FakeSender()
        control = _control(
            qq_module,
            sender,
            provider=PluginCardProvider(),
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
        )
        await sender._handle_command(_c2c("/plugins", message_id="cards-1"))
        assert len(sender.uploads) == 1
        assert sender.uploads[0]["body"]["file_type"] == 1
        assert sender.replies[-1]["msg_type"] == 7
        await control.stop()

    asyncio.run(scenario())


def test_qualified_help_aliases_send_image(qq_module):

    class HelpProvider:
        async def reply_for(self, key):
            return "帮助内容：\n" + "\n".join(f"指令 {i} 说明" for i in range(12))

    async def scenario():
        sender = FakeSender()
        control = _control(
            qq_module,
            sender,
            provider=HelpProvider(),
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
        )
        await sender._handle_command(_c2c("/查询帮助", message_id="en-help-1"))
        assert len(sender.uploads) == 1
        assert sender.uploads[0]["body"]["file_type"] == 1
        assert sender.replies[-1]["msg_type"] == 7
        await sender._handle_command(_c2c("q help", message_id="en-help-2"))
        assert len(sender.uploads) == 2
        await control.stop()

    asyncio.run(scenario())


def test_parse_qq_log_argument(qq_module):
    parse = qq_module.parse_qq_log_argument
    assert parse("/日志") == ""
    assert parse("/日志 2026-12-29") == "2026-12-29"
    assert parse("日志 BetterGI") == "BetterGI"
    assert parse("logs BetterGI 2026-12-29") == "BetterGI 2026-12-29"
    assert parse("/查询帮助") == ""
    assert parse("/状态 2026-12-29") == ""


def test_query_image_rendering_and_media_send(qq_module):
    assert qq_module.should_render_query_image(
        "plugins", "\n".join(["✅ BetterMas 0.5.0"] * 6)
    )
    assert qq_module.should_render_query_image("help", "说明" * 60)
    assert not qq_module.should_render_query_image("status", "AUTO-MAS 运行中：空闲")
    assert not qq_module.should_render_query_image("logs", "说明" * 100)
    image = qq_module.render_qq_text_image(
        "插件列表", "AUTO-MAS 插件（2 个）\n✅ BetterMas 0.5.0\n⛔ demo（未启用）"
    )
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(image) > 500

    class LongProvider:
        async def reply_for(self, key):
            if key == "help":
                return "帮助内容：\n" + "\n".join(f"指令 {i} 说明" for i in range(12))
            return "简短回复"

    async def scenario():
        sender = FakeSender()
        control = _control(
            qq_module,
            sender,
            provider=LongProvider(),
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
        )
        await sender._handle_command(_c2c("/查询帮助", message_id="img-1"))
        assert len(sender.uploads) == 1
        assert sender.uploads[0]["body"]["file_type"] == 1
        assert sender.replies[-1]["msg_type"] == 7
        await sender._handle_command(_c2c("/状态", message_id="img-2"))
        assert len(sender.uploads) == 1
        assert sender.replies[-1]["content"] == "简短回复"
        await control.stop()

    asyncio.run(scenario())


def test_log_query_sends_file_payload(qq_module):
    payload = qq_module.QQMediaPayload(
        kind="file", data=b"hello log\n", filename="app.log", summary="app.log（9 B）"
    )

    class LogProvider:
        def __init__(self):
            self.arguments = []

        async def reply_for(self, key, argument=""):
            self.arguments.append((key, argument))
            return payload

    async def scenario():
        sender = FakeSender()
        provider = LogProvider()
        control = _control(
            qq_module,
            sender,
            provider=provider,
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
        )
        await sender._handle_command(
            _c2c("/日志 BetterGI 2026-12-29", message_id="file-1")
        )
        await control._wait_background()
        assert provider.arguments == [("logs", "BetterGI 2026-12-29")]
        assert len(sender.uploads) == 1
        upload = sender.uploads[0]
        assert upload["body"]["file_type"] == 4
        assert upload["body"]["file_name"] == "app.log"
        assert upload["body"]["srv_send_msg"] is False
        assert upload["body"]["file_data"]
        assert sender.replies[-1]["msg_type"] == 7
        assert sender.replies[-1]["media"] == {"file_info": "FILE_INFO_1"}
        await control.stop()

    asyncio.run(scenario())


# ── QQ 指令面板同步 ─────────────────────────────────────────────────────────


def _panel_control(qq_module, sender, tmp_path, *, enabled=True, capabilities=None):
    flag = {"enabled": bool(enabled)}
    control = qq_module.QQControl(
        enabled=lambda: flag["enabled"],
        provider=FakeProvider(),
        capabilities=capabilities,
        poll_interval=0.5,
        state_path=tmp_path / "qq_panel.json",
    )
    control._resolve_sender = lambda: sender
    return control, flag


def test_first_help_image_sent_once_persisted_across_restart(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert len(sender.uploads) == 1
        upload = sender.uploads[0]
        assert upload["endpoint"].endswith("/v2/users/ADMIN_OPENID_0001/files")
        assert upload["body"]["file_type"] == 1
        assert upload["body"]["srv_send_msg"] is False
        assert upload["body"]["file_data"]
        media_replies = [reply for reply in sender.replies if reply.get("msg_type") == 7]
        assert len(media_replies) == 1
        assert media_replies[0]["openid"] == "ADMIN_OPENID_0001"
        assert media_replies[0]["media"] == {"file_info": "FILE_INFO_1"}
        # 首次帮助是主动消息（每月主动消息额度 1 条），不能携带被动回复 msg_id。
        assert "msg_id" not in media_replies[0]
        state_file = tmp_path / "qq_help_sent.json"
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        binding_key = control._binding_key("1905743569", "ADMIN_OPENID_0001")
        assert list(saved["sent"]) == [binding_key]
        assert "ADMIN_OPENID_0001" not in state_file.read_text(encoding="utf-8")

        await control.tick()
        assert len(sender.uploads) == 1

        flag["enabled"] = False
        await control.tick()
        flag["enabled"] = True
        await control.tick()
        assert len(sender.uploads) == 1

        await control.stop()
        restarted, _restarted_flag = _panel_control(qq_module, sender, tmp_path)
        await restarted.tick()
        assert len(sender.uploads) == 1
        await restarted.stop()

    asyncio.run(scenario())


def test_first_help_resent_only_for_new_admin_binding(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert len(sender.uploads) == 1

        sender._openid = "ADMIN_OPENID_0002"
        await control.tick()
        assert len(sender.uploads) == 2
        assert sender.uploads[-1]["endpoint"].endswith(
            "/v2/users/ADMIN_OPENID_0002/files"
        )

        sender._openid = "ADMIN_OPENID_0001"
        await control.tick()
        assert len(sender.uploads) == 2
        await control.stop()

    asyncio.run(scenario())


def test_first_help_waits_for_gateway_and_retries_failed_upload(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        sender._gateway_online = False
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert sender.uploads == []
        assert not (tmp_path / "qq_help_sent.json").exists()

        sender._gateway_online = True
        original = sender._request_with_token
        state = {"fail": True}

        async def flaky_upload(**kwargs):
            if state["fail"]:
                state["fail"] = False
                raise RuntimeError("upload failed")
            return await original(**kwargs)

        sender._request_with_token = flaky_upload
        await control.tick()
        assert sender.uploads == []
        assert not (tmp_path / "qq_help_sent.json").exists()

        control._help_next_attempt_at = 0.0
        await control.tick()
        assert len(sender.uploads) == 1
        assert (tmp_path / "qq_help_sent.json").exists()
        await control.stop()

    asyncio.run(scenario())


def test_first_help_falls_back_to_text_when_render_fails(
    qq_module, tmp_path, monkeypatch
):
    def broken_render(*_args, **_kwargs):
        raise RuntimeError("render failed")

    monkeypatch.setattr(qq_module, "render_qq_text_image", broken_render)

    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert sender.uploads == []
        text_replies = [reply for reply in sender.replies if reply.get("msg_type") == 0]
        assert len(text_replies) == 1
        assert "查询帮助" in text_replies[0]["content"]
        assert "msg_id" not in text_replies[0]
        assert (tmp_path / "qq_help_sent.json").exists()
        await control.stop()

    asyncio.run(scenario())


def test_panel_created_for_bound_admin(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert len(sender.panels) == 1
        detail = next(iter(sender.panels.values()))
        assert detail["scope"] == "c2c"
        assert detail["target_type"] == "specific"
        assert detail["user_openids"] == ["ADMIN_OPENID_0001"]
        assert detail["panel"]["remark"] == qq_module.PANEL_REMARK
        items = detail["panel"]["items"]
        assert [item["name"] for item in items] == [
            "状态", "任务", "队列", "托管", "插件", "日志", "查询帮助", "截屏", "录屏",
        ]
        assert all(item["type"] == "command" for item in items)
        assert all(0 < len(item["desc"]) <= 15 for item in items)
        snapshot = control.snapshot()
        assert snapshot["panelReady"] is True
        assert snapshot["panelState"] == "ready"
        assert snapshot["panelError"] == ""
        state_file = tmp_path / "qq_panel.json"
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved["panel_id"] in sender.panels
        calls_before = len(sender.calls)
        await control.tick()
        assert len(sender.calls) == calls_before
        await control.stop()

    asyncio.run(scenario())


def test_panel_reused_updates_content_and_admin_target(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        panel_id = next(iter(sender.panels))
        panel = sender.panels[panel_id]
        panel["panel"]["items"] = [{"type": "command", "name": "旧", "desc": "旧描述"}]
        sender._openid = "ADMIN_OPENID_0002"
        await control.tick()
        assert list(sender.panels) == [panel_id]
        assert panel["user_openids"] == ["ADMIN_OPENID_0002"]
        assert panel["panel"]["items"][0]["name"] == "状态"
        target_bodies = [body for method, url, body in sender.calls if url.endswith("/target")]
        assert {"op": "add", "user_openids": ["ADMIN_OPENID_0002"]} in target_bodies
        assert {"op": "del", "user_openids": ["ADMIN_OPENID_0001"]} in target_bodies
        await control.stop()

    asyncio.run(scenario())


def test_panel_recreated_after_remote_delete_and_state_lost_reuse(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        old_panel_id = next(iter(sender.panels))
        del sender.panels[old_panel_id]
        await control.tick(force_panel=True)
        assert len(sender.panels) == 1
        new_panel_id = next(iter(sender.panels))
        assert new_panel_id != old_panel_id
        saved = json.loads((tmp_path / "qq_panel.json").read_text(encoding="utf-8"))
        assert saved["panel_id"] == new_panel_id
        assert control.snapshot()["panelState"] == "ready"
        await control.stop()

        # 本机状态文件丢失时，通过面板备注找回已有面板，不重复创建
        fresh_path = tmp_path / "another" / "qq_panel.json"
        control2 = qq_module.QQControl(
            enabled=lambda: True,
            provider=FakeProvider(),
            poll_interval=0.5,
            state_path=fresh_path,
        )
        control2._resolve_sender = lambda: sender
        sender.calls.clear()
        await control2.tick()
        assert list(sender.panels) == [new_panel_id]
        assert not any(method == "POST" for method, _url, _body in sender.calls)
        saved2 = json.loads(fresh_path.read_text(encoding="utf-8"))
        assert saved2["panel_id"] == new_panel_id
        await control2.stop()

    asyncio.run(scenario())


def test_disabled_control_removes_panel(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert len(sender.panels) == 1
        flag["enabled"] = False
        await control.tick()
        assert sender.panels == {}
        assert not (tmp_path / "qq_panel.json").exists()
        snapshot = control.snapshot()
        assert snapshot["panelState"] == "disabled"
        assert snapshot["panelReady"] is False
        assert not hasattr(sender, "_bettermas_qq_owner")
        await control.tick()
        assert [method for method, _url, _body in sender.calls].count("DELETE") == 1
        await control.stop()

    asyncio.run(scenario())


def test_panel_failure_records_error_and_backoff(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        sender.panel_error = "QQ 官方机器人 HTTP 请求失败（状态码 500）"
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        snapshot = control.snapshot()
        assert snapshot["panelState"] == "error"
        assert snapshot["panelReady"] is False
        assert "500" in snapshot["panelError"]
        panel_calls = [call for call in sender.calls if "/v2/panels" in call[1]]
        assert len(panel_calls) == 1
        await control.tick()
        assert len([call for call in sender.calls if "/v2/panels" in call[1]]) == 1  # 失败后进入退避，不每次巡检重试
        sender.panel_error = None
        await control.tick(force_panel=True)
        assert len(sender.panels) == 1
        snapshot = control.snapshot()
        assert snapshot["panelState"] == "ready"
        assert snapshot["panelError"] == ""
        await control.stop()

    asyncio.run(scenario())


def test_stop_remove_panel_flag(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        assert len(sender.panels) == 1
        await control.stop(remove_panel=True)
        assert sender.panels == {}
        assert not (tmp_path / "qq_panel.json").exists()
        assert not hasattr(sender, "_bettermas_qq_owner")

    asyncio.run(scenario())


def test_stop_without_remove_panel_keeps_panel(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        panel_id = next(iter(sender.panels))
        await control.stop()
        assert list(sender.panels) == [panel_id]
        assert json.loads((tmp_path / "qq_panel.json").read_text(encoding="utf-8"))["panel_id"] == panel_id
        assert not hasattr(sender, "_bettermas_qq_owner")

    asyncio.run(scenario())


# ── 权限开关 / 操作指令 / 管理员昵称 ───────────────────────────────────────


def test_parse_action_commands_and_panel_capabilities(qq_module):
    parse = qq_module.parse_qq_action_command
    assert parse("/停止任务 测试任务") == ("stop_task", "测试任务", False)
    assert parse("停止 常规任务") == ("stop_task", "常规任务", False)
    assert parse("/stop") == ("stop_task", "", False)
    assert parse("启用插件 demo") == ("enable_plugin", "demo", False)
    assert parse("/禁用插件 BetterMas") == ("disable_plugin", "BetterMas", False)
    assert parse("重载插件 demo") == ("reload_plugin", "demo", False)
    assert parse("停止全部任务") == ("stop_all", "", False)
    assert parse("卸载插件 demo") == ("uninstall_plugin", "demo", False)
    assert parse("重试 某脚本") == ("retry_script", "某脚本", False)
    assert parse("/启动队列 某队列") == ("start_queue", "某队列", False)
    assert parse("重试托管 某脚本") == ("retry_script", "某脚本", False)
    assert parse("/retry 某脚本") == ("retry_script", "某脚本", False)
    assert parse("retry script 某脚本") == ("retry_script", "某脚本", False)
    assert parse("start queue 某队列") == ("start_queue", "某队列", False)
    assert parse("/stop") == ("stop_task", "", False)
    assert parse("stop task 日常") == ("stop_task", "日常", False)
    assert parse("enable plugin Demo") == ("enable_plugin", "Demo", False)
    assert parse("plugin enable Demo") == ("enable_plugin", "Demo", False)
    assert parse("/disable Demo") == ("disable_plugin", "Demo", False)
    assert parse("/reload Demo") == ("reload_plugin", "Demo", False)
    assert parse("/uninstall Demo") == ("uninstall_plugin", "Demo", False)
    assert parse("stopall") == ("stop_all", "", False)
    assert parse("/stop_all") == ("stop_all", "", False)
    assert parse("stop all tasks") == ("stop_all", "", False)
    assert parse("record screen 8") == ("record_screen", "8", False)
    assert parse("/record 8") == ("record_screen", "8", False)
    assert parse("/screenshot") == ("screenshot", "", False)
    assert parse("/截屏") == ("screenshot", "", False)
    assert parse("截图 忽略参数") == ("screenshot", "忽略参数", False)
    assert parse("/录屏") == ("record_screen", "", False)
    assert parse("录屏 8") == ("record_screen", "8", False)
    choice = qq_module.parse_qq_choice_reply
    assert choice("1") == 1
    assert choice(" 12 ") == 12
    assert choice("#2") == 2
    assert choice("2.") == 2
    assert choice("3、") == 3
    assert choice("序号4") == 4
    assert choice("/5") == 5
    assert choice("0") == 0
    assert choice("你好") is None
    assert choice("1 2") is None
    assert parse("帮助") is None
    assert parse("你好") is None
    assert parse("") is None
    assert parse("查询 任务") is None

    base_items = qq_module.build_qq_panel_items({})
    assert [item["name"] for item in base_items] == [
        "状态", "任务", "队列", "托管", "插件", "日志", "查询帮助", "截屏", "录屏",
    ]
    task_items = qq_module.build_qq_panel_items({"taskControl": True})
    task_names = [item["name"] for item in task_items]
    assert all(name in task_names for name in ("重试托管", "启动队列", "停止任务"))
    assert "启用插件" not in task_names
    assert "停止全部任务" not in task_names
    assert {"截屏", "录屏"} <= set(task_names)
    all_items = qq_module.build_qq_panel_items(
        {"taskControl": True, "pluginManage": True, "highRisk": True}
    )
    all_names = [item["name"] for item in all_items]
    assert len(all_items) == 17
    assert all(len(name) <= 14 for name in all_names)
    assert all(0 < len(item["desc"]) <= 15 for item in all_items)
    assert {
        "启用插件",
        "禁用插件",
        "重载插件",
        "停止全部任务",
        "卸载插件",
        "截屏",
        "录屏",
    } <= set(all_names)


def test_actions_disabled_by_default_are_rejected(qq_module):
    async def scenario():
        sender = FakeSender()
        executor = FakeActionExecutor()
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
            action_executor=executor,
        )
        commands = [
            "/停止任务 测试任务",
            "/启用插件 demo",
            "/停止全部任务",
            "重试托管 某脚本",
            "rerun 某脚本",
            "start_queue 某队列",
        ]
        for index, content in enumerate(commands, 1):
            await sender._handle_command(_c2c(content, message_id=f"deny-{index}"))
        assert len(sender.replies) == len(commands)
        assert all("未开启" in row["content"] for row in sender.replies)
        assert executor.calls == []
        assert sender.original_calls == []
        assert sender.uploads == []
        await control.stop()

    asyncio.run(scenario())


def test_native_task_commands_pass_through_when_task_control_disabled(qq_module):
    async def scenario():
        sender = FakeSender()
        executor = FakeActionExecutor()
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
            action_executor=executor,
        )
        contents = [
            "/重试 测试脚本",
            "重试 测试脚本",
            "重试",
            "重试 help",
            "重试 list 2",
            "retry -- help",
            "Retry test-script",
            "/启动队列 测试队列",
            "启动队列 list",
            "/start test-queue",
            "START queue",
        ]
        for index, content in enumerate(contents, 1):
            await sender._handle_command(_c2c(content, message_id=f"native-{index}"))
        assert sender.replies == []
        assert executor.calls == []
        assert [call[0]["content"] for call in sender.original_calls] == contents
        assert all(group is False for _, group in sender.original_calls)
        assert all(
            f"native-{index}" not in sender._command_ids
            for index in range(1, len(contents) + 1)
        )
        await control.stop()

    asyncio.run(scenario())


def test_native_help_passes_through_and_qualified_help_stays_in_bettermas(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(qq_module, sender)
        native_contents = ["/帮助", "帮助", "/help", "help", "HELP"]
        for index, content in enumerate(native_contents, 1):
            await sender._handle_command(_c2c(content, message_id=f"host-help-{index}"))
        assert sender.replies == []
        assert [call[0]["content"] for call in sender.original_calls] == native_contents
        assert all(
            f"host-help-{index}" not in sender._command_ids
            for index in range(1, len(native_contents) + 1)
        )
        qualified = ["/查询帮助", "q help", "qq帮助", "查询 帮助", "?"]
        for index, content in enumerate(qualified, 1):
            await sender._handle_command(_c2c(content, message_id=f"bm-help-{index}"))
        assert [row["content"] for row in sender.replies] == ["REPLY:help"] * len(qualified)
        assert len(sender.original_calls) == len(native_contents)
        await control.stop()

    asyncio.run(scenario())


def test_non_admin_native_commands_still_rejected(qq_module):
    async def scenario():
        sender = FakeSender()
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: {"taskControl": False, "pluginManage": False, "highRisk": False},
        )
        await sender._handle_command(
            _c2c("/重试 某脚本", openid="OTHER_USER", message_id="deny-native-1")
        )
        await sender._handle_command(
            _c2c("/帮助", openid="OTHER_USER", message_id="deny-native-2")
        )
        assert len(sender.replies) == 2
        assert all("无权限" in row["content"] for row in sender.replies)
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_non_admin_action_is_rejected(qq_module):
    async def scenario():
        sender = FakeSender()
        executor = FakeActionExecutor()
        caps = {"taskControl": True, "pluginManage": True, "highRisk": True}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/停止任务 测试", openid="OTHER_USER"))
        assert len(sender.replies) == 1
        assert "无权限" in sender.replies[0]["content"]
        assert executor.calls == []
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_task_control_enabled_executes_without_native_passthrough(qq_module):
    async def scenario():
        sender = FakeSender()
        executor = FakeActionExecutor()
        caps = {"taskControl": True, "pluginManage": False, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/停止任务 日常", message_id="task-1"))
        await control._wait_background()
        assert [row["content"] for row in sender.replies] == ["ACTION:stop_task:日常"]
        assert executor.calls == [("stop_task", "日常")]
        assert sender.original_calls == []
        # 重试 / 启动队列统一由 BetterMas 校验参数与候选列表，避免宿主长文本
        await sender._handle_command(_c2c("重试 某脚本", message_id="task-2"))
        await control._wait_background()
        assert [row["content"] for row in sender.replies] == [
            "ACTION:stop_task:日常",
            "ACTION:retry_script:某脚本",
        ]
        assert executor.calls == [("stop_task", "日常"), ("retry_script", "某脚本")]
        await sender._handle_command(_c2c("/启动队列 日常队列", message_id="task-3"))
        await control._wait_background()
        assert sender.replies[-1]["content"] == "ACTION:start_queue:日常队列"
        assert executor.calls[-1] == ("start_queue", "日常队列")
        assert sender.original_calls == []
        await control.stop()

    asyncio.run(scenario())


def test_plugin_and_high_risk_switches_are_independent(qq_module):
    async def scenario():
        sender = FakeSender()
        executor = FakeActionExecutor()
        caps = {"taskControl": True, "pluginManage": False, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/启用插件 demo", message_id="p-1"))
        assert "未开启" in sender.replies[-1]["content"]
        assert "插件管理" in sender.replies[-1]["content"]
        assert executor.calls == []

        caps["pluginManage"] = True
        await sender._handle_command(_c2c("/启用插件 demo", message_id="p-2"))
        await control._wait_background()
        assert sender.replies[-1]["content"] == "ACTION:enable_plugin:demo"
        assert executor.calls == [("enable_plugin", "demo")]

        await sender._handle_command(_c2c("/停止全部任务", message_id="p-3"))
        assert "未开启" in sender.replies[-1]["content"]
        assert "高危操作" in sender.replies[-1]["content"]
        assert len(executor.calls) == 1

        caps["highRisk"] = True
        await sender._handle_command(_c2c("/停止全部任务", message_id="p-4"))
        await control._wait_background()
        assert sender.replies[-1]["content"] == "ACTION:stop_all:"
        assert executor.calls[-1] == ("stop_all", "")
        await control.stop()

    asyncio.run(scenario())


def test_media_actions_screenshot_and_record(qq_module):
    async def scenario():
        sender = FakeSender()
        image = qq_module.QQMediaPayload(
            kind="image", data=b"\xff\xd8fake-jpeg", summary="1280×720，12 KB"
        )
        video = qq_module.QQMediaPayload(
            kind="video", data=b"fake-mp4", summary="3 秒，1280×720，12 KB"
        )
        executor = FakeMediaExecutor(image, qq_module)
        caps = {"taskControl": False, "pluginManage": False, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/截屏", message_id="media-1"))
        await control._wait_background()
        assert executor.calls == [("capture_screenshot", "")]
        assert len(sender.uploads) == 1
        upload = sender.uploads[0]
        assert upload["endpoint"].endswith("/v2/users/ADMIN_OPENID_0001/files")
        assert upload["body"]["file_type"] == 1
        assert upload["body"]["srv_send_msg"] is False
        assert upload["body"]["file_data"]
        media_reply = sender.replies[-1]
        assert media_reply["msg_type"] == 7
        assert media_reply["media"] == {"file_info": "FILE_INFO_1"}

        executor.payload = video
        await sender._handle_command(_c2c("/录屏 3", message_id="media-2"))
        await control._wait_background()
        assert executor.record_calls == [3.0]
        assert any("正在录制屏幕 3 秒" in row.get("content", "") for row in sender.replies)
        assert len(sender.uploads) == 2
        assert sender.uploads[1]["body"]["file_type"] == 2
        media_reply = sender.replies[-1]
        assert media_reply["msg_type"] == 7
        assert media_reply["media"] == {"file_info": "FILE_INFO_2"}

        await sender._handle_command(_c2c("/录屏 99", message_id="media-3"))
        await control._wait_background()
        assert "1-30" in sender.replies[-1]["content"]
        assert executor.record_calls == [3.0]
        assert len(sender.uploads) == 2
        await control.stop()

    asyncio.run(scenario())


def test_parse_record_seconds(qq_module):
    parse = qq_module.AutoMasQQActionExecutor.parse_record_seconds
    assert parse("") == 5.0
    assert parse("8") == 8.0
    assert parse("3秒") == 3.0
    assert parse("2.5s") == 2.5
    with pytest.raises(ValueError):
        parse("0")
    with pytest.raises(ValueError):
        parse("31")
    with pytest.raises(ValueError):
        parse("abc")


def test_panel_sync_follows_capability_switches(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        caps = {"taskControl": False, "pluginManage": False, "highRisk": False}
        control, _flag = _panel_control(
            qq_module, sender, tmp_path, capabilities=lambda: dict(caps)
        )
        await control.tick()
        panel_id = next(iter(sender.panels))
        assert [item["name"] for item in sender.panels[panel_id]["panel"]["items"]] == [
            "状态", "任务", "队列", "托管", "插件", "日志", "查询帮助", "截屏", "录屏",
        ]
        caps["taskControl"] = True
        await control.tick()
        names = [item["name"] for item in sender.panels[panel_id]["panel"]["items"]]
        assert "重试托管" in names and "启用插件" not in names
        assert {"截屏", "录屏"} <= set(names)
        snapshot_caps = control.snapshot()["capabilities"]
        assert snapshot_caps["taskControl"] is True
        assert snapshot_caps["pluginManage"] is False
        assert snapshot_caps["highRisk"] is False
        caps.update({"pluginManage": True, "highRisk": True})
        await control.tick()
        assert list(sender.panels) == [panel_id]
        names = [item["name"] for item in sender.panels[panel_id]["panel"]["items"]]
        assert len(names) == 17
        assert {"启用插件", "禁用插件", "重载插件", "停止全部任务", "卸载插件"} <= set(names)
        await control.stop()

    asyncio.run(scenario())


def test_snapshot_shows_admin_nickname(qq_module, tmp_path):
    async def scenario():
        sender = FakePanelSender()
        sender.username = "逗号，"
        control, _flag = _panel_control(qq_module, sender, tmp_path)
        await control.tick()
        snapshot = control.snapshot()
        assert snapshot["adminName"] == "逗号，"
        assert snapshot["adminMasked"] == "ADMI…0001"
        assert "secret" not in str(snapshot)
        await control.stop()

    asyncio.run(scenario())


# ── AutoMasQQActionExecutor ────────────────────────────────────────────────


class FakeTaskManager:
    def __init__(self, tasks):
        self.task_info = tasks
        self.stops = []
        self.creating_count = 0

    async def stop(self, task_id):
        self.stops.append(task_id)


class FakePluginManager:
    def __init__(self):
        self.calls = []

    async def enable(self, record):
        self.calls.append(("enable", record.info.plugin_name))

    async def disable(self, record):
        self.calls.append(("disable", record.info.plugin_name))

    async def reload(self, record):
        self.calls.append(("reload", record.info.plugin_name))

    async def uninstall(self, record):
        self.calls.append(("uninstall", record.info.plugin_name))
        return {"ok": True}


def test_action_executor_stop_task_and_stop_all(qq_module):
    async def scenario():
        task_a = SimpleNamespace(
            info=SimpleNamespace(name="日常任务", status="running")
        )
        task_b = SimpleNamespace(
            info=SimpleNamespace(name="周常任务", status="running")
        )
        manager = FakeTaskManager({"id-a": task_a, "id-b": task_b})
        executor = qq_module.AutoMasQQActionExecutor(task_manager=manager)

        result = await executor.execute("stop_task", "日常任务")
        assert "已停止任务" in result and "日常任务" in result
        assert manager.stops == ["id-a"]

        result = await executor.execute("stop_task", "")
        assert "请回复序号选择" in result
        assert "1. 日常任务（运行中）" in result
        assert "2. 周常任务（运行中）" in result
        assert manager.stops == ["id-a"]

        result = await executor.execute("stop_task", "不存在")
        assert "未找到正在运行的任务" in result
        assert "请回复序号选择" in result
        assert "1. 日常任务（运行中）" in result
        assert manager.stops == ["id-a"]

        result = await executor.execute("stop_all")
        assert "已停止全部" in result
        assert manager.stops == ["id-a", "ALL"]

        empty_manager = FakeTaskManager({})
        empty_executor = qq_module.AutoMasQQActionExecutor(task_manager=empty_manager)
        assert "没有正在运行" in await empty_executor.execute("stop_all")
        assert "没有正在运行" in await empty_executor.execute("stop_task", "")
        assert "用法：停止任务" in await empty_executor.execute("stop_task", "帮助")

    asyncio.run(scenario())


def test_action_executor_stop_task_help_and_list_do_not_prompt(qq_module):
    async def scenario():
        task_a = SimpleNamespace(
            info=SimpleNamespace(name="日常任务", status="running")
        )
        task_b = SimpleNamespace(
            info=SimpleNamespace(name="周常任务", status="pending")
        )
        manager = FakeTaskManager({"id-a": task_a, "id-b": task_b})
        executor = qq_module.AutoMasQQActionExecutor(task_manager=manager)

        for keyword in ("帮助", "help", "?", "？"):
            reply = await executor.execute("stop_task", keyword)
            assert "用法：停止任务" in reply
            assert "停止任务 list" in reply
        for keyword in ("list", "列表"):
            reply = await executor.execute("stop_task", keyword)
            assert "当前有 2 个运行中的任务" in reply
            assert "• 日常任务（运行中）" in reply
            assert "• 周常任务（等待中）" in reply
            assert "请回复序号" not in reply
        assert executor._pending_store == {}
        assert manager.stops == []

    asyncio.run(scenario())


def test_action_executor_plugin_help_and_list_do_not_prompt(qq_module):
    def record(plugin_name, display_name, *, enabled=False, is_core=False):
        return SimpleNamespace(
            info=SimpleNamespace(
                plugin_name=plugin_name,
                display_name=display_name,
                package_name=plugin_name,
                version="1.0",
                enabled=enabled,
                is_core=is_core,
            )
        )

    records = [
        record("bettermas", "BetterMas", enabled=True),
        record("demo", "Demo"),
        record("active", "Active", enabled=True),
        record("core", "Core", enabled=True, is_core=True),
    ]
    config = SimpleNamespace(
        plugin_registry=SimpleNamespace(values=lambda: records)
    )
    manager = FakePluginManager()

    async def scenario():
        executor = qq_module.AutoMasQQActionExecutor(
            config=config, plugin_manager=manager
        )
        for keyword in ("帮助", "help", "?", "？"):
            reply = await executor.execute("enable_plugin", keyword)
            assert "用法：启用插件 <插件名称>" in reply
            assert "启用插件 list" in reply
        for keyword in ("list", "列表"):
            reply = await executor.execute("enable_plugin", keyword)
            assert "可启用的插件（1 个）" in reply
            assert "• Demo（v1.0｜未启用）" in reply
            assert "请回复序号" not in reply
        reply = await executor.execute("disable_plugin", "list")
        assert "可禁用的插件（1 个）" in reply
        assert "• Active（v1.0｜已启用）" in reply
        assert "Demo" not in reply
        assert executor._pending_store == {}
        assert manager.calls == []

    asyncio.run(scenario())


def test_action_commands_help_and_list_through_control(qq_module):
    async def scenario():
        task_a = SimpleNamespace(
            info=SimpleNamespace(name="日常任务", status="running")
        )
        manager = FakeTaskManager({"id-a": task_a})
        plugin_records = [
            SimpleNamespace(
                info=SimpleNamespace(
                    plugin_name="demo",
                    display_name="Demo",
                    package_name="demo",
                    version="1.0",
                    enabled=False,
                    is_core=False,
                )
            )
        ]
        plugin_manager = FakePluginManager()
        executor = qq_module.AutoMasQQActionExecutor(
            config=SimpleNamespace(
                plugin_registry=SimpleNamespace(values=lambda: plugin_records)
            ),
            task_manager=manager,
            plugin_manager=plugin_manager,
        )
        sender = FakeSender()
        caps = {"taskControl": True, "pluginManage": True, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )

        await sender._handle_command(_c2c("/停止任务 帮助", message_id="help-1"))
        await control._wait_background()
        assert "用法：停止任务" in sender.replies[-1]["content"]
        assert control._pending_choices == {}

        await sender._handle_command(_c2c("/停止任务 list", message_id="list-1"))
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "• 日常任务（运行中）" in reply
        assert "请回复序号" not in reply
        assert control._pending_choices == {}

        await sender._handle_command(_c2c("/启用插件 list", message_id="list-2"))
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "可启用的插件（1 个）" in reply
        assert "• Demo（v1.0｜未启用）" in reply
        assert "请回复序号" not in reply
        assert control._pending_choices == {}
        assert manager.stops == []
        assert plugin_manager.calls == []
        await control.stop()

    asyncio.run(scenario())


def test_action_executor_start_commands_use_host_runner(qq_module):
    calls = []

    async def runner(action, name):
        calls.append((action, name))
        return f"HOST:{action}:{name}"

    async def scenario():
        executor = qq_module.AutoMasQQActionExecutor(host_command_runner=runner)
        assert await executor.execute("retry_script", "日常") == "HOST:retry_script:日常"
        assert await executor.execute("start_queue", "队列A") == "HOST:start_queue:队列A"
        assert await executor.execute("retry_script", "list") == "HOST:list_scripts:"
        assert "请使用" in await executor.execute("retry_script", "")
        assert "用法" in await executor.execute("start_queue", "help")
        assert calls == [
            ("retry_script", "日常"),
            ("start_queue", "队列A"),
            ("list_scripts", ""),
        ]

    asyncio.run(scenario())


def test_action_executor_plugin_management_and_self_protection(qq_module):
    def record(plugin_name, display_name="", *, enabled=False, is_core=False):
        return SimpleNamespace(
            info=SimpleNamespace(
                plugin_name=plugin_name,
                display_name=display_name or plugin_name,
                package_name=plugin_name,
                enabled=enabled,
                is_core=is_core,
            )
        )

    records = [
        record("bettermas", "BetterMas", enabled=True),
        record("demo", "Demo", enabled=False),
        record("active", "Active", enabled=True),
        record("core", "Core", enabled=True, is_core=True),
    ]
    config = SimpleNamespace(
        plugin_registry=SimpleNamespace(values=lambda: records)
    )
    manager = FakePluginManager()

    async def scenario():
        executor = qq_module.AutoMasQQActionExecutor(
            config=config, plugin_manager=manager
        )
        assert "已提交启用插件：Demo" in await executor.execute("enable_plugin", "Demo")
        assert "当前未启用" in await executor.execute("disable_plugin", "Demo")
        assert "已提交禁用插件：Active" in await executor.execute("disable_plugin", "Active")
        assert "无法重载" in await executor.execute("reload_plugin", "Demo")
        assert "已提交重载插件：Active" in await executor.execute("reload_plugin", "Active")
        assert "已提交卸载插件：Active" in await executor.execute("uninstall_plugin", "Active")
        assert "不能禁用 BetterMas 自身" in await executor.execute("disable_plugin", "BetterMas")
        assert "不能重载 BetterMas 自身" in await executor.execute("reload_plugin", "BetterMas")
        assert "不能卸载 BetterMas 自身" in await executor.execute("uninstall_plugin", "BetterMas")
        assert "无需重复启用" in await executor.execute("enable_plugin", "BetterMas")
        assert "核心插件" in await executor.execute("disable_plugin", "Core")
        assert "未找到插件" in await executor.execute("enable_plugin", "missing")
        assert manager.calls == [
            ("enable", "demo"),
            ("disable", "active"),
            ("reload", "active"),
            ("uninstall", "active"),
        ]

    asyncio.run(scenario())


def test_choice_reply_selects_script_and_plugin(qq_module):
    def plugin_record(plugin_name, display_name, *, enabled=False, is_core=False):
        return SimpleNamespace(
            info=SimpleNamespace(
                plugin_name=plugin_name,
                display_name=display_name,
                package_name=plugin_name,
                version="1.0",
                enabled=enabled,
                is_core=is_core,
            )
        )

    async def scenario():
        scripts = OrderedDict(
            [
                ("s1", SimpleNamespace(Info=SimpleNamespace(Name="BetterGI"))),
                ("s2", SimpleNamespace(Info=SimpleNamespace(Name="Maa"))),
            ]
        )
        queues = OrderedDict(
            [("q1", SimpleNamespace(Info=SimpleNamespace(Name="晨间队列")))]
        )
        records = [
            plugin_record("bettermas", "BetterMas", enabled=True),
            plugin_record("demo", "Demo"),
            plugin_record("active", "Active", enabled=True),
        ]
        config = SimpleNamespace(
            ScriptConfig=scripts,
            QueueConfig=queues,
            plugin_registry=SimpleNamespace(values=lambda: records),
        )
        host_calls = []

        async def runner(action, name):
            host_calls.append((action, name))
            return f"HOST:{action}:{name}"

        plugin_manager = FakePluginManager()
        executor = qq_module.AutoMasQQActionExecutor(
            config=config,
            plugin_manager=plugin_manager,
            host_command_runner=runner,
        )
        sender = FakeSender()
        caps = {"taskControl": True, "pluginManage": True, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )

        await sender._handle_command(_c2c("/retry", message_id="choice-1"))
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "请回复序号选择" in reply
        assert "1. BetterGI" in reply and "2. Maa" in reply
        await sender._handle_command(_c2c("2", message_id="choice-2"))
        await control._wait_background()
        assert sender.replies[-1]["content"] == "HOST:retry_script:Maa"
        assert host_calls == [("retry_script", "Maa")]

        await sender._handle_command(
            _c2c("enable plugin Dmo", message_id="choice-3")
        )
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "未找到插件「Dmo」" in reply
        assert "1. Demo（v1.0｜未启用）" in reply
        await sender._handle_command(_c2c("#1", message_id="choice-4"))
        await control._wait_background()
        assert "已提交启用插件：Demo" in sender.replies[-1]["content"]
        assert plugin_manager.calls == [("enable", "demo")]

        await sender._handle_command(_c2c("start queue", message_id="choice-5"))
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "1. 晨间队列" in reply
        await sender._handle_command(_c2c("1", message_id="choice-6"))
        await control._wait_background()
        assert sender.replies[-1]["content"] == "HOST:start_queue:晨间队列"
        assert host_calls[-1] == ("start_queue", "晨间队列")

        await control.stop()

    asyncio.run(scenario())


def test_choice_reply_for_stop_task_and_out_of_range(qq_module):
    async def scenario():
        task_a = SimpleNamespace(
            info=SimpleNamespace(name="日常任务", status="running")
        )
        task_b = SimpleNamespace(
            info=SimpleNamespace(name="周常任务", status="running")
        )
        manager = FakeTaskManager({"id-a": task_a, "id-b": task_b})
        executor = qq_module.AutoMasQQActionExecutor(task_manager=manager)
        sender = FakeSender()
        caps = {"taskControl": True, "pluginManage": False, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/stop", message_id="stop-1"))
        await control._wait_background()
        reply = sender.replies[-1]["content"]
        assert "1. 日常任务（运行中）" in reply
        assert "2. 周常任务（运行中）" in reply
        await sender._handle_command(_c2c("9", message_id="stop-2"))
        assert "序号超出范围" in sender.replies[-1]["content"]
        assert manager.stops == []
        # 超范围后候选仍保留，可继续回复正确序号
        await sender._handle_command(_c2c("1", message_id="stop-3"))
        await control._wait_background()
        assert "已停止任务：日常任务" in sender.replies[-1]["content"]
        assert manager.stops == ["id-a"]
        # 发送新的指令会清除旧的候选
        await sender._handle_command(_c2c("2", message_id="stop-4"))
        assert sender.replies[-1]["content"] != "已停止任务：周常任务"
        assert sender.original_calls and "2" in sender.original_calls[-1][0]["content"]
        await control.stop()

    asyncio.run(scenario())


# ── 评审回归：媒体被动回复、序号分配、日志过滤与超限、后台调度、宿主兼容 ────


def test_media_reply_uses_passive_msg_id_and_unique_seq(qq_module):
    async def scenario():
        sender = FakeSender()
        video = qq_module.QQMediaPayload(
            kind="video", data=b"fake-mp4", summary="3 秒，1280×720，12 KB"
        )
        image = qq_module.QQMediaPayload(
            kind="image", data=b"\xff\xd8fake-jpeg", summary="1280×720，12 KB"
        )
        executor = FakeMediaExecutor(video, qq_module)
        control = _control(qq_module, sender, action_executor=executor)

        await sender._handle_command(_c2c("/录屏 3", message_id="passive-rec-1"))
        await control._wait_background()
        rows = [row for row in sender.replies if row.get("msg_id") == "passive-rec-1"]
        assert [row["msg_seq"] for row in rows] == [1, 2]
        assert rows[0]["msg_type"] == 0 and "正在录制屏幕 3 秒" in rows[0]["content"]
        assert rows[1]["msg_type"] == 7
        assert rows[1]["media"] == {"file_info": "FILE_INFO_1"}

        await sender._handle_command(_c2c("/截屏", message_id="passive-shot-1"))
        await control._wait_background()
        shot_rows = [row for row in sender.replies if row.get("msg_id") == "passive-shot-1"]
        assert len(shot_rows) == 1
        assert shot_rows[0]["msg_type"] == 7
        assert shot_rows[0]["msg_id"] == "passive-shot-1"
        assert shot_rows[0]["msg_seq"] == 1

        class FailingRecordExecutor(FakeMediaExecutor):
            async def record_screen(self, seconds):
                self.record_calls.append(seconds)
                raise RuntimeError("录屏失败演示")

        executor.payload = image
        fail_executor = FailingRecordExecutor(image, qq_module)
        control._action_executor = fail_executor
        await sender._handle_command(_c2c("/录屏 2", message_id="passive-fail-1"))
        await control._wait_background()
        fail_rows = [row for row in sender.replies if row.get("msg_id") == "passive-fail-1"]
        assert [row["msg_seq"] for row in fail_rows] == [1, 2]
        assert "正在录制屏幕 2 秒" in fail_rows[0]["content"]
        assert fail_rows[1]["msg_type"] == 0
        assert "录屏失败：录屏失败演示" in fail_rows[1]["content"]
        await control.stop()

    asyncio.run(scenario())


def test_build_log_payload_rejects_oversized_archive(qq_module):
    import os

    data = os.urandom(qq_module.QQ_MEDIA_FILE_MAX_BYTES + 64 * 1024)
    with pytest.raises(RuntimeError, match="5MB"):
        qq_module.AutoMasQQDataProvider._build_log_payload(data, "app.log")


def test_log_media_send_failure_reports_detail(qq_module):
    async def scenario():
        sender = FakeSender()
        huge = qq_module.QQMediaPayload(
            kind="file",
            data=b"x" * (qq_module.QQ_MEDIA_FILE_MAX_BYTES + 1),
            filename="app.log",
            summary="超大日志",
        )

        class HugeLogProvider:
            async def reply_for(self, key, argument=""):
                return huge

        control = _control(qq_module, sender, provider=HugeLogProvider())
        await sender._handle_command(_c2c("/日志", message_id="huge-log-1"))
        await control._wait_background()
        assert sender.replies[-1]["content"].startswith("发送媒体失败：")
        assert "5MB" in sender.replies[-1]["content"]
        assert "RuntimeError" not in sender.replies[-1]["content"]
        await control.stop()

    asyncio.run(scenario())


def test_log_query_failure_reports_detail(qq_module):
    async def scenario():
        sender = FakeSender()

        class BrokenLogProvider:
            async def reply_for(self, key, argument=""):
                raise RuntimeError(
                    "日志「app-2026-12-29.log」压缩后仍超过 QQ 直传限制（5MB）"
                )

        control = _control(qq_module, sender, provider=BrokenLogProvider())
        await sender._handle_command(_c2c("/日志", message_id="broken-log-1"))
        await control._wait_background()
        content = sender.replies[-1]["content"]
        assert content.startswith("查询失败：")
        assert "5MB" in content
        assert "RuntimeError" not in content
        await control.stop()

    asyncio.run(scenario())


def test_stop_task_timeout_shields_manager_stop(qq_module, monkeypatch):
    async def scenario():
        started = asyncio.Event()
        cancelled = []

        class HangingTaskManager:
            creating_count = 0
            idle = False
            task_info = {
                "id-a": SimpleNamespace(
                    info=SimpleNamespace(name="日常任务", status="running")
                )
            }

            async def stop(self, task_id):
                started.set()
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    cancelled.append(task_id)
                    raise

        manager = HangingTaskManager()
        monkeypatch.setattr(qq_module, "STOP_TASK_TIMEOUT_SECONDS", 0.02)
        executor = qq_module.AutoMasQQActionExecutor(task_manager=manager)
        result = await executor.execute("stop_task", "日常任务")
        assert "已提交停止任务「日常任务」请求" in result
        assert started.is_set()
        await asyncio.sleep(0)
        assert cancelled == []

    asyncio.run(scenario())


def test_long_action_runs_in_background_without_blocking_gateway(qq_module):
    async def scenario():
        sender = FakeSender()
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingExecutor(FakeActionExecutor):
            async def execute(self, key, argument="", *, sender=None):
                self.calls.append((key, argument))
                started.set()
                await release.wait()
                return f"ACTION:{key}:{argument}"

        executor = BlockingExecutor()
        caps = {"taskControl": True, "pluginManage": False, "highRisk": False}
        control = _control(
            qq_module,
            sender,
            capabilities=lambda: caps,
            action_executor=executor,
        )
        await sender._handle_command(_c2c("/重试 某脚本", message_id="bg-1"))
        await asyncio.wait_for(started.wait(), 1.0)
        assert sender.replies == []
        # 耗时动作后台执行时，宿主 QQ 网关仍可立即处理后续查询。
        await asyncio.wait_for(
            sender._handle_command(_c2c("/状态", message_id="bg-2")), 1.0
        )
        assert any(
            row.get("msg_id") == "bg-2" and row.get("content") == "REPLY:status"
            for row in sender.replies
        )
        release.set()
        await control._wait_background()
        assert any(
            row.get("msg_id") == "bg-1" and row.get("content") == "ACTION:retry_script:某脚本"
            for row in sender.replies
        )
        await control.stop()

    asyncio.run(scenario())


def test_host_disabled_channel_leaves_message_to_host(qq_module):
    async def scenario():
        sender = FakeSender()
        sender._enabled_flag = False
        control = _control(qq_module, sender)
        await sender._handle_command(_c2c("/状态", message_id="off-1"))
        assert sender.replies == []
        assert sender.uploads == []
        assert len(sender.original_calls) == 1
        assert sender.original_calls[0][0]["content"] == "/状态"
        await control.stop()

    asyncio.run(scenario())


def test_sends_use_host_send_lock(qq_module):
    async def scenario():
        class LockCheckingSender(FakeSender):
            def __init__(self):
                super().__init__()
                self._send_lock = asyncio.Lock()
                self.lock_states = []

            async def _send_message_with_token(self, **kwargs):
                self.lock_states.append(self._send_lock.locked())
                await super()._send_message_with_token(**kwargs)

        sender = LockCheckingSender()
        control = _control(qq_module, sender)
        await sender._handle_command(_c2c("/状态", message_id="lock-1"))
        assert sender.lock_states == [True]
        assert sender.replies[-1]["content"] == "REPLY:status"
        await control.stop()

    asyncio.run(scenario())
