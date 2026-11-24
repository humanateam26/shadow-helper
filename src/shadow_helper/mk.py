"""master-keyframe 읽기 전용 클라이언트.

사내망의 다른 PC에서 부르므로 서버 본체에서만 허용되는 경로(영상 원본 폴더, 내부 에이전트)는 쓰지 않는다.
"""

from __future__ import annotations

import re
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


_CODE = re.compile(r"^S\d+[A-Z]?-C\d+-(.+)$")


def shot_label(variation: dict[str, Any]) -> str:
    """샷의 짧은 이름. 콘티 샷은 label(A, B…), 수동으로 추가한 샷은 label이 없어 display_code의 끝(EX-1…)을 쓴다.

    EX-n은 master-keyframe이 컷 안 위치로 매번 다시 매기는 번호라서, 수동 샷을 끼우거나 지우면 바뀐다.
    같은 샷인지는 이름이 아니라 variation id로 가린다(service._remote_labels).
    """
    if variation.get("label"):
        return str(variation["label"])
    code = str(variation.get("display_code") or "")
    match = _CODE.match(code)
    return match.group(1) if match else code or str(variation["id"])


def id_tail(variation: dict[str, Any]) -> str:
    """variation id에서 씬·컷 앞부분을 뗀 것(S02-C02-MD89842 → MD89842). 바뀌지 않는다."""
    match = _CODE.match(str(variation["id"]))
    return match.group(1) if match else str(variation["id"])


def _range_check(reference_payload: dict[str, Any], cut: int) -> tuple[list[str], Any]:
    """이 컷의 샷 이름 목록과, 범위 규칙 하나가 이 컷의 몇 번째 샷을 덮는지 보는 함수.

    범위는 (start_cut, start_variation) ~ (end_cut, end_variation)이고 variation이 없으면 컷 전체다(master-keyframe의
    reference_ranges·reference_props와 같다). 샷 위치는 master-keyframe이 주는 컷 표시 순서이고, 경계 값은
    콘티 샷이면 label, 수동 샷이면 variation id다(reference_api._with_variations의 bound).
    """
    cards = [v for v in reference_payload.get("variations") or [] if v.get("cut_number") is not None]
    position: dict[tuple[int, str], int] = {}
    counts: dict[int, int] = {}
    for card in cards:
        number = int(card["cut_number"])
        index = counts.get(number, 0)
        counts[number] = index + 1
        for key in (card.get("bound"), card.get("label"), card.get("id")):
            if key:
                position.setdefault((number, str(key)), index)
    shots = [shot_label(c) for c in cards if int(c["cut_number"]) == cut] or [""]
    inf = float("inf")

    def covers(rule: dict[str, Any], index: int) -> bool:
        start_cut, end_cut = int(rule["start_cut"]), rule.get("end_cut")
        start = (start_cut, position.get((start_cut, str(rule["start_variation"])), -1) if rule.get("start_variation") else -1)
        end = (
            (int(end_cut), position.get((int(end_cut), str(rule["end_variation"])), inf) if rule.get("end_variation") else inf)
            if end_cut is not None
            else (inf, inf)
        )
        return start <= (cut, index) <= end

    return shots, covers


def props_for_cut(reference_payload: dict[str, Any], cut: int) -> list[dict[str, Any]]:
    """씬에 등록된 소품·배경 레퍼런스 전부. 컷 범위로 거르지 않는다.

    배경이나 소품이 master-keyframe 범위와 다르게 쓰일 수 있어서(작업자 판단, 2026-11-24) 모두 받아 두고 켜는 것은
    작업자가 정한다. suggested_shots는 master-keyframe 범위가 이 컷에서 덮는 샷이다(고를 때 참고만 한다).
    """
    snapshot = (reference_payload.get("current") or {}).get("snapshot") or {}
    shots, covers = _range_check(reference_payload, cut)
    result = []
    for kind, items, id_key in (("prop", snapshot.get("props") or [], "prop_id"), ("background", snapshot.get("backgrounds") or [], "background_id")):
        for item in items:
            if not item.get("relative_path"):
                continue
            hit = [label for index, label in enumerate(shots) if any(covers(r, index) for r in item.get("ranges") or [] if r.get("start_cut") is not None)]
            result.append(
                {
                    "kind": kind,
                    "id": item.get(id_key),
                    "label": item.get("label") or item.get(id_key),
                    "description": item.get("description") or "",
                    "relative_path": item["relative_path"],
                    "owner_character_id": item.get("owner_character_id"),
                    "attach_point": item.get("attach_point"),
                    "mode": item.get("mode"),
                    "suggested_shots": hit,
                    "suggested_all": bool(hit) and len(hit) == len(shots),
                }
            )
    return result


def characters_for_cut(reference_payload: dict[str, Any], cut: int) -> list[dict[str, Any]]:
    """이 컷에 쓸 캐릭터 레퍼런스 시트 목록.

    master-keyframe의 규칙(reference_ranges.effective_snapshot)을 따른다: 씬에 연결된 캐릭터는 모두 나오고,
    컷 범위(cut_ranges)는 그 범위 안에서 그 캐릭터의 시트를 다른 그림으로 바꾸는 규칙이다(의상이 바뀌는 경우).
    범위의 경계는 샷까지 내려갈 수 있어서(start_variation, end_variation), 한 컷 안에서 시트가 바뀌면
    두 시트를 다 주고 각각 어느 샷에 쓰는지(shots)를 적는다.

    in_range가 True면 범위 규칙으로 정해진 시트, None이면 기본 연결 시트다.
    """
    snapshot = (reference_payload.get("current") or {}).get("snapshot") or {}
    rules = [r for r in snapshot.get("cut_ranges") or [] if r.get("relative_path") and r.get("character_id")]
    defaults = {
        b["character_id"]: b["relative_path"]
        for b in snapshot.get("bindings", [])
        if b.get("status") == "RESOLVED" and b.get("relative_path")
    }
    shots, covers = _range_check(reference_payload, cut)

    used: dict[tuple[str, str], dict[str, Any]] = {}
    for character_id in list(defaults) + [r["character_id"] for r in rules if r["character_id"] not in defaults]:
        own_rules = [r for r in rules if r["character_id"] == character_id]
        for index, label in enumerate(shots):
            rule = next((r for r in own_rules if covers(r, index)), None)
            path = rule["relative_path"] if rule else defaults.get(character_id)
            if not path:
                continue
            entry = used.setdefault(
                (character_id, path),
                {"character_id": character_id, "relative_path": path, "in_range": True if rule else None, "shots": []},
            )
            entry["shots"].append(label)
    names = {s.get("character_id"): next(iter(s.get("aliases") or []), None) for s in snapshot.get("specs") or []}
    result = []
    for entry in used.values():
        entry["name"] = names.get(entry["character_id"])
        # 컷의 모든 샷에 같은 시트를 쓰면 샷을 적지 않는다.
        if len(entry["shots"]) == len(shots):
            entry["shots"] = None
        result.append(entry)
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
        # bindings는 화면 속 인물(P1, P2…)을 씬의 캐릭터 ID에 잇는다. 이 샷에 누가 나오는지는 여기서만 알 수 있다.
        # 얼굴을 알아볼 수 없는 인물은 NOT_OBSERVABLE로 묶여 있다(캐릭터가 아니다. master-keyframe도 이렇게 뺀다).
        bindings = observation.get("bindings") or {}
        values = bindings.values() if isinstance(bindings, dict) else []
        characters = list(dict.fromkeys(str(c) for c in values if c and c != "NOT_OBSERVABLE"))
        summary = {
            "target_summary": cut_context.get("target_summary"),
            "continuity_before": cut_context.get("continuity_before"),
            "continuity_after": cut_context.get("continuity_after"),
            "source_summary": dramatic.get("source_summary"),
            "characters": characters,
            "confirmed": current.get("status") == "CONFIRMED",
        }
        return summary if any(v for k, v in summary.items() if k != "confirmed") else None
