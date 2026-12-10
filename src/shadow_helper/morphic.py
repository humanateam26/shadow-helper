"""Morphic 연동. Morphic의 공식 MCP 서버를 코드에서 직접 부른다.

에이전트에게는 Morphic의 도구 100여 개를 보여 주지 않고, 여기서 필요한 것만 쓴다:
프로젝트 목록, 파일 업로드, 영상 생성, 생성 상태 확인.

로그인은 작업자 본인의 Morphic 계정으로 브라우저에서 한 번 하고, 토큰은 이 PC에만 보관한다.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken

from . import APP_NAME, paths

MCP_URL = "https://mcp.morphic.com/mcp"
# Morphic 인증 서버의 공개 정보(토큰 주소 등). 2026-11-24에 읽은 값을 읽지 못할 때의 대신으로 둔다.
AUTH_METADATA_URL = "https://api.morphic.com/.well-known/oauth-authorization-server"
AUTH_METADATA_FALLBACK = {
    "issuer": "https://api.morphic.com",
    "authorization_endpoint": "https://api.morphic.com/v1/oauth/authorize",
    "token_endpoint": "https://api.morphic.com/v1/oauth/token",
    "response_types_supported": ["code"],
    "grant_types_supported": ["authorization_code", "refresh_token"],
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": ["none"],
}
SCOPES = "projects:read assets:read assets:write generations:write"
MODEL = "Seedance 2.5"
ASPECT = "21:9"
UPLOAD_LIMIT = 100 * 1024 * 1024

CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
}


def _started(data: dict[str, Any]) -> dict[str, Any]:
    """생성·완성 시작 응답에서 생성 ID와 예상 크레딧을 꺼낸다."""
    generation_id = data.get("generation_id")
    if not generation_id:
        ids = data.get("generation_ids") or [g.get("generation_id") for g in _first_list(data, "generations")]
        generation_id = ids[0] if ids else None
    if not generation_id:
        raise MorphicError(f"생성은 요청했지만 생성 ID를 받지 못했습니다: {str(data)[:200]}")
    return {"generation_id": generation_id, "estimated_credits": data.get("estimated_credits"), "raw": data}


class MorphicError(RuntimeError):
    pass


class NeedsLogin(MorphicError):
    def __init__(self, message: str = "Morphic 로그인이 필요합니다. 앱의 환경설정에서 로그인해 주세요."):
        super().__init__(message)


class NotConfigured(MorphicError):
    def __init__(self) -> None:
        super().__init__(
            "Morphic 연결 설정이 비어 있습니다. 환경설정의 'Morphic 로그인용 앱 등록 주소'를 확인해 주세요. (README의 'Morphic 연결' 참고)"
        )


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/oauth/callback"


def to_morphic_tags(prompt: str) -> str:
    """스킬은 @image1 / @video1로 쓰고, Morphic의 생성 도구는 @Image1 / @Video1로 읽는다고 안내한다."""
    return re.sub(r"@(image|video|audio)(\d+)", lambda m: f"@{m.group(1).capitalize()}{m.group(2)}", prompt)


class TokenStore(TokenStorage):
    """토큰은 Windows 자격 증명 관리자에 두고, 쓸 수 없으면 설정 폴더의 파일에 둔다."""

    SERVICE = "shadow-helper"

    def __init__(self) -> None:
        self._file = paths.home_dir() / "morphic-auth.local.json"

    def _read(self, key: str) -> str | None:
        try:
            import keyring

            value = keyring.get_password(self.SERVICE, key)
            if value:
                return value
        except Exception:
            pass
        if self._file.exists():
            try:
                return json.loads(self._file.read_text(encoding="utf-8")).get(key)
            except (OSError, json.JSONDecodeError):
                return None
        return None

    def _write(self, key: str, value: str | None) -> None:
        try:
            import keyring

            if value is None:
                try:
                    keyring.delete_password(self.SERVICE, key)
                except Exception:
                    pass
            else:
                keyring.set_password(self.SERVICE, key, value)
            return
        except Exception:
            pass
        data = {}
        if self._file.exists():
            try:
                data = json.loads(self._file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
        self._file.write_text(json.dumps(data), encoding="utf-8")

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read("morphic-tokens")
        return OAuthToken.model_validate_json(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write("morphic-tokens", tokens.model_dump_json())
        # 접근 토큰은 1시간(expires_in 3600)이면 끝난다. 만료 시각을 1분 일찍 잡아 둔다(EXPIRY_MARGIN_S).
        expires = time.time() + max(0, int(tokens.expires_in or 0) - self.EXPIRY_MARGIN_S) if tokens.expires_in else None
        self._write("morphic-tokens-expires", None if expires is None else str(int(expires)))

    EXPIRY_MARGIN_S = 60

    def expires_at(self) -> float | None:
        """저장된 접근 토큰의 만료 시각(초). 예전 형식으로 저장돼 모르면 None."""
        raw = self._read("morphic-tokens-expires")
        try:
            return float(raw) if raw else None
        except ValueError:
            return None

    def mark_expired(self) -> None:
        """다음 연결에서 리프레시 토큰으로 갱신하게 만료된 것으로 표시한다."""
        self._write("morphic-tokens-expires", "1")

    def can_refresh(self) -> bool:
        raw = self._read("morphic-tokens")
        try:
            return bool(raw and json.loads(raw).get("refresh_token") and self._read("morphic-client"))
        except json.JSONDecodeError:
            return False

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read("morphic-client")
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("morphic-client", client_info.model_dump_json())

    def clear(self) -> None:
        self._write("morphic-tokens", None)
        self._write("morphic-tokens-expires", None)
        self._write("morphic-client", None)

    def has_tokens(self) -> bool:
        return bool(self._read("morphic-tokens"))


class RefreshingProvider(OAuthClientProvider):
    """저장된 토큰을 읽을 때 만료 시각도 알려 준다.

    MCP SDK는 저장소에서 읽은 토큰의 만료 시각을 모른 채(token_expiry_time=None) 유효하다고 보고 그대로 보낸다.
    만료된 토큰이면 Morphic이 401을 주고, SDK는 리프레시 토큰을 쓰지 않고 곧바로 다시 로그인(브라우저)으로 간다.
    앱은 화면 없이 다시 로그인할 수 없으니 "로그인 필요"가 된다. 앱은 호출마다 연결을 새로 열기 때문에,
    로그인하고 1시간이 지나면 모든 호출이 이렇게 실패했다(2026-11-24, 드래프트 1080p 완성에서 드러남).
    만료 시각을 넣어 주면 SDK가 요청 전에 리프레시 토큰으로 갱신하고 새 토큰을 저장한다.
    """

    _auth_metadata: OAuthMetadata | None = None  # 프로세스에서 한 번만 읽는다

    async def _initialize(self) -> None:
        await super()._initialize()
        # 새 연결은 인증 서버 정보를 모르므로 SDK가 리프레시 요청을 https://mcp.morphic.com/token(없는 주소)으로
        # 보낸다. 실제 토큰 주소는 https://api.morphic.com/v1/oauth/token이다. 그래서 갱신이 늘 실패했다.
        if self.context.current_tokens and self.context.oauth_metadata is None:
            self.context.oauth_metadata = await self._metadata()
        storage = self.context.storage
        if isinstance(storage, TokenStore) and self.context.current_tokens:
            expires = storage.expires_at()
            # 만료 시각을 모르는(예전 형식) 토큰은 지난 것으로 보고 한 번 갱신한다. 0은 "만료 없음"으로 읽히므로 1을 쓴다.
            self.context.token_expiry_time = max(expires, 1.0) if expires is not None else 1.0

    @classmethod
    async def _metadata(cls) -> OAuthMetadata:
        if cls._auth_metadata is None:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.get(AUTH_METADATA_URL)
                    response.raise_for_status()
                    cls._auth_metadata = OAuthMetadata.model_validate_json(response.content)
            except (httpx.HTTPError, ValueError):
                return OAuthMetadata.model_validate(AUTH_METADATA_FALLBACK)
        return cls._auth_metadata


def _find_exception(error: BaseException, kind: type) -> BaseException | None:
    if isinstance(error, kind):
        return error
    for inner in getattr(error, "exceptions", []) or []:
        found = _find_exception(inner, kind)
        if found:
            return found
    for linked in (error.__cause__, error.__context__):
        if linked is not None and linked is not error:
            found = _find_exception(linked, kind)
            if found:
                return found
    return None


def _payload(result: Any) -> dict[str, Any]:
    """도구 결과에서 JSON 본문을 꺼낸다."""
    structured = getattr(result, "structuredContent", None)
    text = ""
    for block in getattr(result, "content", None) or []:
        if getattr(block, "type", "") == "text":
            text += block.text
    if getattr(result, "isError", False):
        raise MorphicError(text.strip() or "Morphic이 요청을 거절했습니다.")
    if isinstance(structured, dict) and structured:
        return structured
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}
    return data if isinstance(data, dict) else {"items": data}


def _first_list(data: dict[str, Any], *names: str) -> list[dict[str, Any]]:
    for name in names:
        if isinstance(data.get(name), list):
            return data[name]
    for value in data.values():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value
    return []


class Morphic:
    def __init__(self, client_id_url: Any, port: Any):
        """client_id_url, port는 호출할 때마다 현재 설정을 읽는 함수다."""
        self._client_id_url = client_id_url
        self._port = port
        self.store = TokenStore()
        self._interactive = False
        self._callback: asyncio.Future[tuple[str, str | None]] | None = None
        self._login_task: asyncio.Task | None = None
        self.login_url: str | None = None
        self.login_error: str | None = None
        self._refresh_lock: asyncio.Lock | None = None

    # 로그인 -----------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "configured": bool(self._client_id_url()),
            "logged_in": self.store.has_tokens(),
            "login_in_progress": bool(self._login_task and not self._login_task.done()),
            "login_url": self.login_url,
            "login_error": self.login_error,
        }

    def _provider(self) -> OAuthClientProvider:
        url = self._client_id_url()
        if not url:
            raise NotConfigured()
        metadata = OAuthClientMetadata(
            client_name=APP_NAME,
            redirect_uris=[redirect_uri(self._port())],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
            scope=SCOPES,
        )

        async def on_redirect(authorization_url: str) -> None:
            if not self._interactive:
                raise NeedsLogin()
            self.login_url = authorization_url
            webbrowser.open(authorization_url)

        async def on_callback() -> tuple[str, str | None]:
            if not self._interactive or self._callback is None:
                raise NeedsLogin()
            return await asyncio.wait_for(self._callback, timeout=600)

        return RefreshingProvider(
            server_url=MCP_URL,
            client_metadata=metadata,
            storage=self.store,
            redirect_handler=on_redirect,
            callback_handler=on_callback,
            timeout=600.0,
            client_metadata_url=url,
        )

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        provider = self._provider()
        try:
            async with streamablehttp_client(MCP_URL, auth=provider, timeout=60, sse_read_timeout=120) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
        except MorphicError:
            raise
        except BaseException as error:  # anyio가 묶어서 올리는 예외에서 원인을 찾는다
            if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            for kind in (NeedsLogin, MorphicError):
                found = _find_exception(error, kind)
                if found:
                    raise found from None
            raise MorphicError(f"Morphic에 연결하지 못했습니다: {error}") from error

    async def start_login(self) -> dict[str, Any]:
        """브라우저에서 Morphic 로그인과 승인을 진행한다. 끝나면 토큰이 저장된다."""
        if not self._client_id_url():
            raise NotConfigured()
        if self._login_task and not self._login_task.done():
            return self.status()
        loop = asyncio.get_running_loop()
        self._callback = loop.create_future()
        self.login_url = None
        self.login_error = None
        self.store.clear()

        async def flow() -> None:
            self._interactive = True
            try:
                async with self._session() as session:
                    await session.list_tools()
            except Exception as error:
                self.login_error = str(error)
            finally:
                self._interactive = False
                self._callback = None
                self.login_url = None

        self._login_task = asyncio.create_task(flow())
        await asyncio.sleep(0)
        return self.status()

    def finish_login(self, code: str, state: str | None) -> bool:
        """브라우저가 돌아왔을 때 로컬 서버가 부른다."""
        if self._callback is None or self._callback.done():
            return False
        self._callback.set_result((code, state))
        return True

    def logout(self) -> None:
        self.store.clear()

    # 호출 -------------------------------------------------------------------
    async def call(self, tool: str, arguments: dict[str, Any], *, read_timeout_s: float = 90.0) -> dict[str, Any]:
        from datetime import timedelta

        if not self.store.has_tokens():
            if not self._client_id_url():
                raise NotConfigured()
            raise NeedsLogin()
        for attempt in (1, 2):
            # 갱신은 연결을 열기 전에 앱 전체에서 한 번에 하나만 한다. 그래서 SDK는 늘 유효한 토큰을 받고 스스로 갱신하지 않는다.
            await self._refresh_if_needed()
            used = await self.store.get_tokens()
            try:
                async with self._session() as session:
                    result = await session.call_tool(tool, arguments, read_timeout_seconds=timedelta(seconds=read_timeout_s))
                return _payload(result)
            except NeedsLogin:
                # 만료 시각 전인데 Morphic이 토큰을 거절한 경우: 리프레시 토큰으로 한 번 갱신하고 다시 한다.
                # 그 사이 다른 호출이 이미 갱신했으면 그 토큰으로 다시 할 뿐 또 갱신하지 않는다.
                if attempt == 1 and self.store.can_refresh():
                    await self._refresh_if_needed(rejected=used.refresh_token if used else None)
                    continue
                raise
        raise NeedsLogin()

    # 접근 토큰이 이만큼도 남지 않았으면 연결 전에 갱신한다(저장된 만료 시각은 이미 1분 일찍 잡혀 있다).
    REFRESH_AHEAD_S = 120
    _token_transport: httpx.AsyncBaseTransport | None = None  # 테스트에서 토큰 서버를 바꿔 끼운다

    async def _refresh_if_needed(self, *, rejected: str | None = None) -> None:
        """리프레시 토큰으로 접근 토큰을 갱신한다. 앱 안에서 동시에 하나만 한다.

        Morphic은 갱신할 때마다 리프레시 토큰을 새것으로 바꾼다. 생성 작업마다 30초 간격으로 상태를 묻고 화면도 따로
        호출하므로, 접근 토큰이 끝나는 순간 여러 호출이 같은 리프레시 토큰으로 동시에 갱신했다. 첫 갱신 뒤 나머지는
        이미 쓴 리프레시 토큰을 내민 셈이 되어 Morphic이 그 로그인의 리프레시 토큰을 무효로 만들었고
        ("invalid_grant: refresh token is not valid"), 몇 시간마다 로그인이 풀렸다(2026-11-27).

        rejected: 이 리프레시 토큰을 가진 토큰이 거절됐으니 만료 시각과 상관없이 갱신한다. 저장된 리프레시 토큰이
        이미 바뀌었으면(다른 호출이 갱신함) 그대로 둔다.
        """
        if self._refresh_lock is None:
            self._refresh_lock = asyncio.Lock()
        async with self._refresh_lock:
            tokens = await self.store.get_tokens()
            client = await self.store.get_client_info()
            if not tokens or not tokens.refresh_token or not client:
                return
            if rejected is not None:
                if tokens.refresh_token != rejected:
                    return
            else:
                expires = self.store.expires_at()
                if expires is not None and expires > time.time() + self.REFRESH_AHEAD_S:
                    return
            metadata = await RefreshingProvider._metadata()
            data = {
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh_token,
                "client_id": client.client_id,
                "resource": MCP_URL,
            }
            try:
                async with httpx.AsyncClient(timeout=30.0, transport=self._token_transport) as http:
                    response = await http.post(str(metadata.token_endpoint), data=data)
            except httpx.HTTPError as error:
                raise MorphicError(f"Morphic 로그인을 갱신하지 못했습니다(연결 실패): {error}") from error
            if response.status_code != 200:
                try:
                    body = response.json()
                    reason = f"{body.get('error', '')}: {body.get('error_description', '')}".strip(": ")
                except ValueError:
                    reason = response.text[:200]
                if response.status_code in (400, 401):
                    # 리프레시 토큰이 끝났거나 무효다. 남겨 두면 화면이 계속 "로그인됨"으로 보이므로 지운다.
                    self.store.clear()
                    self.login_error = f"Morphic 로그인이 끝났습니다. 다시 로그인해 주세요. (갱신 거절 {response.status_code} {reason})"
                    raise NeedsLogin()
                raise MorphicError(f"Morphic 로그인을 갱신하지 못했습니다: {response.status_code} {reason}")
            new = OAuthToken.model_validate_json(response.content)
            if not new.refresh_token:
                new = new.model_copy(update={"refresh_token": tokens.refresh_token})
            await self.store.set_tokens(new)

    async def list_projects(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        arguments: dict[str, Any] = {"limit": min(max(limit, 1), 50)}
        if query.strip():
            arguments["name_contains"] = query.strip()
        # 한 번에 50개까지만 준다. 조직의 프로젝트가 그보다 많으면 본인 것이 목록에서 빠질 수 있어 이어서 읽는다.
        rows: list[dict[str, Any]] = []
        for _ in range(6):
            data = await self.call("list_projects", arguments)
            rows.extend(_first_list(data, "projects"))
            cursor = data.get("next_cursor") if isinstance(data, dict) else None
            if not cursor or len(rows) >= limit * 6:
                break
            arguments = {**arguments, "cursor": cursor}
        return [
            {"id": p["id"], "name": p.get("name", ""), "status": p.get("status"), "updated_at": p.get("updated_at")}
            for p in rows
        ]

    async def upload(self, path: Path, name: str, project_id: str) -> dict[str, Any]:
        """로컬 파일을 Morphic 프로젝트의 에셋으로 올린다. 크레딧은 쓰지 않는다."""
        size = path.stat().st_size
        if size > UPLOAD_LIMIT:
            raise MorphicError(f"{path.name}: Morphic에 올릴 수 있는 크기(100MB)를 넘습니다.")
        content_type = CONTENT_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
        if not content_type:
            raise MorphicError(f"{path.name}: Morphic이 받지 않는 파일 형식입니다.")
        filename = re.sub(r"[\\/\r\n]", "_", path.name)[:100]
        prepared = await self.call(
            "prepare_media_upload",
            {"filename": filename, "content_type": content_type, "size_bytes": size, "project_id": project_id},
        )
        headers = dict(prepared.get("headers") or {})
        try:
            async with httpx.AsyncClient(timeout=600.0) as client:
                with path.open("rb") as handle:
                    response = await client.request(
                        prepared.get("method", "PUT"), prepared["upload_url"], headers=headers, content=handle.read()
                    )
        except httpx.HTTPError as error:
            raise MorphicError(f"{path.name}: 업로드 중 연결이 끊겼습니다: {error}") from error
        # 412는 앞선 시도가 이미 저장했다는 뜻이라 등록 단계로 넘어간다.
        if response.status_code >= 400 and response.status_code != 412:
            raise MorphicError(f"{path.name}: 업로드 실패 ({response.status_code}).")
        imported = await self.call(
            "import_media_from_url",
            {"url": prepared["import_url"], "name": name[:100], "project_id": project_id},
        )
        asset = imported.get("asset") or imported
        if not asset.get("id"):
            raise MorphicError(f"{path.name}: 에셋 등록 결과를 알 수 없습니다.")
        return asset

    async def generate_video(
        self,
        *,
        prompt: str,
        project_id: str,
        seconds: int,
        resolution: str,
        image_asset_ids: list[str],
        video_asset_ids: list[str],
        max_credits: int,
        idempotency_key: str | None = None,
        with_audio: bool = True,
        model: str = MODEL,
        audio_asset_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "prompt": to_morphic_tags(prompt),
            "model_name": model,
            "project_id": project_id,
            "duration_seconds": int(seconds),
            "resolution": resolution,
            "aspect_ratio": ASPECT,
            "with_audio": with_audio,
            "max_credits": max_credits,
            "idempotency_key": idempotency_key or uuid.uuid4().hex,
        }
        if image_asset_ids:
            arguments["reference_image_asset_ids"] = image_asset_ids
        if video_asset_ids:
            arguments["reference_video_asset_ids"] = video_asset_ids
        if audio_asset_ids:
            arguments["reference_audio_asset_ids"] = audio_asset_ids
        data = await self.call("generate_video", arguments, read_timeout_s=120.0)
        return _started(data)

    async def finalize_draft(self, *, asset_id: str, project_id: str, max_credits: int, idempotency_key: str | None = None) -> dict[str, Any]:
        """Seedance 2.5 Draft로 만든 영상을 1080p로 완성한다. 드래프트는 그대로 두고 새 영상이 생긴다(14일 안에만)."""
        data = await self.call(
            "finalize_video_draft",
            {
                "video_asset_id": asset_id,
                "project_id": project_id,
                "resolution": "1080p",
                "max_credits": max_credits,
                "idempotency_key": idempotency_key or uuid.uuid4().hex,
            },
            read_timeout_s=120.0,
        )
        return _started(data)

    async def wait(self, generation_ids: list[str], wait_seconds: int = 30) -> list[dict[str, Any]]:
        data = await self.call(
            "wait_for_generations",
            {"generation_ids": generation_ids[:10], "wait_seconds": max(0, min(int(wait_seconds), 45))},
            read_timeout_s=wait_seconds + 60.0,
        )
        states = _first_list(data, "generations", "states", "results")
        return [
            {
                "generation_id": s.get("generation_id") or s.get("id"),
                "status": s.get("status"),
                "error_message": s.get("error_message"),
                "credits_charged": s.get("credits_charged"),
                "assets": s.get("assets") or [],
            }
            for s in states
        ]

    async def download(self, url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            async with httpx.AsyncClient(timeout=600.0, follow_redirects=True) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code >= 400:
                        raise MorphicError(f"결과 영상을 받지 못했습니다 ({response.status_code}).")
                    with tmp.open("wb") as handle:
                        async for chunk in response.aiter_bytes():
                            handle.write(chunk)
        except httpx.HTTPError as error:
            raise MorphicError(f"결과 영상을 받는 중 연결이 끊겼습니다: {error}") from error
        tmp.replace(dest)
        return dest

    async def credit_balance(self) -> dict[str, Any]:
        return await self.call("get_credit_balance", {})


# Morphic이 돌려주는 생성 상태를 앱의 상태로 옮긴다.
STATUS_MAP = {
    "queued": "queued",
    "in_progress": "running",
    "running": "running",
    "succeeded": "done",
    "completed": "done",
    "failed": "failed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
