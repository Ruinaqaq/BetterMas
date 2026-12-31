"""无障碍回归：BetterMas 前端动效适配系统「减少动态效果」偏好。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_DIR = ROOT / "src" / "bettermas" / "ui"
REDUCED_MOTION_MEDIA = "@media (prefers-reduced-motion: reduce)"
REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)"


def _reduced_motion_block(css: str) -> str:
    assert REDUCED_MOTION_MEDIA in css
    return css[css.index(REDUCED_MOTION_MEDIA) :]


def test_stylesheets_degrade_animations_and_transitions() -> None:
    for name in ("settings.css", "overview.css"):
        css = (UI_DIR / name).read_text(encoding="utf-8")
        block = _reduced_motion_block(css)
        # 规则限定在 BetterMas 自己的界面与弹层内，避免压缩宿主页面的动画。
        assert ".mas-plugin-root[data-plugin-id='bettermas']" in block
        for declaration in (
            "animation-duration: 0.01ms !important;",
            "animation-delay: 0ms !important;",
            "animation-iteration-count: 1 !important;",
            "transition-duration: 0.01ms !important;",
            "transition-delay: 0ms !important;",
            "scroll-behavior: auto !important;",
        ):
            assert declaration in block, f"{name} 缺少 {declaration}"


def test_stylesheets_stop_continuous_decorative_animations() -> None:
    settings_css = (UI_DIR / "settings.css").read_text(encoding="utf-8")
    settings_block = _reduced_motion_block(settings_css)
    for selector in (
        ".bettermas-autosave-status--saving::before",
        ".bettermas-optimistic-spinner-ring",
        ".bettermas-skel-block",
        ".bettermas-undo-snackbar-progress::after",
    ):
        assert selector in settings_block
    assert "animation: none !important;" in settings_block
    # AntD 弹层用 !important 覆盖了动画时长，减弱动效规则必须保持同等优先级。
    for selector in (
        ".bettermas-tooltip.ant-tooltip.ant-zoom-big-fast-enter",
        ".bettermas-modal .ant-modal.ant-zoom-enter",
        ".ant-modal-root:has(.bettermas-modal) .ant-modal-mask.ant-fade-enter",
        "body:has(.mas-plugin-root[data-plugin-id='bettermas']) .ant-select-dropdown[class*='-enter']",
        "body:has(.mas-plugin-root[data-plugin-id='bettermas']) .ant-popover.ant-popconfirm.bettermas-popconfirm.ant-zoom-big-fast-enter",
    ):
        assert selector in settings_block

    overview_css = (UI_DIR / "overview.css").read_text(encoding="utf-8")
    overview_block = _reduced_motion_block(overview_css)
    assert ".bmt-skel-block" in overview_block
    assert "animation: none !important;" in overview_block
    assert ".bmt-kb-overlay-inner.is-lifted" in overview_block


def test_scripts_skip_motion_when_reduced_motion_preferred() -> None:
    settings_js = (UI_DIR / "settings.js").read_text(encoding="utf-8")
    assert f"window.matchMedia('{REDUCED_MOTION_QUERY}')" in settings_js
    assert "function prefersReducedMotion()" in settings_js
    # 平滑滚轮、滚动显现、展开/收起高度动画与聚焦高亮均按偏好跳过。
    assert "if (prefersReducedMotion()) return () => {}" in settings_js
    assert "const reduceMotion = prefersReducedMotion()" in settings_js
    assert "if (reduceMotion) return" in settings_js
    assert settings_js.count("if (prefersReducedMotion()) return") >= 3

    overview_js = (UI_DIR / "overview.js").read_text(encoding="utf-8")
    assert f"win.matchMedia('{REDUCED_MOTION_QUERY}')" in overview_js
    assert "function prefersReducedMotion()" in overview_js
    assert "!prefersReducedMotion()" in overview_js
    assert "const reduceMotion = prefersReducedMotion()" in overview_js
    assert "const duration = reduceMotion ? 0 : 230" in overview_js
