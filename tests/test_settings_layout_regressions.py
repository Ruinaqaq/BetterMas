"""设置页布局回归：自动登录输入框高度与规则列表删除时的滚动条闪烁。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_JS = ROOT / "src" / "bettermas" / "ui" / "settings.js"
SETTINGS_CSS = ROOT / "src" / "bettermas" / "ui" / "settings.css"


def test_autologin_panel_uses_compact_float_height():
    js = SETTINGS_JS.read_text(encoding="utf-8")
    css = SETTINGS_CSS.read_text(encoding="utf-8")
    assert "'bettermas-form-panel bettermas-autologin-panel'" in js
    panel_block = css.split(".bettermas-autologin-panel {", 1)[1].split("}", 1)[0]
    assert "--bm-float-height: 40px;" in panel_block
    # 内层 input 应随浮标容器高度伸缩，不能继续写死 46px 把 40px 包装器撑高。
    assert "height: 46px;" not in css
    assert "min-height: 46px;" not in css


def test_resolution_rule_list_does_not_flash_horizontal_scrollbar():
    css = SETTINGS_CSS.read_text(encoding="utf-8")
    list_block = css.split(".bettermas-rule-list {", 1)[1].split("}", 1)[0]
    assert "overflow-x: clip;" in list_block
    assert "overflow-y: visible;" in list_block
    empty_block = css.split(".bettermas-rule-list--empty {", 1)[1].split("}", 1)[0]
    assert "overflow-x: hidden;" in empty_block
    # 窄屏保留横向滚动能力，但空列表（删除最后一条时）仍不能闪出滚动条。
    assert ".bettermas-rule-list.bettermas-rule-list--empty {" in css
    narrow_block = css.split("@media (max-width: 720px)", 1)[1]
    assert "overflow-x: auto;" in narrow_block
    assert "overflow-y: hidden;" in narrow_block
