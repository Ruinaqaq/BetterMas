"""SignFlow 自动人机验证（极验 v4 / v3 / 米游社 aigis）与短信自动重试测试。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import importlib.util
import io
import json
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src" / "bettermas" / "signflow"


@pytest.fixture(scope="module")
def sf():
    package_name = "_bettermas_signflow_captcha_testpkg"
    spec = importlib.util.spec_from_file_location(
        package_name,
        SRC_DIR / "__init__.py",
        submodule_search_locations=[str(SRC_DIR)],
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)

    modules = types.SimpleNamespace()
    modules.package = package
    modules.captcha = importlib.import_module(f"{package_name}.captcha")
    modules.geetest4 = importlib.import_module(f"{package_name}.captcha.geetest4")
    modules.geetest3 = importlib.import_module(f"{package_name}.captcha.geetest3")
    modules.solver = importlib.import_module(f"{package_name}.captcha.solver")
    modules.utils = importlib.import_module(f"{package_name}.captcha.utils")
    modules.consts = importlib.import_module(f"{package_name}.captcha.consts")
    modules.icon = importlib.import_module(f"{package_name}.captcha.icon")
    modules.icon_direction = importlib.import_module(
        f"{package_name}.captcha.icon.direction"
    )
    modules.icon_similarity = importlib.import_module(
        f"{package_name}.captcha.icon.similarity"
    )
    modules.icon_common = importlib.import_module(f"{package_name}.captcha.icon._common")
    modules.icon_models = importlib.import_module(f"{package_name}.captcha.icon.models")
    modules.sms = importlib.import_module(f"{package_name}.sms")
    modules.common = importlib.import_module(f"{package_name}.providers._common")
    yield modules
    for name in [n for n in list(sys.modules) if n.startswith(package_name)]:
        sys.modules.pop(name, None)


# ==================== 工具函数 ====================


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _noise_image(width: int, height: int, seed: int = 7):
    import numpy as np

    rng = np.random.default_rng(seed)
    data = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    return Image.fromarray(data, mode="RGB")


def test_geetest_m_encrypts_track_with_aes_and_rsa(sf, monkeypatch):
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad

    monkeypatch.setattr(sf.utils, "get_guid", lambda: "abcdefgh12345678")
    track = {"setLeft": 137, "passtime": 1718, "lot_number": "lot-1", "lang": "zh"}
    w = sf.utils.geetest_m(track)
    rsa_len = (sf.consts.RSA_KEY_N.bit_length() + 7) // 8 * 2
    assert len(w) > rsa_len
    aes_hex, rsa_hex = w[:-rsa_len], w[-rsa_len:]
    assert len(rsa_hex) == rsa_len
    cipher = AES.new(key=b"abcdefgh12345678", mode=AES.MODE_CBC, iv=b"0000000000000000")
    plain = unpad(cipher.decrypt(bytes.fromhex(aes_hex)), 16, "pkcs7")
    assert json.loads(plain.decode("utf-8")) == track


def test_geetest4_slide_flow_builds_track_and_returns_proof(sf, monkeypatch):
    bg_image = _noise_image(260, 160)
    slice_image = bg_image.crop((137, 40, 197, 100))
    bg_png, slice_png = _png(bg_image), _png(slice_image)
    captured: dict[str, object] = {}

    def fake_geetest_m(track):
        captured["track"] = track
        return "W-TOKEN"

    monkeypatch.setattr(sf.geetest4, "geetest_m", fake_geetest_m)
    seen_load: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "gcaptcha4.geetest.com" and url.path == "/load":
            query = parse_qs(url.query.decode())
            seen_load.update(query)
            callback = query["callback"][0]
            payload = {
                "status": "success",
                "data": {
                    "lot_number": "lot-123",
                    "captcha_type": "slide",
                    "bg": "/v4/bg.png",
                    "slice": "/v4/slice.png",
                    "pow_detail": {"bits": 0, "hashfunc": "md5", "datetime": "20260101000000"},
                    "payload": "payload-1",
                    "process_token": "pt-1",
                    "version": "1.0.0",
                },
            }
            return httpx.Response(200, text=f"{callback}({json.dumps(payload)});")
        if url.host == "static.geetest.com" and url.path == "/v4/bg.png":
            return httpx.Response(200, content=bg_png)
        if url.host == "static.geetest.com" and url.path == "/v4/slice.png":
            return httpx.Response(200, content=slice_png)
        if url.host == "gcaptcha4.geetest.com" and url.path == "/verify":
            query = parse_qs(url.query.decode())
            captured["verify"] = query
            callback = query["callback"][0]
            payload = {
                "status": "success",
                "data": {
                    "result": "success",
                    "seccode": {
                        "captcha_id": "cid-1",
                        "lot_number": "lot-123",
                        "captcha_output": "output-1",
                        "pass_token": "pass-1",
                        "gen_time": "1735689600",
                    },
                },
            }
            return httpx.Response(200, text=f"{callback}({json.dumps(payload)});")
        return httpx.Response(404)

    proof = asyncio.run(
        sf.geetest4.solve_geetest4("cid-1", transport=httpx.MockTransport(handler))
    )
    assert proof == {
        "captcha_id": "cid-1",
        "lot_number": "lot-123",
        "captcha_output": "output-1",
        "pass_token": "pass-1",
        "gen_time": "1735689600",
    }
    assert seen_load["captcha_id"] == ["cid-1"]
    assert seen_load["client_type"] == ["web"]
    assert seen_load["pt"] == ["1"]
    assert seen_load["lang"] == ["zho"]
    track = captured["track"]
    assert track["setLeft"] == 137
    assert track["lot_number"] == "lot-123"
    assert track["passtime"] == 1718
    pow_msg = str(track["pow_msg"])
    parts = pow_msg.split("|")
    assert parts[:6] == ["1.0.0", "0", "md5", "20260101000000", "cid-1", "lot-123"]
    assert len(parts[6]) == 16 and parts[6].isalnum()
    assert track["pow_sign"] == hashlib.md5(pow_msg.encode("utf-8")).hexdigest()
    verify_query = captured["verify"]
    assert verify_query["w"] == ["W-TOKEN"]
    assert verify_query["lot_number"] == ["lot-123"]
    assert verify_query["payload"] == ["payload-1"]
    assert verify_query["process_token"] == ["pt-1"]
    assert verify_query["payload_protocol"] == ["1"]


def test_geetest4_forwards_extra_params_for_aigis(sf):
    seen: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.url.query.decode())
        seen.update(query)
        raise httpx.ConnectError("stop after capturing load params")

    with pytest.raises(sf.captcha.CaptchaError):
        asyncio.run(
            sf.geetest4.solve_geetest4(
                "cid-aigis",
                extra_params={
                    "risk_type": "slide",
                    "user_info": '{"session_id":"sess-9"}',
                    "empty": "",
                },
                transport=httpx.MockTransport(handler),
            )
        )
    assert seen["captcha_id"] == ["cid-aigis"]
    assert seen["risk_type"] == ["slide"]
    assert seen["user_info"] == ['{"session_id":"sess-9"}']
    assert "empty" not in seen


def test_geetest4_rejects_failed_verify_and_unknown_type(sf, monkeypatch):
    bg_png = _png(_noise_image(260, 160))
    slice_png = _png(_noise_image(60, 60, seed=9))
    monkeypatch.setattr(sf.geetest4, "geetest_m", lambda track: "W")

    def make_handler(captcha_type: str, verify_result: str):
        def handler(request: httpx.Request) -> httpx.Response:
            url = request.url
            callback = parse_qs(url.query.decode()).get("callback", ["cb"])[0]
            if url.path == "/load":
                data = {
                    "lot_number": "lot-1",
                    "captcha_type": captcha_type,
                    "bg": "/v4/bg.png",
                    "slice": "/v4/slice.png",
                    "pow_detail": {"bits": 0, "hashfunc": "sha256", "datetime": "2026"},
                    "payload": "p",
                    "process_token": "pt",
                    "version": "1",
                }
                return httpx.Response(200, text=f"{callback}({json.dumps({'status': 'success', 'data': data})});")
            if url.host == "static.geetest.com":
                return httpx.Response(200, content=slice_png if "slice" in url.path else bg_png)
            if url.path == "/verify":
                data = {"result": verify_result, "seccode": {"captcha_id": "cid"}}
                return httpx.Response(200, text=f"{callback}({json.dumps({'status': 'success', 'data': data})});")
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    with pytest.raises(sf.captcha.CaptchaError) as verify_error:
        asyncio.run(
            sf.geetest4.solve_geetest4("cid", transport=make_handler("slide", "fail"))
        )
    assert "未通过" in str(verify_error.value)

    with pytest.raises(sf.captcha.CaptchaError) as type_error:
        asyncio.run(
            sf.geetest4.solve_geetest4("cid", transport=make_handler("word_order", "success"))
        )
    assert "不支持自动识别" in str(type_error.value)


def _icon_load_data(**overrides):
    data = {
        "lot_number": "lot-ic",
        "captcha_type": "icon",
        "imgs": "/v4/imgs.png",
        "ques": ["/v4/icon1.png"],
        "pow_detail": {"bits": 0, "hashfunc": "md5", "datetime": "2026"},
        "payload": "p",
        "process_token": "pt",
        "version": "1",
    }
    data.update(overrides)
    return data


def _icon_transport(background, icon, *, load_overrides=None):
    state: dict[str, object] = {
        "image_requests": [],
        "requests": 0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"] += 1
        url = request.url
        callback = parse_qs(url.query.decode()).get("callback", ["cb"])[0]
        if url.host == "static.geetest.com":
            state["image_requests"].append(url.path)
            if url.path.endswith("imgs.png"):
                return httpx.Response(200, content=_png(background))
            return httpx.Response(200, content=_png(icon))
        if url.path == "/load":
            data = _icon_load_data(**(load_overrides or {}))
            return httpx.Response(
                200,
                text=f"{callback}({json.dumps({'status': 'success', 'data': data})});",
            )
        if url.path == "/verify":
            data = {
                "result": "success",
                "seccode": {
                    "captcha_id": "cid-ic",
                    "lot_number": "lot-ic",
                    "captcha_output": "o",
                    "pass_token": "p",
                    "gen_time": "1",
                },
            }
            return httpx.Response(
                200,
                text=f"{callback}({json.dumps({'status': 'success', 'data': data})});",
            )
        return httpx.Response(404)

    return handler, state


def test_geetest4_icon_uses_local_solver(sf, monkeypatch):
    background = _noise_image(300, 150)
    icon = _noise_image(40, 40, seed=3).convert("RGBA")
    captured: dict[str, object] = {}

    def fake_geetest_m(track):
        captured["track"] = track
        return "W"

    monkeypatch.setattr(sf.geetest4, "geetest_m", fake_geetest_m)
    monkeypatch.setattr(sf.geetest4, "_local_icon_ready", lambda: True)
    calls: dict[str, object] = {}

    def fake_solve(image_bytes, questions, icon_type):
        calls.update(background=image_bytes, questions=questions, icon_type=icon_type)
        return [(0.5, 0.2)]

    monkeypatch.setattr(sf.icon, "solve_icon", fake_solve)
    handler, state = _icon_transport(background, icon)
    proof = asyncio.run(
        sf.geetest4.solve_geetest4("cid-ic", transport=httpx.MockTransport(handler))
    )
    assert proof["captcha_id"] == "cid-ic"
    assert calls["background"] == _png(background)
    assert calls["questions"] == [_png(icon)]
    assert calls["icon_type"] == "direction"
    assert captured["track"]["userresponse"] == [[5000, 2000]]
    assert state["image_requests"] == ["/v4/imgs.png", "/v4/icon1.png"]


def test_geetest4_icon_falls_back_to_legacy_icons_field(sf, monkeypatch):
    background = _noise_image(300, 150)
    icon = _noise_image(40, 40, seed=3).convert("RGBA")
    captured: dict[str, object] = {}

    def fake_geetest_m(track):
        captured["track"] = track
        return "W"

    monkeypatch.setattr(sf.geetest4, "geetest_m", fake_geetest_m)
    monkeypatch.setattr(sf.geetest4, "_local_icon_ready", lambda: True)

    def fake_solve(image_bytes, questions, icon_type):
        return [(0.5, 0.2)]

    monkeypatch.setattr(sf.icon, "solve_icon", fake_solve)
    handler, state = _icon_transport(
        background,
        icon,
        load_overrides={"ques": None, "icons": ["/v4/icon1.png"]},
    )
    proof = asyncio.run(
        sf.geetest4.solve_geetest4("cid-ic", transport=httpx.MockTransport(handler))
    )
    assert proof["captcha_id"] == "cid-ic"
    assert captured["track"]["userresponse"] == [[5000, 2000]]
    assert state["image_requests"] == ["/v4/imgs.png", "/v4/icon1.png"]


def test_geetest4_icon_rejects_when_local_unavailable(sf, monkeypatch):
    background = _noise_image(300, 150)
    icon = _noise_image(40, 40, seed=3).convert("RGBA")
    monkeypatch.setattr(sf.geetest4, "_local_icon_ready", lambda: False)
    handler, state = _icon_transport(background, icon)
    with pytest.raises(sf.captcha.CaptchaError) as missing_local:
        asyncio.run(
            sf.geetest4.solve_geetest4("cid-ic", transport=httpx.MockTransport(handler))
        )
    assert "本地识别组件不可用" in str(missing_local.value)
    assert state["requests"] == 1


def test_geetest4_icon_rejects_when_local_solver_fails(sf, monkeypatch):
    background = _noise_image(300, 150)
    icon = _noise_image(40, 40, seed=3).convert("RGBA")
    monkeypatch.setattr(sf.geetest4, "_local_icon_ready", lambda: True)

    def failing_solve(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(sf.icon, "solve_icon", failing_solve)
    handler, state = _icon_transport(
        background,
        icon,
        load_overrides={
            "icons": ["/v4/icon1.png"],
            "ques": [{"icon": "x"}],
        },
    )
    with pytest.raises(sf.captcha.CaptchaError) as local_failed:
        asyncio.run(
            sf.geetest4.solve_geetest4("cid-ic", transport=httpx.MockTransport(handler))
        )
    message = str(local_failed.value)
    assert "本地" in message and "手动" in message
    assert state["requests"] == 3


def test_icon_question_paths_and_track_payload(sf):
    geetest4 = sf.geetest4
    assert geetest4._icon_question_paths(
        {
            "ques": ["captcha_v4/icon_arrows/a.png", "captcha_v4/icon_arrows/b.png"],
            "icons": ["/old/icon.png"],
        }
    ) == ["captcha_v4/icon_arrows/a.png", "captcha_v4/icon_arrows/b.png"]
    assert geetest4._icon_question_paths(
        {"ques": [{"icon": "x"}], "icons": ["/v4/icon1.png"]}
    ) == ["/v4/icon1.png"]
    assert geetest4._icon_question_paths(
        {"ques": [{"img": "captcha_v4/icon/a.png"}]}
    ) == ["captcha_v4/icon/a.png"]

    payload = geetest4._icon_track_payload(
        [(150.0, 30.0)], 300, 150, {"lot_number": "lot"}, "msg", "sig"
    )
    assert payload["userresponse"] == [[5000, 2000]]
    with pytest.raises(ValueError):
        geetest4._icon_track_payload(
            [(301.0, 1.0)], 300, 150, {"lot_number": "lot"}, "msg", "sig"
        )


def test_icon_direction_uses_md5_lookup_and_probability_assignment(sf, monkeypatch):
    import numpy as np

    bg_bytes = _png(_noise_image(200, 100))
    q1, q2, q3 = b"question-one", b"question-two", b"question-three"
    monkeypatch.setattr(
        sf.icon_direction,
        "DIR_HASHES",
        {
            hashlib.md5(q1).hexdigest(): "u",
            hashlib.md5(q2).hexdigest(): "rd",
            hashlib.md5(q3).hexdigest(): "u",
        },
    )
    names = ("u", "d", "l", "r", "lu", "ld", "ru", "rd")
    detections = [
        {"direction": "u", "bbox": [0, 0, 20, 10], "conf": 0.5},
        {"direction": "rd", "bbox": [180, 80, 200, 100], "conf": 0.4},
        {"direction": "u", "bbox": [40, 20, 60, 40], "conf": 0.6},
    ]
    probs = np.full((3, 8), 1e-3, dtype=np.float32)
    probs[0, 0] = 0.95
    probs[1, 7] = 0.8
    probs[2, 0] = 0.9
    monkeypatch.setattr(
        sf.icon_direction,
        "_detect_with_probs",
        lambda bg, max_det=4: (detections, probs, names),
    )
    points = sf.icon.solve_icon(bg_bytes, [q1, q2, q3], "direction")
    assert points[0] == pytest.approx((0.05, 0.05))
    assert points[1] == pytest.approx((0.95, 0.9))
    assert sorted(points[2]) == pytest.approx(sorted((0.25, 0.3)))

    with pytest.raises(sf.icon_common.UnsupportedQuestionError):
        sf.icon.solve_icon(bg_bytes, [b"unknown-question"], "direction")


def test_icon_similarity_matches_detected_boxes(sf, monkeypatch):
    import numpy as np

    bg_bytes = _png(_noise_image(200, 100))
    boxes = [[0, 0, 20, 20], [180, 80, 200, 100]]
    monkeypatch.setattr(sf.icon_similarity, "detect_similarity_boxes", lambda bg: boxes)
    original_match = sf.icon_similarity.match_similarity
    monkeypatch.setattr(
        sf.icon_similarity, "match_similarity", lambda ques, crops: ([1, 0], None)
    )
    points = sf.icon.solve_icon(bg_bytes, [b"q1", b"q2"], "similarity")
    assert points[0] == pytest.approx((0.95, 0.9))
    assert points[1] == pytest.approx((0.05, 0.1))

    with pytest.raises(sf.icon_common.UnsupportedQuestionError):
        original_match(
            [b"a", b"b"], [np.zeros((10, 10, 3), dtype=np.uint8)]
        )


def test_icon_models_bundled_and_real_inference_smoke(sf, tmp_path, monkeypatch):
    models_dir = SRC_DIR / "captcha" / "icon" / "models"
    expected_sizes = {
        "direction.onnx": 8353558,
        "locate.onnx": 8346683,
        "siamese.onnx": 14145040,
    }
    for name, size in expected_sizes.items():
        path = models_dir / name
        assert path.is_file() and path.stat().st_size == size

    monkeypatch.setenv("BETTERMAS_ICON_MODEL_DIR", str(tmp_path))
    assert sf.icon.icon_solver_ready() is False
    with pytest.raises(sf.icon_common.LocalIconUnavailable):
        sf.icon_models.get_model_path("direction.onnx")

    monkeypatch.delenv("BETTERMAS_ICON_MODEL_DIR", raising=False)
    if not sf.icon.icon_solver_ready():
        pytest.skip("onnxruntime / cv2 unavailable")

    import numpy as np

    blank = np.zeros((120, 240, 3), dtype=np.uint8)
    assert sf.icon_direction._yolo_session().shape == (320, 320)
    assert sf.icon_direction._detect(blank) == []
    assert sf.icon_similarity._locate_session().shape == (320, 320)
    assert sf.icon_similarity.detect_similarity_boxes(blank) == []
    assert sf.icon_similarity._siamese_session()[2] == 64
    with pytest.raises(sf.icon_common.UnsupportedQuestionError):
        sf.icon_similarity.solve_similarity(_png(_noise_image(240, 120)), [b"q"])


def test_pyproject_declares_offline_icon_dependency_and_package_data():
    import tomllib

    project = tomllib.loads((ROOT_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = project["project"]["dependencies"]
    assert any(str(dep).replace(" ", "") == "onnxruntime>=1.20" for dep in dependencies)
    package_data = project["tool"]["setuptools"]["package-data"]["bettermas"]
    assert "signflow/captcha/icon/models/*.onnx" in package_data
    assert "signflow/captcha/icon/*.md" in package_data
    assert "signflow/captcha/icon/LICENSES/*.txt" in package_data
    icon_dir = SRC_DIR / "captcha" / "icon"
    assert (icon_dir / "README.md").is_file()
    notice = (icon_dir / "NOTICE.md").read_text(encoding="utf-8")
    assert "wulu007/gt" in notice and "GeekedTest" in notice
    licenses_dir = icon_dir / "LICENSES"
    assert "MIT License" in (
        licenses_dir / "wulu-geetest-bypass-icon-MIT.txt"
    ).read_text(encoding="utf-8")
    assert "MIT License" in (
        licenses_dir / "GeekedTest-MIT.txt"
    ).read_text(encoding="utf-8")
    assert "Apache License" in (
        licenses_dir / "wulu007-gt-Apache-2.0.txt"
    ).read_text(encoding="utf-8")


# ==================== 极验 v3 ====================


_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789()"
_MASKS = (7274496, 9483264, 19220, 235)


def _gt_b64_decode(text: str) -> bytes:
    def unpick(value: int, mask: int) -> int:
        result = 0
        bit_index = 0
        for bit in range(24):
            if (mask >> bit) & 1:
                if (value >> bit_index) & 1:
                    result |= 1 << bit
                bit_index += 1
        return result

    out = bytearray()
    for offset in range(0, len(text), 4):
        group = text[offset : offset + 4]
        vals = [_ALPHA.index(char) if char != "." else 0 for char in group]
        size = 3
        if group[2] == ".":
            size = 1
        elif group[3] == ".":
            size = 2
        base = unpick(vals[0], _MASKS[0]) | unpick(vals[1], _MASKS[1])
        if size >= 2:
            base |= unpick(vals[2], _MASKS[2])
        if size >= 3:
            base |= unpick(vals[3], _MASKS[3])
        if size == 1:
            out.append((base >> 16) & 0xFF)
        elif size == 2:
            out.append((base >> 16) & 0xFF)
            out.append((base >> 8) & 0xFF)
        else:
            out.append((base >> 16) & 0xFF)
            out.append((base >> 8) & 0xFF)
            out.append(base & 0xFF)
    return bytes(out)


def test_gt_base64_roundtrip(sf):
    for raw in (b"\x00", b"\xff\xfe", b"abc", b"\x01\x02\x03\x04", bytes(range(64))):
        encoded = sf.geetest3._gt_base64(raw)
        assert len(encoded) % 4 == 0
        assert _gt_b64_decode(encoded) == raw


def test_v3_w_payload_uses_expected_fields(sf):
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad

    c_values = [12, 34, 56, 78, 90, 11, 22, 33, 44, 55]
    challenge = "abcdef1234567890challengeXY"
    w = sf.geetest3.build_v3_w(128, "gt-1", challenge, bytes(c_values), "a1b2c3d4e5f6")
    rsa_len = (sf.consts.RSA_KEY_N.bit_length() + 7) // 8 * 2
    aes_part, rsa_part = w[:-rsa_len], w[-rsa_len:]
    assert len(rsa_part) == rsa_len and all(ch in "0123456789abcdef" for ch in rsa_part)
    cipher_text = _gt_b64_decode(aes_part)
    assert len(cipher_text) % 16 == 0
    plain = unpad(
        AES.new(b"1234567890123456", AES.MODE_CBC, b"0000000000000000").decrypt(cipher_text),
        16,
        "pkcs7",
    )
    payload = json.loads(plain.decode("utf-8"))
    assert payload["lang"] == "zh-cn"
    assert 1500 <= payload["passtime"] < 2000
    assert payload["userresponse"]
    assert payload["aa"]
    assert payload["rp"] == hashlib.md5(
        f"gt-1{challenge[:-2]}{payload['passtime']}".encode("utf-8")
    ).hexdigest()
    assert payload["ep"]["v"] == "9.1.8-bfget5"


def _restored_images(sf):
    import numpy as np

    rng = np.random.default_rng(11)
    full = rng.integers(90, 220, (160, 260, 3), dtype=np.uint8)
    background = full.copy()
    hole_left = 150
    background[60:104, hole_left : hole_left + 40] = 8
    full_image = Image.fromarray(full, "RGB")
    bg_image = Image.fromarray(background, "RGB")

    # 反转 _restore 的置换：把 260×160 的图打乱成 312×160
    # 注意 _restore 内部用 cv2.imdecode 得到 BGR，这里用原始 RGB 字节数组做同样置换
    restored = np.asarray(bg_image)
    restored_full = np.asarray(full_image)
    scramble = np.zeros((160, 312, 3), dtype=np.uint8)
    scramble_full = np.zeros((160, 312, 3), dtype=np.uint8)
    ut = sf.geetest3._UT
    for index in range(52):
        target_x = index % 26 * 10
        target_y = 80 if index > 25 else 0
        block = restored[target_y : target_y + 80, target_x : target_x + 10]
        block_full = restored_full[target_y : target_y + 80, target_x : target_x + 10]
        source_x = ut[index] % 26 * 12 + 1
        source_y = 80 if ut[index] > 25 else 0
        scramble[source_y : source_y + 80, source_x : source_x + 10] = block
        scramble_full[source_y : source_y + 80, source_x : source_x + 10] = block_full

    rgba = np.zeros((52, 60, 4), dtype=np.uint8)
    rgba[:, 1:51, :3] = 180
    rgba[:, 1:51, 3] = 255
    slice_image = Image.fromarray(rgba, "RGBA")
    return (
        _png(Image.fromarray(scramble, "RGB")),
        _png(Image.fromarray(scramble_full, "RGB")),
        _png(slice_image),
        hole_left,
    )


def test_v3_restore_and_gap_detection(sf):
    import cv2
    import numpy as np

    bg_png, full_png, slice_png, hole_left = _restored_images(sf)
    bg = cv2.imdecode(np.frombuffer(bg_png, np.uint8), cv2.IMREAD_COLOR)
    restored = sf.geetest3._restore(bg)
    assert restored.shape == (160, 260, 3)
    # 还原后缺口块落在 [60:104, 150:190]，颜色为 8
    assert restored[60:104, hole_left : hole_left + 40].max() == 8
    assert restored[0, 0].max() > 8
    distance = sf.geetest3.calculate_slide_distance(bg_png, full_png, slice_png)
    assert distance == hole_left - 1
    # 切片首列透明，所以拼图块起点是 1
    assert sf.geetest3._slice_left(slice_png) == 1


def test_geetest3_full_flow(sf, monkeypatch):
    bg_png, full_png, slice_png, _hole_left = _restored_images(sf)
    captured: dict[str, str] = {}
    c_values = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        query = parse_qs(url.query.decode())
        callback = query.get("callback", ["cb"])[0]
        if url.host == "api.geetest.com" and url.path == "/get.php":
            data = {"c": c_values, "s": "a1b2c3d4e5f6"}
            return httpx.Response(200, text=f"{callback}({json.dumps({'status': 'success', 'data': data})});")
        if url.host == "api.geevisit.com" and url.path == "/ajax.php":
            if "w" in query:
                captured["verify_w"] = query["w"][0]
                captured["verify_challenge"] = query["challenge"][0]
                return httpx.Response(
                    200, json={"success": 1, "validate": "val-abc", "message": "success"}
                )
            return httpx.Response(
                200, json={"status": "success", "data": {"result": "slide"}}
            )
        if url.host == "api.geevisit.com" and url.path == "/get.php":
            assert query.get("is_next") == ["true"]
            data = {
                "challenge": "newchallenge99",
                "c": [99, 98, 97, 96, 95, 94, 93, 92, 91, 90],
                "s": "ffeeddccbbaa",
                "bg": "/captcha/bg.png",
                "fullbg": "/captcha/fullbg.png",
                "slice": "/captcha/slice.png",
                "static_servers": ["static.geetest.com"],
            }
            return httpx.Response(200, text=f"{callback}({json.dumps(data)});")
        if url.host == "static.geetest.com":
            mapping = {
                "/captcha/bg.png": bg_png,
                "/captcha/fullbg.png": full_png,
                "/captcha/slice.png": slice_png,
            }
            return httpx.Response(200, content=mapping[url.path])
        return httpx.Response(404)

    monkeypatch.setattr(sf.geetest3, "build_v3_w", lambda *a, **k: "V3-W")
    result = asyncio.run(
        sf.geetest3.solve_geetest3("gt-1", "old-challenge", transport=httpx.MockTransport(handler))
    )
    assert result == {
        "geetest_challenge": "newchallenge99",
        "geetest_validate": "val-abc",
        "geetest_seccode": "val-abc|jordan",
    }
    assert captured == {"verify_w": "V3-W", "verify_challenge": "newchallenge99"}

    def failing_handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        query = parse_qs(url.query.decode())
        callback = query.get("callback", ["cb"])[0]
        if url.path == "/ajax.php" and "w" in query:
            return httpx.Response(200, json={"success": 0, "message": "forbidden"})
        return handler(request)

    with pytest.raises(sf.captcha.CaptchaError) as forbidden:
        asyncio.run(
            sf.geetest3.solve_geetest3(
                "gt-1", "old-challenge", transport=httpx.MockTransport(failing_handler)
            )
        )
    assert "风控" in str(forbidden.value)


# ==================== solver 分派 ====================


def test_solver_dispatches_kuro_geetest4_and_aigis(sf, monkeypatch):
    captured_kwargs: list[dict] = []
    proof = {
        "captcha_id": "cid-9",
        "lot_number": "lot-9",
        "captcha_output": "out-9",
        "pass_token": "pass-9",
        "gen_time": "77",
    }

    async def fake_solve4(captcha_id, **kwargs):
        captured_kwargs.append({"captcha_id": captcha_id, **kwargs})
        return dict(proof)

    monkeypatch.setattr(sf.solver, "solve_geetest4", fake_solve4)

    kuro = asyncio.run(
        sf.captcha.solve_challenge({"mode": "geetest4", "gt": "cid-9"})
    )
    assert kuro == {
        "lot_number": "lot-9",
        "captcha_output": "out-9",
        "pass_token": "pass-9",
        "gen_time": "77",
        "captcha_id": "cid-9",
    }

    aigis = asyncio.run(
        sf.captcha.solve_challenge(
            {"mode": "aigis", "gt": "cid-9", "sessionId": "sess-1", "riskType": "slide"}
        )
    )
    assert captured_kwargs[-1]["extra_params"] == {
        "risk_type": "slide",
        "user_info": '{"session_id":"sess-1"}',
    }
    header = aigis["aigis"]
    session_part, b64_part = header.split(";", 1)
    assert session_part == "sess-1"
    ticket = json.loads(base64.b64decode(b64_part).decode("utf-8"))
    assert ticket == {
        "lot_number": "lot-9",
        "captcha_output": "out-9",
        "pass_token": "pass-9",
        "gen_time": "77",
        "captcha_id": "cid-9",
        "userInfo": {"session_id": "sess-1"},
    }

    with pytest.raises(sf.captcha.CaptchaError):
        asyncio.run(sf.captcha.solve_challenge({"mode": "unknown", "gt": "x"}))


def test_solver_dispatches_geetest3_and_aigis_ticket(sf, monkeypatch):
    solved = {
        "geetest_challenge": "newc",
        "geetest_validate": "val",
        "geetest_seccode": "val|jordan",
    }

    async def fake_solve3(gt, challenge, **kwargs):
        assert gt == "gt-3" and challenge == "ch-3"
        return dict(solved)

    monkeypatch.setattr(sf.solver, "solve_geetest3", fake_solve3)

    skland = asyncio.run(
        sf.captcha.solve_challenge({"mode": "geetest3", "gt": "gt-3", "challenge": "ch-3"})
    )
    assert skland == solved

    aigis = asyncio.run(
        sf.captcha.solve_challenge(
            {
                "mode": "geetest3",
                "gt": "gt-3",
                "challenge": "ch-3",
                "sessionId": "sess-2",
            }
        )
    )
    session_part, b64_part = aigis["aigis"].split(";", 1)
    assert session_part == "sess-2"
    assert json.loads(base64.b64decode(b64_part).decode("utf-8")) == solved


# ==================== 短信登录自动重试 ====================


class _FakeSmsProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[object] = []

    async def send_login_sms(self, *args):
        if len(args) == 3:
            verification = args[2]
        elif len(args) == 4:
            verification = args[1]
        else:
            verification = None
        self.calls.append(verification)
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def login_with_sms(self, *args, **kwargs):  # pragma: no cover - 本测试用不到
        return "token"


def _sms_manager(sf, monkeypatch, provider, solver):
    monkeypatch.setattr(sf.sms, "get_provider", lambda platform: provider)
    return sf.sms.SmsLoginManager(captcha_solver=solver)


def test_sms_auto_solver_retries_with_verification(sf, monkeypatch):
    challenge = {"mode": "geetest3", "gt": "gt", "challenge": "ch"}
    provider = _FakeSmsProvider(
        [sf.common.SmsCaptchaRequired("请完成安全验证", challenge), {"message": "验证码已发送"}]
    )
    solved = {"geetest_challenge": "new", "geetest_validate": "v", "geetest_seccode": "v|jordan"}
    seen_challenges: list[dict] = []

    async def solver(item):
        seen_challenges.append(item)
        return solved

    manager = _sms_manager(sf, monkeypatch, provider, solver)
    started = manager.start("skland", "13800138000")
    result = asyncio.run(manager.send(started["loginId"], None))
    assert seen_challenges == [challenge]
    assert provider.calls == [None, solved]
    assert result["sent"] is True and result["needCaptcha"] is False
    assert result["autoCaptcha"]["attempted"] is True
    assert result["autoCaptcha"]["solved"] is True


def test_sms_auto_solver_disabled_falls_back_to_manual(sf, monkeypatch):
    challenge = {"mode": "geetest3", "gt": "gt", "challenge": "ch"}
    provider = _FakeSmsProvider([sf.common.SmsCaptchaRequired("请完成安全验证", challenge)])

    async def solver(item):
        return None

    manager = _sms_manager(sf, monkeypatch, provider, solver)
    started = manager.start("skland", "13800138000")
    result = asyncio.run(manager.send(started["loginId"], None))
    assert provider.calls == [None]
    assert result["sent"] is False and result["needCaptcha"] is True
    assert result["captcha"] == challenge
    assert result["autoCaptcha"] == {
        "attempted": True,
        "solved": False,
        "message": "自动人机验证未开启或需人工完成验证",
    }


def test_sms_no_solver_keeps_original_message(sf, monkeypatch):
    challenge = {"mode": "geetest3", "gt": "gt", "challenge": "ch"}
    provider = _FakeSmsProvider([sf.common.SmsCaptchaRequired("请完成极验安全验证", challenge)])
    manager = sf.sms.SmsLoginManager()
    monkeypatch.setattr(sf.sms, "get_provider", lambda platform: provider)
    started = manager.start("skland", "13800138000")
    result = asyncio.run(manager.send(started["loginId"], None))
    assert result["needCaptcha"] is True
    assert result["message"] == "请完成极验安全验证"
    assert result["autoCaptcha"]["attempted"] is False

    kuro_challenge = {"mode": "geetest4", "gt": "cid"}
    kuro_provider = _FakeSmsProvider([sf.common.SmsCaptchaRequired("请完成极验安全验证", kuro_challenge)])
    kuro_manager = sf.sms.SmsLoginManager()
    monkeypatch.setattr(sf.sms, "get_provider", lambda platform: kuro_provider)
    started_kuro = kuro_manager.start("kuro", "13800138000")
    with pytest.raises(ValueError) as kuro_error:
        asyncio.run(kuro_manager.send(started_kuro["loginId"], None))
    assert "请先完成人机验证" in str(kuro_error.value)
    assert kuro_provider.calls == []


def test_sms_solver_failure_message_is_reported(sf, monkeypatch):
    challenge = {"mode": "geetest3", "gt": "gt", "challenge": "ch"}
    provider = _FakeSmsProvider([sf.common.SmsCaptchaRequired("请完成安全验证", challenge)])

    async def solver(item):
        raise sf.captcha.CaptchaError("极验滑块校验未通过，请重试或使用人工验证")

    manager = _sms_manager(sf, monkeypatch, provider, solver)
    started = manager.start("skland", "13800138000")
    result = asyncio.run(manager.send(started["loginId"], None))
    assert provider.calls == [None]
    assert result["needCaptcha"] is True
    assert result["captcha"] == challenge
    assert "自动验证未通过" in result["message"]
    assert "极验滑块校验未通过" in result["message"]
    assert result["autoCaptcha"]["message"] == "极验滑块校验未通过，请重试或使用人工验证"


def test_sms_solver_rejected_returns_fresh_challenge(sf, monkeypatch):
    first = {"mode": "geetest3", "gt": "gt", "challenge": "ch-1"}
    second = {"mode": "geetest3", "gt": "gt", "challenge": "ch-2"}
    provider = _FakeSmsProvider(
        [
            sf.common.SmsCaptchaRequired("请完成安全验证", first),
            sf.common.SmsCaptchaRequired("请重新完成安全验证", second),
        ]
    )

    async def solver(item):
        return {"geetest_challenge": "x", "geetest_validate": "v", "geetest_seccode": "v|jordan"}

    manager = _sms_manager(sf, monkeypatch, provider, solver)
    started = manager.start("skland", "13800138000")
    result = asyncio.run(manager.send(started["loginId"], None))
    assert len(provider.calls) == 2
    assert result["needCaptcha"] is True
    assert result["captcha"] == second
    assert result["autoCaptcha"]["attempted"] is True
    assert result["autoCaptcha"]["solved"] is False
    assert "未通过" in result["autoCaptcha"]["message"]


def test_sms_kuro_auto_solver_passes_dict_verification(sf, monkeypatch):
    challenge = {"mode": "geetest4", "captchaId": sf.consts.KURO_CAPTCHA_ID}
    provider = _FakeSmsProvider(
        [sf.common.SmsCaptchaRequired("请完成安全验证", challenge), {"message": "验证码已发送"}]
    )
    solved = {
        "lot_number": "l",
        "captcha_output": "o",
        "pass_token": "p",
        "gen_time": "g",
        "captcha_id": sf.consts.KURO_CAPTCHA_ID,
    }

    async def solver(item):
        return solved

    manager = _sms_manager(sf, monkeypatch, provider, solver)
    started = manager.start("kuro", "13800138000")
    assert started["needCaptcha"] is True
    result = asyncio.run(manager.send(started["loginId"], None))
    # kuro 首轮没有前端凭证，自动过关后 provider 直接收到 solved；若仍要求人机验证则再自动过一次
    assert provider.calls == [solved, solved]
    assert result["sent"] is True
