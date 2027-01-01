from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:  # pragma: no cover
    import winreg as _winreg
except ImportError:  # pragma: no cover
    _winreg = None  # type: ignore[assignment]

MODE_WINDOWED = "windowed"
MODE_FULLSCREEN = "fullscreen"
MODE_BORDERLESS = "borderless"

MODE_LABELS = {
    MODE_WINDOWED: "窗口",
    MODE_FULLSCREEN: "全屏",
    MODE_BORDERLESS: "无边框窗口",
}

_FULLSCREEN_TOKENS = {"全屏", "fullscreen", "full", "fs"}
_BORDERLESS_TOKENS = {"无边框", "无边框窗口", "borderless", "borderlesswindow"}
_WINDOWED_TOKENS = {"窗口", "窗口化", "windowed", "window"}

_SIZE_RE = re.compile(r"^(\d{2,5})\s*[xX×*]\s*(\d{2,5})$")
_SELECTOR_RE = re.compile(r"\s*(?:->|=>|→)\s*")
_MIN_SIDE = 320
_MAX_SIDE = 16384

@dataclass(frozen=True)
class ResolutionRule:

    key: str
    width: int
    height: int
    mode: str = MODE_WINDOWED
    process_key: str = ""
    raw: str = ""

    @property
    def mode_label(self) -> str:
        return MODE_LABELS.get(self.mode, self.mode)

    def label(self) -> str:
        return f"{self.width}×{self.height} {self.mode_label}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "process": self.process_key,
            "width": self.width,
            "height": self.height,
            "mode": self.mode,
            "modeLabel": self.mode_label,
            "label": self.label(),
        }

def parse_resolution_rules(text: str) -> tuple[list[ResolutionRule], list[str]]:

    rules: list[ResolutionRule] = []
    errors: list[str] = []
    seen_keys: set[str] = set()
    for lineno, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = re.split(r"[=＝]", line, maxsplit=1)
        if len(parts) != 2:
            errors.append(f"第 {lineno} 行缺少「=」：{line}")
            continue
        left = parts[0].strip().strip('"').strip("'")
        value = parts[1].strip()
        if not left:
            errors.append(f"第 {lineno} 行缺少脚本名：{line}")
            continue
        split = _SELECTOR_RE.search(left)
        if split:
            key = left[: split.start()].strip().strip('"').strip("'")
            process_key = left[split.end() :].strip().strip('"').strip("'")
            if not process_key:
                errors.append(f"第 {lineno} 行「->」后面缺少游戏进程：{line}")
                continue
        else:
            key, process_key = left, ""
        if not key and not process_key:
            errors.append(f"第 {lineno} 行缺少脚本名：{line}")
            continue
        key = key or "*"
        value = re.sub(r"(\d)\s*[xX×*]\s*(\d)", r"\1x\2", value, count=1)
        tokens = value.split()
        if not tokens:
            errors.append(f"第 {lineno} 行缺少分辨率：{line}")
            continue
        m = _SIZE_RE.match(tokens[0])
        if not m:
            errors.append(f"第 {lineno} 行分辨率格式应为「宽x高」：{tokens[0]}")
            continue
        width, height = int(m.group(1)), int(m.group(2))
        if not (_MIN_SIDE <= width <= _MAX_SIDE and _MIN_SIDE <= height <= _MAX_SIDE):
            errors.append(
                f"第 {lineno} 行分辨率超出范围（{_MIN_SIDE}–{_MAX_SIDE}）：{width}×{height}"
            )
            continue
        mode = MODE_WINDOWED
        bad_token = ""
        for token in tokens[1:]:
            low = token.strip().lower()
            if low in _FULLSCREEN_TOKENS:
                mode = MODE_FULLSCREEN
            elif low in _BORDERLESS_TOKENS:
                mode = MODE_BORDERLESS
            elif low in _WINDOWED_TOKENS:
                mode = MODE_WINDOWED
            else:
                bad_token = token
                break
        if bad_token:
            errors.append(
                f"第 {lineno} 行无法识别的模式「{bad_token}」（可用：全屏 / 无边框 / 窗口）"
            )
            continue
        folded = f"{key.casefold()}|{process_key.casefold()}"
        if folded in seen_keys:
            errors.append(f"第 {lineno} 行脚本与游戏进程重复，仅采用先出现的一条：{left}")
            continue
        seen_keys.add(folded)
        rules.append(
            ResolutionRule(
                key=key,
                width=width,
                height=height,
                mode=mode,
                process_key=process_key,
                raw=line,
            )
        )
    return rules, errors

def _key_variants(text: str) -> set[str]:
    t = str(text or "").strip().strip('"').strip("'")
    if not t:
        return set()
    out = {t.casefold()}
    normalized = t.replace("\\", "/").rstrip("/")
    name = normalized.rsplit("/", 1)[-1]
    out.add(name.casefold())
    if name.lower().endswith(".exe"):
        out.add(name[:-4].casefold())
    return out

_EMULATOR_PROCESS_PATTERNS: tuple[
    tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...
] = (
    (
        ("mumu", "mumumanager", "mumuplayer", "nemuplayer", "netease", "网易"),
        (),
        ("MuMuPlayer.exe", "MuMuPlayer-12.0.exe", "NemuPlayer.exe"),
    ),
    (
        ("ldplayer", "ldconsole", "dnplayer", "leidian", "雷电"),
        (),
        ("dnplayer.exe", "LDPlayer9.exe"),
    ),
    (
        ("bluestacks", "bluestacks_nxt", "hd-multiinstancemanager", "hd-player", "蓝叠"),
        (),
        ("BlueStacks_nxt.exe", "HD-Player.exe"),
    ),
    (("noxconsole", "noxplayer", "夜神"), ("nox",), ("Nox.exe",)),
    (("memuconsole", "memuplayer", "逍遥"), ("memu",), ("MEmu.exe",)),
)

def _looks_like_path_or_exe(text: str) -> bool:

    low = text.strip().lower()
    return "\\" in low or "/" in low or ":" in low or ".exe" in low

def _short_identifier_matches(token: str, text: str) -> bool:

    pattern = rf"(?<![A-Za-z0-9])(?i:{re.escape(token)})(?![a-z0-9])"
    return re.search(pattern, text) is not None

def emulator_process_candidates(*hints: Any) -> list[str]:

    texts: list[str] = []
    for hint in hints:
        if hint is None:
            continue
        if isinstance(hint, (list, tuple, set, frozenset)):
            for item in hint:
                if item:
                    text = str(item).strip()
                    if text:
                        texts.append(text)
        else:
            text = str(hint).strip()
            if text:
                texts.append(text)
    if not texts:
        return []
    blob = " ".join(texts).casefold()
    identifier_texts = [text for text in texts if not _looks_like_path_or_exe(text)]
    found: list[str] = []
    seen: set[str] = set()
    for tokens, short_tokens, names in _EMULATOR_PROCESS_PATTERNS:
        matched = any(token in blob for token in tokens) or any(
            _short_identifier_matches(short, text)
            for short in short_tokens
            for text in identifier_texts
        )
        if not matched:
            continue
        for name in names:
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                found.append(name)
    return found

def match_script_rule(
    rules: Iterable[ResolutionRule],
    *,
    script_name: str = "",
    script_exe: str = "",
    game_process: str = "",
    game_processes: Iterable[str] = (),
) -> ResolutionRule | None:

    script_variants = _key_variants(script_name) | _key_variants(script_exe)
    game_variants = _key_variants(game_process)
    for candidate in game_processes:
        game_variants |= _key_variants(candidate)
    ordered = list(rules)

    def _is_wildcard(rule: ResolutionRule) -> bool:
        return rule.key == "*"

    for rule in ordered:
        if _is_wildcard(rule) or not rule.process_key:
            continue
        if not (_key_variants(rule.key) & script_variants):
            continue
        if _key_variants(rule.process_key) & game_variants:
            return rule

    for rule in ordered:
        if _is_wildcard(rule) or rule.process_key:
            continue
        if _key_variants(rule.key) & script_variants:
            return rule

    for rule in ordered:
        if rule.key in ("*",) or not (_key_variants(rule.key) & game_variants):
            continue
        if not rule.process_key or (_key_variants(rule.process_key) & game_variants):
            return rule

    for rule in ordered:
        if not _is_wildcard(rule) or not rule.process_key:
            continue
        if _key_variants(rule.process_key) & game_variants:
            return rule

    for rule in ordered:
        if _is_wildcard(rule) and not rule.process_key:
            return rule

    return None

def match_rule(
    rules: Iterable[ResolutionRule],
    *,
    script_name: str = "",
    exe_path: str = "",
    process_name: str = "",
) -> ResolutionRule | None:

    game = process_name or exe_path
    return match_script_rule(
        rules,
        script_name=script_name,
        script_exe="",
        game_process=game,
    )

def rule_target_process(rule: ResolutionRule, *, game_process: str = "", game_path: str = "") -> str:

    if rule.process_key:
        return rule.process_key
    if game_process:
        return game_process
    if game_path:
        return str(game_path).replace("\\", "/").rsplit("/", 1)[-1]
    return ""

_RES_VALUE_FLAGS = ("-screen-width", "-screen-height", "-screen-fullscreen", "-window-mode")
_RES_SWITCH_FLAGS = ("-popupwindow",)

RESOLUTION_FLAGS = (*_RES_VALUE_FLAGS, *_RES_SWITCH_FLAGS)

def unity_launch_args(rule: ResolutionRule, existing_args: Iterable[str]) -> list[str]:

    tokens = [str(item) for item in existing_args if str(item).strip() != ""]
    kept: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        low = token.strip().lower()
        base = low.split("=", 1)[0]
        if base in _RES_VALUE_FLAGS:
            if "=" not in low and index + 1 < len(tokens):
                nxt = tokens[index + 1]
                if not nxt.strip().startswith("-"):
                    index += 2
                    continue
            index += 1
            continue
        if low in _RES_SWITCH_FLAGS:
            index += 1
            continue
        kept.append(token)
        index += 1
    extra = [
        "-screen-width",
        str(rule.width),
        "-screen-height",
        str(rule.height),
        "-screen-fullscreen",
        "1" if rule.mode == MODE_FULLSCREEN else "0",
    ]
    if rule.mode == MODE_BORDERLESS:
        extra.append("-popupwindow")
    return kept + extra

UNITY_APP_INFO_NAME = "app.info"

_WIDTH_VALUE = "Screenmanager Resolution Width_h182942802"
_HEIGHT_VALUE = "Screenmanager Resolution Height_h2627697771"
_USE_NATIVE_VALUE = "Screenmanager Resolution Use Native_h1405027254"
_FULLSCREEN_MODE_VALUE = "Screenmanager Fullscreen mode_h3630240806"
_LEGACY_IS_FULLSCREEN_VALUE = "Screenmanager Is Fullscreen mode_h3981298716"
_WINDOW_WIDTH_VALUE = "Screenmanager Resolution Window Width_h2524650974"
_WINDOW_HEIGHT_VALUE = "Screenmanager Resolution Window Height_h1684712807"

UNITY_MANAGED_VALUES: tuple[str, ...] = (
    _WIDTH_VALUE,
    _HEIGHT_VALUE,
    _WINDOW_WIDTH_VALUE,
    _WINDOW_HEIGHT_VALUE,
    _USE_NATIVE_VALUE,
    _FULLSCREEN_MODE_VALUE,
    _LEGACY_IS_FULLSCREEN_VALUE,
)

def resolve_unity_registry_path(exe_path: str | os.PathLike[str]) -> str | None:

    exe = Path(exe_path)
    info_path = exe.parent / f"{exe.stem}_Data" / UNITY_APP_INFO_NAME
    try:
        raw = info_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    lines = [line.strip() for line in raw.splitlines()]
    if len(lines) < 2 or not lines[0] or not lines[1]:
        return None
    company, product = lines[0], lines[1]
    if "\\" in company or "\\" in product:
        return None
    return rf"Software\{company}\{product}"

def journal_key(exe_path: str | os.PathLike[str]) -> str:

    text = os.path.normcase(os.path.normpath(str(exe_path)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

def _encode_value(value: Any, value_type: int | None) -> dict[str, Any]:
    if isinstance(value, bytes):
        return {
            "exists": True,
            "type": value_type,
            "b64": True,
            "value": base64.b64encode(value).decode("ascii"),
        }
    return {"exists": True, "type": value_type, "value": value}

def _decode_value(item: dict[str, Any]) -> Any:
    if item.get("b64"):
        return base64.b64decode(str(item.get("value") or ""))
    return item.get("value")

def _read_key_values(registry: Any, path: str) -> dict[str, dict[str, Any]] | None:

    out: dict[str, dict[str, Any]] = {}
    try:
        with registry.OpenKey(
            registry.HKEY_CURRENT_USER,
            path,
            0,
            registry.KEY_QUERY_VALUE | registry.KEY_SET_VALUE,
        ) as key:
            for name in UNITY_MANAGED_VALUES:
                try:
                    value, value_type = registry.QueryValueEx(key, name)
                    out[name] = _encode_value(value, int(value_type))
                except FileNotFoundError:
                    out[name] = {"exists": False}
    except FileNotFoundError:
        return None
    except OSError:
        return None
    return out

def _resolution_of(values: dict[str, dict[str, Any]] | None) -> str | None:
    if not isinstance(values, dict):
        return None
    width = values.get(_WIDTH_VALUE) or {}
    height = values.get(_HEIGHT_VALUE) or {}
    if not width.get("exists") or not height.get("exists"):
        return None
    try:
        w, h = int(width.get("value")), int(height.get("value"))
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return f"{w}×{h}"

def capture_unity_snapshot(
    exe_path: str | os.PathLike[str],
    *,
    registry_module: Any | None = None,
    now: str | None = None,
) -> dict[str, Any] | None:

    registry = registry_module if registry_module is not None else _winreg
    if registry is None:
        return None
    exe = str(exe_path)
    path = resolve_unity_registry_path(exe)
    if path is None:
        return None
    values = _read_key_values(registry, path)
    if values is None:
        return None
    snapshot: dict[str, Any] = {
        "exe": exe,
        "registryPath": path,
        "values": values,
        "resolution": _resolution_of(values),
        "capturedAt": now or _iso_now(),
    }
    try:
        transaction = host_display_transaction(exe, registry_path=path)
    except Exception:  # noqa: BLE001
        transaction = None
    if transaction is not None:
        merged = merge_host_baseline(snapshot, transaction)
        if isinstance(merged, dict):
            return merged
    return snapshot

def describe_snapshot(snapshot: dict[str, Any] | None) -> str:
    if not isinstance(snapshot, dict):
        return "—"
    return str(snapshot.get("resolution") or "未记录分辨率")

_HYPERGRYPH_GAME_KEY = r"Software\Hypergryph\Endfield"

def _same_path(left: Any, right: Any) -> bool:

    if not left or not right:
        return False
    try:
        left_text = os.path.realpath(str(left))
        right_text = os.path.realpath(str(right))
    except OSError:
        left_text = str(left)
        right_text = str(right)
    return os.path.normcase(os.path.normpath(left_text)) == os.path.normcase(
        os.path.normpath(right_text)
    )

def _hypergryph_display_transaction(
    exe_path: str | os.PathLike[str],
    *,
    env: Any = None,
) -> dict[str, Any] | None:

    source = env if env is not None else os.environ
    local = source.get("LOCALAPPDATA")
    if not local:
        return None
    record = Path(local) / "AUTO-MAS" / "hypergryph_launcher" / "display.json"
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not _same_path(data.get("path"), exe_path):
        return None
    changes = data.get("changes")
    if not isinstance(changes, list) or not changes:
        return None
    values: dict[str, dict[str, Any]] = {}
    for row in changes:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        key, name, old_value = row[0], row[1], row[2]
        if key != _HYPERGRYPH_GAME_KEY or name not in UNITY_MANAGED_VALUES:
            continue
        values[name] = (
            {"exists": False}
            if old_value is None
            else {"exists": True, "type": 4, "value": old_value}
        )
    if not values:
        return None
    return {
        "kind": "hypergryph",
        "path": str(record),
        "registryPath": _HYPERGRYPH_GAME_KEY,
        "values": values,
    }

def _maafw_display_transaction(
    registry_path: str | None,
    *,
    cwd: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:

    if not registry_path:
        return None
    base = Path(cwd) if cwd is not None else Path.cwd()
    digest = hashlib.sha256(registry_path.casefold().encode("utf-8")).hexdigest()[:16]
    path = base / "data" / "maafw_resolution_journal" / f"{digest}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("registryPath") != registry_path:
        return None
    raw_values = data.get("values")
    if not isinstance(raw_values, dict):
        return None
    values: dict[str, dict[str, Any]] = {}
    for name in UNITY_MANAGED_VALUES:
        item = raw_values.get(name)
        if not isinstance(item, dict):
            continue
        if not item.get("exists"):
            values[name] = {"exists": False}
            continue
        raw_type = item.get("type")
        value_type = int(raw_type) if raw_type is not None else 4
        if "bytes" in item:
            values[name] = {
                "exists": True,
                "type": value_type,
                "b64": True,
                "value": str(item.get("bytes") or ""),
            }
        else:
            values[name] = {
                "exists": True,
                "type": value_type,
                "value": item.get("value"),
            }
    if not values:
        return None
    return {
        "kind": "maafw",
        "path": str(path),
        "registryPath": registry_path,
        "values": values,
    }

def host_display_transaction(
    exe_path: str | os.PathLike[str],
    *,
    registry_path: str | None = None,
    env: Any = None,
    cwd: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:

    try:
        transaction = _hypergryph_display_transaction(exe_path, env=env)
    except Exception:  # noqa: BLE001
        transaction = None
    if transaction is not None:
        return transaction
    resolved = registry_path if registry_path is not None else resolve_unity_registry_path(exe_path)
    try:
        return _maafw_display_transaction(resolved, cwd=cwd)
    except Exception:  # noqa: BLE001
        return None

def merge_host_baseline(
    snapshot: dict[str, Any] | None,
    transaction: dict[str, Any] | None,
) -> dict[str, Any] | None:

    if not isinstance(snapshot, dict) or not isinstance(transaction, dict):
        return snapshot
    host_values = transaction.get("values")
    if not isinstance(host_values, dict) or not host_values:
        return snapshot
    merged = dict(snapshot)
    values = dict(snapshot.get("values") or {})
    for name, item in host_values.items():
        if name in UNITY_MANAGED_VALUES and isinstance(item, dict):
            values[name] = item
    merged["values"] = values
    merged["resolution"] = _resolution_of(values)
    merged["baselineSource"] = str(transaction.get("kind") or "")
    if not merged.get("registryPath") and transaction.get("registryPath"):
        merged["registryPath"] = transaction.get("registryPath")
    return merged

def restore_unity_snapshot(
    snapshot: dict[str, Any],
    *,
    registry_module: Any | None = None,
    skip_names: Iterable[str] = (),
) -> dict[str, Any]:

    registry = registry_module if registry_module is not None else _winreg
    if registry is None:
        return {"ok": False, "changed": False, "message": "当前系统不支持 Windows 注册表"}
    path = str(snapshot.get("registryPath") or "")
    values = snapshot.get("values")
    if not path or not isinstance(values, dict):
        return {"ok": False, "changed": False, "message": "快照内容不完整"}
    try:
        transaction = host_display_transaction(
            str(snapshot.get("exe") or ""), registry_path=path
        )
    except Exception:  # noqa: BLE001
        transaction = None
    if transaction is not None:
        merged = merge_host_baseline(snapshot, transaction)
        if isinstance(merged, dict) and isinstance(merged.get("values"), dict):
            snapshot = merged
            values = merged["values"]
    skipped = {str(name) for name in skip_names}
    try:
        with registry.OpenKey(
            registry.HKEY_CURRENT_USER,
            path,
            0,
            registry.KEY_QUERY_VALUE | registry.KEY_SET_VALUE,
        ) as key:
            current: dict[str, dict[str, Any]] = {}
            for name in UNITY_MANAGED_VALUES:
                try:
                    value, value_type = registry.QueryValueEx(key, name)
                    current[name] = _encode_value(value, int(value_type))
                except FileNotFoundError:
                    current[name] = {"exists": False}
            desired = {
                name: values.get(name, {"exists": False}) for name in UNITY_MANAGED_VALUES
            }
            pending_names = [
                name
                for name in UNITY_MANAGED_VALUES
                if name not in skipped and current[name] != desired[name]
            ]
            if not pending_names:
                return {
                    "ok": True,
                    "changed": False,
                    "message": "分辨率未发生变化，无需恢复",
                    "resolution": describe_snapshot(snapshot),
                }
            errors: list[str] = []
            for name in pending_names:
                target = desired[name]
                try:
                    if target.get("exists"):
                        registry.SetValueEx(
                            key,
                            name,
                            0,
                            int(target.get("type") or registry.REG_DWORD),
                            _decode_value(target),
                        )
                    else:
                        try:
                            registry.DeleteValue(key, name)
                        except FileNotFoundError:
                            pass
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{name}：{exc}")
            if errors:
                return {
                    "ok": False,
                    "changed": True,
                    "message": "写回注册表失败（" + "；".join(errors[:3]) + "）",
                }
            label = describe_snapshot(snapshot)
            message = (
                f"已恢复运行前分辨率 {label}"
                if label != "未记录分辨率"
                else "已按快照恢复运行前分辨率注册表值"
            )
            return {"ok": True, "changed": True, "message": message, "resolution": label}
    except FileNotFoundError:
        return {
            "ok": False,
            "changed": False,
            "message": f"未找到注册表键 HKCU\\{path}，无法恢复运行前分辨率",
        }
    except OSError as exc:
        return {"ok": False, "changed": False, "message": f"打开注册表失败：{exc}"}

def _iso_now() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")

def snapshot_digest(snapshot: dict[str, Any] | None) -> str:

    if not isinstance(snapshot, dict):
        return ""
    try:
        text = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]

__all__ = [
    "MODE_BORDERLESS",
    "MODE_FULLSCREEN",
    "MODE_WINDOWED",
    "RESOLUTION_FLAGS",
    "ResolutionRule",
    "UNITY_MANAGED_VALUES",
    "capture_unity_snapshot",
    "describe_snapshot",
    "host_display_transaction",
    "journal_key",
    "merge_host_baseline",
    "match_rule",
    "match_script_rule",
    "parse_resolution_rules",
    "resolve_unity_registry_path",
    "restore_unity_snapshot",
    "rule_target_process",
    "snapshot_digest",
    "unity_launch_args",
]
