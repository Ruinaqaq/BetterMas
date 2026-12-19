"""日志汇总解析器回归测试（无需启动 AUTO-MAS 宿主）。"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
import types
from datetime import datetime
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas"


@pytest.fixture(scope="module")
def log_summary():
    """以独立包名加载 log_summary，避免执行 bettermas/__init__.py 时依赖 auto_mas_core。"""
    package_name = "_bettermas_log_summary_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = [str(SRC_DIR)]
    sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(
        f"{package_name}.log_summary", SRC_DIR / "log_summary.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def _stub_item_icons(monkeypatch, log_summary):
    item_icons = importlib.import_module(f"{log_summary.__package__}.item_icons")
    monkeypatch.setattr(item_icons, "prefetch_icons", lambda *args, **kwargs: None)
    monkeypatch.setattr(item_icons, "icon_data_uri", lambda *args, **kwargs: "")


def test_bettergi_pickup_with_log_prefix_and_quotes(log_summary):
    text = "\n".join(
        [
            '[10:00:01.123] [INF] 交互或拾取："甜甜花"',
            "[10:00:02.123] [INF] 交互或拾取：「甜甜花」",
            "[10:00:03.123] [INF] 交互或拾取：甜甜花",
            "[10:00:04.123] [INF] 交互或拾取：「精英」",
            "[10:00:05.123] [INF] 交互或拾取：「流放者」",
            "说明文本里提到交互或拾取：「星螺」不应被识别",
        ]
    )
    records = log_summary._parse_bettergi(text, "2026-12-20")
    pickups = [record for record in records if record["title"] == "掉落与拾取"]
    assert len(pickups) == 1
    assert pickups[0]["date"] == "2026-12-20"
    assert pickups[0]["items"] == [{"name": "甜甜花", "qty": 3}]


def test_log_patterns_support_prefix_sentinel(log_summary):
    patterns = log_summary._log_patterns("general", Path("game.log"), "%Y%m%d******")
    prefix_pattern = patterns[0]
    assert re.fullmatch(prefix_pattern, "20261220.log")
    assert re.fullmatch(prefix_pattern, "20261220_run-01.log")
    assert not re.fullmatch(prefix_pattern, "notes.log")
    assert not re.fullmatch(prefix_pattern, "20261220_run-01.txt")
    assert not re.search(r"\\\*", prefix_pattern)

    plain = log_summary._log_patterns("general", Path("20261220.log"), "%Y%m%d")
    assert re.fullmatch(plain[0], "20261220.log")
    assert not re.fullmatch(plain[0], "20261220_extra.log")


@pytest.mark.parametrize(
    ("parser_name", "text", "expected_title", "expected_items"),
    [
        (
            "_parse_maa",
            "2026-12-20 10:00:00 掉落统计:\n龙门币 : 10 (+2)\n固源岩 : 50 (+0)\n",
            "掉落统计",
            [{"name": "龙门币", "qty": 2}],
        ),
        (
            "_parse_maaend",
            "2026-12-20 10:00:00 获得以下物品：\n"
            "[2026-12-20 10:00:00] 折金票 ×120\n"
            "[2026-12-20 10:00:01] 达成协议 ×3\n",
            "获得物品",
            [{"name": "折金票", "qty": 120}, {"name": "达成协议", "qty": 3}],
        ),
        (
            "_parse_m9a",
            "[2026-12-20 10:00:00] [提示] 掉落统计\n"
            "[2026-12-20 10:00:01] [提示] 利齿子儿 × 100\n"
            "-----\n"
            "[2026-12-20 10:00:02] [提示] 材料掉落总结\n"
            "[2026-12-20 10:00:03] [提示] 利齿子儿 × 500\n"
            "[2026-12-20 10:00:04] [提示] 微尘 × 10\n",
            "材料掉落总结",
            [{"name": "利齿子儿", "qty": 500}, {"name": "微尘", "qty": 10}],
        ),
        (
            "_parse_baah",
            '2026-12-20 10:00:00 进入游戏时OCR到的资源信息：{"credit": "1,000", "diamond": "50"}\n'
            '2026-12-20 11:00:00 退出游戏时OCR到的资源信息：{"credit": "1,200", "diamond": "60"}\n',
            "资源变化",
            [{"name": "信用点", "qty": 200}, {"name": "青辉石", "qty": 10}],
        ),
    ],
)
def test_software_parser_samples(
    log_summary, parser_name, text, expected_title, expected_items
):
    records = getattr(log_summary, parser_name)(text, "2026-12-20")
    assert len(records) == 1
    assert records[0]["title"] == expected_title
    assert records[0]["items"] == expected_items
    assert records[0]["date"] == "2026-12-20"


def test_scan_logs_keeps_same_basename_from_different_dirs(tmp_path, monkeypatch, log_summary):
    _stub_item_icons(monkeypatch, log_summary)
    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"
    run1.mkdir()
    run2.mkdir()
    log1 = run1 / "0.log"
    log2 = run2 / "0.log"
    content = '[2026-12-20 10:00:00.000] [INF] 交互或拾取：「甜甜花」\n'
    log1.write_text(content, encoding="utf-8")
    log2.write_text(content, encoding="utf-8")
    source = {
        "software": "bettergi",
        "name": "原神",
        "scriptType": "BetterGI",
        "game": "原神",
        "files": [str(log1), str(log2)],
    }
    data_dir = tmp_path / "data"

    payload = log_summary.scan_logs(data_dir, days=7, sources=[source])
    assert payload["totals"] == {"entries": 2, "materials": 1, "qty": 2}
    assert payload["materials"][0]["qty"] == 2

    store = log_summary.load_store(data_dir)
    assert len(store["entries"]) == 2
    assert {entry["file"] for entry in store["entries"].values()} == {
        log_summary._normalize_file_id(log1),
        log_summary._normalize_file_id(log2),
    }
    assert set(store["files"]) == {
        log_summary._normalize_file_id(log1),
        log_summary._normalize_file_id(log2),
    }

    # 缓存命中时重复扫描不重复计数。
    payload_cached = log_summary.scan_logs(data_dir, days=7, sources=[source])
    assert payload_cached["totals"] == payload["totals"]

    # 只清掉被截断文件自己的记录，不能误删另一个目录下的同名日志。
    log1.write_text("no pickups here\n", encoding="utf-8")
    payload_after = log_summary.scan_logs(data_dir, days=7, sources=[source])
    assert payload_after["totals"] == {"entries": 1, "materials": 1, "qty": 1}
    store_after = log_summary.load_store(data_dir)
    assert [entry["file"] for entry in store_after["entries"].values()] == [
        log_summary._normalize_file_id(log2)
    ]


def test_parser_version_upgrade_rebuilds_legacy_basename_entries(
    tmp_path, monkeypatch, log_summary
):
    _stub_item_icons(monkeypatch, log_summary)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    log_file = run_dir / "0.log"
    log_file.write_text(
        '[2026-12-20 10:00:00.000] [INF] 交互或拾取：「甜甜花」\n', encoding="utf-8"
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    today = datetime.now().strftime("%Y-%m-%d")
    legacy_entry = {
        "key": "legacy-key",
        "software": "bettergi",
        "script": "原神",
        "scriptType": "BetterGI",
        "date": today,
        "title": "掉落与拾取",
        "items": [{"name": "甜甜花", "qty": 1}],
        "notes": [],
        "file": "0.log",
        "collectedAt": f"{today}T10:00:00+08:00",
    }
    (data_dir / "log_summary.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "parserVersion": 4,
                "scannedAt": "",
                "entries": {"legacy-key": legacy_entry},
                "files": {
                    str(log_file): {
                        "mtime": 0,
                        "size": 0,
                        "keys": ["legacy-key"],
                        "scannedAt": "",
                    }
                },
                "sources": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    source = {
        "software": "bettergi",
        "name": "原神",
        "scriptType": "BetterGI",
        "game": "原神",
        "files": [str(log_file)],
    }

    payload = log_summary.scan_logs(data_dir, days=7, sources=[source])
    assert payload["totals"] == {"entries": 1, "materials": 1, "qty": 1}
    store = log_summary.load_store(data_dir)
    assert store["parserVersion"] == log_summary.PARSER_VERSION
    assert "legacy-key" not in store["entries"]
    assert len(store["entries"]) == 1
    entry = next(iter(store["entries"].values()))
    assert entry["file"] == log_summary._normalize_file_id(log_file)


def _make_script_entry(class_name: str, *, info: dict | None = None, script: dict | None = None):
    cls = type(class_name, (), {})
    entry = cls()
    if info is not None:
        entry.Info = types.SimpleNamespace(**info)
    if script is not None:
        entry.Script = types.SimpleNamespace(**script)
    return entry


def _install_fake_host(monkeypatch, tmp_path, entries):
    host_module = types.ModuleType("auto_mas_core")
    config = types.SimpleNamespace(
        data_path=str(tmp_path / "data"),
        ScriptConfig={key: value for key, value in entries.items()},
    )
    host_module.Config = config
    monkeypatch.setitem(sys.modules, "auto_mas_core", host_module)
    return config


def _write_log(path: Path, text: str = "sample log\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_software_kind_maps_host_script_types_exactly(log_summary):
    assert log_summary._software_kind("MaaFWConfig", "MaaFW 托管", r"D:\source\maafw") == "general"
    assert log_summary._software_kind("HSRConfig", "HSR 托管", "") == "m7a"
    assert log_summary._software_kind("M9AConfig", "M9A 托管", "") == "m9a"
    assert log_summary._software_kind("MSSConfig", "MSS 托管", "") == "mss"
    assert log_summary._software_kind("MaaEndConfig", "MaaEnd 托管", "") == "maaend"
    assert log_summary._software_kind("BAAHConfig", "BAAH 托管", "") == "baah"
    assert log_summary._software_kind("BetterGIConfig", "原神", "") == "bettergi"


def test_discover_sources_reads_host_config_paths(tmp_path, monkeypatch, log_summary):
    monkeypatch.setattr(log_summary, "_scan_common_install_roots", lambda: [])
    monkeypatch.setattr(log_summary, "_scan_process_roots", lambda: [])

    # MaaEnd: Info.Path -> <Path>/debug/maa.log
    maaend_root = tmp_path / "maaend"
    maaend_log = _write_log(maaend_root / "debug" / "maa.log")

    # HSR: Info.M7APath / Info.SRAPath -> <root>/userdata/logs 与旧版 <root>/logs
    hsr_m7a = tmp_path / "m7a"
    hsr_m7a_log = _write_log(hsr_m7a / "userdata" / "logs" / "2026-12-20.log")
    hsr_legacy_log = _write_log(hsr_m7a / "logs" / "2026-12-19.log")
    hsr_sra = tmp_path / "sra"
    hsr_sra_log = _write_log(hsr_sra / "logs" / "sra.log")

    # BAAH: Script.BAAHPath.parent -> <root>/DATA/LOGS/log_*.txt
    baah_root = tmp_path / "baah"
    baah_log = _write_log(baah_root / "DATA" / "LOGS" / "log_20261220.txt")

    # MaaFW / M9A / MSS: 宿主内嵌视图 <data>/mfw/<script_id 前 12 位>/debug/maafw.log
    mfw_id = "11111111-1111-1111-1111-111111111111"
    m9a_id = "22222222-2222-2222-2222-222222222222"
    mss_id = "33333333-3333-3333-3333-333333333333"
    mfw_log = _write_log(
        tmp_path / "data" / "mfw" / "111111111111" / "debug" / "maafw.log"
    )
    m9a_log = _write_log(
        tmp_path / "data" / "mfw" / "222222222222" / "debug" / "maafw.log"
    )
    mss_log = _write_log(
        tmp_path / "data" / "mfw" / "333333333333" / "debug" / "maafw.log"
    )

    _install_fake_host(
        monkeypatch,
        tmp_path,
        {
            "uid-maaend": _make_script_entry(
                "MaaEndConfig", info={"Name": "终末地 MaaEnd", "Path": str(maaend_root)}
            ),
            "uid-hsr": _make_script_entry(
                "HSRConfig",
                info={
                    "Name": "星穹 HSR",
                    "M7APath": str(hsr_m7a),
                    "SRAPath": str(hsr_sra),
                },
            ),
            "uid-baah": _make_script_entry(
                "BAAHConfig",
                info={"Name": "蔚蓝档案 BAAH"},
                script={"BAAHPath": str(baah_root / "BAAH.exe")},
            ),
            mfw_id: _make_script_entry(
                "MaaFWConfig",
                info={"Name": "MaaFW 托管", "Path": str(tmp_path / "source-mfw")},
            ),
            m9a_id: _make_script_entry(
                "M9AConfig",
                info={"Name": "M9A 托管", "Path": str(tmp_path / "source-m9a")},
            ),
            mss_id: _make_script_entry(
                "MSSConfig",
                info={"Name": "MSS 托管", "Path": str(tmp_path / "source-mss")},
            ),
        },
    )

    by_name = {source["name"]: source for source in log_summary.discover_sources(7)}

    maaend = by_name["终末地 MaaEnd"]
    assert maaend["software"] == "maaend"
    assert maaend["files"] == [str(maaend_log)]

    hsr = by_name["星穹 HSR"]
    assert hsr["software"] == "m7a"
    assert set(hsr["files"]) == {str(hsr_m7a_log), str(hsr_legacy_log), str(hsr_sra_log)}

    baah = by_name["蔚蓝档案 BAAH"]
    assert baah["software"] == "baah"
    assert baah["files"] == [str(baah_log)]
    assert any(Path(directory) == baah_root / "DATA" / "LOGS" for directory in map(Path, baah["dirs"]))

    mfw = by_name["MaaFW 托管"]
    assert mfw["software"] == "general"  # 不能把 MaaFWConfig 误判成 MAA
    assert mfw["files"] == [str(mfw_log)]

    m9a = by_name["M9A 托管"]
    assert m9a["software"] == "m9a"
    assert m9a["files"] == [str(m9a_log)]

    mss = by_name["MSS 托管"]
    assert mss["software"] == "mss"
    assert mss["files"] == [str(mss_log)]


def test_discover_sources_empty_configured_source_does_not_suppress_autodiscovery(
    tmp_path, monkeypatch, log_summary
):
    maa_root = tmp_path / "MAA"
    maa_log = _write_log(maa_root / "debug" / "maa.log")
    m9a_root = tmp_path / "M9A"
    m9a_log = _write_log(m9a_root / "debug" / "maa.log")

    monkeypatch.setattr(
        log_summary,
        "_scan_common_install_roots",
        lambda: [("maa", maa_root), ("m9a", m9a_root)],
    )
    monkeypatch.setattr(log_summary, "_scan_process_roots", lambda: [])

    # MaaFWConfig 的 Info.Path 只是导入来源，实际内嵌视图未生成；
    # 不能因此把 MAA 自动发现屏蔽掉。M9AConfig 路径为空也不能屏蔽 M9A 自动发现。
    _install_fake_host(
        monkeypatch,
        tmp_path,
        {
            "11111111-1111-1111-1111-111111111111": _make_script_entry(
                "MaaFWConfig",
                info={"Name": "MaaFW 空视图", "Path": str(tmp_path / "missing-source")},
            ),
            "22222222-2222-2222-2222-222222222222": _make_script_entry(
                "M9AConfig", info={"Name": "M9A 空路径", "Path": ""}
            ),
        },
    )

    sources = log_summary.discover_sources(7)
    discovered_maa = [
        source
        for source in sources
        if source["software"] == "maa"
        and not source["configured"]
        and source["files"] == [str(maa_log)]
    ]
    discovered_m9a = [
        source
        for source in sources
        if source["software"] == "m9a"
        and not source["configured"]
        and source["files"] == [str(m9a_log)]
    ]
    assert len(discovered_maa) == 1
    assert len(discovered_m9a) == 1


def test_discover_sources_configured_active_source_suppresses_same_kind(
    tmp_path, monkeypatch, log_summary
):
    configured_root = tmp_path / "M9A-configured"
    configured_log = _write_log(configured_root / "debug" / "maa.log")
    auto_root = tmp_path / "M9A-auto"
    _write_log(auto_root / "debug" / "maa.log")

    monkeypatch.setattr(
        log_summary, "_scan_common_install_roots", lambda: [("m9a", auto_root)]
    )
    monkeypatch.setattr(log_summary, "_scan_process_roots", lambda: [])
    _install_fake_host(
        monkeypatch,
        tmp_path,
        {
            "22222222-2222-2222-2222-222222222222": _make_script_entry(
                "M9AConfig",
                info={"Name": "M9A 已配置"},
                script={"LogPath": str(configured_log)},
            )
        },
    )

    sources = log_summary.discover_sources(7)
    assert any(source["configured"] and source["files"] == [str(configured_log)] for source in sources)
    assert not any(not source["configured"] and source["software"] == "m9a" for source in sources)