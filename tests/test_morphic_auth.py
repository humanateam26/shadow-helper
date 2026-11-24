"""Morphic 로그인 유지: 접근 토큰은 1시간이면 끝나므로 리프레시 토큰으로 갱신해야 한다.

MCP SDK는 저장소에서 읽은 토큰의 만료 시각을 몰라 만료된 토큰을 그대로 보내고, 401을 받으면 리프레시 대신
브라우저 로그인으로 간다. 앱은 화면 없이 로그인할 수 없어 로그인하고 1시간 뒤부터 모든 호출이 "로그인 필요"였다
(2026-11-24, 드래프트 1080p 완성에서 드러남). 실제 Windows 자격 증명 관리자는 건드리지 않고 메모리 저장소로 시험한다.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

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


async def test_a_rejected_token_is_refreshed_once_before_asking_to_log_in(monkeypatch, tmp_path):
    client, store = logged_in(monkeypatch, tmp_path)
    store.data["morphic-tokens-expires"] = str(time.time() + 1800)
    seen: list[float | None] = []

    @asynccontextmanager
    async def session():
        seen.append(store.expires_at())
        if len(seen) == 1:
            raise morphic.NeedsLogin()

        async def call_tool(*_args, **_kwargs):
            return SimpleNamespace(structuredContent={"ok": True}, content=[], isError=False)

        yield SimpleNamespace(call_tool=call_tool)

    monkeypatch.setattr(client, "_session", session)
    assert await client.call("get_credit_balance", {}) == {"ok": True}
    assert seen[1] == 1, "두 번째 시도는 만료로 표시해 갱신하게 한다"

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
