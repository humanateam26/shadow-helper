"""앱 포트. 8765부터 다섯 개(8765~8769) 안에서 비어 있는 것을 쓴다.

Morphic 로그인은 미리 등록해 둔 돌아올 주소(redirect_uri)만 받는다. 등록 문서(README "Morphic 연결")에 이 다섯 포트를
모두 넣어 두었으므로, 이 범위 밖 포트로 켜면 앱은 돌아도 Morphic 로그인만 안 된다.

켜진 앱은 고른 포트를 설정 폴더의 app.port에 적는다. MCP 어댑터와 앱 자신(두 번째로 켜질 때)은 그 파일을 먼저 보고,
없거나 맞지 않으면 이 범위를 차례로 물어 SHADOW Helper를 찾는다. 같은 PC에 앱이 둘 켜지면 Morphic 생성 확인을
둘이 같이 하게 되므로, 이미 켜져 있으면 새로 켜지 않는다.
"""

from __future__ import annotations

import json
import os
import socket
from typing import Any

import httpx

from . import paths

DEFAULT = 8765
RANGE = tuple(range(8765, 8770))
APP_MARK = "shadow-helper"


def port_file():
    return paths.home_dir() / "app.port"


def is_free(port: int) -> bool:
    """이 PC(127.0.0.1)에서 아무도 이 포트를 쓰지 않는가."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False  # 이미 누가 받고 있다
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as binder:
        try:
            binder.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick() -> int | None:
    """범위에서 비어 있는 첫 포트. 모두 차 있으면 None."""
    return next((port for port in RANGE if is_free(port)), None)


def write(port: int) -> None:
    port_file().write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")


def clear(port: int) -> None:
    """이 프로세스가 적은 기록일 때만 지운다(그사이 다른 앱이 적었으면 둔다)."""
    try:
        data = json.loads(port_file().read_text(encoding="utf-8"))
        if data.get("port") == port and data.get("pid") == os.getpid():
            port_file().unlink()
    except (OSError, ValueError):
        pass


def recorded() -> int | None:
    try:
        port = int(json.loads(port_file().read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port


def candidates(fixed: int | None = None) -> list[int]:
    """앱을 찾을 때 물어볼 포트 순서: 정해 준 포트만, 아니면 기록된 포트 → 범위."""
    if fixed:
        return [fixed]
    first = recorded()
    return ([first] if first else []) + [port for port in RANGE if port != first]


def is_app(header: Any, *, demo: bool = False) -> bool:
    """/api/header 응답이 SHADOW Helper(데모 여부까지 같은 것)인가.

    표시(app)가 생기기 전 버전도 알아보게 한다. 업데이트한 직후 예전 앱이 켜져 있는데 못 알아보면 둘째 앱을 켜 버린다.
    """
    if not isinstance(header, dict):
        return False
    if header.get("app") != APP_MARK and not ("credits_today" in header and "project_set" in header):
        return False
    return bool(header.get("demo")) == demo


def find_running(*, demo: bool = False, fixed: int | None = None) -> int | None:
    """켜져 있는 SHADOW Helper의 포트. 앱이 켜질 때 쓴다(동기)."""
    with httpx.Client(timeout=1.5) as client:
        for port in candidates(fixed):
            try:
                response = client.get(f"http://127.0.0.1:{port}/api/header")
            except httpx.HTTPError:
                continue
            if response.status_code == 200 and is_app(_json(response), demo=demo):
                return port
    return None


async def find_running_async(client: httpx.AsyncClient, *, fixed: int | None = None) -> int | None:
    """MCP 어댑터용. 데모 앱에는 붙지 않는다."""
    for port in candidates(fixed):
        try:
            response = await client.get(f"http://127.0.0.1:{port}/api/header", timeout=2.0)
        except httpx.HTTPError:
            continue
        if response.status_code == 200 and is_app(_json(response)):
            return port
    return None


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
