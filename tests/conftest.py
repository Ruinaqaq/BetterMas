"""跨测试文件共享的宿主替身夹具。"""

from __future__ import annotations

import importlib
import logging
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def plugin_module(monkeypatch):
    """用最小的 auto_mas_core 替身加载真实 BetterMasPlugin（需要 pydantic/fastapi）。"""

    if sys.platform != "win32":
        pytest.skip("BetterMasPlugin 顶层绑定 Win32 DLL，仅 Windows 可加载")
    pytest.importorskip("pydantic")
    pytest.importorskip("fastapi")
    from enum import Enum

    from pydantic import BaseModel, ConfigDict

    fake = types.ModuleType("auto_mas_core")
    fake.PLUGIN_API_VERSION = "6"

    class _Model(BaseModel):
        model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    class ConfigGroup(_Model):
        pass

    class PluginConfig(_Model):
        pass

    class UiVisibility(Enum):
        DISABLE = "disable"

    def ui(**kwargs):
        return kwargs

    def plugin_route(*args, **kwargs):
        def decorator(func):
            return func

        return decorator

    class BasePlugin:
        def __init__(self, config=None, record=None):
            self.config = config
            self._record_ref = record
            self.services = None

        @property
        def plugin_name(self):
            if self._record_ref is None:
                raise RuntimeError("插件注册表项已回收")
            return self._record_ref.info.plugin_name

        def bind_services(self, services):
            self.services = services

        def bind_background_tasks(self, background_tasks):
            self.background_tasks = background_tasks

        async def pre_enable(self):
            return None

        async def on_enable(self):
            return None

    class ToolEntry(_Model):
        pass

    class ToolDecl:
        def __init__(self, tool_class):
            self.tool_class = tool_class

    class ToolPlugin(BasePlugin):
        tool_type_key = ""

        def __init__(self, config=None, record=None):
            super().__init__(config=config, record=record)
            key = self.tool_type_key
            if not isinstance(key, str) or not key or key != key.strip():
                raise ValueError("工具插件须声明非空 tool_type_key")
            decl = getattr(self, "decl", None)
            if not isinstance(decl, ToolDecl) or not isinstance(
                getattr(decl, "tool_class", None), type
            ):
                raise ValueError("工具插件须以 ToolDecl 声明 ToolEntry 配置类型")

    class ScriptAdapterPlugin(BasePlugin):
        pass

    class GameAdapterPlugin(BasePlugin):
        pass

    fake.Config = types.SimpleNamespace()
    fake.BasePlugin = BasePlugin
    fake.ConfigGroup = ConfigGroup
    fake.PluginConfig = PluginConfig
    fake.ToolEntry = ToolEntry
    fake.ToolDecl = ToolDecl
    fake.ToolPlugin = ToolPlugin
    fake.ScriptAdapterPlugin = ScriptAdapterPlugin
    fake.GameAdapterPlugin = GameAdapterPlugin
    fake.UiVisibility = UiVisibility
    fake.plugin_route = plugin_route
    fake.ui = ui
    fake.__path__ = []

    host_mod = types.ModuleType("auto_mas_core.host")
    host_mod.__path__ = []
    utils_mod = types.ModuleType("auto_mas_core.host.utils")

    class ProcessRunner:
        pass

    utils_mod.ProcessRunner = ProcessRunner
    utils_mod.get_logger = lambda name: logging.getLogger(name)
    utils_mod.is_remote_request = lambda: False
    utils_mod.process_platform = lambda: "windows"
    host_mod.utils = utils_mod
    exec_mod = types.ModuleType("auto_mas_core.execution_session")
    exec_mod.is_worker = lambda: False
    fake.host = host_mod
    fake.execution_session = exec_mod

    monkeypatch.setitem(sys.modules, "auto_mas_core.host", host_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.host.utils", utils_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core.execution_session", exec_mod)
    monkeypatch.setitem(sys.modules, "auto_mas_core", fake)
    # 与 Windows CI 一致：测试环境不安装 opencv-python 时，插件也必须能正常导入。
    monkeypatch.setitem(sys.modules, "cv2", None)
    monkeypatch.syspath_prepend(str(ROOT / "src"))
    existing = {
        name: module
        for name, module in sys.modules.items()
        if name == "bettermas" or name.startswith("bettermas.")
    }
    for name in list(existing):
        sys.modules.pop(name, None)
    try:
        yield importlib.import_module("bettermas.plugin")
    finally:
        for name in list(sys.modules):
            if name == "bettermas" or name.startswith("bettermas."):
                sys.modules.pop(name, None)
        sys.modules.update(existing)
