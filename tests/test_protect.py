"""노이즈 제거 보호 마스크: 얼굴 크기별 규칙, 마스크 그리기, 앱 흐름(만들기 → 고치기 → denoise에 함께 보내기)."""

from __future__ import annotations

import base64
import io

import numpy as np
import pytest
from PIL import Image

from shadow_helper import d3d, protect
from shadow_helper.mcp_server import _protect_line
from shadow_helper.service import ServiceError

EYES = [([100, 100, 140, 120], 0.8), ([180, 100, 220, 120], 0.7)]


def test_face_tiers_follow_face_height():
    # 화면 높이 1000px 기준
    big = protect.plan_face([0, 0, 400, 500], 0.9, EYES, 1000)
    assert big["tier"] == "open" and big["keep"] == [] and big["sam"] == []

    mid = protect.plan_face([60, 40, 260, 340], 0.9, EYES, 1000)
    assert mid["tier"] == "features"
    assert mid["sam"] == [[100, 100, 140, 120], [180, 100, 220, 120]], "눈은 모양을 딴다"
    (column,) = mid["keep"]
    assert column == [124, 120, 196, 325], "코·입은 눈 아래 세로 박스(두 눈 폭의 60%, 얼굴 95%까지)"

    small = protect.plan_face([60, 40, 160, 190], 0.9, EYES, 1000)
    assert small["tier"] == "whole" and small["keep"] == [[60, 40, 160, 190]]

    one_eye = protect.plan_face([60, 40, 260, 340], 0.9, EYES[:1], 1000)
    assert one_eye["tier"] == "whole", "옆얼굴(눈 하나)은 얼굴 전체"

    lying = protect.plan_face([60, 40, 260, 340], 0.9, [([100, 100, 120, 130], 0.8), ([110, 160, 130, 190], 0.7)], 1000)
    assert lying["tier"] == "whole", "두 눈이 세로로 선(누운) 얼굴은 얼굴 전체"


class FakeEngine:
    """감지기 자리. 얼굴은 통째로 본 이미지에서만 하나 찾고, 모양은 박스 안 타원으로 준다."""

    def __init__(self, shape_ok: bool = True):
        self.shape_ok = shape_ok
        self.shape_calls = 0

    def faces(self, image):
        return [([500, 100, 700, 320], 0.9)] if image.size == (1280, 548) else []

    def eyes(self, image):
        w, h = image.size
        return [([int(0.3 * w), int(0.4 * h), int(0.42 * w), int(0.48 * h)], 0.8), ([int(0.58 * w), int(0.4 * h), int(0.7 * w), int(0.48 * h)], 0.8)]

    def text(self, image):
        return [([100, 50, 300, 90], 0.9)]

    def shapes(self, rgb, boxes):
        self.shape_calls += 1
        h, w = rgb.shape[:2]
        out = []
        for x0, y0, x1, y1 in boxes:
            m = np.zeros((h, w), bool)
            if self.shape_ok:
                yy, xx = np.ogrid[:h, :w]
                cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, max(1, (x1 - x0) / 2), max(1, (y1 - y0) / 2)
                m = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1
            out.append(m)
        return out


def _image(tmp_path, size=(400, 200)):
    path = tmp_path / "a.png"
    Image.new("RGB", size, (120, 130, 140)).save(path)
    return path


def test_render_pads_boxes_and_shapes(tmp_path):
    image = _image(tmp_path)
    regions = [protect.manual_region("box", [50, 50, 80, 70]), protect.manual_region("prop", [150, 20, 350, 180])]
    stats = protect.render(image, regions, tmp_path / "m.png", tmp_path / "p.jpg", engine=FakeEngine())
    mask = np.asarray(Image.open(tmp_path / "m.png"))
    assert mask.dtype == np.uint8 and set(np.unique(mask)) == {0, 255}
    assert mask[60, 65] == 0 and mask[50 - protect.PAD, 50 - protect.PAD] == 0, "박스는 16px 넓혀 지킨다"
    assert mask[50 - protect.PAD - 2, 65] == 255
    assert mask[100, 250] == 0 and mask[100, 350 + protect.PAD - 2] == 0, "모양은 16px 넓힌다"
    assert mask[100, 350 + protect.PAD + 2] == 255
    assert mask[22, 152] == 255, "박스 모서리처럼 모양 밖은 정리한다"
    assert 0 < stats["protected"] < 0.6
    assert (tmp_path / "p.jpg").exists()


def test_render_falls_back_to_box_when_shape_fails(tmp_path):
    image = _image(tmp_path)
    regions = [protect.manual_region("prop", [200, 60, 260, 140])]
    protect.render(image, regions, tmp_path / "m.png", tmp_path / "p.jpg", engine=FakeEngine(shape_ok=False))
    mask = np.asarray(Image.open(tmp_path / "m.png"))
    assert regions[0]["shape_failed"] is True
    assert mask[62, 202] == 0, "모양을 못 따면 박스 그대로 지킨다"
    assert protect.summarize(regions)[0]["shape_failed"] is True


def test_render_refuses_mask_with_nothing_to_clean(tmp_path):
    image = _image(tmp_path)
    with pytest.raises(protect.ProtectError):
        protect.render(image, [protect.manual_region("box", [0, 0, 400, 200])], tmp_path / "m.png", tmp_path / "p.jpg", engine=FakeEngine())


def test_manual_region_rejects_reversed_box():
    with pytest.raises(protect.ProtectError):
        protect.manual_region("prop", [100, 100, 50, 150])


def test_denoise_body_carries_mask():
    _, body = d3d.job_body("denoise", "m1", {"mask": "data:image/png;base64,AAA", "protect": False})
    assert body["mask"] == "data:image/png;base64,AAA"
    assert "protect" not in body, "protect는 앱 안에서만 쓰는 옵션"


async def _anchor(service, monkeypatch, engine):
    monkeypatch.setattr(protect, "get_engine", lambda: engine)
    detail = await service.fetch_materials("S17", 3)
    return next(i for i in detail["inputs"] if i["kind"] == "anchor")


def _sent_mask(service) -> np.ndarray:
    body = service._d3d_transport.cleanup_requests[-1]
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(body["mask"].split(",", 1)[1]))))


async def test_protect_then_denoise_sends_mask(service, monkeypatch):
    engine = FakeEngine()
    anchor = await _anchor(service, monkeypatch, engine)

    made = await service.protect_input("S17", 3, anchor["id"])
    assert [r["what"] for r in made["regions"]] == ["eyes+nose/mouth", "text"]
    assert made["regions"][0]["face_height"] == "40%"
    assert made["preview"].endswith(f"protect_{anchor['id']}_preview.jpg")
    assert 0 < made["protected_percent"] < 30

    # 고치기: 글자(2번)를 빼고 프랍을 더한다. 감지는 다시 하지 않는다.
    shapes_before = engine.shape_calls
    fixed = await service.protect_input("S17", 3, anchor["id"], drop=[2], props=[[900, 300, 1000, 400]])
    assert [r["what"] for r in fixed["regions"]] == ["eyes+nose/mouth", "prop"]
    assert engine.shape_calls == shapes_before + 2

    record = service.store.load("S17", 3)
    saved = next(i for i in record["inputs"] if i["id"] == anchor["id"])["protect"]
    assert saved["mask"] == f"inputs/protect_{anchor['id']}.png" and len(saved["regions"]) == 2

    await service.start_prep("S17", 3, "denoise", anchor["id"])
    await service.wait_idle()
    mask = _sent_mask(service)
    assert mask.shape == (548, 1280), "마스크는 원본 크기"
    assert mask[350, 950] == 0, "프랍은 지킨다"
    assert mask[70, 200] == 255, "뺀 글자는 정리한다"
    assert mask[10, 10] == 255

    clean = next(i for i in service.cut("S17", 3)["inputs"] if i["kind"] == "anchor_clean")
    assert clean["status"] == "ready"


async def test_denoise_without_protect_option_sends_no_mask(service, monkeypatch):
    anchor = await _anchor(service, monkeypatch, FakeEngine())
    await service.protect_input("S17", 3, anchor["id"])
    await service.start_prep("S17", 3, "denoise", anchor["id"], {"protect": False})
    await service.wait_idle()
    assert "mask" not in service._d3d_transport.cleanup_requests[-1]


async def test_protect_drop_out_of_range_and_clear(service, monkeypatch):
    anchor = await _anchor(service, monkeypatch, FakeEngine())
    await service.protect_input("S17", 3, anchor["id"])
    with pytest.raises(ServiceError, match="미리보기에 없는 번호"):
        await service.protect_input("S17", 3, anchor["id"], drop=[9])

    assert await service.protect_input("S17", 3, anchor["id"], clear=True) == {"input": anchor["id"], "cleared": True}
    record = service.store.load("S17", 3)
    assert "protect" not in next(i for i in record["inputs"] if i["id"] == anchor["id"])
    await service.start_prep("S17", 3, "denoise", anchor["id"])
    await service.wait_idle()
    assert "mask" not in service._d3d_transport.cleanup_requests[-1], "지운 뒤에는 마스크 없이 보낸다"


async def test_protect_rejects_video(service, monkeypatch):
    await _anchor(service, monkeypatch, FakeEngine())
    previz = next(i for i in service.cut("S17", 3)["inputs"] if i["kind"] == "previz")
    with pytest.raises(ServiceError):
        await service.protect_input("S17", 3, previz["id"])


def test_protect_line_counts_only_guarded_regions():
    entry = {"regions": [{"tier": "open"}, {"tier": "features"}, {"kind": "text"}], "protected": 0.0345}
    assert _protect_line(entry) == "보호 2곳 · 화면의 3.5%"
    assert _protect_line(None) is None


def _fake_models(monkeypatch, tmp_path, payload: bytes, served: bytes | None = None):
    import hashlib

    import httpx

    from shadow_helper import weights

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=served if served is not None else payload)

    monkeypatch.setenv("SHADOW_HELPER_MODELS", str(tmp_path / "models"))
    monkeypatch.setattr(weights, "transport", httpx.MockTransport(handler))
    monkeypatch.setattr(weights, "MODELS", {"m": ("https://models.test/m.onnx", "m/v1/m.onnx", len(payload), hashlib.sha256(payload).hexdigest())})
    return weights, calls


def test_weights_download_once_and_verify(monkeypatch, tmp_path):
    weights, calls = _fake_models(monkeypatch, tmp_path, b"model-bytes")
    assert weights.missing() == ["m"]
    path = weights.path("m")
    assert path.read_bytes() == b"model-bytes" and path == tmp_path / "models" / "m" / "v1" / "m.onnx"
    assert weights.path("m") == path and len(calls) == 1, "받아 둔 것은 다시 받지 않는다"
    assert weights.missing() == [] and weights.main() == 0


def test_weights_reject_tampered_file(monkeypatch, tmp_path):
    weights, _ = _fake_models(monkeypatch, tmp_path, b"model-bytes", served=b"model-BYTES")  # 크기는 같고 해시만 다름
    with pytest.raises(weights.ModelError, match="해시"):
        weights.path("m")
    assert not any((tmp_path / "models").rglob("*.onnx*")), "틀린 파일은 남기지 않는다"
    assert weights.main() == 1


def test_protect_reports_model_download_failure(monkeypatch, tmp_path):
    weights, _ = _fake_models(monkeypatch, tmp_path, b"x", served=b"")
    with pytest.raises(protect.ProtectError):
        protect.model_path("m")


def test_pinned_models_cover_what_protect_uses():
    from shadow_helper import weights

    assert set(weights.MODELS) == {"face", "eye", "text", "sam_encoder", "sam_decoder"}
    for url, rel, size, digest in weights.MODELS.values():
        assert url.startswith(weights.TEAM) and size > 1_000_000 and len(digest) == 64 and not rel.startswith("/"), "모두 팀 폴더에서 받는다"
    assert set(weights.FALLBACK) == {"face", "eye", "text"} and all(u.startswith("https://") for u in weights.FALLBACK.values())


def test_weights_copy_from_team_folder(monkeypatch, tmp_path):
    import hashlib

    from shadow_helper import weights

    team = tmp_path / "team"
    (team / "models" / "sam-v1").mkdir(parents=True)
    (team / "models" / "sam-v1" / "enc.onnx").write_bytes(b"sam-bytes")
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(team))
    monkeypatch.setenv("SHADOW_HELPER_MODELS", str(tmp_path / "models"))
    entry = (f"{weights.TEAM}models/sam-v1/enc.onnx", "sam/v1/enc.onnx", 9, hashlib.sha256(b"sam-bytes").hexdigest())
    monkeypatch.setattr(weights, "MODELS", {"sam": entry})
    assert weights.path("sam").read_bytes() == b"sam-bytes"

    monkeypatch.setattr(weights, "MODELS", {"other": (f"{weights.TEAM}models/sam-v1/missing.onnx", "x/m.onnx", 9, entry[3])})
    with pytest.raises(weights.ModelError, match="팀 폴더"):
        weights.path("other")
    assert not (tmp_path / "models" / "x" / "m.onnx.part").exists()


async def test_mcp_protect_shows_preview_and_asks_before_denoise(monkeypatch, tmp_path):
    from mcp.server.fastmcp import Image as McpImage

    from shadow_helper import mcp_server

    preview = tmp_path / "p.jpg"
    Image.new("RGB", (8, 8)).save(preview)
    sent = []

    async def fake_call(method, path, body=None, **_):
        sent.append((method, path, body))
        return {"input": "in2", "preview": str(preview), "regions": [{"n": 1, "what": "text"}], "protected_percent": 1.0}

    monkeypatch.setattr(mcp_server, "_call", fake_call)
    text, image = await mcp_server.protect("S12", 5, "in2", drop=[2])
    assert isinstance(image, McpImage), "미리보기 이미지를 결과에 담는다"
    assert "묻" in text and "답을 받은 뒤에만" in text
    assert sent[0][1] == "/api/cuts/S12/5/inputs/in2/protect" and sent[0][2]["drop"] == [2]
    assert "답하기 전에는 denoise하지 않는다" in mcp_server.INSTRUCTIONS


def test_weights_fall_back_to_public_copy_when_team_folder_is_unreachable(monkeypatch, tmp_path):
    import hashlib

    from shadow_helper import weights

    _, calls = _fake_models(monkeypatch, tmp_path, b"det-bytes")
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "no-team"))
    entry = (f"{weights.TEAM}models/det/model.onnx", "det/model.onnx", 9, hashlib.sha256(b"det-bytes").hexdigest())
    monkeypatch.setattr(weights, "MODELS", {"face": entry})
    monkeypatch.setattr(weights, "FALLBACK", {"face": "https://models.test/det.onnx"})
    assert weights.path("face").read_bytes() == b"det-bytes" and calls == ["https://models.test/det.onnx"], "H:를 못 읽으면 공개 사본에서 받는다"

    team = tmp_path / "team" / "models" / "det"
    team.mkdir(parents=True)
    (team / "model.onnx").write_bytes(b"det-bytes")
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "team"))
    weights.target("face").unlink()
    calls.clear()
    assert weights.path("face").read_bytes() == b"det-bytes" and calls == [], "H:가 있으면 인터넷을 쓰지 않는다"
