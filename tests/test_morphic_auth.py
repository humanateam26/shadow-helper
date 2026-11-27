"""Morphic 로그인 유지: 접근 토큰은 1시간이면 끝나므로 리프레시 토큰으로 갱신해야 한다.

MCP SDK는 저장소에서 읽은 토큰의 만료 시각을 몰라 만료된 토큰을 그대로 보내고, 401을 받으면 리프레시 대신
브라우저 로그인으로 간다. 앱은 화면 없이 로그인할 수 없어 로그인하고 1시간 뒤부터 모든 호출이 "로그인 필요"였다
(2026-11-24, 드래프트 1080p 완성에서 드러남). 실제 Windows 자격 증명 관리자는 건드리지 않고 메모리 저장소로 시험한다.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken

from shadow_helper import morphic


class MemoryStore(morphic.TokenStore):
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def _read(self, key: str) -> str | None:
        return self.data.get(key)

    def _write(self, key: str, value: str | None) -> None:
        if value is None:
            self.data.pop(key, None)
        else:
            self.data[key] = value


TOKEN = OAuthToken(access_token="access", token_type="Bearer", expires_in=3600, refresh_token="refresh", scope=morphic.SCOPES)
CLIENT = OAuthClientInformationFull.model_validate({"client_id": "https://example.test/client.json", "redirect_uris": ["http://127.0.0.1:8765/oauth/callback"]})


def logged_in(monkeypatch, tmp_path, *, refresh: bool = True) -> tuple[morphic.Morphic, MemoryStore]:
    monkeypatch.setenv("SHADOW_HELPER_HOME", str(tmp_path))
    # 인증 서버 정보는 네트워크에서 읽지 않고 고정값을 쓴다
    monkeypatch.setattr(morphic.RefreshingProvider, "_auth_metadata", OAuthMetadata.model_validate(morphic.AUTH_METADATA_FALLBACK))
    client = morphic.Morphic(lambda: "https://example.test/client.json", lambda: 8765)
    store = MemoryStore()
    token = TOKEN if refresh else TOKEN.model_copy(update={"refresh_token": None})
    store.data["morphic-tokens"] = token.model_dump_json()
    store.data["morphic-client"] = CLIENT.model_dump_json()
    client.store = store
    return client, store


async def test_saved_tokens_carry_their_expiry():
    store = MemoryStore()
    await store.set_tokens(TOKEN)
    left = store.expires_at() - time.time()
    assert 3600 - 60 - 5 < left <= 3600 - 60, "1분 일찍 만료로 본다"
    store.mark_expired()
    assert store.expires_at() == 1
    store.clear()
    assert store.data == {}


async def test_an_expired_or_old_format_token_is_refreshed_before_use(monkeypatch, tmp_path):
    client, store = logged_in(monkeypatch, tmp_path)

    async def context_after_load():
        provider = client._provider()
        await provider._initialize()
        return provider.context

    store.data["morphic-tokens-expires"] = str(time.time() + 1800)
    context = await context_after_load()
    assert context.is_token_valid() is True

    store.data["morphic-tokens-expires"] = str(time.time() - 10)
    context = await context_after_load()
    assert context.is_token_valid() is False and context.can_refresh_token() is True, "만료됐으면 요청 전에 리프레시 토큰으로 갱신"
    # 새 연결도 리프레시 요청을 Morphic의 실제 토큰 주소로 보낸다(전에는 https://mcp.morphic.com/token으로 가서 늘 실패했다)
    provider = client._provider()
    await provider._initialize()
    refresh = await provider._refresh_token()
    assert str(refresh.url) == "https://api.morphic.com/v1/oauth/token"

    del store.data["morphic-tokens-expires"]  # 이번 수정 전에 저장된 토큰(만료 시각 없음)
    context = await context_after_load()
    assert context.is_token_valid() is False and context.can_refresh_token() is True


class TokenServer:
    """Morphic 토큰 주소 흉내. 실제처럼 갱신할 때마다 리프레시 토큰을 새것으로 바꾸고, 한 번 쓴 것은 거절한다."""

    def __init__(self, current: str = "refresh") -> None:
        self.current = current
        self.hits: list[dict[str, str]] = []

    def transport(self) -> httpx.MockTransport:
        async def handle(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.01)  # 동시에 들어온 다른 호출이 끼어들 틈
            form = dict(parse_qsl(request.content.decode()))
            self.hits.append(form)
            assert str(request.url) == "https://api.morphic.com/v1/oauth/token"
            if form.get("grant_type") != "refresh_token" or form.get("refresh_token") != self.current:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "refresh token is not valid"})
            self.current = f"refresh-{len(self.hits)}"
            return httpx.Response(200, json={"access_token": f"access-{len(self.hits)}", "token_type": "Bearer", "expires_in": 3600, "refresh_token": self.current, "scope": morphic.SCOPES})

        return httpx.MockTransport(handle)


def ok_session(seen: list[str] | None = None, *, reject_first: bool = False, store=None):
    calls = {"n": 0}

    @asynccontextmanager
    async def session():
        calls["n"] += 1
        if seen is not None and store is not None:
            seen.append(json.loads(store.data["morphic-tokens"])["access_token"])
        if reject_first and calls["n"] == 1:
            raise morphic.NeedsLogin()

        async def call_tool(*_args, **_kwargs):
            return SimpleNamespace(structuredContent={"ok": True}, content=[], isError=False)

        yield SimpleNamespace(call_tool=call_tool)

    return session


async def test_concurrent_calls_refresh_an_expired_token_only_once(monkeypatch, tmp_path):
    """접근 토큰이 끝난 순간 여러 호출이 동시에 갱신하면, 이미 쓴 리프레시 토큰을 다시 내밀어 로그인이 통째로 무효가 됐다."""
    client, store = logged_in(monkeypatch, tmp_path)
    store.data["morphic-tokens-expires"] = "1"
    server = TokenServer()
    monkeypatch.setattr(client, "_token_transport", server.transport())
    monkeypatch.setattr(client, "_session", ok_session())

    results = await asyncio.gather(*[client.call("get_generation_status", {"generation_id": str(i)}) for i in range(6)])
    assert results == [{"ok": True}] * 6
    assert len(server.hits) == 1, "동시에 여러 호출이 와도 갱신은 한 번"
    saved = json.loads(store.data["morphic-tokens"])
    assert saved["refresh_token"] == server.current == "refresh-1" and saved["access_token"] == "access-1"
    assert store.expires_at() > time.time() + 3000
    assert server.hits[0]["client_id"] == CLIENT.client_id and server.hits[0]["resource"] == morphic.MCP_URL

    # 아직 유효하면 갱신하지 않는다
    await client.call("get_credit_balance", {})
    assert len(server.hits) == 1


async def test_a_rejected_token_is_refreshed_once_before_asking_to_log_in(monkeypatch, tmp_path):
    client, store = logged_in(monkeypatch, tmp_path)
    store.data["morphic-tokens-expires"] = str(time.time() + 1800)
    server = TokenServer()
    monkeypatch.setattr(client, "_token_transport", server.transport())
    seen: list[str] = []
    monkeypatch.setattr(client, "_session", ok_session(seen, reject_first=True, store=store))
    assert await client.call("get_credit_balance", {}) == {"ok": True}
    assert seen == ["access", "access-1"], "거절당하면 만료 시각 전이라도 한 번 갱신하고 다시 한다"
    assert len(server.hits) == 1

    # 거절당한 사이 다른 호출이 이미 갱신했으면 또 갱신하지 않는다(이미 쓴 리프레시 토큰을 다시 내밀지 않는다)
    client, store = logged_in(monkeypatch, tmp_path)
    store.data["morphic-tokens-expires"] = str(time.time() + 1800)
    server = TokenServer()
    monkeypatch.setattr(client, "_token_transport", server.transport())
    rejected = json.loads(store.data["morphic-tokens"])["refresh_token"]
    store.data["morphic-tokens"] = TOKEN.model_copy(update={"access_token": "access-new", "refresh_token": "refresh-new"}).model_dump_json()
    await client._refresh_if_needed(rejected=rejected)
    assert server.hits == []


async def test_a_dead_refresh_token_clears_the_login(monkeypatch, tmp_path):
    client, store = logged_in(monkeypatch, tmp_path)
    store.data["morphic-tokens-expires"] = "1"
    server = TokenServer(current="someone-else")
    monkeypatch.setattr(client, "_token_transport", server.transport())
    monkeypatch.setattr(client, "_session", ok_session())
    with pytest.raises(morphic.NeedsLogin):
        await client.call("get_credit_balance", {})
    assert not store.has_tokens(), "쓸 수 없는 토큰을 남겨 두면 화면이 계속 로그인됨으로 보인다"
    assert "invalid_grant" in client.status()["login_error"]

    client, store = logged_in(monkeypatch, tmp_path, refresh=False)
    tries: list[int] = []

    @asynccontextmanager
    async def always_rejects():
        tries.append(1)
        raise morphic.NeedsLogin()
        yield  # pragma: no cover

    monkeypatch.setattr(client, "_session", always_rejects)
    with pytest.raises(morphic.NeedsLogin):
        await client.call("get_credit_balance", {})
    assert len(tries) == 1, "리프레시 토큰이 없으면 바로 다시 로그인해야 한다"
