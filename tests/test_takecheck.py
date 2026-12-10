"""테이크 기계 검사(takecheck)와 검수 기록.

기준값(takecheck 머리의 상수)은 2026-12-09 이 PC의 실제 테이크 536개 가운데 89개(앵커를 빌려 쓴 테이크 30여 개 포함)로 맞췄다.
- 하드컷 점수: 실제 컷은 0.35~0.78, 2D 동작은 대개 0.15 아래라 0.30으로 나눈다. 전환이 몇 프레임에 걸치면 0.4초 안의 것을 하나로 묶는다.
- 나뉜 컷: 전환이 이웃한 두 프레임에 반씩 나뉘면(S87 C01 T2: 0.13·0.15) 어느 쪽도 0.30에 못 미친다. 테이크 300개에서 이웃한 두 프레임이
  모두 0.10 이상·합 0.25 이상인 곳은 9곳, 전환 앞뒤 구도 상관이 진짜 컷 -0.17, 빠른 동작 0.44 이상이라 0.30으로 나눈다.
- 구도 유사도: 48x20 흑백 상관계수. i2v 50개에서 자기 앵커와는 중앙값 0.90(하위 10% 0.68), 다른 컷 앵커와는 상위 10%가 0.25.
  SSIM(320x136)은 자기 앵커도 중앙값 0.38이라 구별이 안 돼 버렸다.
- 앵커 없이 담은 샷은 앞 샷에 이어 붙기도(S59 C04 T2: A·C 앵커로 A+B+C, 하드컷 2개), 따로 나뉘기도(S51 C01 T4~T7) 해서
  기대 하드컷 수를 범위로 본다.
여기서는 ffmpeg로 만든 합성 영상으로 동작만 확인한다.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shadow_helper import takecheck as tc
from shadow_helper.api import create_app
from shadow_helper.service import ServiceError

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")

SOURCES = {
    "A": "testsrc2=size=640x272:rate=24",
    "B": "smptehdbars=size=640x272:rate=24",
    "C": "mandelbrot=size=640x272:rate=24",
}


def make_video(folder: Path, shots: str, seconds: float = 2.0) -> Path:
    """shots 글자마다 seconds초씩 이은 영상. 글자가 바뀌는 자리가 하드컷이다."""
    folder.mkdir(parents=True, exist_ok=True)
    args, labels = [], []
    for index, shot in enumerate(shots):
        args += ["-f", "lavfi", "-t", str(seconds), "-i", SOURCES[shot]]
        labels.append(f"[{index}:v]")
    out = folder / f"{shots}.mp4"
    graph = "".join(labels) + f"concat=n={len(shots)}:v=1:a=0,format=yuv420p[v]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", graph, "-map", "[v]", "-c:v", "libx264", "-crf", "18", str(out)], check=True)
    return out


def make_anchor(folder: Path, shot: str) -> Path:
    out = folder / f"anchor_{shot}.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", SOURCES[shot], "-frames:v", "1", str(out)], check=True)
    return out


# 계산만 -------------------------------------------------------------------------
def test_plan_puts_shots_without_their_own_anchor_after_the_previous_one():
    anchors = [{"shot": "A", "file": "a.png"}, {"shot": "C", "file": "c.png"}]
    plan = tc.plan_segments(["A", "B", "C"], anchors)
    assert [(s["anchor_shot"], s["shots"]) for s in plan] == [("A", ["A", "B"]), ("C", ["C"])]
    # 맨 앞 샷에 앵커가 없으면 첫 앵커 구간에 붙는다(S58 C04: B·C·D 앵커로 A+B+C+D).
    plan = tc.plan_segments(["A", "B", "C"], [{"shot": "B", "file": "b.png"}, {"shot": "C", "file": "c.png"}])
    assert [(s["anchor_shot"], s["shots"]) for s in plan] == [("B", ["A", "B"]), ("C", ["C"])]
    assert tc.plan_segments(["A", "B"], []) == [{"anchor_shot": None, "anchor": None, "shots": ["A", "B"]}]


def test_cuts_merge_neighbours_and_runs_become_flashes():
    frame = 1 / 24
    scores = [(i * frame, 0.01) for i in range(200)]
    scores[48] = (48 * frame, 0.6)  # 하드컷
    scores[49] = (49 * frame, 0.4)  # 두 프레임에 걸친 전환
    for i in range(120, 126):  # 연달아 크게 바뀜
        scores[i] = (i * frame, 0.5)
    cuts, flashes = tc.find_cuts(scores)
    assert cuts == [round(48 * frame, 3)]
    assert flashes == [(round(120 * frame, 2), round(125 * frame, 2))]


@needs_ffmpeg
def test_cut_split_over_two_frames_counts_only_where_the_picture_changes(tmp_path):
    # S87 C01 T2: 전환이 이웃한 두 프레임에 0.13·0.15로 나뉘어 어느 쪽도 0.30에 못 미쳤다.
    # 점수는 만들어 넣고, 앞뒤 구도 비교는 실제 영상(A 2초 → B 2초)으로 한다.
    video = make_video(tmp_path, "AB")
    frame = 1 / 24
    scores = [(i * frame, 0.01) for i in range(96)]
    scores[47], scores[48] = (47 * frame, 0.13), (48 * frame, 0.15)  # A→B 자리(2.0초): 컷
    scores[23], scores[24] = (23 * frame, 0.13), (24 * frame, 0.15)  # A 한가운데: 구도가 그대로라 빠른 동작
    scores[70], scores[72] = (70 * frame, 0.14), (72 * frame, 0.14)  # 이웃하지 않음(2D는 2프레임마다 그림이 바뀜)
    assert tc.find_cuts(scores)[0] == []
    assert tc.find_split_cuts(video, scores, []) == [round(48 * frame, 3)]
    assert tc.find_split_cuts(video, scores, [2.1]) == []  # 이미 잡은 컷 옆이면 다시 세지 않는다


def test_pops_are_lone_jumps_among_drawn_frames():
    frame = 1 / 24
    # 2D: 2프레임마다 그림이 바뀐다(0.05), 사이 프레임은 0.
    scores = [(i * frame, 0.05 if i % 2 == 0 else 0.0) for i in range(120)]
    scores[60] = (60 * frame, 0.2)  # 혼자 튐
    assert [p["at"] for p in tc.find_pops(scores)] == [round(60 * frame, 3)]
    # 빠른 동작: 주변 그림 바뀜도 함께 크면 튐이 아니다.
    fast = [(t, 0.18 if 50 <= i <= 70 and s else s) for i, (t, s) in enumerate(scores)]
    assert tc.find_pops(fast) == []


# ffmpeg로 실제 검사 --------------------------------------------------------------
@needs_ffmpeg
def test_check_matches_segments_to_the_anchors_sent(tmp_path):
    video = make_video(tmp_path, "ABC")
    anchors = [{"shot": s, "file": str(make_anchor(tmp_path, s))} for s in "ABC"]
    result = tc.check(video, covers=list("ABC"), anchors=anchors, seconds=6, length=6.0, out_dir=tmp_path / "out")
    assert result["verdict"] == "pass", result["issues"]
    assert len(result["cuts"]) == 2 and result["expected_cuts"] == [2, 2]
    assert [s["anchor_shot"] for s in result["segments"]] == ["A", "B", "C"]
    assert all(s["similarity"] > 0.8 for s in result["segments"])
    base = [i for i in result["images"] if not i["extra"]]
    assert len(base) == 6 and all(Path(i["file"]).is_file() for i in result["images"])
    assert "위 = 보낸 앵커 A" in base[0]["caption"]


@needs_ffmpeg
def test_shot_made_without_its_anchor_is_a_note_not_a_problem(tmp_path):
    # A·C 앵커만 보내 A+B+C를 만들었고, B가 따로 하드컷으로 나뉜 경우
    video = make_video(tmp_path, "ABC")
    anchors = [{"shot": s, "file": str(make_anchor(tmp_path, s))} for s in "AC"]
    result = tc.check(video, covers=list("ABC"), anchors=anchors, seconds=6, length=6.0, out_dir=tmp_path / "out")
    assert result["verdict"] == "pass", result["issues"]
    assert [(s["anchor_shot"], s["shots"]) for s in result["segments"]] == [("A", ["A"]), (None, ["B"]), ("C", ["C"])]
    assert any("앵커 없이" in n for n in result["notes"])


@needs_ffmpeg
def test_missing_cut_and_short_video_are_reported(tmp_path):
    video = make_video(tmp_path, "AA")  # 하드컷 없이 4초
    anchors = [{"shot": s, "file": str(make_anchor(tmp_path, s))} for s in "AB"]
    result = tc.check(video, covers=["A", "B"], anchors=anchors, seconds=4, length=4.0, out_dir=tmp_path / "o1")
    assert result["verdict"] == "warn"
    assert any(i.startswith("하드컷 0개") for i in result["issues"])
    short = tc.check(video, covers=["A"], anchors=anchors[:1], seconds=8, length=4.0, out_dir=tmp_path / "o2")
    assert short["verdict"] == "fail" and short["issues"][0].startswith("길이 부족")


@needs_ffmpeg
def test_zoom_crops_and_enlarges(tmp_path):
    video = make_video(tmp_path, "A")
    made = tc.zoom(video, 0.5, (0.25, 0.25, 0.5, 0.5), tmp_path / "z.jpg", width=640)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(made)], capture_output=True, text=True)
    assert probe.stdout.strip() == "640,272"


def test_strip_times_are_spaced_by_fps_and_capped():
    assert tc.strip_times(1.0, 2.0, 4) == [1.0, 1.25, 1.5, 1.75, 2.0]
    many = tc.strip_times(0, 10, 8)
    assert len(many) == tc.MAX_STRIP and many[0] == 0 and many[-1] == 10
    assert tc.strip_times(3, 3, 4) == [3.0]


@needs_ffmpeg
def test_strip_tiles_the_frames_in_time_order(tmp_path):
    video = make_video(tmp_path, "A")
    made, times, cols = tc.strip(video, 0.0, 1.0, 4, (0, 0, 0.5, 0.5), tmp_path / "s.jpg", width=600)
    assert times == [0.0, 0.25, 0.5, 0.75, 1.0] and cols == 5
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(made)], capture_output=True, text=True)
    assert probe.stdout.strip() == "600,52", "5장 한 줄, 한 장 폭 120 (반쪽 320x136 → 120x51, 짝수로 52)"


@needs_ffmpeg
def test_still_stretch_is_a_note_not_a_freeze(tmp_path):
    """와이드샷의 작은 움직임은 화면 전체로는 멈춘 것처럼 잡힌다(S87 C08 T6). 짧으면 참고로만, '멈춤'이라고 하지 않는다."""
    folder = tmp_path / "still"
    folder.mkdir()
    still = folder / "still.mp4"
    graph = "[0:v]trim=0:1,setpts=PTS-STARTPTS[a];[1:v]trim=0:1.5,setpts=PTS-STARTPTS[b];[2:v]trim=0:1.5,setpts=PTS-STARTPTS[c];[a][b][c]concat=n=3:v=1:a=0,format=yuv420p[v]"
    args = ["-f", "lavfi", "-i", SOURCES["A"], "-f", "lavfi", "-i", "color=c=gray:size=640x272:rate=24", "-f", "lavfi", "-i", SOURCES["A"]]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", graph, "-map", "[v]", "-c:v", "libx264", "-crf", "18", str(still)], check=True)
    result = tc.check(still, covers=["A"], anchors=[], seconds=4, length=4.0, out_dir=tmp_path / "out")
    assert result["freezes"], "회색 1.5초가 잡힌다"
    assert any(n.startswith("움직임이 거의 없는 구간:") for n in result["notes"])
    assert not any("멈춘" in i or "움직임이 거의 없는" in i for i in result["issues"])


# 서비스·API ----------------------------------------------------------------------
def add_checked_take(service, tmp_path, shots: str = "AB", anchored: str = "AB") -> str:
    """S12 C01(샷 A·B·C)에 shots 영상과 anchored 샷의 앵커를 보낸 것으로 기록한 테이크를 만든다."""
    video = make_video(tmp_path / "src", shots)
    made = {}

    def apply(data):
        take_id = service.store.next_take_id(data)
        refs = []
        for index, shot in enumerate(anchored, 1):
            relative = f"inputs/anchor_{shot}.png"
            target = service.store.resolve("S12", 1, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(make_anchor(tmp_path / "src", shot), target)
            data["inputs"].append({"id": f"in-{shot}", "kind": "anchor", "shot": shot, "file": relative, "status": "ready", "use": True})
            refs.append({"tag": f"@image{index}", "input_id": f"in-{shot}", "title": f"앵커 {shot}"})
        data["takes"].append(
            {
                "id": take_id, "status": "done", "prompt_en": "She turns.", "seconds": 2 * len(shots), "resolution": "480p", "memo": "",
                "file": f"takes/{take_id}.mp4", "refs": refs, "covers": [{"shot": s, "cut": 1, "label": s} for s in shots],
            }
        )
        made["id"] = take_id

    service.store.mutate("S12", 1, apply)
    target = service.store.resolve("S12", 1, f"takes/{made['id']}.mp4")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(video, target)
    return made["id"]


@needs_ffmpeg
def test_inspect_checks_once_and_keeps_the_result_on_the_take(service, tmp_path):
    take = add_checked_take(service, tmp_path)
    first = service.inspect_take("S12", 1, take)
    assert first["check"]["verdict"] == "pass" and first["prompt_en"] == "She turns."
    assert [c["shot"] for c in first["conti"]] == ["A", "B"]
    assert all(Path(i["path"]).is_file() for i in first["check"]["images"])
    saved = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take)["check"]
    assert saved["version"] == tc.VERSION and saved["images"][0]["file"].startswith(f"takes/{take}_check/")
    assert saved["images"][0]["url"].startswith(f"/files/S12/C01/takes/{take}_check/")
    # 영상이 그대로면 다시 검사하지 않는다.
    assert service.inspect_take("S12", 1, take)["check"]["at"] == first["check"]["at"]
    # 1080p로 완성해 영상이 바뀌어도(같은 영상의 다시 렌더링) 드래프트 때의 검사를 그대로 쓴다.
    service._patch_take("S12", 1, take, {"draft_file": f"takes/{take}.mp4", "file": f"takes/{take}_1080p.mp4"})
    assert service.inspect_take("S12", 1, take)["check"]["at"] == first["check"]["at"]


def test_review_is_kept_apart_from_the_memo(service, tmp_path):
    from test_export import add_take

    take = add_take(service, "S12", 1)
    service.memo("S12", 1, take, "작업자 메모")
    service.review("S12", 1, take, verdict="problem", notes="3.2초 B 구간 옷 색이 바뀜", revision="B에서 스웨터 색을 앵커와 같게", by="claude")
    saved = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take)
    assert saved["memo"] == "작업자 메모"
    assert saved["review"]["verdict"] == "problem" and saved["review"]["revision"].startswith("B에서")
    with pytest.raises(ServiceError, match="verdict"):
        service.review("S12", 1, take, verdict="good")
    service.review("S12", 1, take, verdict="")
    assert "review" not in next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take)


@needs_ffmpeg
def test_api_inspect_zoom_and_review(service, tmp_path):
    take = add_checked_take(service, tmp_path, "A", "A")
    client = TestClient(create_app(service))
    data = client.get(f"/api/cuts/S12/1/takes/{take}/inspect").json()
    assert data["check"]["verdict"] == "pass"
    image = data["check"]["images"][0]
    assert client.get(f"/files/S12/C01/{image['file']}").status_code == 200
    zoom = client.post(f"/api/cuts/S12/1/takes/{take}/zoom", json={"at": 0.5, "region": [0, 0, 0.5, 0.5]}).json()
    assert Path(zoom["path"]).is_file()
    strip = client.post(f"/api/cuts/S12/1/takes/{take}/strip", json={"start": 0, "end": 1, "fps": 2}).json()
    assert Path(strip["path"]).is_file() and strip["times"] == [0.0, 0.5, 1.0] and "연속 프레임 3장" in strip["caption"]
    cut = client.put(f"/api/cuts/S12/1/takes/{take}/review", json={"verdict": "ok", "notes": "앵커와 같음", "by": "claude"}).json()
    assert next(t for t in cut["takes"] if t["id"] == take)["review"]["verdict"] == "ok"


@needs_ffmpeg
async def test_generation_runs_the_check_before_it_reports_done(service):
    from test_flow import PROJECT, prepare_cut

    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    service.update_settings(PROJECT)
    await service.start_generate("S17", 3, confirmed_credits=364)
    await service.wait_idle()
    take = service.cut("S17", 3)["takes"][0]
    assert take["status"] == "done"
    assert take["check"]["verdict"] in ("pass", "warn", "fail") and take["check"]["file"] == take["file"]


def test_screen_files_are_revalidated_after_updates(service):
    response = TestClient(create_app(service)).get("/static/styles.css")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
