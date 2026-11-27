"""로컬 기록. 컷마다 폴더 하나, 그 안에 cut.json과 입력·결과 파일을 둔다.

    <작업 폴더>/records/S17/C03/cut.json
    <작업 폴더>/records/S17/C03/inputs/...
    <작업 폴더>/records/S17/C03/takes/T1.mp4
"""

from __future__ import annotations

import json
import re
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import paths, structure

RUNNING = ("queued", "running")
_INPUT_NUMBER = re.compile(r"in(\d+)")
_INPUT_FILE_NUMBER = re.compile(r"(?:^|_)in(\d+)(?=_|$)")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def cut_label(cut: int | str) -> str:
    text = str(cut).strip().upper()
    if text.startswith("C"):
        text = text[1:]
    if not text.isdigit():
        raise ValueError(f"컷 번호를 알 수 없습니다: {cut!r}")
    return f"C{int(text):02d}"


def cut_number(cut: int | str) -> int:
    return int(cut_label(cut)[1:])


def new_cut(scene: str, cut: int | str) -> dict[str, Any]:
    return {
        "scene": scene,
        "cut": cut_number(cut),
        "label": cut_label(cut),
        "title": "",
        "runtime_seconds": None,
        "mode": "",
        "materials": None,
        "shots": [],
        "dropped_shots": [],
        "inputs": [],
        "drafts": [],
        "takes": [],
        "picked": [],
        "updated_at": now_iso(),
    }


class Store:
    def __init__(self, work_dir: Callable[[], Path]):
        self._work_dir = work_dir
        self._lock = threading.RLock()

    # 위치 -----------------------------------------------------------------
    def root(self) -> Path:
        root = self._work_dir() / "records"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def cut_dir(self, scene: str, cut: int | str) -> Path:
        return self.root() / paths.safe_name(scene) / cut_label(cut)

    def _file(self, scene: str, cut: int | str) -> Path:
        return self.cut_dir(scene, cut) / "cut.json"

    def resolve(self, scene: str, cut: int | str, relative: str) -> Path:
        """컷 폴더 안의 파일 경로. 폴더 밖을 가리키면 거절한다."""
        base = self.cut_dir(scene, cut).resolve()
        target = (base / relative).resolve()
        if base != target and base not in target.parents:
            raise ValueError("컷 폴더 밖의 경로입니다.")
        return target

    # 읽기 -----------------------------------------------------------------
    def exists(self, scene: str, cut: int | str) -> bool:
        return self._file(scene, cut).exists()

    def load(self, scene: str, cut: int | str) -> dict[str, Any]:
        with self._lock:
            file = self._file(scene, cut)
            if not file.exists():
                return new_cut(scene, cut)
            data = json.loads(file.read_text(encoding="utf-8"))
        base = new_cut(scene, cut)
        if "shots" not in data:
            base["shots"] = None  # 옛 기록: materials.shots에서 옮겨 온다
        base.update(data)
        return structure.migrate(base)

    def list_scenes(self) -> list[str]:
        return sorted(p.name for p in self.root().iterdir() if p.is_dir())

    def list_cuts(self, scene: str) -> list[dict[str, Any]]:
        folder = self.root() / paths.safe_name(scene)
        if not folder.is_dir():
            return []
        cuts = []
        for sub in sorted(folder.iterdir()):
            if (sub / "cut.json").exists():
                cuts.append(self.load(scene, sub.name))
        return cuts

    def all_cuts(self) -> list[dict[str, Any]]:
        return [cut for scene in self.list_scenes() for cut in self.list_cuts(scene)]

    # 쓰기 -----------------------------------------------------------------
    def mutate(self, scene: str, cut: int | str, change: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
        """읽고 고치고 쓰는 동안 잠근다. 앱과 에이전트가 같은 컷을 동시에 건드려도 덮어쓰지 않게 한다."""
        with self._lock:
            data = self.load(scene, cut)
            change(data)
            data["updated_at"] = now_iso()
            file = self._file(scene, cut)
            file.parent.mkdir(parents=True, exist_ok=True)
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(file)
            return deepcopy(data)

    def next_input_id(self, data: dict[str, Any]) -> str:
        """지운 입력의 번호도 다시 쓰지 않는다.

        파일 이름이 입력 번호로 정해져서(anchor_in5.png), 번호를 다시 쓰면 지운 입력과 같은 주소에 다른 그림이
        들어가고 화면은 브라우저가 기억한 옛 그림을 보여 준다. 지운 입력의 파일은 inputs 폴더에 남아 있으므로
        옛 기록은 그 파일 이름까지 보고 다음 번호를 정한다.
        """
        seq = int(data.get("input_seq") or 0)
        if not seq:
            numbers = [int(m.group(1)) for item in data["inputs"] if (m := _INPUT_NUMBER.fullmatch(str(item["id"])))]
            folder = self.cut_dir(data["scene"], data["cut"]) / "inputs"
            if folder.is_dir():
                numbers += [int(m.group(1)) for p in folder.iterdir() if (m := _INPUT_FILE_NUMBER.search(p.stem))]
            seq = max(numbers, default=0)
        used = {item["id"] for item in data["inputs"]}
        seq += 1
        while f"in{seq}" in used:
            seq += 1
        data["input_seq"] = seq
        return f"in{seq}"

    def next_take_id(self, data: dict[str, Any]) -> str:
        return f"T{len(data['takes']) + 1}"


# 상태 요약 ------------------------------------------------------------------
DERIVED_KINDS = ("anchor_upscaled", "anchor_clean", "blockout")


def take_credits(take: dict[str, Any]) -> dict[str, Any]:
    """테이크 하나가 쓴 크레딧: 생성 + 드래프트 1080p 완성. 과금이 끝난 것(charged)과 진행 중 예상(pending)을 나눈다.
    실패·취소는 과금되지 않은 것으로 본다(앱이 0으로 기록한다)."""
    charged = pending = 0
    if take.get("status") in RUNNING:
        pending += int(take.get("credits_estimated") or 0)
    elif take.get("status") not in ("failed", "cancelled"):
        charged += int(take.get("credits_charged") or 0)
    final = take.get("final") or {}
    final_charged = final_pending = 0
    if final.get("status") in RUNNING:
        final_pending = int(final.get("credits_estimated") or 0)
    elif final.get("status") == "done":
        final_charged = int(final.get("credits_charged") or 0)
    return {
        "charged": charged + final_charged,
        "pending": pending + final_pending,
        "generation": charged,
        "final": final_charged,
        "final_pending": final_pending,
    }


def summarize(data: dict[str, Any], *, busy: bool = False) -> dict[str, Any]:
    """씬 보드 카드에 쓰는 요약. busy는 이 컷에서 프롬프트 초안을 쓰는 중인지(초안 작업만 센다).

    전에는 돌고 있는 작업이면 무엇이든 busy로 넘겨 "프롬프트 작성 중"으로 보였다. 드래프트를 1080p로 완성하는 중에도
    그랬다(2026-11-24, 테이크는 이미 done이라 "생성 중"에 걸리지 않았다)."""
    inputs = data["inputs"]
    takes = data["takes"]
    has_material = bool(data.get("materials")) or bool(inputs)
    prep_running = any(item.get("status") in RUNNING for item in inputs)
    prep_failed = any(item.get("status") == "error" for item in inputs)
    prep_done = any(item["kind"] in DERIVED_KINDS and item.get("status") == "ready" for item in inputs)
    gen_running = any(take["status"] in RUNNING for take in takes)
    final_running = any((take.get("final") or {}).get("status") in RUNNING for take in takes)
    done_takes = [take for take in takes if take["status"] == "done"]
    last_failed = bool(takes) and takes[-1]["status"] == "failed"
    picked = data.get("picked") or []

    def step(done: bool, running: bool = False, failed: bool = False) -> str:
        if running:
            return "running"
        if failed and not done:
            return "fail"
        return "done" if done else "none"

    steps = {
        "material": step(has_material),
        "prep": step(prep_done, prep_running, prep_failed),
        "generate": step(bool(done_takes), gen_running or final_running, last_failed),
        "pick": "picked" if picked else "none",
    }
    if picked:
        group, status = "picked", "채택"
    elif gen_running:
        group, status = "running", "생성 중"
    elif final_running:
        group, status = "running", "1080p 완성 중"
    elif prep_running:
        group, status = "running", "전처리 중"
    elif busy:
        group, status = "running", "프롬프트 작성 중"
    elif last_failed:
        group, status = "fail", "실패"
    elif done_takes:
        group, status = "review", "검토 대기"
    else:
        group, status = "idle", "미착수"

    latest_done = done_takes[-1] if done_takes else None
    shown = next((t for t in takes if t["id"] in picked), None) or latest_done
    return {
        "scene": data["scene"],
        "cut": data["cut"],
        "label": data["label"],
        "title": data.get("title") or "",
        "runtime_seconds": data.get("runtime_seconds"),
        "mode": data.get("mode") or "",
        "group": group,
        "status": status,
        "steps": steps,
        "take_count": len(takes),
        "draft_count": len(data.get("drafts") or []),
        "picked": picked,
        "thumb_take": shown["id"] if shown and shown.get("file") else None,
        "thumb_input": next(
            (item["id"] for item in inputs if item["kind"].startswith("anchor") and item.get("file")), None
        ),
        "credits": sum(take_credits(t)["charged"] for t in takes),
        "updated_at": data.get("updated_at"),
    }
