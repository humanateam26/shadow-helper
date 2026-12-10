"""코어. 앱 화면(REST)과 에이전트 도구(MCP)가 모두 이 클래스 하나를 거친다.

그래서 어느 쪽에서 무엇을 하든 같은 기록에 쌓이고, 다른 쪽에서 바로 보인다.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

from . import clis, d3d, media, mk, morphic, paths, ports, premiere, pricing, prompts, scenario, structure, takecheck, team
from .settings import EFFORTS, Settings
from .store import RUNNING, Store, cut_label, cut_number, now_iso, summarize, take_credits

FINAL = ("done", "failed", "cancelled")


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400, **extra: Any):
        super().__init__(message)
        self.status = status
        self.extra = extra




def _image_mark(path: Path) -> str:
    """같은 이름으로 다시 받거나 전처리 결과로 바뀐 이미지를 알아보는 표시(크기-수정 시각)."""
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    return f"{stat.st_size}-{stat.st_mtime_ns}"


class Service:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        port: int = 8765,
        mk_transport: httpx.AsyncBaseTransport | None = None,
        d3d_transport: httpx.AsyncBaseTransport | None = None,
        morphic_client: Any = None,
        cli_runner: Callable[..., clis.RunResult] | None = None,
        poll_interval_s: float = 2.0,
    ):
        self.settings = settings or Settings()
        self.port = port
        self.store = Store(self.settings.work_dir)
        self._mk_transport = mk_transport
        self._d3d_transport = d3d_transport
        self.morphic = morphic_client or morphic.Morphic(
            self.settings.morphic_client_id_url, lambda: self.port
        )
        self._cli_runner = cli_runner or clis.run
        self._poll = poll_interval_s
        team.sync_skills()  # 켤 때 한 번, 바뀐 스킬만 팀 폴더에서 받는다(못 읽으면 마지막 사본)
        self._activities: dict[str, dict[str, Any]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._cli_cache: tuple[float, list[dict]] | None = None
        self._cli_tests: dict[str, dict] = {}
        self._scene_cache: dict[str, tuple[float, dict]] = {}

    # 공통 -------------------------------------------------------------------
    def _mk(self) -> mk.MkClient:
        try:
            return mk.MkClient(self.settings.get("mk_url"), transport=self._mk_transport)
        except mk.MkError as error:
            raise ServiceError(str(error), 409) from error

    def _d3d(self) -> d3d.D3dClient:
        try:
            return d3d.D3dClient(self.settings.get("d3d_url"), transport=self._d3d_transport)
        except d3d.D3dError as error:
            raise ServiceError(str(error), 409) from error

    def _activity(self, kind: str, scene: str, cut: int | str, title: str) -> dict[str, Any]:
        activity = {
            "id": uuid.uuid4().hex[:10],
            "kind": kind,
            "scene": scene,
            "cut": cut_label(cut),
            "title": title,
            "status": "running",
            "stage": "",
            "progress": None,
            "error": None,
            "started_at": now_iso(),
            "finished_at": None,
        }
        self._activities[activity["id"]] = activity
        if len(self._activities) > 80:
            for key in list(self._activities)[: len(self._activities) - 80]:
                if self._activities[key]["status"] != "running":
                    self._activities.pop(key, None)
        return activity

    def _spawn(self, activity: dict[str, Any], work: Callable[[], Any]) -> None:
        async def runner() -> None:
            try:
                await work()
                activity["status"] = "done"
            except Exception as error:  # 배경 작업의 실패는 기록으로 남기고 앱은 계속 돈다
                activity["status"] = "error"
                activity["error"] = str(error)
            finally:
                activity["finished_at"] = now_iso()

        task = asyncio.create_task(runner())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def activities(self, scene: str | None = None, cut: int | str | None = None) -> list[dict[str, Any]]:
        items = list(self._activities.values())
        if scene is not None:
            items = [a for a in items if a["scene"] == scene]
        if cut is not None:
            items = [a for a in items if a["cut"] == cut_label(cut)]
        return sorted(items, key=lambda a: a["started_at"], reverse=True)

    def _busy(self, scene: str, label: str) -> bool:
        """이 컷에서 프롬프트 초안을 쓰는 중인지. 생성·완성·전처리는 기록(테이크·입력의 상태)으로 따로 보인다."""
        return any(
            a["status"] == "running" and a["kind"] == "draft" and a["scene"] == scene and a["cut"] == label for a in self._activities.values()
        )

    async def wait_idle(self, timeout_s: float = 60.0) -> None:
        """테스트용: 배경 작업이 모두 끝날 때까지 기다린다."""
        deadline = time.monotonic() + timeout_s
        while self._tasks and time.monotonic() < deadline:
            await asyncio.sleep(0.02)

    # 씬과 컷 ----------------------------------------------------------------
    async def _mk_scene(self, code: str, *, fresh: bool = False) -> dict[str, Any] | None:
        if not self.settings.get("mk_url"):
            return None
        cached = self._scene_cache.get(code)
        if cached and not fresh and time.monotonic() - cached[0] < 60:
            return cached[1]
        client = self._mk()
        try:
            detail = await client.scene(code)
        finally:
            await client.aclose()
        self._scene_cache[code] = (time.monotonic(), detail)
        return detail

    async def scenes(self) -> dict[str, Any]:
        local: dict[str, list[dict]] = {scene: self.store.list_cuts(scene) for scene in self.store.list_scenes()}
        remote: list[dict[str, Any]] = []
        source = {"ok": False, "error": None, "configured": bool(self.settings.get("mk_url"))}
        if source["configured"]:
            client = self._mk()
            try:
                remote = await client.scenes()
                source["ok"] = True
            except mk.MkError as error:
                source["error"] = str(error)
            finally:
                await client.aclose()
        codes = list(dict.fromkeys([s["code"] for s in remote] + list(local)))
        titles = {s["code"]: s.get("title") or "" for s in remote}
        scenes = []
        for code in codes:
            cuts = local.get(code, [])
            scenes.append(
                {
                    "code": code,
                    "title": titles.get(code, ""),
                    "worked": len(cuts),
                    "picked": sum(1 for c in cuts if c.get("picked")),
                    "in_master_keyframe": code in titles,
                }
            )
        return {"scenes": scenes, "master_keyframe": source}

    async def cuts(self, scene: str) -> dict[str, Any]:
        records = {c["cut"]: c for c in self.store.list_cuts(scene)}
        remote_cuts: list[dict[str, Any]] = []
        source = {"ok": False, "error": None, "configured": bool(self.settings.get("mk_url"))}
        title = ""
        if source["configured"]:
            try:
                detail = await self._mk_scene(scene)
                remote_cuts = (detail or {}).get("cuts", [])
                title = (detail or {}).get("title") or ""
                source["ok"] = True
            except (mk.MkError, ServiceError) as error:
                source["error"] = str(error)
        numbers = sorted({int(c["number"]) for c in remote_cuts} | set(records))
        by_number = {int(c["number"]): c for c in remote_cuts}
        covered, whole = structure.scene_coverage(list(records.values()))
        known = self._known_variations(records.values())
        cuts = []
        for number in numbers:
            record = records.get(number) or self.store.load(scene, number)
            busy = self._busy(scene, record["label"])
            summary = summarize(record, busy=busy)
            remote = by_number.get(number)
            if remote:
                summary["title"] = summary["title"] or remote.get("title") or ""
                summary["runtime_seconds"] = summary["runtime_seconds"] or remote.get("runtime_seconds")
                summary["shot_count"] = len(remote.get("variations", []))
                summary["removed_from_conti"] = bool(remote.get("removed_from_conti"))
                labels = self._remote_labels(number, self._ordered_variations(remote), known)
            else:
                labels = [structure.origin_of(record, s)[1] for s in record["shots"] if structure.is_own(record, s)]
            # 샷마다 어느 테이크로 채택됐는지. 다른 컷의 작업에 묶여 채택된 샷도 여기서 보인다.
            summary["shots"] = [{"label": label, "by": covered.get((number, label), [])} for label in labels]
            done = sum(1 for shot in summary["shots"] if shot["by"])
            if labels and number not in whole:
                if done == len(labels):
                    summary.update({"group": "picked", "status": "채택"})
                    summary["steps"]["pick"] = "picked"
                else:
                    base = summarize({**record, "picked": []}, busy=busy)
                    summary.update({"group": base["group"], "status": base["status"]})
                    summary["steps"]["pick"] = "partial" if done else "none"
                    if done and base["group"] not in ("running", "fail"):
                        summary.update({"group": "partial", "status": f"일부 채택 {done}/{len(labels)}"})
            summary["thumb_url"] = self._thumb_url(record, summary)
            cuts.append(summary)
        counts: dict[str, int] = {}
        for item in cuts:
            counts[item["group"]] = counts.get(item["group"], 0) + 1
        return {"scene": scene, "title": title, "cuts": cuts, "counts": counts, "master_keyframe": source, "scenario": self.scene_scenario(scene)}

    @staticmethod
    def _known_variations(records: Any) -> dict[str, structure.Key]:
        """이 PC 기록에 이미 들어온 master-keyframe 샷: variation id → (원래 컷, 이 앱에서 쓰는 이름)."""
        known: dict[str, structure.Key] = {}
        for record in records:
            for shot in record.get("shots") or []:
                variation_id = (shot.get("origin") or {}).get("variation_id") or (shot.get("variation_id") if structure.is_own(record, shot) else None)
                if variation_id:
                    known.setdefault(variation_id, structure.origin_of(record, shot))
        return known

    @staticmethod
    def _remote_labels(number: int, variations: list[dict[str, Any]], known: dict[str, structure.Key]) -> list[str]:
        """master-keyframe 샷마다 이 앱에서 쓸 이름.

        한 번 기록에 들어온 샷은 그때 정한 이름을 계속 쓴다. 입력·테이크·채택이 이 이름으로 묶여 있고,
        수동 샷의 EX-n은 master-keyframe에서 다른 수동 샷을 끼우거나 지우면 바뀌기 때문이다.
        새 샷의 이름이 이미 쓰는 이름과 겹치면(번호가 밀린 경우) variation id 끝부분을 이름으로 쓴다.
        """
        taken = {label for cut, label in known.values() if cut == number}
        labels: list[str] = []
        for variation in variations:
            hit = known.get(variation["id"])
            if hit and hit[0] == number:
                labels.append(hit[1])
                continue
            label = mk.shot_label(variation)
            if label in taken or label in labels:
                label = mk.id_tail(variation)
            labels.append(label)
        return labels

    @staticmethod
    def _ordered_variations(remote: dict[str, Any]) -> list[dict[str, Any]]:
        variations = list(remote.get("variations", []))
        order = remote.get("view_order") or []
        variations.sort(key=lambda v: order.index(v["id"]) if v["id"] in order else len(order))
        return variations

    def _shot_thumb(self, record: dict[str, Any], label: str) -> str | None:
        """샷을 대표하는 그림: 지금 쓰는 앵커샷, 없으면 가장 나중에 들어온 앵커샷."""
        anchors = [
            i for i in record["inputs"]
            if i.get("shot") == label and i["kind"] in prompts.ANCHOR_KINDS and i.get("file") and i.get("status") == "ready"
        ]
        best = next((i for i in reversed(anchors) if i.get("use")), anchors[-1] if anchors else None)
        return self._file_url(record["scene"], record["label"], best["file"]) if best else None

    async def scene_shots(self, scene: str) -> dict[str, Any]:
        """씬의 컷과 샷을 그림과 함께 준다. 다른 컷의 샷을 가져올 때 보고 고르기 위한 목록이다."""
        records = {c["cut"]: c for c in self.store.list_cuts(scene)}
        remote_cuts: list[dict[str, Any]] = []
        if self.settings.get("mk_url"):
            try:
                remote_cuts = ((await self._mk_scene(scene)) or {}).get("cuts", [])
            except (mk.MkError, ServiceError):
                remote_cuts = []
        by_number = {int(c["number"]): c for c in remote_cuts}
        known = self._known_variations(records.values())
        cuts = []
        for number in sorted(set(by_number) | set(records)):
            record, remote = records.get(number), by_number.get(number)
            shots = []
            if remote:
                variations = self._ordered_variations(remote)
                for variation, label in zip(variations, self._remote_labels(number, variations, known)):
                    own = next((s for s in record["shots"] if structure.is_own(record, s) and structure.origin_of(record, s)[1] == label), None) if record else None
                    local = self._shot_thumb(record, own["label"]) if own else None
                    shots.append(
                        {
                            "label": label,
                            # 아직 자료를 받지 않은 컷은 master-keyframe에서 그림만 받아 보여 준다.
                            "thumb_url": local or f"/api/scenes/{scene}/cuts/{number}/thumb?shot={quote(label)}",
                            "seconds": variation.get("runtime_seconds"),
                            "shot_size": variation.get("shot_size"),
                        }
                    )
            elif record:
                for shot in record["shots"]:
                    if structure.is_own(record, shot):
                        shots.append({"label": shot["label"], "thumb_url": self._shot_thumb(record, shot["label"]), "seconds": shot.get("runtime_seconds"), "shot_size": shot.get("shot_size")})
            if shots:
                title = (record or {}).get("title") or (remote or {}).get("title") or ""
                cuts.append({"cut": number, "label": cut_label(number), "title": title, "shots": shots})
        return {"scene": scene, "cuts": cuts}

    async def shot_thumb(self, scene: str, cut: int | str, label: str) -> Path:
        """아직 자료를 받지 않은 컷의 앵커샷 그림을 master-keyframe에서 받아 온다. 한 번 받은 것은 작업 폴더에 둔다."""
        number = cut_number(cut)
        try:
            detail = await self._mk_scene(scene)
        except mk.MkError as error:
            raise ServiceError(str(error), 502) from error
        remote = next((c for c in (detail or {}).get("cuts", []) if int(c["number"]) == number), None)
        variations = self._ordered_variations(remote or {})
        labels = self._remote_labels(number, variations, self._known_variations(self.store.list_cuts(scene)))
        variation = next((v for v, name in zip(variations, labels) if name == label), None)
        if variation is None:
            raise ServiceError(f"master-keyframe에 {scene} {cut_label(number)} 샷 {label}이 없습니다.", 404)
        client = self._mk()
        try:
            artifact_id, _ = mk.pick_anchor(await client.variation_resources(variation["id"]))
            if not artifact_id:
                raise ServiceError("이 샷에는 아직 앵커샷이 없습니다.", 404)
            folder = self.settings.work_dir() / "cache" / "thumbs"
            stem = paths.safe_name(f"{scene}_{cut_label(number)}_{label}_{artifact_id}")
            cached = next(iter(folder.glob(f"{stem}.*")), None) if folder.is_dir() else None
            if cached:
                return cached
            content, media_type = await client.artifact_content(artifact_id)
        except mk.MkError as error:
            raise ServiceError(str(error), 502) from error
        finally:
            await client.aclose()
        folder.mkdir(parents=True, exist_ok=True)
        original = folder / f"{stem}.original{media.EXT_FOR_TYPE.get(media_type, '.png')}"
        original.write_bytes(content)
        small = folder / f"{stem}.jpg"
        if await asyncio.to_thread(media.shrink_image, original, small):
            original.unlink(missing_ok=True)
            return small
        # ffmpeg가 없으면 원본을 그대로 쓴다.
        target = folder / f"{stem}{media.EXT_FOR_TYPE.get(media_type, '.png')}"
        original.replace(target)
        return target

    def _file_url(self, scene: str, label: str, file: str) -> str:
        """컷 폴더 파일의 주소. 끝에 파일 표시(크기-수정 시각)를 붙인다.

        같은 이름으로 다시 받거나 덮어쓴 파일을 브라우저가 기억해 둔 옛 그림으로 보여 주지 않게 한다.
        """
        url = f"/files/{scene}/{label}/{file}"
        try:
            mark = _image_mark(self.store.resolve(scene, label, file))
        except ValueError:
            return url
        return url if mark == "missing" else f"{url}?v={mark}"

    def _thumb_url(self, record: dict[str, Any], summary: dict[str, Any]) -> str | None:
        input_id = summary.get("thumb_input")
        if not input_id:
            return None
        item = next((i for i in record["inputs"] if i["id"] == input_id), None)
        return self._file_url(record["scene"], record["label"], item["file"]) if item and item.get("file") else None

    def _start_seconds(self, record: dict[str, Any], base_version: int | None, base_take: str | None) -> int:
        """작업자가 길이를 정하지 않았을 때의 출발값: 고치는 초안·테이크의 길이, 없으면 콘티 합."""
        if base_take:
            take = next((t for t in record["takes"] if t["id"] == base_take), None)
            if take and take.get("seconds"):
                return int(take["seconds"])
        if base_version is not None:
            draft = next((d for d in record["drafts"] if d["version"] == int(base_version)), None)
            if draft and draft.get("seconds"):
                return int(draft["seconds"])
        return self._default_seconds(record)

    def _default_seconds(self, record: dict[str, Any]) -> int:
        """처음 잡는 생성 길이: 이번에 생성할 샷들의 콘티 길이 합. 콘티에 길이가 없는 샷(수동 샷 등)은 그 샷의 원본 영상 길이를 쓴다.

        실서버의 컷은 컷 길이(runtime_seconds)가 비어 있는 경우가 많고 샷마다 길이가 있다(2026-11-24 확인).
        """
        length = 0.0
        for shot in record.get("shots") or []:
            if shot.get("use") is False:
                continue
            seconds = shot.get("runtime_seconds")
            if not seconds:
                videos = [
                    i for i in record["inputs"]
                    if i.get("shot") == shot["label"] and i["kind"] in prompts.VIDEO_KINDS and (i.get("meta") or {}).get("duration")
                ]
                seconds = videos[-1]["meta"]["duration"] if videos else 0
            length += float(seconds or 0)
        length = length or record.get("runtime_seconds")
        if not length:
            videos = [i for i in record["inputs"] if i["kind"] in prompts.VIDEO_KINDS and (i.get("meta") or {}).get("duration")]
            length = videos[-1]["meta"]["duration"] if videos else 5
        return max(pricing.MIN_SECONDS, min(pricing.MAX_SECONDS, int(round(float(length)))))

    def _estimate(self, record: dict[str, Any], resolution: str, seconds: int, *, draft: bool = False) -> dict[str, Any]:
        if draft:
            resolution = pricing.DRAFT_RESOLUTION
        refs = prompts.ordered_refs(record)
        durations = []
        for ref in refs:
            if ref["media"] == "video":
                item = next(i for i in record["inputs"] if i["id"] == ref["input_id"])
                durations.append(float((item.get("meta") or {}).get("duration") or seconds))
        result = pricing.estimate(resolution, seconds, durations)
        model = pricing.MODEL_DRAFT if draft else pricing.MODEL
        result.update({"resolution": resolution, "seconds": seconds, "model": model, "draft": draft, "quoted": False})
        # 같은 조건에서 Morphic이 실제 가격을 알려 준 적이 있으면(상한을 넘어 거절됐을 때) 그 값으로 확인받는다.
        quote = (self.settings.get("price_quotes") or {}).get(pricing.quote_key(model, resolution, seconds, durations))
        if quote and quote > result["total"]:
            result.update({"total": int(-(-quote // 1)), "quoted": True})
        return result

    def _take_durations(self, record: dict[str, Any], take: dict[str, Any]) -> list[float]:
        """테이크가 올린 레퍼런스 영상들의 길이(과금 기준). 예상 계산(_estimate)과 같은 방식이다."""
        durations = []
        for ref in take.get("refs") or []:
            if ref["tag"].startswith("@video"):
                item = next((i for i in record["inputs"] if i["id"] == ref["input_id"]), {})
                durations.append(float((item.get("meta") or {}).get("duration") or take["seconds"]))
        return durations

    def cut(self, scene: str, cut: int | str) -> dict[str, Any]:
        record = self.store.load(scene, cut)
        label = record["label"]
        mode = prompts.infer_mode(record)
        for item in record["inputs"]:
            item["url"] = self._file_url(scene, label, item["file"]) if item.get("file") else None
            item["label"] = prompts.KIND_LABEL.get(item["kind"], item["kind"])
        refs = prompts.ordered_refs(record, mode)
        tags = {ref["input_id"]: ref["tag"] for ref in refs}
        for item in record["inputs"]:
            item["tag"] = tags.get(item["id"])
        previous_prompt = ""
        for take in record["takes"]:
            take["url"] = self._file_url(scene, label, take["file"]) if take.get("file") else None
            for image in (take.get("check") or {}).get("images") or []:
                image["url"] = self._file_url(scene, label, image["file"])
            take["diff"] = prompts.diff(previous_prompt, take["prompt_en"]) if previous_prompt else []
            previous_prompt = take["prompt_en"]
        for take in record["takes"]:
            take["picked"] = take["id"] in record["picked"]
            take["covers_text"] = structure.covers_text(record, take)
            take["used_text"] = structure.covers_text(record, take, used=True) if structure.is_partial(take) else None
            # 드래프트 테이크: 1080p로 완성할 수 있는지와 남은 날
            take["final_days_left"] = None
            if take.get("draft") and take.get("final_expires_at"):
                try:
                    left = datetime.fromisoformat(take["final_expires_at"]) - datetime.now().astimezone()
                    take["final_days_left"] = max(0, left.days + (1 if left.seconds else 0)) if left.total_seconds() > 0 else 0
                except ValueError:
                    pass
            final = take.get("final") or {}
            take["can_finalize"] = bool(
                take.get("draft") and take["status"] == "done" and take.get("asset_id") and final.get("status") not in ("queued", "running", "done") and take["final_days_left"] != 0
            )
            if take.get("draft_file"):
                take["draft_url"] = self._file_url(scene, label, take["draft_file"])
        for shot in record["shots"]:
            origin_cut, origin_label = structure.origin_of(record, shot)
            shot["own"] = origin_cut == record["cut"]
            shot["origin_cut"], shot["origin_label"] = origin_cut, origin_label
            shot["thumb_url"] = self._shot_thumb(record, shot["label"])
            shot["manual"] = shot.get("origin") is None
            shot["from"] = None if shot["own"] else f"{structure.cut_code(origin_cut)} 샷 {origin_label}"
            shot["input_count"] = sum(1 for i in record["inputs"] if i.get("shot") == shot["label"])
        record["next_covers"] = structure.covers_text(record, {"covers": structure.covers_for(record)})
        drafts = record["drafts"]
        for index, draft in enumerate(drafts):
            draft["diff"] = prompts.diff(drafts[index - 1]["prompt_en"], draft["prompt_en"]) if index else []
        seconds = self._default_seconds(record)
        resolution = self.settings.get("default_resolution")
        record.update(
            {
                "mode_resolved": mode,
                "refs": refs,
                "summary": summarize(record, busy=self._busy(scene, label)),
                "seconds_default": seconds,
                "estimate": self._estimate(record, resolution, seconds),
                "skill": self.settings.get("skills").get(mode, ""),
                "conversation": self.conversation(scene, cut, skill=self.settings.get("skills").get(mode, "")),
                # 이번 생성이 담는 컷의 시나리오 부분(씬 전체 원문은 빼고). 없으면 None.
                "scenario": {k: v for k, v in (self._scenario_for(record) or {}).items() if k != "text"} or None,
                "activities": self.activities(scene, label)[:10],
                "folder": str(self.store.cut_dir(scene, cut)),
                "project": {
                    "id": self.settings.get("morphic_project_id"),
                    "name": self.settings.get("morphic_project_name"),
                },
            }
        )
        return record

    # 자료 -------------------------------------------------------------------
    def _add_input(self, data: dict[str, Any], **fields: Any) -> dict[str, Any]:
        item = {
            "id": self.store.next_input_id(data),
            "kind": fields.pop("kind"),
            "title": fields.pop("title", ""),
            "file": fields.pop("file", None),
            "source": fields.pop("source", ""),
            "source_ref": fields.pop("source_ref", None),
            "shot": fields.pop("shot", None),
            "shot_order": fields.pop("shot_order", 0),
            "character_id": fields.pop("character_id", None),
            "parent": fields.pop("parent", None),
            "meta": fields.pop("meta", {}),
            "status": fields.pop("status", "ready"),
            "use": fields.pop("use", True),
            "job": fields.pop("job", None),
            "error": None,
            "morphic": None,
            "created_at": now_iso(),
        }
        item.update(fields)
        data["inputs"].append(item)
        return item

    def _write_input_file(self, scene: str, cut: int | str, name: str, content: bytes) -> str:
        relative = f"inputs/{name}"
        target = self.store.resolve(scene, cut, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return relative

    async def fetch_materials(self, scene: str, cut: int | str) -> dict[str, Any]:
        """master-keyframe에서 이 컷의 콘티, 앵커샷, 원본 영상, 캐릭터 시트를 가져온다."""
        number = cut_number(cut)
        existing = self.store.load(scene, cut)
        have = {i.get("source_ref") for i in existing["inputs"] if i.get("source_ref")}
        client = self._mk()
        downloads: list[dict[str, Any]] = []
        # 샷마다 master-keyframe이 지금 내놓는 앵커샷·원본 영상. 여기 없는 옛 판은 다시 가져올 때 끈다.
        current: dict[str, set[str]] = {}
        try:
            detail = await client.scene(scene)
            self._scene_cache[scene] = (time.monotonic(), detail)
            remote = next((c for c in detail.get("cuts", []) if int(c["number"]) == number), None)
            if remote is None:
                raise ServiceError(f"master-keyframe의 {scene}에 컷 {number}이 없습니다.", 404)
            variations = self._ordered_variations(remote)
            labels = self._remote_labels(number, variations, self._known_variations([*self.store.list_cuts(scene), existing]))
            shots = []
            for index, (variation, label) in enumerate(zip(variations, labels)):
                resources = await client.variation_resources(variation["id"])
                artifact_id, level = mk.pick_anchor(resources)
                shot = {key: variation.get(key) for key, _ in prompts.CONTI_FIELDS}
                shot.update(
                    {
                        "variation_id": variation["id"],
                        "label": label,
                        "display_code": variation.get("display_code"),
                        "runtime_seconds": variation.get("runtime_seconds"),
                        "workflow_status": variation.get("workflow_status"),
                        "anchor_level": mk.ANCHOR_LEVELS.get(level),
                        "summary": await client.shot_observation(variation["id"]),
                    }
                )
                # 이 샷에 나오는 캐릭터(확정된 샷 관찰 기준). 없으면 빈 목록.
                shot["characters"] = (shot["summary"] or {}).pop("characters", None) or []
                shots.append(shot)
                video = mk.source_video(resources)
                current[label] = {f"mk:artifact:{a}" for a in (artifact_id, (video or {}).get("id")) if a}
                if artifact_id and f"mk:artifact:{artifact_id}" not in have:
                    content, media_type = await client.artifact_content(artifact_id)
                    downloads.append(
                        {
                            "kind": "anchor",
                            "title": f"앵커샷 {label} ({mk.ANCHOR_LEVELS.get(level)})",
                            "shot": label,
                            "shot_order": index,
                            "source_ref": f"mk:artifact:{artifact_id}",
                            "content": content,
                            "ext": media.EXT_FOR_TYPE.get(media_type, ".png"),
                            "use": True,
                        }
                    )
                if video and f"mk:artifact:{video['id']}" not in have:
                    content, media_type = await client.artifact_content(video["id"])
                    downloads.append(
                        {
                            "kind": "previz",
                            "title": f"원본 영상 {label}",
                            "shot": label,
                            "shot_order": index,
                            "source_ref": f"mk:artifact:{video['id']}",
                            "content": content,
                            "ext": media.EXT_FOR_TYPE.get(media_type, ".mp4"),
                            "use": False,
                        }
                    )
            characters: list[dict[str, Any]] = []
            extras: list[dict[str, Any]] = []
            try:
                reference_payload = await client.references(scene)
                characters = mk.characters_for_cut(reference_payload, number)
                extras = mk.props_for_cut(reference_payload, number)
            except mk.MkError:
                characters = []
            # i2v는 앵커샷과 함께 등장 캐릭터의 시트를 넣는 것이 기본이다. 샷 관찰로 누가 나오는지 알면
            # 그 캐릭터의 시트만 켠다(의상 범위로 시트가 나뉘면 그 시트를 쓰는 샷에 나올 때만).
            # 관찰이 하나도 없는 컷은 범위 규칙으로 정한 시트만 켜고 나머지는 작업자가 고른다.
            cast = {label: set(shot["characters"]) for label, shot in zip(labels, shots)}
            known_cast = any(cast.values())

            def appears(character: dict[str, Any]) -> bool:
                if not known_cast:
                    return character["in_range"] is True
                return any(character["character_id"] in cast.get(label, ()) for label in (character.get("shots") or labels))

            # 캐릭터가 많은 씬(실서버에 12명 넘는 씬이 있다)도 전부 받는다. 빠지면 작업자가 알 길이 없다.
            for character in characters:
                ref = f"mk:ref:{character['relative_path']}"
                if ref in have:
                    continue
                try:
                    content, media_type = await client.reference_file(scene, character["relative_path"])
                except mk.MkError:
                    continue
                where = f" · 샷 {', '.join(character['shots'])}" if character.get("shots") else ""
                downloads.append(
                    {
                        "kind": "sheet",
                        "title": f"캐릭터 시트 {character.get('name') or character['character_id']}{where}",
                        "character_id": character["character_id"],
                        "source_ref": ref,
                        "content": content,
                        "ext": media.EXT_FOR_TYPE.get(media_type, Path(character["relative_path"]).suffix or ".png"),
                        "use": appears(character),
                    }
                )
            # 소품·배경: 씬에 등록된 것을 모두 받되 처음엔 꺼 둔다. master-keyframe 범위와 다르게 쓰일 수 있어서
            # 켜는 것은 작업자가 정한다(2026-11-24). 범위가 이 컷을 덮으면 이름에 참고로만 적는다.
            for extra in extras:
                ref = f"mk:{extra['kind']}:{extra['relative_path']}"
                if ref in have:
                    continue
                try:
                    content, media_type = await client.reference_file(scene, extra["relative_path"], kind="prop" if extra["kind"] == "prop" else "bg")
                except mk.MkError:
                    continue
                if extra["suggested_all"]:
                    hint = " · master-keyframe: 이 컷 적용"
                elif extra["suggested_shots"]:
                    hint = f" · master-keyframe: 샷 {', '.join(extra['suggested_shots'])} 적용"
                else:
                    hint = ""
                downloads.append(
                    {
                        "kind": extra["kind"],
                        "title": f"{prompts.KIND_LABEL[extra['kind']]} {extra['label']}{hint}",
                        "ref_id": extra["id"],
                        "ref_label": extra["label"],
                        "description": extra["description"],
                        "owner_character_id": extra.get("owner_character_id"),
                        "attach_point": extra.get("attach_point"),
                        "suggested_shots": extra["suggested_shots"],
                        "source_ref": ref,
                        "content": content,
                        "ext": media.EXT_FOR_TYPE.get(media_type, Path(extra["relative_path"]).suffix or ".png"),
                        "use": False,
                    }
                )
        except mk.MkError as error:
            raise ServiceError(str(error), 502) from error
        finally:
            await client.aclose()

        def apply(data: dict[str, Any]) -> None:
            data["title"] = remote.get("title") or data.get("title") or ""
            data["runtime_seconds"] = remote.get("runtime_seconds") or data.get("runtime_seconds")
            data["materials"] = {
                "fetched_at": now_iso(),
                "characters": [{"character_id": c["character_id"], "name": c.get("name"), "relative_path": c["relative_path"], "shots": c.get("shots")} for c in characters],
            }
            # master-keyframe의 구성은 출발점이다. 작업자가 바꾼 순서·제외·가져온 샷은 그대로 두고 콘티만 새로 고친다.
            dropped = [list(d) for d in data["dropped_shots"]]
            for shot in shots:
                key = (number, shot["label"])
                own = [s for s in data["shots"] if structure.is_own(data, s)]
                known = next((s for s in own if (s.get("origin") or {}).get("variation_id") == shot["variation_id"]), None) or next(
                    (s for s in own if not (s.get("origin") or {}).get("variation_id") and structure.origin_of(data, s) == key), None
                )
                if known:
                    known.update({k: v for k, v in shot.items() if k != "label"})
                elif [number, shot["label"]] not in dropped:
                    own = [i for i, s in enumerate(data["shots"]) if structure.is_own(data, s)]
                    entry = {**shot, "origin": {"cut": number, "label": shot["label"], "variation_id": shot["variation_id"]}, "use": True}
                    data["shots"].insert(own[-1] + 1 if own else len(data["shots"]), entry)
            for item in downloads:
                content = item.pop("content")
                ext = item.pop("ext")
                if item.get("shot") and [number, item["shot"]] in dropped:
                    continue
                input_id = self.store.next_input_id(data)
                name = f"{item['kind']}_{input_id}{ext}"
                relative = self._write_input_file(scene, cut, name, content)
                meta = media.info(self.store.resolve(scene, cut, relative))
                self._add_input(data, file=relative, source="master-keyframe", meta=meta, **item)
            # master-keyframe에서 새 판으로 바뀐 앵커샷·원본 영상은 지우지 않고 끄기만 한다(전처리한 결과도 함께).
            # 작업자가 일부러 옛 판을 쓰려면 다시 켜면 된다.
            old = {
                i["id"]
                for i in data["inputs"]
                if i.get("source") == "master-keyframe"
                and i.get("shot") in current
                and str(i.get("source_ref") or "").startswith("mk:artifact:")
                and i["source_ref"] not in current[i["shot"]]
            }
            while True:
                more = {i["id"] for i in data["inputs"] if i.get("parent") in old and i["id"] not in old}
                if not more:
                    break
                old |= more
            for i in data["inputs"]:
                if i["id"] in old and not i.get("superseded"):
                    i["use"] = False
                    i["superseded"] = True
                    i["title"] = f"{i.get('title') or prompts.KIND_LABEL.get(i['kind'], i['kind'])} · master-keyframe 이전 판"
            structure.sync_order(data)

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    def add_file(
        self,
        scene: str,
        cut: int | str,
        *,
        kind: str,
        filename: str,
        content: bytes | None = None,
        source_path: str | None = None,
        shot: str | None = None,
        character_id: str | None = None,
    ) -> dict[str, Any]:
        """작업자 PC의 파일(프리비즈 영상, 직접 만든 앵커샷 등)을 컷에 등록한다."""
        if kind not in prompts.KIND_LABEL:
            raise ServiceError(f"알 수 없는 종류입니다: {kind}. 가능한 값: {', '.join(prompts.KIND_LABEL)}")
        if source_path:
            source = Path(source_path)
            if not source.is_file():
                raise ServiceError(f"파일을 찾을 수 없습니다: {source_path}", 404)
            filename = filename or source.name
        elif content is None:
            raise ServiceError("파일 내용이 없습니다.")
        suffix = Path(filename).suffix.lower()
        wanted = prompts.media_of(kind)
        if wanted == "video" and suffix not in media.VIDEO_EXT:
            raise ServiceError(f"{prompts.KIND_LABEL[kind]}은 영상 파일(mp4, mov, webm, mkv)이어야 합니다.")
        if wanted == "audio" and suffix not in media.AUDIO_EXT:
            raise ServiceError(f"{prompts.KIND_LABEL[kind]}는 오디오 파일(wav, mp3)이어야 합니다.")
        if wanted == "image" and suffix not in media.IMAGE_EXT:
            raise ServiceError(f"{prompts.KIND_LABEL[kind]}은 이미지 파일(png, jpg, webp)이어야 합니다.")

        def apply(data: dict[str, Any]) -> None:
            input_id = self.store.next_input_id(data)
            relative = f"inputs/{kind}_{input_id}{suffix}"
            target = self.store.resolve(scene, cut, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            if source_path:
                shutil.copyfile(source_path, target)
            else:
                target.write_bytes(content or b"")
            meta = media.info(target)
            length = meta.get("duration")
            if wanted == "audio" and length is not None and not prompts.AUDIO_MIN_SECONDS <= float(length) <= prompts.AUDIO_MAX_SECONDS:
                # Morphic이 받지 않는 길이면 생성할 때가 아니라 등록할 때 알린다.
                target.unlink(missing_ok=True)
                raise ServiceError(
                    f"오디오 레퍼런스는 {prompts.AUDIO_MIN_SECONDS}~{prompts.AUDIO_MAX_SECONDS}초여야 합니다 (이 파일 {float(length):.1f}초). 잘라서 다시 넣어 주세요."
                )
            self._add_input(
                data,
                kind=kind,
                title=f"{prompts.KIND_LABEL[kind]} · {Path(filename).name}",
                file=relative,
                source="작업자 파일",
                shot=shot,
                character_id=character_id,
                meta=meta,
                use=kind != "previz",
            )
            if shot and not structure.find(data, shot):
                data["shots"].append({"label": shot, "origin": None, "use": True, "note": ""})
            structure.sync_order(data)

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    def update_input(self, scene: str, cut: int | str, input_id: str, *, use: bool | None = None, remove: bool = False) -> dict[str, Any]:
        def apply(data: dict[str, Any]) -> None:
            item = next((i for i in data["inputs"] if i["id"] == input_id), None)
            if item is None:
                raise ServiceError("없는 입력입니다.", 404)
            if remove:
                if item.get("status") in RUNNING:
                    raise ServiceError("처리 중인 입력은 지울 수 없습니다.", 409)
                data["inputs"].remove(item)
            elif use is not None:
                item["use"] = bool(use)

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    def set_mode(self, scene: str, cut: int | str, mode: str) -> dict[str, Any]:
        if mode not in ("i2v", "v2v", ""):
            raise ServiceError("방식은 i2v 또는 v2v여야 합니다.")
        self.store.mutate(scene, cut, lambda data: data.update({"mode": mode}))
        return self.cut(scene, cut)

    # 샷 구성 ------------------------------------------------------------------
    async def import_shot(
        self,
        scene: str,
        cut: int | str,
        *,
        from_cut: int | str,
        from_shot: str,
        replace: str | None = None,
        position: int | None = None,
    ) -> dict[str, Any]:
        """같은 씬의 다른 컷에서 샷을 가져온다.

        replace가 없으면 새 샷으로 넣는다(앵커, 영상, 전처리 결과, 콘티까지). 앞 컷의 마지막 샷과 뒤 컷의 첫 샷을
        한 영상으로 만들 때 쓴다. replace에 이 단위의 샷 이름을 주면 그 샷의 앵커샷만 가져온 것으로 바꾼다.
        같은 구도인데 더 잘 나온 다른 컷의 앵커샷을 빌려 쓸 때 쓴다.
        """
        number = cut_number(cut)
        source_number = cut_number(from_cut)
        source = self.store.load(scene, source_number)
        if not source["shots"] and self.settings.get("mk_url"):
            await self.fetch_materials(scene, source_number)
            source = self.store.load(scene, source_number)
        wanted = str(from_shot).strip()
        shot = structure.find(source, wanted) or next((s for s in source["shots"] if structure.origin_of(source, s)[1] == wanted), None)
        if shot is None:
            raise ServiceError(f"{scene} {cut_label(source_number)}에 샷 {wanted}이 없습니다. 그 컷의 자료를 먼저 가져와 주세요.", 404)
        origin_cut, origin_label = structure.origin_of(source, shot)
        where = f"{structure.cut_code(origin_cut)} 샷 {origin_label}"
        items = [i for i in source["inputs"] if i.get("shot") == shot["label"] and i.get("status") == "ready" and i.get("file")]
        target = self.store.load(scene, number)
        if replace:
            if structure.find(target, replace) is None:
                raise ServiceError(f"이 컷에 샷 {replace}이 없습니다.", 404)
            items = [i for i in items if i["kind"] in prompts.ANCHOR_KINDS]
            if not items:
                raise ServiceError(f"{where}에는 가져올 앵커샷이 없습니다.", 409)
            if not any(i.get("use") for i in items):
                items[-1] = {**items[-1], "use": True}
            new_label = replace
        else:
            new_label = origin_label if origin_cut == number else f"{structure.cut_code(origin_cut)}-{origin_label}"
            if structure.find(target, new_label):
                raise ServiceError(f"{where}은 이미 이 컷에 있습니다.", 409)
        sheets = [] if replace else [i for i in source["inputs"] if i["kind"] == "sheet" and i.get("status") == "ready" and i.get("file")]

        def copy(data: dict[str, Any], item: dict[str, Any], **fields: Any) -> dict[str, Any]:
            input_id = self.store.next_input_id(data)
            relative = f"inputs/{item['kind']}_{input_id}{Path(item['file']).suffix}"
            path = self.store.resolve(scene, number, relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.store.resolve(scene, source_number, item["file"]), path)
            created = self._add_input(
                data,
                kind=item["kind"],
                file=relative,
                source=f"{where}에서 가져옴",
                character_id=item.get("character_id"),
                meta=dict(item.get("meta") or {}),
                use=bool(item.get("use")),
                borrowed={"cut": source_number, "input": item["id"]},
                **fields,
            )
            created["morphic"] = item.get("morphic")  # 같은 파일이므로 Morphic에 다시 올리지 않는다
            return created

        def apply(data: dict[str, Any]) -> None:
            if replace:
                for item in data["inputs"]:
                    if item.get("shot") == replace and item["kind"] in prompts.ANCHOR_KINDS:
                        item["use"] = False
            else:
                entry = {k: v for k, v in shot.items() if k not in ("label", "origin", "use")}
                variation_id = (shot.get("origin") or {}).get("variation_id") or shot.get("variation_id")
                entry.update({"label": new_label, "origin": {"cut": origin_cut, "label": origin_label, "variation_id": variation_id}, "use": True})
                index = len(data["shots"]) if position is None else max(0, min(int(position), len(data["shots"])))
                data["shots"].insert(index, entry)
                data["dropped_shots"] = [d for d in data["dropped_shots"] if list(d) != [origin_cut, origin_label]]
            ids: dict[str, str] = {}
            for item in items:
                title = f"{prompts.KIND_LABEL[item['kind']]} {new_label} ← {where}" if replace else f"{item.get('title') or prompts.KIND_LABEL[item['kind']]} · {where}"
                ids[item["id"]] = copy(data, item, title=title, shot=new_label, parent=ids.get(item.get("parent")))["id"]
            have = {i.get("character_id") for i in data["inputs"] if i["kind"] == "sheet"}
            for sheet in sheets:
                if sheet.get("character_id") not in have:
                    copy(data, sheet, title=sheet.get("title") or "캐릭터 시트")
            structure.sync_order(data)

        self.store.mutate(scene, number, apply)
        return self.cut(scene, number)

    def edit_shots(
        self,
        scene: str,
        cut: int | str,
        *,
        order: list[str] | None = None,
        use: dict[str, bool] | None = None,
        remove: str | None = None,
        add: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """샷 구성을 바꾼다: 순서(order), 이번 생성에 넣을지(use), 지우기(remove), 빈 샷 추가(add)."""

        def need(data: dict[str, Any], label: str) -> dict[str, Any]:
            shot = structure.find(data, str(label))
            if shot is None:
                raise ServiceError(f"이 컷에 샷 {label}이 없습니다. 있는 샷: {', '.join(s['label'] for s in data['shots']) or '없음'}", 404)
            return shot

        def apply(data: dict[str, Any]) -> None:
            if add:
                label = str(add).strip()
                if not label or structure.find(data, label):
                    raise ServiceError(f"샷 이름이 비었거나 이미 있습니다: {label}", 409)
                data["shots"].append({"label": label, "origin": None, "use": True, "note": note.strip()})
            for label, flag in (use or {}).items():
                need(data, label)["use"] = bool(flag)
            if remove:
                shot = need(data, remove)
                if any(i.get("shot") == shot["label"] and i.get("status") in RUNNING for i in data["inputs"]):
                    raise ServiceError("이 샷의 전처리가 진행 중이라 지울 수 없습니다.", 409)
                data["shots"].remove(shot)
                data["inputs"] = [i for i in data["inputs"] if i.get("shot") != shot["label"]]
                if shot.get("origin") and structure.is_own(data, shot):
                    # 자료를 다시 가져와도 되살아나지 않게 적어 둔다. 다시 쓰려면 이 컷에서 가져오기를 하면 된다.
                    data["dropped_shots"].append(list(structure.origin_of(data, shot)))
            if order is not None:
                labels = [s["label"] for s in data["shots"]]
                wanted = [str(label) for label in order]
                if sorted(wanted) != sorted(labels):
                    raise ServiceError(f"순서에는 지금 있는 샷을 빠짐없이 한 번씩 넣어야 합니다: {', '.join(labels)}")
                data["shots"].sort(key=lambda s: wanted.index(s["label"]))
            structure.sync_order(data)

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    # 전처리 (depth-your-3d) --------------------------------------------------
    async def start_prep(self, scene: str, cut: int | str, operation: str, input_id: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        spec = d3d.OPERATIONS.get(operation)
        if spec is None:
            raise ServiceError(f"전처리 종류는 {', '.join(d3d.OPERATIONS)} 중 하나여야 합니다.")
        if not self.settings.get("d3d_url"):
            raise ServiceError("depth-your-3d 주소가 설정되지 않았습니다. 환경설정에서 입력해 주세요.", 409)
        record = self.store.load(scene, cut)
        source = next((i for i in record["inputs"] if i["id"] == input_id), None)
        if source is None or not source.get("file") or source.get("status") != "ready":
            raise ServiceError("전처리할 입력을 찾을 수 없습니다.", 404)
        source_is_video = source["kind"] in prompts.VIDEO_KINDS
        if (spec["media"] == "video") != source_is_video:
            raise ServiceError(f"{spec['label']}은 {'영상' if spec['media'] == 'video' else '이미지'}에만 쓸 수 있습니다.")
        # 노이즈 제거는 이 입력에 만들어 둔 보호 마스크(protect_input)를 함께 보낸다. options {"protect": false}면 빼고 보낸다.
        mask = None
        if operation == "denoise" and (options or {}).get("protect") is not False:
            mask = (source.get("protect") or {}).get("mask")
        created: dict[str, Any] = {}

        def apply(data: dict[str, Any]) -> None:
            created.update(
                self._add_input(
                    data,
                    kind=spec["result_kind"],
                    title=f"{spec['label']} · {source.get('shot') or source.get('title') or ''}".strip(" ·"),
                    source="depth-your-3d",
                    shot=source.get("shot"),
                    shot_order=source.get("shot_order", 0),
                    parent=source["id"],
                    status="queued",
                    use=False,
                    job={"operation": operation, "id": None, "stage": "업로드 준비", "progress": 0.0, "options": options or {}, "mask": mask},
                )
            )

        self.store.mutate(scene, cut, apply)
        activity = self._activity("prep", scene, cut, f"{spec['label']} ({source.get('shot') or source['id']})")
        self._spawn(activity, lambda: self._run_prep(scene, cut, created["id"], activity))
        return self.cut(scene, cut)

    async def protect_input(
        self,
        scene: str,
        cut: int | str,
        input_id: str,
        *,
        auto: list[str] | None = None,
        redo: bool = False,
        props: list[list[float]] | None = None,
        boxes: list[list[float]] | None = None,
        drop: list[int] | None = None,
        clear: bool = False,
    ) -> dict[str, Any]:
        """노이즈 제거 때 원본 그대로 둘 곳(보호 마스크)을 이 PC에서 찾아 저장하고 미리보기를 만든다.

        처음(또는 redo)에는 auto(기본 face·text)로 찾고, 그 뒤에는 저장된 영역에서 drop(미리보기 번호)을 빼고
        props(모양으로 딸 프랍 박스)·boxes(박스 그대로 지킬 곳)를 더한다. 픽셀 좌표는 원본 이미지 기준.
        """
        from . import protect

        record = self.store.load(scene, cut)
        source = next((i for i in record["inputs"] if i["id"] == input_id), None)
        if source is None or not source.get("file") or source.get("status") != "ready":
            raise ServiceError("보호 마스크를 만들 입력을 찾을 수 없습니다.", 404)
        if source["kind"] in prompts.VIDEO_KINDS:
            raise ServiceError("보호 마스크는 이미지에만 만들 수 있습니다.")
        image_path = self.store.resolve(scene, cut, source["file"])
        mask_rel, preview_rel = f"inputs/protect_{input_id}.png", f"inputs/protect_{input_id}_preview.jpg"
        if clear:
            for rel in (mask_rel, preview_rel):
                self.store.resolve(scene, cut, rel).unlink(missing_ok=True)
            self._patch_input(scene, cut, input_id, lambda i, _d: i.pop("protect", None))
            return {"input": input_id, "cleared": True}

        saved = source.get("protect") or {}
        wanted = [w for w in (auto or ["face", "text"]) if w in ("face", "text")]
        drop_set = {int(n) for n in drop or []}

        def build() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            if redo or not saved.get("regions"):
                regions = protect.detect(image_path, wanted)
            else:
                regions = [dict(r) for r in saved["regions"]]
            unknown = sorted(n for n in drop_set if not 1 <= n <= len(regions))
            if unknown:
                raise protect.ProtectError(f"미리보기에 없는 번호입니다: {unknown} (1~{len(regions)})")
            regions = [r for n, r in enumerate(regions, 1) if n not in drop_set]
            regions += [protect.manual_region("prop", b) for b in props or []]
            regions += [protect.manual_region("box", b) for b in boxes or []]
            stats = protect.render(image_path, regions, self.store.resolve(scene, cut, mask_rel), self.store.resolve(scene, cut, preview_rel))
            return regions, stats

        try:
            regions, stats = await asyncio.to_thread(build)
        except protect.ProtectError as error:
            raise ServiceError(str(error)) from error
        entry = {
            "mask": mask_rel,
            "preview": preview_rel,
            "regions": regions,
            "auto": wanted if (redo or not saved.get("regions")) else saved.get("auto", wanted),
            "protected": stats["protected"],
            "at": now_iso(),
        }
        self._patch_input(scene, cut, input_id, lambda i, _d: i.update({"protect": entry}))
        return {
            "input": input_id,
            "preview": str(self.store.resolve(scene, cut, preview_rel)),
            "mask": str(self.store.resolve(scene, cut, mask_rel)),
            "protected_percent": round(stats["protected"] * 100, 1),
            "regions": protect.summarize(regions),
        }

    def _patch_input(self, scene: str, cut: int | str, input_id: str, change: Callable[[dict[str, Any], dict[str, Any]], None]) -> None:
        def apply(data: dict[str, Any]) -> None:
            item = next((i for i in data["inputs"] if i["id"] == input_id), None)
            if item is not None:
                change(item, data)

        self.store.mutate(scene, cut, apply)

    async def _run_prep(self, scene: str, cut: int | str, input_id: str, activity: dict[str, Any]) -> None:
        record = self.store.load(scene, cut)
        item = next(i for i in record["inputs"] if i["id"] == input_id)
        operation = item["job"]["operation"]
        client = self._d3d()
        try:
            job_id = item["job"].get("id")
            if not job_id:
                source = next(i for i in record["inputs"] if i["id"] == item["parent"])
                source_path = self.store.resolve(scene, cut, source["file"])
                activity["stage"] = "업로드"
                uploaded = await client.upload(source_path)
                ready = await client.wait_media(uploaded["id"], interval_s=min(self._poll, 1.5))
                if ready.get("kind") == "video":
                    fps = float(ready.get("fps") or 0) or None
                    video_meta = {"duration": ready.get("duration"), "fps": fps, "frames": ready.get("frames")}
                    if fps and ready.get("cuts"):
                        video_meta["cut_times"] = [round(frame / fps, 2) for frame in ready["cuts"]]
                    self._patch_input(scene, cut, source["id"], lambda i, _d: i["meta"].update({k: v for k, v in video_meta.items() if v is not None}))
                job_options = dict(item["job"].get("options") or {})
                if item["job"].get("mask"):
                    from .protect import data_url

                    job_options["mask"] = data_url(self.store.resolve(scene, cut, item["job"]["mask"]))
                job = await client.start(operation, uploaded["id"], job_options)
                job_id = job["id"]
                self._patch_input(scene, cut, input_id, lambda i, _d: (i["job"].update({"id": job_id}), i.update({"status": "running"})))
            last = (-1.0, "")
            while True:
                job = await client.job(job_id)
                state = (round(float(job.get("progress") or 0), 2), job.get("stage") or "")
                activity["progress"], activity["stage"] = state
                if state != last:
                    last = state
                    position = job.get("position") or 0
                    self._patch_input(
                        scene,
                        cut,
                        input_id,
                        lambda i, _d: i["job"].update({"progress": state[0], "stage": state[1], "position": position}),
                    )
                if job["status"] == "done":
                    output = d3d.pick_output(operation, job.get("outputs") or [])
                    suffix = Path(output["name"]).suffix or (".mp4" if operation == "blockout" else ".png")
                    relative = f"inputs/{item['kind']}_{input_id}{suffix}"
                    await client.download(job_id, output["name"], self.store.resolve(scene, cut, relative))
                    meta = media.info(self.store.resolve(scene, cut, relative))

                    def finish(i: dict[str, Any], data: dict[str, Any]) -> None:
                        parent = next((p for p in data["inputs"] if p["id"] == i["parent"]), None)
                        if parent is not None:
                            # 영상은 길이·컷 시점을 원본에서 물려받는다.
                            for key in ("duration", "fps", "frames", "cut_times"):
                                if key in (parent.get("meta") or {}) and key not in meta:
                                    meta[key] = parent["meta"][key]
                            # 같은 샷의 앞 단계는 레퍼런스에서 빼고 새 결과를 쓴다.
                            parent["use"] = False
                        i.update({"file": relative, "meta": meta, "status": "ready", "use": True})
                        i["job"].update({"progress": 1.0, "stage": "완료"})

                    self._patch_input(scene, cut, input_id, finish)
                    return
                if job["status"] in ("error", "cancelled"):
                    raise d3d.D3dError(job.get("error") or "작업이 취소되었습니다.")
                await asyncio.sleep(self._poll)
        except Exception as error:
            message = str(error)
            self._patch_input(scene, cut, input_id, lambda i, _d: i.update({"status": "error", "error": message}))
            raise
        finally:
            await client.aclose()

    # 프롬프트 초안 -----------------------------------------------------------
    def _draft_base(self, record: dict[str, Any], base_version: int | None, base_take: str | None, instruction: str) -> tuple[str, int | None, str | None]:
        if base_take:
            take = next((t for t in record["takes"] if t["id"] == base_take), None)
            if take is None:
                raise ServiceError(f"없는 테이크입니다: {base_take}", 404)
            return take["prompt_en"], None, base_take
        if base_version is not None:
            draft = next((d for d in record["drafts"] if d["version"] == int(base_version)), None)
            if draft is None:
                raise ServiceError(f"없는 초안 버전입니다: {base_version}", 404)
            return draft["prompt_en"], draft["version"], None
        if instruction.strip() and record["drafts"]:
            latest = record["drafts"][-1]
            return latest["prompt_en"], latest["version"], None
        return "", None, None

    def _append_draft(self, scene: str, cut: int | str, fields: dict[str, Any], refs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """초안을 새 버전으로 붙인다. refs를 주면 지금 켜고 끄기 대신 그 레퍼런스 구성을 기록한다."""
        saved: dict[str, Any] = {}

        def apply(data: dict[str, Any]) -> None:
            mode = prompts.infer_mode(data)
            used = refs if refs is not None else prompts.ordered_refs(data, mode)
            draft = {
                "version": len(data["drafts"]) + 1,
                "created_at": now_iso(),
                "mode": mode,
                "refs": [{"tag": r["tag"], "input_id": r["input_id"], "title": r["title"]} for r in used],
                **fields,
            }
            data["drafts"].append(draft)
            saved.update(draft)

        self.store.mutate(scene, cut, apply)
        return saved

    # 컷 대화 -------------------------------------------------------------------
    # 컷마다 CLI 대화를 하나 두고, 그 컷의 첫 초안에서 스킬과 자료를 읽힌 뒤 같은 컷의 수정·다시 쓰기는 그 대화를 이어 간다
    # (이어 가면 스킬 문서와 이미지를 다시 여는 왕복이 빠져 30~40% 빠르다. 2026-11-24 측정).
    # 처음에는 씬마다 대화 하나였다. 2026-11-24~26 Claude Code 기록(대화 31개, 요청 118회)에서 씬 대화는 컷 3~5개를
    # 쌓아 33만~45만 토큰까지 커졌고, 이어 간 요청의 평균 시작 크기가 25만이었다. 작업자는 컷을 오가며 고치므로
    # (이어 간 요청 87회 중 63회가 앞 요청과 다른 컷) 다른 컷의 이미지·프롬프트가 늘 섞여 있었다. 그래서 컷 단위로 나눴다.
    # 컷의 첫 초안은 스킬을 다시 읽어 조금 느리지만(약 115→170초), 시간을 가장 많이 아끼는 수정 이어 가기는 그대로다.
    # 대화가 너무 커지면 CLI가 앞부분을 요약하면서 세부를 잃으므로 그 전에 새로 시작한다.
    # 한도는 모델의 대화 한도의 절반이다(이 PC의 Claude Code 기본 모델 Opus 5.5는 100만 → 50만, 캐시는 1시간 유지).
    # 한도를 모르면(Codex 등) 14만으로 본다.
    CONVERSATION_MAX_DRAFTS = 12
    CONVERSATION_MAX_TOKENS = 140_000
    CONVERSATION_WINDOW_SHARE = 0.5

    def _conversation_file(self, scene: str, cut: int | str) -> Path:
        return self.store.cut_dir(scene, cut) / "conversation.json"

    def _conversations(self, scene: str, cut: int | str) -> dict[str, Any]:
        file = self._conversation_file(scene, cut)
        try:
            data = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _save_conversations(self, scene: str, cut: int | str, data: dict[str, Any]) -> None:
        file = self._conversation_file(scene, cut)
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file)

    def _stale_reason(self, item: dict[str, Any], *, model: str, skill: str) -> str | None:
        """이 대화를 더 이어 가면 안 되는 이유(짧은 명사구). 이어 가도 되면 None."""
        if (item.get("model") or "") != (model or ""):
            return "모델 설정이 바뀜"
        if item.get("skill") and skill and item["skill"] != skill:
            return "스킬이 바뀜"
        if int(item.get("drafts") or 0) >= self.CONVERSATION_MAX_DRAFTS:
            return f"한 대화에 초안 {item['drafts']}개가 쌓임"
        window = int(item.get("context_window") or 0)
        limit = int(window * self.CONVERSATION_WINDOW_SHARE) if window else self.CONVERSATION_MAX_TOKENS
        if int(item.get("context_tokens") or 0) >= limit:
            return "대화가 길어짐"
        return None

    def conversation(self, scene: str, cut: int | str, *, skill: str = "") -> dict[str, Any]:
        """지금 설정된 CLI로 이 컷에서 이어 가는 대화의 상태."""
        cli = self.settings.get("cli")
        item = self._conversations(scene, cut).get(cli)
        state: dict[str, Any] = {"cli": cli, "resumable": cli in clis.RESUMABLE, "active": False}
        if item and cli in clis.RESUMABLE:
            reason = self._stale_reason(item, model=self.settings.model(cli), skill=skill)
            state.update(
                {
                    "active": reason is None,
                    "next_new_reason": reason,
                    # 화면에서 이번 초안만 다른 모델을 고르면 새 대화가 된다는 것을 알리려고 보낸다.
                    "model": item.get("model") or "",
                    "drafts": item.get("drafts", 0),
                    "started_at": item.get("started_at"),
                    "last_used_at": item.get("last_used_at"),
                }
            )
        return state

    def reset_conversation(self, scene: str, cut: int | str) -> dict[str, Any]:
        """이 컷의 대화를 잊는다. 다음 초안은 스킬과 자료를 처음부터 읽는 새 대화로 시작한다."""
        data = self._conversations(scene, cut)
        data.pop(self.settings.get("cli"), None)
        self._save_conversations(scene, cut, data)
        return self.conversation(scene, cut)

    # 씬 시나리오 ------------------------------------------------------------------
    # 작업자는 씬 시나리오, 컷 콘티, 앵커샷을 함께 읽히고 컷마다 프롬프트를 만든다. 시나리오는 씬에 직접 넣은 것
    # (<작업 폴더>/records/<씬>/scenario.txt)이 먼저이고, 없으면 환경설정의 시나리오 폴더에서 찾는다.
    def _scene_scenario_file(self, scene: str) -> Path:
        return self.store.root() / paths.safe_name(scene) / "scenario.txt"

    def _scenario_source(self, scene: str) -> tuple[str | None, Path | None]:
        own = self._scene_scenario_file(scene)
        if own.is_file():
            return "scene", own
        found = scenario.find_in_folder(self.settings.get("scenario_dir"), scene)
        return ("folder", found) if found else (None, None)

    def scene_scenario(self, scene: str, *, with_text: bool = False) -> dict[str, Any]:
        """이 씬의 시나리오가 어디서 오는지(scene: 직접 넣음, folder: 시나리오 폴더, None: 없음)와 컷 목록."""
        folder = self.settings.get("scenario_dir") or ""
        source, path = self._scenario_source(scene)
        info: dict[str, Any] = {
            "scene": scene, "source": source, "file": path.name if path else None, "path": str(path) if path else None,
            "folder": folder, "folder_ok": bool(folder) and Path(folder).is_dir(),
        }
        if path is None:
            return info
        try:
            text = scenario.decode(path.read_bytes())
        except (OSError, scenario.ScenarioError) as error:
            info["error"] = str(error)
            return info
        parsed = scenario.parse(text)
        info.update({"header": parsed["header"], "cuts": sorted(parsed["cuts"]), "chars": len(text)})
        if with_text:
            info["text"] = text
        return info

    def set_scene_scenario(self, scene: str, text: str) -> dict[str, Any]:
        """이 씬의 시나리오를 직접 넣는다. 시나리오 폴더의 파일보다 먼저 쓴다."""
        try:
            clean = scenario.decode(str(text).encode("utf-8"))
        except scenario.ScenarioError as error:
            raise ServiceError(str(error)) from error
        file = self._scene_scenario_file(scene)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(clean.replace("\r\n", "\n"), encoding="utf-8")
        return self.scene_scenario(scene)

    def clear_scene_scenario(self, scene: str) -> dict[str, Any]:
        """직접 넣은 시나리오를 지운다. 시나리오 폴더에 이 씬 파일이 있으면 그것을 쓴다."""
        self._scene_scenario_file(scene).unlink(missing_ok=True)
        return self.scene_scenario(scene)

    def _neighbors(self, record: dict[str, Any], cut_dir: Path) -> list[dict[str, Any]]:
        """이번 생성의 바로 앞·뒤 샷(컷을 넘어도). 초안이 시작·끝 상태를 이어 맞추도록 앵커와 테이크 프레임을 보여 준다.

        앞 샷은 그 테이크의 마지막 프레임, 뒤 샷은 첫 프레임을 준다(채택본, 없으면 최신 완료 테이크). 초안을 쓰는 CLI는
        이 컷 폴더만 읽을 수 있어 그림은 context/ 아래로 복사한다. 업로드하는 레퍼런스가 아니다.
        S87(2026-12-10): 켜진 샷 앵커만 보고 쓰다 보니 다음 샷과 감정의 정도가 끊기고(C04 A→B),
        다가간 거리와 다음 샷 시작 거리가 달라 튀고(C04 D→C05 A), 다음 샷이 결과로 시작하는데 그 원인이 두 샷 어디에도 없었다(C11 B→C).
        """
        scene = record["scene"]
        records = [record if r["cut"] == record["cut"] else r for r in self.store.list_cuts(scene)]
        flat = [(r, s) for r in records for s in r.get("shots") or [] if structure.is_own(r, s)]
        keys = [structure.cover_key(c) for c in structure.covers_for(record)]
        spots = [i for i, (r, s) in enumerate(flat) if structure.origin_of(r, s) in keys]
        if not spots:
            return []
        found = []
        for position, index in (("앞", min(spots) - 1), ("뒤", max(spots) + 1)):
            if not 0 <= index < len(flat) or structure.origin_of(*flat[index]) in keys:
                continue
            owner, shot = flat[index]
            key = structure.origin_of(owner, shot)
            code = f"{owner['label']} 샷 {shot['label']}"
            files: list[dict[str, str]] = []
            anchors = [i for i in owner["inputs"] if i["kind"] in prompts.ANCHOR_KINDS and i.get("shot") == shot["label"] and i.get("status") == "ready" and i.get("file")]
            anchors.sort(key=lambda i: not i.get("use"))
            if anchors:
                source = self.store.resolve(scene, owner["label"], anchors[0]["file"])
                target = cut_dir / "context" / f"{'prev' if position == '앞' else 'next'}_{owner['label']}{shot['label']}_anchor{source.suffix.lower()}"
                if source.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists() or target.stat().st_size != source.stat().st_size or int(target.stat().st_mtime) != int(source.stat().st_mtime):
                        shutil.copy2(source, target)
                    files.append({"what": "앵커", "file": target.relative_to(cut_dir).as_posix()})
            done = [t for t in owner["takes"] if t.get("status") == "done" and t.get("file") and key in (structure.used_keys(owner, t) or set())]
            take = next((t for t in reversed(done) if t["id"] in owner["picked"]), done[-1] if done else None)
            state = f"채택 {take['id']}" if take and take["id"] in owner["picked"] else f"채택 전, 최신 {take['id']}" if take else "테이크 없음"
            if take:
                order = [structure.cover_key(c) for c in take.get("covers") or []]
                # 테이크가 여러 샷을 담았으면 그 샷이 테이크의 끝(앞 샷)이나 처음(뒤 샷)일 때만 프레임이 그 샷의 것이다.
                edge = not order or order[-1 if position == "앞" else 0] == key
                video = self.store.resolve(scene, owner["label"], take["file"])
                if edge and video.is_file():
                    word = "last" if position == "앞" else "first"
                    target = cut_dir / "context" / f"{'prev' if position == '앞' else 'next'}_{owner['label']}{shot['label']}_{Path(take['file']).stem}_{word}.jpg"
                    if not target.exists():
                        length = float((take.get("meta") or {}).get("duration") or media.info(video).get("duration") or 0)
                        try:
                            grabbed = takecheck.grab(video, max(length - 0.1, 0) if position == "앞" else 0, target)
                        except (takecheck.CheckError, OSError, subprocess.SubprocessError):
                            grabbed = None
                    else:
                        grabbed = target
                    if grabbed:
                        what = f"{take['id']}의 {'마지막' if position == '앞' else '첫'} 프레임"
                        files.append({"what": what, "file": target.relative_to(cut_dir).as_posix()})
            conti = [f"{label}: {shot[k]}" for k, label in prompts.CONTI_FIELDS if k in ("shot_size", "directing_point") and shot.get(k)]
            if shot.get("note"):
                conti.append(f"작업자 메모: {shot['note']}")
            found.append({"position": position, "where": code, "state": state, "conti": " / ".join(conti), "files": files})
        return found

    def _scenario_for(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """요청문에 넣을 시나리오: 씬 전체 원문과, 이번 생성이 담는 컷들의 부분(다른 컷에서 가져온 샷의 컷 포함)."""
        source, path = self._scenario_source(record["scene"])
        if path is None:
            return None
        try:
            text = scenario.decode(path.read_bytes())
        except (OSError, scenario.ScenarioError):
            return None
        parsed = scenario.parse(text)
        cuts = [int(record["cut"])]
        for shot in record.get("shots") or []:
            if shot.get("use") is not False:
                origin = int((shot.get("origin") or {}).get("cut") or record["cut"])
                if origin not in cuts:
                    cuts.append(origin)
        sections: list[dict[str, Any]] = []
        for cut in sorted(cuts):
            number = scenario.section_number(parsed, cut)
            if number is not None and all(s["number"] != number for s in sections):
                sections.append({"cut": cut, "number": number, **parsed["cuts"][number]})
        return {"source": source, "file": path.name, "header": parsed["header"], "text": text, "sections": sections}

    async def start_draft(
        self,
        scene: str,
        cut: int | str,
        *,
        instruction: str = "",
        base_version: int | None = None,
        base_take: str | None = None,
        seconds: int | None = None,
        fresh: bool = False,
        new_conversation: bool = False,
        model: str | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        """설정된 CLI로 스킬을 실행해 초안을 만든다. 수정 요청이 있으면 이전 초안을 고친 새 버전을 만든다.

        fresh면 이전 초안을 보지 않고 처음부터 다시 쓴다(instruction은 추가 지시로 쓴다).
        이 컷에 이어 가는 대화가 있으면 그 대화에서 쓰고, new_conversation이면 새 대화로 시작한다.
        model/effort를 주면 이번 초안만 환경설정 대신 그 값으로 실행한다(None이면 환경설정, 빈 문자열이면 CLI 기본값).
        모델이 컷 대화를 시작한 모델과 다르면 새 대화로 시작한다.
        """
        record = self.store.load(scene, cut)
        mode = prompts.infer_mode(record)
        skill = self.settings.get("skills").get(mode, "")
        skill_dir = self._skill_dir(skill)
        cli = self.settings.get("cli")
        if not clis.find(cli) and self._cli_runner is clis.run:
            raise ServiceError(f"{clis.NAMES[cli]}가 설치되어 있지 않습니다. 환경설정에서 다른 CLI를 고르거나 설치해 주세요.", 409)
        base_prompt, base_v, base_t = ("", None, None) if fresh else self._draft_base(record, base_version, base_take, instruction)
        seconds_fixed = bool(seconds)
        seconds = int(seconds or self._start_seconds(record, base_v, base_t))
        refs = prompts.ordered_refs(record, mode)
        cut_dir = self.store.cut_dir(scene, cut)
        cut_dir.mkdir(parents=True, exist_ok=True)
        scene_text = self._scenario_for(record)
        neighbors = self._neighbors(record, cut_dir)
        common = dict(
            skill=skill, mode=mode, seconds=seconds, seconds_fixed=seconds_fixed, refs=refs, cut_dir=cut_dir, instruction=instruction, base_prompt=base_prompt,
            neighbors=neighbors,
        )
        # 새 대화는 씬 시나리오 전체를 한 번 읽히고, 이어 가는 대화에는 이번 컷 부분만 다시 붙인다.
        request = prompts.build_request(record, scenario=scene_text, scenario_full=True, **common)
        request_cut = prompts.build_request(record, scenario=scene_text, scenario_full=False, **common)
        model = self.settings.model(cli) if model is None else str(model).strip()
        effort = self.settings.effort(cli) if effort is None else str(effort).strip()
        if effort and effort not in EFFORTS[cli]:
            allowed = ", ".join(EFFORTS[cli]) or "없음"
            raise ServiceError(f"{clis.NAMES[cli]}의 effort는 다음 중 하나여야 합니다: {allowed}")
        # Codex는 요청문의 경로만으로는 이미지를 열어 보지 않을 수 있어(측정에서 이미지를 연 기록이 없었다) 직접 붙인다.
        # 이미지마다 파일 크기·수정 시각을 표시로 남겨, 이어 가는 대화에서는 그 대화에 아직 없는(새로 들어왔거나 바뀐) 이미지만
        # 다시 열게 한다. 같은 이미지를 수정 요청마다 다시 넣으면 대화만 커진다.
        image_refs = [ref for ref in refs if media.is_image(cut_dir / ref["file"])]
        # 앞뒤 샷 그림도 같은 방식으로 붙인다(업로드하지 않는 참고 그림). 이어 가는 대화에서 번호 대신 이름으로 열게 한다.
        image_refs += [{"tag": f"{n['position']} 샷 {f['what']}", "file": f["file"]} for n in neighbors for f in n["files"]]
        marks = {ref["file"]: _image_mark(cut_dir / ref["file"]) for ref in image_refs}
        current = self._conversations(scene, cut).get(cli)
        seen = set((current or {}).get("images") or [])
        unseen = [ref for ref in image_refs if f"{ref['file']}|{marks[ref['file']]}" not in seen]
        # 이 컷의 대화를 쓰는(새로 여는 중이거나 이어 가는) 초안이 돌고 있을 때만 막는다. 대화 밖에서 따로 도는
        # 초안까지 세면, 여러 초안을 한꺼번에 돌린 뒤의 수정 요청이 대화를 못 쓴다(2026-11-24 S74 C01 v2).
        drafting_here = any(
            a["kind"] == "draft" and a["scene"] == scene and a["cut"] == cut_label(cut) and a["status"] == "running"
            and a.get("conversation") in ("new", "continue") and a.get("cli") == cli
            for a in self._activities.values()
        )
        note = None
        if cli not in clis.RESUMABLE:
            plan = "single"
        elif drafting_here:
            # 같은 대화에 두 요청이 동시에 들어가면 순서가 꼬인다. 이번 것은 대화 밖에서 한 번만 쓴다.
            plan, note = "single", "이 컷에서 다른 초안을 만드는 중이라 컷 대화를 쓰지 않고 따로 만들었습니다."
        elif new_conversation or not current:
            plan = "new"
        else:
            reason = self._stale_reason(current, model=model, skill=skill)
            plan, note = ("new", f"{reason}: 새 대화로 시작했습니다.") if reason else ("continue", None)
        activity = self._activity("draft", scene, cut, "프롬프트 수정" if base_prompt else "프롬프트 작성")
        how = {"continue": " · 컷 대화 이어 가기", "new": " · 새 대화 (스킬과 자료를 처음부터 읽음)"}.get(plan, "")
        activity["stage"] = f"{clis.NAMES[cli]} 실행 중{how}"
        activity["conversation"], activity["cli"] = plan, cli

        async def work() -> None:
            nonlocal plan, note

            def call(text: str, session: str | None, attach: list[dict[str, Any]]) -> clis.RunResult:
                # 읽기 권한은 이 컷 폴더만 준다. 컷의 입력 파일은 모두 여기 있고, 이어 갈 때도 처음 준 권한이 그대로 쓰인다.
                return self._cli_runner(
                    cli, text, model=model, effort=effort, cwd=skill_dir, read_dirs=[cut_dir], session=session,
                    images=[cut_dir / ref["file"] for ref in attach],
                )

            if plan == "continue":
                try:
                    result = await asyncio.to_thread(call, prompts.resume_request(request_cut, [ref["tag"] for ref in unseen]), current["id"], unseen)
                except clis.CliError as error:
                    # 대화 기록이 지워졌거나 로그인이 바뀐 경우. 새 대화로 다시 한다.
                    plan, note = "new", f"컷 대화를 이어 가지 못해 새 대화로 시작했습니다: {str(error)[:200]}"
                    activity["conversation"] = plan
                    activity["stage"] = f"{clis.NAMES[cli]} 실행 중 · 새 대화 (이어 가기 실패)"
                    result = await asyncio.to_thread(call, request, None, image_refs)
            else:
                result = await asyncio.to_thread(call, request, None, image_refs)
            activity["stage"] = f"{clis.NAMES[cli]} 완료"
            parsed = prompts.parse_output(result.text)
            if not parsed["prompt_en"]:
                raise ServiceError("CLI가 프롬프트를 돌려주지 않았습니다.")
            # 작업자가 길이를 정하지 않았으면 CLI가 내용에 맞게 정한 길이(설정 줄의 '길이:')를 초안 길이로 쓴다.
            # 생성은 초안 길이를 쓰므로 예상 크레딧도 따라간다.
            chosen = None if seconds_fixed else prompts.chosen_seconds(parsed["note"])
            final_seconds = chosen if chosen and pricing.MIN_SECONDS <= chosen <= pricing.MAX_SECONDS else seconds
            self._append_draft(
                scene,
                cut,
                {
                    "source": "cli",
                    "cli": cli,
                    "model": model,
                    "effort": effort,
                    "skill": skill,
                    "instruction": instruction.strip(),
                    "base_version": base_v,
                    "base_take": base_t,
                    "seconds": final_seconds,
                    # worker: 작업자가 정함, cli: 내용에 맞게 CLI가 정함, start: CLI가 길이를 적지 않아 출발값을 씀
                    "seconds_by": "worker" if seconds_fixed else ("cli" if final_seconds == chosen else "start"),
                    "seconds_start": seconds,
                    "prompt_en": parsed["prompt_en"],
                    "prompt_ko": parsed["prompt_ko"],
                    "note": parsed["note"],
                    "elapsed_s": result.elapsed_s,
                    # new: 새 대화로 시작(스킬·자료를 처음부터 읽음), continue: 컷 대화를 이어 감, single: 대화 밖에서 한 번
                    "conversation": plan,
                    "conversation_note": note,
                },
            )
            shown = [f"{file}|{mark}" for file, mark in marks.items()]
            self._record_conversation(scene, cut, cli, plan, result, model=model, skill=skill, images=shown)

        self._spawn(activity, work)
        return {"activity": activity, "cut": self.cut(scene, cut)}

    def _record_conversation(
        self, scene: str, cut: int | str, cli: str, plan: str, result: clis.RunResult, *, model: str, skill: str, images: list[str]
    ) -> None:
        if plan == "single" or not result.session:
            return
        data = self._conversations(scene, cut)
        if plan == "new" or cli not in data:
            data[cli] = {"id": result.session, "model": model or "", "skill": skill, "started_at": now_iso(), "drafts": 0, "context_tokens": 0, "images": []}
        item = data[cli]
        item["id"] = result.session
        item["drafts"] = int(item.get("drafts") or 0) + 1
        # 이 대화에 넣은 이미지(파일|크기-수정 시각). 다음 수정 요청은 여기 없는 이미지만 다시 연다.
        item["images"] = sorted(set(item.get("images") or []) | set(images))
        # 실행이 알려 준 대화 크기는 누적값이 아니라 지금 크기다.
        if result.context_tokens:
            item["context_tokens"] = int(result.context_tokens)
        if result.context_window:
            item["context_window"] = int(result.context_window)
        item["last_used_at"] = now_iso()
        self._save_conversations(scene, cut, data)

    def brief(self, scene: str, cut: int | str, *, instruction: str = "", base_version: int | None = None, seconds: int | None = None) -> dict[str, Any]:
        """대화 중인 에이전트가 직접 초안을 쓸 때 필요한 것: 읽을 스킬 파일과, CLI에 주는 것과 같은 작업 요청문."""
        record = self.store.load(scene, cut)
        mode = prompts.infer_mode(record)
        skill = self.settings.get("skills").get(mode, "")
        skill_dir = self._skill_dir(skill)
        base_prompt, base_v, _ = self._draft_base(record, base_version, None, instruction)
        seconds_fixed = bool(seconds)
        seconds = int(seconds or self._start_seconds(record, base_v, None))
        cut_dir = self.store.cut_dir(scene, cut)
        request = prompts.build_request(
            record,
            neighbors=self._neighbors(record, cut_dir),
            skill=skill,
            mode=mode,
            seconds_fixed=seconds_fixed,
            seconds=seconds,
            refs=prompts.ordered_refs(record, mode),
            cut_dir=cut_dir,
            instruction=instruction,
            base_prompt=base_prompt,
            scenario=self._scenario_for(record),
            scenario_full=True,
        )
        references = sorted(str(p) for p in (skill_dir / "references").glob("*") if p.is_file()) if (skill_dir / "references").is_dir() else []
        return {
            "skill": skill,
            "mode": mode,
            "seconds": seconds,
            # False면 seconds는 출발값이다. 내용에 맞게 정한 길이를 save_draft(seconds=…)로 저장한다.
            "seconds_fixed": seconds_fixed,
            "base_version": base_v,
            "skill_file": str(skill_dir / "SKILL.md"),
            "reference_files": references,
            "request": request,
        }

    def save_draft(
        self,
        scene: str,
        cut: int | str,
        *,
        prompt_en: str,
        prompt_ko: str = "",
        instruction: str = "",
        source: str = "manual",
        base_version: int | None = None,
        base_take: str | None = None,
        seconds: int | None = None,
        note: str = "",
        author: str = "",
    ) -> dict[str, Any]:
        """직접 고친 초안이나, 대화 중인 에이전트가 스킬로 쓴 초안을 새 버전으로 저장한다."""
        if not prompt_en.strip():
            raise ServiceError("영문 프롬프트가 비어 있습니다.")
        record = self.store.load(scene, cut)
        _, base_v, base_t = self._draft_base(record, base_version, base_take, instruction or "수정")
        mode = prompts.infer_mode(record)
        # 다른 샷으로 켜고 끈 뒤 앞 초안을 고쳐 저장하면, 고친 초안은 앞 초안의 샷과 레퍼런스 번호를 그대로 쓴다.
        # 같은 샷에서 시트만 켜고 끈 것이면 작업자가 번호를 맞춰 고쳤을 수 있으니 지금 구성을 기록한다.
        base = next((d for d in record["drafts"] if d["version"] == int(base_version)), None) if base_version else None
        keep_refs = None
        if base and base.get("refs"):
            now = prompts.ordered_refs(record, mode)
            if prompts.shots_in_refs(record, base["refs"]) != prompts.shots_in_refs(record, now):
                keep_refs = base["refs"]
        self._append_draft(
            scene,
            cut,
            {
                "source": source,
                "cli": author,
                "model": "",
                "effort": "",
                "skill": self.settings.get("skills").get(mode, ""),
                "instruction": instruction.strip(),
                "base_version": base_v,
                "base_take": base_t,
                "seconds": int(seconds or self._default_seconds(record)),
                "prompt_en": prompt_en.strip(),
                "prompt_ko": prompt_ko.strip(),
                "note": note.strip(),
                "elapsed_s": None,
            },
            refs=keep_refs,
        )
        return self.cut(scene, cut)

    # 생성 (Morphic) ---------------------------------------------------------
    def _spent_today(self) -> int:
        today = datetime.now().astimezone().date()
        total = 0
        for record in self.store.all_cuts():
            for take in record["takes"]:
                try:
                    created = datetime.fromisoformat(take["created_at"]).date()
                except (KeyError, ValueError):
                    continue
                if created != today or take["status"] in ("failed", "cancelled"):
                    continue
                charged = take.get("credits_charged")
                total += int(charged if charged is not None else take.get("credits_estimated") or 0)
            # 드래프트 1080p 완성은 따로 과금된다. 완성을 시작한 날로 센다.
            for take in record["takes"]:
                final = take.get("final") or {}
                try:
                    started = datetime.fromisoformat(final["created_at"]).date()
                except (KeyError, TypeError, ValueError):
                    continue
                if started != today or final.get("status") in ("failed", "cancelled"):
                    continue
                charged = final.get("credits_charged")
                total += int(charged if charged is not None else final.get("credits_estimated") or 0)
        return total

    def estimate(self, scene: str, cut: int | str, resolution: str | None = None, seconds: int | None = None, *, draft: bool = False) -> dict[str, Any]:
        record = self.store.load(scene, cut)
        try:
            result = self._estimate(record, resolution or self.settings.get("default_resolution"), int(seconds or self._default_seconds(record)), draft=draft)
        except ValueError as error:
            raise ServiceError(str(error)) from error
        limit = int(self.settings.get("daily_credit_limit") or 0)
        notice = prompts.idle_prop_notice(record)
        result.update({"spent_today": self._spent_today(), "daily_limit": limit, "notices": [notice] if notice else []})
        return result

    async def start_generate(
        self,
        scene: str,
        cut: int | str,
        *,
        confirmed_credits: int | None,
        draft_version: int | None = None,
        resolution: str | None = None,
        seconds: int | None = None,
        force_refs: bool = False,
        draft_mode: bool = False,
    ) -> dict[str, Any]:
        """Morphic에서 영상을 생성한다. 크레딧을 쓰므로 예상 크레딧을 확인한 값으로 받아야 실행한다.

        draft_mode면 Seedance 2.5 Draft(480p 미리보기)로 만든다. 마음에 들면 14일 안에 finalize로 같은 영상을 1080p로 완성한다.
        """
        project_id = self.settings.get("morphic_project_id")
        if not project_id:
            raise ServiceError("Morphic 프로젝트가 정해지지 않았습니다. 앱의 환경설정에서 본인 프로젝트를 골라 주세요.", 409)
        record = self.store.load(scene, cut)
        if not record["drafts"]:
            raise ServiceError("프롬프트 초안이 없습니다. 먼저 초안을 만들어 주세요.", 409)
        draft = record["drafts"][-1] if draft_version is None else next((d for d in record["drafts"] if d["version"] == int(draft_version)), None)
        if draft is None:
            raise ServiceError(f"없는 초안 버전입니다: {draft_version}", 404)
        mode = prompts.infer_mode(record)
        refs = prompts.ordered_refs(record, mode)
        if not refs:
            raise ServiceError("생성에 쓸 레퍼런스가 없습니다. 앵커샷을 먼저 준비해 주세요.", 409)
        now_map = [(r["tag"], r["input_id"]) for r in refs]
        draft_map = [(r["tag"], r["input_id"]) for r in draft.get("refs") or []]
        if draft_map and draft_map != now_map and not force_refs:
            # 다른 샷으로 옮겨 간 뒤 앞 샷의 초안으로 생성하면(샷마다 초안을 따로 만들고 오가며 생성하는 흐름),
            # 그 초안을 쓸 때의 켜고 끄기로 되돌린다. 같은 샷에서 시트만 바꾼 것은 작업자 의도일 수 있으니 묻는다.
            trial = json.loads(json.dumps(record))
            prompts.select_refs(trial, draft["refs"])
            moved = prompts.shots_in_refs(record, draft["refs"]) != prompts.shots_in_refs(record, refs)
            if moved and [(r["tag"], r["input_id"]) for r in prompts.ordered_refs(trial, prompts.infer_mode(trial))] == draft_map:
                self.store.mutate(scene, cut, lambda data: prompts.select_refs(data, draft["refs"]))
                record = self.store.load(scene, cut)
                mode = prompts.infer_mode(record)
                refs = prompts.ordered_refs(record, mode)
                now_map = draft_map
        if draft_map and draft_map != now_map and not force_refs:
            raise ServiceError(
                "초안을 만든 뒤 레퍼런스 구성이 바뀌어 @image/@video/@audio 번호가 맞지 않습니다. 초안을 다시 만들거나, 그대로 진행하려면 다시 확인해 주세요.",
                409,
                refs_changed=True,
            )
        self._check_audio_refs(record, refs)
        estimate = self.estimate(scene, cut, resolution, seconds or draft.get("seconds"), draft=draft_mode)
        if confirmed_credits is None or int(confirmed_credits) != estimate["total"]:
            raise ServiceError(
                f"예상 크레딧은 {estimate['total']}입니다. 이 값을 확인한 뒤 confirmed_credits에 넣어 다시 요청해 주세요.",
                409,
                estimate=estimate,
            )
        limit = estimate["daily_limit"]
        if limit and estimate["spent_today"] + estimate["total"] > limit:
            raise ServiceError(
                f"하루 한도 {limit} 크레딧을 넘습니다 (오늘 사용 {estimate['spent_today']}, 이번 예상 {estimate['total']}).", 409, estimate=estimate
            )
        created: dict[str, Any] = {}

        def apply(data: dict[str, Any]) -> None:
            take = {
                "id": self.store.next_take_id(data),
                "created_at": now_iso(),
                "draft_version": draft["version"],
                "prompt_en": draft["prompt_en"],
                "prompt_ko": draft.get("prompt_ko", ""),
                "instruction": draft.get("instruction", ""),
                "mode": mode,
                "model": estimate["model"],
                # 드래프트(480p 미리보기)면 14일 안에 1080p로 완성할 수 있다. 완성하면 final에 기록하고 file을 1080p로 바꾼다.
                "draft": bool(draft_mode),
                "final": None,
                "resolution": estimate["resolution"],
                "seconds": estimate["seconds"],
                "aspect_ratio": morphic.ASPECT,
                "refs": [{"tag": r["tag"], "input_id": r["input_id"], "title": r["title"]} for r in refs],
                "covers": structure.covers_for(record),
                "project_id": project_id,
                "project_name": self.settings.get("morphic_project_name"),
                "idempotency_key": uuid.uuid4().hex,
                "generation_id": None,
                "status": "queued",
                "stage": "업로드 준비",
                "error": None,
                "credits_estimated": estimate["total"],
                "credits_charged": None,
                "file": None,
                "memo": "",
                "finished_at": None,
            }
            data["takes"].append(take)
            created.update(take)

        self.store.mutate(scene, cut, apply)
        activity = self._activity("generate", scene, cut, f"{created['id']} 생성")
        self._spawn(activity, lambda: self._run_generate(scene, cut, created["id"], activity))
        return {"take": created, "cut": self.cut(scene, cut)}

    @staticmethod
    def _check_audio_refs(record: dict[str, Any], refs: list[dict[str, Any]]) -> None:
        """Morphic이 받는 오디오 레퍼런스 한도(개수·합친 길이)를 생성 전에 확인한다. 넘으면 크레딧을 쓰기 전에 알린다."""
        audios = [r for r in refs if r["media"] == "audio"]
        if len(audios) > prompts.AUDIO_MAX_COUNT:
            raise ServiceError(f"오디오 레퍼런스는 {prompts.AUDIO_MAX_COUNT}개까지 쓸 수 있습니다 (지금 {len(audios)}개). 몇 개를 '생성에 사용'에서 꺼 주세요.", 409)
        total = 0.0
        for ref in audios:
            item = next((i for i in record["inputs"] if i["id"] == ref["input_id"]), {})
            total += float((item.get("meta") or {}).get("duration") or 0)
        if total > prompts.AUDIO_MAX_SECONDS:
            raise ServiceError(f"오디오 레퍼런스는 합쳐서 {prompts.AUDIO_MAX_SECONDS}초까지입니다 (지금 {total:.1f}초). 몇 개를 '생성에 사용'에서 꺼 주세요.", 409)

    def _patch_take(self, scene: str, cut: int | str, take_id: str, fields: dict[str, Any]) -> None:
        def apply(data: dict[str, Any]) -> None:
            take = next((t for t in data["takes"] if t["id"] == take_id), None)
            if take is not None:
                take.update(fields)

        self.store.mutate(scene, cut, apply)

    async def _run_generate(self, scene: str, cut: int | str, take_id: str, activity: dict[str, Any]) -> None:
        label = cut_label(cut)
        try:
            record = self.store.load(scene, cut)
            take = next(t for t in record["takes"] if t["id"] == take_id)
            generation_id = take.get("generation_id")
            if not generation_id:
                image_ids: list[str] = []
                video_ids: list[str] = []
                audio_ids: list[str] = []
                for ref in take["refs"]:
                    item = next(i for i in record["inputs"] if i["id"] == ref["input_id"])
                    uploaded = item.get("morphic") or {}
                    if uploaded.get("project_id") != take["project_id"] or not uploaded.get("asset_id"):
                        activity["stage"] = f"업로드: {ref['title']}"
                        self._patch_take(scene, cut, take_id, {"stage": activity["stage"]})
                        name = f"{scene}_{label}_{item['kind']}" + (f"_{item['shot']}" if item.get("shot") else "") + (f"_{item['character_id']}" if item.get("character_id") else "")
                        asset = await self.morphic.upload(self.store.resolve(scene, cut, item["file"]), name, take["project_id"])
                        uploaded = {"asset_id": asset["id"], "project_id": take["project_id"], "name": name}
                        self._patch_input(scene, cut, item["id"], lambda i, _d, u=uploaded: i.update({"morphic": u}))
                    (video_ids if ref["tag"].startswith("@video") else audio_ids if ref["tag"].startswith("@audio") else image_ids).append(uploaded["asset_id"])
                activity["stage"] = "생성 요청"
                started = await self.morphic.generate_video(
                    prompt=take["prompt_en"],
                    project_id=take["project_id"],
                    seconds=take["seconds"],
                    resolution=take["resolution"],
                    image_asset_ids=image_ids,
                    video_asset_ids=video_ids,
                    audio_asset_ids=audio_ids,
                    max_credits=pricing.credit_cap(take["credits_estimated"]),
                    idempotency_key=take["idempotency_key"],
                    model=take.get("model") or pricing.MODEL,
                )
                generation_id = started["generation_id"]
                fields = {"generation_id": generation_id, "status": "running", "stage": "Morphic 생성 중"}
                if started.get("estimated_credits") is not None:
                    fields["credits_estimated"] = int(round(float(started["estimated_credits"])))
                self._patch_take(scene, cut, take_id, fields)
            activity["stage"] = "Morphic 생성 중"
            deadline = time.monotonic() + 45 * 60
            while True:
                states = await self.morphic.wait([generation_id], wait_seconds=30)
                state = states[0] if states else {"status": None}
                status = morphic.STATUS_MAP.get(str(state.get("status")), "running")
                if status == "done":
                    video = next((a for a in state.get("assets") or [] if a.get("type") == "video"), None) or next(iter(state.get("assets") or []), None)
                    if not video or not video.get("url"):
                        raise morphic.MorphicError("생성은 끝났지만 결과 영상을 찾지 못했습니다.")
                    relative = f"takes/{take_id}.mp4"
                    await self.morphic.download(video["url"], self.store.resolve(scene, cut, relative))
                    charged = state.get("credits_charged")
                    if charged is None:
                        try:
                            charged = (await self.morphic.call("get_generation_status", {"generation_id": generation_id})).get("credits_charged")
                        except Exception:
                            charged = None
                    self._patch_take(
                        scene,
                        cut,
                        take_id,
                        {
                            "status": "done",
                            "stage": "완료",
                            "file": relative,
                            "asset_id": video.get("id"),
                            "studio_url": video.get("studio_url"),
                            "credits_charged": int(round(float(charged))) if charged is not None else None,
                            "meta": media.info(self.store.resolve(scene, cut, relative)),
                            "finished_at": now_iso(),
                            # 드래프트를 1080p로 완성할 수 있는 기한. Morphic이 주면 그 값, 없으면 14일 뒤.
                            "final_expires_at": (
                                video.get("final_generation_expires_at")
                                or (datetime.now().astimezone() + timedelta(days=pricing.DRAFT_FINAL_DAYS)).isoformat(timespec="seconds")
                            )
                            if take.get("draft")
                            else None,
                        },
                    )
                    await self._auto_check(scene, cut, take_id, activity)
                    return
                if status in ("failed", "cancelled"):
                    raise morphic.MorphicError(state.get("error_message") or ("생성이 취소되었습니다." if status == "cancelled" else "Morphic에서 생성에 실패했습니다."))
                if time.monotonic() > deadline:
                    raise morphic.MorphicError("45분이 지나도 생성이 끝나지 않았습니다. Morphic에서 상태를 확인해 주세요.")
                if self._poll < 1:
                    await asyncio.sleep(self._poll)
        except Exception as error:
            message = str(error)
            quoted = pricing.quoted_price(message)
            if quoted is not None:
                # 확인받은 금액(=상한)보다 실제 가격이 높아 Morphic이 과금 없이 거절했다. 같은 조건의 다음 예상에 그 가격을 쓴다.
                record = self.store.load(scene, cut)
                take = next((t for t in record["takes"] if t["id"] == take_id), None)
                if take:
                    key = pricing.quote_key(take.get("model") or pricing.MODEL, take["resolution"], take["seconds"], self._take_durations(record, take))
                    self.settings.update({"price_quotes": {key: quoted}})
                message = (
                    f"Morphic이 알려 준 실제 가격 {quoted:,.0f} 크레딧이 확인한 금액보다 높아 과금 없이 거절됐습니다. "
                    f"다시 생성하면 {quoted:,.0f} 크레딧으로 확인받습니다."
                )
            self._patch_take(scene, cut, take_id, {"status": "failed", "stage": "실패", "error": message, "credits_charged": 0, "finished_at": now_iso()})
            raise

    # 드래프트 1080p 완성 -------------------------------------------------------------
    def _final_target(self, record: dict[str, Any], take_id: str) -> dict[str, Any]:
        take = next((t for t in record["takes"] if t["id"] == take_id), None)
        if take is None:
            raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
        if not take.get("draft"):
            raise ServiceError(f"{take_id}는 드래프트로 만든 테이크가 아닙니다. 1080p 완성은 Seedance 2.5 Draft 테이크만 됩니다.", 409)
        if take["status"] != "done" or not take.get("asset_id"):
            raise ServiceError(f"{take_id}는 아직 생성이 끝나지 않았습니다.", 409)
        final = take.get("final") or {}
        if final.get("status") in RUNNING:
            raise ServiceError(f"{take_id}는 이미 1080p로 완성하는 중입니다.", 409)
        if final.get("status") == "done":
            raise ServiceError(f"{take_id}는 이미 1080p로 완성했습니다.", 409)
        expires = take.get("final_expires_at")
        if expires:
            try:
                if datetime.fromisoformat(expires) < datetime.now().astimezone():
                    raise ServiceError(f"{take_id}는 1080p로 완성할 수 있는 기한({expires[:10]})이 지났습니다. 새로 드래프트를 만들어야 합니다.", 409)
            except ValueError:
                pass
        return take

    def finalize_estimate(self, scene: str, cut: int | str, take_id: str) -> dict[str, Any]:
        """드래프트를 1080p로 완성하는 예상 크레딧. 실제 단가를 아직 모르면 1080p 새 생성 단가를 상한으로 준다(exact=False)."""
        take = self._final_target(self.store.load(scene, cut), take_id)
        result = pricing.finalize_estimate(take["seconds"], float(self.settings.get("final_credits_per_second") or 0))
        limit = int(self.settings.get("daily_credit_limit") or 0)
        result.update({"take": take_id, "resolution": "1080p", "spent_today": self._spent_today(), "daily_limit": limit})
        return result

    async def start_finalize(self, scene: str, cut: int | str, take_id: str, *, confirmed_credits: int | None) -> dict[str, Any]:
        """드래프트 테이크를 같은 영상의 1080p로 완성한다. 크레딧을 쓰므로 예상(또는 상한) 크레딧을 확인한 값으로 받아야 실행한다."""
        record = self.store.load(scene, cut)
        take = self._final_target(record, take_id)
        estimate = self.finalize_estimate(scene, cut, take_id)
        if confirmed_credits is None or int(confirmed_credits) != estimate["total"]:
            word = "예상 크레딧" if estimate["exact"] else "최대 크레딧(실제 단가를 아직 몰라 1080p 새 생성 단가로 잡은 상한)"
            raise ServiceError(f"{word}은 {estimate['total']}입니다. 이 값을 확인한 뒤 confirmed_credits에 넣어 다시 요청해 주세요.", 409, estimate=estimate)
        limit = estimate["daily_limit"]
        if limit and estimate["spent_today"] + estimate["total"] > limit:
            raise ServiceError(f"하루 한도 {limit} 크레딧을 넘습니다 (오늘 사용 {estimate['spent_today']}, 이번 {estimate['total']}).", 409, estimate=estimate)
        final = {
            "status": "queued",
            "stage": "완성 요청",
            "created_at": now_iso(),
            "generation_id": None,
            "idempotency_key": uuid.uuid4().hex,
            "credits_estimated": estimate["total"],
            "credits_exact": estimate["exact"],
            "max_credits": estimate["max_credits"],
            "credits_charged": None,
            "file": None,
            "error": None,
            "finished_at": None,
        }
        self._patch_take(scene, cut, take["id"], {"final": final})
        activity = self._activity("generate", scene, cut, f"{take['id']} 1080p 완성")
        self._spawn(activity, lambda: self._run_finalize(scene, cut, take["id"], activity))
        return {"take": take["id"], "final": final, "cut": self.cut(scene, cut)}

    def _patch_final(self, scene: str, cut: int | str, take_id: str, fields: dict[str, Any]) -> None:
        def apply(data: dict[str, Any]) -> None:
            take = next((t for t in data["takes"] if t["id"] == take_id), None)
            if take is not None and isinstance(take.get("final"), dict):
                take["final"].update(fields)

        self.store.mutate(scene, cut, apply)

    async def _run_finalize(self, scene: str, cut: int | str, take_id: str, activity: dict[str, Any]) -> None:
        try:
            take = next(t for t in self.store.load(scene, cut)["takes"] if t["id"] == take_id)
            final = take["final"]
            generation_id = final.get("generation_id")
            if not generation_id:
                activity["stage"] = "1080p 완성 요청"
                started = await self.morphic.finalize_draft(
                    asset_id=take["asset_id"], project_id=take["project_id"], max_credits=final["max_credits"], idempotency_key=final["idempotency_key"]
                )
                generation_id = started["generation_id"]
                fields = {"generation_id": generation_id, "status": "running", "stage": "Morphic 1080p 완성 중"}
                if started.get("estimated_credits") is not None:
                    fields["credits_estimated"] = int(round(float(started["estimated_credits"])))
                    fields["credits_exact"] = True
                self._patch_final(scene, cut, take_id, fields)
            activity["stage"] = "Morphic 1080p 완성 중"
            deadline = time.monotonic() + 45 * 60
            while True:
                states = await self.morphic.wait([generation_id], wait_seconds=30)
                state = states[0] if states else {"status": None}
                status = morphic.STATUS_MAP.get(str(state.get("status")), "running")
                if status == "done":
                    video = next((a for a in state.get("assets") or [] if a.get("type") == "video"), None) or next(iter(state.get("assets") or []), None)
                    if not video or not video.get("url"):
                        raise morphic.MorphicError("완성은 끝났지만 결과 영상을 찾지 못했습니다.")
                    relative = f"takes/{take_id}_1080p.mp4"
                    await self.morphic.download(video["url"], self.store.resolve(scene, cut, relative))
                    charged = state.get("credits_charged")
                    if charged is None:
                        try:
                            charged = (await self.morphic.call("get_generation_status", {"generation_id": generation_id})).get("credits_charged")
                        except Exception:
                            charged = None
                    charged = int(round(float(charged))) if charged is not None else None
                    meta = media.info(self.store.resolve(scene, cut, relative))

                    def apply(data: dict[str, Any]) -> None:
                        item = next(t for t in data["takes"] if t["id"] == take_id)
                        # 이어보기·채택·내보내기가 그대로 1080p를 쓰도록 테이크의 영상을 바꾸고 480p는 따로 남긴다.
                        item["draft_file"], item["draft_meta"], item["draft_resolution"] = item.get("file"), item.get("meta"), item.get("resolution")
                        item.update({"file": relative, "meta": meta, "resolution": "1080p"})
                        item["final"].update(
                            {
                                "status": "done",
                                "stage": "완료",
                                "file": relative,
                                "asset_id": video.get("id"),
                                "studio_url": video.get("studio_url"),
                                "credits_charged": charged,
                                "finished_at": now_iso(),
                            }
                        )

                    self.store.mutate(scene, cut, apply)
                    if charged and take.get("seconds"):
                        # 다음 완성부터는 실제 단가로 예상한다.
                        self.settings.update({"final_credits_per_second": round(charged / float(take["seconds"]), 6)})
                    # 1080p 완성은 같은 영상을 다시 렌더링한 것이라 다시 검사하지 않는다. 드래프트 때의 검사·검수가 그대로 간다.
                    return
                if status in ("failed", "cancelled"):
                    raise morphic.MorphicError(state.get("error_message") or ("완성이 취소되었습니다." if status == "cancelled" else "Morphic에서 1080p 완성에 실패했습니다."))
                if time.monotonic() > deadline:
                    raise morphic.MorphicError("45분이 지나도 1080p 완성이 끝나지 않았습니다. Morphic에서 상태를 확인해 주세요.")
                if self._poll < 1:
                    await asyncio.sleep(self._poll)
        except Exception as error:
            message = str(error)
            quoted = pricing.quoted_price(message)
            if quoted is not None:
                # Morphic이 상한(max_credits)보다 비싸 과금 없이 거절하며 실제 가격을 알려 준 경우(2026-11-24: 15초 1,279,
                # 상한 1,275). 그 가격으로 단가를 배워 다음에 누르면 실제 가격으로 확인받는다.
                seconds = float(next((t for t in self.store.load(scene, cut)["takes"] if t["id"] == take_id), {}).get("seconds") or 0)
                if seconds:
                    self.settings.update({"final_credits_per_second": round(quoted / seconds, 6)})
                message = (
                    f"Morphic이 알려 준 실제 가격 {quoted:,.0f} 크레딧이 확인한 상한보다 높아 과금 없이 거절됐습니다. "
                    f"다시 누르면 {quoted:,.0f} 크레딧으로 확인받습니다."
                )
            self._patch_final(scene, cut, take_id, {"status": "failed", "stage": "실패", "error": message, "credits_charged": 0, "finished_at": now_iso()})
            raise

    async def resume_pending(self) -> int:
        """앱을 다시 켰을 때, 끝나지 않은 전처리와 생성을 이어서 지켜본다."""
        resumed = 0
        for record in self.store.all_cuts():
            scene, label = record["scene"], record["label"]
            for item in record["inputs"]:
                if item.get("status") not in RUNNING:
                    continue
                if (item.get("job") or {}).get("id") and self.settings.get("d3d_url"):
                    activity = self._activity("prep", scene, label, f"{item.get('title') or item['kind']} (이어서 확인)")
                    self._spawn(activity, lambda s=scene, c=label, i=item["id"], a=activity: self._run_prep(s, c, i, a))
                    resumed += 1
                else:
                    self._patch_input(scene, label, item["id"], lambda i, _d: i.update({"status": "error", "error": "앱이 꺼지면서 중단되었습니다."}))
            for take in record["takes"]:
                final = take.get("final") or {}
                if final.get("status") in RUNNING:
                    if final.get("generation_id"):
                        activity = self._activity("generate", scene, label, f"{take['id']} 1080p 완성 (이어서 확인)")
                        self._spawn(activity, lambda s=scene, c=label, t=take["id"], a=activity: self._run_finalize(s, c, t, a))
                        resumed += 1
                    else:
                        self._patch_final(scene, label, take["id"], {"status": "failed", "stage": "실패", "error": "완성 요청 전에 앱이 꺼졌습니다. 과금되지 않았습니다.", "credits_charged": 0})
                if take["status"] not in RUNNING:
                    continue
                if take.get("generation_id"):
                    activity = self._activity("generate", scene, label, f"{take['id']} 생성 (이어서 확인)")
                    self._spawn(activity, lambda s=scene, c=label, t=take["id"], a=activity: self._run_generate(s, c, t, a))
                    resumed += 1
                else:
                    self._patch_take(scene, label, take["id"], {"status": "failed", "stage": "실패", "error": "생성 요청 전에 앱이 꺼졌습니다. 과금되지 않았습니다.", "credits_charged": 0})
        return resumed

    # 채택, 메모 --------------------------------------------------------------
    def pick(self, scene: str, cut: int | str, take_id: str | None, on: bool = True, shots: list[str] | None = None) -> dict[str, Any]:
        """테이크를 채택하거나(on) 채택을 푼다. 한 작업 단위에서 쓰는 샷이 겹치지 않는 테이크는 함께 채택할 수 있다.

        shots를 주면 그 테이크에서 그 샷들만 쓴다(담은 샷 라벨). 이미 채택된 테이크에 주면 쓰는 샷만 바꾼다.
        새로 채택한 테이크와 쓰는 샷이 겹치는 채택본은 겹친 샷만 내준다: T1(A~D) 채택 뒤 T2(A)를 채택하면 T1은 B~D만 쓴다.
        내줄 샷밖에 없으면 그 채택은 풀린다. 샷 정보가 없는 옛 테이크는 통째로 바뀐다. take_id가 None이면 모두 푼다.
        """
        replaced: list[str] = []
        trimmed: list[str] = []

        def apply(data: dict[str, Any]) -> None:
            if take_id is None:
                data["picked"] = []
                for t in data["takes"]:
                    t.pop("used", None)
                return
            take = next((t for t in data["takes"] if t["id"] == take_id), None)
            if take is None:
                raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
            if not on:
                data["picked"] = [p for p in data["picked"] if p != take_id]
                take.pop("used", None)
                return
            if take["status"] != "done":
                raise ServiceError("완료된 테이크만 채택할 수 있습니다.", 409)
            covers = take.get("covers") or []
            if shots is not None:
                wanted = {str(x) for x in shots}
                chosen = [c for c in covers if str(c.get("shot") or c["label"]) in wanted]
                if not covers:
                    raise ServiceError("이 테이크는 담은 샷 기록이 없어 일부만 채택할 수 없습니다.", 409)
                if not chosen:
                    raise ServiceError("쓸 샷을 하나 이상 골라 주세요.", 409)
                if len(chosen) < len(covers):
                    take["used"] = chosen
                else:
                    take.pop("used", None)
            elif take_id not in data["picked"]:
                take.pop("used", None)
            mine = structure.used_keys(data, take)
            keep = []
            for other_id in data["picked"]:
                other = next((t for t in data["takes"] if t["id"] == other_id), None)
                if other is None or other_id == take_id:
                    continue
                if not structure.overlaps(data, take, other):
                    keep.append(other_id)
                    continue
                rest = [c for c in structure.used_covers(other) if mine is not None and structure.cover_key(c) not in mine]
                if structure.take_keys(data, other) is None or not rest:
                    other.pop("used", None)
                    replaced.append(other_id)
                    continue
                other["used"] = rest
                trimmed.append(other_id)
                keep.append(other_id)
            data["picked"] = keep + [take_id]

        self.store.mutate(scene, cut, apply)
        result = self.cut(scene, cut)
        result["pick_replaced"] = replaced
        result["pick_trimmed"] = trimmed
        return result

    def memo(self, scene: str, cut: int | str, take_id: str, text: str) -> dict[str, Any]:
        def apply(data: dict[str, Any]) -> None:
            take = next((t for t in data["takes"] if t["id"] == take_id), None)
            if take is None:
                raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
            take["memo"] = text.strip()

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    # 테이크 검사, 검수 기록 ---------------------------------------------------
    # 생성이 끝나면 기계 검사를 자동으로 돌려 테이크에 check로 남긴다. 판정이 아니라 표시용이다(채택을 막지 않는다).
    # 대화로 일을 시킨 에이전트는 inspect_take로 그 결과와 검수용 이미지를 받아 눈으로 보고, 판단을 review로 남긴다.
    # review는 작업자 메모(memo)와 따로 둔다.
    REVIEW_VERDICTS = ("ok", "check", "problem")

    async def _auto_check(self, scene: str, cut: int | str, take_id: str, activity: dict[str, Any]) -> None:
        activity["stage"] = "자동 검사"
        try:
            await asyncio.to_thread(self.check_take, scene, cut, take_id)
        except Exception as error:  # 검사가 안 돼도 생성 결과는 그대로 둔다
            self._patch_take(scene, cut, take_id, {"check": {"verdict": "error", "issues": [f"자동 검사를 못 했습니다: {error}"], "at": now_iso()}})

    def _check_inputs(self, record: dict[str, Any], take: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
        """(담은 샷 라벨 순서, 실제로 보낸 앵커 [{shot, file}] 샷 순서)."""
        labels = [str(c.get("shot") or c.get("label")) for c in take.get("covers") or []]
        if not labels:
            labels = [s["label"] for s in record.get("shots") or [] if s.get("use") is not False]
        inputs = {i["id"]: i for i in record["inputs"]}
        anchors = []
        for ref in take.get("refs") or []:
            item = inputs.get(ref["input_id"])
            if item and item["kind"] in prompts.ANCHOR_KINDS and item.get("file"):
                anchors.append({"shot": item.get("shot"), "file": str(self.store.resolve(record["scene"], record["label"], item["file"]))})
        order = {label: index for index, label in enumerate(labels)}
        anchors.sort(key=lambda a: order.get(a["shot"], len(order)))
        return labels, anchors

    def check_take(self, scene: str, cut: int | str, take_id: str) -> dict[str, Any]:
        """테이크 영상을 기계 검사하고 검수용 이미지를 takes/<id>_check/에 만든 뒤 테이크의 check에 남긴다."""
        record = self.store.load(scene, cut)
        take = next((t for t in record["takes"] if t["id"] == take_id), None)
        if take is None:
            raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
        if take["status"] != "done" or not take.get("file"):
            raise ServiceError(f"{take_id}는 아직 영상이 없습니다.", 409)
        video = self.store.resolve(scene, cut, take["file"])
        folder = f"takes/{take_id}_check"
        out_dir = self.store.resolve(scene, cut, folder)
        if out_dir.is_dir():
            shutil.rmtree(out_dir, ignore_errors=True)
        labels, anchors = self._check_inputs(record, take)
        try:
            result = takecheck.check(
                video, covers=labels, anchors=anchors, seconds=take.get("seconds"), length=(media.info(video) or {}).get("duration"), out_dir=out_dir
            )
        except takecheck.CheckError as error:
            raise ServiceError(str(error), 409) from error
        result["images"] = [{**image, "file": f"{folder}/{Path(image['file']).name}"} for image in result["images"]]
        result.update({"version": takecheck.VERSION, "file": take["file"], "at": now_iso()})
        self._patch_take(scene, cut, take_id, {"check": result})
        return result

    def inspect_take(self, scene: str, cut: int | str, take_id: str, *, refresh: bool = False) -> dict[str, Any]:
        """검수 재료: 기계 검사 결과(없거나 영상이 바뀌었으면 새로 검사), 검수용 이미지의 경로, 프롬프트, 담은 샷의 콘티."""
        record = self.store.load(scene, cut)
        take = next((t for t in record["takes"] if t["id"] == take_id), None)
        if take is None:
            raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
        check = take.get("check") or {}
        # 1080p 완성본은 드래프트(480p)와 같은 영상이므로 드래프트 때 검사한 결과를 그대로 쓴다.
        checked = check.get("file") in {take.get("file"), take.get("draft_file")}
        if refresh or not checked or check.get("version") != takecheck.VERSION:
            check = self.check_take(scene, cut, take_id)
        images = [{**image, "path": str(self.store.resolve(scene, cut, image["file"]))} for image in check.get("images") or []]
        shots = {s["label"]: s for s in record.get("shots") or []}
        conti = []
        for label in self._check_inputs(record, take)[0]:
            shot = shots.get(label) or {}
            parts = [f"{name}: {shot[key]}" for key, name in prompts.CONTI_FIELDS if shot.get(key)]
            if shot.get("note"):
                parts.append(f"작업자 메모: {shot['note']}")
            summary = shot.get("summary") or {}
            if summary.get("target_summary"):
                parts.append(f"내용: {summary['target_summary']}")
            conti.append({"shot": label, "seconds": shot.get("runtime_seconds"), "notes": " / ".join(parts)})
        return {
            "scene": record["scene"],
            "cut": record["label"],
            "take": take_id,
            "mode": take.get("mode"),
            "resolution": take.get("resolution"),
            "seconds": take.get("seconds"),
            "video": str(self.store.resolve(scene, cut, take["file"])),
            "check": {**{k: v for k, v in check.items() if k != "images"}, "images": images},
            "prompt_en": take.get("prompt_en", ""),
            "prompt_ko": take.get("prompt_ko", ""),
            "refs": take.get("refs") or [],
            "conti": conti,
            "memo": take.get("memo", ""),
            "review": take.get("review"),
        }

    def take_zoom(self, scene: str, cut: int | str, take_id: str, at: float, region: list[float]) -> dict[str, Any]:
        """at초 프레임의 일부(x, y, w, h: 화면 비율)를 단순 확대한 이미지."""
        record = self.store.load(scene, cut)
        take = next((t for t in record["takes"] if t["id"] == take_id), None)
        if take is None or not take.get("file"):
            raise ServiceError(f"영상이 있는 테이크가 아닙니다: {take_id}", 404)
        if len(region) != 4:
            raise ServiceError("region은 [x, y, w, h] (화면 비율 0~1)로 주세요.", 422)
        name = f"takes/{take_id}_check/zoom_{float(at):.2f}_" + "_".join(f"{float(v):.2f}" for v in region) + ".jpg"
        try:
            made = takecheck.zoom(self.store.resolve(scene, cut, take["file"]), float(at), tuple(region), self.store.resolve(scene, cut, name))
        except takecheck.CheckError as error:
            raise ServiceError(str(error), 409) from error
        if not made:
            raise ServiceError("그 시각의 프레임을 꺼내지 못했습니다.", 409)
        return {"path": str(made), "file": name, "caption": f"{take_id} {float(at):.2f}초, 영역 {region} 확대 (단순 확대)"}

    def take_strip(self, scene: str, cut: int | str, take_id: str, start: float, end: float, fps: float = 4, region: list[float] | None = None) -> dict[str, Any]:
        """start~end초를 fps로 뽑아 한 장에 격자로 붙인 이미지(region이 있으면 그 부분만). 동작이 이어지는지 볼 때 쓴다."""
        record = self.store.load(scene, cut)
        take = next((t for t in record["takes"] if t["id"] == take_id), None)
        if take is None or not take.get("file"):
            raise ServiceError(f"영상이 있는 테이크가 아닙니다: {take_id}", 404)
        if region is not None and len(region) != 4:
            raise ServiceError("region은 [x, y, w, h] (화면 비율 0~1)로 주세요.", 422)
        key = f"{float(start):.2f}_{float(end):.2f}_{float(fps):g}" + ("_" + "_".join(f"{float(v):.2f}" for v in region) if region else "")
        name = f"takes/{take_id}_check/strip_{key}.jpg"
        try:
            made, times, cols = takecheck.strip(self.store.resolve(scene, cut, take["file"]), float(start), float(end), float(fps), tuple(region) if region else None, self.store.resolve(scene, cut, name))
        except takecheck.CheckError as error:
            raise ServiceError(str(error), 409) from error
        if not made:
            raise ServiceError("그 구간의 프레임을 꺼내지 못했습니다.", 409)
        where = f", 영역 {region}" if region else ""
        caption = f"{take_id} {times[0]:.2f}~{times[-1]:.2f}초 연속 프레임 {len(times)}장{where} — 왼쪽 위부터 시간 순, 한 줄에 {cols}장: " + ", ".join(f"{x:.2f}" for x in times)
        return {"path": str(made), "file": name, "times": times, "caption": caption}

    def review(self, scene: str, cut: int | str, take_id: str, *, verdict: str, notes: str = "", revision: str = "", by: str = "") -> dict[str, Any]:
        """검수 판단을 테이크에 남긴다. verdict: ok(문제없음)·check(사람이 볼 것)·problem(문제 있음). 빈 verdict면 지운다."""
        verdict = (verdict or "").strip()
        if verdict and verdict not in self.REVIEW_VERDICTS:
            raise ServiceError(f"verdict는 {', '.join(self.REVIEW_VERDICTS)} 중 하나입니다.", 422)

        def apply(data: dict[str, Any]) -> None:
            take = next((t for t in data["takes"] if t["id"] == take_id), None)
            if take is None:
                raise ServiceError(f"없는 테이크입니다: {take_id}", 404)
            if not verdict:
                take.pop("review", None)
                return
            take["review"] = {"verdict": verdict, "notes": notes.strip(), "revision": revision.strip(), "by": by.strip(), "at": now_iso()}

        self.store.mutate(scene, cut, apply)
        return self.cut(scene, cut)

    # 씬 이어보기, 내보내기 ----------------------------------------------------
    def export_dir(self, scene: str) -> Path:
        return self.settings.work_dir() / "exports" / paths.safe_name(scene)

    def reel(self, scene: str) -> dict[str, Any]:
        """씬을 순서대로 이어 볼 목록. 한 칸은 테이크 하나이고, 그 테이크가 담은 샷(컷 전체일 수도, 몇 샷일 수도)을 나타낸다."""
        records = self.store.list_cuts(scene)
        covered, _ = structure.scene_coverage(records)
        conflicts = [f"{structure.cut_code(cut)} 샷 {label}: {', '.join(by)}에 모두 들어 있습니다" for (cut, label), by in sorted(covered.items()) if len(by) > 1]
        segments = []
        total = 0.0
        for record in records:
            label = record["label"]
            running = any(t["status"] in RUNNING for t in record["takes"])
            base = {"cut": record["cut"], "label": label, "title": record.get("title") or "", "running": running}
            done = [t for t in record["takes"] if t["status"] == "done" and t.get("file")]
            elsewhere = structure.covered_elsewhere(record, covered)
            chosen = structure.chosen_takes(record, include_unpicked=True, elsewhere=elsewhere)
            if not chosen:
                # 샷이 모두 다른 컷의 채택본에 담겼으면 빈 칸도 두지 않는다.
                if not structure.done_elsewhere(record, elsewhere):
                    segments.append({**base, "key": label, "name": label, "picked": False, "take": None, "takes": []})
                continue
            for take in chosen:
                # 바꿔 끼워 볼 수 있는 것은 같은 샷을 담은 테이크뿐이다.
                takes = [
                    {
                        "id": t["id"],
                        "url": self._file_url(scene, label, t["file"]),
                        "seconds": (t.get("meta") or {}).get("duration") or t.get("seconds"),
                        "resolution": t.get("resolution"),
                        "memo": t.get("memo") or "",
                        "picked": t["id"] in record["picked"],
                        "range": None,
                    }
                    for t in (done if not structure.is_partial(take) else [take])
                    if structure.same_cover(record, t, take)
                ]
                shown = next(t for t in takes if t["id"] == take["id"])
                if structure.is_partial(take):
                    # 일부만 쓰는 테이크는 쓰는 부분만 재생한다(떨어진 구간이 여럿이면 처음부터 끝까지).
                    ranges = self._used_ranges(record, take)
                    if ranges:
                        shown["range"] = [ranges[0][0], ranges[-1][1]]
                        shown["seconds"] = round(ranges[-1][1] - ranges[0][0], 2)
                total += float(shown["seconds"] or 0)
                segments.append(
                    {
                        **base,
                        "key": f"{label}:{structure.export_stem(record, take)}",
                        "name": structure.covers_text(record, take, used=True),
                        "picked": take["id"] in record["picked"],
                        "take": take["id"],
                        "takes": takes,
                    }
                )
        folder = self.export_dir(scene)
        return {
            "scene": scene,
            "cuts": segments,
            "playable": sum(1 for s in segments if s["take"]),
            "picked": sum(1 for s in segments if s["picked"]),
            "seconds": round(total, 1),
            "conflicts": conflicts,
            "export_folder": str(folder),
            "exported": folder.is_dir() and any(folder.glob("*.mp4")),
        }

    def export_scene(self, scene: str, *, joined: bool = False, include_unpicked: bool = False, package: bool = False) -> dict[str, Any]:
        """채택본을 순서대로 한 폴더에 모은다. 편집 프로그램에 이름순으로 끌어다 놓으면 순서대로 들어간다.

        이름은 테이크가 담은 샷을 따른다: 컷 전체면 <씬>_C03.mp4, 몇 샷이면 <씬>_C01AB.mp4, 컷을 넘으면 <씬>_C01C-C02A.mp4.
        테이크 번호는 이름에 넣지 않는다. 채택을 바꾸고 다시 내보내면 같은 파일이 바뀌어 편집 프로젝트가 따라온다.
        같은 폴더에 클립을 순서대로 놓은 프리미어 시퀀스 XML(<씬>.xml)도 쓴다.
        package=True면 편집자에게 넘길 <씬>_편집용.zip(합본 + clips 폴더의 개별 클립 + XML + 목록)도 만든다. 합본이 들어가므로 joined도 켠다.
        """
        try:
            return self._export_scene(scene, joined=joined, include_unpicked=include_unpicked, package=package)
        except PermissionError as error:
            # Windows에서는 플레이어·프리미어·압축 프로그램이 연 파일을 바꾸거나 지울 수 없다. 500 대신 어느 파일인지 알려 준다.
            # 임시 파일을 바꿔 넣다 막히면(os.replace) filename은 임시 파일, filename2가 열려 있는 파일이다.
            locked = error.filename2 or error.filename
            name = Path(locked).name if locked else "내보낸 파일 중 하나"
            raise ServiceError(
                f"{name}이(가) 다른 프로그램(영상 플레이어, 프리미어, 압축 프로그램, 탐색기 미리 보기 등)에서 열려 있어 바꾸지 못했습니다. 그 파일을 닫고 다시 내보내 주세요.",
                409,
            ) from error

    def _export_scene(self, scene: str, *, joined: bool, include_unpicked: bool, package: bool) -> dict[str, Any]:
        joined = joined or package
        prefix = paths.safe_name(scene)
        folder = self.export_dir(scene)
        files: list[dict[str, Any]] = []
        sources: list[Path] = []
        takes: list[dict[str, Any]] = []
        skipped: list[str] = []
        records = self.store.list_cuts(scene)
        covered, _ = structure.scene_coverage(records)
        for record in records:
            elsewhere = structure.covered_elsewhere(record, covered)
            chosen = []
            for take in structure.chosen_takes(record, include_unpicked=include_unpicked, elsewhere=elsewhere):
                source = self.store.resolve(scene, record["label"], take["file"])
                if source.is_file():
                    chosen.append((take, source))
            if not chosen:
                if not structure.done_elsewhere(record, elsewhere):
                    skipped.append(record["label"])
                continue
            for take, source in chosen:
                name = f"{prefix}_{structure.export_stem(record, take)}{source.suffix.lower()}"
                if any(item["name"] == name for item in files):
                    name = f"{prefix}_{structure.export_stem(record, take)}_{take['id']}{source.suffix.lower()}"
                partial = structure.is_partial(take)
                sources.append(source)
                takes.append(take)
                files.append(
                    {
                        "cut": record["label"],
                        "covers": structure.covers_text(record, take, used=True),
                        "take": take["id"],
                        "picked": take["id"] in record["picked"],
                        "name": name,
                        # 일부만 쓰는 테이크: 파일은 통째로 두고, 쓰는 구간(초)을 시퀀스와 합본에서 잘라 쓴다.
                        "partial": partial,
                        "unused": [str(c.get("shot") or c["label"]) for c in take.get("covers") or [] if c not in structure.used_covers(take)] if partial else [],
                        "ranges": self._used_ranges(record, take) if partial else None,
                    }
                )
        if not files:
            hint = "" if include_unpicked else " 채택 전인 컷도 넣으려면 '채택 안 된 컷은 최신 테이크로'를 켜 주세요."
            raise ServiceError(f"{scene}에 내보낼 영상이 없습니다. 먼저 테이크를 채택해 주세요.{hint}", 409, skipped=skipped)

        folder.mkdir(parents=True, exist_ok=True)
        manifest = folder / ".shadow-helper-export.json"
        try:
            before = set(json.loads(manifest.read_text(encoding="utf-8")).get("files") or [])
        except (OSError, ValueError):
            before = set()
        wanted = {item["name"] for item in files}
        joined_name = f"{prefix}_joined.mp4"
        package_name = f"{prefix}_편집용.zip"
        removed = []
        for old in folder.iterdir():
            # 이 기능이 만든 파일만 정리한다. 작업자가 넣어 둔 다른 파일은 건드리지 않는다.
            legacy = old.name.startswith(f"{prefix}_C") and old.stem[len(prefix) + 2 :].isdigit()
            if old.is_file() and old.name not in wanted and old.name not in (joined_name, package_name) and (old.name in before or legacy):
                old.unlink()
                removed.append(old.name)
        for item, source in zip(files, sources):
            target = folder / item["name"]
            stat = source.stat()
            if not target.exists() or (target.stat().st_size, int(target.stat().st_mtime)) != (stat.st_size, int(stat.st_mtime)):
                shutil.copy2(source, target)
            item["path"] = str(target)

        result: dict[str, Any] = {
            "scene": scene,
            "folder": str(folder),
            "files": files,
            "skipped": skipped,
            "removed": removed,
            "joined": None,
            "join_error": None,
            "xml": None,
            "package": None,
        }
        joined_file = folder / joined_name
        if joined:
            try:
                parts: list[Any] = []
                captions: list[str | None] = []
                for item, take in zip(files, takes):
                    path = Path(item["path"])
                    pieces_of = [(path, start, end) for start, end in item["ranges"]] if item["ranges"] else [path]
                    parts += pieces_of
                    # 480p 미리보기(1080p 완성 전) 구간은 합본에서 알아보게 좌상단에 파일 이름을 얹는다. 개별 클립은 그대로 둔다.
                    captions += [Path(item["name"]).stem if take.get("resolution") == "480p" else None] * len(pieces_of)
                media.join(parts, joined_file, captions=captions)
                result["joined"] = str(joined_file)
            except media.JoinError as error:
                result["join_error"] = str(error)
        elif joined_file.exists():
            # 구성이 바뀌었을 수 있으니 예전에 이어 붙인 파일을 남겨 두지 않는다.
            joined_file.unlink()
            removed.append(joined_file.name)
        manifest.write_text(json.dumps({"files": sorted(wanted)}, ensure_ascii=False), encoding="utf-8")

        pieces = [(item, clip) for item, take in zip(files, takes) for clip in self._edit_clips(item, take, Path(item["path"]))]
        sequence_name = f"{scene} 채택본"
        xml_file = folder / f"{prefix}.xml"
        xml_file.write_text(
            premiere.sequence_xml(sequence_name, [{**clip, "url": premiere.path_url(Path(item["path"]))} for item, clip in pieces]),
            encoding="utf-8",
        )
        result["xml"] = str(xml_file)

        lines = [f"{scene} 내보내기 {now_iso()}", ""]
        lines += [f"{item['name']}\t{item['covers']}\t{item['take']}\t{'채택' if item['picked'] else '채택 전(최신 테이크)'}{self._partial_note(item)}" for item in files]
        if skipped:
            lines += ["", "빠진 컷: " + ", ".join(skipped)]
        (folder / f"{prefix}_목록.txt").write_text("\n".join(lines + ["", f"프리미어: 파일 > 가져오기로 {xml_file.name}을 열면 컷 순서대로 놓인 시퀀스가 생깁니다."]) + "\n", encoding="utf-8")

        package_file = folder / package_name
        if package:
            self._write_package(package_file, prefix, sequence_name, files, pieces, joined_file if result["joined"] else None, lines)
            result["package"] = str(package_file)
        elif package_file.exists():
            # 구성이 바뀌었을 수 있으니 예전에 묶은 zip을 남겨 두지 않는다.
            package_file.unlink()
            removed.append(package_file.name)
        return result

    @staticmethod
    def _partial_note(item: dict[str, Any]) -> str:
        if not item.get("partial"):
            return ""
        if item.get("ranges"):
            spans = ", ".join(f"{a:.2f}~{b:.2f}초" for a, b in item["ranges"])
            return f"\t{'·'.join(item['unused'])} 빼고 씀 (시퀀스·합본에서 {spans}만 사용)"
        return f"\t{'·'.join(item['unused'])} 빼고 씀 — 샷 경계를 찾지 못해 통째로 넣었습니다. 쓰지 않는 부분은 직접 잘라 주세요"

    def _used_ranges(self, record: dict[str, Any], take: dict[str, Any]) -> list[tuple[float, float]] | None:
        """일부만 쓰는 테이크에서 쓰는 부분의 시간 구간(초). 기계 검사가 찾은 하드컷 구간으로 정한다.

        검사가 없거나 예전 기준이면 지금 검사한다. 구간과 앵커의 짝을 추정했거나(하드컷 수가 앵커와 다름),
        쓰는 샷과 안 쓰는 샷이 하드컷 없이 한 구간에 섞여 있으면 정할 수 없어 None.
        """
        check = take.get("check") or {}
        if check.get("version") != takecheck.VERSION or check.get("file") not in {take.get("file"), take.get("draft_file")}:
            try:
                check = self.check_take(record["scene"], record["label"], take["id"])
            except ServiceError:
                return None
        segments = check.get("segments") or []
        if not segments or any(seg.get("guessed") for seg in segments):
            return None
        used = {str(c.get("shot") or c["label"]) for c in structure.used_covers(take)}
        ranges: list[tuple[float, float]] = []
        for seg in segments:
            names = {str(x) for x in seg.get("shots") or []}
            if names and names <= used:
                if ranges and abs(ranges[-1][1] - float(seg["start"])) < 0.01:
                    ranges[-1] = (ranges[-1][0], float(seg["end"]))
                else:
                    ranges.append((float(seg["start"]), float(seg["end"])))
            elif names & used:
                return None
        return ranges or None

    @staticmethod
    def _edit_clips(item: dict[str, Any], take: dict[str, Any], path: Path) -> list[dict[str, Any]]:
        """시퀀스 XML에 넣을 클립. 일부만 쓰는 테이크는 쓰는 구간마다 한 조각(같은 파일의 시작·끝 지점). ffprobe가 없으면 테이크 기록의 값을 쓴다."""
        meta = {**(take.get("meta") or {}), **media.info(path)}
        memo = (take.get("memo") or "").strip()
        length = float(meta.get("duration") or take.get("seconds") or 0)
        base = {
            "name": path.stem,
            "file_name": path.name,
            "duration": length,
            "file_duration": length,
            "width": meta.get("width"),
            "height": meta.get("height"),
            "fps": meta.get("fps"),
            "audio": media.has_audio(path),
        }
        state = "채택" if item["picked"] else "채택 전(최신 테이크)"
        title = f"{item['covers']} {take['id']}"
        if not item.get("partial"):
            return [{**base, "marker": (title, memo or state)}]
        unused = "·".join(item["unused"])
        if not item.get("ranges"):
            return [{**base, "marker": (title, f"{unused} 부분은 다른 테이크를 씁니다. 샷 경계를 찾지 못해 통째로 넣었으니 직접 잘라 주세요." + (f" {memo}" if memo else ""))}]
        return [
            {**base, "in": start, "duration": end - start, "marker": (title, memo or f"{take['id']}에서 {unused} 빼고 씀")}
            for start, end in item["ranges"]
        ]

    @staticmethod
    def _write_package(
        target: Path,
        prefix: str,
        sequence_name: str,
        files: list[dict[str, Any]],
        pieces: list[tuple[dict[str, Any], dict[str, Any]]],
        joined_file: Path | None,
        lines: list[str],
    ) -> None:
        """편집자에게 넘길 zip. 합본은 맨 위, 개별 클립은 clips 폴더, XML은 clips 폴더 기준 경로로 적는다.

        zip 안의 이름은 영문·숫자만 쓴다(압축 프로그램에 따라 한글 이름이 깨질 수 있어서).
        """
        xml = premiere.sequence_xml(sequence_name, [{**clip, "url": premiere.relative_url(f"clips/{item['name']}")} for item, clip in pieces])
        guide = [
            "",
            "프리미어에서 여는 법",
            f"1. 압축을 풀고 파일 > 가져오기로 {prefix}.xml을 엽니다. 컷 순서대로 놓인 시퀀스가 생깁니다.",
            "2. 영상이 오프라인으로 나오면 '미디어 연결' 창에서 clips 폴더의 파일 하나를 지정합니다. 나머지도 함께 연결됩니다.",
            f"{prefix}_joined.mp4는 전체를 한 파일로 이은 확인용입니다." if joined_file else "합본은 만들지 못해 넣지 않았습니다(ffmpeg 필요).",
        ]
        part = target.with_name(target.stem + ".part.zip")
        try:
            with zipfile.ZipFile(part, "w") as bundle:
                if joined_file:
                    bundle.write(joined_file, joined_file.name, compress_type=zipfile.ZIP_STORED)
                for item in files:
                    # 영상은 이미 압축돼 있어 다시 압축하지 않는다.
                    bundle.write(item["path"], f"clips/{item['name']}", compress_type=zipfile.ZIP_STORED)
                bundle.writestr(f"{prefix}.xml", xml, compress_type=zipfile.ZIP_DEFLATED)
                bundle.writestr(f"{prefix}_list.txt", "\n".join(lines + guide) + "\n", compress_type=zipfile.ZIP_DEFLATED)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)

    # 전체 기록 ---------------------------------------------------------------
    def log(self, *, day: str | None = None, scene: str | None = None, status: str | None = None, query: str = "") -> dict[str, Any]:
        rows = []
        for record in self.store.all_cuts():
            if scene and record["scene"] != scene:
                continue
            for take in record["takes"]:
                state = "picked" if take["id"] in record["picked"] else take["status"]
                spent = take_credits(take)
                final = take.get("final") or {}
                rows.append(
                    {
                        "scene": record["scene"],
                        "cut": record["label"],
                        "take": take["id"],
                        "created_at": take["created_at"],
                        "mode": take.get("mode"),
                        "model": take.get("model"),
                        "resolution": take.get("resolution"),
                        "seconds": take.get("seconds"),
                        "credits_charged": take.get("credits_charged"),
                        "credits_estimated": take.get("credits_estimated"),
                        # 드래프트 1080p 완성은 따로 과금된다. total은 생성 + 완성(과금 끝난 것).
                        "final_status": final.get("status"),
                        "final_credits": spent["final"] or (spent["final_pending"] or None),
                        "credits_total": spent["charged"],
                        "credits_pending": spent["pending"],
                        "status": state,
                        "prompt_head": " ".join(take["prompt_en"].split())[:140],
                        "prompt_en": take["prompt_en"],
                    }
                )
        if day:
            rows = [r for r in rows if r["created_at"][:10] == day]
        if status:
            rows = [r for r in rows if r["status"] == status]
        if query.strip():
            needle = query.strip().lower()
            rows = [r for r in rows if needle in r["prompt_en"].lower()]
        # 같은 초에 만든 테이크도 나중 것이 위로 오게 한다.
        rows.sort(key=lambda r: (r["created_at"], r["scene"], r["cut"], int(r["take"][1:] or 0)), reverse=True)
        # 생성과 드래프트 1080p 완성을 함께 센다(전에는 완성이 빠져 화면 위 "오늘"과 달랐다).
        charged = sum(r["credits_total"] for r in rows)
        pending = sum(r["credits_pending"] for r in rows)
        picked = sum(1 for r in rows if r["status"] == "picked")
        for row in rows:
            row.pop("prompt_en")
        return {
            "rows": rows,
            "summary": {
                "count": len(rows),
                "by_mode": {m: sum(1 for r in rows if r["mode"] == m) for m in ("v2v", "i2v")},
                "credits_charged": charged,
                "credits_final": sum(int(r["final_credits"] or 0) for r in rows if r["final_status"] == "done"),
                "credits_pending": pending,
                "picked": picked,
                "failed": sum(1 for r in rows if r["status"] == "failed"),
                "credits_per_pick": round(charged / picked) if picked else None,
            },
        }

    def header(self) -> dict[str, Any]:
        running = [a for a in self._activities.values() if a["status"] == "running"]
        today = datetime.now().astimezone().date().isoformat()
        return {
            "app": ports.APP_MARK,  # MCP 어댑터와 run.bat이 이 포트의 주인이 SHADOW Helper인지 알아보는 표시
            "port": self.port,
            "prep_running": sum(1 for a in running if a["kind"] == "prep"),
            "generating": sum(1 for a in running if a["kind"] == "generate"),
            "drafting": sum(1 for a in running if a["kind"] == "draft"),
            "credits_today": self._spent_today(),
            "today": today,
            "project_name": self.settings.get("morphic_project_name"),
            "project_set": bool(self.settings.get("morphic_project_id")),
            "pending_project": self.settings.get("pending_project"),
            "demo": bool(self.morphic.status().get("demo")),
        }

    # 환경설정 ----------------------------------------------------------------
    def detect_clis(self, refresh: bool = False) -> dict[str, Any]:
        if refresh or self._cli_cache is None:
            self._cli_cache = (time.time(), clis.detect_all())
        checked, found = self._cli_cache
        current = self.settings.get("cli")
        for item in found:
            cli = item["id"]
            item["selected"] = cli == current
            item["efforts"] = EFFORTS[cli]
            item["models"] = clis.model_options(cli)
            item["model"] = self.settings.model(cli)
            item["effort"] = self.settings.effort(cli)
            item["test"] = self._cli_tests.get(cli)
            item["command"] = clis.preview_command(cli, item["model"], item["effort"])
        return {"checked_at": datetime.fromtimestamp(checked).astimezone().isoformat(timespec="seconds"), "clis": found}

    async def test_cli(self, cli: str) -> dict[str, Any]:
        if cli not in clis.NAMES:
            raise ServiceError(f"알 수 없는 CLI입니다: {cli}")
        result = await asyncio.to_thread(clis.test, cli, self.settings.model(cli), "low" if EFFORTS[cli] else "")
        result["at"] = now_iso()
        self._cli_tests[cli] = result
        return result

    def _skill_dir(self, skill: str) -> Path:
        """스킬 폴더(켤 때 팀 폴더에서 맞춰 둔 사본)."""
        skill_dir = paths.skills_dir() / skill
        if not (skill_dir / "SKILL.md").is_file():
            hint = "" if team.last_sync["result"] in ("team", "override") else f" 팀 폴더({team.team_dir()})에 연결한 뒤 앱을 다시 켜 주세요."
            raise ServiceError(f"스킬을 찾을 수 없습니다: skills/{skill}.{hint}", 409)
        return skill_dir

    def skills(self) -> list[dict[str, Any]]:
        root = paths.skills_dir()
        found = []
        if root.is_dir():
            for folder in sorted(root.iterdir()):
                file = folder / "SKILL.md"
                if not file.is_file():
                    continue
                description = ""
                for line in file.read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
                    if line.startswith("description:"):
                        description = line.split(":", 1)[1].strip()
                        break
                uses = [mode for mode, name in self.settings.get("skills").items() if name == folder.name]
                found.append(
                    {
                        "name": folder.name,
                        "path": str(folder),
                        "description": description[:300],
                        "modified": datetime.fromtimestamp(file.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
                        "default_for": uses,
                    }
                )
        return found

    def skill(self, name: str) -> dict[str, Any]:
        folder = paths.skills_dir() / paths.safe_name(name)
        file = folder / "SKILL.md"
        if not file.is_file():
            raise ServiceError(f"없는 스킬입니다: {name}", 404)
        references = sorted(str(p) for p in (folder / "references").glob("*") if p.is_file()) if (folder / "references").is_dir() else []
        return {"name": name, "path": str(folder), "skill_md": file.read_text(encoding="utf-8", errors="replace"), "references": references}

    async def connections(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        mk_url = self.settings.get("mk_url")
        entry: dict[str, Any] = {"url": mk_url, "ok": False, "message": "주소를 입력해 주세요"}
        if mk_url:
            client = mk.MkClient(mk_url, transport=self._mk_transport, timeout=6.0)
            try:
                health = await client.health()
                entry.update({"ok": health.get("status") == "ok", "message": "연결됨" if health.get("status") == "ok" else str(health)})
            except mk.MkError as error:
                entry["message"] = str(error)
            finally:
                await client.aclose()
        result["master_keyframe"] = entry

        d3d_url = self.settings.get("d3d_url")
        entry = {"url": d3d_url, "ok": False, "message": "주소를 입력해 주세요"}
        if d3d_url:
            client2 = d3d.D3dClient(d3d_url, transport=self._d3d_transport, timeout=6.0)
            try:
                status = await client2.status()
                engines = {
                    "upscale": bool((status.get("upscale") or {}).get("realesrgan")),
                    "denoise": bool((status.get("cleanup") or {}).get("available")),
                    "blockout": bool((status.get("clay") or {}).get("available")),
                }
                missing = [d3d.OPERATIONS[k]["label"] for k, ok in engines.items() if not ok]
                entry.update(
                    {
                        "ok": True,
                        "engines": engines,
                        "queue": status.get("queue"),
                        "message": "연결됨" + (f" · 쓸 수 없는 기능: {', '.join(missing)}" if missing else ""),
                    }
                )
            except d3d.D3dError as error:
                entry["message"] = str(error)
            finally:
                await client2.aclose()
        result["depth_your_3d"] = entry

        result["morphic"] = self.morphic.status()
        work_dir = self.settings.work_dir()
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            probe = work_dir / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            result["work_dir"] = {"path": str(work_dir), "ok": True, "message": "쓰기 가능"}
        except OSError as error:
            result["work_dir"] = {"path": str(work_dir), "ok": False, "message": f"쓸 수 없습니다: {error}"}
        return result

    async def morphic_projects(self, query: str = "") -> list[dict[str, Any]]:
        try:
            projects = await self.morphic.list_projects(query)
        except morphic.NeedsLogin as error:
            raise ServiceError(str(error), 401) from error
        except morphic.MorphicError as error:
            raise ServiceError(str(error), 502) from error
        current = self.settings.get("morphic_project_id")
        for project in projects:
            project["selected"] = project["id"] == current
        return projects

    def update_settings(self, changes: dict[str, Any], *, from_agent: bool = False) -> dict[str, Any]:
        from .settings import SettingsError

        try:
            return self.settings.update(changes, from_agent=from_agent)
        except (SettingsError, ValueError) as error:
            raise ServiceError(str(error)) from error
