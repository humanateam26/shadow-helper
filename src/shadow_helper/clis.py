"""이 PC에 설치된 에이전트 CLI를 찾고, 화면 없이 실행한다.

프롬프트 본문은 항상 표준 입력으로 넘긴다. 명령줄 인자에는 고정 옵션과 경로만 둔다.
(Windows의 .cmd 래퍼를 거치면 긴 한글 문장의 따옴표 처리가 깨질 수 있다.)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

NAMES = {"claude": "Claude Code", "codex": "Codex CLI", "gemini": "Gemini CLI"}
# 화면 없는 실행에서도 앞 대화를 이어 갈 수 있는 CLI. Gemini는 매번 새로 실행한다.
RESUMABLE = ("claude", "codex")
INSTALL_HINT = {
    "claude": "npm install -g @anthropic-ai/claude-code",
    "codex": "npm install -g @openai/codex",
    "gemini": "npm install -g @google/gemini-cli",
}


class CliError(RuntimeError):
    pass


@dataclass
class RunResult:
    text: str
    elapsed_s: float
    command: list[str]
    session: str | None = None  # 이어 갈 수 있는 대화의 ID (Claude Code: session_id, Codex: thread_id)
    context_tokens: int = 0  # 실행이 끝난 뒤 대화의 크기 (Claude Code만. 모르면 0)
    context_window: int = 0  # 그 모델이 담을 수 있는 대화 크기 (Claude Code만. 모르면 0)


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def find(cli: str) -> str | None:
    return shutil.which(cli)


def detect_one(cli: str) -> dict:
    path = find(cli)
    info = {
        "id": cli,
        "name": NAMES[cli],
        "installed": bool(path),
        "path": path or "",
        "version": "",
        "install_hint": INSTALL_HINT[cli],
    }
    if not path:
        return info
    try:
        done = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            stdin=subprocess.DEVNULL,
            creationflags=_creation_flags(),
        )
        lines = (done.stdout or done.stderr or "").strip().splitlines()
        info["version"] = lines[0].strip() if lines else ""
    except (OSError, subprocess.TimeoutExpired) as error:
        info["version"] = ""
        info["error"] = f"버전 확인 실패: {error}"
    return info


def detect_all() -> list[dict]:
    with ThreadPoolExecutor(max_workers=len(NAMES)) as pool:
        return list(pool.map(detect_one, NAMES))


# 환경설정의 모델 선택 상자에 보일 목록. 목록에 없는 모델은 화면에서 직접 입력한다.
# Claude Code: 별칭(opus 등)은 그 계열의 최신 모델을 따라간다. 전체 이름은 2026-11 기준.
# Gemini CLI: 0.35.3의 gemini-cli-core config/models.js에 있는 별칭과 모델 이름.
STATIC_MODELS = {
    "claude": [
        ("opus", "opus (최신 Opus)"),
        ("sonnet", "sonnet (최신 Sonnet)"),
        ("haiku", "haiku (최신 Haiku)"),
        ("claude-fable-5-2", "Fable 5.2"),
        ("claude-opus-5-5", "Opus 5.5"),
        ("claude-sonnet-5-5", "Sonnet 5.5"),
        ("claude-haiku-5-5", "Haiku 5.5"),
    ],
    "gemini": [
        ("auto", "auto (자동 선택)"),
        ("pro", "pro"),
        ("flash", "flash"),
        ("flash-lite", "flash-lite"),
        ("gemini-3.1-pro-preview", "Gemini 3.1 Pro (preview)"),
        ("gemini-3-flash-preview", "Gemini 3 Flash (preview)"),
        ("gemini-2.5-pro", "Gemini 2.5 Pro"),
        ("gemini-2.5-flash", "Gemini 2.5 Flash"),
    ],
}


def _codex_models() -> list[tuple[str, str]]:
    """Codex가 받아 둔 모델 목록(~/.codex/models_cache.json)에서 Codex 화면에 보이는 모델만 읽는다.

    Codex를 한 번도 실행하지 않았거나 파일 형식이 바뀌었으면 빈 목록(화면에서 직접 입력).
    """
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        data = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    models = data.get("models") if isinstance(data, dict) else None
    found = []
    for item in models if isinstance(models, list) else []:
        if not isinstance(item, dict) or not item.get("slug") or item.get("visibility") != "list":
            continue
        found.append((str(item["slug"]), str(item.get("display_name") or item["slug"])))
    return found


def model_options(cli: str) -> list[dict]:
    pairs = _codex_models() if cli == "codex" else STATIC_MODELS.get(cli, [])
    return [{"value": value, "label": label} for value, label in pairs]


def build_command(
    cli: str,
    *,
    path: str,
    model: str = "",
    effort: str = "",
    read_dirs: list[Path] | None = None,
    out_file: Path | None = None,
    session: str | None = None,
    images: list[Path] | None = None,
) -> list[str]:
    """화면 없이 한 번 실행하는 명령. 파일은 읽기만 허용한다.

    session을 주면 그 대화를 이어 간다. 이어 갈 때는 처음 시작할 때 준 읽기 권한(read_dirs, 읽기 전용)이 그대로 쓰인다
    (Codex의 `exec resume`은 그 옵션을 받지 않는다). images는 Codex에만 직접 붙인다. Claude Code는 요청문의 경로를 보고 연다.
    """
    read_dirs = [str(d) for d in (read_dirs or [])]
    if cli == "claude":
        cmd = [path, "-p", "--output-format", "json", "--disable-slash-commands"]
        if session:
            cmd += ["--resume", session]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        cmd += ["--allowedTools", "Read,Glob,Grep"]
        if read_dirs:
            cmd += ["--add-dir", *read_dirs]
        return cmd
    if cli == "codex":
        # --json: 대화 ID(thread_id)를 받으려고 쓴다. 답은 -o 파일에서 읽는다.
        cmd = [path, "exec", "resume"] if session else [path, "exec", "--sandbox", "read-only"]
        cmd += ["--skip-git-repo-check", "--json"]
        for image in images or []:
            # 이미지마다 -i를 하나씩 쓴다. `exec`의 -i는 값을 여러 개 받지만 `exec resume`의 -i는 하나만 받는다
            # (codex-cli 0.172.0. 한 -i에 여러 개를 주면 resume이 "unexpected argument"로 실패했다).
            cmd += ["-i", str(image)]
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={effort}"]
        if not session:
            for directory in read_dirs:
                cmd += ["--add-dir", directory]
        if out_file:
            cmd += ["-o", str(out_file)]
        if session:
            cmd += [session]
        cmd += ["-"]  # 지시문은 표준 입력에서 읽는다
        return cmd
    if cli == "gemini":
        cmd = [path, "--approval-mode", "plan", "-o", "json"]
        if model:
            cmd += ["-m", model]
        for directory in read_dirs:
            cmd += ["--include-directories", directory]
        cmd += ["-p", "Follow the instructions given on stdin."]
        return cmd
    raise CliError(f"알 수 없는 CLI입니다: {cli}")


def preview_command(cli: str, model: str = "", effort: str = "") -> str:
    """환경설정 화면에 보여 줄 명령 요약."""
    cmd = build_command(cli, path=cli, model=model, effort=effort, out_file=Path("[결과 파일]") if cli == "codex" else None)
    return " ".join(cmd)


def _session_info(cli: str, stdout: str) -> tuple[str | None, int, int]:
    """실행 결과에서 (대화 ID, 끝난 뒤 대화 크기, 모델의 대화 한도)를 꺼낸다. 크기와 한도는 Claude Code만 준다.

    Claude Code의 usage.iterations는 이번 실행의 API 호출마다 하나씩이다. 마지막 호출이 읽은 양(입력 + 캐시 읽기 +
    캐시 쓰기)에 그 답을 더하면 지금 대화의 크기다. 실행 전체의 합을 쓰면 생각(thinking)까지 겹쳐 세어 크게 나온다.
    """
    if cli == "claude":
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return None, 0, 0
        if not isinstance(data, dict):
            return None, 0, 0
        usage = data.get("usage") or {}
        calls = [c for c in usage.get("iterations") or [] if isinstance(c, dict)]
        last = calls[-1] if calls else {}
        size = sum(int(last.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
        windows = [int(m.get("contextWindow") or 0) for m in (data.get("modelUsage") or {}).values() if isinstance(m, dict)]
        return data.get("session_id"), size, max(windows or [0])
    if cli == "codex":
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "thread.started" and event.get("thread_id"):
                return str(event["thread_id"]), 0, 0
    return None, 0, 0


def _codex_context(thread_id: str) -> tuple[int, int]:
    """Codex 대화 기록 파일에서 (지금 대화 크기, Codex가 적용한 대화 한도)를 읽는다. 못 찾으면 (0, 0).

    `exec --json`의 사용량에는 대화 한도가 없다. 대화마다 남는 기록 파일(~/.codex/sessions/…/rollout-…-<thread>.jsonl)의
    token_count 이벤트에 마지막 호출의 크기(last_token_usage)와 model_context_window가 있다.
    2026-11-24 이 PC: gpt-6.1-terra의 한도는 475,000(API 문서의 105만보다 작다. Codex가 정한 값이다).
    """
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    files = sorted((home / "sessions").glob(f"*/*/*/rollout-*{thread_id}.jsonl")) if (home / "sessions").is_dir() else []
    if not files:
        return 0, 0
    try:
        lines = files[-1].read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0, 0
    for line in reversed(lines):
        if '"token_count"' not in line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else event
        info = payload.get("info") if isinstance(payload, dict) else None
        if isinstance(info, dict) and info.get("last_token_usage"):
            last = info["last_token_usage"]
            size = int(last.get("total_tokens") or 0) or int(last.get("input_tokens") or 0) + int(last.get("output_tokens") or 0)
            return size, int(info.get("model_context_window") or 0)
    return 0, 0


def _extract(cli: str, stdout: str, out_file: Path | None) -> str:
    if cli == "claude":
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return stdout.strip()
        if isinstance(data, dict):
            if data.get("is_error"):
                raise CliError(str(data.get("result") or "Claude Code가 오류를 반환했습니다."))
            return str(data.get("result") or "").strip()
        return stdout.strip()
    if cli == "codex":
        if out_file and out_file.exists():
            return out_file.read_text(encoding="utf-8", errors="replace").strip()
        # 답 파일이 없으면 --json 이벤트에서 마지막 답을 찾는다.
        last = ""
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            item = event.get("item") if isinstance(event, dict) else None
            if isinstance(item, dict) and item.get("type") == "agent_message" and item.get("text"):
                last = str(item["text"])
        return last.strip()
    if cli == "gemini":
        start = stdout.find("{")
        try:
            data = json.loads(stdout[start:]) if start >= 0 else None
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            if data.get("error"):
                raise CliError(str(data["error"]))
            return str(data.get("response") or "").strip()
        return stdout.strip()
    return stdout.strip()


def _kill_tree(process: subprocess.Popen) -> None:
    """프로세스와 그 자식까지 끝낸다. npm이 설치한 CLI는 .cmd → node로 이어져, 부모만 끝내면 node가 남는다."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            creationflags=_creation_flags(),
            check=False,
        )
    else:
        process.kill()


HOST_SESSION_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PREVIEW_")
HOST_SESSION_NAMES = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", "ANTHROPIC_BASE_URL")


def cli_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """CLI에 넘길 환경 변수.

    이 앱이 에이전트 세션 안에서 켜졌으면(MCP 어댑터가 자동으로 켠 경우) 그 세션의 내부 변수가 딸려 온다.
    그대로 넘기면 작업자 PC의 CLI가 자기 로그인 대신 그 세션의 연결 정보를 써서 인증에 실패한다.
    세션 안일 때만 그 변수들을 뺀다. 작업자가 직접 설정한 값(API 키 등)은 건드리지 않는다.
    """
    env = dict(os.environ if env is None else env)
    if "CLAUDECODE" not in env and "CLAUDE_CODE_ENTRYPOINT" not in env:
        return env
    return {k: v for k, v in env.items() if k not in HOST_SESSION_NAMES and not k.startswith(HOST_SESSION_PREFIXES)}


def _run_process(cmd: list[str], prompt: str, cwd: Path | None, timeout_s: int) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        cmd,
        env=cli_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd else None,
        creationflags=_creation_flags(),
    )
    try:
        out, err = process.communicate(prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(cmd, process.returncode, out, err)


def run(
    cli: str,
    prompt: str,
    *,
    model: str = "",
    effort: str = "",
    cwd: Path | None = None,
    read_dirs: list[Path] | None = None,
    timeout_s: int = 1800,
    session: str | None = None,
    images: list[Path] | None = None,
) -> RunResult:
    if cli not in RESUMABLE:
        session = None
    path = find(cli)
    if not path:
        raise CliError(f"{NAMES.get(cli, cli)}가 설치되어 있지 않습니다. 설치: {INSTALL_HINT.get(cli, '')}")
    out_file: Path | None = None
    tmp_dir = None
    if cli == "codex":
        tmp_dir = tempfile.TemporaryDirectory(prefix="shadow-helper-")
        out_file = Path(tmp_dir.name) / "last-message.txt"
    cmd = build_command(cli, path=path, model=model, effort=effort, read_dirs=read_dirs, out_file=out_file, session=session, images=images)
    started = time.monotonic()
    try:
        done = _run_process(cmd, prompt, cwd, timeout_s)
        elapsed = time.monotonic() - started
        if done.returncode != 0 and not (done.stdout or "").strip():
            tail = (done.stderr or "").strip()[-600:]
            raise CliError(f"{NAMES[cli]} 실행 실패 (종료 코드 {done.returncode}): {tail}")
        text = _extract(cli, done.stdout or "", out_file)
        if not text:
            tail = (done.stderr or "").strip()[-600:]
            raise CliError(f"{NAMES[cli]}가 빈 결과를 반환했습니다. {tail}")
        new_session, size, window = _session_info(cli, done.stdout or "")
        if cli == "codex" and (new_session or session):
            size, window = _codex_context(new_session or session)
        return RunResult(
            text=text, elapsed_s=round(elapsed, 1), command=cmd, session=new_session or session, context_tokens=size, context_window=window
        )
    except subprocess.TimeoutExpired as error:
        raise CliError(f"{NAMES[cli]}가 {timeout_s}초 안에 끝나지 않았습니다. 터미널에서 `{cli}`를 한 번 실행해 로그인 상태를 확인해 주세요.") from error
    finally:
        if tmp_dir:
            tmp_dir.cleanup()


def test(cli: str, model: str = "", effort: str = "") -> dict:
    """로그인까지 되어 있는지 확인하는 짧은 실행."""
    try:
        result = run(cli, "Reply with exactly the word OK and nothing else.", model=model, effort=effort, timeout_s=180)
    except CliError as error:
        return {"ok": False, "message": str(error)}
    ok = "OK" in result.text.upper()
    return {"ok": ok, "message": f"응답 확인 · {result.elapsed_s}초" if ok else f"예상과 다른 응답: {result.text[:120]}"}
