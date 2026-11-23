"""작업자가 짜는 샷 구성.

master-keyframe의 컷·variation 구성은 출발점일 뿐이다. 작업자는 한 번에 생성할 샷을 자유롭게 묶는다:
한 컷의 샷을 따로따로 만들기도 하고, 앞 컷의 마지막 샷과 뒤 컷의 첫 샷을 한 영상으로 만들기도 하고,
다른 컷의 앵커샷을 빌려 쓰기도 한다. 그래서 테이크마다 "어떤 샷을 담았는지"를 남기고, 채택도 그 단위로 한다.

용어
- 작업 단위(unit): 기록 폴더 하나(records/<씬>/C##). 이름은 컷 번호지만 내용은 작업자가 정한다.
- 샷(shot): 작업 단위 안의 순서 있는 목록. label은 단위 안에서 유일하다.
- origin: 그 샷이 원래 속한 곳 {cut, label}. 다른 컷에서 가져온 샷은 origin.cut이 단위의 컷과 다르다.
- covers: 테이크가 담은 샷 목록 [{shot, cut, label}]. 없으면(옛 기록) 단위 전체를 담은 것으로 본다.
"""

from __future__ import annotations

import re
from typing import Any

Key = tuple[int, str]

_NAME = re.compile(r"[^0-9A-Za-z가-힣]+")


def cut_code(cut: int) -> str:
    return f"C{int(cut):02d}"


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """옛 기록을 지금 형식으로 읽는다: 샷 목록은 materials.shots에서, 채택은 하나에서 여러 개로."""
    if not isinstance(data.get("shots"), list):
        old = (data.get("materials") or {}).get("shots") or []
        data["shots"] = [
            {**shot, "label": str(shot.get("label") or shot.get("display_code") or index + 1), "origin": {"cut": data["cut"], "label": str(shot.get("label") or shot.get("display_code") or index + 1), "variation_id": shot.get("variation_id")}, "use": True}
            for index, shot in enumerate(old)
        ]
    picked = data.get("picked")
    if not isinstance(picked, list):
        data["picked"] = [picked] if picked else []
    data.setdefault("dropped_shots", [])
    return data


def origin_of(data: dict[str, Any], shot: dict[str, Any]) -> Key:
    origin = shot.get("origin") or {}
    return int(origin.get("cut") or data["cut"]), str(origin.get("label") or shot["label"])


def is_own(data: dict[str, Any], shot: dict[str, Any]) -> bool:
    return origin_of(data, shot)[0] == int(data["cut"])


def find(data: dict[str, Any], label: str) -> dict[str, Any] | None:
    return next((s for s in data["shots"] if s["label"] == label), None)


def excluded_labels(data: dict[str, Any]) -> set[str]:
    return {s["label"] for s in data.get("shots") or [] if s.get("use") is False}


def sync_order(data: dict[str, Any]) -> None:
    """샷 목록의 순서를 입력에 반영한다. 레퍼런스 번호(@image1…)가 이 순서를 따른다."""
    position = {s["label"]: index for index, s in enumerate(data["shots"])}
    for item in data["inputs"]:
        if item.get("shot") in position:
            item["shot_order"] = position[item["shot"]]


def covers_for(data: dict[str, Any], refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """지금 레퍼런스 구성으로 생성하면 담기는 샷."""
    used = {item.get("shot") for item in data["inputs"] if item["id"] in {r["input_id"] for r in refs}}
    covers = []
    for shot in data["shots"]:
        if shot.get("use") is not False and shot["label"] in used:
            cut, label = origin_of(data, shot)
            covers.append({"shot": shot["label"], "cut": cut, "label": label})
    return covers


def own_keys(data: dict[str, Any]) -> set[Key]:
    return {origin_of(data, s) for s in data["shots"] if is_own(data, s)}


def take_keys(data: dict[str, Any], take: dict[str, Any]) -> frozenset[Key] | None:
    """테이크가 담은 샷. None이면 단위 전체(샷 정보가 없는 옛 테이크)."""
    covers = take.get("covers")
    if not covers:
        return None
    return frozenset((int(c["cut"]), str(c["label"])) for c in covers)


def is_whole(data: dict[str, Any], take: dict[str, Any]) -> bool:
    keys = take_keys(data, take)
    return keys is None or keys == own_keys(data)


def overlaps(data: dict[str, Any], a: dict[str, Any], b: dict[str, Any]) -> bool:
    ka, kb = take_keys(data, a), take_keys(data, b)
    if ka is None or kb is None:
        return True
    return bool(ka & kb)


def same_cover(data: dict[str, Any], a: dict[str, Any], b: dict[str, Any]) -> bool:
    return take_keys(data, a) == take_keys(data, b)


def _groups(data: dict[str, Any], take: dict[str, Any]) -> list[tuple[int, list[str]]]:
    groups: list[tuple[int, list[str]]] = []
    for cover in take.get("covers") or []:
        cut = int(cover["cut"])
        if groups and groups[-1][0] == cut:
            groups[-1][1].append(str(cover["label"]))
        else:
            groups.append((cut, [str(cover["label"])]))
    return groups


def covers_text(data: dict[str, Any], take: dict[str, Any]) -> str:
    """화면에 보여 줄 이름. 단위 전체면 'C03', 아니면 'C01 C + C02 A'."""
    if is_whole(data, take):
        return data["label"]
    return " + ".join(f"{cut_code(cut)} {'·'.join(labels)}" for cut, labels in _groups(data, take))


def export_stem(data: dict[str, Any], take: dict[str, Any]) -> str:
    """내보내는 파일 이름의 컷 부분. 이름순으로 놓으면 컷 순서가 된다: C01AB, C01C-C02A, C02BC."""
    if is_whole(data, take):
        return data["label"]
    parts = []
    for cut, labels in _groups(data, take):
        clean = [_NAME.sub("", label) or "x" for label in labels]
        parts.append(cut_code(cut) + ("".join(clean) if all(len(c) <= 2 for c in clean) else "_" + "_".join(clean)))
    return "-".join(parts)


def first_position(data: dict[str, Any], take: dict[str, Any]) -> int:
    """이어 볼 때의 순서: 담은 샷 가운데 가장 앞선 샷의 자리."""
    position = {s["label"]: index for index, s in enumerate(data["shots"])}
    spots = [position[c["shot"]] for c in take.get("covers") or [] if c.get("shot") in position]
    return min(spots) if spots else 0


def chosen_takes(data: dict[str, Any], *, include_unpicked: bool, elsewhere: set[Key] | None = None) -> list[dict[str, Any]]:
    """이 단위에서 이어 볼(내보낼) 테이크: 채택본, 그리고 원하면 채택본과 겹치지 않는 최신 테이크.

    elsewhere는 다른 단위의 채택본이 이미 담은 샷이다. 그 샷을 담은 채택 전 테이크는 넣지 않는다(같은 장면이 두 번 나오므로).
    """
    done = [t for t in data["takes"] if t["status"] == "done" and t.get("file")]
    chosen = [t for t in done if t["id"] in data["picked"]]
    if include_unpicked:
        for take in reversed(done):
            keys = take_keys(data, take)
            if elsewhere and (keys if keys is not None else own_keys(data)) & elsewhere:
                continue
            if take not in chosen and not any(overlaps(data, take, other) for other in chosen):
                chosen.append(take)
    return sorted(chosen, key=lambda t: (first_position(data, t), t["id"]))


def covered_elsewhere(data: dict[str, Any], covered: dict[Key, list[str]]) -> set[Key]:
    """이 단위가 아닌 다른 단위의 채택본이 담은 샷."""
    mine = data["label"] + "·"
    return {key for key, by in covered.items() if any(not name.startswith(mine) for name in by)}


def done_elsewhere(data: dict[str, Any], elsewhere: set[Key]) -> bool:
    """이 단위의 샷이 모두 다른 단위의 채택본에 담겼는가. 그렇다면 여기서 따로 만들 영상이 없다."""
    own = own_keys(data)
    return bool(own) and own <= elsewhere


def scene_coverage(records: list[dict[str, Any]]) -> tuple[dict[Key, list[str]], set[int]]:
    """씬 전체에서 채택된 샷. {(컷, 샷): ['C01·T2', …]}와, 샷 구분 없이 통째로 채택된 컷 번호들."""
    covered: dict[Key, list[str]] = {}
    whole: set[int] = set()
    for data in records:
        for take in data["takes"]:
            if take["id"] not in data["picked"] or take["status"] != "done":
                continue
            keys = take_keys(data, take)
            if keys is None:
                keys = frozenset(own_keys(data))
                if not keys:
                    whole.add(int(data["cut"]))
            for key in keys:
                covered.setdefault(key, []).append(f"{data['label']}·{take['id']}")
    return covered, whole
