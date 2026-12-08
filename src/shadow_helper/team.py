"""팀 폴더. 공개 레포에 두지 않는 것(사내 서버 주소, 프롬프트 스킬)은 사내 공유 드라이브의 이 폴더에 둔다.

- team.json: 환경설정 기본값(mk_url, d3d_url, scenario_dir). 작업자가 저장한 값이 있으면 그것이 우선이다.
- skills/: 프롬프트 스킬. 처음 켤 때 이 PC의 설정 폴더(skills/)로 받아 두고, 그다음부터는 켤 때마다 내용 해시를 비교해
  바뀐 파일만 받는다. 초안은 늘 이 사본으로 쓴다. CLI가 네트워크 드라이브를 직접 읽지 않게 하고,
  드라이브가 끊겨도 마지막 사본으로 계속 쓰기 위해서다. 켜 둔 동안 팀 폴더에서 고친 스킬은 다시 켜야 반영된다.

둘 다 마지막으로 읽은 것을 설정 폴더에 남겨 두어, 팀 폴더를 못 읽는 날에도 그대로 동작한다.
SHADOW_HELPER_TEAM_DIR로 위치를 바꿀 수 있다(테스트).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import paths

TEAM_DIR = Path(r"H:\BRS\RND\agent\shadow-helper")
TEAM_KEYS = ("mk_url", "d3d_url", "scenario_dir")


def team_dir() -> Path:
    override = os.environ.get("SHADOW_HELPER_TEAM_DIR")
    return Path(override) if override else TEAM_DIR


def settings() -> dict[str, str]:
    """팀 기본값. 팀 폴더를 못 읽으면 마지막으로 읽어 둔 사본, 그것도 없으면 빈 값."""
    cache = paths.home_dir() / "team.json"
    data: Any = None
    try:
        raw = (team_dir() / "team.json").read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        try:
            cache.write_text(raw, encoding="utf-8")
        except OSError:
            pass
    except (OSError, ValueError):
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
    if not isinstance(data, dict):
        return {}
    return {key: str(data[key]).strip() for key in TEAM_KEYS if isinstance(data.get(key), str)}


def skills_cache() -> Path:
    return paths.home_dir() / "skills"


# 마지막 동기화 결과. result: team(팀 폴더와 맞춤) | cache(팀 폴더를 못 읽어 사본 사용) | none(사본도 없음) | override
last_sync: dict[str, Any] = {"result": None, "updated": [], "removed": []}


def sync_skills() -> str:
    """팀 폴더의 스킬을 이 PC의 사본에 맞춘다. 앱이 켜질 때 한 번 부른다.

    파일마다 내용 해시(SHA-256)를 사본과 비교해 다른 것만 받아 오고, 팀 폴더에서 지운 것은 사본에서도 지운다.
    바뀐 게 없으면 아무것도 쓰지 않고 사본을 그대로 쓴다. 팀 폴더를 못 읽으면 마지막 사본을 쓴다.
    """
    last_sync.update(result=None, updated=[], removed=[])
    if os.environ.get("SHADOW_HELPER_SKILLS"):
        last_sync["result"] = "override"
        return "override"
    source, target = team_dir() / "skills", skills_cache()
    try:
        files = sorted(path.relative_to(source) for path in source.rglob("*") if path.is_file()) if source.is_dir() else []
    except OSError:
        files = []
    result = "team"
    if not files:
        result = "cache" if target.is_dir() else "none"
    else:
        try:
            _mirror(source, files, target)
        except OSError:
            result = "cache"
    last_sync["result"] = result
    return result


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mirror(source: Path, files: list[Path], target: Path) -> None:
    for relative in files:
        data = (source / relative).read_bytes()  # 네트워크 드라이브는 파일마다 한 번만 읽는다
        dest = target / relative
        try:
            if _digest(dest.read_bytes()) == _digest(data):
                continue
        except OSError:
            pass  # 사본에 없음
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_name(dest.name + ".partial")
        partial.write_bytes(data)
        os.replace(partial, dest)  # 받다가 끊겨도 반쯤 쓴 파일이 남지 않게
        last_sync["updated"].append(relative.as_posix())
    # 팀 폴더에서 지운 파일·스킬은 사본에서도 지운다.
    keep = set(files)
    for dest in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        relative = dest.relative_to(target)
        if dest.is_file() and relative not in keep:
            dest.unlink()
            last_sync["removed"].append(relative.as_posix())
        elif dest.is_dir() and not any(dest.iterdir()):
            dest.rmdir()
