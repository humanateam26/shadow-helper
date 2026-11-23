# SHADOW Helper

Seedance 2.5로 2D 애니메이션 컷을 만드는 작업을 한곳에서 진행하는 로컬 앱입니다.
작업자 PC마다 따로 실행하고, 그 작업자의 계정과 크레딧 한도로 동작합니다.

한 컷의 흐름은 이렇습니다.

1. **자료** — master-keyframe에서 콘티, 앵커샷, 원본 영상, 캐릭터 시트를 가져옵니다.
2. **전처리** — depth-your-3d로 앵커샷 업스케일·노이즈 제거, 프리비즈 영상의 블록아웃 변환을 돌립니다.
3. **프롬프트** — 레포의 스킬(`skills/`)을 이 PC에 설치된 CLI(Claude Code, Codex, Gemini)로 실행해 초안을 만듭니다. 마음에 안 들면 수정 요청을 적어 새 버전을 만듭니다.
4. **생성** — 예상 크레딧을 확인한 뒤 Morphic의 본인 프로젝트에 올려 생성합니다.
5. **채택** — 테이크를 비교해 채택하고 메모를 남깁니다.

이 모든 것을 **앱 화면에서 직접** 하거나, **Claude·ChatGPT(Codex) 같은 에이전트와 대화로** 할 수 있습니다.
둘은 같은 기록을 쓰므로, 대화로 시킨 일이 몇 초 안에 앱 화면에 나타나고 그 반대도 같습니다.

```
앱 화면 (브라우저) ─┐
                    ├─ 로컬 서버 127.0.0.1:8765 ─ master-keyframe (사내망)
에이전트 (MCP) ─────┘        │                  ─ depth-your-3d (사내망)
                             │                  ─ Morphic (본인 계정)
                     작업 폴더의 기록과 영상       ─ 이 PC의 CLI (프롬프트 작성)
```

## 설치와 실행

필요한 것: Windows, [uv](https://docs.astral.sh/uv/), ffmpeg(영상 길이 확인용, 없어도 동작), 그리고 프롬프트를 만들 CLI 하나 이상.

```powershell
git clone https://github.com/cmgeugene/shadow-helper.git
```

```powershell
cd shadow-helper
```

```powershell
uv run shadow-helper
```

`run.bat`을 더블클릭해도 됩니다. 브라우저에 `http://127.0.0.1:8765`가 열립니다.

서비스 없이 화면만 먼저 보고 싶으면 데모 모드로 실행합니다. 예시 씬과 가짜 서비스를 쓰고, 실제 설정·기록·크레딧은 건드리지 않습니다.

```powershell
uv run shadow-helper --demo
```

## 처음 한 번 할 설정

앱의 **환경설정**에서 합니다. 이 PC에만 저장됩니다(`%APPDATA%\shadow-helper\settings.json`).

| 항목 | 설명 |
|---|---|
| Morphic 프로젝트 (필수) | 업로드와 생성 결과가 들어갈 본인 프로젝트. 정하기 전에는 생성할 수 없습니다. 목록에서 고르거나 프로젝트 주소를 붙여 넣습니다. 이름이 아니라 ID로 저장합니다. |
| 프롬프트 CLI | 설치된 CLI와 버전이 표시됩니다. CLI, 모델, effort를 고릅니다. "로그인까지 확인"으로 실제 응답을 시험할 수 있습니다. |
| 스킬 | i2v·v2v에 쓸 스킬. 기본은 `seedance25-i2v`, `seedance25-v2v`. |
| 연결 | 사내 서버에 떠 있는 master-keyframe과 depth-your-3d의 주소, 작업 폴더(기본 `문서\SHADOW-Helper`). 아래 "사내 서버 주소" 참고. |
| 생성 기본값 | 기본 해상도, 하루 크레딧 한도(0이면 없음). |

### 사내 서버 주소

master-keyframe과 depth-your-3d는 작업자 PC가 아니라 사내 서버에서 돌아갑니다. 앱은 그 서버를 사내망으로 부르기만 하고, 작업자 PC에 두 서비스를 설치할 필요는 없습니다. 브라우저로 두 서비스를 열 때 쓰는 주소를 그대로 넣습니다.

| 서비스 | 넣을 주소 | 비고 |
|---|---|---|
| master-keyframe | `http://<서버>:5173` | 화면 주소. 이 포트가 `/api` 요청을 백엔드로 넘겨줍니다. |
| depth-your-3d | `http://<서버>:8003` | 화면과 API가 같은 포트입니다. |

- 캐릭터 시트는 NAS에 있지만 master-keyframe 서버가 읽어서 내려주므로, 작업자 PC가 NAS에 직접 붙을 필요는 없습니다.
- depth-your-3d에는 파일을 올리고 결과를 내려받습니다. 서버가 결과를 24시간 뒤 지우므로 끝난 결과는 바로 작업 폴더로 받아 둡니다.
- 두 서비스 모두 로그인 없이 받는 구조라 앱도 인증 없이 부릅니다. 서버 PC의 방화벽에서 위 포트가 열려 있어야 합니다.
- depth-your-3d의 GPU는 작업자들이 함께 씁니다. 대기 순서는 서버가 정합니다.

## 에이전트와 대화로 쓰기

앱과 같은 일을 하는 MCP 서버가 들어 있습니다. 앱이 꺼져 있으면 알아서 켭니다.
아래에서 `D:\shadow-helper`는 이 레포를 받은 폴더로 바꿉니다.

Claude Code:

```powershell
claude mcp add shadow-helper -- uv run --directory D:\shadow-helper shadow-helper-mcp
```

Codex:

```powershell
codex mcp add shadow-helper -- uv run --directory D:\shadow-helper shadow-helper-mcp
```

Claude 데스크톱 앱 등 설정 파일을 쓰는 곳:

```json
{
  "mcpServers": {
    "shadow-helper": {
      "command": "uv",
      "args": ["run", "--directory", "D:\\shadow-helper", "shadow-helper-mcp"]
    }
  }
}
```

이렇게 말하면 됩니다.

- "S17 컷 3 자료 가져와서 앵커 업스케일하고 프리비즈는 블록아웃으로 바꿔 줘"
- "그 컷 프롬프트 써 줘" → 에이전트가 스킬 파일을 읽고 직접 쓰거나(`get_brief` → `save_draft`), 설정된 CLI에 맡깁니다(`draft_with_cli`)
- "손 동작을 더 빠르게 고쳐 줘" → 새 버전으로 저장되고, 앱에서 바뀐 문장이 표시됩니다
- "720p로 생성해" → 에이전트가 예상 크레딧을 먼저 보여 주고, 동의하면 생성합니다
- "T2 채택하고 메모 남겨 줘"

도구는 19개이고(정의 전체가 약 9천 자), 응답은 필요한 것만 추려 짧게 돌려줍니다.

| 도구 | 하는 일 |
|---|---|
| `status` | 프로젝트, 오늘 크레딧, 진행 중 작업, 연결 상태 |
| `list_scenes`, `list_cuts`, `get_cut` | 씬·컷 목록과 컷 상태 |
| `fetch_materials`, `add_file`, `update_cut` | 자료 가져오기, 이 PC의 파일 등록, 레퍼런스 구성·방식 변경 |
| `prep`, `wait` | 전처리 시작, 진행 중 작업 기다리기 |
| `get_brief`, `save_draft`, `draft_with_cli` | 프롬프트 초안 작성과 수정 |
| `estimate`, `generate` | 예상 크레딧, 생성 |
| `review_take`, `get_log` | 채택·메모, 생성 기록 |
| `settings`, `morphic_projects`, `open_app` | 설정 보기·바꾸기, 프로젝트 찾기, 앱 화면 열기 |

안전장치:

- **생성은 예상 크레딧을 맞게 넣어야만 실행됩니다.** 에이전트가 금액을 확인하지 않고는 부를 수 없습니다. Morphic에도 상한(예상의 115%)을 함께 보냅니다.
- **Morphic 프로젝트는 에이전트가 혼자 바꿀 수 없습니다.** 바꾸려 하면 앱 상단에 확인 띠가 뜨고, 작업자가 눌러야 반영됩니다.
- 서버는 이 PC(127.0.0.1)에서 온 요청만 받고, 다른 웹사이트가 브라우저를 통해 부르는 요청은 거절합니다.

## 프롬프트 수정은 어디서 하나

앱과 대화 어느 쪽에서 해도 같은 **초안 버전 기록**에 쌓입니다.

- 앱: 컷 화면의 "수정 요청"에 적고 "요청대로 고쳐 새 버전 만들기". 직접 고치려면 "직접 고치기".
- 대화: "이 부분 이렇게 고쳐 줘"라고 하면 에이전트가 고친 프롬프트를 새 버전으로 저장합니다.
- 지난 테이크의 프롬프트에서 다시 시작하려면 테이크의 "이 프롬프트를 고쳐 다시 만들기".

버전마다 누가(CLI·에이전트·직접) 무엇을 요청받아 썼는지, 앞 버전에서 어느 문장이 바뀌었는지 남습니다.

## Morphic 연결

Morphic 공식 MCP(`https://mcp.morphic.com/mcp`)를 앱이 직접 부릅니다. 작업자마다 본인 계정으로 로그인합니다.

Morphic 로그인은 앱을 **공개 주소의 JSON 문서(client metadata)** 로 식별합니다. 팀에서 한 번만 준비하면 됩니다.

1. [docs/morphic-client-metadata.example.json](docs/morphic-client-metadata.example.json)을 복사해 `client_id`를 그 파일이 올라갈 주소로 바꿉니다. 주소와 글자 하나까지 같아야 합니다.
2. 누구나 https로 읽을 수 있고 **`Content-Type: application/json`으로 내주는 곳**에 올립니다(회사 웹사이트, GitHub Pages 등). 비밀 정보는 들어 있지 않습니다.
3. 각 작업자가 환경설정의 "Morphic 로그인용 앱 등록 주소"에 그 주소를 넣고 "Morphic 로그인"을 누릅니다.

Morphic이 문서를 거절하는 경우(2026-11-24 확인):

- gist의 raw 주소(`gist.githubusercontent.com`)는 `text/plain`으로 내주기 때문에 거절됩니다.
- 문서 안의 `client_id`가 실제로 읽힌 주소와 다르면 거절됩니다.

지금 올려 둔 문서는 공개 gist이고, 주소는 아래와 같습니다. gist를 JSON 형식으로 내주는 외부 중계 서비스(githack)를 거치므로, 그 서비스가 멈추면 로그인이 안 됩니다. 팀 전체가 쓰기 전에 GitHub Pages나 회사 서버로 옮기는 편이 안전합니다. 주소를 옮기면 작업자마다 한 번 다시 로그인해야 합니다.

```
https://gist.githack.com/cmgeugene/ee4ac253e1dd72cc8382bf88a975e986/raw/shadow-helper-client.json
```

포트를 8765가 아닌 값으로 바꿔 쓰면 문서의 `redirect_uris`도 같이 바꿔야 합니다.

Morphic에 올리는 파일 이름은 `S17_C03_anchor_upscaled_A`처럼 씬·컷이 들어가게 짓습니다. Morphic MCP는 프로젝트까지만 지정할 수 있고 Studio의 "파일"(캔버스 문서) 안에 넣는 기능은 없어서, 씬·컷 구분은 이 이름과 앱의 기록으로 합니다.

## 기록이 쌓이는 곳

모두 이 PC의 작업 폴더에 있습니다. 공유하는 것은 결과물뿐입니다.

```
<작업 폴더>\records\S17\C03\
  cut.json        자료, 초안 버전, 테이크, 채택, 메모
  inputs\         앵커샷, 업스케일본, 블록아웃, 캐릭터 시트
  takes\T1.mp4    생성된 영상
```

## 확인된 것과 아직 안 된 것

확인됨 (자동 테스트 30개 + 데모 모드에서 화면과 MCP로 한 컷을 끝까지 진행):

- 자료 가져오기 → 전처리 → 초안·수정 → 크레딧 확인 → 생성 → 채택·기록의 전체 흐름
- 앱 화면과 MCP 어댑터가 같은 기록을 쓰는 것, MCP가 앱을 자동으로 켜는 것
- 크레딧 계산(Seedance 2.5 단가), 하루 한도, 프로젝트 보호, 재시작 후 이어서 확인

실제 서비스로는 아직 확인하지 못함:

- **CLI로 실제 프롬프트 만들기** — 개발 PC의 Claude Code·Codex는 로그인이 만료돼 401을 돌려줬고 Gemini는 응답 없이 멈췄습니다. 실행, 시간 초과 처리, 오류 표시까지만 확인했습니다. 각 CLI를 터미널에서 한 번 실행해 로그인한 뒤 환경설정의 "로그인까지 확인"으로 시험하세요.

- **Morphic 업로드와 생성** — 로그인, 앱을 다시 켠 뒤 로그인 유지, 프로젝트 목록 불러오기는 실제 계정으로 확인했습니다(2026-11-24). 앱을 통한 업로드와 생성은 아직 해 보지 않았습니다. 호출 형식은 Morphic MCP 도구 정의에 맞춰 썼습니다.
- **master-keyframe, depth-your-3d 호출** — 두 서비스의 코드에서 읽은 API 형식에 맞춰 썼고, 가짜 서버로만 시험했습니다. 앱이 쓰는 master-keyframe 경로가 다른 PC에서도 허용되는 경로라는 것은 서버 코드와 대조했습니다. 실제 사내 서버에 처음 붙일 때 확인이 필요합니다.
- 프롬프트의 `@image1`을 Morphic에 보낼 때 `@Image1`로 바꿉니다(Morphic 도구 설명 기준). 실제 생성에서 이 표기가 맞는지는 첫 생성 때 확인해야 합니다.

알아 둘 점:

- master-keyframe에는 시나리오 원문을 주는 API가 없어, 콘티 항목과 컷 요약만 가져옵니다.
- 생성 중에 앱이 꺼져도 Morphic에서는 계속 진행됩니다. 앱을 다시 켜면 이어서 결과를 받습니다.

## 개발

```powershell
uv run pytest
```

| 위치 | 내용 |
|---|---|
| `src/shadow_helper/service.py` | 코어. 화면과 MCP가 모두 여기를 거칩니다 |
| `src/shadow_helper/api.py` | 로컬 REST 서버 |
| `src/shadow_helper/mcp_server.py` | 에이전트용 MCP 어댑터 (REST를 부르기만 함) |
| `src/shadow_helper/mk.py`, `d3d.py`, `morphic.py` | 세 서비스 연동 |
| `src/shadow_helper/clis.py`, `prompts.py` | CLI 실행, 요청문 작성과 결과 해석 |
| `src/shadow_helper/web/` | 화면 (빌드 없음) |
| `src/shadow_helper/fakes.py` | 데모·테스트용 가짜 서비스 |
| `skills/` | 프롬프트 스킬 |
