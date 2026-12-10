"""프롬프트 초안: 레퍼런스 순서, CLI에 넘길 지시문, 결과 해석, 버전 비교."""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

from . import structure

ANCHOR_KINDS = ("anchor", "anchor_upscaled", "anchor_clean")
IMAGE_KINDS = ANCHOR_KINDS + ("sheet", "background", "prop")
VIDEO_KINDS = ("blockout", "previz")
AUDIO_KINDS = ("audio",)
# Morphic Seedance 2.5(Draft 포함)가 받는 오디오 레퍼런스: 10개까지, 하나에 2~30초, 합쳐서 30초까지(2026-12-10 모델 목록).
AUDIO_MAX_COUNT = 10
AUDIO_MIN_SECONDS = 2
AUDIO_MAX_SECONDS = 30

KIND_LABEL = {
    "anchor": "앵커샷 원본",
    "anchor_upscaled": "앵커샷 업스케일",
    "anchor_clean": "앵커샷 노이즈 제거",
    "previz": "프리비즈 영상",
    "blockout": "블록아웃",
    "sheet": "캐릭터 시트",
    "background": "배경 레퍼런스",
    "prop": "소품 레퍼런스",
    "audio": "오디오 레퍼런스",
}


def infer_mode(data: dict[str, Any]) -> str:
    if data.get("mode") in ("i2v", "v2v"):
        return data["mode"]
    off = excluded_shots(data)
    has_video = any(i["kind"] in VIDEO_KINDS and i.get("use") and i.get("shot") not in off for i in data["inputs"])
    return "v2v" if has_video else "i2v"


def excluded_shots(data: dict[str, Any]) -> set[str]:
    """작업자가 이번 생성에서 뺀 샷. 그 샷의 앵커와 영상은 레퍼런스에 넣지 않는다."""
    return {s["label"] for s in data.get("shots") or [] if s.get("use") is False}


def ordered_refs(data: dict[str, Any], mode: str | None = None) -> list[dict[str, Any]]:
    """생성에 쓰는 레퍼런스를 업로드 순서대로 돌려준다.

    스킬이 정한 순서를 따른다. Morphic은 종류별로 준 순서대로 @Image1, @Video1 번호를 매긴다.
      v2v: 앵커(샷 순서) → 캐릭터 시트 → 배경 → 소품, 영상은 블록아웃
      i2v: 캐릭터 시트 → 배경 → 소품 → 앵커(샷 순서)
    소품은 스킬이 정한 순서에 없어서, 같은 "보조 레퍼런스"인 배경 바로 뒤에 둔다.
    오디오(대사·음악·효과음)는 두 방식 모두 @audio1부터 샷 순서, 같은 샷이면 등록 순서로 붙인다.
    """
    mode = mode or infer_mode(data)
    off = excluded_shots(data)
    usable = [i for i in data["inputs"] if i.get("use") and i.get("status") == "ready" and i.get("file") and i.get("shot") not in off]

    def by_shot(item: dict[str, Any]) -> tuple:
        return int(item.get("shot_order") or 0), str(item.get("shot") or ""), item["id"]

    anchors = sorted((i for i in usable if i["kind"] in ANCHOR_KINDS), key=by_shot)
    sheets = [i for i in usable if i["kind"] == "sheet"]
    backgrounds = [i for i in usable if i["kind"] == "background"]
    props = [i for i in usable if i["kind"] == "prop"]
    images = anchors + sheets + backgrounds + props if mode == "v2v" else sheets + backgrounds + props + anchors
    videos = sorted((i for i in usable if i["kind"] in VIDEO_KINDS), key=by_shot) if mode == "v2v" else []
    audios = sorted((i for i in usable if i["kind"] in AUDIO_KINDS), key=by_shot)

    refs = []
    for index, item in enumerate(images, start=1):
        refs.append(_ref(f"@image{index}", item))
    for index, item in enumerate(videos, start=1):
        refs.append(_ref(f"@video{index}", item))
    for index, item in enumerate(audios, start=1):
        refs.append(_ref(f"@audio{index}", item))
    return refs


def media_of(kind: str) -> str:
    return "video" if kind in VIDEO_KINDS else "audio" if kind in AUDIO_KINDS else "image"


def _ref(tag: str, item: dict[str, Any]) -> dict[str, Any]:
    return {
        "tag": tag,
        "input_id": item["id"],
        "kind": item["kind"],
        "title": item.get("title") or KIND_LABEL.get(item["kind"], item["kind"]),
        "file": item["file"],
        "media": media_of(item["kind"]),
    }



def shots_in_refs(data: dict[str, Any], refs: list[dict[str, Any]]) -> set[str]:
    """레퍼런스 목록(초안·테이크에 기록된 것)이 담은 샷. 앵커·영상처럼 샷에 딸린 입력으로 안다."""
    ids = {r["input_id"] for r in refs}
    return {i["shot"] for i in data["inputs"] if i["id"] in ids and i.get("shot")}


def select_refs(data: dict[str, Any], refs: list[dict[str, Any]]) -> None:
    """초안을 쓸 때의 켜고 끄기로 되돌린다: 그 초안의 샷만 켜고, 시트·배경·소품은 그 초안에 쓴 것만 켠다.

    초안의 @image 번호는 그 초안을 쓸 때 켜져 있던 입력을 따른다. 다른 샷을 켜고 끈 뒤 앞 초안으로 생성하면
    번호가 어긋나 막혔다(S87, 2026-12-10). 입력이 없는 샷(앵커 없는 샷)의 켜고 끄기는 건드리지 않는다.
    """
    ids = {r["input_id"] for r in refs}
    shots = shots_in_refs(data, refs)
    with_inputs = {i["shot"] for i in data["inputs"] if i.get("shot")}
    for shot in data.get("shots") or []:
        if shot["label"] in with_inputs:
            shot["use"] = shot["label"] in shots
    for item in data["inputs"]:
        if not item.get("shot") or item["shot"] in shots:
            item["use"] = item["id"] in ids


CONTI_FIELDS = [
    ("shot_size", "샷 크기"),
    ("lens", "렌즈"),
    ("camera_position", "카메라 위치"),
    ("movement", "카메라 무브"),
    ("directing_point", "연출 포인트"),
    ("dof", "심도"),
    ("primary_focus", "포커스"),
    ("focus_planes", "포커스 면"),
    ("focus_transition", "포커스 전환"),
    ("focus_purpose", "포커스 의도"),
]


def scenario_lines(scenario: dict[str, Any] | None, *, full: bool) -> list[str]:
    """요청문의 시나리오 절. full이면 씬 전체 원문(새 대화를 시작할 때), 아니면 이번 컷 부분만(컷 대화를 이어 갈 때)."""
    if not scenario:
        return []
    sections = scenario.get("sections") or []
    marks = ", ".join(f"[CUT #{s['number']}]" + (f" {s['label']}" if s.get("label") else "") for s in sections)
    if full or not sections:
        return [
            "",
            f"## 씬 시나리오 (원문 전체 · {scenario.get('file') or ''})".replace(" · )", ")"),
            f"이 씬 전체의 원문이다. 이번 생성은 {marks} 부분이다. 앞뒤 컷은 흐름과 인물 상태를 잇는 데만 쓴다." if marks else "이 씬 전체의 원문이다.",
            "대사·내레이션은 원문 그대로 쓴다.",
            "```text",
            str(scenario.get("text") or "").strip(),
            "```",
        ]
    return [
        "",
        f"## 이번 컷 시나리오 (원문 · {marks})",
        "앞서 읽은 씬 시나리오 가운데 이번 생성이 담는 부분이다. 대사·내레이션은 원문 그대로 쓴다.",
        "```text",
        "\n\n".join(str(s.get("text") or "").strip() for s in sections),
        "```",
    ]


def build_request(
    data: dict[str, Any],
    *,
    skill: str,
    mode: str,
    seconds: int,
    refs: list[dict[str, Any]],
    cut_dir: Path,
    instruction: str = "",
    base_prompt: str = "",
    scenario: dict[str, Any] | None = None,
    scenario_full: bool = True,
    seconds_fixed: bool = True,
    neighbors: list[dict[str, Any]] | None = None,
) -> str:
    lines = [
        f"너는 지금 `{skill}` 스킬을 실행한다. 현재 작업 폴더의 SKILL.md를 처음부터 끝까지 읽고,",
        "거기서 읽으라고 한 references/ 문서도 읽은 뒤, 그 지침대로 아래 컷의 프롬프트를 작성하라.",
        "사용자에게 질문하지 말 것. 빠진 정보는 스킬 지침대로 채우고 '가정' 줄에 적는다.",
        "",
        "## 컷",
        f"- 씬·컷: {data['scene']} {data['label']}" + (f" — {data['title']}" if data.get("title") else ""),
        f"- 방식: {mode} · 화면비 21:9 · "
        + (f"생성 길이 {seconds}초 (작업자가 정함)" if seconds_fixed else f"생성 길이는 내용에 맞게 정한다 (출발값 {seconds}초)"),
    ]
    if data.get("runtime_seconds"):
        lines.append(f"- 콘티 길이: {data['runtime_seconds']}초")
    lines += scenario_lines(scenario, full=scenario_full)

    materials = data.get("materials") or {}
    # 작업자가 짠 샷 구성. 순서가 곧 영상 안의 순서이고, 뺀 샷은 넣지 않는다.
    shots = [s for s in data.get("shots") or [] if s.get("use") is not False]
    foreign = [s for s in shots if int((s.get("origin") or {}).get("cut") or data["cut"]) != int(data["cut"])]
    if foreign:
        chain = " → ".join(f"C{int((s.get('origin') or {}).get('cut') or data['cut']):02d} 샷 {(s.get('origin') or {}).get('label') or s['label']}" for s in shots)
        lines.append(f"- 이 생성은 여러 컷의 샷을 한 영상으로 잇는다: {chain}")
    if shots:
        lines += ["", "## 콘티 (샷별, 영상 안의 순서대로)"]
        for shot in shots:
            parts = [f"{label}: {shot[key]}" for key, label in CONTI_FIELDS if shot.get(key)]
            head = f"- 샷 {shot.get('label') or shot.get('display_code') or ''}".rstrip()
            origin = shot.get("origin") or {}
            if origin.get("cut") and int(origin["cut"]) != int(data["cut"]):
                head += f" [원래 C{int(origin['cut']):02d}의 샷 {origin.get('label')}]"
            if shot.get("runtime_seconds"):
                head += f" (콘티 {shot['runtime_seconds']}초)"
            if shot.get("note"):
                parts.append(f"작업자 메모: {shot['note']}")
            lines.append(head + (": " + " / ".join(parts) if parts else ""))
            if shot.get("characters"):
                names = {c["character_id"]: c.get("name") for c in materials.get("characters") or []}
                cast = [f"{names[c]} ({c})" if names.get(c) else c for c in shot["characters"]]
                lines.append(f"  - 화면에 나오는 캐릭터: {', '.join(cast)}")
            # 샷 관찰 요약은 시나리오가 없을 때만 쓴다. 시나리오 원문이 있으면 같은 내용을 더 정확히 담고 있다.
            summary = {} if scenario else shot.get("summary") or {}
            for key, label in (("target_summary", "이 컷의 내용"), ("source_summary", "극적 맥락"), ("continuity_before", "앞 상황"), ("continuity_after", "뒤 상황")):
                if summary.get(key):
                    lines.append(f"  - {label}: {summary[key]}")
    lines += other_shot_lines(data, shots)
    lines += neighbor_lines(neighbors or [], cut_dir)
    # 씬에 연결된 캐릭터는 엑스트라까지 수십 명일 수 있다. 작업자가 시트를 켠 캐릭터가 있으면 그 캐릭터만 적고,
    # ID(CHAR_C190A6786E83)만으로는 누구인지 알 수 없으니 master-keyframe의 별칭을 같이 적는다.
    characters = materials.get("characters") or []
    used = {i.get("character_id") for i in data["inputs"] if i["kind"] == "sheet" and i.get("use")}
    listed = [c for c in characters if c["character_id"] in used] or characters
    seen: list[str] = []
    for character in listed:
        name = f"{character['name']} ({character['character_id']})" if character.get("name") else character["character_id"]
        if name not in seen:
            seen.append(name)
    if seen:
        title = "## 등장 캐릭터 (시트를 쓰는 캐릭터)" if used else "## 씬의 캐릭터 (master-keyframe 레퍼런스 기준, 이 컷에 다 나오는 것은 아님)"
        lines += ["", title, *[f"- {name}" for name in seen]]

    lines += ["", "## 에셋과 업로드 순서", OPEN_IMAGES]
    if not refs:
        lines.append("- (등록된 레퍼런스 없음)")
    for ref in refs:
        item = next((i for i in data["inputs"] if i["id"] == ref["input_id"]), {})
        detail = [ref["title"]]
        if item.get("shot"):
            detail.append(f"샷 {item['shot']}")
        if item.get("character_id"):
            detail.append(f"캐릭터 {item['character_id']}")
        if item["kind"] in ("prop", "background") and item.get("description"):
            # master-keyframe에 등록된 소품·배경의 설명. 그림만으로 알기 어려운 재질·구조를 적어 둔 것이다.
            owner = f" (지니는 인물 {item['owner_character_id']}{', ' + item['attach_point'] if item.get('attach_point') else ''})" if item.get("owner_character_id") else ""
            detail.append(f"설명{owner}: {item['description']}")
        meta = item.get("meta") or {}
        if meta.get("width") and meta.get("height"):
            detail.append(f"{meta['width']}×{meta['height']}")
        if meta.get("duration"):
            detail.append(f"{round(float(meta['duration']), 2)}초")
        if meta.get("cut_times"):
            detail.append("자동 검출 컷 시점(초): " + ", ".join(str(t) for t in meta["cut_times"]))
        lines.append(f"- {ref['tag']} = {' · '.join(detail)} — 파일: {cut_dir / ref['file']}")
    idle = idle_props(data)
    if idle:
        lines += ["", "## 꺼 둔 소품·배경 레퍼런스 (master-keyframe가 이번 샷에 쓰라고 한 것 · 업로드하지 않음)"]
        lines += [f"- {i['label']} (샷 {', '.join(i['shots'])})" for i in idle]
        lines.append(
            "- @번호를 붙이지 않는다. 앵커나 콘티에 이 소품이 보이면 '가정' 줄에"
            " '소품 레퍼런스 {이름}이 꺼져 있음 — 모양이 달라질 수 있음'이라고 적어 작업자에게 알린다."
        )
    if mode == "v2v" and any(r["kind"] == "blockout" for r in refs):
        lines.append("- 프리비즈 등급: depth+클레이 합성 (depth-your-3d로 만든 블록아웃). 오디오 없음.")
    if any(r["kind"] in AUDIO_KINDS for r in refs):
        lines.append(
            "- 오디오 레퍼런스(@audio)는 작업자가 붙인 소리다. 파일을 들을 수 없으니 파일 이름·길이와 시나리오로 무엇인지 판단해,"
            " 프롬프트에서 @audio 번호로 무엇을 맞출지(대사 립싱크, 음악 박자, 효과음 타이밍) 적는다. 무엇인지 분명하지 않으면 '가정' 줄에 적는다."
        )

    if base_prompt.strip():
        lines += [
            "",
            "## 수정 작업",
            "아래는 이 컷의 이전 프롬프트다. 요청한 부분만 고치고 나머지 문장은 그대로 둔다.",
            "```text",
            base_prompt.strip(),
            "```",
        ]
    if instruction.strip():
        lines += ["", "## 요청" if base_prompt.strip() else "## 추가 지시", instruction.strip()]

    lines += ["", *timing_rules(seconds, fixed=seconds_fixed), "", *LENGTH_RULES]
    lines += [
        "",
        "## 출력",
        "스킬의 '최종 출력 형식' 그대로 세 부분만 출력한다: `### 설정`, `### Full Prompt (EN)`, `### 요약 프롬프트 (KO)`.",
        "두 프롬프트는 각각 ```text 코드 블록에 넣는다. 그 밖의 설명·인사말·체크리스트는 쓰지 않는다.",
    ]
    return "\n".join(lines)


def neighbor_lines(neighbors: list[dict[str, Any]], cut_dir: Path) -> list[str]:
    """바로 앞·뒤 샷의 앵커와 테이크 프레임. 업로드하지 않고 시작·끝 상태를 이어 맞추는 데만 쓴다."""
    if not neighbors:
        return []
    lines = ["", "## 바로 앞·뒤 샷 (이번 생성에 넣지 않음 · 이어짐을 맞추는 참고 그림)"]
    for item in neighbors:
        head = f"- {item['position']}: {item['where']} ({item['state']})"
        lines.append(head + (f" — {item['conti']}" if item.get("conti") else ""))
        for picture in item["files"]:
            lines.append(f"  - {picture['what']}: {cut_dir / picture['file']}")
    lines += [
        "- 이 그림들은 업로드하지 않는다(@image 번호 없음). 직접 열어 보고 이어짐만 맞춘다:",
        "  - 이번 샷의 시작은 앞 샷의 끝(마지막 프레임이 있으면 그것, 없으면 앵커)에서 이어지게: 인물 위치와 거리, 자세, 손에 든 것, 감정의 정도.",
        "  - 이번 샷의 끝은 뒤 샷의 시작(첫 프레임이 있으면 그것, 없으면 앵커)으로 이어지게: 뒤 샷이 우는 얼굴이면 이번 샷 끝에는 울음이 시작돼 있고, 뒤 샷이 결과(화면에 떨어진 눈물, 쪼그려 앉은 자세)로 시작하면 이번 샷이 그 원인(떨어지는 눈물, 다가가 멈춘 거리)으로 끝난다.",
        "  - 앞뒤 샷의 대사와 동작 자체는 이번 프롬프트에 넣지 않는다.",
        "  - 앞 샷과 구도가 거의 같은데 소품이나 자세가 이유 없이 달라지면(손에 없던 물건이 생김 등) 프롬프트로 메우지 말고 '가정' 줄 맨 앞에 적어 작업자에게 알린다.",
    ]
    return lines


def idle_props(data: dict[str, Any]) -> list[dict[str, Any]]:
    """master-keyframe가 이번에 켠 샷에 쓰라고 한 소품·배경 레퍼런스 중 꺼 둔 것.

    소품은 처음에 꺼 두고 켜는 것은 작업자가 정한다(2026-11-24). 다만 깜빡 빠뜨리기 쉬워서 알려 준다:
    S87 C06 C+C07 A는 소품 레퍼런스가 꺼진 채 생성돼 작업자가 다시 생성을 요청했다(2026-12-10).
    """
    on = [structure.origin_of(data, s)[1] for s in data.get("shots") or [] if s.get("use") is not False and structure.is_own(data, s)]
    if not on:
        return []
    used = {i.get("source_ref") for i in data["inputs"] if i.get("use") and i.get("source_ref")}
    found: list[dict[str, Any]] = []
    for item in data["inputs"]:
        if item["kind"] not in ("prop", "background") or item.get("use") or item.get("status") not in (None, "ready"):
            continue
        if item.get("source_ref") in used:
            continue
        hit = [label for label in on if label in (item.get("suggested_shots") or [])]
        if hit:
            found.append({"input_id": item["id"], "kind": item["kind"], "label": item.get("ref_label") or item["title"], "shots": hit})
    return found


def idle_prop_notice(data: dict[str, Any]) -> str:
    items = idle_props(data)
    if not items:
        return ""
    listed = ", ".join(f"{i['label']}(샷 {'·'.join(i['shots'])})" for i in items)
    return f"master-keyframe가 이번 샷에 쓰라고 한 레퍼런스가 꺼져 있습니다: {listed}. 화면에 나오면 켜 주세요."


def other_shot_lines(data: dict[str, Any], shots: list[dict[str, Any]]) -> list[str]:
    """작업자가 이번 생성에서 끈 같은 컷의 샷. 콘티 메모와 채택 여부를 참고로 적는다.

    켜진 샷의 콘티만 넘기면, 시나리오의 대사·동작이 어느 샷 몫인지 알 수 없어 다른 샷의 대사를 끌어온다.
    S87 C02 샷 A만 생성할 때 이미 B·C에서 채택한 대사 두 줄이 A에 들어갔다(2026-12-09).
    """
    off = [s for s in data.get("shots") or [] if s.get("use") is False and structure.is_own(data, s)]
    if not off:
        return []
    covered, _ = structure.scene_coverage([data])
    order = [s["label"] for s in data.get("shots") or []]
    made = [order.index(s["label"]) for s in shots if s["label"] in order]
    lines = ["", "## 같은 컷의 다른 샷 (이번 생성에 넣지 않음 · 참고용)"]
    for shot in off:
        where = ""
        if made:
            where = " · 이번 샷보다 앞" if order.index(shot["label"]) < min(made) else " · 이번 샷보다 뒤" if order.index(shot["label"]) > max(made) else " · 이번 샷 사이"
        picked = covered.get(structure.origin_of(data, shot))
        state = f"채택됨({', '.join(picked)})" if picked else "아직 채택 없음"
        parts = [f"{label}: {shot[key]}" for key, label in CONTI_FIELDS if key in ("shot_size", "directing_point") and shot.get(key)]
        if shot.get("note"):
            parts.append(f"작업자 메모: {shot['note']}")
        head = f"- 샷 {shot['label']}{where} · {state}"
        lines.append(head + (": " + " / ".join(parts) if parts else ""))
    lines.append(
        "- 이 샷들에 배정된 대사와 동작(연출 포인트, 시나리오에서 그 샷 차례의 줄)은 이번 프롬프트에 넣지 않는다."
        " 시나리오 대사가 이번 샷 콘티에 배정되지 않았고 다른 샷 몫이면 이번 샷은 그 대사 없이 쓴다."
        " 앞뒤 샷과는 이어지는 상태(자세, 시선, 소품 위치)만 맞춘다."
    )
    return lines


# 스킬의 분량 규칙(멀티컷 400–900단어)과 연기 시스템의 목표(인물당 150–220단어)는 인물·샷이 많으면 함께 지킬 수 없다.
# Codex는 전체 상한을 지키느라 연기를 3명 합쳐 132단어로 줄였고(샷 8개, 2026-11-24 S02 C02), Claude Code는 상한을 넘겨
# 연기를 살렸다(1,586단어). 작업자는 구체적인 연기를 원하므로 연기를 앞에 두고, 줄일 곳과 새 상한을 정해 준다.
# 작업자는 연기만큼 타임라인(무엇이 언제 일어나는지)도 자세하길 원한다(2026-11-25). 스킬은 공식 가이드를 따라 동작을
# "대략적으로, 인상적인 2~3개만 자세히" 쓰라고 해서, 구간 안의 시점이 빠지고 모델이 타이밍을 제멋대로 정한다.
# 동작을 어떻게 하는지는 그대로 Acting에 두고(같은 동작 두 번 금지), Timeline에는 시점을 촘촘히 적게 한다.
# 단어 수 상한은 두지 않는다(2026-11-25). 공식 가이드에는 상한이 없고, 상한은 연기·타임라인을 깎는 쪽으로만 작용했다.
# 스킬이 길이를 줄인 계기(v2v 원본 약 2,700단어)도 길이보다 반복과 강조 되풀이였으므로, 상한 대신 반복을 막는다.
# 스킬(팀 폴더의 skills/)은 claude.ai 플러그인 스킬과 같게 두려고 여기서 정한다.
# 인물당 150~220단어 목표와 "3초 넘게 시점이 비지 않게"는 분량을 채우려고 근거 없는 동작(콧김, 한숨, 입술 누르기,
# 체중 이동, 카메라 팬 등)을 지어내게 했다. 작업자 수정 요청 약 400건 중 가장 많은 유형이 "그 동작 빼줘"였다(2026-12-09 점검).
# 그래서 목표 길이를 없애고, 자세히 쓰는 대상을 근거 있는 동작의 시점과 방식으로 좁혔다. 상한이 없다는 점은 그대로다.
LENGTH_RULES = [
    "## 분량 (스킬의 분량 규칙보다 이 절이 우선한다)",
    "- 단어 수 상한은 없다. 스킬의 분량 규칙(싱글컷·멀티컷 단어 수)은 따르지 않는다. 길이를 맞추려고 Acting이나 Timeline을 줄이지 않는다.",
    "- 목표 길이도 없다. 분량을 채우려고 동작·몸짓·틱·표정 변화·카메라 무브를 지어내지 않는다."
    " 동작의 근거는 시나리오, 작업자 요청, 앵커(첫 상태), 프리비즈뿐이다(스킬의 animation-acting.md '쓴 것은 다 나온다').",
    "- Acting 문단은 근거 있는 동작과 대사를 '어떻게' 하는지(목적, 무게, 템포, 얼굴 모양, 말투)를 구체적으로 쓴다."
    " 단역·군중·운전자 같은 보조 인물은 1~3문장이면 된다.",
    "- 타임라인도 연기만큼 자세히 쓴다. 스킬의 '동작은 대략적으로, 인상적인 2~3개만 자세히'보다 이 줄이 우선한다."
    " 근거 있는 일마다 'at about 2.5s'처럼 시점을 적는다: 동작의 시작·정점·끝, 대사의 시작·끝, 듣는 인물의 반응이 시작되는 때,"
    " 시선이 옮겨 가는 때, 카메라 무브의 시작과 끝."
    " 구간마다 화면의 모든 인물이 그 시간에 무엇을 하는지 쓰되, 일이 없는 인물과 시간은 바탕 움직임(호흡, 시선)으로 쓴다."
    " 빈 시간을 메우려고 새 동작을 넣지 않는다.",
    "- Timeline에는 무엇을·언제만 쓴다. 그 동작을 어떻게 하는지(무게, 템포, 얼굴 모양)는 Acting에 두고, 같은 동작을 두 번 서술하지 않는다.",
    "- 길어져도 되는 곳은 Acting과 Timeline뿐이다. Look 블록과 카메라·초점 수식어는 짧게 쓴다."
    " 콘티의 초점 항목(심도, 포커스 면, 포커스 전환, 포커스 의도)은 그 샷의 카메라 설명 안에 한 구절로만 녹인다.",
    "- 반복하지 않는다: 레퍼런스 이미지가 보여주는 것(옷, 배경, 소품)을 다시 길게 묘사하지 않고, 같은 지시를 여러 블록에 되풀이하지 않으며,"
    " 강조하려고 같은 문장을 반복하거나 대문자로 쓰지 않는다. 스킬이 맨 앞과 맨 끝에 반복하라고 정한 문장(예: BGM 금지)만 예외다.",
]

def timing_rules(seconds: int, *, fixed: bool) -> list[str]:
    """길이와 샷 나누기 지침. 콘티의 초는 촬영 계획일 뿐, 실제 생성에서는 맞지 않을 때가 더 많다(작업자 경험, 2026-11-24).

    작업자가 길이를 적지 않았으면 CLI가 내용에 맞게 정하고 설정 줄의 '길이:'에 적는다. 앱은 그 값을 초안 길이로 쓴다.
    """
    rules = [
        "## 길이와 샷 나누기",
        "- 콘티의 샷별 초는 참고값이다. 그대로 따르지 말고, 대사(시나리오 원문·작업자 요청)를 말하는 데 걸리는 시간과"
        " 행동·연기가 끝나는 데 필요한 시간으로 샷 길이를 정한다. 작업자가 대사나 행동을 더해 달라고 하면 그만큼 길이를 늘린다.",
        "- 대사와 행동은 샷 경계를 넘어 이어질 수 있다. 카메라(샷 크기·앵글)만 바뀌고 말과 움직임은 끊기지 않게 쓸 수 있다.",
    ]
    if fixed:
        rules.append(f"- 전체 길이는 작업자가 정한 {seconds}초로 고정이다. 내용이 넘치거나 남으면 무엇을 줄이거나 늘렸는지 '가정' 줄에 적는다.")
    else:
        rules.append(
            f"- 전체 길이는 4~30초 정수에서 내용에 맞게 정한다(출발값 {seconds}초는 콘티나 앞 초안에서 온 값이다)."
            " 정한 값을 설정 줄의 '길이:'에 적고, 출발값과 다르면 이유를 '가정' 줄에 적는다."
        )
    return rules


_LENGTH = re.compile(r"길이\s*[:：]\s*(\d+)\s*(?:s|초|sec)", re.IGNORECASE)


def chosen_seconds(note: str) -> int | None:
    """CLI가 설정 줄에 적은 길이("길이: 12s"). 없으면 None."""
    match = _LENGTH.search(note or "")
    return int(match.group(1)) if match else None


OPEN_IMAGES = "아래 번호를 그대로 쓴다. 이미지 파일은 직접 열어 구도·인물 위치·화풍을 확인하라."

RESUME_HEAD = (
    "이 대화에서 앞서 읽은 스킬 지침(SKILL.md와 references) 그대로 이 컷의 프롬프트를 다시 작성한다. 스킬 문서는 다시 열지 말 것.\n"
    "사용자에게 질문하지 말 것. 빠진 정보는 스킬 지침대로 채우고 '가정' 줄에 적는다."
)


def resume_request(request: str, unseen: list[str] | tuple[str, ...] = ()) -> str:
    """컷 대화를 이어 갈 때의 요청문: 스킬을 읽으라는 첫 단락을 '앞서 읽은 지침대로'로 바꾸고 컷 내용은 그대로 둔다.

    unseen은 이 대화에 아직 넣지 않은(새로 들어왔거나 바뀐) 이미지의 @image 번호다. 그 이미지만 열게 하고,
    나머지는 이 대화에서 이미 본 것을 쓰게 한다. 작업자가 입력을 켜고 끄면 번호가 바뀌므로 번호는 이번 목록을 따르게 한다.
    2026-11-24 측정(S02): 스킬 문서와 앵커를 매번 다시 여는 왕복이 빠져 Claude Code 204→136초, Codex 114→78초.
    """
    start = request.find("## 컷")
    body = request[start:] if start >= 0 else request
    if unseen:
        images = f"아래 번호를 그대로 쓴다(입력이 바뀌었으면 앞 초안과 번호가 다를 수 있다). 새로 들어왔거나 바뀐 이미지 {', '.join(unseen)}만 열어 확인하라. 나머지는 이 대화에서 앞서 본 그대로다."
    else:
        images = "아래 번호를 그대로 쓴다(입력이 바뀌었으면 앞 초안과 번호가 다를 수 있다). 이미지는 모두 이 대화에서 앞서 본 그대로라 다시 열지 않는다."
    return RESUME_HEAD + "\n\n" + body.replace(OPEN_IMAGES, images, 1)


_FENCE = re.compile(r"```[a-zA-Z]*\n(.*?)```", re.S)


def _section(text: str, heading: str) -> str:
    """'### heading'부터 다음 '### '까지."""
    match = re.search(rf"^#+\s*{heading}.*$", text, re.M)
    if not match:
        return ""
    rest = text[match.end():]
    nxt = re.search(r"^#{2,}\s+\S", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def parse_output(text: str) -> dict[str, str]:
    """CLI 출력에서 설정 메모, 영문 프롬프트, 한글 요약을 꺼낸다."""
    en_section = _section(text, r"Full Prompt")
    ko_section = _section(text, r"요약 프롬프트")
    note = _section(text, r"설정").strip()

    def body(section: str) -> str:
        fenced = _FENCE.search(section)
        return (fenced.group(1) if fenced else section).strip()

    prompt_en = body(en_section)
    prompt_ko = body(ko_section)
    if not prompt_en:
        # 형식을 지키지 않은 출력: 코드 블록이 있으면 첫 블록, 없으면 전체를 영문 프롬프트로 본다.
        blocks = _FENCE.findall(text)
        prompt_en = blocks[0].strip() if blocks else text.strip()
        if len(blocks) > 1 and not prompt_ko:
            prompt_ko = blocks[1].strip()
    return {"prompt_en": prompt_en, "prompt_ko": prompt_ko, "note": note}


_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n+")


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE.split(text or "") if part and part.strip()]


def diff(old: str, new: str, limit: int = 40) -> list[dict[str, str]]:
    """문장 단위로 빠진 것(-)과 들어온 것(+)을 돌려준다."""
    a, b = _sentences(old), _sentences(new)
    changes: list[dict[str, str]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            changes += [{"op": "-", "text": s} for s in a[i1:i2]]
        if op in ("insert", "replace"):
            changes += [{"op": "+", "text": s} for s in b[j1:j2]]
    return changes[:limit]
