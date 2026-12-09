"""노이즈 제거 보호 마스크: 앵커에서 지킬 곳을 이 PC에서 찾아 depth-your-3d 노이즈 제거에 함께 보낸다.

노이즈 제거(FLUX 재생성)는 작은 글자·얼굴·프랍의 형태를 무너뜨린다. 서버는 마스크가 255인 곳만 다시 그리고
0인 곳은 원본 픽셀을 그대로 두므로(경계는 feather로 섞음), 지킬 곳을 0으로 칠한 마스크를 만든다.

규칙(2026-12 시험으로 정함):
- 얼굴 높이가 화면의 45% 이상이면 보호하지 않는다. 피부만 정리되고 눈·입은 그대로였다.
- 20~45%이고 두 눈이 잡히면 눈은 MobileSAM으로 모양대로, 코·입은 눈 아래 세로 박스로 지킨다.
  눈·입을 모두 모양으로만 따면 볼 부풀림 같은 표정이 지워졌고, 코를 빼면 코가 바뀌었다.
- 그보다 작거나 눈이 하나만 잡히거나(옆얼굴) 크게 기운 얼굴은 얼굴 전체를 지킨다.
- 글자는 OCR 글자 영역, 프랍은 Claude가 준 박스를 MobileSAM으로 모양대로(실패하면 박스 그대로) 지킨다.
- 안경은 따로 지키지 않는다(그대로 둬도 망가지지 않았다).
- 모든 보호 영역은 16px 넓힌다. 서버가 경계를 다시 그리고 섞는 폭이라, 0px이면 번호판이 통째로 다시 그려졌다.

모델(얼굴·눈·글자 감지, MobileSAM, 합계 약 138MB)은 weights.py가 받아 둔다. 모두 onnxruntime으로 CPU에서 돈다.
"""

from __future__ import annotations

import base64
import json
import math
import threading
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageFont

from . import weights

ECU = 0.45  # 이 높이(화면 대비) 이상인 얼굴은 보호하지 않는다
SMALL = 0.20  # 이보다 작은 얼굴은 얼굴 전체를 지킨다
PAD = 16  # 보호 영역을 넓히는 폭(px)
FACE_CONF = 0.3  # 엄지가 0.277로 잡힌 적이 있다
EYE_CONF = 0.3
TEXT_HEAT = 0.3
TEXT_BOX = 0.7
TILE = 1024  # 얼굴 감지기는 640px로 줄여 보므로 큰 앵커는 겹치는 조각으로 나눠 본다
MAX_PROTECTED = 0.95  # 서버는 정리할 곳이 없는 마스크를 거절한다

LABELS = {"features": "eyes+nose/mouth", "whole": "face", "open": "face (open)", "text": "text", "prop": "prop", "box": "box"}
COLORS = {"features": (255, 90, 90), "whole": (255, 40, 40), "open": (170, 170, 170), "text": (40, 160, 255), "prop": (255, 200, 0), "box": (255, 200, 0)}


class ProtectError(RuntimeError):
    pass


# 모델 ---------------------------------------------------------------------
def model_path(name: str) -> Path:
    """모델 파일. 없으면 받는다(weights.py)."""
    try:
        return weights.path(name)
    except weights.ModelError as error:
        raise ProtectError(str(error)) from error


def _session(path: Path) -> ort.InferenceSession:
    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])


class Yolo:
    """deepghs YOLOv8 감지기(얼굴·눈). imgutils의 전처리·후처리를 그대로 옮겼다."""

    def __init__(self, path: Path):
        self.session = _session(path)
        meta = self.session.get_modelmeta().custom_metadata_map
        size = json.loads(meta["imgsz"]) if "imgsz" in meta else [640, 640]
        self.size = (int(size[0]), int(size[1]))  # imgutils와 같이 (너비, 높이)로 읽는다

    def __call__(self, image: Image.Image, conf: float, iou: float = 0.7) -> list[tuple[list[int], float]]:
        width, height = image.size
        resized = image.resize(self.size)
        data = (np.asarray(resized, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]
        output = self.session.run(["output0"], {"images": data})[0][0]  # (4+클래스 수, 후보 수)
        scores = output[4:, :].max(axis=0)
        output = output[:, scores > conf].T
        if not output.size:
            return []
        boxes = np.empty_like(output[:, :4])
        boxes[:, 0] = output[:, 0] - output[:, 2] / 2
        boxes[:, 1] = output[:, 1] - output[:, 3] / 2
        boxes[:, 2] = output[:, 0] + output[:, 2] / 2
        boxes[:, 3] = output[:, 1] + output[:, 3] / 2
        best = output[:, 4:].max(axis=1)
        sx, sy = width / self.size[0], height / self.size[1]
        found = []
        for index in _nms(boxes, best, iou):
            x0, y0, x1, y1 = boxes[index]
            box = [
                int(np.clip(x0 * sx, 0, width).round()),
                int(np.clip(y0 * sy, 0, height).round()),
                int(np.clip(x1 * sx, 0, width).round()),
                int(np.clip(y1 * sy, 0, height).round()),
            ]
            found.append((box, float(best[index])))
        return found


def _nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        w = np.maximum(0.0, np.minimum(x2[i], x2[order[1:]]) - np.maximum(x1[i], x1[order[1:]]) + 1)
        h = np.maximum(0.0, np.minimum(y2[i], y2[order[1:]]) - np.maximum(y1[i], y1[order[1:]]) + 1)
        inter = w * h
        order = order[np.where(inter / (areas[i] + areas[order[1:]] - inter) <= iou)[0] + 1]
    return keep


class TextDetector:
    """PaddleOCR v4 글자 영역 감지(DB). 다각형 넓히기(unclip)는 결과를 사각형으로 쓰므로 회전 사각형을 넓혀 대신한다."""

    MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
    STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)

    def __init__(self, path: Path):
        self.session = _session(path)
        self.input = self.session.get_inputs()[0].name
        self.output = self.session.get_outputs()[0].name

    def __call__(self, image: Image.Image) -> list[tuple[list[int], float]]:
        width, height = image.size
        padded_w, padded_h = math.ceil(width / 64) * 64, math.ceil(height / 64) * 64
        data = np.zeros((padded_h, padded_w, 3), np.float32)
        data[:height, :width] = np.asarray(image, dtype=np.float32) / 255.0
        data = ((data - self.MEAN) / self.STD).transpose(2, 0, 1)[None].astype(np.float32)
        heat = self.session.run([self.output], {self.input: data})[0][0][0][:height, :width]
        contours = cv2.findContours(((heat >= TEXT_HEAT) * 255).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[-2]
        found = []
        for contour in contours[:1000]:
            (cx, cy), (rw, rh), angle = cv2.minAreaRect(contour)
            if min(rw, rh) < 3:
                continue
            score = _box_score(heat, cv2.boxPoints(((cx, cy), (rw, rh), angle)))
            if score < TEXT_BOX:
                continue
            grow = rw * rh * 2.0 / (2 * (rw + rh))  # unclip_ratio 2.0: 넓이 × 비율 / 둘레
            rw, rh = rw + 2 * grow, rh + 2 * grow
            if min(rw, rh) < 5:
                continue
            points = cv2.boxPoints(((cx, cy), (rw, rh), angle))
            x0, y0 = np.clip(points.min(axis=0).round(), 0, [width, height])
            x1, y1 = np.clip(points.max(axis=0).round(), 0, [width, height])
            found.append(([int(x0), int(y0), int(x1), int(y1)], float(score)))
        return found


def _box_score(heat: np.ndarray, points: np.ndarray) -> float:
    h, w = heat.shape
    x0, x1 = (int(np.clip(f(points[:, 0]), 0, w - 1)) for f in (lambda v: np.floor(v.min()), lambda v: np.ceil(v.max())))
    y0, y1 = (int(np.clip(f(points[:, 1]), 0, h - 1)) for f in (lambda v: np.floor(v.min()), lambda v: np.ceil(v.max())))
    mask = np.zeros((y1 - y0 + 1, x1 - x0 + 1), np.uint8)
    cv2.fillPoly(mask, (points - [x0, y0]).reshape(1, -1, 2).astype(np.int32), 1)
    return float(cv2.mean(heat[y0 : y1 + 1, x0 : x1 + 1], mask)[0])


class MobileSam:
    """박스를 넣으면 그 안의 물체 모양을 딴다. 전·후처리는 ultralytics SAM 예측기와 같게 맞췄다
    (1024px 레터박스·114 회색 여백, 256px 결과를 소수점 범위로 되돌림). PyTorch와 겹침 99.4% 이상."""

    MEAN = np.array([123.675, 116.28, 103.53], np.float32)
    STD = np.array([58.395, 57.12, 57.375], np.float32)

    def __init__(self, encoder: Path, decoder: Path):
        self.encoder = _session(encoder)
        self.decoder = _session(decoder)

    def __call__(self, rgb: np.ndarray, boxes: list[list[float]]) -> list[np.ndarray]:
        h, w = rgb.shape[:2]
        r = min(1024 / h, 1024 / w)
        nw, nh = round(w * r), round(h * r)
        resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR) if (nw, nh) != (w, h) else rgb
        canvas = np.full((1024, 1024, 3), 114, np.uint8)
        canvas[:nh, :nw] = resized
        image = ((canvas.astype(np.float32) - self.MEAN) / self.STD).transpose(2, 0, 1)[None]
        embeddings = self.encoder.run(None, {"image": image})[0]
        masks, _ = self.decoder.run(None, {"embeddings": embeddings, "boxes": np.asarray(boxes, np.float32) * r})
        sx, sy = (nw * 256 / 1024) / w, (nh * 256 / 1024) / h
        back = np.array([[sx, 0, 0.5 * sx - 0.5], [0, sy, 0.5 * sy - 0.5]], np.float32)
        return [
            cv2.warpAffine(m[0], back, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE) > 0
            for m in masks
        ]


class Engine:
    """모델은 처음 쓸 때 연다(앱 시작을 느리게 하지 않는다)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._models: dict[str, Any] = {}

    def _get(self, name: str, build: Callable[[], Any]) -> Any:
        with self._lock:
            if name not in self._models:
                self._models[name] = build()
            return self._models[name]

    def faces(self, image: Image.Image) -> list[tuple[list[int], float]]:
        return self._get("face", lambda: Yolo(model_path("face")))(image, FACE_CONF)

    def eyes(self, image: Image.Image) -> list[tuple[list[int], float]]:
        return self._get("eye", lambda: Yolo(model_path("eye")))(image, EYE_CONF)

    def text(self, image: Image.Image) -> list[tuple[list[int], float]]:
        return self._get("text", lambda: TextDetector(model_path("text")))(image)

    def shapes(self, rgb: np.ndarray, boxes: list[list[float]]) -> list[np.ndarray]:
        sam = self._get("sam", lambda: MobileSam(model_path("sam_encoder"), model_path("sam_decoder")))
        return sam(rgb, boxes)


_engine: Engine | None = None
_engine_lock = threading.Lock()


def get_engine() -> Engine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = Engine()
        return _engine


# 찾기 ---------------------------------------------------------------------
def _overlap(p: list[int], q: list[int]) -> float:
    """작은 박스 기준 겹침 비율."""
    ix = max(0, min(p[2], q[2]) - max(p[0], q[0]))
    iy = max(0, min(p[3], q[3]) - max(p[1], q[1]))
    area = lambda b: (b[2] - b[0]) * (b[3] - b[1])  # noqa: E731
    return ix * iy / max(1, min(area(p), area(q)))


def find_faces(engine: Engine, image: Image.Image) -> list[tuple[list[int], float]]:
    """통째로 한 번, 1024px 조각(1/4 겹침)으로 한 번씩 보고 겹치는 것은 점수 높은 쪽만 남긴다."""
    width, height = image.size
    step = TILE - TILE // 4
    xs = sorted(set(list(range(0, max(1, width - TILE), step)) + [max(0, width - TILE)]))
    ys = sorted(set(list(range(0, max(1, height - TILE), step)) + [max(0, height - TILE)]))
    crops = [(0, 0, width, height)] + [(x, y, min(width, x + TILE), min(height, y + TILE)) for y in ys for x in xs]
    found = []
    for cx0, cy0, cx1, cy1 in dict.fromkeys(crops):
        for (x0, y0, x1, y1), score in engine.faces(image.crop((cx0, cy0, cx1, cy1))):
            found.append(([x0 + cx0, y0 + cy0, x1 + cx0, y1 + cy0], score))
    kept: list[tuple[list[int], float]] = []
    for box, score in sorted(found, key=lambda f: -f[1]):
        if all(_overlap(box, k[0]) < 0.4 for k in kept):
            kept.append((box, score))
    return kept


def find_eyes(engine: Engine, image: Image.Image, face: list[int]) -> list[tuple[list[int], float]]:
    """얼굴 박스를 15% 넓힌 곳에서 찾고, 작은 얼굴은 256px 이상으로 키워서 본다."""
    width, height = image.size
    x0, y0, x1, y1 = face
    m = int(0.15 * max(x1 - x0, y1 - y0))
    cb = (max(0, x0 - m), max(0, y0 - m), min(width, x1 + m), min(height, y1 + m))
    crop = image.crop(cb)
    k = max(1.0, 256 / max(crop.size))
    if k > 1:
        crop = crop.resize((round(crop.width * k), round(crop.height * k)), Image.LANCZOS)
    return [([round(cb[0] + a / k), round(cb[1] + b / k), round(cb[0] + c / k), round(cb[1] + d / k)], s) for (a, b, c, d), s in engine.eyes(crop)]


def plan_face(box: list[int], score: float, eyes: list[tuple[list[int], float]], image_height: int) -> dict[str, Any]:
    """얼굴 크기에 따라 지킬 곳을 정한다(모듈 설명의 규칙)."""
    x0, y0, x1, y1 = box
    fh = y1 - y0
    hfrac = fh / image_height
    region: dict[str, Any] = {"kind": "face", "box": box, "score": round(score, 3), "hfrac": round(hfrac, 3), "sam": [], "keep": []}
    m = int(0.15 * max(x1 - x0, fh))
    region["crop"] = [x0 - m, y0 - m, x1 + m, y1 + m]
    if hfrac >= ECU:
        region["tier"] = "open"
        return region
    two = [b for b, _ in sorted(eyes, key=lambda e: -e[1])[:2]]
    if hfrac >= SMALL and len(two) == 2 and not _tilted(two):
        ex0, ex1 = min(b[0] for b in two), max(b[2] for b in two)
        ey1 = max(b[3] for b in two)
        span, cx = ex1 - ex0, (ex0 + ex1) / 2
        column = [round(cx - 0.3 * span), ey1, round(cx + 0.3 * span), round(y0 + 0.95 * fh)]
        region.update({"tier": "features", "sam": two, "keep": [column]})
    else:
        region.update({"tier": "whole", "keep": [box]})
    return region


def _tilted(eyes: list[list[int]]) -> bool:
    """두 눈이 35° 넘게 기울면(누운 얼굴) 눈 아래 세로 박스가 코·입을 벗어난다."""
    (a, b) = [((e[0] + e[2]) / 2, (e[1] + e[3]) / 2) for e in eyes]
    return abs(a[1] - b[1]) > 0.7 * abs(a[0] - b[0])


def detect(image_path: Path, auto: list[str], engine: Engine | None = None) -> list[dict[str, Any]]:
    """auto(face·text)에 맞는 보호 영역 후보. 마스크는 render가 만든다."""
    engine = engine or get_engine()
    image = Image.open(image_path).convert("RGB")
    regions: list[dict[str, Any]] = []
    if "face" in auto:
        for box, score in sorted(find_faces(engine, image), key=lambda f: f[0][0]):
            regions.append(plan_face(box, score, find_eyes(engine, image, box), image.height))
    if "text" in auto:
        for box, score in engine.text(image):
            regions.append({"kind": "text", "box": box, "score": round(score, 3), "sam": [], "keep": [box]})
    return regions


def manual_region(kind: str, box: list[float]) -> dict[str, Any]:
    """Claude가 준 박스. prop은 모양을 따고, box는 박스 그대로 지킨다."""
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    if x1 <= x0 or y1 <= y0:
        raise ProtectError(f"박스는 [x0, y0, x1, y1] 순서로 주세요: {box}")
    if kind == "prop":
        m = int(0.25 * max(x1 - x0, y1 - y0))
        return {"kind": "prop", "box": [x0, y0, x1, y1], "sam": [[x0, y0, x1, y1]], "keep": [], "crop": [x0 - m, y0 - m, x1 + m, y1 + m]}
    return {"kind": "box", "box": [x0, y0, x1, y1], "sam": [], "keep": [[x0, y0, x1, y1]]}


# 마스크 -------------------------------------------------------------------
def render(image_path: Path, regions: list[dict[str, Any]], mask_path: Path, preview_path: Path, engine: Engine | None = None) -> dict[str, Any]:
    """보호 영역으로 마스크(L, 255=정리·0=원본 유지)와 미리보기(JPEG)를 쓴다. regions에 결과를 적어 둔다."""
    image = Image.open(image_path).convert("RGB")
    width, height = image.size
    rgb = np.asarray(image)
    protected = np.zeros((height, width), bool)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * PAD + 1, 2 * PAD + 1))
    for region in regions:
        region.pop("shape_failed", None)
        keep = list(region.get("keep") or [])
        if region.get("sam"):
            engine = engine or get_engine()
            cx0, cy0, cx1, cy1 = region["crop"]
            cx0, cy0, cx1, cy1 = max(0, cx0), max(0, cy0), min(width, cx1), min(height, cy1)
            prompts = [[b[0] - cx0, b[1] - cy0, b[2] - cx0, b[3] - cy0] for b in region["sam"]]
            union = np.zeros((cy1 - cy0, cx1 - cx0), bool)
            for shape in engine.shapes(rgb[cy0:cy1, cx0:cx1], prompts):
                union |= shape
            if not union.any():
                # 모양을 못 땄으면 넣은 박스 그대로 지킨다.
                region["shape_failed"] = True
                keep += region["sam"]
            else:
                ex0, ey0, ex1, ey1 = max(0, cx0 - PAD), max(0, cy0 - PAD), min(width, cx1 + PAD), min(height, cy1 + PAD)
                local = np.zeros((ey1 - ey0, ex1 - ex0), np.uint8)
                local[cy0 - ey0 : cy1 - ey0, cx0 - ex0 : cx1 - ex0] = union
                protected[ey0:ey1, ex0:ex1] |= cv2.dilate(local, kernel).astype(bool)
        for x0, y0, x1, y1 in keep:
            protected[max(0, y0 - PAD) : min(height, y1 + PAD), max(0, x0 - PAD) : min(width, x1 + PAD)] = True
    fraction = float(protected.mean())
    if fraction > MAX_PROTECTED:
        raise ProtectError(f"보호 영역이 화면의 {fraction:.0%}라 정리할 곳이 거의 없습니다. 박스를 줄이거나 빼 주세요.")
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.where(protected, 0, 255).astype(np.uint8), "L").save(mask_path)
    _preview(image, protected, regions, preview_path)
    return {"protected": round(fraction, 4), "size": [width, height]}


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("malgun.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _preview(image: Image.Image, protected: np.ndarray, regions: list[dict[str, Any]], path: Path) -> None:
    """보호될 곳을 빨갛게 칠하고 영역마다 번호를 단 미리보기(긴 변 1600px)."""
    scale = min(1.0, 1600 / max(image.size))
    size = (round(image.width * scale), round(image.height * scale))
    view = np.asarray(image.resize(size, Image.LANCZOS)).astype(np.float32)
    shade = np.asarray(Image.fromarray(protected.astype(np.uint8) * 255).resize(size, Image.NEAREST)) > 0
    view[shade] = view[shade] * 0.55 + np.array([230, 30, 30]) * 0.45
    canvas = Image.fromarray(view.astype(np.uint8))
    draw = ImageDraw.Draw(canvas)
    font = _font(16)
    for number, region in enumerate(regions, 1):
        key = region.get("tier") or region["kind"]
        color = COLORS.get(key, (255, 200, 0))
        box = [round(v * scale) for v in region["box"]]
        draw.rectangle(box, outline=color, width=2)
        label = f"{number} {LABELS.get(key, key)}" + (" (shape failed)" if region.get("shape_failed") else "")
        draw.text((box[0] + 3, max(0, box[1] - 19)), label, fill=color, font=font, stroke_width=2, stroke_fill=(0, 0, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=88)


def summarize(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """대화에 돌려줄 영역 목록(번호는 미리보기와 같다)."""
    rows = []
    for number, region in enumerate(regions, 1):
        key = region.get("tier") or region["kind"]
        row: dict[str, Any] = {"n": number, "what": LABELS.get(key, key), "box": region["box"]}
        if region.get("hfrac") is not None:
            row["face_height"] = f"{region['hfrac']:.0%}"
        if region.get("score") is not None:
            row["score"] = region["score"]
        if region.get("shape_failed"):
            row["shape_failed"] = True
        rows.append(row)
    return rows


def data_url(mask_path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(mask_path.read_bytes()).decode("ascii")
