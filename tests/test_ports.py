"""앱 포트: 8765~8769 중 비어 있는 곳으로 켜지고, MCP 어댑터가 그 포트를 찾아 붙는다.

실제 8765를 쓰는 앱이 켜져 있어도 깨지지 않게, 테스트는 운영체제가 내준 빈 포트로 범위를 바꿔 쓴다.
"""

from __future__ import annotations

import socket

import httpx
import pytest

from shadow_helper import mcp_server, ports


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SHADOW_HELPER_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def test_the_app_takes_the_first_port_nobody_uses(monkeypatch):
    first, second, third = free_ports(3)
    monkeypatch.setattr(ports, "RANGE", (first, second, third))
    with socket.socket() as other_program:
        other_program.bind(("127.0.0.1", first))
        other_program.listen()
        assert not ports.is_free(first)
        assert ports.pick() == second
    assert ports.pick() == first, "비면 다시 첫 포트"


def test_the_chosen_port_is_recorded_for_the_agent_and_cleared_on_exit(home, monkeypatch):
    assert ports.recorded() is None
    ports.write(8767)
    assert ports.recorded() == 8767
    assert ports.candidates() == [8767, 8765, 8766, 8768, 8769], "기록된 포트부터 묻는다"
    assert ports.candidates(fixed=9000) == [9000], "정해 준 포트만 묻는다"
    with monkeypatch.context() as other:  # undo()는 설정 폴더 바꿔치기까지 되돌리므로 이 줄만 따로 바꾼다
        other.setattr(ports.os, "getpid", lambda: -1)
        ports.clear(8767)
        assert ports.recorded() == 8767, "다른 앱이 적은 기록은 지우지 않는다"
    ports.clear(8767)
    assert ports.recorded() is None


def test_only_shadow_helper_counts_as_the_app():
    assert ports.is_app({"app": "shadow-helper", "demo": False})
    assert ports.is_app({"credits_today": 0, "project_set": True, "demo": False}), "표시가 생기기 전 버전의 앱도 알아본다"
    assert not ports.is_app({"app": "shadow-helper", "demo": True}), "데모 앱에는 붙지 않는다"
    assert ports.is_app({"app": "shadow-helper", "demo": True}, demo=True)
    assert not ports.is_app({"status": "ok"}) and not ports.is_app(None) and not ports.is_app([1])


def test_header_tells_which_port_the_app_is_on(service):
    header = service.header()
    assert header["app"] == ports.APP_MARK and header["port"] == service.port


async def test_the_agent_finds_the_app_on_whatever_port_it_took(home, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 8765:
            return httpx.Response(200, json={"status": "ok"})  # 8765는 다른 프로그램
        if request.url.port == 8766:
            return httpx.Response(200, json={"app": "shadow-helper", "demo": True})  # 데모 앱
        if request.url.port == 8767:
            return httpx.Response(200, json={"app": "shadow-helper", "demo": False, "port": 8767})
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(mcp_server, "_base", None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await mcp_server._find_app(client) == "http://127.0.0.1:8767"
        assert mcp_server._base == "http://127.0.0.1:8767", "다음 호출은 이 주소부터 쓴다"

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))) as client:
        assert await mcp_server._find_app(client) is None, "앱이 꺼졌으면 다시 찾고, 없으면 None(그때 앱을 켠다)"
