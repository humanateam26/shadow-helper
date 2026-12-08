from __future__ import annotations

from pathlib import Path

import pytest

from shadow_helper import clis, d3d, mk, morphic, pricing, prompts
from shadow_helper.settings import Settings, SettingsError
from shadow_helper.store import Store, cut_label


def test_pricing_matches_morphic_rates():
    assert pricing.estimate("720p", 5)["total"] == 175
    assert pricing.estimate("720p", 8, [8])["total"] == 280 + 168
    assert pricing.estimate("480p", 8, [8])["total"] == 128 + 80
    # 레퍼런스 영상은 최소 4초를 과금한다.
    assert pricing.estimate("1080p", 4, [1.2])["reference_video"] == 51 * 4
    assert pricing.estimate("720p", 6, [3.43])["reference_video"] == 21 * 4
    with pytest.raises(ValueError):
        pricing.estimate("720p", 3)
    with pytest.raises(ValueError):
        pricing.estimate("4k", 5)


def test_parse_output_reads_the_skill_format():
    text = """### 설정
- 방식: 참조 첨부 · 길이: 8s

### Full Prompt (EN)
```text
@image1 is the first frame.
Second line.
```

### 요약 프롬프트 (KO)
```text
요약입니다.
```
"""
    parsed = prompts.parse_output(text)
    assert parsed["prompt_en"] == "@image1 is the first frame.\nSecond line."
    assert parsed["prompt_ko"] == "요약입니다."
    assert "참조 첨부" in parsed["note"]


def test_parse_output_falls_back_when_the_format_is_ignored():
    assert prompts.parse_output("just a prompt")["prompt_en"] == "just a prompt"
    two = prompts.parse_output("intro\n```\nEN\n```\n```\nKO\n```")
    assert (two["prompt_en"], two["prompt_ko"]) == ("EN", "KO")


def test_diff_is_sentence_level():
    changes = prompts.diff("A stays. B goes. C stays.", "A stays. B2 comes. C stays.")
    assert changes == [{"op": "-", "text": "B goes."}, {"op": "+", "text": "B2 comes."}]
    assert prompts.diff("same", "same") == []


def test_morphic_tags_follow_the_generation_tool_spelling():
    assert morphic.to_morphic_tags("Use @image1 and @video1, not @imagination.") == "Use @Image1 and @Video1, not @imagination."


def test_store_refuses_paths_outside_the_cut_folder(tmp_path):
    store = Store(lambda: tmp_path)
    assert store.resolve("S17", 3, "takes/T1.mp4").name == "T1.mp4"
    with pytest.raises(ValueError):
        store.resolve("S17", 3, "../../secret.txt")
    with pytest.raises(ValueError):
        store.cut_dir("..", 3)
    assert cut_label("c3") == cut_label(3) == "C03"


def test_anchor_choice_prefers_the_approved_image():
    assert mk.pick_anchor({"workflow_status": "APPROVED", "current_qc_artifact_id": 9, "current_retouch_artifact_id": 5}) == (9, "qc")
    # 승인 전이면 QC 파일이 있어도 리터치본을 쓴다.
    assert mk.pick_anchor({"workflow_status": "READY_FOR_QC", "current_qc_artifact_id": 9, "current_retouch_artifact_id": 5}) == (5, "retouch")
    assert mk.pick_anchor({"current_2d_artifact_id": 2}) == (2, "draft")
    assert mk.pick_anchor({}) == (None, "")


def test_cut_ranges_swap_a_characters_sheet_and_keep_the_others():
    """master-keyframe의 컷 범위는 그 범위에서 시트를 바꾸는 규칙이다. 범위 밖의 캐릭터가 빠지지 않는다."""
    payload = {
        "current": {
            "snapshot": {
                "bindings": [
                    {"character_id": "MINA", "status": "RESOLVED", "relative_path": "mina.png"},
                    {"character_id": "SORA", "status": "RESOLVED", "relative_path": "sora.png"},
                    {"character_id": "GONE", "status": "MISSING", "relative_path": None},
                ],
                "cut_ranges": [{"character_id": "MINA", "relative_path": "mina_stage.png", "start_cut": 2, "end_cut": 4}],
            }
        }
    }
    sheets = lambda cut: [(c["character_id"], c["relative_path"], c["in_range"], c["shots"]) for c in mk.characters_for_cut(payload, cut)]  # noqa: E731
    assert sheets(1) == [("MINA", "mina.png", None, None), ("SORA", "sora.png", None, None)]
    assert sheets(3) == [("MINA", "mina_stage.png", True, None), ("SORA", "sora.png", None, None)]
    assert sheets(5)[0] == ("MINA", "mina.png", None, None)
    del payload["current"]["snapshot"]["cut_ranges"]  # 범위를 등록하지 않은 씬에는 키가 없다
    assert sheets(3)[0] == ("MINA", "mina.png", None, None)


def test_a_cut_range_can_start_in_the_middle_of_a_cut():
    """경계가 샷까지 내려가면(S58: 5컷 B ~ 11컷 A) 한 컷에 두 시트가 생기고, 어느 샷용인지 적는다.

    수동 샷의 경계 값은 label이 아니라 variation id다.
    """
    cards = [
        {"cut_number": 5, "label": "A", "id": "S58-C05-A", "display_code": "S58-C05-A", "origin": "CONTI", "bound": "A"},
        {"cut_number": 5, "label": "B", "id": "S58-C05-B", "display_code": "S58-C05-B", "origin": "CONTI", "bound": "B"},
        {"cut_number": 5, "label": None, "id": "S58-C05-M1", "display_code": "S58-C05-EX-1", "origin": "MANUAL", "bound": "S58-C05-M1"},
        {"cut_number": 11, "label": "A", "id": "S58-C11-A", "display_code": "S58-C11-A", "origin": "CONTI", "bound": "A"},
        {"cut_number": 11, "label": "B", "id": "S58-C11-B", "display_code": "S58-C11-B", "origin": "CONTI", "bound": "B"},
    ]
    payload = {
        "variations": cards,
        "current": {
            "snapshot": {
                "bindings": [{"character_id": "JIHO", "status": "RESOLVED", "relative_path": "jiho.png"}],
                "cut_ranges": [
                    {"character_id": "JIHO", "relative_path": "sunglass.png", "start_cut": 5, "start_variation": "B", "end_cut": 11, "end_variation": "A"}
                ],
            }
        },
    }
    sheets = lambda cut: [(c["relative_path"], c["shots"]) for c in mk.characters_for_cut(payload, cut)]  # noqa: E731
    assert sheets(5) == [("jiho.png", ["A"]), ("sunglass.png", ["B", "EX-1"])]
    assert sheets(8) == [("sunglass.png", None)]
    assert sheets(11) == [("sunglass.png", ["A"]), ("jiho.png", ["B"])]
    payload["current"]["snapshot"]["cut_ranges"][0].update(start_variation="S58-C05-M1")
    assert sheets(5) == [("jiho.png", ["A", "B"]), ("sunglass.png", ["EX-1"])]


def test_manual_shots_are_named_like_master_keyframe_shows_them():
    assert mk.shot_label({"id": "S02-C02-A", "label": "A", "display_code": "S02-C02-A"}) == "A"
    assert mk.shot_label({"id": "S02-C02-MD89842", "label": None, "display_code": "S02-C02-EX-1"}) == "EX-1"
    assert mk.shot_label({"id": "S02-C02-MD89842", "label": None, "display_code": None}) == "S02-C02-MD89842"
    assert mk.id_tail({"id": "S02-C02-MD89842"}) == "MD89842"


def test_d3d_job_bodies():
    assert d3d.job_body("upscale", "m1", {"scale": 4, "bogus": 1}) == (
        "/api/upscale-jobs",
        {"media_id": "m1", "scale": 4, "mode": "anime", "backend": "ai", "denoise": "none", "image_format": "png"},
    )
    path, body = d3d.job_body("denoise", "m1", None, {"cleanup": {"defaults": {"denoise": 0.2, "steps": 24}}})
    assert path == "/api/cleanup-jobs" and body["denoise"] == 0.2 and body["steps"] == 24 and body["count"] == 1
    assert d3d.job_body("blockout", "m1", None)[1]["bg"] == "auto"
    outputs = [{"name": "x_depth.mp4"}, {"name": "x_depth+clay.mp4"}]
    assert d3d.pick_output("blockout", outputs)["name"] == "x_depth+clay.mp4"


def test_cli_commands_pass_only_flags_and_paths():
    claude = clis.build_command("claude", path="claude", model="opus", effort="high", read_dirs=[Path("C:/work/S17/C03")])
    assert claude[:4] == ["claude", "-p", "--output-format", "json"]
    assert claude[claude.index("--model") + 1] == "opus" and claude[claude.index("--effort") + 1] == "high"
    assert claude[claude.index("--allowedTools") + 1] == "Read,Glob,Grep"
    codex = clis.build_command("codex", path="codex", effort="high", out_file=Path("out.txt"))
    assert codex[:4] == ["codex", "exec", "--sandbox", "read-only"] and "model_reasoning_effort=high" in codex and codex[-1] == "-"
    assert "-m" not in codex, "모델을 비워 두면 CLI 기본값을 쓴다"
    gemini = clis.build_command("gemini", path="gemini", model="x", effort="high")
    assert "--effort" not in gemini and gemini[gemini.index("--approval-mode") + 1] == "plan"


def test_model_options_read_codex_cache_and_list_the_others(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert clis.model_options("codex") == [], "Codex 목록 파일이 없으면 직접 입력만"
    (tmp_path / "models_cache.json").write_text(
        '{"models": [{"slug": "gpt-a", "display_name": "GPT A", "visibility": "list"},'
        ' {"slug": "hidden", "visibility": "hide"}, {"display_name": "no slug", "visibility": "list"}]}',
        encoding="utf-8",
    )
    assert clis.model_options("codex") == [{"value": "gpt-a", "label": "GPT A"}]
    (tmp_path / "models_cache.json").write_text("not json", encoding="utf-8")
    assert clis.model_options("codex") == []
    assert "opus" in [m["value"] for m in clis.model_options("claude")]
    assert "flash" in [m["value"] for m in clis.model_options("gemini")]


def test_settings_validation(tmp_path):
    settings = Settings(tmp_path / "s.json")
    with pytest.raises(SettingsError):
        settings.update({"cli": "other"})
    with pytest.raises(SettingsError):
        settings.update({"efforts": {"codex": "max"}})
    with pytest.raises(SettingsError):
        settings.update({"nope": 1})
    settings.update({"cli": "codex", "efforts": {"codex": "low"}, "mk_url": "http://host:8000/"})
    reloaded = Settings(tmp_path / "s.json")
    assert reloaded.get("cli") == "codex" and reloaded.effort() == "low" and reloaded.get("mk_url") == "http://host:8000"


def test_cli_does_not_inherit_the_agent_session_it_was_started_from():
    plain = {"PATH": "x", "ANTHROPIC_BASE_URL": "http://proxy", "ANTHROPIC_API_KEY": "k"}
    assert clis.cli_env(plain) == plain, "세션 밖에서는 작업자가 설정한 값을 그대로 둔다"
    inside = {**plain, "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_AGENT_SDK_VERSION": "v"}
    assert clis.cli_env(inside) == {"PATH": "x", "ANTHROPIC_API_KEY": "k"}


async def test_master_keyframe_reached_through_its_screen_port():
    """사내 서버는 화면 주소(5173)로 알려져 있다. 그 포트는 /api만 백엔드로 넘기고 나머지는 화면 HTML을 준다."""
    import httpx

    def frontend(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/"):
            return httpx.Response(200, json=[{"code": "S17"}])
        return httpx.Response(200, text="<!doctype html><div id=root></div>", headers={"content-type": "text/html"})

    client = mk.MkClient("http://server:5173", transport=httpx.MockTransport(frontend))
    assert (await client.health())["status"] == "ok"
    assert await client.scenes() == [{"code": "S17"}]
    await client.aclose()

    def not_mk(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>다른 서비스</html>", headers={"content-type": "text/html"})

    wrong = mk.MkClient("http://server:9999", transport=httpx.MockTransport(not_mk))
    with pytest.raises(mk.MkError, match="주소와 포트"):
        await wrong.health()
    await wrong.aclose()


async def test_shot_observation_lists_the_characters_on_screen():
    """확정된 샷 관찰의 bindings가 화면 속 인물을 캐릭터에 잇는다. 알아볼 수 없는 인물(NOT_OBSERVABLE)은 캐릭터가 아니다."""
    import httpx

    body = {"current_confirmed": {"status": "CONFIRMED", "observation": {"bindings": {"P1": "RIDER", "P2": "NOT_OBSERVABLE", "P3": "JEONGMIN", "P4": "RIDER"}}}}
    client = mk.MkClient("http://mk.test", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))
    assert (await client.shot_observation("S02-C02-B"))["characters"] == ["RIDER", "JEONGMIN"]
    await client.aclose()


def test_empty_work_dir_setting_means_the_default_folder(tmp_path, monkeypatch):
    """작업 폴더를 비워 두면(기본) 썸네일·내보내기도 기본 작업 폴더에 쌓인다. 앱을 켠 폴더(레포 등)에 쌓이면 안 된다."""
    from shadow_helper import paths
    from shadow_helper.service import Service

    monkeypatch.setenv("SHADOW_HELPER_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(paths, "default_work_dir", lambda: tmp_path / "default-work")
    service = Service(Settings(tmp_path / "home" / "settings.json"))
    assert service.export_dir("S12") == tmp_path / "default-work" / "exports" / "S12"


def test_morphic_login_works_without_entering_a_client_url(tmp_path):
    from shadow_helper.settings import MORPHIC_CLIENT_ID_URL_DEFAULT, Settings

    settings = Settings(tmp_path / "settings.json")
    assert settings.morphic_client_id_url() == MORPHIC_CLIENT_ID_URL_DEFAULT
    assert settings.all()["morphic_client_id_url_default"] == MORPHIC_CLIENT_ID_URL_DEFAULT
    settings.update({"morphic_client_id_url": "https://example.com/client.json/"})
    assert settings.morphic_client_id_url() == "https://example.com/client.json"
    settings.update({"morphic_client_id_url": ""})
    assert settings.morphic_client_id_url() == MORPHIC_CLIENT_ID_URL_DEFAULT


def make_team(root: Path, **values: str) -> Path:
    import json

    root.mkdir(parents=True, exist_ok=True)
    (root / "team.json").write_text(json.dumps({"_설명": "팀 설정", **values}, ensure_ascii=False), encoding="utf-8")
    return root


def test_a_new_pc_takes_server_addresses_from_the_team_folder(tmp_path, monkeypatch):
    """공개 레포에는 사내 서버 주소가 없다. 처음 켠 PC는 팀 폴더의 team.json을 기본값으로 쓰고, 저장한 값이 있으면 그것을 쓴다."""
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(make_team(tmp_path / "team", mk_url="http://mk.team:5173", d3d_url="http://d3d.team:8003", scenario_dir=r"X:\scenes")))
    fresh = Settings(tmp_path / "new.json")
    assert (fresh.get("mk_url"), fresh.get("d3d_url"), fresh.get("scenario_dir")) == ("http://mk.team:5173", "http://d3d.team:8003", r"X:\scenes")
    (tmp_path / "old.json").write_text('{"mk_url": "http://other:5173", "scenario_dir": ""}', encoding="utf-8")
    old = Settings(tmp_path / "old.json")
    assert old.get("mk_url") == "http://other:5173" and old.get("scenario_dir") == "", "저장한 값(지운 값 포함)이 우선"
    assert old.get("d3d_url") == "http://d3d.team:8003", "저장하지 않은 항목만 팀 값을 받는다"


def test_team_values_are_not_saved_so_a_server_move_reaches_every_pc(tmp_path, monkeypatch):
    team_root = make_team(tmp_path / "team", mk_url="http://mk.team:5173", d3d_url="http://d3d.team:8003")
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(team_root))
    settings = Settings(tmp_path / "s.json")
    settings.update({"cli": "codex"})
    assert "mk_url" not in (tmp_path / "s.json").read_text(encoding="utf-8"), "팀 값은 이 PC 설정에 굳히지 않는다"
    make_team(team_root, mk_url="http://mk.moved:5173", d3d_url="http://d3d.team:8003")
    assert Settings(tmp_path / "s.json").get("mk_url") == "http://mk.moved:5173"


def test_team_values_survive_a_day_without_the_team_drive(tmp_path, monkeypatch):
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(make_team(tmp_path / "team", mk_url="http://mk.team:5173")))
    Settings(tmp_path / "s.json")  # 한 번 읽으면 사본이 남는다
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "unplugged"))
    assert Settings(tmp_path / "s.json").get("mk_url") == "http://mk.team:5173"


def test_skills_come_from_the_team_folder_and_follow_its_changes(tmp_path, monkeypatch):
    from shadow_helper import paths, team

    monkeypatch.delenv("SHADOW_HELPER_SKILLS")
    source = tmp_path / "team" / "skills"
    (source / "seedance25-i2v" / "references").mkdir(parents=True)
    (source / "seedance25-i2v" / "SKILL.md").write_text("description: 팀 스킬 v1\n", encoding="utf-8")
    (source / "seedance25-i2v" / "references" / "old.md").write_text("old", encoding="utf-8")
    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "team"))

    assert team.sync_skills() == "team"
    local = paths.skills_dir() / "seedance25-i2v"
    assert local.parent == team.skills_cache() and (local / "references" / "old.md").is_file()
    assert sorted(team.last_sync["updated"]) == ["seedance25-i2v/SKILL.md", "seedance25-i2v/references/old.md"], "처음에는 전부 받는다"

    stamp = (local / "SKILL.md").stat().st_mtime_ns
    assert team.sync_skills() == "team" and team.last_sync["updated"] == [] and team.last_sync["removed"] == []
    assert (local / "SKILL.md").stat().st_mtime_ns == stamp, "바뀐 게 없으면 사본을 다시 쓰지 않는다"

    # 크기가 같아도 내용이 바뀌면 받는다(해시 비교). 사본을 손으로 고친 것도 팀 원본으로 되돌린다.
    (source / "seedance25-i2v" / "SKILL.md").write_text("description: 팀 스킬 v2\n", encoding="utf-8")
    (source / "seedance25-i2v" / "references" / "old.md").unlink()
    (source / "seedance25-i2v" / "new.md").write_text("new", encoding="utf-8")
    assert team.sync_skills() == "team"
    assert sorted(team.last_sync["updated"]) == ["seedance25-i2v/SKILL.md", "seedance25-i2v/new.md"]
    assert team.last_sync["removed"] == ["seedance25-i2v/references/old.md"]
    assert "v2" in (local / "SKILL.md").read_text(encoding="utf-8") and not (local / "references").exists(), "팀 폴더에서 지운 것은 사본에서도 지운다"
    assert not list(team.skills_cache().rglob("*.partial"))

    monkeypatch.setenv("SHADOW_HELPER_TEAM_DIR", str(tmp_path / "unplugged"))
    assert team.sync_skills() == "cache" and (local / "SKILL.md").is_file(), "팀 폴더가 끊기면 마지막 사본을 쓴다"
