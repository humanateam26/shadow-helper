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
    override = os.environ.get("SHADOW_HELPER_SKILLS")
    return Path(override) if override else REPO_ROOT / "skills"


def web_dir() -> Path:
    return Path(__file__).resolve().parent / "web"


_SAFE = re.compile(r"[^0-9A-Za-z가-힣_\-]+")


def safe_name(value: str) -> str:
    """폴더 이름으로 쓸 수 있게 정리한다. 경로 구분자와 점은 남기지 않는다."""
    cleaned = _SAFE.sub("_", str(value).strip()).strip("_")
    if not cleaned:
        raise ValueError(f"이름으로 쓸 수 없는 값입니다: {value!r}")
    return cleaned
