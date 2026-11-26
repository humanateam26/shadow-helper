"""씬 시나리오: 작업자는 씬 시나리오, 컷 콘티, 앵커샷을 함께 읽히고 컷마다 프롬프트를 만든다.

시나리오 파일은 master-keyframe의 assets/scenarios/scenes와 같은 형식이다(씬마다 하나, 컷마다 `[CUT #n]` 표시).
환경설정의 시나리오 폴더에서 찾고, 씬 보드에서 씬별로 직접 넣은 것이 먼저다.
"""

from __future__ import annotations

from pathlib import Path

from fakes_helpers import RecordingCli

from shadow_helper import prompts, scenario

S12 = """S# 12 분장실. N.

[CUT #1] 매니저가 들어온다 :
매니저(V.O)
소라야, 준비됐어?
문이 열리고 매니저가 들어온다.

[CUT #2] 거울 앞의 소라 :
소라가 거울 속 자신을 오래 본다.
"""


def scenario_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "scenes"
    folder.mkdir()
    (folder / "S012_분장실_N.txt").write_text(S12, encoding="utf-8")
    (folder / "S017_무대_뒤.txt").write_text("S# 17 무대 뒤.\n\n[CUT #1] 복도 :\n걷는다.\n", encoding="utf-8")
    return folder


def test_files_and_cuts_follow_the_master_keyframe_format(tmp_path):
    assert scenario.scene_code_of("S002_공연장_외곽_N.txt") == "S02"
    assert scenario.scene_code_of("S083-1_기획사_옥상.txt") == "S83A"
    assert scenario.scene_code_of("README.md") is None

    folder = scenario_folder(tmp_path)
    assert scenario.find_in_folder(folder, "S12").name == "S012_분장실_N.txt"
    assert scenario.find_in_folder(folder, "S99") is None
    (folder / "S012_다른_판본.txt").write_text(S12, encoding="utf-8")
    assert scenario.find_in_folder(folder, "S12") is None, "같은 씬 파일이 둘이면 어느 것인지 알 수 없어 고르지 않는다"
    (folder / "S12").mkdir()
    (folder / "S12" / "scenario.txt").write_text(S12, encoding="utf-8")
    assert scenario.find_in_folder(folder, "S12") == folder / "S12" / "scenario.txt"

    parsed = scenario.parse(S12)
    assert parsed["header"] == "S# 12 분장실. N."
    assert sorted(parsed["cuts"]) == [1, 2]
    assert parsed["cuts"][1]["label"] == "매니저가 들어온다"
    assert parsed["cuts"][1]["text"].startswith("[CUT #1]") and "소라야, 준비됐어?" in parsed["cuts"][1]["text"]
    assert "거울" not in parsed["cuts"][1]["text"]
    # 시나리오에 없는 컷(작업 중에 만든 컷 등)은 가장 가까운 앞 컷의 부분을 읽는다
    assert [scenario.section_number(parsed, n) for n in (1, 2, 5)] == [1, 2, 2]


def test_a_scene_scenario_put_in_the_app_comes_before_the_folder(service, tmp_path):
    assert service.scene_scenario("S12")["source"] is None
    service.update_settings({"scenario_dir": str(scenario_folder(tmp_path))})
    info = service.scene_scenario("S12")
    assert (info["source"], info["file"], info["cuts"]) == ("folder", "S012_분장실_N.txt", [1, 2])

    mine = S12.replace("오래 본다", "웃어 본다")
    info = service.set_scene_scenario("S12", mine)
    assert info["source"] == "scene"
    assert "웃어 본다" in service.scene_scenario("S12", with_text=True)["text"]
    assert service.clear_scene_scenario("S12")["source"] == "folder"


async def test_the_request_carries_the_scene_then_only_the_cut(make_service, tmp_path):
    """새 대화는 씬 전체 원문을 읽히고(예전 작업 방식의 "시나리오 읽어봐"), 이어 가는 대화에는 그 컷 부분만 다시 붙인다.
    시나리오가 있으면 master-keyframe 샷 관찰 요약은 빼고, 대사는 원문 그대로 쓰게 한다."""
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    service.update_settings({"scenario_dir": str(scenario_folder(tmp_path))})
    await service.fetch_materials("S12", 1)
    await service.fetch_materials("S12", 2)

    brief = service.brief("S12", 1)["request"]
    assert "## 씬 시나리오 (원문 전체 · S012_분장실_N.txt)" in brief and "이번 생성은 [CUT #1] 매니저가 들어온다 부분이다" in brief
    assert "소라야, 준비됐어?" in brief and "거울 속 자신" in brief
    assert "대사·내레이션은 원문 그대로 쓴다." in brief
    assert "이 컷의 내용:" not in brief, "시나리오가 있으면 샷 관찰 요약은 넣지 않는다"
    assert service.cut("S12", 1)["scenario"]["sections"][0]["number"] == 1

    for cut, instruction in ((1, ""), (2, ""), (1, "한숨을 넣어 줘")):
        await service.start_draft("S12", cut, instruction=instruction)
        await service.wait_idle()
    first, other_cut, revision = (c["prompt"] for c in cli.calls)
    assert "## 씬 시나리오 (원문 전체" in first
    # 대화는 컷마다 따로라, 다른 컷의 첫 초안도 씬 전체를 읽는다.
    assert "## 씬 시나리오 (원문 전체" in other_cut and not other_cut.startswith(prompts.RESUME_HEAD)
    assert revision.startswith(prompts.RESUME_HEAD) and "## 이번 컷 시나리오 (원문 · [CUT #1] 매니저가 들어온다)" in revision
    assert "소라야, 준비됐어?" in revision and "거울 속 자신" not in revision


def test_scenario_endpoints(service, tmp_path):
    from fastapi.testclient import TestClient

    from shadow_helper.api import create_app

    with TestClient(create_app(service)) as client:
        assert client.get("/api/scenes/S12/scenario").json()["source"] is None
        saved = client.put("/api/scenes/S12/scenario", json={"text": S12}).json()
        assert saved["source"] == "scene" and saved["cuts"] == [1, 2]
        assert client.get("/api/scenes/S12/scenario?text=true").json()["text"].startswith("S# 12")
        assert client.get("/api/scenes/S12/cuts").json()["scenario"]["source"] == "scene"
        assert client.put("/api/scenes/S12/scenario", json={"text": "   "}).status_code == 400
        assert client.delete("/api/scenes/S12/scenario").json()["source"] is None
