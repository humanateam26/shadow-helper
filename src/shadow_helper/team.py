"""팀 폴더. 공개 레포에 두지 않는 것(사내 서버 주소, 프롬프트 스킬)은 사내 공유 드라이브의 이 폴더에 둔다.

- team.json: 환경설정 기본값(mk_url, d3d_url, scenario_dir). 작업자가 저장한 값이 있으면 그것이 우선이다.
- skills/: 프롬프트 스킬. 앱이 켜질 때와 초안을 쓸 때 이 PC의 설정 폴더(skills/)로 맞춰 복사해 두고 그 사본을 쓴다.
  CLI가 네트워크 드라이브를 직접 읽지 않게 하고, 드라이브가 잠깐 끊겨도 마지막 사본으로 계속 쓰기 위해서다.

둘 다 마지막으로 읽은 것을 설정 폴더에 남겨 두어, 팀 폴더를 못 읽는 날에도 그대로 동작한다.
SHADOW_HELPER_TEAM_DIR로 위치를 바꿀 수 있다(테스트).
"""

from __future__ import annotations

import json
import os
import shutil
import time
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


_last_sync: dict[str, Any] = {"at": 0.0, "result": None}


def sync_skills(*, max_age_s: float = 30.0) -> str:
    """팀 폴더의 스킬을 이 PC의 사본에 맞춘다. 결과: team(맞춤) | cache(못 읽어 사본 사용) | none(사본도 없음) | override.

    max_age_s 안에 이미 맞췄으면 다시 하지 않는다(초안을 연달아 쓸 때 네트워크 드라이브를 매번 훑지 않게).
    """
    if os.environ.get("SHADOW_HELPER_SKILLS"):
        return "override"
    if _last_sync["result"] == "team" and time.monotonic() - _last_sync["at"] < max_age_s:
        return "team"
    source, target = team_dir() / "skills", skills_cache()
    try:
        files = {path.relative_to(source): path for path in source.rglob("*") if path.is_file()} if source.is_dir() else None
    except OSError:
        files = None
    if not files:
        result = "cache" if target.is_dir() else "none"
    else:
        result = "team"
        try:
            _mirror(files, target)
        except OSError:
            result = "cache"
    _last_sync.update(at=time.monotonic(), result=result)
    return result


def _mirror(files: dict[Path, Path], target: Path) -> None:
    for relative, source in files.items():
        dest = target / relative
        stat = source.stat()
        if dest.is_file():
            current = dest.stat()
            if current.st_size == stat.st_size and int(current.st_mtime) == int(stat.st_mtime):
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    # 팀 폴더에서 지운 파일·스킬은 사본에서도 지운다.
    for dest in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        relative = dest.relative_to(target)
        if dest.is_file() and relative not in files:
            dest.unlink()
        elif dest.is_dir() and not any(dest.iterdir()):
            dest.rmdir()
