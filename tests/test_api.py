"""로컬 서버: 이 PC에서 온 요청만 받는지, 화면과 에이전트 어댑터가 쓰는 경로가 살아 있는지."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from shadow_helper import mcp_server
from shadow_helper.api import create_app


@pytest.fixture
def client(service):
    with TestClient(create_app(service)) as test_client:
        yield test_client


def test_only_this_pc_can_call(client):
    assert client.get("/api/header").status_code == 200
    # 같은 망의 다른 PC나 DNS 리바인딩으로 들어온 요청은 Host가 다르다.
    assert client.get("/api/header", headers={"host": "192.168.0.7:8765"}).status_code == 403
    assert client.get("/api/header", headers={"host": "evil.example"}).status_code == 403


def test_other_sites_cannot_spend_credits_through_the_browser(client):
    blocked = client.post("/api/cuts/S17/3/generate", json={"confirmed_credits": 1}, headers={"origin": "https://evil.example"})
    assert blocked.status_code == 403
    same = client.post("/api/cuts/S17/3/generate", json={"confirmed_credits": 1}, headers={"origin": "http://testserver"})
    assert same.status_code == 409 and "Morphic 프로젝트" in same.json()["detail"]


def test_credit_requests_refuse_unknown_fields(client):
    # draft_mode를 draft로 잘못 보내면 일반 480p로 조용히 만들어졌다(S87). 이제는 거절된다.
    wrong = client.post("/api/cuts/S17/3/generate", json={"confirmed_credits": 1, "draft": True})
    assert wrong.status_code == 422 and "draft" in json.dumps(wrong.json()["detail"])
    assert client.post("/api/cuts/S17/3/generate", json={"confirmed_credits": 1, "draft_mode": True}).status_code == 409
    assert client.post("/api/cuts/S17/3/takes/T1/finalize", json={"confirmed_credits": 1, "draft": True}).status_code == 422


def test_screen_and_files(client):
    page = client.get("/")
    assert page.status_code == 200 and "SHADOW Helper" in page.text
    assert client.get("/static/app.js").status_code == 200
    cut = client.post("/api/cuts/S17/3/materials").json()
    anchor = next(i for i in cut["inputs"] if i["kind"] == "anchor")
    assert client.get(anchor["url"]).headers["content-type"] == "image/png"
    assert client.get("/files/S17/3/..%2F..%2Fsettings.json").status_code in (400, 404)


def test_uploading_a_worker_file(client):
    wrong = client.post("/api/cuts/S17/4/files", data={"kind": "previz"}, files={"file": ("shot.png", b"x", "image/png")})
    assert wrong.status_code == 400 and "영상 파일" in wrong.json()["detail"]
    from shadow_helper import fakes

    added = client.post("/api/cuts/S17/4/files", data={"kind": "previz", "shot": "A"}, files={"file": ("previz.mp4", fakes.clip(), "video/mp4")})
    item = added.json()["inputs"][0]
    assert item["kind"] == "previz" and item["shot"] == "A" and item["meta"]["duration"] == 4.0


def test_brief_gives_an_agent_what_the_cli_gets(client):
    client.post("/api/cuts/S17/1/materials")
    brief = client.get("/api/cuts/S17/1/brief").json()
    assert brief["skill"] == "seedance25-i2v" and brief["skill_file"].endswith("SKILL.md")
    assert "@image3 = 앵커샷 A" in brief["request"]
    assert len(brief["reference_files"]) >= 1


def test_agent_view_is_compact(client):
    cut = client.post("/api/cuts/S17/3/materials").json()
    view = mcp_server._cut_view(cut)
    # 블록아웃이 아직 없으므로 i2v 순서: 캐릭터 시트 → 앵커샷
    assert view["reference_order"] == ["@image1=캐릭터 시트 미나", "@image2=캐릭터 시트 지호", "@image3=앵커샷 A (QC 승인본)"]
    assert view["inputs"][0]["file"] == "inputs/anchor_in1.png"
    assert "conti" not in view and len(json.dumps(view, ensure_ascii=False)) < 1600
    assert "conti" in mcp_server._cut_view(cut, prompts=True)



def test_wait_keeps_going_until_the_work_is_done(client):
    """생성처럼 몇 분 걸리는 일: 돌고 있는 동안은 짧게 '다시 부르라'고만 하고, 끝나면 컷 상태 전체를 준다."""
    cut = client.post("/api/cuts/S17/3/materials").json()
    running = {**cut, "activities": [{"title": "T1 생성", "status": "running", "stage": "Morphic 생성 중", "progress": None, "started_at": "2026-12-08T10:00:00+09:00"}]}
    still = mcp_server._wait_result(running, 50)
    assert still["done"] is False and still["running"][0]["title"] == "T1 생성"
    assert "반복" in still["next"] and "takes" not in still
    assert len(json.dumps(still, ensure_ascii=False)) < 400, "여러 번 부르므로 짧아야 한다"
    failed = {**cut, "activities": [{"title": "T1 생성", "status": "error", "error": "크레딧 부족"}]}
    done = mcp_server._wait_result(failed, 12)
    assert done["done"] is True and done["recent_errors"] == ["T1 생성: 크레딧 부족"] and "reference_order" in done


def test_finished_takes_are_handed_to_the_agent_for_review(client):
    """대화로 생성을 시킨 에이전트가 끝난 테이크를 묻지 않고 검수하도록, wait가 끝나면 검수할 테이크를 알려 준다."""
    cut = client.post("/api/cuts/S17/3/materials").json()
    from datetime import datetime

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    take = {"id": "T1", "status": "done", "file": "takes/T1.mp4", "finished_at": now, "check": {"verdict": "warn", "issues": ["3.3초 튐 의심"]}}
    done = mcp_server._wait_result({**cut, "takes": [take], "activities": []}, 3)
    assert done["to_inspect"] == ["T1"] and "inspect_take" in done["next"]
    assert done["takes"][0]["check"] == "확인 필요 (1건)"
    reviewed = mcp_server._wait_result({**cut, "takes": [{**take, "review": {"verdict": "ok"}}], "activities": []}, 3)
    assert "to_inspect" not in reviewed and reviewed["takes"][0]["review"] == "ok"
    assert "inspect_take" in mcp_server.INSTRUCTIONS and "묻지 말고" in mcp_server.INSTRUCTIONS


async def test_wait_tool_does_not_ask_the_agent_for_its_context():
    tools = {t.name: t for t in await mcp_server.mcp.list_tools()}
    assert set(tools["wait"].inputSchema["properties"]) == {"scene", "cut", "seconds"}
    assert "반복" in mcp_server.INSTRUCTIONS


async def test_morphic_login_opens_the_login_once_and_waits_for_the_worker(monkeypatch):
    """로그인돼 있으면 건드리지 않고(시작하면 저장된 토큰을 지운다), 진행 중이면 새로 시작하지 않고 기다린다."""
    import json

    calls: list[tuple[str, str]] = []
    states = iter(
        [
            {"logged_in": False, "login_in_progress": False},  # 처음 상태
            {"logged_in": False, "login_in_progress": True},  # POST /login의 응답
            {"logged_in": False, "login_in_progress": True, "login_url": "https://morphic.test/auth"},
            {"logged_in": True, "login_in_progress": False},
        ]
    )

    async def fake_call(method, path, **_):
        calls.append((method, path))
        return next(states)

    monkeypatch.setattr(mcp_server, "_call", fake_call)
    monkeypatch.setattr(mcp_server, "LOGIN_POLL_S", 0)
    result = json.loads(await mcp_server.morphic_login())
    assert result["logged_in"] is True
    assert calls == [("GET", "/api/morphic/status"), ("POST", "/api/morphic/login"), ("GET", "/api/morphic/status"), ("GET", "/api/morphic/status")]

    calls.clear()
    states = iter([{"logged_in": True}])
    result = json.loads(await mcp_server.morphic_login())
    assert result["logged_in"] is True and calls == [("GET", "/api/morphic/status")], "이미 로그인돼 있으면 다시 시작하지 않는다"

    calls.clear()
    states = iter([{"logged_in": False, "login_in_progress": True, "login_url": "https://morphic.test/auth"}])
    result = json.loads(await mcp_server.morphic_login(seconds=0))
    assert result["waiting"] is True and result["login_url"] == "https://morphic.test/auth"
    assert ("POST", "/api/morphic/login") not in calls, "진행 중인 로그인은 새로 시작하지 않는다"

    calls.clear()
    states = iter([{"logged_in": False, "login_in_progress": False}, {"logged_in": False, "login_in_progress": False, "login_error": "access_denied"}])
    result = json.loads(await mcp_server.morphic_login())
    assert result == {"logged_in": False, "waiting": False, "error": "access_denied"}


def test_windows_connection_reset_noise_is_quiet():
    """브라우저가 연결을 먼저 끊을 때 Windows asyncio가 남기는 ConnectionResetError(10054) 잡음만 넘기고, 다른 오류는 그대로 남긴다."""
    import asyncio

    from shadow_helper.api import quiet_connection_resets

    loop = asyncio.new_event_loop()
    seen: list[dict] = []
    loop.set_exception_handler(lambda _loop, context: seen.append(context))
    quiet_connection_resets(loop)
    handler = loop.get_exception_handler()
    handler(loop, {"message": "Exception in callback", "exception": ConnectionResetError(10054, "reset"), "handle": "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>"})
    assert seen == []
    handler(loop, {"message": "Exception in callback", "exception": ValueError("real problem"), "handle": "<Handle something_else()>"})
    handler(loop, {"message": "Task exception", "exception": ConnectionResetError(10054, "reset"), "handle": "<Handle other()>"})
    assert [type(c["exception"]).__name__ for c in seen] == ["ValueError", "ConnectionResetError"]
    loop.close()
