"""i18n 属性测试：把「热重载后中文界面出现英文 / 裸 key」这一类复发缺陷固化为不变量。

历史缺陷（已复发多次）：BetterMas 新增或修改词条、部署并热重载后，AUTO-MAS 宿主持有的
插件词表快照仍是旧版本（或只读到了部分刚复制完的语言文件）。宿主前端按
「zh-CN → en-US」回退链取词：新词条在 zh-CN 查不到时显示 en-US 的英文，两边都没有时
直接露出裸 key。

这里固化两条不变量，每条都由 Hypothesis 生成用例：

1. 词表完整性：界面引用的每个词条，在每种语言**自己的**词表里都有真实译文，永远不需要
   回退到 en-US；zh-CN 译文必须是中文（只允许纯数字 / 单位 / 占位符的语言中立文本），
   不能是把英文原样抄进来。
2. 快照自愈：不管宿主此前持有的是哪一份旧快照或「撕裂快照」（部分语言已更新、部分还是
   旧的），插件在 ``on_enable`` 里调用的 ``refresh_host_i18n()`` 都会推动宿主用完整的
   词表重建快照并广播 ``i18n.updated``，让中文界面重新取到中文。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import types
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "bettermas"
I18N_DIR = SRC / "i18n"
UI_FILES = ("settings.js", "overview.js")
NAMESPACE = "plugins.bettermas.config."
BASE_LOCALES = ("zh-CN", "en-US", "ja-JP")

# 与宿主前端 i18n 的 LOCALE_FALLBACKS 对齐：简中缺词回退英文，繁中先回简中再回英文。
HOST_FALLBACK_CHAINS: dict[str, tuple[str, ...]] = {
    "zh-CN": ("zh-CN", "en-US"),
    "zh-TW": ("zh-TW", "zh-CN", "en-US"),
    "en-US": ("en-US",),
    "ja-JP": ("ja-JP", "en-US"),
    "de-DE": ("de-DE", "en-US"),
    "sv-SE": ("sv-SE", "en-US"),
}

# 中文界面里合法保留原文的语言中立词条：只有数字、单位、格式占位符，不含英文单词。
ZH_NEUTRAL_TEXTS = frozenset(
    {
        "{resolution} · {fps} fps",
        "{fps} fps",
        "480p (SD)",
        "720p (HD)",
        "1080p (FHD)",
        "1440p (2K)",
    }
)

# 界面代码里的词条字面量：t('…')、props.translate('…')、labelKey: '…'、inlineHelp('…') 等；
# 带 ${...} 的动态模板不会被匹配（整表中文属性覆盖全部目录词条，包括动态键）。
_KEY_LITERAL = re.compile(r"""(['"`])((?:settings|tools|panel)\.[A-Za-z0-9_.]+)\1""")
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _load_catalogs() -> dict[str, dict[str, str]]:
    return {
        name: json.loads((I18N_DIR / f"{name}.json").read_text(encoding="utf-8"))
        for name in BASE_LOCALES
    }


def _referenced_ui_keys() -> tuple[str, ...]:
    keys: set[str] = set()
    for filename in UI_FILES:
        source = (SRC / "ui" / filename).read_text(encoding="utf-8")
        keys.update(match.group(2) for match in _KEY_LITERAL.finditer(source))
    return tuple(sorted(keys))


CATALOGS = _load_catalogs()
UI_KEYS = _referenced_ui_keys()
ALL_KEYS = tuple(sorted(set().union(*(CATALOGS[locale] for locale in BASE_LOCALES))))


def _resolve_like_host(
    catalogs: dict[str, dict[str, str]], locale: str, key: str
) -> tuple[str | None, str | None]:
    """复刻宿主面板 resolve()：按 [locale, ...回退语言] 取第一个存在的词条。"""
    full_key = NAMESPACE + key
    for candidate in HOST_FALLBACK_CHAINS[locale]:
        value = catalogs.get(candidate, {}).get(full_key)
        if isinstance(value, str) and value:
            return value, candidate
    return None, None


def _is_native_zh(text: str) -> bool:
    return text in ZH_NEUTRAL_TEXTS or bool(_CJK.search(text))


# ==================== 词表完整性属性 ====================


@given(key=st.sampled_from(UI_KEYS), locale=st.sampled_from(BASE_LOCALES))
@settings(max_examples=200, deadline=None)
def test_property_ui_keys_resolve_from_own_locale_without_english_fallback(
    key: str, locale: str
) -> None:
    """界面引用的词条必须在自身语言里命中，不能依赖回退到英文或露出裸 key。"""
    value, hit = _resolve_like_host(CATALOGS, locale, key)
    assert hit == locale, f"{locale} 缺词 {key}：宿主会回退到 {hit}，界面显示英文 / 裸 key"
    assert isinstance(value, str) and value.strip()
    assert value not in {key, NAMESPACE + key}
    if locale == "zh-CN":
        assert _is_native_zh(value), f"zh-CN 的 {key} 不是中文：{value!r}"


@given(key=st.sampled_from(ALL_KEYS))
@settings(max_examples=200, deadline=None)
def test_property_zh_catalog_entry_is_chinese_not_english_copy(key: str) -> None:
    """zh-CN 词表每条都必须存在且是中文，不能照抄 en-US 文案（否则回退链会显示英文）。"""
    zh = CATALOGS["zh-CN"].get(key)
    assert isinstance(zh, str) and zh.strip(), f"zh-CN 缺少词条：{key}"
    if zh in ZH_NEUTRAL_TEXTS:
        return
    assert _CJK.search(zh), f"zh-CN 词条像英文而不是中文：{key} = {zh!r}"
    assert zh != CATALOGS["en-US"].get(key)


@given(key=st.sampled_from(ALL_KEYS))
@settings(max_examples=100, deadline=None)
def test_property_every_base_locale_owns_the_same_complete_key_set(key: str) -> None:
    """三种基础语言的键集必须一致且非空，避免任何语言靠别人的词表兜底。"""
    for locale in BASE_LOCALES:
        value = CATALOGS[locale].get(key)
        assert isinstance(value, str) and value.strip(), f"{locale} 缺少词条：{key}"


def test_every_ui_key_and_catalog_entry_has_native_translation() -> None:
    """确定性穷举：Property 的采样不会漏掉任何一个词条，这里兜底全量核对。"""
    assert len(UI_KEYS) >= 400, "界面词条提取失效，扫描不到引用的翻译键"
    missing: list[str] = []
    fallback: list[str] = []
    for locale in BASE_LOCALES:
        catalog = CATALOGS[locale]
        for key in UI_KEYS:
            value = catalog.get(NAMESPACE + key)
            if not isinstance(value, str) or not value.strip():
                missing.append(f"{locale}:{key}")
                continue
            _, hit = _resolve_like_host(CATALOGS, locale, key)
            if hit != locale:
                fallback.append(f"{locale}:{key}->{hit}")
    assert not missing, f"界面引用但词表缺失：{missing[:20]}"
    assert not fallback, f"需要回退到其他语言才能显示：{fallback[:20]}"

    english_zh: list[str] = []
    for key, zh in CATALOGS["zh-CN"].items():
        if not isinstance(zh, str) or not zh.strip():
            english_zh.append(key)
        elif zh not in ZH_NEUTRAL_TEXTS and (
            not _CJK.search(zh) or zh == CATALOGS["en-US"].get(key)
        ):
            english_zh.append(key)
    assert not english_zh, f"zh-CN 出现英文 / 空译文：{english_zh[:20]}"


def test_torn_snapshot_reproduces_english_fallback_without_refresh() -> None:
    """缺陷复现：只更新了 en-US 的撕裂快照下，zh-CN 界面会显示英文。"""
    torn = {"zh-CN": {}, "en-US": dict(CATALOGS["en-US"]), "ja-JP": {}}
    value, hit = _resolve_like_host(torn, "zh-CN", "settings.signflow.captchaAuto")
    assert hit == "en-US"
    assert value == CATALOGS["en-US"][NAMESPACE + "settings.signflow.captchaAuto"]
    assert value is not None and not _CJK.search(value)


# ==================== 快照自愈属性 ====================


def _load_host_i18n_module() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(
        "bettermas_host_i18n_probe", SRC / "host_i18n.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakePluginResources:
    """按宿主 PluginResourceManager 的懒重算语义模拟：只有被请求时才读盘重建并广播。"""

    def __init__(self, disk: dict[str, dict[str, str]], stale: dict[str, dict[str, str]]):
        self.disk = disk
        self.snapshot = stale
        self.revision = 0
        self.broadcasts: list[str] = []

    async def get_locales(self) -> tuple[list[str], str]:
        if self.snapshot != self.disk:
            self.snapshot = {locale: dict(catalog) for locale, catalog in self.disk.items()}
            self.revision += 1
            self.broadcasts.append(f"i18n.updated:r{self.revision}")
        return list(self.snapshot), f"r{self.revision}"


_HOST_MODULES = ("app", "app.core", "app.core.i18n")


def _install_fake_host(resources: Any) -> dict[str, types.ModuleType | None]:
    """临时把 app.core.i18n 指向假宿主，返回还原用的原模块表。"""
    saved = {name: sys.modules.get(name) for name in _HOST_MODULES}
    app_mod = types.ModuleType("app")
    app_mod.__path__ = []  # type: ignore[attr-defined]
    core_mod = types.ModuleType("app.core")
    core_mod.__path__ = []  # type: ignore[attr-defined]
    i18n_mod = types.ModuleType("app.core.i18n")
    i18n_mod.PluginResources = resources  # type: ignore[attr-defined]
    core_mod.i18n = i18n_mod  # type: ignore[attr-defined]
    app_mod.core = core_mod  # type: ignore[attr-defined]
    sys.modules["app"] = app_mod
    sys.modules["app.core"] = core_mod
    sys.modules["app.core.i18n"] = i18n_mod
    return saved


def _restore_host_modules(saved: dict[str, types.ModuleType | None]) -> None:
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


@given(
    fresh_locales=st.sets(st.sampled_from(BASE_LOCALES)),
    key=st.sampled_from(UI_KEYS),
    locale=st.sampled_from(BASE_LOCALES),
)
@settings(max_examples=60, deadline=None)
def test_property_refresh_heals_any_stale_or_torn_snapshot(
    fresh_locales: set[str],
    key: str,
    locale: str,
) -> None:
    """任意的旧快照 / 撕裂快照：on_enable 调用的 refresh_host_i18n() 之后都能取到本地语言。"""
    host_i18n = _load_host_i18n_module()
    stale = {
        name: (CATALOGS[name] if name in fresh_locales else {})
        for name in BASE_LOCALES
    }
    resources = _FakePluginResources(CATALOGS, stale)
    saved = _install_fake_host(resources)
    try:
        assert asyncio.run(host_i18n.refresh_host_i18n()) is True
    finally:
        _restore_host_modules(saved)

    assert resources.snapshot == CATALOGS, "宿主快照未被重算成最新词表"
    if stale != CATALOGS:
        assert resources.broadcasts, "快照修订号变化后应广播 i18n.updated 让前端整批重载"
    value, hit = _resolve_like_host(resources.snapshot, locale, key)
    assert hit == locale and isinstance(value, str) and value
    if locale == "zh-CN":
        assert _is_native_zh(value), f"自愈后 zh-CN 仍取到英文：{key} = {value!r}"


@given(kind=st.sampled_from(("missing", "sync", "async", "sync_raise", "async_raise", "none")))
@settings(max_examples=24, deadline=None)
def test_property_refresh_host_i18n_never_raises_for_any_host_shape(kind: str) -> None:
    """宿主模块缺失、同步 / 异步实现、抛异常或没有方法时，都只安静返回 False。"""
    host_i18n = _load_host_i18n_module()
    called: list[str] = []

    if kind == "missing":
        saved = _install_fake_host(object())
        sys.modules["app.core.i18n"] = None  # 让 import 直接失败
        try:
            assert asyncio.run(host_i18n.refresh_host_i18n()) is False
        finally:
            _restore_host_modules(saved)
        return

    class Resources:
        pass

    resources = Resources()
    if kind == "sync":
        resources.get_locales = lambda: (called.append("sync"), (["zh-CN"], "r"))[1]
    elif kind == "async":

        async def _get_locales() -> tuple[list[str], str]:
            called.append("async")
            return ["zh-CN"], "r"

        resources.get_locales = _get_locales
    elif kind == "sync_raise":

        def _raise() -> None:
            raise RuntimeError("boom")

        resources.get_locales = _raise
    elif kind == "async_raise":

        async def _raise_async() -> None:
            raise RuntimeError("boom")

        resources.get_locales = _raise_async

    saved = _install_fake_host(resources)
    try:
        result = asyncio.run(host_i18n.refresh_host_i18n())
    finally:
        _restore_host_modules(saved)
    if kind == "none":
        assert result is False
    elif kind in {"sync", "async"}:
        assert result is True and called == [kind]
    else:
        assert result is False


def test_plugin_on_enable_calls_refresh_host_i18n() -> None:
    """插件启用 / 热重载入口必须在 on_enable 里推动宿主刷新词表快照。"""
    source = (SRC / "plugin.py").read_text(encoding="utf-8")
    start = source.index("    async def on_enable(self) -> None:")
    end = source.index("    async def on_disable(self) -> None:", start)
    assert "await refresh_host_i18n()" in source[start:end]
