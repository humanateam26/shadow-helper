"""에이전트(Claude, ChatGPT/Codex 등)용 MCP 서버. `shadow-helper-mcp`로 실행한다(stdio).

여기에는 로직이 없다. 앱이 쓰는 것과 같은 로컬 REST API를 부르기만 한다. 그래서 대화로 한 일과
앱 화면에서 한 일이 같은 기록에 쌓인다. 앱이 꺼져 있으면 백그라운드로 켠다.

도구 설명과 응답은 짧게 유지한다. 대화 컨텍스트를 아끼기 위해서다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from typing import Any

import httpx
from mcp.server.fastmcp import Context, FastMCP, Image

from . import paths, ports

# 앱 포트는 정해 두지 않는다. 켜진 앱이 기록한 포트(app.port)와 8765~8769를 물어 찾는다(ports.py).
# SHADOW_HELPER_PORT를 주면 그 포트만 쓴다.
FIXED_PORT = int(os.environ["SHADOW_HELPER_PORT"]) if os.environ.get("SHADOW_HELPER_PORT") else None
_base: str | None = None  # 마지막으로 찾은 앱 주소

INSTRUCTIONS = """SHADOW Helper: Seedance 2.5 2D 애니메이션 작업(자료 → 전처리 → 프롬프트 → 생성 → 채택)을 컷 단위로 진행한다.
순서: status → list_cuts → fetch_materials → prep(업스케일·블록아웃) → wait → 프롬프트 초안 → estimate → generate → wait → inspect_take → review_take.
기다리기: prep·draft_with_cli·generate·finalize_take는 배경에서 돈다(생성은 보통 몇 분). 그 뒤에는 wait를 done=true가 될 때까지 바로 반복해 부르고, 그 사이 턴을 끝내거나 사용자에게 기다릴지 묻지 않는다. 실패하면 오류를 알려 준다. 같은 작업이 30분 넘게 running이면 멈추고 사용자에게 알린다.
노이즈 제거(prep denoise)를 하기 전에 protect로 보호 마스크 안(얼굴은 크기별, 글자는 자동으로 찾음)을 만든다. 잘못 잡힌 것은 drop, 형태가 무너지면 안 되는 작은 프랍(폰·시계·목걸이·로고 등)은 props로 고쳐 안을 다듬는다. 그다음 미리보기 이미지를 사용자에게 보여 주고(파일을 보낼 수 있으면 보내고, 아니면 preview 경로를 알려 준다) 지킬 곳을 번호별로 말한 뒤 "이대로 / 고칠 곳 / 마스크 없이" 중 어떻게 할지 묻는다. 사용자가 답하기 전에는 denoise하지 않는다. 고치라고 하면 고쳐서 다시 보여 주고, 마스크 없이 하라고 하면 prep options {"protect": false}. 마스크는 denoise에 자동으로 함께 간다.
검수: 생성이 끝나면 묻지 말고 바로 inspect_take로 그 테이크를 검수한다(1080p 완성은 같은 영상이라 다시 검수하지 않는다). 앱이 기계 검사(길이·하드컷·프레임 튐·검은 화면·멈춤)를 해 두었고, 보낸 앵커와 구간 첫 프레임을 위아래로 붙인 이미지 등을 준다. 이미지를 직접 보고 판단한 뒤 review_take(verdict, notes, revision)로 남기고, 사용자에게 판정·문제·수정 요청 초안을 알려 준다. 다시 생성할지는 사용자가 정한다(크레딧).
한 번에 생성할 샷은 작업자가 정한다(edit_shots): 컷의 일부 샷만, 또는 다른 컷의 샷을 붙여서. 테이크는 담은 샷을 기록하고 채택도 그 단위다.
씬의 채택본을 편집 프로그램으로 넘길 때는 export_scene.
프롬프트 초안은 두 가지 중 하나로 만든다. (1) get_brief로 스킬 파일 경로와 요청문을 받아 직접 스킬을 읽고 쓴 뒤 save_draft, (2) draft_with_cli로 작업자 PC의 CLI에 맡긴다.
수정 요청도 같다: 고친 프롬프트를 save_draft(instruction=요청 내용)로 저장하면 새 버전이 되고 앱에서 바뀐 부분이 보인다.
generate는 조직 크레딧을 쓴다. estimate의 total을 사용자에게 보여 주고 명확한 동의를 받은 뒤에만 호출한다.
Morphic 프로젝트는 작업자 본인 것만 쓴다. 프로젝트를 바꾸는 요청은 앱에서 작업자가 확정해야 반영된다.
Morphic에 로그인돼 있지 않으면 morphic_login: 작업자 브라우저에 로그인 화면을 띄운다. 로그인·승인은 작업자가 한다."""

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = FastMCP("shadow-helper", instructions=INSTRUCTIONS, log_level="WARNING")


# 앱(백엔드) 연결 ---------------------------------------------------------------
async def _alive(client: httpx.AsyncClient, base: str) -> bool:
    try:
        response = await client.get(f"{base}/api/header", timeout=2.0)
        return response.status_code == 200 and ports.is_app(response.json())
    except (httpx.HTTPError, ValueError):
        return False


async def _find_app(client: httpx.AsyncClient) -> str | None:
    """켜져 있는 앱의 주소. 지난번 주소가 살아 있으면 그대로 쓴다."""
    global _base
    if _base and await _alive(client, _base):
        return _base
    port = await ports.find_running_async(client, fixed=FIXED_PORT)
    _base = f"http://127.0.0.1:{port}" if port else None
    return _base


def _start_app() -> None:
    """앱을 이 MCP 프로세스와 따로 살게 켠다. 대화가 끝나도 생성 확인이 이어지게 하기 위해서다."""
    log = paths.home_dir() / "app.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "shadow_helper", "--no-browser"]
    if FIXED_PORT:
        command += ["--port", str(FIXED_PORT)]
    with open(log, "ab") as out:
        options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": out}
        if os.name != "nt":
            subprocess.Popen(command, start_new_session=True, **options)  # noqa: S603
            return
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
        try:
            # uv 같은 실행기는 자식을 작업 개체로 묶어 함께 끝낸다. 가능하면 거기서 빠져나온다.
            subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)  # noqa: S603
        except OSError:
            subprocess.Popen(command, creationflags=flags, **options)  # noqa: S603


async def _client() -> httpx.AsyncClient:
    async with httpx.AsyncClient() as probe:
        base = await _find_app(probe)
        if not base:
            _start_app()
            deadline = time.monotonic() + 25
            while not base and time.monotonic() < deadline:
                await asyncio.sleep(0.5)
                base = await _find_app(probe)
    if not base:
        raise RuntimeError(f"SHADOW Helper 앱을 켜지 못했습니다. 로그: {paths.home_dir() / 'app.log'}")
    return httpx.AsyncClient(base_url=base, timeout=httpx.Timeout(120.0, connect=5.0))


async def _call(method: str, path: str, *, params: dict | None = None, body: Any = None) -> Any:
    client = await _client()
    try:
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        response = await client.request(method, path, params=params, json=body)
    finally:
        await client.aclose()
    if response.status_code >= 400:
        try:
            payload = response.json()
        except ValueError:
            payload = {"detail": response.text[:300]}
        detail = payload.pop("detail", "요청이 실패했습니다.")
        extra = f" {_dump(payload)}" if payload else ""
        raise RuntimeError(f"{detail}{extra}")
    return response.json()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _clean(value: Any) -> Any:
    """빈 값은 응답에서 뺀다."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _path(scene: str, cut: int | str, tail: str = "") -> str:
    return f"/api/cuts/{scene}/{cut}{tail}"


def _protect_line(entry: dict[str, Any] | None) -> str | None:
    """입력에 만들어 둔 보호 마스크 한 줄 요약(denoise에 함께 간다)."""
    if not entry:
        return None
    guarded = [r for r in entry.get("regions") or [] if r.get("tier") != "open"]
    return f"보호 {len(guarded)}곳 · 화면의 {entry.get('protected', 0) * 100:.1f}%"


def _cut_view(data: dict[str, Any], *, prompts: bool = False) -> dict[str, Any]:
    """컷 기록에서 대화에 필요한 것만 추린다."""
    folder = data.get("folder", "")

    def full(file: str | None) -> str | None:
        return file  # folder 기준 상대 경로. 응답을 짧게 하려고 전체 경로를 반복하지 않는다.

    inputs = []
    for item in data["inputs"]:
        meta = item.get("meta") or {}
        size = f"{meta['width']}x{meta['height']}" if meta.get("width") else None
        job = item.get("job") or {}
        inputs.append(
            {
                "id": item["id"],
                "kind": item["kind"],
                "title": item.get("title"),
                "shot": item.get("shot"),
                "character": item.get("character_id"),
                "status": item.get("status"),
                "stage": job.get("stage") if item.get("status") in ("queued", "running") else None,
                "progress": job.get("progress") if item.get("status") in ("queued", "running") else None,
                "use": item.get("use"),
                "tag": item.get("tag"),
                "size": size,
                "seconds": meta.get("duration"),
                "file": full(item.get("file")),
                "error": item.get("error"),
                "protect": _protect_line(item.get("protect")),
            }
        )
    drafts = [
        {"version": d["version"], "source": d.get("source"), "by": d.get("cli"), "instruction": d.get("instruction"), "seconds": d.get("seconds"), "at": d.get("created_at")}
        for d in data["drafts"]
    ]
    takes = []
    for take in data["takes"]:
        entry = {
            "id": take["id"],
            "status": take["status"],
            "stage": take.get("stage") if take["status"] in ("queued", "running") else None,
            "draft_version": take.get("draft_version"),
            "resolution": take.get("resolution"),
            "seconds": take.get("seconds"),
            "credits": take.get("credits_charged") if take.get("credits_charged") is not None else take.get("credits_estimated"),
            "file": full(take.get("file")),
            "memo": take.get("memo"),
            "error": take.get("error"),
            "picked": take["id"] in (data.get("picked") or []),
            "covers": take.get("covers_text"),
            **({"uses_only": take["used_text"]} if take.get("used_text") else {}),
            "check": _check_line(take.get("check")),
            "review": (take.get("review") or {}).get("verdict"),
        }
        if take.get("draft"):
            # 드래프트 테이크: 1080p로 완성할 수 있는지, 완성 상태
            final = take.get("final") or {}
            entry["draft"] = {
                "can_finalize": take.get("can_finalize"),
                "days_left": take.get("final_days_left"),
                "final": final.get("status"),
                "final_credits": final.get("credits_charged") if final.get("credits_charged") is not None else final.get("credits_estimated"),
            }
        if prompts:
            entry["prompt_en"] = take.get("prompt_en")
        takes.append(entry)
    view = {
        "scene": data["scene"],
        "cut": data["label"],
        "title": data.get("title"),
        "status": (data.get("summary") or {}).get("status"),
        "mode": data.get("mode_resolved"),
        "skill": data.get("skill"),
        "conti_seconds": data.get("runtime_seconds"),
        "folder": folder,  # inputs[].file, takes[].file은 이 폴더 기준
        "morphic_project": (data.get("project") or {}).get("name"),
        "shots": [
            {"label": s["label"], "from": s.get("from") or ("직접 추가" if s.get("manual") else None), "use": s.get("use") is not False, "inputs": s.get("input_count")}
            for s in data.get("shots") or []
        ],
        "next_take_covers": data.get("next_covers"),
        "inputs": inputs,
        "reference_order": [f"{r['tag']}={r['title']}" for r in data.get("refs", [])],
        "drafts": drafts,
        "takes": takes,
        "estimate": {k: (data.get("estimate") or {}).get(k) for k in ("total", "resolution", "seconds")},
        "running": [f"{a['title']}: {a.get('stage') or ''}".strip(": ") for a in data.get("activities", []) if a["status"] == "running"],
    }
    if data["drafts"]:
        latest = data["drafts"][-1]
        view["latest_draft"] = {"version": latest["version"], "prompt_en": latest["prompt_en"], "prompt_ko": latest.get("prompt_ko")}
        if latest.get("conversation_note"):
            view["latest_draft"]["conversation_note"] = latest["conversation_note"]
    conversation = data.get("conversation") or {}
    if conversation.get("resumable"):
        view["cli_conversation"] = {k: conversation.get(k) for k in ("active", "drafts", "next_new_reason") if conversation.get(k) is not None}
    if prompts:
        keep = {"label", "runtime_seconds", "summary", "note", "shot_size", "lens", "camera_position", "movement", "directing_point", "dof", "primary_focus", "focus_planes", "focus_transition", "focus_purpose"}
        view["conti"] = [{k: v for k, v in s.items() if k in keep} for s in data.get("shots") or [] if s.get("use") is not False]
    return _clean(view)


CHECK_WORD = {"pass": "통과", "warn": "확인 필요", "fail": "불합격", "error": "검사 못 함"}


def _check_line(check: dict[str, Any] | None) -> str | None:
    if not check:
        return None
    issues = check.get("issues") or []
    return CHECK_WORD.get(check.get("verdict"), check.get("verdict")) + (f" ({len(issues)}건)" if issues else "")


def _out(value: Any) -> str:
    return _dump(_clean(value))


# 도구 ------------------------------------------------------------------------
@mcp.tool(structured_output=False)
async def status() -> str:
    """현재 상태: 선택된 Morphic 프로젝트, 오늘 쓴 크레딧, 진행 중 작업, 서비스 연결, 프롬프트용 CLI 설정."""
    header = await _call("GET", "/api/header")
    connections = await _call("GET", "/api/connections")
    settings = await _call("GET", "/api/settings")
    cli = settings.get("cli")
    return _out(
        {
            "morphic_project": header.get("project_name") or "(미설정 — 앱 환경설정에서 골라야 생성 가능)",
            "pending_project_change": header.get("pending_project"),
            "credits_today": header.get("credits_today"),
            "daily_limit": settings.get("daily_credit_limit"),
            "running": {k: header.get(k) for k in ("prep_running", "generating", "drafting")},
            "connections": {
                name: ("ok" if entry.get("ok") or entry.get("logged_in") else entry.get("message") or "로그인 필요")
                for name, entry in connections.items()
            },
            "prompt_cli": {"cli": cli, "model": (settings.get("models") or {}).get(cli), "effort": (settings.get("efforts") or {}).get(cli)},
            "skills": settings.get("skills"),
            "app": _base,
        }
    )


@mcp.tool(structured_output=False)
async def list_scenes() -> str:
    """씬 목록 (master-keyframe + 이 PC에 작업 기록이 있는 씬)."""
    data = await _call("GET", "/api/scenes")
    return _out({"scenes": data["scenes"], "master_keyframe_error": data["master_keyframe"].get("error")})


@mcp.tool(structured_output=False)
async def list_cuts(scene: str) -> str:
    """씬의 컷 목록과 컷별 진행 상태. scene 예: "S17"."""
    data = await _call("GET", f"/api/scenes/{scene}/cuts")
    cuts = [
        {
            "cut": c["label"],
            "title": c.get("title"),
            "status": c["status"],
            "takes": c["take_count"],
            "picked": c.get("picked"),
            "seconds": c.get("runtime_seconds"),
            # 샷마다 어느 테이크로 채택됐는지. 비어 있으면 아직 채택 전.
            "shots": {s["label"]: ", ".join(s["by"]) or None for s in c.get("shots") or []} or None,
        }
        for c in data["cuts"]
    ]
    return _out({"scene": scene, "title": data.get("title"), "counts": data["counts"], "cuts": cuts, "master_keyframe_error": data["master_keyframe"].get("error")})


@mcp.tool(structured_output=False)
async def scene_scenario(scene: str, text: str = "", clear: bool = False, with_text: bool = False) -> str:
    """씬 시나리오를 보거나 넣는다. 시나리오는 프롬프트 요청문에 들어간다(새 대화를 시작할 때 씬 전체, 컷 대화를 이어 갈 때 그 컷 부분).
    text를 주면 이 씬에 직접 넣는다(환경설정의 시나리오 폴더보다 우선). clear=True면 직접 넣은 것을 지우고 폴더 파일을 쓴다.
    아무것도 안 주면 지금 쓰는 시나리오가 어디서 오는지(source: scene | folder | 없음)와 컷 목록을 준다. with_text=True면 원문도 준다."""
    if text.strip():
        data = await _call("PUT", f"/api/scenes/{scene}/scenario", body={"text": text})
    elif clear:
        data = await _call("DELETE", f"/api/scenes/{scene}/scenario")
    else:
        data = await _call("GET", f"/api/scenes/{scene}/scenario", params={"text": "true" if with_text else None})
    return _out({k: data.get(k) for k in ("scene", "source", "file", "folder", "header", "cuts", "chars", "error", "text") if data.get(k) is not None})


@mcp.tool(structured_output=False)
async def get_cut(scene: str, cut: int, with_prompts: bool = False) -> str:
    """컷 하나의 자료·레퍼런스 순서·초안·테이크. with_prompts=true면 콘티와 테이크별 프롬프트도 포함."""
    return _dump(_cut_view(await _call("GET", _path(scene, cut)), prompts=with_prompts))


@mcp.tool(structured_output=False)
async def fetch_materials(scene: str, cut: int) -> str:
    """master-keyframe에서 이 컷의 콘티, 앵커샷, 원본 영상, 캐릭터 시트를 받아 컷 폴더에 둔다."""
    return _dump(_cut_view(await _call("POST", _path(scene, cut, "/materials")), prompts=True))


@mcp.tool(structured_output=False)
async def add_file(scene: str, cut: int, kind: str, path: str, shot: str = "", character_id: str = "") -> str:
    """작업자 PC의 파일을 컷에 등록한다. kind: anchor | previz | blockout | sheet | background | prop | audio (그 밖에 anchor_upscaled, anchor_clean). path는 절대 경로.
    audio는 대사·음악·효과음 레퍼런스(wav·mp3, 하나에 2~30초, 생성 하나에 10개·합쳐서 30초까지)로, 프롬프트에서 @audio1부터 부른다."""
    body = {"kind": kind, "path": path, "shot": shot or None, "character_id": character_id or None}
    return _dump(_cut_view(await _call("POST", _path(scene, cut, "/paths"), body=body)))


@mcp.tool(structured_output=False)
async def update_cut(scene: str, cut: int, input_id: str = "", use: bool | None = None, remove: bool = False, mode: str = "") -> str:
    """레퍼런스 구성을 바꾼다. input_id + use(생성에 쓸지) 또는 remove(입력 삭제), 그리고/또는 mode("i2v"|"v2v"|"auto")."""
    data = None
    if input_id and remove:
        data = await _call("DELETE", _path(scene, cut, f"/inputs/{input_id}"))
    elif input_id and use is not None:
        data = await _call("PATCH", _path(scene, cut, f"/inputs/{input_id}"), body={"use": use})
    if mode:
        data = await _call("PUT", _path(scene, cut, "/mode"), body={"mode": "" if mode == "auto" else mode})
    if data is None:
        raise ValueError("바꿀 내용이 없습니다. input_id와 use/remove, 또는 mode를 주세요.")
    return _dump(_cut_view(data))


@mcp.tool(structured_output=False)
async def edit_shots(
    scene: str,
    cut: int,
    import_cut: int | None = None,
    import_shot: str = "",
    as_anchor_of: str = "",
    order: list[str] | None = None,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    remove: str = "",
    add: str = "",
    note: str = "",
) -> str:
    """한 번에 생성할 샷 구성을 바꾼다. master-keyframe의 컷·샷 구성은 출발점일 뿐이고 작업자가 자유롭게 짠다.
    - 다른 컷의 샷을 붙이기(컷을 넘는 멀티컷): import_cut=2, import_shot="A" → 이 컷 끝에 "C02-A" 샷이 생기고 앵커·영상·콘티가 따라온다.
    - 다른 컷의 앵커샷 빌려 쓰기: import_cut=5, import_shot="B", as_anchor_of="A" → 이 컷 샷 A의 앵커만 바뀐다.
    - 싱글컷으로 만들기: exclude=["B","C"] (다시 넣으려면 include). 순서 바꾸기: order=[모든 샷 이름]. 지우기: remove. 빈 샷 추가: add(+note).
    테이크는 생성할 때 포함된 샷을 기록하고(get_cut의 takes[].covers), 채택도 그 샷 단위로 한다."""
    data = None
    if import_cut is not None:
        body = {"from_cut": import_cut, "from_shot": import_shot, "replace": as_anchor_of or None}
        data = await _call("POST", _path(scene, cut, "/shots/import"), body=body)
    use = {**{label: True for label in include or []}, **{label: False for label in exclude or []}}
    if order is not None or use or remove or add:
        body = {"order": order, "use": use or None, "remove": remove or None, "add": add or None, "note": note}
        data = await _call("PUT", _path(scene, cut, "/shots"), body=body)
    if data is None:
        raise ValueError("바꿀 내용을 주세요: import_cut+import_shot, order, include, exclude, remove, add 중 하나.")
    return _dump(_cut_view(data))


@mcp.tool(structured_output=False)
async def prep(scene: str, cut: int, operation: str, input_id: str, options: dict | None = None) -> str:
    """depth-your-3d 전처리를 시작한다. operation: upscale(앵커 이미지) | denoise(앵커 이미지) | blockout(프리비즈 영상 → depth+클레이).
    options 예: {"scale": 4}. 끝나면 결과가 원본 대신 레퍼런스로 들어간다. 진행은 wait로 기다린다.
    denoise는 그 입력에 protect로 만든 보호 마스크가 있으면 함께 보낸다. 먼저 protect로 마스크를 만들어 사용자에게 보여 주고
    답을 받은 뒤에 부른다. 사용자가 마스크 없이 하라고 하면 options {"protect": false}."""
    body = {"operation": operation, "input_id": input_id, "options": options}
    return _dump({**_cut_view(await _call("POST", _path(scene, cut, "/prep"), body=body)), "next": NEXT_WAIT})


@mcp.tool(structured_output=False)
async def protect(
    scene: str,
    cut: int,
    input_id: str,
    props: list[list[float]] | None = None,
    boxes: list[list[float]] | None = None,
    drop: list[int] | None = None,
    auto: list[str] | None = None,
    redo: bool = False,
    clear: bool = False,
) -> list[Any] | str:
    """노이즈 제거 때 원본 그대로 둘 곳(보호 마스크)을 이 PC에서 찾아 저장하고, 미리보기 이미지 경로를 돌려준다.
    처음 부르면 auto(기본 ["face","text"])로 찾는다. 얼굴은 크기로 정한다: 화면 높이 45% 이상은 그대로(보호 안 함),
    20~45%는 눈(모양대로)+코·입, 더 작거나 옆얼굴은 얼굴 전체. 안경은 따로 지키지 않는다.
    결과에 미리보기 이미지가 함께 온다(preview는 그 파일 경로). 빨간 곳이 보호될 곳이고 번호는 regions와 같다.
    이 마스크로 노이즈 제거할지는 사용자에게 이미지를 보여 주고 물어서 정한다(답을 받기 전에는 prep denoise를 부르지 않는다).
    다시 부를 때는 찾은 영역을 유지한 채 고친다: drop=[번호](잘못 잡힌 글자·얼굴 빼기),
    props=[[x0,y0,x1,y1]](작은 프랍을 박스로 주면 모양대로 따서 지킴), boxes=[[x0,y0,x1,y1]](박스 그대로 지킴).
    좌표는 원본 이미지 픽셀 기준(regions의 box와 같은 기준). redo=true면 처음부터 다시 찾고, clear=true면 마스크를 지운다."""
    body = {"auto": auto, "redo": redo, "props": props, "boxes": boxes, "drop": drop, "clear": clear}
    data = await _call("POST", _path(scene, cut, f"/inputs/{input_id}/protect"), body=body)
    if data.get("cleared"):
        return _dump(data)
    data["next"] = (
        "이 미리보기를 사용자에게 보여 주고(파일을 보낼 수 있으면 preview 파일을 보내고, 아니면 경로를 알려 준다) 지킬 곳을 번호별로 말한 뒤 "
        "'이대로 / 고칠 곳 / 마스크 없이' 중 어떻게 할지 묻는다. 답을 받은 뒤에만 prep(operation=denoise)."
    )
    return [_dump(data), Image(path=data["preview"])]


# 한 번의 wait가 기다리는 최대 시간. 일부 클라이언트는 60초 안팎에서 도구 호출을 끊으므로 그 아래로 두고,
# 대신 끝날 때까지 다시 부르게 한다(INSTRUCTIONS, NEXT_WAIT).
WAIT_MAX_S = 50
NEXT_WAIT = "wait를 done=true까지 바로 반복한다(사용자에게 묻지 않는다)"


def _minutes_since(iso: str | None) -> int | None:
    try:
        return int((datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds() // 60) if iso else None
    except (TypeError, ValueError):
        return None


def _wait_result(data: dict[str, Any], waited_s: int) -> dict[str, Any]:
    """wait의 응답. 아직 돌고 있으면 짧게(여러 번 부르므로 컨텍스트를 아낀다), 끝났으면 컷 상태 전체."""
    activities = data.get("activities", [])
    running = [a for a in activities if a["status"] == "running"]
    if running:
        return _clean(
            {
                "done": False,
                "waited_s": waited_s,
                "running": [
                    {"title": a["title"], "stage": a.get("stage"), "progress": a.get("progress"), "minutes": _minutes_since(a.get("started_at"))}
                    for a in running
                ],
                "next": NEXT_WAIT,
            }
        )
    view = {"done": True, **_cut_view(data)}
    failed = [f"{a['title']}: {a['error']}" for a in activities[:3] if a["status"] == "error"]
    if failed:
        view["recent_errors"] = failed
    fresh = [
        t["id"]
        for t in data["takes"]
        if t["status"] == "done" and not t.get("review") and (_minutes_since(t.get("finished_at")) or 0) <= 120
    ]
    if fresh:
        view["to_inspect"] = fresh
        view["next"] = "묻지 말고 inspect_take로 검수한 뒤 review_take로 남기고 사용자에게 알린다"
    return view


@mcp.tool(structured_output=False)
async def wait(scene: str, cut: int, ctx: Context, seconds: int = WAIT_MAX_S) -> str:
    """이 컷의 진행 중 작업(전처리·CLI 초안·생성·1080p 완성)을 한 번에 최대 seconds초(≤50) 기다린다.
    done=false면 바로 다시 부른다. 생성은 보통 몇 분 걸리며, 끝날 때까지 턴을 끝내거나 사용자에게 기다릴지 묻지 않는다.
    done=true면 컷 상태 전체(테이크 파일, recent_errors)를 준다."""
    limit = max(0, min(int(seconds), WAIT_MAX_S))
    started = time.monotonic()
    while True:
        data = await _call("GET", _path(scene, cut))
        waited = int(time.monotonic() - started)
        result = _wait_result(data, waited)
        if result["done"] or waited >= limit:
            return _dump(result)
        try:  # 진행 알림을 받는 클라이언트에는 지금 단계를 보여 준다
            first = result["running"][0]
            await ctx.report_progress(waited, limit, f"{first['title']} {first.get('stage') or ''}".strip())
        except Exception:  # noqa: BLE001 - 알림은 덤이다
            pass
        await asyncio.sleep(2.0)


@mcp.tool(structured_output=False)
async def get_brief(scene: str, cut: int, instruction: str = "", seconds: int | None = None) -> str:
    """직접 프롬프트를 쓸 때 쓴다. 읽어야 할 스킬 파일 경로(SKILL.md, references)와 이 컷의 작업 요청문(콘티, @image/@video/@audio 번호, 파일 경로)을 준다.
    instruction을 주면 최신 초안을 고치는 요청문이 된다. 스킬 파일을 읽고 그 형식대로 쓴 뒤 save_draft로 저장한다.
    seconds를 주지 않으면 길이는 출발값(seconds_fixed=false)이다. 콘티 초를 그대로 믿지 말고 대사·행동에 맞게 정해 save_draft(seconds=…)로 저장한다."""
    return _out(await _call("GET", _path(scene, cut, "/brief"), params={"instruction": instruction, "seconds": seconds}))


@mcp.tool(structured_output=False)
async def save_draft(scene: str, cut: int, prompt_en: str, prompt_ko: str = "", instruction: str = "", seconds: int | None = None, note: str = "", author: str = "") -> str:
    """프롬프트 초안을 새 버전으로 저장한다(처음 쓴 것이든 고친 것이든). instruction에는 사용자가 요청한 수정 내용을, author에는 자신의 이름(claude, chatgpt 등)을 적는다.
    @image1/@video1/@audio1 번호는 get_cut의 reference_order와 같아야 한다."""
    body = {"prompt_en": prompt_en, "prompt_ko": prompt_ko, "instruction": instruction, "seconds": seconds, "note": note, "author": author, "source": "agent"}
    data = await _call("POST", _path(scene, cut, "/drafts"), body=body)
    latest = data["drafts"][-1]
    return _out({"saved_version": latest["version"], "changed_from_previous": latest.get("diff"), "estimate": data.get("estimate", {}).get("total")})


@mcp.tool(structured_output=False)
async def draft_with_cli(
    scene: str,
    cut: int,
    instruction: str = "",
    base_version: int | None = None,
    base_take: str = "",
    seconds: int | None = None,
    new_conversation: bool = False,
    model: str | None = None,
    effort: str | None = None,
) -> str:
    """작업자 PC에 설치된 CLI(환경설정에서 고른 것)로 스킬을 실행해 초안을 만든다. instruction을 주면 최신 초안(또는 base_version/base_take)을 고친다.
    CLI는 컷마다 대화 하나를 이어 간다(컷의 첫 초안에서 스킬과 자료를 읽고, 같은 컷의 수정부터는 바로 쓴다). new_conversation=True면 새 대화로 시작한다.
    model/effort를 주면 이번 초안만 그 값으로 실행한다(settings의 model_options·effort_options 참고, 빈 문자열은 CLI 기본값).
    모델이 컷 대화의 모델과 다르면 새 대화가 된다.
    몇 분 걸린다. wait로 기다린 뒤 latest_draft를 확인한다."""
    body = {"instruction": instruction, "base_version": base_version, "base_take": base_take or None, "seconds": seconds, "new_conversation": new_conversation}
    if model is not None:
        body["model"] = model
    if effort is not None:
        body["effort"] = effort
    data = await _call("POST", _path(scene, cut, "/drafts/run"), body=body)
    return _out({"started": data["activity"]["title"], "with": data["activity"]["stage"], "next": NEXT_WAIT})


@mcp.tool(structured_output=False)
async def finalize_take(scene: str, cut: int, take: str, confirmed_credits: int | None = None) -> str:
    """드래프트(Seedance 2.5 Draft)로 만든 테이크를 같은 영상의 1080p로 완성한다. 조직 크레딧을 쓴다.
    confirmed_credits 없이 부르면 예상 크레딧을 준다(exact=false면 실제 단가를 아직 몰라 1080p 새 생성 단가로 잡은 상한이다).
    그 값을 사용자에게 보여 주고 동의를 받은 뒤 confirmed_credits에 넣어 다시 부른다. 완성되면 테이크의 영상이 1080p로 바뀌고
    이어보기·내보내기도 1080p를 쓴다. 드래프트를 만든 지 14일이 지나면 완성할 수 없다. wait로 기다린다."""
    path = _path(scene, cut, f"/takes/{take}/finalize")
    if confirmed_credits is None:
        return _out(await _call("GET", path))
    data = await _call("POST", path, body={"confirmed_credits": confirmed_credits})
    return _out({"take": data["take"], "status": data["final"]["status"], "credits_estimated": data["final"]["credits_estimated"], "next": NEXT_WAIT})


@mcp.tool(structured_output=False)
async def estimate(scene: str, cut: int, resolution: str = "", seconds: int | None = None, draft: bool = False) -> str:
    """생성 예상 크레딧(Seedance 2.5, 21:9). resolution: 480p | 720p | 1080p. 오늘 사용량과 하루 한도도 준다.
    draft=True면 Seedance 2.5 Draft(480p 미리보기, 14일 안에 finalize_take로 같은 영상을 1080p로 완성 가능)의 값이다."""
    return _out(await _call("GET", _path(scene, cut, "/estimate"), params={"resolution": resolution, "seconds": seconds, "draft": "true" if draft else None}))


@mcp.tool(structured_output=False)
async def generate(
    scene: str, cut: int, confirmed_credits: int, draft_version: int | None = None, resolution: str = "", seconds: int | None = None, force_refs: bool = False, draft: bool = False
) -> str:
    """Morphic에서 영상을 생성한다. 조직 크레딧을 쓴다 — estimate의 total을 사용자에게 보여 주고 동의를 받은 뒤, 그 값을 confirmed_credits에 넣어 부른다.
    최신 초안(또는 draft_version)과 현재 레퍼런스를 작업자 본인의 Morphic 프로젝트에 올려 생성한다. 몇 분 걸린다. wait로 기다린다.
    draft=True면 Seedance 2.5 Draft로 480p 미리보기를 만든다(estimate도 draft=True로 본 값을 넣는다)."""
    body = {"confirmed_credits": confirmed_credits, "draft_version": draft_version, "resolution": resolution or None, "seconds": seconds, "force_refs": force_refs, "draft_mode": draft}
    data = await _call("POST", _path(scene, cut, "/generate"), body=body)
    take = data["take"]
    return _out({"take": take["id"], "status": take["status"], "credits_estimated": take["credits_estimated"], "project": take["project_name"], "next": NEXT_WAIT})


INSPECT_GUIDE = (
    "이미지를 직접 보고 판단한다. 기계 검사는 의심 표시일 뿐이다(2D는 일부러 멈추거나 장면이 바뀌기도 한다). "
    "볼 것: 구간 첫 프레임이 보낸 앵커와 같은 캐릭터·의상·색·배경·구도인지(앵커 없이 이어 만든 샷은 앞 앵커와 이어지는지, 색·표정이 갑자기 튀지 않는지), "
    "프롬프트와 콘티의 동작·연기·카메라가 나오는지, 얼굴·손·소품이 깨지지 않았는지, 하드컷이 의도한 자리에만 있는지. "
    "세부가 작으면 zoom_at·zoom_region으로 확대해 본다(단순 확대). 끝 프레임까지 보려면 more=true. "
    "동작이 이어지는지(멈춤처럼 보이는 구간, 떨림, 물방울 자국, 일어서는 자세)는 strip_from·strip_to(·strip_fps, zoom_region)로 연속 프레임을 한 장에 받아 본다. "
    "그다음 review_take(verdict=ok|check|problem, notes=무엇이 어디서 왜, revision=다음 생성 때 고칠 수정 요청 초안)로 남기고 사용자에게 알린다. 다시 생성은 하지 않는다."
)


@mcp.tool(structured_output=False)
async def inspect_take(
    scene: str,
    cut: int,
    take: str,
    more: bool = False,
    refresh: bool = False,
    zoom_at: float | None = None,
    zoom_region: list[float] | None = None,
    strip_from: float | None = None,
    strip_to: float | None = None,
    strip_fps: float = 4,
) -> list:
    """끝난 테이크를 검수한다(크레딧 없음). 앱의 기계 검사 결과(길이·하드컷 수·프레임 튐 의심·검은 화면·멈춤), 프롬프트, 담은 샷의 콘티와 함께
    검수용 이미지를 준다: 구간마다 [보낸 앵커 / 구간 첫 프레임]을 위아래로 붙인 것, 구간 중간 프레임, 튐 의심 자리의 앞뒤 프레임.
    more=true면 구간 끝 프레임과 나머지 튐 의심까지. refresh=true면 다시 검사한다.
    zoom_at(초)과 zoom_region([x, y, w, h], 화면 비율 0~1)을 주면 그 부분만 확대한 이미지 하나를 준다.
    strip_from·strip_to(초)를 주면 그 구간을 strip_fps(기본 4, 최대 24장)로 뽑아 한 장에 붙인 연속 프레임을 준다(zoom_region을 같이 주면 그 부분만)."""
    if strip_from is not None or strip_to is not None:
        start = float(strip_from if strip_from is not None else 0)
        end = float(strip_to if strip_to is not None else start + 2)
        body = {"start": start, "end": end, "fps": strip_fps, "region": zoom_region}
        data = await _call("POST", _path(scene, cut, f"/takes/{take}/strip"), body=body)
        return [data["caption"], Image(path=data["path"])]
    if zoom_at is not None:
        data = await _call("POST", _path(scene, cut, f"/takes/{take}/zoom"), body={"at": zoom_at, "region": zoom_region or [0, 0, 1, 1]})
        return [data["caption"], Image(path=data["path"])]
    data = await _call("GET", _path(scene, cut, f"/takes/{take}/inspect"), params={"refresh": "true" if refresh else None})
    check = data.get("check") or {}
    images = [i for i in check.get("images") or [] if more or not i.get("extra")]
    hidden = len(check.get("images") or []) - len(images)
    summary = {
        "take": f"{data['scene']} {data['cut']} {data['take']}",
        "mode": data.get("mode"),
        "resolution": data.get("resolution"),
        "seconds": data.get("seconds"),
        "video": data.get("video"),
        "check": CHECK_WORD.get(check.get("verdict"), check.get("verdict")),
        "issues": check.get("issues"),
        "notes": check.get("notes"),
        "hard_cuts": check.get("cuts"),
        "segments": [
            {
                "time": f"{s['start']:.1f}~{s['end']:.1f}초",
                "shots": "+".join(s.get("shots") or []),
                "anchor": s.get("anchor_shot"),
                "similarity": s.get("similarity"),
            }
            for s in check.get("segments") or []
        ],
        "conti": data.get("conti"),
        "prompt_en": data.get("prompt_en"),
        "memo": data.get("memo"),
        "previous_review": data.get("review"),
        "more_images": f"{hidden}장 더 (more=true)" if hidden else None,
        "guide": INSPECT_GUIDE,
    }
    content: list[Any] = [_out(summary)]
    for image in images:
        content += [image["caption"], Image(path=image["path"])]
    return content


@mcp.tool(structured_output=False)
async def review_take(
    scene: str,
    cut: int,
    take: str,
    pick: bool | None = None,
    shots: list[str] | None = None,
    memo: str | None = None,
    verdict: str = "",
    notes: str = "",
    revision: str = "",
    author: str = "",
) -> str:
    """테이크를 채택(pick=true)하거나 채택을 풀고(pick=false), 작업자 메모(memo)를 남긴다.
    한 컷에서 쓰는 샷이 겹치지 않는 테이크는 함께 채택된다(샷 A만 담은 T1과 샷 B만 담은 T2). 같은 샷을 쓰는 채택본은 겹친 샷만 내주고
    나머지 샷으로 남는다(T1(A~D) 채택 뒤 T2(A) 채택 → T1은 B~D만). shots로 이 테이크에서 쓸 샷을 정할 수 있다(내보낼 때 나머지는 잘라 냄).
    verdict(ok | check | problem)를 주면 검수 기록을 남긴다(메모와 따로 저장, 앱에 표시): notes에는 무엇이 몇 초에 왜 문제인지,
    revision에는 다음 생성 때 쓸 수정 요청 초안, author에는 자신의 이름(claude 등). 채택은 작업자가 정하므로 사용자가 말할 때만 pick한다."""
    data = None
    if verdict:
        data = await _call("PUT", _path(scene, cut, f"/takes/{take}/review"), body={"verdict": verdict, "notes": notes, "revision": revision, "by": author})
    if memo is not None:
        data = await _call("PUT", _path(scene, cut, f"/takes/{take}/memo"), body={"text": memo})
    if pick is not None:
        data = await _call("PUT", _path(scene, cut, "/pick"), body={"take": take, "on": bool(pick), **({"shots": shots} if shots else {})})
    if data is None:
        raise ValueError("pick, memo, verdict 중 하나를 주세요.")
    return _dump(_cut_view(data))


@mcp.tool(structured_output=False)
async def export_scene(scene: str, joined: bool = False, include_unpicked: bool = False, package: bool = False) -> str:
    """씬의 채택본을 컷 순서대로 한 폴더(<작업 폴더>/exports/<씬>)에 <씬>_C##.mp4로 모으고, 그 순서로 놓은 프리미어 시퀀스 XML(<씬>.xml)도 쓴다.
    이름이 고정이라 채택을 바꾸고 다시 부르면 같은 파일이 바뀐다. joined=true면 한 파일로 이은 확인용 영상(<씬>_joined.mp4)도 만든다(ffmpeg 필요).
    package=true면 편집자에게 넘길 <씬>_편집용.zip(합본 + clips 폴더의 개별 클립 + XML)을 만든다(joined도 켜짐).
    include_unpicked=true면 채택 전인 컷은 최신 테이크를 넣는다. 크레딧은 쓰지 않는다."""
    data = await _call("POST", f"/api/scenes/{scene}/export", body={"joined": joined, "include_unpicked": include_unpicked, "package": package})
    return _out(
        {
            "folder": data["folder"],
            "files": [f"{f['name']} ({f['take']}{'' if f['picked'] else ', 채택 전'})" for f in data["files"]],
            "skipped_cuts": data["skipped"],
            "joined": data["joined"],
            "join_error": data["join_error"],
            "premiere_xml": data["xml"],
            "package": data["package"],
        }
    )


@mcp.tool(structured_output=False)
async def get_log(day: str = "", scene: str = "", status: str = "", query: str = "") -> str:
    """생성 기록과 크레딧 합계. day: YYYY-MM-DD, status: picked | done | failed | running, query: 프롬프트 검색어."""
    data = await _call("GET", "/api/log", params={"day": day, "scene": scene, "status": status, "query": query})
    return _out({"summary": data["summary"], "rows": data["rows"][:40], "more": max(0, len(data["rows"]) - 40)})


@mcp.tool(structured_output=False)
async def settings(changes: dict | None = None) -> str:
    """환경설정을 본다. changes를 주면 바꾼다. 키: cli(claude|codex|gemini), models{cli:모델}, efforts{cli:effort_options 중 하나}, skills{i2v,v2v},
    default_resolution, daily_credit_limit, mk_url, d3d_url, work_dir, morphic_project_id+morphic_project_name.
    Morphic 프로젝트 변경은 바로 반영되지 않고, 작업자가 앱에서 확정해야 한다."""
    if changes:
        data = await _call("PUT", "/api/settings", params={"from_agent": "true"}, body=changes)
    else:
        data = await _call("GET", "/api/settings")
    clis = await _call("GET", "/api/clis")
    data["installed_clis"] = {c["id"]: (c["version"] or "설치됨") if c["installed"] else "없음" for c in clis["clis"]}
    data["effort_options"] = {c["id"]: c["efforts"] for c in clis["clis"]}
    # 고르기 쉬운 모델 이름. 이 목록 밖의 이름도 넣을 수 있다.
    data["model_options"] = {c["id"]: [m["value"] for m in c.get("models", [])] for c in clis["clis"]}
    return _out(data)


@mcp.tool(structured_output=False)
async def morphic_projects(query: str = "") -> str:
    """Morphic 프로젝트를 이름으로 찾는다. 조직 전체가 나오므로 작업자 본인 것만 고르게 한다. 로그인이 안 돼 있으면 morphic_login."""
    return _out(await _call("GET", "/api/morphic/projects", params={"query": query}))


LOGIN_POLL_S = 2.0


def _login_result(state: dict[str, Any], started: bool) -> dict[str, Any]:
    if state.get("logged_in"):
        return {"logged_in": True, "message": "Morphic 로그인됨" + ("" if started else " (이미 돼 있었음)")}
    if state.get("login_in_progress"):
        return {
            "logged_in": False,
            "waiting": True,
            "message": "작업자 브라우저에 Morphic 로그인 화면을 띄웠다. 작업자가 로그인·승인을 마치면 끝난다. 다시 부르면 이어서 기다린다.",
            "login_url": state.get("login_url"),  # 창이 안 떴으면 이 주소를 작업자에게 준다
        }
    return {"logged_in": False, "waiting": False, "error": state.get("login_error") or "로그인이 끝나지 않았다. 작업자에게 확인하고 다시 부른다."}


@mcp.tool(structured_output=False)
async def morphic_login(seconds: int = WAIT_MAX_S) -> str:
    """Morphic 로그인. 이미 돼 있으면 아무것도 하지 않는다. 아니면 작업자 브라우저에 Morphic 로그인·승인 화면을 띄우고 최대 seconds초(≤50) 기다린다.
    로그인과 승인은 작업자가 직접 한다(계정 정보를 대신 넣지 않는다). waiting=true면 작업자에게 브라우저에서 마치라고 알리고 다시 불러 기다린다."""
    state = await _call("GET", "/api/morphic/status")
    if state.get("logged_in"):
        return _out(_login_result(state, started=False))
    if not state.get("login_in_progress"):  # 진행 중이면 새로 시작하지 않고 그 로그인을 기다린다
        state = await _call("POST", "/api/morphic/login")
    limit = max(0, min(int(seconds), WAIT_MAX_S))
    started = time.monotonic()
    while state.get("login_in_progress") and not state.get("logged_in") and time.monotonic() - started < limit:
        await asyncio.sleep(LOGIN_POLL_S)
        state = await _call("GET", "/api/morphic/status")
    return _out(_login_result(state, started=True))


@mcp.tool(structured_output=False)
async def open_app(scene: str = "", cut: int | None = None, page: str = "") -> str:
    """작업자 브라우저에 앱 화면을 연다. scene과 cut을 주면 그 컷, page는 log | settings | reel(scene의 컷을 이어 보는 화면)."""
    await (await _client()).aclose()
    target = f"{_base}/"
    if page in ("log", "settings"):
        target += f"#/{page}"
    elif page == "reel" and scene:
        target += f"#/reel/{scene}"
    elif scene and cut is not None:
        target += f"#/cut/{scene}/{cut}"
    elif scene:
        target += f"#/scene/{scene}"
    webbrowser.open(target)
    return _out({"opened": target})


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
