"""로컬 서버. 앱 화면과 에이전트용 MCP 어댑터가 모두 이 REST API를 부른다.

이 PC 안에서만 받는다(127.0.0.1). 다른 웹 페이지가 브라우저를 통해 몰래 부르지 못하게
Host와 Origin도 확인한다. 크레딧을 쓰는 요청이 있기 때문이다.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from . import APP_NAME, __version__, paths
from .service import Service, ServiceError


def _open_folder(folder) -> None:
    """작업자 본인의 작업 폴더를 탐색기로 연다."""
    if os.name == "nt":
        os.startfile(str(folder))  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", str(folder)])  # noqa: S603, S607


class PrepBody(BaseModel):
    operation: str
    input_id: str
    options: dict[str, Any] | None = None


class ProtectBody(BaseModel):
    auto: list[str] | None = None
    redo: bool = False
    props: list[list[float]] | None = None
    boxes: list[list[float]] | None = None
    drop: list[int] | None = None
    clear: bool = False


class DraftRunBody(BaseModel):
    instruction: str = ""
    base_version: int | None = None
    base_take: str | None = None
    seconds: int | None = None
    fresh: bool = False
    new_conversation: bool = False
    # 이번 초안만 쓸 모델·effort. None이면 환경설정, 빈 문자열이면 CLI 기본값.
    model: str | None = None
    effort: str | None = None


class ScenarioBody(BaseModel):
    text: str


class DraftSaveBody(BaseModel):
    prompt_en: str
    prompt_ko: str = ""
    instruction: str = ""
    source: str = "manual"
    base_version: int | None = None
    base_take: str | None = None
    seconds: int | None = None
    note: str = ""
    author: str = ""


class GenerateBody(BaseModel):
    # 크레딧을 쓰는 요청이라 모르는 필드(예: draft_mode 대신 draft)를 조용히 무시하지 않고 거절한다.
    model_config = ConfigDict(extra="forbid")

    confirmed_credits: int | None = None
    draft_version: int | None = None
    resolution: str | None = None
    seconds: int | None = None
    force_refs: bool = False
    draft_mode: bool = False


class FinalizeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed_credits: int | None = None


class ImportShotBody(BaseModel):
    from_cut: int | str
    from_shot: str
    replace: str | None = None
    position: int | None = None


class ShotsBody(BaseModel):
    order: list[str] | None = None
    use: dict[str, bool] | None = None
    remove: str | None = None
    add: str | None = None
    note: str = ""


class ExportBody(BaseModel):
    joined: bool = False
    include_unpicked: bool = False
    package: bool = False


class RevalidatedStatic(StaticFiles):
    """화면 파일(app.js, styles.css)을 쓸 때마다 바뀌었는지 묻게 한다(바뀌지 않았으면 304라 가볍다).

    캐시 지시가 없으면 브라우저가 옛 파일을 한동안 그대로 써서, 업데이트 뒤 새 app.js에 옛 styles.css가 붙기도 했다(2026-12-09).
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class ZoomBody(BaseModel):
    at: float
    region: list[float]  # x, y, w, h (화면 비율 0~1)


class StripBody(BaseModel):
    start: float
    end: float
    fps: float = 4
    region: list[float] | None = None  # x, y, w, h (화면 비율 0~1)


class ReviewBody(BaseModel):
    verdict: str = ""  # ok · check · problem, 빈 값이면 지움
    notes: str = ""
    revision: str = ""  # 수정 요청 초안(다음 생성 때 save_draft의 instruction으로 쓸 글)
    by: str = ""


class PathBody(BaseModel):
    kind: str
    path: str
    shot: str | None = None
    character_id: str | None = None


def quiet_connection_resets(loop: asyncio.AbstractEventLoop) -> None:
    """Windows에서 브라우저가 연결을 먼저 끊으면(탭 닫기, 새로고침) asyncio가 ConnectionResetError(10054)를
    "Exception in callback _ProactorBasePipeTransport._call_connection_lost" 로그로 남긴다. 앱 동작과 관계없는
    잡음이라 그 경우만 조용히 넘기고, 나머지 오류는 원래대로 남긴다."""
    default = loop.get_exception_handler()

    def handler(current: asyncio.AbstractEventLoop, context: dict) -> None:
        error = context.get("exception")
        if isinstance(error, ConnectionResetError) and "_call_connection_lost" in str(context.get("handle") or context.get("message") or ""):
            return
        if default is not None:
            default(current, context)
        else:
            current.default_exception_handler(context)

    loop.set_exception_handler(handler)


def create_app(service: Service) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        quiet_connection_resets(asyncio.get_running_loop())
        await service.resume_pending()
        yield

    app = FastAPI(title=APP_NAME, version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
    allowed_hosts = {f"127.0.0.1:{service.port}", f"localhost:{service.port}", "testserver"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse({"detail": "이 PC에서만 열 수 있습니다."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
            if origin not in {f"http://{h}" for h in allowed_hosts}:
                return JSONResponse({"detail": "다른 사이트에서 온 요청은 받지 않습니다."}, status_code=403)
        return await call_next(request)

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, error: ServiceError):
        return JSONResponse({"detail": str(error), **error.extra}, status_code=error.status)

    # 화면 공통 ---------------------------------------------------------------
    @app.get("/api/header")
    async def header():
        return service.header()

    @app.get("/api/activities")
    async def activities():
        return service.activities()[:30]

    # 씬과 컷 ----------------------------------------------------------------
    @app.get("/api/scenes")
    async def scenes():
        return await service.scenes()

    @app.get("/api/scenes/{scene}/cuts")
    async def cuts(scene: str):
        return await service.cuts(scene)

    @app.get("/api/scenes/{scene}/shots")
    async def scene_shots(scene: str):
        return await service.scene_shots(scene)

    @app.get("/api/scenes/{scene}/cuts/{cut}/thumb")
    async def shot_thumb(scene: str, cut: str, shot: str):
        return FileResponse(await service.shot_thumb(scene, cut, shot), headers={"Cache-Control": "max-age=300"})

    @app.get("/api/scenes/{scene}/scenario")
    async def scene_scenario(scene: str, text: bool = False):
        return service.scene_scenario(scene, with_text=text)

    @app.put("/api/scenes/{scene}/scenario")
    async def scene_scenario_set(scene: str, body: ScenarioBody):
        return service.set_scene_scenario(scene, body.text)

    @app.delete("/api/scenes/{scene}/scenario")
    async def scene_scenario_clear(scene: str):
        return service.clear_scene_scenario(scene)

    @app.get("/api/scenes/{scene}/reel")
    async def reel(scene: str):
        return service.reel(scene)

    @app.post("/api/scenes/{scene}/export")
    async def export_scene(scene: str, body: ExportBody):
        # 파일 복사와 ffmpeg 실행이 있어 다른 요청을 막지 않게 따로 돌린다.
        return await asyncio.to_thread(service.export_scene, scene, joined=body.joined, include_unpicked=body.include_unpicked, package=body.package)

    @app.post("/api/scenes/{scene}/export/open-folder")
    async def open_export_folder(scene: str):
        folder = service.export_dir(scene)
        if not folder.is_dir():
            raise ServiceError("아직 내보낸 적이 없습니다.", 404)
        _open_folder(folder)
        return {"opened": str(folder)}

    @app.get("/api/cuts/{scene}/{cut}")
    async def cut(scene: str, cut: str):
        return service.cut(scene, cut)

    @app.get("/api/cuts/{scene}/{cut}/conversation")
    async def cut_conversation(scene: str, cut: str):
        return service.conversation(scene, cut)

    @app.delete("/api/cuts/{scene}/{cut}/conversation")
    async def cut_conversation_reset(scene: str, cut: str):
        return service.reset_conversation(scene, cut)

    @app.post("/api/cuts/{scene}/{cut}/materials")
    async def materials(scene: str, cut: str):
        return await service.fetch_materials(scene, cut)

    @app.post("/api/cuts/{scene}/{cut}/files")
    async def add_file(scene: str, cut: str, kind: str = Form(...), file: UploadFile = File(...), shot: str | None = Form(None), character_id: str | None = Form(None)):
        content = await file.read()
        return service.add_file(scene, cut, kind=kind, filename=file.filename or "upload", content=content, shot=shot, character_id=character_id)

    @app.post("/api/cuts/{scene}/{cut}/paths")
    async def add_path(scene: str, cut: str, body: PathBody):
        return service.add_file(scene, cut, kind=body.kind, filename="", source_path=body.path, shot=body.shot, character_id=body.character_id)

    @app.patch("/api/cuts/{scene}/{cut}/inputs/{input_id}")
    async def patch_input(scene: str, cut: str, input_id: str, body: dict[str, Any]):
        return service.update_input(scene, cut, input_id, use=body.get("use"))

    @app.delete("/api/cuts/{scene}/{cut}/inputs/{input_id}")
    async def delete_input(scene: str, cut: str, input_id: str):
        return service.update_input(scene, cut, input_id, remove=True)

    @app.put("/api/cuts/{scene}/{cut}/mode")
    async def set_mode(scene: str, cut: str, body: dict[str, Any]):
        return service.set_mode(scene, cut, str(body.get("mode", "")))

    @app.post("/api/cuts/{scene}/{cut}/prep")
    async def prep(scene: str, cut: str, body: PrepBody):
        return await service.start_prep(scene, cut, body.operation, body.input_id, body.options)

    @app.post("/api/cuts/{scene}/{cut}/inputs/{input_id}/protect")
    async def protect(scene: str, cut: str, input_id: str, body: ProtectBody):
        return await service.protect_input(scene, cut, input_id, **body.model_dump())

    @app.post("/api/cuts/{scene}/{cut}/drafts/run")
    async def draft_run(scene: str, cut: str, body: DraftRunBody):
        return await service.start_draft(scene, cut, **body.model_dump())

    @app.post("/api/cuts/{scene}/{cut}/drafts")
    async def draft_save(scene: str, cut: str, body: DraftSaveBody):
        return service.save_draft(scene, cut, **body.model_dump())

    @app.get("/api/cuts/{scene}/{cut}/brief")
    async def brief(scene: str, cut: str, instruction: str = "", base_version: int | None = None, seconds: int | None = None):
        return service.brief(scene, cut, instruction=instruction, base_version=base_version, seconds=seconds)

    @app.get("/api/cuts/{scene}/{cut}/estimate")
    async def estimate(scene: str, cut: str, resolution: str | None = None, seconds: int | None = None, draft: bool = False):
        return service.estimate(scene, cut, resolution, seconds, draft=draft)

    @app.get("/api/cuts/{scene}/{cut}/takes/{take}/finalize")
    async def finalize_estimate(scene: str, cut: str, take: str):
        return service.finalize_estimate(scene, cut, take)

    @app.post("/api/cuts/{scene}/{cut}/takes/{take}/finalize")
    async def finalize(scene: str, cut: str, take: str, body: FinalizeBody):
        return await service.start_finalize(scene, cut, take, confirmed_credits=body.confirmed_credits)

    @app.post("/api/cuts/{scene}/{cut}/generate")
    async def generate(scene: str, cut: str, body: GenerateBody):
        return await service.start_generate(scene, cut, **body.model_dump())

    @app.put("/api/cuts/{scene}/{cut}/pick")
    async def pick(scene: str, cut: str, body: dict[str, Any]):
        shots = body.get("shots")
        return service.pick(scene, cut, body.get("take"), bool(body.get("on", True)), [str(x) for x in shots] if isinstance(shots, list) else None)

    @app.post("/api/cuts/{scene}/{cut}/shots/import")
    async def import_shot(scene: str, cut: str, body: ImportShotBody):
        return await service.import_shot(scene, cut, **body.model_dump())

    @app.put("/api/cuts/{scene}/{cut}/shots")
    async def edit_shots(scene: str, cut: str, body: ShotsBody):
        return service.edit_shots(scene, cut, **body.model_dump())

    @app.put("/api/cuts/{scene}/{cut}/takes/{take}/memo")
    async def memo(scene: str, cut: str, take: str, body: dict[str, Any]):
        return service.memo(scene, cut, take, str(body.get("text", "")))

    @app.get("/api/cuts/{scene}/{cut}/takes/{take}/inspect")
    async def inspect_take(scene: str, cut: str, take: str, refresh: bool = False):
        return await asyncio.to_thread(service.inspect_take, scene, cut, take, refresh=refresh)

    @app.post("/api/cuts/{scene}/{cut}/takes/{take}/zoom")
    async def zoom_take(scene: str, cut: str, take: str, body: ZoomBody):
        return await asyncio.to_thread(service.take_zoom, scene, cut, take, body.at, body.region)

    @app.post("/api/cuts/{scene}/{cut}/takes/{take}/strip")
    async def strip_take(scene: str, cut: str, take: str, body: StripBody):
        return await asyncio.to_thread(service.take_strip, scene, cut, take, body.start, body.end, body.fps, body.region)

    @app.put("/api/cuts/{scene}/{cut}/takes/{take}/review")
    async def review_take(scene: str, cut: str, take: str, body: ReviewBody):
        return service.review(scene, cut, take, **body.model_dump())

    @app.post("/api/cuts/{scene}/{cut}/open-folder")
    async def open_folder(scene: str, cut: str):
        folder = service.store.cut_dir(scene, cut)
        folder.mkdir(parents=True, exist_ok=True)
        _open_folder(folder)
        return {"opened": str(folder)}

    @app.get("/api/log")
    async def log(day: str | None = None, scene: str | None = None, status: str | None = None, query: str = ""):
        return service.log(day=day, scene=scene, status=status, query=query)

    # 환경설정 ----------------------------------------------------------------
    @app.get("/api/settings")
    async def get_settings():
        return service.settings.all()

    @app.put("/api/settings")
    async def put_settings(body: dict[str, Any], from_agent: bool = False):
        return service.update_settings(body, from_agent=from_agent)

    @app.post("/api/settings/project/confirm")
    async def confirm_project(body: dict[str, Any]):
        return service.settings.confirm_pending_project(bool(body.get("accept")))

    @app.get("/api/clis")
    async def get_clis(refresh: bool = False):
        return await asyncio.to_thread(service.detect_clis, refresh)

    @app.post("/api/clis/{cli}/test")
    async def test_cli(cli: str):
        return await service.test_cli(cli)

    @app.get("/api/skills")
    async def skills():
        return service.skills()

    @app.get("/api/skills/{name}")
    async def skill(name: str):
        return service.skill(name)

    @app.get("/api/connections")
    async def connections():
        return await service.connections()

    # Morphic ----------------------------------------------------------------
    @app.get("/api/morphic/status")
    async def morphic_status():
        return service.morphic.status()

    @app.post("/api/morphic/login")
    async def morphic_login():
        from .morphic import MorphicError

        try:
            return await service.morphic.start_login()
        except MorphicError as error:
            raise ServiceError(str(error), 409) from error

    @app.post("/api/morphic/logout")
    async def morphic_logout():
        service.morphic.logout()
        return service.morphic.status()

    @app.get("/api/morphic/projects")
    async def morphic_projects(query: str = ""):
        return await service.morphic_projects(query)

    @app.get("/oauth/callback", response_class=HTMLResponse)
    async def oauth_callback(code: str = "", state: str | None = None, error: str | None = None):
        if error or not code:
            return HTMLResponse(_page("Morphic 로그인이 완료되지 않았습니다", f"사유: {error or '승인 코드가 없습니다'}. 앱으로 돌아가 다시 시도해 주세요."), status_code=400)
        accepted = service.morphic.finish_login(code, state)
        if not accepted:
            return HTMLResponse(_page("진행 중인 로그인이 없습니다", "앱의 환경설정에서 로그인을 다시 시작해 주세요."), status_code=400)
        return HTMLResponse(_page("Morphic 로그인 완료", "이 창은 닫아도 됩니다. SHADOW Helper로 돌아가세요."))

    # 파일과 화면 --------------------------------------------------------------
    @app.get("/files/{scene}/{cut}/{path:path}")
    async def files(scene: str, cut: str, path: str):
        try:
            target = service.store.resolve(scene, cut, path)
        except ValueError as error:
            raise ServiceError(str(error), 400) from error
        if not target.is_file():
            raise ServiceError("파일이 없습니다.", 404)
        return FileResponse(target)

    web = paths.web_dir()
    app.mount("/static", RevalidatedStatic(directory=web), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang='ko'><meta charset='utf-8'><title>SHADOW Helper</title>"
        "<body style='margin:0;display:grid;place-items:center;min-height:100vh;background:#131416;color:#ecebe6;"
        "font-family:system-ui,sans-serif'><div style='max-width:420px;padding:24px;text-align:center'>"
        f"<h1 style='font-size:20px'>{title}</h1><p style='color:#a3a8af'>{body}</p></div></body></html>"
    )
