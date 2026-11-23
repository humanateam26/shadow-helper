"""파일에서 크기·길이 같은 기본 정보를 읽는다. 외부 라이브러리 없이 되는 범위만 한다."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv"}

EXT_FOR_TYPE = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
}


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXT


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXT


def _png_size(data: bytes) -> tuple[int, int] | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def _jpeg_size(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as handle:
        if handle.read(2) != b"\xff\xd8":
            return None
        while True:
            marker = handle.read(2)
            if len(marker) < 2 or marker[0] != 0xFF:
                return None
            code = marker[1]
            if code in (0xD8, 0x01) or 0xD0 <= code <= 0xD7:
                continue
            length_bytes = handle.read(2)
            if len(length_bytes) < 2:
                return None
            length = struct.unpack(">H", length_bytes)[0]
            if code in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                block = handle.read(5)
                height, width = struct.unpack(">HH", block[1:5])
                return width, height
            handle.seek(length - 2, 1)


def _ffprobe(path: Path) -> dict[str, Any]:
    exe = shutil.which("ffprobe")
    if not exe:
        return {}
    try:
        done = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(done.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {}
    info: dict[str, Any] = {}
    stream = (data.get("streams") or [{}])[0]
    if stream.get("width"):
        info["width"], info["height"] = stream["width"], stream["height"]
    rate = stream.get("r_frame_rate") or ""
    if "/" in rate:
        top, bottom = rate.split("/")
        if float(bottom or 0):
            info["fps"] = round(float(top) / float(bottom), 3)
    duration = (data.get("format") or {}).get("duration")
    if duration:
        info["duration"] = round(float(duration), 3)
    return info


def info(path: Path) -> dict[str, Any]:
    """{width, height} 또는 영상이면 {width, height, fps, duration}. 모르면 빈 값."""
    meta: dict[str, Any] = {"bytes": path.stat().st_size}
    suffix = path.suffix.lower()
    try:
        if suffix == ".png":
            with path.open("rb") as handle:
                size = _png_size(handle.read(32))
        elif suffix in (".jpg", ".jpeg"):
            size = _jpeg_size(path)
        else:
            size = None
    except OSError:
        size = None
    if size:
        meta["width"], meta["height"] = int(size[0]), int(size[1])
    if suffix in VIDEO_EXT:
        meta.update(_ffprobe(path))
    return meta
