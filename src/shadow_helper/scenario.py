"""씬 시나리오: 씬별 텍스트 파일을 찾고, 컷 부분을 잘라 낸다.

형식은 master-keyframe의 `assets/scenarios/scenes`와 같다(원본 PDF를 씬마다 나눈 UTF-8 텍스트).
- 파일 이름: `S002_공연장_외곽_N.txt` → S02, `S083-1_….txt` → S83A. 폴더 안의 `S02/scenario.txt`도 받는다.
- 첫머리에 `S# 2 공연장 외곽. N.` 같은 씬 머리, 컷마다 `[CUT #2] 경기장 외곽 도로 :` 표시가 있다.
master-keyframe에는 원문을 내주는 API가 없어서, 작업자 PC에서 같은 파일을 읽는다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

MAX_BYTES = 1024 * 1024  # master-keyframe과 같은 상한

# master-keyframe의 services/scenario_context.py와 같은 컷 표시 규칙
_CUT = re.compile(
    r"^\[CUT\s+#?(?P<number>\d+)(?:\s*(?:-|—|/|:)\s*(?P<inner>[^\[\]\r\n]+))?\s*\](?:\s*(?P<outer>\S.*))?$",
    re.IGNORECASE,
)
_SCENE = re.compile(r"^S#\s*\d+\b.*$")
_FILE = re.compile(r"^S(?P<number>\d+)(?:-(?P<sub>[1-9]\d?))?_.*\.txt$", re.IGNORECASE)


class ScenarioError(ValueError):
    pass


def scene_code_of(file_name: str) -> str | None:
    """파일 이름의 씬 코드. master-keyframe의 scene_code 규칙(S02, 끼운 씬 S83-1 → S83A)."""
    match = _FILE.match(file_name)
    if not match:
        return None
    code = f"S{int(match.group('number')):02d}"
    sub = match.group("sub")
    return code + chr(ord("A") + int(sub) - 1) if sub and 1 <= int(sub) <= 26 else code


def find_in_folder(folder: str | Path, scene: str) -> Path | None:
    """시나리오 폴더에서 이 씬의 파일을 찾는다. 같은 씬 파일이 둘 이상이면 어느 것인지 알 수 없어 고르지 않는다."""
    if not folder:
        return None
    root = Path(folder)
    if not root.is_dir():
        return None
    legacy = root / scene / "scenario.txt"
    if legacy.is_file():
        return legacy
    matches = [p for p in root.iterdir() if p.is_file() and scene_code_of(p.name) == scene.upper()]
    return matches[0] if len(matches) == 1 else None


def decode(raw: bytes) -> str:
    if not raw.strip():
        raise ScenarioError("시나리오가 비어 있습니다.")
    if len(raw) > MAX_BYTES:
        raise ScenarioError("시나리오가 너무 큽니다(1MB 넘음). 씬 하나 분량만 넣어 주세요.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ScenarioError("시나리오 파일을 UTF-8 텍스트로 읽지 못했습니다. 메모장에서 UTF-8로 저장해 주세요.") from None


def parse(text: str) -> dict[str, Any]:
    """씬 머리와 컷 부분. cuts는 컷 번호 → {label, text}이고 text는 `[CUT #n]` 줄부터 다음 컷 표시 앞까지다."""
    lines = text.replace("\r\n", "\n").split("\n")
    header = next((line.strip() for line in lines if _SCENE.match(line.strip())), None)
    marks: list[tuple[int, int, str | None]] = []
    for index, line in enumerate(lines):
        match = _CUT.match(line.strip())
        if match and int(match.group("number")) > 0:
            label = match.group("inner") or match.group("outer")
            marks.append((index, int(match.group("number")), label.strip(" :") if label else None))
    cuts: dict[int, dict[str, Any]] = {}
    for position, (start, number, label) in enumerate(marks):
        end = marks[position + 1][0] if position + 1 < len(marks) else len(lines)
        if number not in cuts:  # 같은 번호가 또 나오면 처음 것을 쓴다
            cuts[number] = {"label": label, "text": "\n".join(lines[start:end]).strip()}
    return {"header": header, "cuts": cuts}


def section_number(parsed: dict[str, Any], cut: int) -> int | None:
    """이 컷이 읽을 시나리오 부분의 번호. 같은 번호가 없으면(작업 중에 만든 컷 등) 가장 가까운 앞 컷, 그것도 없으면 첫 부분.

    master-keyframe의 scene_structure.scenario_cut_number와 같은 방향이다. 다만 master-keyframe API는 컷의
    콘티 번호(source_number)를 주지 않으므로 화면 순서 번호로 맞춘다.
    """
    numbers = sorted(parsed["cuts"])
    if not numbers:
        return None
    if cut in parsed["cuts"]:
        return cut
    earlier = [n for n in numbers if n <= cut]
    return earlier[-1] if earlier else numbers[0]
