"""depth-your-3d 클라이언트: 업로드 → 작업 요청 → 상태 확인 → 결과 내려받기.

서버는 결과를 24시간 뒤 지우고 재시작하면 작업 목록을 잃으므로, 끝난 결과는 바로 내려받아 컷 폴더에 둔다.
"""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import Any

import httpx


class D3dError(RuntimeError):
    pass


OPERATIONS = {
    "upscale": {"label": "업스케일", "media": "image", "result_kind": "anchor_upscaled"},
    "denoise": {"label": "노이즈 제거", "media": "image", "result_kind": "anchor_clean"},
    "blockout": {"label": "블록아웃 변환", "media": "video", "result_kind": "blockout"},
}

UPSCALE_DEFAULTS = {"scale": 2, "mode": "anime", "backend": "ai", "denoise": "none", "image_format": "png"}
CLAY_DEFAULTS = {"mode": "head", "bg": "auto", "bg_mode": "overlay", "max_people": 2}
ALLOWED = {
    "upscale": {"scale", "mode", "backend", "denoise", "image_format", "image_quality"},
    # mask: PNG data URL(255 = 다시 그릴 곳, 0 = 원본 유지). 보호 마스크(protect.py)가 채운다.
    "denoise": {"denoise", "steps", "guidance", "feather", "seed", "prompt", "mask"},
    "blockout": {"mode", "smooth", "max_people", "hands", "bg", "bg_mode", "cuts"},
}


def job_body(operation: str, media_id: str, options: dict[str, Any] | None, status: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    """작업 종류별 요청 경로와 본문."""
    options = {k: v for k, v in (options or {}).items() if k in ALLOWED.get(operation, set()) and v is not None}
    if operation == "upscale":
        return "/api/upscale-jobs", {"media_id": media_id, **UPSCALE_DEFAULTS, **options}
    if operation == "denoise":
        # 서버에 기본값이 없는 필드라 /api/status가 알려 주는 기본값을 채워 보낸다.
        defaults = ((status or {}).get("cleanup") or {}).get("defaults") or {}
        body = {
            "media_id": media_id,
            "denoise": defaults.get("denoise", 0.18),
            "steps": defaults.get("steps", 20),
            "guidance": defaults.get("guidance", 3.5),
            "feather": defaults.get("feather", 12),
            "count": 1,
        }
        body.update(options)
        return "/api/cleanup-jobs", body
    if operation == "blockout":
        return "/api/clay-jobs", {"media_id": media_id, **CLAY_DEFAULTS, **options}
    raise D3dError(f"알 수 없는 전처리입니다: {operation}")


def pick_output(operation: str, outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """작업 결과 파일 가운데 다음 단계에 쓸 것."""
    if not outputs:
        raise D3dError("작업은 끝났지만 결과 파일이 없습니다.")
    if operation == "blockout":
        for wanted in ("_depth+clay", "_clay"):
            for item in outputs:
                if wanted in item["name"]:
                    return item
    return outputs[0]


class D3dClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30.0):
        if not base_url:
            raise D3dError("depth-your-3d 주소가 설정되지 않았습니다. 환경설정에서 입력해 주세요.")
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise D3dError(f"depth-your-3d에 연결하지 못했습니다 ({self.base_url}): {error}") from error
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = response.text[:200]
            raise D3dError(f"depth-your-3d 오류 {response.status_code}: {detail}")
        return response

    async def status(self) -> dict[str, Any]:
        return (await self._request("GET", "/api/status")).json()

    async def upload(self, path: Path) -> dict[str, Any]:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with path.open("rb") as handle:
            response = await self._request(
                "POST", "/api/media", files={"file": (path.name, handle, content_type)}, timeout=600.0
            )
        return response.json()

    async def media(self, media_id: str) -> dict[str, Any]:
        return (await self._request("GET", f"/api/media/{media_id}")).json()

    async def wait_media(self, media_id: str, *, timeout_s: float = 600.0, interval_s: float = 1.5) -> dict[str, Any]:
        waited = 0.0
        while True:
            media = await self.media(media_id)
            if media["status"] == "ready":
                return media
            if media["status"] == "error":
                raise D3dError(f"업로드한 파일을 준비하지 못했습니다: {media.get('error')}")
            if waited >= timeout_s:
                raise D3dError("업로드한 파일 준비가 너무 오래 걸립니다.")
            await asyncio.sleep(interval_s)
            waited += interval_s

    async def start(self, operation: str, media_id: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        status = await self.status() if operation == "denoise" else None
        path, body = job_body(operation, media_id, options, status)
        return (await self._request("POST", path, json=body)).json()

    async def job(self, job_id: str) -> dict[str, Any]:
        return (await self._request("GET", f"/api/jobs/{job_id}")).json()

    async def cancel(self, job_id: str) -> dict[str, Any]:
        return (await self._request("POST", f"/api/jobs/{job_id}/cancel")).json()

    async def download(self, job_id: str, name: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            async with self._client.stream("GET", f"/api/jobs/{job_id}/files/{name}", timeout=600.0) as response:
                if response.status_code >= 400:
                    raise D3dError(f"결과 파일을 받지 못했습니다 ({response.status_code}): {name}")
                with tmp.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)
        except httpx.HTTPError as error:
            raise D3dError(f"결과 파일을 받는 중 연결이 끊겼습니다: {error}") from error
        tmp.replace(dest)
        return dest
