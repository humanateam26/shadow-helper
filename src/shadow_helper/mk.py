"""master-keyframe 읽기 전용 클라이언트.

사내망의 다른 PC에서 부르므로 서버 본체에서만 허용되는 경로(영상 원본 폴더, 내부 에이전트)는 쓰지 않는다.
"""

from __future__ import annotations

from typing import Any

import httpx


class MkError(RuntimeError):
    pass


ANCHOR_LEVELS = {"qc": "QC 승인본", "retouch": "리터치본", "draft": "2D 초안"}


def pick_anchor(resources: dict[str, Any]) -> tuple[int | None, str]:
    """샷(variation)의 앵커샷으로 쓸 아티팩트를 고른다.

    QC 승인이 끝났으면 승인본, 아니면 리터치본, 그것도 없으면 2D 초안 순서로 내려간다.
    """
    if resources.get("workflow_status") == "APPROVED" and resources.get("current_qc_artifact_id"):
        return resources["current_qc_artifact_id"], "qc"
    if resources.get("current_retouch_artifact_id"):
        return resources["current_retouch_artifact_id"], "retouch"
    if resources.get("current_2d_artifact_id"):
        return resources["current_2d_artifact_id"], "draft"
    return None, ""


def source_video(resources: dict[str, Any]) -> dict[str, Any] | None:
    """업로드된 원본 영상(실사 촬영본) 가운데 현재 것."""
    videos = [a for a in resources.get("artifacts", []) if a.get("kind") == "SOURCE_VIDEO"]
    current = [a for a in videos if a.get("publication_status") == "CURRENT"]
    chosen = current or videos
    return chosen[-1] if chosen else None


def characters_for_cut(reference_payload: dict[str, Any], cut: int) -> list[dict[str, Any]]:
    """이 컷에 나오는 캐릭터의 레퍼런스 시트 목록.

    컷 범위가 등록돼 있으면 범위에 드는 캐릭터만, 없으면 연결된 캐릭터 전부를 돌려준다.
    """
    current = reference_payload.get("current") or {}
    snapshot = current.get("snapshot") or {}
    bindings = [b for b in snapshot.get("bindings", []) if b.get("status") == "RESOLVED" and b.get("relative_path")]
    ranges = snapshot.get("cut_ranges") or []
    if not ranges:
        return [{"character_id": b["character_id"], "relative_path": b["relative_path"], "in_range": None} for b in bindings]
    result = []
    seen = set()
    for item in ranges:
        start = item.get("start_cut")
        end = item.get("end_cut")
        if start is not None and cut < int(start):
            continue
        if end is not None and cut > int(end):
            continue
        key = (item.get("character_id"), item.get("relative_path"))
        if key in seen or not item.get("relative_path"):
            continue
        seen.add(key)
        result.append({"character_id": item.get("character_id"), "relative_path": item["relative_path"], "in_range": True})
    return result


class MkClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30.0):
        if not base_url:
            raise MkError("master-keyframe 주소가 설정되지 않았습니다. 환경설정에서 입력해 주세요.")
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _json(self, path: str, **params: Any) -> Any:
        try:
            response = await self._client.get(path, params=params or None)
        except httpx.HTTPError as error:
            raise MkError(f"master-keyframe에 연결하지 못했습니다 ({self.base_url}): {error}") from error
        if response.status_code == 404:
            raise MkError(f"master-keyframe에 없는 항목입니다: {path}")
        if response.status_code >= 400:
            raise MkError(f"master-keyframe 오류 {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError:
            raise MkError(f"master-keyframe API의 응답이 아닙니다 ({self.base_url}{path}). 주소와 포트를 확인해 주세요.") from None

    async def _bytes(self, path: str, **params: Any) -> tuple[bytes, str]:
        try:
            response = await self._client.get(path, params=params or None, timeout=120.0)
        except httpx.HTTPError as error:
            raise MkError(f"master-keyframe에서 파일을 받지 못했습니다: {error}") from error
        if response.status_code >= 400:
            raise MkError(f"master-keyframe 파일 오류 {response.status_code}: {path}")
        return response.content, response.headers.get("content-type", "application/octet-stream").split(";")[0]

    async def health(self) -> dict[str, Any]:
        """서버가 살아 있는지 본다.

        사내 서버는 화면 주소(포트 5173)로 알려져 있는데, 그 포트는 /api만 백엔드로 넘기고
        /health에는 화면 HTML을 돌려준다. 그럴 때는 실제로 쓰는 /api 경로로 확인한다.
        """
        try:
            return await self._json("/health")
        except MkError:
            await self._json("/api/v1/scenes")
            return {"status": "ok"}

    async def scenes(self) -> list[dict[str, Any]]:
        return await self._json("/api/v1/scenes")

    async def scene(self, code: str) -> dict[str, Any]:
        return await self._json(f"/api/v1/scenes/{code}")

    async def variation_resources(self, variation_id: str) -> dict[str, Any]:
        return await self._json(f"/api/v1/variations/{variation_id}/artifacts")

    async def artifact_content(self, artifact_id: int) -> tuple[bytes, str]:
        return await self._bytes(f"/api/v1/artifacts/{artifact_id}/content")

    async def artifact_preview(self, artifact_id: int) -> tuple[bytes, str]:
        """고르는 화면에 보여 줄 작은 그림. 미리보기 경로가 없거나 그림이 아니면 원본을 받는다."""
        try:
            content, media_type = await self._bytes(f"/api/v1/artifacts/{artifact_id}/preview")
            if media_type.startswith("image/"):
                return content, media_type
        except MkError:
            pass
        return await self.artifact_content(artifact_id)

    async def references(self, scene_code: str) -> dict[str, Any]:
        return await self._json(f"/api/v1/scenes/{scene_code}/references")

    async def reference_file(self, scene_code: str, relative_path: str, kind: str = "ch") -> tuple[bytes, str]:
        return await self._bytes(f"/api/v1/scenes/{scene_code}/references/file", relative_path=relative_path, kind=kind)

    async def shot_observation(self, variation_id: str) -> dict[str, Any] | None:
        """확정된 샷 관찰에서 컷 내용 요약만 꺼낸다. 시나리오 원문은 master-keyframe에 저장되지 않는다."""
        try:
            payload = await self._json(f"/api/v1/variations/{variation_id}/shot-observations")
        except MkError:
            return None
        current = payload.get("current_confirmed") or next(iter(payload.get("history") or []), None)
        if not current:
            return None
        observation = current.get("observation") or {}
        cut_context = observation.get("cut_context") or {}
        dramatic = observation.get("dramatic_context") or {}
        summary = {
            "target_summary": cut_context.get("target_summary"),
            "continuity_before": cut_context.get("continuity_before"),
            "continuity_after": cut_context.get("continuity_after"),
            "source_summary": dramatic.get("source_summary"),
            "confirmed": current.get("status") == "CONFIRMED",
        }
        return summary if any(v for k, v in summary.items() if k != "confirmed") else None
