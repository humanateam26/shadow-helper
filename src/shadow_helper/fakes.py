"""서비스 없이 앱을 돌려 보기 위한 가짜 연동. 데모 모드(--demo)와 테스트에서 쓴다.

응답 모양은 실제 서비스에서 확인한 것을 그대로 따른다:
master-keyframe과 depth-your-3d는 코드에서, Morphic은 실제 MCP 호출 결과에서 가져왔다.
"""

from __future__ import annotations

import asyncio
import json
import struct
import time
import uuid
import zlib
from pathlib import Path
from typing import Any

import httpx

from . import clis

ASSETS = Path(__file__).resolve().parent / "demo_assets"


def make_png(width: int, height: int, color: tuple[int, int, int], figure_x: float = 0.4, figure: tuple[int, int, int] = (232, 232, 228)) -> bytes:
    """단색 배경에 인물 자리 표시가 있는 PNG. 외부 라이브러리 없이 만든다."""
    ground = tuple(int(c * 0.72) for c in color)
    fx0, fx1 = int(width * figure_x), int(width * (figure_x + 0.11))
    fy0, fy1 = int(height * 0.3), int(height * 0.84)
    ground_y = int(height * 0.7)

    def row(y: int) -> bytes:
        base = bytes(ground if y >= ground_y else color)
        if fy0 <= y < fy1:
            return b"\x00" + base * fx0 + bytes(figure) * (fx1 - fx0) + base * (width - fx1)
        return b"\x00" + base * width

    raw = b"".join(row(y) for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def clip(name: str = "clip_color.mp4") -> bytes:
    return (ASSETS / name).read_bytes()


TONES = [(61, 90, 128), (122, 92, 62), (79, 111, 82), (107, 79, 122), (138, 75, 75), (64, 102, 107), (90, 95, 138), (111, 106, 62), (75, 106, 122)]

# 씬 → 컷 → 샷. 예시 데이터다.
SCENES = {
    "S12": {"title": "분장실", "cuts": [(1, "매니저가 들어온다", 6.0, ["A", "B", "C"]), (2, "거울 앞의 소라", 5.0, ["A"])]},
    "S17": {
        "title": "무대 뒤",
        "cuts": [
            (1, "복도를 걸어온다", 4.0, ["A"]),
            (2, "문 앞에서 멈춘다", 6.0, ["A"]),
            (3, "창가에서 돌아본다", 8.0, ["A"]),
            (4, "손을 가슴에 올린다", 5.0, ["A"]),
            (5, "둘이 마주 본다", 7.0, ["A", "B"]),
        ],
    },
}
CHARACTERS = {"S12": ["MANAGER", "SORA"], "S17": ["MINA", "JIHO"]}


def _variation_id(scene: str, cut: int, label: str) -> str:
    return f"{scene}-C{cut:02d}-{label}"


def mk_transport() -> httpx.MockTransport:
    artifacts: dict[int, dict[str, Any]] = {}

    def artifact_for(variation_id: str, kind: str) -> dict[str, Any]:
        number = zlib.crc32(f"{variation_id}:{kind}".encode()) % 900000 + 1000
        artifacts[number] = {"variation_id": variation_id, "kind": kind}
        return {
            "id": number,
            "variation_id": variation_id,
            "job_id": None,
            "kind": kind,
            "relative_path": f"{variation_id}/{kind}",
            "sha256": "0" * 64,
            "media_type": "video/mp4" if kind == "SOURCE_VIDEO" else "image/png",
            "byte_size": 0,
            "metadata": {},
            "origin": "DEMO",
            "publication_status": "CURRENT",
            "created_at": "2026-11-20T10:00:00+09:00",
        }

    def variation(scene: str, cut: int, label: str, seconds: float) -> dict[str, Any]:
        return {
            "id": _variation_id(scene, cut, label),
            "display_code": f"{cut}{label}",
            "label": label,
            "origin": "CONTI",
            "runtime_seconds": seconds,
            "camera_position": "눈높이, 정면 약간 왼쪽",
            "lens": "50mm",
            "shot_size": "미디엄 클로즈업",
            "movement": "느린 푸시인",
            "directing_point": "돌아보기 전에 반 박자 멈춤",
            "workflow_status": "APPROVED",
            "dof": "얕음",
            "primary_focus": "인물 눈",
            "focus_planes": None,
            "focus_transition": None,
            "focus_purpose": None,
        }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "database": "ready"})
        if path == "/api/v1/scenes":
            return httpx.Response(200, json=[{"code": code, "title": scene["title"]} for code, scene in SCENES.items()])
        parts = path.strip("/").split("/")
        if parts[:3] == ["api", "v1", "scenes"] and len(parts) == 4:
            scene = SCENES.get(parts[3])
            if not scene:
                return httpx.Response(404, json={"detail": "not found"})
            cuts = []
            for number, title, seconds, labels in scene["cuts"]:
                each = round(seconds / len(labels), 2)
                cuts.append(
                    {
                        "number": number,
                        "title": title,
                        "runtime_seconds": seconds,
                        "has_conti_changes": False,
                        "removed_from_conti": False,
                        "view_order": None,
                        "variations": [variation(parts[3], number, label, each) for label in labels],
                    }
                )
            return httpx.Response(200, json={"code": parts[3], "title": scene["title"], "cuts": cuts})
        if parts[:3] == ["api", "v1", "variations"] and parts[-1] == "artifacts":
            variation_id = parts[3]
            anchor = artifact_for(variation_id, "QC_APPROVED")
            video = artifact_for(variation_id, "SOURCE_VIDEO")
            return httpx.Response(
                200,
                json={
                    "variation_id": variation_id,
                    "workflow_status": "APPROVED",
                    "current_2d_artifact_id": None,
                    "current_retouch_artifact_id": None,
                    "current_qc_artifact_id": anchor["id"],
                    "artifacts": [anchor, video],
                },
            )
        if parts[:3] == ["api", "v1", "variations"] and parts[-1] == "shot-observations":
            body = {
                "variation_id": parts[3],
                "current_confirmed": {
                    "status": "CONFIRMED",
                    "observation": {
                        "cut_context": {"target_summary": "인물이 창가에서 돌아보며 놀란다.", "continuity_before": "복도에서 소리를 듣는다.", "continuity_after": "상대에게 다가간다."},
                        "dramatic_context": {"source_summary": "오래 기다린 사람이 나타난 순간."},
                    },
                },
                "history": [],
            }
            return httpx.Response(200, json=body)
        if parts[:3] == ["api", "v1", "artifacts"] and parts[-1] == "content":
            info = artifacts.get(int(parts[3]))
            if not info:
                return httpx.Response(404, json={"detail": "not found"})
            if info["kind"] == "SOURCE_VIDEO":
                return httpx.Response(200, content=clip("clip_color.mp4"), headers={"content-type": "video/mp4"})
            index = zlib.crc32(info["variation_id"].encode()) % len(TONES)
            png = make_png(1280, 548, TONES[index], 0.2 + (index % 5) * 0.12)
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        if parts[:3] == ["api", "v1", "scenes"] and parts[-1] == "references":
            names = CHARACTERS.get(parts[3], [])
            snapshot = {
                "bindings": [{"character_id": n, "status": "RESOLVED", "relative_path": f"ch/{n}.png"} for n in names],
                "cut_ranges": [{"character_id": n, "relative_path": f"ch/{n}.png", "start_cut": 1} for n in names],
            }
            return httpx.Response(200, json={"cut_numbers": [], "current": {"id": 1, "version": 1, "snapshot": snapshot}, "variations": []})
        if parts[:3] == ["api", "v1", "scenes"] and parts[-2:] == ["references", "file"]:
            return httpx.Response(200, content=make_png(768, 768, (58, 61, 66), 0.44), headers={"content-type": "image/png"})
        return httpx.Response(404, json={"detail": "Not Found"})

    return httpx.MockTransport(handler)


def d3d_transport(steps: int = 4) -> httpx.MockTransport:
    """작업 상태를 물어볼 때마다 조금씩 진행되는 가짜 depth-your-3d."""
    media: dict[str, dict[str, Any]] = {}
    jobs: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        parts = path.strip("/").split("/")
        if path == "/api/status":
            return httpx.Response(
                200,
                json={
                    "gpu": "DEMO GPU",
                    "queue": sum(1 for j in jobs.values() if j["status"] in ("queued", "running")),
                    "upscale": {"realesrgan": True, "rife": True, "max_side": 8192},
                    "cleanup": {"available": True, "reason": None, "defaults": {"denoise": 0.18, "steps": 20, "guidance": 3.5, "feather": 12}},
                    "clay": {"available": True, "reason": None, "max_frames": 3000},
                },
            )
        if path == "/api/media" and request.method == "POST":
            body = request.read()
            is_video = b".mp4" in body[:400] or b"video/" in body[:400]
            media_id = uuid.uuid4().hex
            entry: dict[str, Any] = {"id": media_id, "name": "upload", "status": "ready", "error": None, "kind": "video" if is_video else "image"}
            if is_video:
                entry.update({"width": 640, "height": 274, "fps": 24.0, "fps_str": "24/1", "duration": 4.0, "has_audio": False, "frames": 96, "cuts": []})
            else:
                entry.update({"width": 1280, "height": 548, "has_alpha": False})
            media[media_id] = entry
            return httpx.Response(200, json={**entry, "status": "preparing"})
        if parts[:2] == ["api", "media"] and len(parts) == 3:
            entry = media.get(parts[2])
            return httpx.Response(200, json=entry) if entry else httpx.Response(404, json={"detail": "파일을 찾을 수 없습니다 (만료되었을 수 있습니다)."})
        if request.method == "POST" and path in ("/api/upscale-jobs", "/api/cleanup-jobs", "/api/clay-jobs"):
            body = json.loads(request.read() or b"{}")
            source = media.get(body.get("media_id", ""))
            if not source:
                return httpx.Response(404, json={"detail": "파일을 찾을 수 없습니다 (만료되었을 수 있습니다)."})
            kind = {"/api/upscale-jobs": "upscale", "/api/cleanup-jobs": "cleanup", "/api/clay-jobs": "clay"}[path]
            if (kind == "clay") != (source["kind"] == "video"):
                return httpx.Response(400, json={"detail": "파일 종류가 맞지 않습니다."})
            job_id = uuid.uuid4().hex
            jobs[job_id] = {
                "id": job_id,
                "media_id": source["id"],
                "media_name": source["name"],
                "status": "queued",
                "progress": 0.0,
                "stage": "대기",
                "position": 1,
                "error": None,
                "outputs": [],
                "lane": "gpu",
                "kind": kind,
                "created": time.time(),
                "started": None,
                "finished": None,
                "_ticks": 0,
                "_scale": body.get("scale", 2),
            }
            return httpx.Response(200, json=_public(jobs[job_id]))
        if parts[:2] == ["api", "jobs"] and len(parts) == 3:
            job = jobs.get(parts[2])
            if not job:
                return httpx.Response(404, json={"detail": "작업을 찾을 수 없습니다."})
            if job["status"] in ("queued", "running"):
                job["_ticks"] += 1
                job["status"], job["position"] = "running", 0
                job["progress"] = min(1.0, job["_ticks"] / steps)
                job["stage"] = {"upscale": "업스케일", "cleanup": "얼룩 정리", "clay": "클레이 변환"}[job["kind"]]
                if job["_ticks"] >= steps:
                    job["status"], job["progress"], job["stage"] = "done", 1.0, "완료"
                    if job["kind"] == "clay":
                        names = ["upload_depth.mp4", "upload_depth+clay.mp4"]
                    elif job["kind"] == "upscale":
                        names = [f"upload_upscaled_{job['_scale']}x.png"]
                    else:
                        names = ["upload_clean_d18_seed1.png"]
                    job["outputs"] = [{"name": n, "label": n, "size": 1} for n in names]
            return httpx.Response(200, json=_public(job))
        if parts[:2] == ["api", "jobs"] and len(parts) == 5 and parts[3] == "files":
            job = jobs.get(parts[2])
            if not job or job["status"] != "done":
                return httpx.Response(404, json={"detail": "Not Found"})
            if job["kind"] == "clay":
                return httpx.Response(200, content=clip("clip_gray.mp4"), headers={"content-type": "video/mp4"})
            scale = job["_scale"] if job["kind"] == "upscale" else 2
            return httpx.Response(200, content=make_png(1280 * scale, 548 * scale, TONES[2], 0.4), headers={"content-type": "image/png"})
        return httpx.Response(404, json={"detail": "Not Found"})

    return httpx.MockTransport(handler)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in job.items() if not k.startswith("_")}


class FakeMorphic:
    """Morphic 자리를 대신한다. 크레딧은 실제 단가 계산을 그대로 쓴다."""

    def __init__(self, polls: int = 2, fail: bool = False, delay_s: float = 0.0):
        self.polls = polls
        self.fail = fail
        self.delay_s = delay_s  # 데모에서 생성이 걸리는 것처럼 보이게 하는 대기
        self.logged_in = True
        self.uploads: list[dict[str, Any]] = []
        self.generations: dict[str, dict[str, Any]] = {}
        self.projects = [
            {"id": "019fcfcc-0000-7000-8000-00000000000a", "name": "작업자 A", "status": "active", "updated_at": "2026-11-23T15:43:21Z"},
            {"id": "019fcfcc-0000-7000-8000-0000000000a2", "name": "작업자 A_test", "status": "active", "updated_at": "2026-11-20T04:35:47Z"},
            {"id": "019fcfcc-0000-7000-8000-00000000000b", "name": "작업자 B", "status": "active", "updated_at": "2026-11-23T10:46:48Z"},
            {"id": "019fcfcc-0000-7000-8000-00000000000c", "name": "작업자 C", "status": "active", "updated_at": "2026-11-19T07:06:52Z"},
        ]

    def status(self) -> dict[str, Any]:
        return {"configured": True, "logged_in": self.logged_in, "login_in_progress": False, "login_url": None, "login_error": None, "demo": True}

    async def start_login(self) -> dict[str, Any]:
        self.logged_in = True
        return self.status()

    def finish_login(self, code: str, state: str | None) -> bool:
        return True

    def logout(self) -> None:
        self.logged_in = False

    async def list_projects(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        self._require()
        needle = query.strip().lower()
        return [dict(p) for p in self.projects if needle in p["name"].lower()][:limit]

    def _require(self) -> None:
        if not self.logged_in:
            from .morphic import NeedsLogin

            raise NeedsLogin()

    async def upload(self, path: Path, name: str, project_id: str) -> dict[str, Any]:
        self._require()
        asset = {"id": str(uuid.uuid4()), "name": name, "project_id": project_id, "size_bytes": path.stat().st_size}
        self.uploads.append(asset)
        return asset

    async def generate_video(self, **kwargs: Any) -> dict[str, Any]:
        self._require()
        generation_id = str(uuid.uuid4())
        self.generations[generation_id] = {"request": kwargs, "polls": 0}
        return {"generation_id": generation_id, "estimated_credits": None, "raw": {}}

    async def wait(self, generation_ids: list[str], wait_seconds: int = 30) -> list[dict[str, Any]]:
        states = []
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        for generation_id in generation_ids:
            entry = self.generations[generation_id]
            entry["polls"] += 1
            if entry["polls"] < self.polls:
                states.append({"generation_id": generation_id, "status": "in_progress", "error_message": None, "credits_charged": None, "assets": []})
            elif self.fail:
                states.append({"generation_id": generation_id, "status": "failed", "error_message": "모델이 요청을 처리하지 못했습니다.", "credits_charged": 0, "assets": []})
            else:
                asset = {"id": str(uuid.uuid4()), "type": "video", "url": "demo://clip", "studio_url": None}
                states.append({"generation_id": generation_id, "status": "succeeded", "error_message": None, "credits_charged": None, "assets": [asset]})
        return states

    async def call(self, tool: str, arguments: dict[str, Any], **_: Any) -> dict[str, Any]:
        if tool == "get_generation_status":
            from . import pricing

            request = self.generations[arguments["generation_id"]]["request"]
            videos = [4.0] * len(request.get("video_asset_ids") or [])
            charged = pricing.estimate(request["resolution"], request["seconds"], videos)["total"]
            return {"status": "succeeded", "credits_charged": charged}
        return {}

    async def download(self, url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(clip("clip_color.mp4"))
        return dest


DEMO_OUTPUT = """### 설정
- 방식: 참조 첨부 · 화면비: 21:9 · 길이: {seconds}s · 오디오: on
- 가정: 데모 모드의 예시 프롬프트입니다. 실제 CLI는 실행하지 않았습니다.

### Full Prompt (EN)
```text
{lead} Reference-to-video. 2D animation, 21:9 ultra-wide frame, {seconds} seconds. Normal human eyes; no glowing eyes.

Acting: she turns from the window with a clear anticipation beat, holds for half a second, then her eyes widen. {hand}

Overall requirements: Keep the 21:9 ultra-wide composition throughout. No subtitles, no on-screen text.
```

### 요약 프롬프트 (KO)
```text
앵커샷 화풍과 캐릭터 시트의 정체성을 유지. 돌아보기 전에 예비 동작을 넣고 반 박자 멈춘 뒤 눈이 커짐. {hand_ko}
```
"""


def demo_cli_runner(cli: str, prompt: str, **_: Any) -> clis.RunResult:
    """데모 모드에서 CLI 대신 쓰는 것. 요청문을 보고 형식만 맞춘 예시를 돌려준다."""
    time.sleep(1.2)
    revised = "## 수정 작업" in prompt
    seconds = 8
    for line in prompt.splitlines():
        if "생성 길이" in line:
            digits = "".join(ch for ch in line.split("생성 길이")[1] if ch.isdigit())
            seconds = int(digits or 8)
    lead = "@video1 drives motion, timing and camera. @image1 is the first frame and the style master." if "@video1" in prompt else "@image1 is the first frame."
    text = DEMO_OUTPUT.format(
        seconds=seconds,
        lead=lead,
        hand="Her hand snaps up to her chest on the beat, then settles." if revised else "Her hand rises slowly to her chest.",
        hand_ko="손은 박자에 맞춰 빠르게 올린 뒤 멈춤." if revised else "손은 천천히 가슴으로 올림.",
    )
    return clis.RunResult(text=text, elapsed_s=1.2, command=[cli, "(demo)"])
