# SHADOW Helper - 에이전트 안내

이 레포는 작업자 PC마다 따로 도는 로컬 앱이다(README 첫 부분 참고). 작업자는 대부분 개발을 모른다.
작업자를 도울 때는 명령어를 직접 쳐 보라고 하지 말고 대신 실행하고, 결과와 다음 할 일을 쉬운 말로 알려 준다.

## "설치해 줘"

1. 레포가 아직 없으면 받는다. 위치는 사용자가 따로 말하지 않으면 `%USERPROFILE%\shadow-helper`.
   OneDrive로 동기화되는 폴더(문서·바탕화면 등)는 피한다(.venv가 동기화되어 느려지고 깨진다).
   ```powershell
   git clone <사용자가 준 주소> "$env:USERPROFILE\shadow-helper"
   ```
   - git이 없으면 먼저 `winget install --id Git.Git -e --silent --accept-source-agreements --accept-package-agreements`를 실행하고, 새 PATH를 읽은 뒤 다시 한다.
2. 레포 폴더에서 설치 스크립트를 실행한다. 프로그램을 내려받느라 10분 넘게 걸릴 수 있으니 시간 제한을 넉넉히(최대) 둔다.
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
   ```
   - 기본은 Claude Code만 설치한다. 사용자가 ChatGPT·Codex도 쓴다고 하면 `-Clis claude,codex`, Codex만 쓰면 `-Clis codex`.
   - 여러 번 실행해도 된다. 이미 있는 것은 건너뛴다.
3. 출력에 `[실패]` 줄이 있으면 원인을 찾아 고치고 다시 실행한다. 끝 코드 0이면 모두 된 것이다.
4. 마지막의 `[직접 할 일]`을 번호 그대로, 쉬운 말로 전한다. 로그인(Claude Code, Codex, Morphic)은 사용자가 직접 한다.
   Morphic 로그인은 데스크톱 앱을 껐다 켠 뒤 새 세션에서 "Morphic 로그인해 줘"라고 하면 `morphic_login` 도구가 브라우저에 로그인 화면을 띄워 준다고도 알려 준다
   (설치한 세션에서는 MCP 도구가 아직 보이지 않는다).

설치 스크립트가 하는 일: Git·uv·ffmpeg 설치, CLI 설치, `uv sync`, 보호 마스크 모델 받기, Claude Code·Codex에 `shadow-helper` MCP를 사용자 범위로 연결,
바탕화면 바로가기, 팀 폴더와 사내 서버 확인. 데스크톱 앱의 채팅 쪽 설정(claude_desktop_config.json)은 건드리지 않는다.

사내 서버 주소와 프롬프트 스킬은 레포에 없고 사내 공유 드라이브의 팀 폴더(`H:\BRS\RND\agent\shadow-helper`)에 있다(README "팀 폴더와 사내 서버 주소").
팀 폴더가 보이지 않는다는 `[직접 할 일]`이 나오면, 사내 공유 드라이브(H:)를 연결한 뒤 앱을 다시 켜면 된다고 전한다. 레포에 서버 주소나 스킬을 써 넣지 않는다.

## "업데이트해 줘"

레포 폴더에서:
```powershell
git pull
```
```powershell
uv sync
```
그다음 바탕화면의 "SHADOW Helper"(또는 `run.bat`)를 다시 켜라고 안내한다. 켜져 있던 앱은 run.bat이 알아서 끄고 다시 켠다.
`git pull`이 작업자의 로컬 수정과 충돌하면 임의로 지우지 말고 사용자에게 알린다.

## 앱 일을 시킬 때

`shadow-helper` MCP 도구를 쓴다(`status`부터, 순서는 MCP 서버의 안내문을 따른다). 도구가 보이지 않으면
설치 스크립트를 다시 실행하고, Claude 데스크톱 앱을 완전히 껐다 켠 뒤 Code 탭에서 새 세션을 열라고 안내한다.
`status`에서 Morphic이 로그인 필요로 나오면 `morphic_login`으로 로그인 화면을 띄우고, 브라우저에서 로그인·승인을 마쳐 달라고 한 뒤 기다린다.

## 개발할 때

README의 "개발" 부분을 본다. 테스트는 `uv run pytest`.
