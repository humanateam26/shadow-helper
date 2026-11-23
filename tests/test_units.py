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


def test_characters_follow_cut_ranges():
    payload = {
        "current": {
            "snapshot": {
                "bindings": [
                    {"character_id": "A", "status": "RESOLVED", "relative_path": "a.png"},
                    {"character_id": "B", "status": "MISSING", "relative_path": None},
                ],
                "cut_ranges": [
                    {"character_id": "A", "relative_path": "a.png", "start_cut": 2, "end_cut": 4},
                    {"character_id": "C", "relative_path": "c.png", "start_cut": 5},
                ],
            }
        }
    }
    assert [c["character_id"] for c in mk.characters_for_cut(payload, 3)] == ["A"]
    assert [c["character_id"] for c in mk.characters_for_cut(payload, 7)] == ["C"]
    assert mk.characters_for_cut(payload, 1) == []
    payload["current"]["snapshot"]["cut_ranges"] = []
    assert mk.characters_for_cut(payload, 1) == [{"character_id": "A", "relative_path": "a.png", "in_range": None}]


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
