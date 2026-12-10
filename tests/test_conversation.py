"""컷 대화: 컷의 첫 초안에서 스킬과 자료를 읽히고, 같은 컷의 다음 초안부터는 같은 CLI 대화를 이어 간다.

매번 새로 실행하면 스킬 문서와 앵커를 다시 여는 왕복 때문에 느리다(2026-11-24 측정: 이어 가면 Claude Code 204→136초,
Codex 114→78초). 처음에는 씬마다 대화 하나였지만, 컷 3~5개가 쌓여 33만~45만 토큰까지 커지고 다른 컷의 자료가 섞여서
컷 단위로 나눴다(2026-11-26).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes_helpers import RecordingCli

from shadow_helper import clis, prompts
from shadow_helper.service import ServiceError


async def draft(service, cut: int, **options) -> dict:
    await service.start_draft("S12", cut, **options)
    await service.wait_idle()
    return service.cut("S12", cut)


async def test_each_cut_keeps_its_own_conversation(make_service):
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    await service.fetch_materials("S12", 2)
    assert service.cut("S12", 1)["conversation"] == {"cli": "claude", "resumable": True, "active": False}

    first = await draft(service, 1)
    assert first["drafts"][-1]["conversation"] == "new"
    assert cli.calls[0]["session"] is None and "SKILL.md를 처음부터 끝까지 읽고" in cli.calls[0]["prompt"]
    cut_dir = service.store.cut_dir("S12", 1)
    assert cli.calls[0]["read_dirs"] == [cut_dir], "읽기 권한은 이 컷 폴더만"
    assert (cut_dir / "conversation.json").is_file()
    shown = [Path(p) for p in cli.calls[0]["images"]]
    assert shown and all(p.is_file() and p.suffix == ".png" for p in shown) and len(shown) == len(first["refs"]) + 1
    assert shown[-1] == cut_dir / "context" / "next_C02A_anchor.png", "다음 샷(C02 A) 앵커도 참고 그림으로 붙인다"

    # 다른 컷은 C01의 대화를 이어 가지 않고 자기 대화를 연다.
    second = await draft(service, 2)
    assert cli.calls[1]["session"] is None and second["drafts"][-1]["conversation"] == "new"
    assert cli.calls[1]["read_dirs"] == [service.store.cut_dir("S12", 2)]

    # C02를 거쳐 C01로 돌아와 고치면 C01의 대화를 이어 간다. 이미 본 이미지는 다시 붙이거나 열게 하지 않는다.
    again = await draft(service, 1, instruction="한숨을 넣어 줘")
    call = cli.calls[2]
    assert call["session"] == "session-1" and again["drafts"][-1]["conversation"] == "continue"
    assert call["prompt"].startswith(prompts.RESUME_HEAD) and "SKILL.md를 처음부터" not in call["prompt"]
    assert "S12 C01" in call["prompt"] and "## 수정 작업" in call["prompt"]
    assert call["images"] == [] and "이미지는 모두 이 대화에서 앞서 본 그대로" in call["prompt"]
    assert prompts.OPEN_IMAGES not in call["prompt"]
    assert again["conversation"] == {**again["conversation"], "active": True, "drafts": 2, "next_new_reason": None}
    assert "cuts" not in again["conversation"]

    # 이미지가 바뀌면(다시 받음, 전처리 결과) 그 이미지만 다시 붙이고 열게 한다.
    ref = again["refs"][0]
    changed = cut_dir / ref["file"]
    changed.write_bytes(changed.read_bytes() + b"x")
    await draft(service, 1, instruction="한 번 더")
    call = cli.calls[3]
    assert call["session"] == "session-1" and [Path(p) for p in call["images"]] == [changed]
    assert f"새로 들어왔거나 바뀐 이미지 {ref['tag']}만 열어" in call["prompt"]


async def test_the_worker_can_start_a_new_conversation(make_service):
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    await draft(service, 1)
    detail = await draft(service, 1, new_conversation=True)
    assert cli.calls[1]["session"] is None and detail["drafts"][-1]["conversation"] == "new"
    assert detail["conversation"]["drafts"] == 1
    assert len(cli.calls[1]["images"]) == len(detail["refs"]), "새 대화에는 이미지를 모두 다시 붙인다"

    assert service.reset_conversation("S12", 1)["active"] is False
    await draft(service, 1)
    assert cli.calls[2]["session"] is None, "대화를 잊으면 다음 초안은 새로 시작한다"


async def test_a_conversation_that_cannot_continue_starts_again(make_service):
    """대화 기록이 지워졌거나 로그인이 바뀌어 이어 가지 못하면 새 대화로 다시 한다."""
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    await draft(service, 1)
    cli.fail_resume = True
    detail = await draft(service, 1)
    assert [c["session"] for c in cli.calls] == [None, "session-1", None]
    latest = detail["drafts"][-1]
    assert latest["conversation"] == "new" and "이어 가지 못해" in latest["conversation_note"]


async def test_a_long_conversation_or_another_model_starts_fresh(make_service):
    """대화가 모델 한도의 절반에 닿으면(CLI가 앞부분을 요약해 세부를 잃기 전에) 새로 시작한다. 한도를 모르면 14만으로 본다."""
    cli = RecordingCli(added=100_000, window=1_000_000)
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    for _ in range(4):
        detail = await draft(service, 1)
    assert detail["conversation"]["active"] is True, "40만: Opus 5.5(100만)의 절반 아래"
    detail = await draft(service, 1)  # 50만
    assert detail["conversation"]["next_new_reason"] == "대화가 길어짐" and detail["conversation"]["active"] is False
    detail = await draft(service, 1)
    assert cli.calls[-1]["session"] is None and detail["drafts"][-1]["conversation_note"] == "대화가 길어짐: 새 대화로 시작했습니다."

    service.update_settings({"models": {"claude": "claude-sonnet-5-5"}})
    detail = await draft(service, 1)
    assert cli.calls[-1]["session"] is None and detail["drafts"][-1]["conversation_note"].startswith("모델 설정이 바뀜")


async def test_a_draft_can_use_its_own_model_and_effort(make_service):
    """컷 화면에서 고른 모델·effort는 그 초안에만 쓰고 환경설정은 그대로 둔다. 다른 모델이면 컷 대화를 새로 연다."""
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    await draft(service, 1)
    assert service.cut("S12", 1)["conversation"]["model"] == ""

    detail = await draft(service, 1, model="opus", effort="max")
    assert cli.calls[-1]["model"] == "opus" and cli.calls[-1]["effort"] == "max"
    assert cli.calls[-1]["session"] is None and detail["drafts"][-1]["conversation_note"].startswith("모델 설정이 바뀜")
    assert (detail["drafts"][-1]["model"], detail["drafts"][-1]["effort"]) == ("opus", "max")
    assert service.settings.model("claude") == "" and service.settings.effort("claude") == "high", "환경설정은 그대로"

    await draft(service, 1, model="", effort="")
    assert cli.calls[-1]["model"] == "" and cli.calls[-1]["effort"] == "", "빈 값은 CLI 기본값"

    with pytest.raises(ServiceError):
        await service.start_draft("S12", 1, effort="xhigh")  # Claude Code는 xhigh를 받지 않는다
    service.update_settings({"cli": "codex"})
    await draft(service, 1, effort="xhigh")
    assert cli.calls[-1]["cli"] == "codex" and cli.calls[-1]["effort"] == "xhigh"


async def test_gemini_always_runs_fresh(make_service):
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    service.update_settings({"cli": "gemini"})
    await service.fetch_materials("S12", 1)
    await draft(service, 1)
    detail = await draft(service, 1)
    assert [c["session"] for c in cli.calls] == [None, None] and detail["drafts"][-1]["conversation"] == "single"
    assert detail["conversation"] == {"cli": "gemini", "resumable": False, "active": False}


def test_cli_commands_for_continuing():
    images = [Path("a.png"), Path("b.png")]
    claude = clis.build_command("claude", path="claude", session="abc", read_dirs=[Path("rec")])
    assert claude[claude.index("--resume") + 1] == "abc"
    fresh = clis.build_command("codex", path="codex", model="gpt-6.1-terra", read_dirs=[Path("rec")], out_file=Path("o.txt"), images=images)
    assert fresh[:4] == ["codex", "exec", "--sandbox", "read-only"] and "--ephemeral" not in fresh and "--json" in fresh
    start = fresh.index("-i")
    assert fresh[start : start + 4] == ["-i", "a.png", "-i", "b.png"], "exec resume의 -i는 값을 하나만 받으므로 이미지마다 -i를 쓴다"
    resumed = clis.build_command("codex", path="codex", session="th-1", read_dirs=[Path("rec")], out_file=Path("o.txt"), images=images)
    assert resumed[:3] == ["codex", "exec", "resume"] and resumed[-2:] == ["th-1", "-"]
    assert resumed.count("-i") == 2
    assert "--add-dir" not in resumed and "--sandbox" not in resumed, "exec resume은 처음 대화의 권한을 그대로 쓴다"
    # 대화 크기는 마지막 API 호출 기준(합계를 쓰면 생각까지 겹쳐 센다). 한도는 modelUsage의 contextWindow.
    result = {
        "session_id": "s-1",
        "usage": {"input_tokens": 9, "cache_creation_input_tokens": 90000, "output_tokens": 30000, "iterations": [
            {"input_tokens": 4, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 50000, "output_tokens": 1000},
            {"input_tokens": 5, "cache_read_input_tokens": 71000, "cache_creation_input_tokens": 40000, "output_tokens": 5000},
        ]},
        "modelUsage": {"claude-opus-5-5": {"contextWindow": 1000000}},
    }
    import json

    assert clis._session_info("claude", json.dumps(result)) == ("s-1", 116005, 1_000_000)
    assert clis._session_info("codex", '{"type":"thread.started","thread_id":"th-9"}') == ("th-9", 0, 0)


def test_codex_conversation_size_comes_from_its_session_log(tmp_path, monkeypatch):
    """Codex는 실행 결과에 대화 한도를 주지 않는다. 대화 기록 파일의 마지막 token_count에서 크기와 한도를 읽는다."""
    import json

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    folder = tmp_path / "sessions" / "2026" / "11" / "24"
    folder.mkdir(parents=True)
    events = [
        {"type": "session_meta", "payload": {"session_id": "th-1"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 81816}, "model_context_window": 475000}}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 101925, "output_tokens": 2706, "total_tokens": 104631}, "model_context_window": 475000}}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
    ]
    (folder / "rollout-2026-11-24T11-49-49-th-1.jsonl").write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    assert clis._codex_context("th-1") == (104631, 475000)
    assert clis._codex_context("th-2") == (0, 0)


async def test_drafts_running_outside_the_conversation_do_not_block_it(make_service):
    """여러 초안을 한꺼번에 돌린 뒤의 수정 요청이 대화를 못 쓰던 문제(S74 C01 v2): 대화 밖에서 도는 초안이나
    다른 컷의 대화를 쓰는 초안은 막지 않는다."""
    cli = RecordingCli()
    service = make_service(cli_runner=cli)
    await service.fetch_materials("S12", 1)
    await draft(service, 1)
    service._activities["other"] = {"id": "other", "kind": "draft", "scene": "S12", "cut": "C01", "status": "running", "conversation": "single", "cli": "claude", "started_at": "2026-11-26T00:00:00"}
    detail = await draft(service, 1, instruction="한숨을 넣어 줘")
    assert detail["drafts"][-1]["conversation"] == "continue"
    service._activities["other"].update(cut="C02", conversation="continue")
    detail = await draft(service, 1, instruction="한 번 더")
    assert detail["drafts"][-1]["conversation"] == "continue", "다른 컷의 대화는 이 컷의 대화와 따로다"
    service._activities["other"]["cut"] = "C01"
    detail = await draft(service, 1, instruction="또 한 번")
    assert detail["drafts"][-1]["conversation"] == "single", "같은 컷의 대화를 쓰는 초안이 돌고 있으면 끼어들지 않는다"
