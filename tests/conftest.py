from __future__ import annotations

import pytest

from shadow_helper import clis, fakes, paths, team
from shadow_helper.service import Service
from shadow_helper.settings import Settings


@pytest.fixture(autouse=True)
def no_team_folder(tmp_path, monkeypatch):
    """테스트는 실제 팀 폴더(사내 서버 주소, 스킬)와 이 PC의 설정 폴더를 건드리지 않는다. 스킬은 데모용을 쓴다."""
    monkeypatch.setenv("SHADOW_HELPER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "no-team"))
    monkeypatch.setenv("SHADOW_HELPER_SKILLS", str(paths.demo_skills_dir()))
    team.last_sync.update(result=None, updated=[], removed=[])


def fast_cli(cli: str, prompt: str, **_):
    revised = "## 수정 작업" in prompt
    text = fakes.DEMO_OUTPUT.format(
        seconds=8,
        lead="@video1 drives motion." if "@video1" in prompt else "@image1 is the first frame.",
        hand="Her hand snaps up to her chest." if revised else "Her hand rises slowly to her chest.",
        hand_ko="빠르게" if revised else "천천히",
    )
    return clis.RunResult(text=text, elapsed_s=0.0, command=[cli])


@pytest.fixture
def make_service(tmp_path, monkeypatch):
    monkeypatch.setenv("SHADOW_HELPER_HOME", str(tmp_path / "home"))

    def build(**overrides) -> Service:
        settings = Settings(tmp_path / "home" / "settings.json")
        settings.update({"mk_url": "http://mk.test", "d3d_url": "http://d3d.test", "work_dir": str(tmp_path / "work"), "scenario_dir": ""})
        options = dict(
            mk_transport=fakes.mk_transport(),
            d3d_transport=fakes.d3d_transport(steps=2),
            morphic_client=fakes.FakeMorphic(polls=2),
            cli_runner=fast_cli,
            poll_interval_s=0.01,
        )
        options.update(overrides)
        return Service(settings, **options)

    return build


@pytest.fixture
def service(make_service) -> Service:
    return make_service()
