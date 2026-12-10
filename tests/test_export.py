"""씬 이어보기와 채택본 내보내기."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shadow_helper import fakes, media, structure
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
    assert sorted(p.name for p in folder.iterdir()) == [".shadow-helper-export.json", "S17.xml", "S17_C01.mp4", "S17_C02_편집본.mp4", "S17_C05.mp4", "S17_목록.txt", "내가 넣은 음악.wav"]


def test_export_with_nothing_picked_says_what_to_do(service):
    add_take(service, "S17", 2)
    with pytest.raises(ServiceError, match="채택"):
        service.export_scene("S17")
    assert [f["name"] for f in service.export_scene("S17", include_unpicked=True)["files"]] == ["S17_C02.mp4"]


def test_export_names_a_file_another_program_holds_instead_of_failing_with_500(scene, monkeypatch):
    folder = Path(scene.export_scene("S17")["folder"])
    scene.pick("S17", 1, "T1")
    real_copy = shutil.copy2

    def locked_copy(source, target, *args, **kwargs):
        # Windows에서 플레이어가 연 파일을 덮어쓰려 할 때와 같은 오류.
        if Path(target).name == "S17_C01.mp4":
            raise PermissionError(13, "Permission denied", str(target))
        return real_copy(source, target, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", locked_copy)
    response = TestClient(create_app(scene)).post("/api/scenes/S17/export", json={})
    assert response.status_code == 409
    assert "S17_C01.mp4" in response.json()["detail"] and "닫고 다시" in response.json()["detail"]

    # 바꿔 넣기(os.replace)에서 막히면 임시 파일이 아니라 열려 있는 쪽 이름을 댄다.
    monkeypatch.setattr(shutil, "copy2", real_copy)

    def locked_replace(*_, **__):
        raise PermissionError(13, "Permission denied", str(folder / "S17_joined.tmp.mp4"), None, str(folder / "S17_joined.mp4"))

    monkeypatch.setattr(scene, "_export_scene", locked_replace)
    with pytest.raises(ServiceError, match="S17_joined.mp4이") as caught:
        scene.export_scene("S17", joined=True)
    assert caught.value.status == 409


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


def make_480p(service, scene: str, cut: int, take: str) -> None:
    def apply(data):
        next(t for t in data["takes"] if t["id"] == take)["resolution"] = "480p"

    service.store.mutate(scene, cut, apply)


def test_only_480p_parts_of_the_joined_file_get_their_file_name_as_a_caption(scene, monkeypatch):
    """480p 미리보기 구간은 합본에서 알아보게 좌상단에 파일 이름을 얹는다. 1080p·720p 구간과 개별 클립은 그대로(2026-12-10)."""
    make_480p(scene, "S17", 1, "T2")
    seen = {}
    monkeypatch.setattr(media, "join", lambda parts, dest, captions=None: seen.update(parts=parts, captions=captions) or dest)
    result = scene.export_scene("S17", joined=True)
    assert [f["name"] for f in result["files"]] == ["S17_C01.mp4", "S17_C05.mp4"]
    assert seen["captions"] == ["S17_C01", None]


def test_join_command_overlays_the_caption_image_top_left():
    clips = [
        {"path": Path("a.mp4"), "width": 992, "height": 432, "fps": 24, "duration": 4.0, "audio": False, "caption_image": Path("c0.png")},
        {"path": Path("b.mp4"), "width": 992, "height": 432, "fps": 24, "duration": 4.0, "audio": False},
    ]
    command = media.join_command("ffmpeg", clips, Path("out.mp4"))
    assert command[command.index("c0.png") - 1] == "-i"
    graph = command[command.index("-filter_complex") + 1]
    assert "[b0][2:v]overlay=14:14:eof_action=repeat" in graph and graph.count("overlay") == 1


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg가 있어야 합본을 만든다")
def test_the_caption_is_drawn_on_the_480p_part_only(scene):
    import subprocess

    make_480p(scene, "S17", 1, "T2")

    def corner(path: Path, at: float) -> bytes:
        """좌상단 캡션 자리의 회색조 픽셀."""
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1", "-vf", "crop=iw/8:ih/12:0:0", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True,
        ).stdout

    def changed(a: bytes, b: bytes) -> float:
        """크게 달라진 픽셀의 비율."""
        return sum(abs(x - y) > 40 for x, y in zip(a, b)) / len(a)

    result = scene.export_scene("S17", joined=True)
    c01, c05 = (Path(f["path"]) for f in result["files"])
    joined = Path(result["joined"])
    assert changed(corner(joined, 1.0), corner(c01, 1.0)) > 0.2, "480p 구간에는 캡션이 있다"
    assert changed(corner(joined, 5.0), corner(c05, 1.0)) < 0.01, "720p 구간은 그대로"
    assert c01.read_bytes() == scene.store.resolve("S17", 1, "takes/T2.mp4").read_bytes(), "개별 클립은 원본 그대로"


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


# 프리미어 시퀀스 XML과 편집자용 zip -------------------------------------------------
def _sequence(xml_text: str):
    import xml.etree.ElementTree as ET

    assert xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>')
    return ET.fromstring(xml_text.split("\n", 2)[2]).find("sequence")


def test_sequence_xml_lays_clips_end_to_end_and_links_sound():
    from shadow_helper import premiere

    clips = [
        {"name": "S17_C01", "file_name": "S17_C01.mp4", "url": "clips/S17_C01.mp4", "duration": 4.0, "width": 992, "height": 432, "fps": 24, "audio": False, "marker": ("C01 T2", "손 동작 좋음")},
        {"name": "S17_C02", "file_name": "S17_C02.mp4", "url": "clips/S17_C02.mp4", "duration": 5.5, "width": 2560, "height": 1080, "fps": 24, "audio": True, "marker": None},
    ]
    sequence = _sequence(premiere.sequence_xml("S17 채택본", clips))
    assert sequence.findtext("name") == "S17 채택본"
    assert sequence.findtext("duration") == str(96 + 132)
    fmt = sequence.find("media/video/format/samplecharacteristics")
    assert (fmt.findtext("width"), fmt.findtext("height"), fmt.findtext("rate/timebase")) == ("2560", "1080", "24"), "가장 큰 클립 크기"

    video = sequence.findall("media/video/track/clipitem")
    assert [(c.findtext("start"), c.findtext("end")) for c in video] == [("0", "96"), ("96", "228")]
    assert [c.find("file").findtext("pathurl") for c in video] == ["clips/S17_C01.mp4", "clips/S17_C02.mp4"]
    assert video[0].findtext("marker/name") == "C01 T2" and video[0].findtext("marker/comment") == "손 동작 좋음"
    assert video[0].find("link") is None, "소리가 없는 클립은 묶을 것이 없다"
    # 다빈치는 클립 마커를 가져오지 않아서, 같은 내용을 클립이 시작하는 자리의 시퀀스 마커로도 적는다.
    assert [(m.findtext("name"), m.findtext("comment"), m.findtext("in")) for m in sequence.findall("marker")] == [("C01 T2", "손 동작 좋음", "0")]

    # 소리가 있는 클립만 오디오 트랙 두 개에 놓이고, 파일은 영상 쪽 정의를 참조한다.
    tracks = sequence.findall("media/audio/track")
    assert [[c.findtext("start") for c in t.findall("clipitem")] for t in tracks] == [["96"], ["96"]]
    left = tracks[0].find("clipitem")
    assert left.find("file").attrib == {"id": "file-2"} and len(left.find("file")) == 0
    assert [l.findtext("linkclipref") for l in video[1].findall("link")] == ["clipitem-2", "clipitem-2-a1", "clipitem-2-a2"]


def test_sequence_xml_marks_fractional_fps_as_ntsc():
    from shadow_helper import premiere

    clip = {"name": "a", "file_name": "a.mp4", "url": "a.mp4", "duration": 1.0, "fps": 23.976}
    sequence = _sequence(premiere.sequence_xml("s", [clip]))
    assert (sequence.findtext("rate/timebase"), sequence.findtext("rate/ntsc"), sequence.findtext("duration")) == ("24", "TRUE", "24")


def test_premiere_urls():
    from shadow_helper import premiere

    assert premiere.relative_url(r"clips\S17 C01.mp4") == "clips/S17%20C01.mp4"
    url = premiere.path_url(Path("D:/작업/S17_C01.mp4"))
    assert url.startswith("file://localhost/") and url.endswith("/S17_C01.mp4") and "%EC%9E%91%EC%97%85" in url


def test_export_writes_a_sequence_xml_pointing_at_the_exported_files(scene):
    from shadow_helper import premiere

    result = scene.export_scene("S17")
    xml_file = Path(result["xml"])
    assert xml_file.name == "S17.xml" and xml_file.parent == Path(result["folder"])
    sequence = _sequence(xml_file.read_text(encoding="utf-8"))
    video = sequence.findall("media/video/track/clipitem")
    assert [c.findtext("name") for c in video] == ["S17_C01", "S17_C05"]
    assert [c.find("file").findtext("pathurl") for c in video] == [premiere.path_url(Path(f["path"])) for f in result["files"]]
    assert video[0].findtext("marker/name") == "C01 T2"
    assert [(m.findtext("name"), m.findtext("in")) for m in sequence.findall("marker")] == [("C01 T2", "0"), ("C05 T1", "96")]
    assert result["package"] is None and not (xml_file.parent / "S17_편집용.zip").exists()


def test_package_bundles_joined_clips_and_a_folder_relative_xml(scene, monkeypatch):
    import zipfile

    # ffmpeg가 없는 PC에서도 zip은 만든다. 합본은 빠지고 그 사실을 목록에 적는다.
    monkeypatch.setattr(media.shutil, "which", lambda name: None)
    scene.memo("S17", 1, "T2", "손 동작 좋음")
    result = scene.export_scene("S17", package=True)
    assert result["joined"] is None and "ffmpeg" in result["join_error"]
    package = Path(result["package"])
    assert package.name == "S17_편집용.zip"
    with zipfile.ZipFile(package) as bundle:
        assert sorted(bundle.namelist()) == ["S17.xml", "S17_list.txt", "clips/S17_C01.mp4", "clips/S17_C05.mp4"]
        assert bundle.read("clips/S17_C01.mp4") == fakes.clip("clip_gray.mp4")
        sequence = _sequence(bundle.read("S17.xml").decode("utf-8"))
        guide = bundle.read("S17_list.txt").decode("utf-8")
    video = sequence.findall("media/video/track/clipitem")
    assert [c.find("file").findtext("pathurl") for c in video] == ["clips/S17_C01.mp4", "clips/S17_C05.mp4"]
    assert video[0].findtext("marker/comment") == "손 동작 좋음"
    assert video[0].findtext("duration") == "96", "ffprobe가 없으면 테이크 기록의 길이를 쓴다"
    assert "미디어 연결" in guide and "합본은 만들지 못해" in guide
    assert not list(package.parent.glob("*.part.zip"))

    # 묶지 않고 다시 내보내면 예전 zip을 지운다.
    again = scene.export_scene("S17")
    assert "S17_편집용.zip" in again["removed"] and not package.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg가 있어야 합본을 만든다")
def test_package_puts_the_joined_file_on_top(scene):
    import zipfile

    result = scene.export_scene("S17", package=True)
    assert result["joined"] and result["join_error"] is None
    with zipfile.ZipFile(result["package"]) as bundle:
        assert "S17_joined.mp4" in bundle.namelist()
        assert bundle.getinfo("clips/S17_C01.mp4").compress_type == zipfile.ZIP_STORED


def test_package_over_the_local_api(scene):
    with TestClient(create_app(scene)) as client:
        exported = client.post("/api/scenes/S17/export", json={"package": True}).json()
        assert exported["package"].endswith("S17_편집용.zip") and exported["xml"].endswith("S17.xml")


# 한 테이크에서 일부 샷만 쓰기 --------------------------------------------------------
def _shots(service, scene: str = "S12", cut: int = 1, labels: str = "ABC") -> None:
    """자료를 받은 것처럼 단위의 샷 목록을 둔다."""

    def apply(data):
        data["shots"] = [{"label": s, "origin": {"cut": cut, "label": s}, "use": True} for s in labels]

    service.store.mutate(scene, cut, apply)


def _cover_take(service, scene: str, cut: int, shots: str) -> str:
    """shots 샷을 담은 것으로 기록한 테이크(영상은 가짜)."""
    take_id = add_take(service, scene, cut)

    def apply(data):
        take = next(t for t in data["takes"] if t["id"] == take_id)
        take["covers"] = [{"shot": s, "cut": cut, "label": s} for s in shots]

    service.store.mutate(scene, cut, apply)
    return take_id


def test_picking_a_take_for_one_shot_trims_the_pick_that_also_had_it(service):
    # S30 C01: T1(A~D 전체)에서 B~D를, A만 담은 T2에서 A를 쓰려는 경우.
    _shots(service)
    t1 = _cover_take(service, "S12", 1, "ABC")
    t2 = _cover_take(service, "S12", 1, "A")
    service.pick("S12", 1, t1)
    data = service.pick("S12", 1, t2)
    assert data["picked"] == [t1, t2]
    assert data["pick_trimmed"] == [t1] and data["pick_replaced"] == []
    takes = {t["id"]: t for t in data["takes"]}
    assert [c["shot"] for c in takes[t1]["used"]] == ["B", "C"]
    assert takes[t1]["used_text"] == "C01 B·C" and takes[t1]["covers_text"] == "C01"
    assert takes[t2]["used_text"] is None, "담은 샷을 다 쓰면 일부가 아니다"
    covered, _ = structure.scene_coverage(service.store.list_cuts("S12"))
    assert covered == {(1, "A"): ["C01·T2"], (1, "B"): ["C01·T1"], (1, "C"): ["C01·T1"]}, "씬 목록에서 C01은 모두 채택"

    # 쓰는 샷을 직접 고를 수도 있다. 남은 샷까지 다 가져가면 그 채택은 풀린다.
    data = service.pick("S12", 1, t1, shots=["C"])
    assert [c["shot"] for c in next(t for t in data["takes"] if t["id"] == t1)["used"]] == ["C"]
    t3 = _cover_take(service, "S12", 1, "BC")
    data = service.pick("S12", 1, t3)
    assert data["pick_replaced"] == [t1] and data["picked"] == [t2, t3]
    assert "used" not in next(t for t in data["takes"] if t["id"] == t1), "풀린 채택은 쓰는 샷 기록도 지운다"
    with pytest.raises(ServiceError):
        service.pick("S12", 1, t3, shots=[])


def test_sequence_xml_cuts_a_piece_out_of_the_file_and_defines_the_file_once():
    from shadow_helper import premiere

    base = {"file_name": "S30_C01.mp4", "url": "clips/S30_C01.mp4", "file_duration": 15.0, "width": 992, "height": 432, "fps": 24, "audio": False, "marker": None}
    clips = [
        {**base, "name": "S30_C01", "in": 3.0, "duration": 4.0},
        {**base, "name": "S30_C01", "in": 10.0, "duration": 5.0},
    ]
    sequence = _sequence(premiere.sequence_xml("S30 채택본", clips))
    video = sequence.findall("media/video/track/clipitem")
    assert [tuple(c.findtext(k) for k in ("start", "end", "in", "out", "duration")) for c in video] == [("0", "96", "72", "168", "360"), ("96", "216", "240", "360", "360")]
    assert video[0].find("file").findtext("duration") == "360", "파일 정의에는 원본 전체 길이"
    assert video[1].find("file").attrib == {"id": "file-1"} and len(video[1].find("file")) == 0
    assert sequence.findtext("duration") == "216"


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg가 있어야 샷 경계를 찾는다")


@needs_ffmpeg
def test_export_cuts_the_shot_used_from_another_take_out_of_the_sequence(service, tmp_path):
    from test_takecheck import add_checked_take

    _shots(service)
    t1 = add_checked_take(service, tmp_path, "ABC", "ABC")  # 6초, 2·4초에 하드컷
    t2 = add_checked_take(service, tmp_path, "A", "A")
    service.pick("S12", 1, t1)
    service.pick("S12", 1, t2)

    result = service.export_scene("S12", joined=True)
    files = {f["take"]: f for f in result["files"]}
    assert [f["name"] for f in result["files"]] == ["S12_C01A.mp4", "S12_C01BC.mp4"], "쓰는 샷 순서·이름"
    assert files[t1]["partial"] and files[t1]["unused"] == ["A"]
    [(start, end)] = files[t1]["ranges"]
    assert abs(start - 2.0) < 0.1 and abs(end - 6.0) < 0.1
    assert Path(result["folder"], "S12_C01BC.mp4").stat().st_size == service.store.resolve("S12", 1, f"takes/{t1}.mp4").stat().st_size, "파일은 통째로"

    sequence = _sequence(Path(result["xml"]).read_text(encoding="utf-8"))
    video = sequence.findall("media/video/track/clipitem")
    assert [(c.findtext("start"), c.findtext("in"), c.findtext("out")) for c in video] == [("0", "0", "48"), ("48", "48", "144")]
    assert abs(media.info(Path(result["joined"]))["duration"] - 6.0) < 0.2, "합본도 T2의 A 2초 + T1의 B·C 4초"
    listing = Path(result["folder"], "S12_목록.txt").read_text(encoding="utf-8")
    assert "S12_C01BC.mp4\tC01 B·C\tT1\t채택\tA 빼고 씀" in listing

    reel = service.reel("S12")
    segment = next(c for c in reel["cuts"] if c["take"] == t1)
    assert segment["name"] == "C01 B·C" and [round(x) for x in segment["takes"][0]["range"]] == [2, 6]


@needs_ffmpeg
def test_without_a_shot_boundary_the_whole_take_goes_in_with_a_note(service, tmp_path):
    from test_takecheck import add_checked_take

    _shots(service)
    t1 = add_checked_take(service, tmp_path, "AB", "A")  # A 앵커 하나로 A+B를 하드컷 없이 이어 만든 테이크
    service.pick("S12", 1, t1, shots=["B"])
    result = service.export_scene("S12")
    [item] = result["files"]
    assert item["partial"] and item["ranges"] is None
    clip = _sequence(Path(result["xml"]).read_text(encoding="utf-8")).find("media/video/track/clipitem")
    assert (clip.findtext("in"), clip.findtext("out")) == ("0", "96")
    assert "직접 잘라" in clip.findtext("marker/comment")
    assert "샷 경계를 찾지 못해 통째로" in Path(result["folder"], "S12_목록.txt").read_text(encoding="utf-8")
