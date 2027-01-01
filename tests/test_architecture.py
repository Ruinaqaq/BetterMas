"""架构守卫：依赖分层与无环约束。"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "bettermas"

LAYERS: dict[str, int] = {
    "bettermas.winapi": 0,
    "bettermas.resolution": 0,
    "bettermas.host_env": 0,
    "bettermas.host_i18n": 0,
    "bettermas.log_snapshot": 0,
    "bettermas.notify_image_html": 0,
    "bettermas.service_compat": 0,
    "bettermas.apply_helper": 0,
    "bettermas.qq_text_image": 0,
    "bettermas.activity_notify_image": 0,
    "bettermas.recorder": 0,
    "bettermas.item_icons": 0,
    "bettermas.signflow.state": 0,
    "bettermas.signflow.credentials": 0,
    "bettermas.signflow.providers._common": 0,
    "bettermas.signflow.notify_preview": 0,
    "bettermas.catalog": 1,
    "bettermas.signflow.accounts": 1,
    "bettermas.signflow.refresh_state": 1,
    "bettermas.signflow.store": 1,
    "bettermas.signflow.providers.base": 1,
    "bettermas.log_summary": 2,
    "bettermas.log_summary_image": 2,
    "bettermas.activity_calendar": 2,
    "bettermas.signflow.cleanup": 2,
    "bettermas.signflow.migrate": 2,
    "bettermas.signflow.notify": 2,
    "bettermas.signflow.engine": 2,
    "bettermas.signflow.providers._cloud_game": 2,
    "bettermas.signflow.providers.cloud_genshin": 2,
    "bettermas.signflow.providers.cloud_starrail": 2,
    "bettermas.signflow.providers.kuro": 2,
    "bettermas.signflow.providers.miyoushe": 2,
    "bettermas.signflow.providers.skland": 2,
    "bettermas.signflow.providers.taygedo": 2,
    "bettermas.signflow.providers": 2,
    "bettermas.signflow.qr": 2,
    "bettermas.signflow.sms": 2,
    "bettermas.signflow.token_tools": 2,
    "bettermas.signflow.captcha": 2,
    "bettermas.signflow.captcha.consts": 2,
    "bettermas.signflow.captcha.errors": 2,
    "bettermas.signflow.captcha.utils": 2,
    "bettermas.signflow.captcha.image": 2,
    "bettermas.signflow.captcha.geetest3": 2,
    "bettermas.signflow.captcha.geetest4": 2,
    "bettermas.signflow.captcha.solver": 2,
    "bettermas.signflow.captcha.icon": 2,
    "bettermas.signflow.captcha.icon._common": 2,
    "bettermas.signflow.captcha.icon._config": 2,
    "bettermas.signflow.captcha.icon.models": 2,
    "bettermas.signflow.captcha.icon.direction": 2,
    "bettermas.signflow.captcha.icon.similarity": 2,
    "bettermas.signflow.captcha.icon.solver": 2,
    "bettermas.signflow.arknights": 2,
    "bettermas.signflow.service": 2,
    "bettermas.signflow": 2,
    "bettermas.qq_control": 2,
    "bettermas.recorder_control": 2,
    "bettermas.runtime": 3,
    "bettermas.plugin": 4,
    "bettermas": 4,
}


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _collect_imports() -> tuple[set[str], dict[str, set[str]]]:
    modules: dict[str, Path] = {}
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts or "vendor" in path.parts:
            continue
        modules[_module_name(path)] = path
    names = set(modules)
    edges: dict[str, set[str]] = {name: set() for name in names}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in names and alias.name != name:
                        edges[name].add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package.split(".")
                    base = base[: len(base) - node.level + 1] if node.level > 1 else base
                    if node.module:
                        target = ".".join(base + [node.module])
                    else:
                        target = ".".join(base)
                else:
                    base = []
                    target = node.module or ""
                if node.module and target in names and target not in {name, "bettermas"}:
                    edges[name].add(target)
                for alias in node.names:
                    candidate = f"{target}.{alias.name}" if node.module else ".".join(base + [alias.name])
                    if candidate in names and candidate not in {name, "bettermas"}:
                        edges[name].add(candidate)
    return names, edges


def test_every_module_has_declared_layer() -> None:
    names, _ = _collect_imports()
    assert names == set(LAYERS), (
        f"未分层模块: {sorted(names - set(LAYERS))}; 已删模块: {sorted(set(LAYERS) - names)}"
    )


def test_no_import_cycles() -> None:
    names, edges = _collect_imports()
    visiting: list[str] = []
    done: set[str] = set()

    def visit(node: str) -> None:
        if node in done:
            return
        assert node not in visiting, f"循环依赖: {' -> '.join(visiting[visiting.index(node):] + [node])}"
        visiting.append(node)
        for dep in sorted(edges[node]):
            visit(dep)
        visiting.pop()
        done.add(node)

    for name in sorted(names):
        visit(name)


def test_imports_only_point_to_same_or_lower_layer() -> None:
    _, edges = _collect_imports()
    violations = [
        f"{src} (L{LAYERS[src]}) -> {dst} (L{LAYERS[dst]})"
        for src, deps in edges.items()
        for dst in sorted(deps)
        if LAYERS[dst] > LAYERS[src]
    ]
    assert not violations, "\n".join(violations)


def test_catalog_does_not_depend_on_runtime() -> None:
    _, edges = _collect_imports()
    assert "bettermas.runtime" not in edges["bettermas.catalog"]


def test_host_env_is_a_leaf_for_host_probing() -> None:
    _, edges = _collect_imports()
    assert edges["bettermas.host_env"] <= {"bettermas.winapi"}
