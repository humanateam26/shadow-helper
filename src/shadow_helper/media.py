"""파일에서 크기·길이 같은 기본 정보를 읽는다. 외부 라이브러리 없이 되는 범위만 한다."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv"}
# 오디오 레퍼런스. Morphic이 받는 형식(morphic.CONTENT_TYPES)만 둔다.
AUDIO_EXT = {".wav", ".mp3"}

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
    if suffix in VIDEO_EXT or suffix in AUDIO_EXT:
        # 오디오 파일은 영상 스트림이 없어 길이(duration)만 나온다.
        meta.update(_ffprobe(path))
    return meta


def shrink_image(source: Path, dest: Path, width: int = 480) -> bool:
    """고르는 화면에 쓸 작은 그림(JPEG)을 dest에 쓴다. ffmpeg가 없거나 실패하면 False.

    master-keyframe에는 미리보기 경로가 없어서(2026-11-24 실서버에서 404) 앵커샷 원본(장당 2~3MB)을 받아 줄인다.
    """
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    try:
        done = subprocess.run(
            [exe, "-y", "-v", "error", "-i", str(source), "-vf", f"scale='min({width},iw)':-2", "-frames:v", "1", "-q:v", "4", str(dest)],
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


# 이어 붙이기 ------------------------------------------------------------------
class JoinError(RuntimeError):
    pass


def has_audio(path: Path) -> bool:
    exe = shutil.which("ffprobe")
    if not exe:
        return False
    try:
        done = subprocess.run(
            [exe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(done.stdout.strip())


def join_command(exe: str, clips: list[dict[str, Any]], dest: Path) -> list[str]:
    """여러 영상을 순서대로 한 파일로 잇는 ffmpeg 명령.

    clips: [{path, width, height, fps, duration, audio, start, end}]. 테이크마다 해상도가 다를 수 있어 첫 영상의 크기에
    맞춰 비율을 지키며 채우고(남는 곳은 검정), 소리가 없는 영상에는 같은 길이의 무음을 넣는다.
    start·end(초)를 주면 그 구간만 쓴다(한 테이크에서 일부 샷만 쓸 때).
    caption_image(PNG 경로)를 주면 그 영상 구간의 좌상단에 얹는다(480p 미리보기 표시).
    """
    first = clips[0]
    width = int(first.get("width") or 1920) // 2 * 2
    height = int(first.get("height") or 816) // 2 * 2
    fps = first.get("fps") or 24
    with_audio = any(c.get("audio") for c in clips)
    command = [exe, "-y", "-v", "error"]
    for clip in clips:
        if clip.get("end") is not None:
            command += ["-ss", f"{float(clip.get('start') or 0):.3f}", "-t", f"{float(clip['end']) - float(clip.get('start') or 0):.3f}"]
        command += ["-i", str(clip["path"])]
    images = {}
    for index, clip in enumerate(clips):
        if clip.get("caption_image"):
            images[index] = len(clips) + len(images)
            command += ["-i", str(clip["caption_image"])]
    parts, labels = [], []
    for index, clip in enumerate(clips):
        fit = (
            f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
        )
        if index in images:
            margin = max(8, height // 30)
            parts.append(f"{fit}[b{index}]")
            parts.append(f"[b{index}][{images[index]}:v]overlay={margin}:{margin}:eof_action=repeat,format=yuv420p[v{index}]")
        else:
            parts.append(f"{fit},format=yuv420p[v{index}]")
        labels.append(f"[v{index}]")
        if with_audio:
            if clip.get("audio"):
                parts.append(f"[{index}:a]aresample=48000,aformat=channel_layouts=stereo[a{index}]")
            else:
                length = (float(clip["end"]) - float(clip.get("start") or 0)) if clip.get("end") is not None else float(clip.get("duration") or 0) or 1.0
                parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={length:.3f}[a{index}]")
            labels.append(f"[a{index}]")
    parts.append(f"{''.join(labels)}concat=n={len(clips)}:v=1:a={1 if with_audio else 0}[v]" + ("[a]" if with_audio else ""))
    command += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if with_audio:
        command += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-movflags", "+faststart", str(dest)]
    return command


def caption_image(text: str, height: int, dest: Path) -> Path:
    """영상 좌상단에 얹을 캡션 PNG. 반투명 검은 상자에 흰 글씨, 글자 높이는 영상 높이의 약 5%."""
    from PIL import Image, ImageDraw, ImageFont

    size = max(14, round(height * 0.05))
    font = None
    for name in ("malgunbd.ttf", "malgun.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(name, size)
            break
        except OSError:
            continue
    font = font or ImageFont.load_default()
    left, top, right, bottom = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font)
    pad = max(4, size // 3)
    image = Image.new("RGBA", (right - left + pad * 2, bottom - top + pad * 2), (0, 0, 0, 170))
    ImageDraw.Draw(image).text((pad - left, pad - top), text, font=font, fill=(255, 255, 255, 255))
    image.save(dest)
    return dest


def join(
    files: list[Path | tuple[Path, float, float]],
    dest: Path,
    *,
    captions: list[str | None] | None = None,
    timeout_s: float = 900.0,
) -> Path:
    """영상들을 순서대로 이어 dest에 쓴다. (경로, 시작초, 끝초)로 주면 그 구간만 쓴다. ffmpeg가 없거나 실패하면 JoinError.

    captions는 files와 같은 순서로, 글자가 있는 구간만 좌상단에 그 글자를 얹는다.
    """
    exe = shutil.which("ffmpeg")
    if not exe:
        raise JoinError("ffmpeg가 없어 한 파일로 잇지 못했습니다. 컷별 파일은 그대로 내보냈습니다.")
    if not files:
        raise JoinError("이을 영상이 없습니다.")
    clips = []
    for part in files:
        path, start, end = (part if isinstance(part, tuple) else (part, None, None))
        clips.append({"path": path, **info(path), "audio": has_audio(path), "start": start, "end": end})
    tmp = dest.with_name(dest.stem + ".part" + dest.suffix)
    scratch = tempfile.TemporaryDirectory(prefix="shadow-join-")
    try:
        height = int(clips[0].get("height") or 816) // 2 * 2
        for index, (clip, text) in enumerate(zip(clips, captions or [])):
            if text:
                clip["caption_image"] = caption_image(text, height, Path(scratch.name) / f"caption{index}.png")
        done = subprocess.run(
            join_command(exe, clips, tmp),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        tmp.unlink(missing_ok=True)
        raise JoinError("한 파일로 잇는 데 너무 오래 걸려 그만두었습니다.") from None
    except OSError as error:
        raise JoinError(f"ffmpeg를 실행하지 못했습니다: {error}") from error
    finally:
        scratch.cleanup()
    if done.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise JoinError(f"한 파일로 잇지 못했습니다: {(done.stderr or '').strip()[-300:]}")
    tmp.replace(dest)
    return dest
