"""보호 마스크(protect.py)가 쓰는 모델 파일을 이 PC에 받아 둔다.

모두 레포에 넣지 않고 처음 쓸 때(또는 run.bat·설치 스크립트가 켤 때) 받는다. 파일마다 크기와 SHA-256을 고정해
작업자마다 같은 모델을 쓰게 하고, 받다 끊긴 파일은 .part로 남겨 쓰지 않는다.

모두 팀 폴더(team.py의 TEAM_DIR)의 models/에 두고 복사해 온다. 인터넷이 막힌 PC도 사내망만 되면 받는다.
- 얼굴·눈·글자 감지: deepghs가 Hugging Face에 올린 공개 ONNX(리비전 고정)를 팀 폴더에 옮겨 둔 것.
  팀 폴더를 못 읽으면(H: 미연결) Hugging Face의 같은 리비전에서 받는다(FALLBACK).
- MobileSAM: ultralytics mobile_sam.pt를 FP32 ONNX(인코더·디코더)로 내보낸 것. 공개된 같은 파일이 없어
  팀 폴더의 models/mobilesam-v1/에만 있다. INT8로 줄인 것은 모양이 틀어져 쓰지 않는다.

이 모듈은 httpx만 쓴다. run.bat이 켤 때마다 확인하므로 무거운 모듈(cv2·onnxruntime)을 읽지 않는다.
`python -m shadow_helper.weights`: 없는 모델을 받고, 하나라도 못 받으면 끝 코드 1.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx


def _hf(repo: str, revision: str, file: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/{revision}/{file}"


TEAM = "team:"  # 이 접두어로 시작하는 주소는 팀 폴더 안의 경로

# 이름: (받을 곳, 이 PC에 둘 경로, 크기, SHA-256)
MODELS: dict[str, tuple[str, str, int, str]] = {
    "face": (
        f"{TEAM}models/anime_face_detection/784dc4c0bb69/face_detect_v1.4_s/model.onnx",
        "anime_face_detection/784dc4c0bb69/face_detect_v1.4_s/model.onnx",
        44583229,
        "403b5bc93b6ff789b7d183418df4a1364049bac00c24acd927604a7ff6891483",
    ),
    "eye": (
        f"{TEAM}models/anime_eye_detection/ba69e3ee3b0b/eye_detect_v1.0_s/model.onnx",
        "anime_eye_detection/ba69e3ee3b0b/eye_detect_v1.0_s/model.onnx",
        44583228,
        "7c5f0259103cc407e2a0f0b047a51271246b9525d27920315295a54367c5c583",
    ),
    "text": (
        f"{TEAM}models/paddleocr/e7bd63d9c674/det/ch_PP-OCRv4_det/model.onnx",
        "paddleocr/e7bd63d9c674/det/ch_PP-OCRv4_det/model.onnx",
        4745517,
        "30a86f5731181461d08021402766601e4302a9b9b9666be8aff402696339cdff",
    ),
    "sam_encoder": (
        f"{TEAM}models/mobilesam-v1/mobilesam_encoder.onnx",
        "mobilesam/v1/mobilesam_encoder.onnx",
        27969717,
        "1e1bf56a496563d64b64afe5afc643e59f05e183ede249ade5781ff83f5f969f",
    ),
    "sam_decoder": (
        f"{TEAM}models/mobilesam-v1/mobilesam_decoder.onnx",
        "mobilesam/v1/mobilesam_decoder.onnx",
        16491973,
        "159ae72c130408090bd0c8412ca6b3e4fe745e868382917bb3d1426de450305b",
    ),
}

# 팀 폴더를 못 읽을 때 받을 공개 사본(같은 파일이라 크기·해시가 같다).
FALLBACK: dict[str, str] = {
    "face": _hf("deepghs/anime_face_detection", "784dc4c0bb692351ddcdbe6131a050b17d3025d5", "face_detect_v1.4_s/model.onnx"),
    "eye": _hf("deepghs/anime_eye_detection", "ba69e3ee3b0b23e7c948994e182f06cd46e534f1", "eye_detect_v1.0_s/model.onnx"),
    "text": _hf("deepghs/paddleocr", "e7bd63d9c674c96bd4fdab435af0efb383919c18", "det/ch_PP-OCRv4_det/model.onnx"),
}

transport: httpx.BaseTransport | None = None  # 테스트에서 바꾼다


class ModelError(RuntimeError):
    pass


def models_dir() -> Path:
    """로밍 프로필(APPDATA)로 동기화되지 않게 LOCALAPPDATA에 둔다."""
    override = os.environ.get("SHADOW_HELPER_MODELS")
    if override:
        return Path(override)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "shadow-helper" / "models"
    return Path.home() / ".cache" / "shadow-helper" / "models"


def target(name: str) -> Path:
    return models_dir() / MODELS[name][1]


def present(name: str) -> bool:
    """받아 둔 파일이 있는지(크기로 본다. 해시는 받을 때 확인했다)."""
    path = target(name)
    return path.exists() and path.stat().st_size == MODELS[name][2]


_lock = threading.Lock()


def path(name: str, progress: Callable[[int, int], None] | None = None) -> Path:
    """모델 파일 경로. 없으면 받는다."""
    url, _, size, digest = MODELS[name]
    dest = target(name)
    with _lock:
        if present(name):
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        sources = [url] + ([FALLBACK[name]] if name in FALLBACK else [])
        for index, url in enumerate(sources):
            try:
                done, sha = _copy(url, tmp, size, progress)
                break
            except ModelError:
                tmp.unlink(missing_ok=True)
                if index == len(sources) - 1:
                    raise
        if done != size or sha.hexdigest() != digest:
            tmp.unlink(missing_ok=True)
            raise ModelError(f"받은 모델이 고정해 둔 파일과 다릅니다(크기·해시): {url}")
        tmp.replace(dest)
        return dest


def _copy(url: str, tmp: Path, size: int, progress: Callable[[int, int], None] | None) -> tuple[int, Any]:
    sha = hashlib.sha256()
    done = 0
    with tmp.open("wb") as handle:
        for chunk in _chunks(url):
            handle.write(chunk)
            sha.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, size)
    return done, sha


def _chunks(url: str) -> Iterator[bytes]:
    if url.startswith(TEAM):
        from . import team

        source = team.team_dir() / url[len(TEAM) :]
        try:
            with source.open("rb") as handle:
                while chunk := handle.read(1 << 20):
                    yield chunk
        except OSError as error:
            raise ModelError(f"팀 폴더에서 모델을 읽지 못했습니다: {source} ({error}). 사내 공유 드라이브(H:)가 연결돼 있는지 확인해 주세요.") from error
        return
    try:
        with httpx.Client(transport=transport, follow_redirects=True, timeout=httpx.Timeout(60.0, connect=10.0)) as client:
            with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise ModelError(f"모델을 받지 못했습니다 ({response.status_code}): {url}")
                yield from response.iter_bytes(1 << 20)
    except httpx.HTTPError as error:
        raise ModelError(f"모델을 받지 못했습니다: {url} ({error})") from error


def missing() -> list[str]:
    return [name for name in MODELS if not present(name)]


def main() -> int:
    need = missing()
    if not need:
        return 0
    total = sum(MODELS[n][2] for n in need)
    print(f"노이즈 제거 보호 마스크용 모델을 받습니다 ({len(need)}개, {total / 1e6:.0f}MB, 처음 한 번만). 받는 곳: {models_dir()}")
    failed = []
    for name in need:
        last = [-1]

        def show(done: int, size: int, name: str = name, last: list[int] = last) -> None:
            percent = done * 100 // size
            if percent // 10 != last[0]:
                last[0] = percent // 10
                print(f"\r  {name}: {percent}%", end="", flush=True)

        try:
            path(name, show)
            print(f"\r  {name}: 받음      ")
        except ModelError as error:
            print(f"\r  {name}: 실패 - {error}")
            failed.append(name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
