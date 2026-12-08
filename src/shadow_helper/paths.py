"""파일 위치. 설정과 로그인 토큰은 이 PC의 사용자 폴더에만 둔다."""

from __future__ import annotations

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def home_dir() -> Path:
    """설정 폴더. 테스트에서는 SHADOW_HELPER_HOME으로 바꾼다."""
    override = os.environ.get("SHADOW_HELPER_HOME")
    if override:
        base = Path(override)
    elif os.name == "nt" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"]) / "shadow-helper"
    else:
        base = Path.home() / ".shadow-helper"
    base.mkdir(parents=True, exist_ok=True)
    return base


def settings_file() -> Path:
    return home_dir() / "settings.json"


def default_work_dir() -> Path:
    # CLI에 경로를 넘길 때 따옴표 문제가 생기지 않도록 공백 없는 이름을 쓴다.
    return Path.home() / "Documents" / "SHADOW-Helper"


def skills_dir() -> Path:
    """프롬프트 스킬 폴더. 팀 폴더(team.py)에서 받아 둔 이 PC의 사본을 쓴다.

    레포에는 스킬을 두지 않는다(공개 레포). 직접 받아 둔 skills/가 레포에 있고 사본이 아직 없으면 그것을 쓴다.
    데모와 테스트는 SHADOW_HELPER_SKILLS로 데모용 스킬(demo_skills)을 준다.
    """
    override = os.environ.get("SHADOW_HELPER_SKILLS")
    if override:
        return Path(override)
    cache = home_dir() / "skills"
    if cache.is_dir() or not (REPO_ROOT / "skills").is_dir():
        return cache
    return REPO_ROOT / "skills"


def demo_skills_dir() -> Path:
    return Path(__file__).resolve().parent / "demo_skills"


def web_dir() -> Path:
    return Path(__file__).resolve().parent / "web"


_SAFE = re.compile(r"[^0-9A-Za-z가-힣_\-]+")


def safe_name(value: str) -> str:
    """폴더 이름으로 쓸 수 있게 정리한다. 경로 구분자와 점은 남기지 않는다."""
    cleaned = _SAFE.sub("_", str(value).strip()).strip("_")
    if not cleaned:
        raise ValueError(f"이름으로 쓸 수 없는 값입니다: {value!r}")
    return cleaned
