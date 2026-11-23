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


def build_command(
    cli: str,
    *,
    path: str,
    model: str = "",
    effort: str = "",
    read_dirs: list[Path] | None = None,
    out_file: Path | None = None,
) -> list[str]:
    """화면 없이 한 번 실행하는 명령. 파일은 읽기만 허용한다."""
    read_dirs = [str(d) for d in (read_dirs or [])]
    if cli == "claude":
        cmd = [path, "-p", "--output-format", "json", "--disable-slash-commands"]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        cmd += ["--allowedTools", "Read,Glob,Grep"]
        if read_dirs:
            cmd += ["--add-dir", *read_dirs]
        return cmd
    if cli == "codex":
        cmd = [path, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral"]
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={effort}"]
        for directory in read_dirs:
            cmd += ["--add-dir", directory]
        if out_file:
            cmd += ["-o", str(out_file)]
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
        return stdout.strip()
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
) -> RunResult:
    path = find(cli)
    if not path:
        raise CliError(f"{NAMES.get(cli, cli)}가 설치되어 있지 않습니다. 설치: {INSTALL_HINT.get(cli, '')}")
    out_file: Path | None = None
    tmp_dir = None
    if cli == "codex":
        tmp_dir = tempfile.TemporaryDirectory(prefix="shadow-helper-")
        out_file = Path(tmp_dir.name) / "last-message.txt"
    cmd = build_command(cli, path=path, model=model, effort=effort, read_dirs=read_dirs, out_file=out_file)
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
        return RunResult(text=text, elapsed_s=round(elapsed, 1), command=cmd)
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
