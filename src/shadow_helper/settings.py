"""환경설정. 이 PC에만 저장한다."""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import paths, team

CLIS = ("claude", "codex", "gemini")

# CLI별로 받는 effort 값. gemini에는 effort 옵션이 없다.
EFFORTS = {
    "claude": ["low", "medium", "high", "max"],
    # Codex 모델은 xhigh·max·ultra까지 받기도 하지만(모델마다 다름) 모든 목록 모델이 받는 xhigh까지만 연다.
    "codex": ["low", "medium", "high", "xhigh"],
    "gemini": [],
}

# 팀이 올려 둔 Morphic 로그인용 앱 등록 문서(client metadata). 설정이 비어 있으면 이 주소를 쓴다.
# 주소를 옮기면 여기만 바꾸면 되고, 작업자마다 한 번 다시 로그인해야 한다. (README "Morphic 연결")
MORPHIC_CLIENT_ID_URL_DEFAULT = (
    "https://cmgeugene.github.io/shadow-helper-client/shadow-helper-client.json"
)

DEFAULTS: dict[str, Any] = {
    "cli": "claude",
    "models": {"claude": "", "codex": "", "gemini": ""},  # 빈 값이면 CLI 기본값
    "efforts": {"claude": "high", "codex": "high", "gemini": ""},
    "skills": {"i2v": "seedance25-i2v", "v2v": "seedance25-v2v"},
    "morphic_project_id": "",
    "morphic_project_name": "",
    "morphic_client_id_url": "",  # 비어 있으면 MORPHIC_CLIENT_ID_URL_DEFAULT
    "pending_project": None,  # 에이전트가 요청한 프로젝트 변경. 앱에서 확정해야 반영된다.
    # 사내 서버의 두 서비스와 공유 드라이브의 시나리오 폴더. 공개 레포에는 값을 두지 않고 팀 폴더의 team.json이 기본값을 준다
    # (team.py). 이미 저장한 값이 있으면 그것을 쓴다(지운 값도 저장한 값이다). (README "사내 서버 주소")
    "mk_url": "",
    "d3d_url": "",
    "work_dir": "",
    # 씬별 시나리오 텍스트가 있는 폴더(master-keyframe의 assets/scenarios/scenes와 같은 형식). 씬에 직접 넣은 시나리오가 우선한다.
    "scenario_dir": "",
    "default_resolution": "720p",
    "daily_credit_limit": 0,  # 0이면 한도 없음
    # 드래프트 1080p 완성의 초당 크레딧. 실제로 한 번 완성하면 청구액에서 배운다(0이면 아직 모름).
    "final_credits_per_second": 0.0,
    # 생성이 상한보다 비싸 거절될 때 Morphic이 알려 준 실제 가격. 조건(모델|해상도|길이|레퍼런스 영상 길이) → 크레딧
    "price_quotes": {},
}

RESOLUTIONS = ("480p", "720p", "1080p")


class SettingsError(ValueError):
    pass


class Settings:
    def __init__(self, file: Path | None = None):
        self._file = file or paths.settings_file()
        self._lock = threading.Lock()
        self._team = team.settings()
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        data = deepcopy(DEFAULTS)
        data.update(self._team)
        if self._file.exists():
            try:
                stored = json.loads(self._file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                stored = {}
            for key, value in stored.items():
                if key not in data:
                    continue
                if isinstance(data[key], dict) and isinstance(value, dict):
                    data[key].update(value)
                else:
                    data[key] = value
        return data

    def _save(self) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        # 팀 기본값과 같은 값은 저장하지 않는다. 저장해 두면 팀 폴더에서 서버 주소를 바꿔도 이 PC에는 반영되지 않는다.
        data = {k: v for k, v in self._data.items() if not (k in self._team and v == self._team[k])}
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._file)

    # 읽기 -----------------------------------------------------------------
    def all(self) -> dict[str, Any]:
        with self._lock:
            data = deepcopy(self._data)
        data["work_dir"] = str(self.work_dir())
        data["team_dir"] = str(team.team_dir())
        data["team_defaults"] = deepcopy(self._team)
        data["efforts_allowed"] = EFFORTS
        data["project_set"] = bool(data["morphic_project_id"])
        data["morphic_client_id_url_default"] = MORPHIC_CLIENT_ID_URL_DEFAULT
        return data

    def morphic_client_id_url(self) -> str:
        """직접 넣은 주소가 있으면 그것을, 없으면 팀 기본 주소를 쓴다."""
        return self.get("morphic_client_id_url") or MORPHIC_CLIENT_ID_URL_DEFAULT

    def get(self, key: str) -> Any:
        with self._lock:
            return deepcopy(self._data[key])

    def work_dir(self) -> Path:
        with self._lock:
            raw = self._data["work_dir"]
        path = Path(raw) if raw else paths.default_work_dir()
        return path

    def model(self, cli: str | None = None) -> str:
        cli = cli or self.get("cli")
        return self.get("models").get(cli, "")

    def effort(self, cli: str | None = None) -> str:
        cli = cli or self.get("cli")
        return self.get("efforts").get(cli, "")

    # 쓰기 -----------------------------------------------------------------
    def update(self, changes: dict[str, Any], *, from_agent: bool = False) -> dict[str, Any]:
        """설정을 바꾼다.

        Morphic 프로젝트는 다른 작업자의 프로젝트에 들어가는 사고를 막는 유일한 지점이라,
        에이전트가 요청하면 바로 바꾸지 않고 pending_project에 올려 두고 앱에서 확정하게 한다.
        """
        with self._lock:
            data = self._data
            for key, value in changes.items():
                if key in ("morphic_project_id", "morphic_project_name"):
                    continue
                if key not in DEFAULTS or key == "pending_project":
                    raise SettingsError(f"알 수 없는 설정입니다: {key}")
                if key == "cli":
                    if value not in CLIS:
                        raise SettingsError(f"cli는 {', '.join(CLIS)} 중 하나여야 합니다.")
                    data["cli"] = value
                elif key in ("models", "efforts", "skills"):
                    if not isinstance(value, dict):
                        raise SettingsError(f"{key}는 객체여야 합니다.")
                    for sub, sub_value in value.items():
                        if key == "efforts" and sub_value and sub_value not in EFFORTS.get(sub, []):
                            allowed = ", ".join(EFFORTS.get(sub, [])) or "없음"
                            raise SettingsError(f"{sub}의 effort는 다음 중 하나여야 합니다: {allowed}")
                        data[key][sub] = str(sub_value)
                elif key == "default_resolution":
                    if value not in RESOLUTIONS:
                        raise SettingsError(f"해상도는 {', '.join(RESOLUTIONS)} 중 하나여야 합니다.")
                    data[key] = value
                elif key == "daily_credit_limit":
                    number = int(value)
                    if number < 0:
                        raise SettingsError("하루 크레딧 한도는 0 이상이어야 합니다.")
                    data[key] = number
                elif key in ("mk_url", "d3d_url", "morphic_client_id_url"):
                    data[key] = str(value).strip().rstrip("/")
                elif key == "price_quotes":
                    if not isinstance(value, dict):
                        raise SettingsError("price_quotes는 객체여야 합니다.")
                    data[key].update({str(k): float(v) for k, v in value.items()})
                elif key == "final_credits_per_second":
                    data[key] = max(0.0, float(value or 0))
                elif key == "scenario_dir":
                    data[key] = str(value).strip().strip('"')
                else:
                    data[key] = str(value).strip()

            if "morphic_project_id" in changes:
                project_id = str(changes["morphic_project_id"]).strip()
                name = str(changes.get("morphic_project_name", "")).strip()
                if from_agent:
                    data["pending_project"] = {
                        "id": project_id,
                        "name": name,
                        "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    }
                else:
                    data["morphic_project_id"] = project_id
                    data["morphic_project_name"] = name
                    data["pending_project"] = None
            self._save()
        return self.all()

    def confirm_pending_project(self, accept: bool) -> dict[str, Any]:
        with self._lock:
            pending = self._data.get("pending_project")
            if pending and accept:
                self._data["morphic_project_id"] = pending["id"]
                self._data["morphic_project_name"] = pending["name"]
            self._data["pending_project"] = None
            self._save()
        return self.all()
