"""材料图标多游戏适配器回归测试（纯解析逻辑，不联网）。"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "bettermas"


@pytest.fixture(scope="module")
def item_icons():
    package_name = "_bettermas_item_icons_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = [str(SRC_DIR)]
    sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(
        f"{package_name}.item_icons", SRC_DIR / "item_icons.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


def test_wiki_slug_covers_all_supported_games(item_icons):
    assert item_icons._wiki_slug("whimbox 无限暖暖") == "wxnn"
    assert item_icons._wiki_slug("oknte 异环") == "yh"
    assert item_icons._wiki_slug("okap 蓝色星原：旅谣") == "ap"
    assert item_icons._wiki_slug("mss 星塔旅人") == "stellasora"
    assert item_icons._wiki_slug("maaend 明日方舟：终末地") == "zmd"
    assert item_icons._wiki_slug("m7a 崩坏：星穹铁道") == "sr"
    assert item_icons._wiki_slug("baah 蔚蓝档案") == "ba"
    assert item_icons._wiki_slug("okww 鸣潮") == "wutheringwaves"


def test_bwiki_thumbnail_is_restored_to_original(item_icons):
    thumb = (
        "https://patchwiki.biligame.com/images/wxnn/thumb/a/bc/abcdef.png/"
        "85px-%E9%81%93%E5%85%B7.png"
    )
    assert (
        item_icons._bwiki_original_image_url(thumb)
        == "https://patchwiki.biligame.com/images/wxnn/a/bc/abcdef.png"
    )
    plain = "https://patchwiki.biligame.com/images/wxnn/a/bc/abcdef.png"
    assert item_icons._bwiki_original_image_url(plain) == plain


def test_parse_wxnn_list_items(item_icons):
    html = (
        '<img src="//patchwiki.biligame.com/images/wxnn/thumb/1/2/star.png/85px-x.png" '
        'alt="道具星光微尘.png"/>'
        '<img src="//patchwiki.biligame.com/images/wxnn/thumb/3/4/bg.png/85px-x.png" '
        'alt="背景.png"/>'
    )
    items = item_icons._parse_bwiki_list_items(html, "wxnn")
    assert items == {
        "星光微尘": "https://patchwiki.biligame.com/images/wxnn/1/2/star.png"
    }


def test_parse_ap_list_items(item_icons):
    html = (
        '<div class="card"><img src="//patchwiki.biligame.com/images/ap/thumb/5/6/ap.png/'
        '85px-a.png" alt="Tex icon item 1.png"/>'
        '<span class="common_item-name">尤尼</span></div>'
    )
    items = item_icons._parse_bwiki_list_items(html, "ap")
    assert items == {"尤尼": "https://patchwiki.biligame.com/images/ap/5/6/ap.png"}


def test_parse_stellasora_list_items_skips_background_icons(item_icons):
    html = (
        '<img src="//patchwiki.biligame.com/images/stellasora/1/2/bg.png" alt="道具 icon bg"/>'
        '<img src="//patchwiki.biligame.com/images/stellasora/thumb/3/4/coin.png/'
        '85px-c.png" alt="辉光币"/>'
    )
    items = item_icons._parse_bwiki_list_items(html, "stellasora")
    assert items == {
        "辉光币": "https://patchwiki.biligame.com/images/stellasora/3/4/coin.png"
    }


def test_parse_mysqil_items(item_icons):
    html = (
        '<div class="item-card" data-name="未解数符" data-tag="材料">'
        '<img src="/images/items/abc.webp" alt="未解数符"></div>'
    )
    items = item_icons._parse_mysqil_items(html)
    assert items == {"未解数符": "https://wiki.mysqil.com/images/items/abc.webp"}


def test_parse_starrail_items(item_icons):
    payload = (
        '{"1":{"name":"星琼","icon":"icon/item/900001.png"},'
        '"2":{"name":"信用点","icon":"icon/item/2.png"},'
        '"3":{"name":"","icon":"icon/item/3.png"}}'
    )
    items = item_icons._parse_starrail_items(payload)
    assert set(items) == {"星琼", "信用点"}
    assert items["星琼"].endswith("/icon/item/900001.png")


def test_parse_fz_items_extracts_nested_names_and_icon_urls(item_icons):
    payload = (
        '{"revision":{"contentJson":{"content":[{"type":"wikiIndexTable","attrs":{'
        '"rows":[{"name":"信用","iconUrl":"https://assets.fz.wiki/a/credit.png"},'
        '{"name":"武陵精锻助剂","iconUrl":"https://assets.fz.wiki/a/aid.png"},'
        '{"name":{"zh":"行动资历"},"iconUrl":"https://assets.fz.wiki/a/exp.png"},'
        '{"name":"无图","iconUrl":""}]}}]}}}'
    )
    items = item_icons._parse_fz_items(payload)
    assert items == {
        "信用": "https://assets.fz.wiki/a/credit.png",
        "武陵精锻助剂": "https://assets.fz.wiki/a/aid.png",
        "行动资历": "https://assets.fz.wiki/a/exp.png",
    }
    assert item_icons._parse_fz_items("not json") == {}


def test_zmd_extra_icons_cover_reward_only_items(item_icons):
    assert set(item_icons._ZMD_FZ_EXTRA_ICONS) == {"行动资历", "通行证经验"}
    for url in item_icons._ZMD_FZ_EXTRA_ICONS.values():
        assert url.startswith("https://assets.fz.wiki/")


def test_parse_schale_currency_adds_credit_alias(item_icons):
    payload = (
        '[{"Name":"信用积分","Icon":"currency_icon_gold"},'
        '{"Name":"青辉石","Icon":"currency_icon_gem"},'
        '{"Name":"","Icon":"currency_icon_none"}]'
    )
    items = item_icons._parse_schale_currency(payload)
    assert items["信用点"] == items["信用积分"]
    assert items["信用点"].endswith("/images/item/icon/currency_icon_gold.webp")
    assert items["青辉石"].endswith("/images/item/icon/currency_icon_gem.webp")


def test_wiki_slug_short_aliases_require_token_boundaries(item_icons):
    assert item_icons._wiki_slug("snap") == ""
    assert item_icons._wiki_slug("analysis") == ""
    assert item_icons._wiki_slug("database") == ""
    assert item_icons._wiki_slug("myh") == ""
    assert item_icons._wiki_slug("ap") == "ap"
    assert item_icons._wiki_slug("yh") == "yh"
    assert item_icons._wiki_slug("okap 蓝色星原") == "ap"
    assert item_icons._wiki_slug("oknte 异环") == "yh"


@pytest.mark.parametrize("slug", ["sr", "ba", "zmd"])
def test_opaque_legacy_wiki_cache_is_rejected(item_icons, tmp_path, slug):
    from PIL import Image

    path = item_icons._wiki_icon_path(tmp_path, "测试材料", slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (200, 40, 40)).save(path, format="PNG")
    assert item_icons._valid_icon_for_wiki(path, slug) is False
    assert item_icons._valid_icon_for_wiki(path, "wutheringwaves") is True
    assert item_icons.icon_path(tmp_path, "测试材料", wiki=slug) is None


def test_opaque_legacy_wiki_cache_triggers_transparent_refetch(
    item_icons, tmp_path, monkeypatch
):
    from PIL import Image

    slug = "sr"
    name = "星琼"
    raw = item_icons._wiki_icon_path(tmp_path, name, slug)
    raw.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (200, 40, 40)).save(raw, format="PNG")

    calls = []

    def fake_fetch(target, requested_name, requested_slug, **kwargs):
        calls.append((requested_name, requested_slug))
        rgba = Image.new("RGBA", (48, 64), (0, 0, 0, 0))
        for x in range(24):
            for y in range(64):
                rgba.putpixel((x, y), (80, 160, 255, 255))
        target.parent.mkdir(parents=True, exist_ok=True)
        rgba.save(target, format="PNG")
        return "ok"

    monkeypatch.setattr(item_icons, "_fetch_wiki_icon", fake_fetch)
    resolved = item_icons.ensure_icon(tmp_path, name, wiki=slug)
    assert resolved == raw
    assert calls == [(name, slug)]
    assert item_icons._image_transparency_ok(raw) is True