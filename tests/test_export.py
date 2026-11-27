"""씬 이어보기와 채택본 내보내기."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shadow_helper import fakes, media
from shadow_helper.api import create_app
from shadow_helper.service import ServiceError


def add_take(service, scene: str, cut: int, *, status: str = "done", content: bytes | None = None) -> str:
    """생성 과정을 거치지 않고 테이크 기록과 영상 파일을 바로 만든다."""
    made = {}

    def apply(data):
        take_id = service.store.next_take_id(data)
        take = {"id": take_id, "status": status, "prompt_en": "", "seconds": 4, "resolution": "720p", "memo": "", "file": None}
        if status == "done":
            take["file"] = f"takes/{take_id}.mp4"
            take["meta"] = {"duration": 4.0, "width": 1280, "height": 548}
        data["takes"].append(take)
        made["id"] = take_id

    service.store.mutate(scene, cut, apply)
    if status == "done":
        target = service.store.resolve(scene, cut, f"takes/{made['id']}.mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if content is not None else fakes.clip())
    return made["id"]


@pytest.fixture
def scene(service):
    """S17: C01은 T2 채택, C02는 테이크만 있고 채택 전, C03은 생성 실패뿐, C05는 T1 채택."""
    add_take(service, "S17", 1)
    add_take(service, "S17", 1, content=fakes.clip("clip_gray.mp4"))
    service.pick("S17", 1, "T2")
    add_take(service, "S17", 2)
    add_take(service, "S17", 3, status="failed")
    add_take(service, "S17", 5)
    service.pick("S17", 5, "T1")
    return service


def test_reel_plays_picked_takes_and_falls_back_to_the_latest(scene):
    reel = scene.reel("S17")
    assert [(c["label"], c["take"], c["picked"]) for c in reel["cuts"]] == [
        ("C01", "T2", True),
        ("C02", "T1", False),
        ("C03", None, False),
        ("C05", "T1", True),
    ]
    assert reel["playable"] == 3 and reel["picked"] == 2 and reel["seconds"] == 12.0
    # 이어 보다가 다른 테이크로 바꿔 끼워 볼 수 있게 컷의 완료된 테이크를 모두 준다.
    assert [t["id"] for t in reel["cuts"][0]["takes"]] == ["T1", "T2"]
    assert reel["cuts"][0]["takes"][1]["url"].split("?")[0] == "/files/S17/C01/takes/T2.mp4"
    assert reel["exported"] is False


def test_export_collects_picked_takes_under_stable_names(scene):
    result = scene.export_scene("S17")
    folder = Path(result["folder"])
    assert folder == Path(scene.settings.get("work_dir")) / "exports" / "S17"
    assert [(f["name"], f["take"]) for f in result["files"]] == [("S17_C01.mp4", "T2"), ("S17_C05.mp4", "T1")]
    assert result["skipped"] == ["C02", "C03"]
    assert (folder / "S17_C01.mp4").read_bytes() == fakes.clip("clip_gray.mp4")
    assert "S17_C01.mp4\tC01\tT2\t채택" in (folder / "S17_목록.txt").read_text(encoding="utf-8")
    assert scene.reel("S17")["exported"] is True

    # 채택을 바꾸고 다시 내보내면 같은 이름의 파일이 바뀐다. 편집 프로그램의 프로젝트가 그대로 따라온다.
    scene.pick("S17", 1, "T1")
    again = scene.export_scene("S17")
    assert [(f["name"], f["take"]) for f in again["files"]][0] == ("S17_C01.mp4", "T1")
    assert (folder / "S17_C01.mp4").read_bytes() == fakes.clip()


def test_export_removes_cuts_that_are_no_longer_picked_but_keeps_other_files(scene):
    folder = Path(scene.export_scene("S17", include_unpicked=True)["folder"])
    assert sorted(p.name for p in folder.glob("*.mp4")) == ["S17_C01.mp4", "S17_C02.mp4", "S17_C05.mp4"]
    (folder / "내가 넣은 음악.wav").write_bytes(b"x")
    (folder / "S17_C02_편집본.mp4").write_bytes(b"x")

    result = scene.export_scene("S17")
    assert result["removed"] == ["S17_C02.mp4"]
    assert sorted(p.name for p in folder.iterdir()) == [".shadow-helper-export.json", "S17_C01.mp4", "S17_C02_편집본.mp4", "S17_C05.mp4", "S17_목록.txt", "내가 넣은 음악.wav"]


def test_export_with_nothing_picked_says_what_to_do(service):
    add_take(service, "S17", 2)
    with pytest.raises(ServiceError, match="채택"):
        service.export_scene("S17")
    assert [f["name"] for f in service.export_scene("S17", include_unpicked=True)["files"]] == ["S17_C02.mp4"]


def test_join_command_fits_every_clip_to_the_first_and_fills_missing_sound():
    clips = [
        {"path": Path("a.mp4"), "width": 1280, "height": 548, "fps": 24, "duration": 4.0, "audio": True},
        {"path": Path("b.mp4"), "width": 2560, "height": 1080, "fps": 24, "duration": 5.5, "audio": False},
    ]
    command = media.join_command("ffmpeg", clips, Path("out.mp4"))
    graph = command[command.index("-filter_complex") + 1]
    assert graph.count("scale=1280:548") == 2, "해상도가 다른 테이크도 첫 컷 크기에 맞춘다"
    assert "anullsrc=r=48000:cl=stereo,atrim=duration=5.500[a1]" in graph
    assert graph.endswith("[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")

    silent = media.join_command("ffmpeg", [{**c, "audio": False} for c in clips], Path("out.mp4"))
    assert "anullsrc" not in silent[silent.index("-filter_complex") + 1] and "-c:a" not in silent


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg가 있어야 실제로 이어 볼 수 있다")
def test_joined_file_is_as_long_as_the_cuts_together(scene):
    result = scene.export_scene("S17", joined=True)
    assert result["join_error"] is None
    joined = Path(result["joined"])
    assert joined.name == "S17_joined.mp4"
    parts = sum(media.info(Path(f["path"]))["duration"] for f in result["files"])
    assert media.info(joined)["duration"] == pytest.approx(parts, abs=0.3)
    # 이어 붙이지 않고 다시 내보내면, 컷 구성이 달라졌을 수 있는 예전 파일을 남기지 않는다.
    assert "S17_joined.mp4" in scene.export_scene("S17")["removed"] and not joined.exists()


def test_without_ffmpeg_the_cut_files_are_still_exported(scene, monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda name: None)
    result = scene.export_scene("S17", joined=True)
    assert result["joined"] is None and "ffmpeg" in result["join_error"]
    assert len(result["files"]) == 2


def test_reel_and_export_over_the_local_api(scene):
    with TestClient(create_app(scene)) as client:
        assert client.get("/api/scenes/S17/reel").json()["playable"] == 3
        assert client.post("/api/scenes/S17/export/open-folder").status_code == 404
        exported = client.post("/api/scenes/S17/export", json={"include_unpicked": True}).json()
        assert [f["cut"] for f in exported["files"]] == ["C01", "C02", "C05"]
        nothing = client.post("/api/scenes/S99/export", json={})
        assert nothing.status_code == 409 and "내보낼 영상이 없습니다" in nothing.json()["detail"]
