# SHADOW Helper 설치. 레포 폴더에서 한 번 실행한다. 여러 번 실행해도 된다(있는 것은 건너뛴다).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -Clis claude,codex
#
# 하는 일
#   1. 필요한 프로그램 설치: Git, uv(파이썬 실행기), ffmpeg(영상 길이 확인·잇기, 없어도 동작)
#   2. 프롬프트를 쓸 CLI 설치: -Clis claude(기본) | codex | claude,codex | none
#   3. 앱 패키지 준비(uv sync)와 노이즈 제거 보호 마스크용 모델 받기(약 138MB)
#   4. 에이전트에 연결(MCP): Claude Code(데스크톱 앱의 Code 탭이 이것을 쓴다), Codex
#      데스크톱 앱의 채팅 쪽 설정(claude_desktop_config.json)은 건드리지 않는다. 앱이 켜져 있는 동안 자기 설정을 그 파일에
#      계속 써서 넣은 연결이 덮일 수 있고, 스토어판은 파일 위치도 다르다(2026-12-08 확인). 작업자는 Code 탭에서 쓴다.
#   5. 바탕화면에 "SHADOW Helper" 바로가기
#   6. 팀 폴더(사내 공유 드라이브)와 사내 서버 확인
# 로그인처럼 사람이 직접 해야 하는 일은 마지막에 [직접 할 일]로 모아 보여 준다.
# 끝 코드: 0 = 모두 됨, 1 = 실패한 단계가 있음([실패] 줄 참고).
#
# 이 파일은 Windows PowerShell 5.1이 한글을 읽도록 UTF-8(BOM)으로 저장한다.

param(
    [string[]]$Clis = @('claude'),
    [switch]$NoFfmpeg,
    [switch]$NoMcp,
    [switch]$NoShortcut
)

# 네이티브 명령(uv, winget 등)은 진행 상황을 stderr로 쓴다. PowerShell 5.1에서 Stop으로 두면 그 줄에서 멈추므로 Continue로 두고
# 실패는 각 단계에서 직접 확인해 throw한다.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$todo = New-Object System.Collections.Generic.List[string]
$failed = New-Object System.Collections.Generic.List[string]
$script:uv = $null

function Say([string]$Tag, [string]$Text) { Write-Output "[$Tag] $Text" }

function Update-SessionPath {
    # 방금 설치한 프로그램이 이 창에서도 보이게 PATH를 다시 읽는다. 설치기마다 넣는 곳도 덧붙인다.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $extra = @("$env:USERPROFILE\.local\bin", "$env:LOCALAPPDATA\Microsoft\WinGet\Links", "$env:APPDATA\npm")
    $env:Path = (@($machine, $user) + $extra | Where-Object { $_ }) -join ';'
}

function Find-Command([string]$Name) {
    $found = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    return $null
}

function Find-Uv {
    # 정식 설치본(winget, astral 설치 스크립트)을 먼저 고른다. PATH 앞쪽에 다른 도구가 딸려 둔 uv가 있어도 쓰지 않는다.
    # 그 도구를 지우거나 옮기면 MCP 연결이 끊긴다(2026-12-08, hermes에 딸린 uv가 PATH 앞에 있던 PC).
    # winget은 개발자 모드가 아니면 Links에 링크를 못 만들고 패키지 폴더를 PATH에 넣는다. 그 폴더는 업그레이드해도 그대로다.
    $candidates = @("$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe")
    $candidates += @(Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Directory -Filter 'astral-sh.uv_*' -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName 'uv.exe' })
    $candidates += "$env:USERPROFILE\.local\bin\uv.exe"
    foreach ($candidate in $candidates) { if (Test-Path $candidate) { return $candidate } }
    return $null
}

function Show-Tail($Lines, [int]$Count = 8) {
    @($Lines) | Select-Object -Last $Count | ForEach-Object { Write-Output "    $_" }
}

function Install-Winget([string]$Id, [string]$Label) {
    $winget = Find-Command 'winget'
    if (-not $winget) { throw "winget이 없어 $Label 을(를) 설치할 수 없습니다. Microsoft Store에서 '앱 설치 관리자'를 설치한 뒤 다시 실행해 주세요." }
    Say '설치' "$Label (winget $Id)"
    $out = & $winget install --id $Id -e --silent --accept-source-agreements --accept-package-agreements --disable-interactivity 2>&1
    # 이미 설치돼 있어도 0이 아닌 값을 돌려줄 때가 있어, 성공 여부는 명령이 생겼는지로 판단한다. 여기서는 출력만 남긴다.
    if ($LASTEXITCODE -ne 0) { Show-Tail $out 4 }
    Update-SessionPath
}

function Invoke-WebInstaller([string]$Url, [string]$Label) {
    Say '설치' "$Label ($Url)"
    $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm $Url | iex" 2>&1
    Show-Tail $out 4
    Update-SessionPath
}

function Step([string]$Name, [scriptblock]$Body) {
    try { & $Body }
    catch {
        $message = $_.Exception.Message
        $failed.Add("${Name}: $message")
        Say '실패' "${Name}: $message"
    }
}

Update-SessionPath
Say '시작' "SHADOW Helper 설치 - $repo"

# 1. 필요한 프로그램 ----------------------------------------------------------------
Step 'Git' {
    if (-not (Find-Command 'git')) { Install-Winget 'Git.Git' 'Git' }
    $git = Find-Command 'git'
    if (-not $git) { throw '설치한 뒤에도 git을 찾지 못했습니다.' }
    Say 'OK' ((& $git --version) -join ' ')
}

Step 'uv' {
    if (-not (Find-Uv)) {
        try { Install-Winget 'astral-sh.uv' 'uv' } catch { Say '안내' $_.Exception.Message }
    }
    if (-not (Find-Uv)) { Invoke-WebInstaller 'https://astral.sh/uv/install.ps1' 'uv 공식 설치 스크립트' }
    $script:uv = Find-Uv
    if (-not $script:uv) { throw '설치한 뒤에도 uv를 찾지 못했습니다.' }
    Say 'OK' "$((& $script:uv --version) -join ' ') ($script:uv)"
}

if (-not $NoFfmpeg) {
    Step 'ffmpeg' {
        if (-not (Find-Command 'ffmpeg')) { Install-Winget 'Gyan.FFmpeg' 'ffmpeg' }
        if (Find-Command 'ffmpeg') { Say 'OK' 'ffmpeg' }
        else { $todo.Add('ffmpeg가 아직 보이지 않습니다. PC를 다시 시작하면 잡힙니다(없어도 앱은 동작하고, 영상 길이 확인과 한 파일로 잇기만 빠집니다).') }
    }
}

# 2. 프롬프트용 CLI -----------------------------------------------------------------
$wanted = @($Clis | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim().ToLower() } | Where-Object { $_ -and $_ -ne 'none' })

if ($wanted -contains 'claude') {
    Step 'Claude Code' {
        if (-not (Find-Command 'claude')) { Invoke-WebInstaller 'https://claude.ai/install.ps1' 'Claude Code 공식 설치 스크립트' }
        $claude = Find-Command 'claude'
        if (-not $claude) { throw '설치한 뒤에도 claude를 찾지 못했습니다.' }
        Say 'OK' "Claude Code $((& $claude --version 2>$null) -join ' ')"
        $status = (& $claude auth status 2>$null) -join "`n"
        $loggedIn = $false
        try { $loggedIn = [bool]($status | ConvertFrom-Json).loggedIn } catch { }
        if ($loggedIn) { Say 'OK' 'Claude Code 로그인됨' }
        else {
            $todo.Add('Claude Code 로그인(처음 한 번): 시작 메뉴에서 "PowerShell"을 열고 claude auth login 을 입력해 Enter → 브라우저가 열리면 Claude 계정으로 로그인. 앱 환경설정의 "로그인까지 확인"으로 확인할 수 있습니다.')
        }
    }
}

if ($wanted -contains 'codex') {
    Step 'Codex CLI' {
        if (-not (Find-Command 'codex')) {
            if (-not (Find-Command 'npm.cmd')) { Install-Winget 'OpenJS.NodeJS.LTS' 'Node.js LTS (Codex 설치에 필요)' }
            $npm = Find-Command 'npm.cmd'
            if (-not $npm) { throw 'npm을 찾지 못해 Codex를 설치할 수 없습니다.' }
            Say '설치' 'Codex CLI (npm install -g @openai/codex)'
            $out = & $npm install -g '@openai/codex' 2>&1
            if ($LASTEXITCODE -ne 0) { Show-Tail $out }
            Update-SessionPath
        }
        $codex = Find-Command 'codex'
        if (-not $codex) { throw '설치한 뒤에도 codex를 찾지 못했습니다.' }
        Say 'OK' "Codex $((& $codex --version 2>$null) -join ' ')"
        & $codex login status 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { Say 'OK' 'Codex 로그인됨' }
        else {
            $todo.Add('Codex 로그인(처음 한 번): PowerShell에서 codex login 을 입력해 Enter → 브라우저에서 ChatGPT 계정으로 로그인.')
        }
    }
}

# 3. 앱 패키지 ----------------------------------------------------------------------
Step '앱 패키지' {
    if (-not $script:uv) { throw 'uv가 없어 건너뜁니다.' }
    Push-Location $repo
    try {
        $out = & $script:uv sync 2>&1
        if ($LASTEXITCODE -ne 0) { Show-Tail $out 15; throw 'uv sync가 실패했습니다.' }
    }
    finally { Pop-Location }
    Say 'OK' '앱 패키지 준비됨(.venv)'
}

Step '보호 마스크 모델' {
    # 노이즈 제거 보호 마스크용 모델(약 138MB): 모두 팀 폴더(H:)에서 복사한다. H:를 못 읽으면 감지 모델만 Hugging Face에서 받는다.
    # 못 받아도 앱은 동작하고 run.bat과 앱이 다시 받으므로 실패로 치지 않고 [직접 할 일]로 알린다.
    if (-not $script:uv) { throw 'uv가 없어 건너뜁니다.' }
    Push-Location $repo
    try {
        $out = & $script:uv run python -m shadow_helper.weights 2>&1
        if ($LASTEXITCODE -ne 0) {
            Show-Tail $out 6
            $todo.Add('노이즈 제거 보호 마스크 모델을 다 받지 못했습니다. 사내 공유 드라이브(H:) 연결을 확인한 뒤 앱을 다시 켜면 받습니다(그 전에는 보호 마스크만 빠집니다).')
            return
        }
    }
    finally { Pop-Location }
    Say 'OK' '보호 마스크 모델 준비됨'
}

# 4. 에이전트 연결(MCP) -------------------------------------------------------------
# uv는 전체 경로로 넣는다. 데스크톱 앱은 설치 전에 켠 PATH를 들고 있어서 "uv"만으로는 못 찾을 수 있다.
$mcpArgs = @('run', '--directory', $repo, 'shadow-helper-mcp')

if (-not $NoMcp) {
    Step 'MCP: Claude Code' {
        $claude = Find-Command 'claude'
        if (-not $claude) { Say '건너뜀' 'claude 명령이 없어 Claude Code 연결은 건너뜁니다(-Clis claude로 다시 실행하면 연결됩니다).'; return }
        if (-not $script:uv) { throw 'uv가 없어 건너뜁니다.' }
        & $claude mcp remove shadow-helper --scope user 2>&1 | Out-Null
        $add = @('mcp', 'add', '--scope', 'user', 'shadow-helper', '--', $script:uv) + $mcpArgs
        $out = & $claude @add 2>&1
        if ($LASTEXITCODE -ne 0) { Show-Tail $out; throw 'claude mcp add가 실패했습니다.' }
        Say 'OK' 'Claude Code(데스크톱 앱의 Code 탭 포함)에 shadow-helper 연결 - 모든 폴더에서 씁니다'
    }

    Step 'MCP: Codex' {
        $codex = Find-Command 'codex'
        if (-not $codex) { return }  # Codex를 쓰지 않는 PC
        if (-not $script:uv) { throw 'uv가 없어 건너뜁니다.' }
        & $codex mcp remove shadow-helper 2>&1 | Out-Null
        $add = @('mcp', 'add', 'shadow-helper', '--', $script:uv) + $mcpArgs
        $out = & $codex @add 2>&1
        if ($LASTEXITCODE -ne 0) { Show-Tail $out; throw 'codex mcp add가 실패했습니다.' }
        Say 'OK' 'Codex에 shadow-helper 연결'
    }
    $todo.Add('Claude 데스크톱 앱을 완전히 껐다가 다시 켜기(작업 표시줄 오른쪽 아래 트레이의 Claude 아이콘 → 종료). 그 뒤 Code 탭에서 새 세션을 열면 SHADOW Helper에 일을 시킬 수 있습니다.')
}

# 5. 바로가기 -----------------------------------------------------------------------
if (-not $NoShortcut) {
    Step '바로가기' {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $link = Join-Path $desktop 'SHADOW Helper.lnk'
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($link)
        $shortcut.TargetPath = Join-Path $repo 'run.bat'
        $shortcut.WorkingDirectory = $repo
        $shortcut.Description = 'SHADOW Helper 실행'
        $shortcut.Save()
        Say 'OK' "바탕화면 바로가기 ($link)"
    }
}

# 6. 팀 폴더·사내 서버 확인 --------------------------------------------------------
# 사내 서버 주소와 프롬프트 스킬은 공개 레포가 아니라 사내 공유 드라이브의 팀 폴더에 있다(src/shadow_helper/team.py의 TEAM_DIR과 같아야 한다).
$teamDir = 'H:\BRS\RND\agent\shadow-helper'
$teamConfig = $null
Step '팀 폴더' {
    # Join-Path는 드라이브가 연결되지 않은 PC에서 오류를 내므로 문자열로 잇는다.
    $file = [IO.Path]::Combine($teamDir, 'team.json')
    if (-not (Test-Path -LiteralPath $file)) {
        Say '안내' "팀 폴더가 보이지 않습니다 ($teamDir)"
        $todo.Add("팀 폴더($teamDir)가 보이지 않습니다. 사내 공유 드라이브(H:)를 연결해 주세요. 연결하기 전에는 프롬프트 스킬과 사내 서버 주소를 받을 수 없어 프롬프트 초안과 자료 가져오기가 되지 않습니다.")
        return
    }
    $script:teamConfig = [IO.File]::ReadAllText($file) | ConvertFrom-Json
    $skills = @(Get-ChildItem -LiteralPath ([IO.Path]::Combine($teamDir, 'skills')) -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
    Say 'OK' "팀 폴더 ($teamDir, 스킬 $($skills.Count)개)"
}

if ($teamConfig) {
    Step '사내 서버' {
        foreach ($service in @(@('master-keyframe', $teamConfig.mk_url), @('depth-your-3d', $teamConfig.d3d_url))) {
            if (-not $service[1]) { continue }
            try {
                Invoke-WebRequest -Uri $service[1] -UseBasicParsing -TimeoutSec 5 | Out-Null
                Say 'OK' "$($service[0]) 연결됨 ($($service[1]))"
            }
            catch {
                Say '안내' "$($service[0]) 에 연결되지 않습니다 ($($service[1]))"
                $todo.Add("$($service[0])($($service[1]))에 연결되지 않습니다. 사내망(회사 와이파이·VPN)에 붙어 있는지 확인하고, 서버 주소가 바뀌었으면 팀 폴더의 team.json을 고쳐 주세요.")
            }
        }
    }
    $scenes = [string]$teamConfig.scenario_dir
    if ($scenes) {
        if (Test-Path -LiteralPath $scenes) { Say 'OK' "시나리오 폴더 ($scenes)" }
        else { $todo.Add("시나리오 폴더($scenes)가 보이지 않습니다. 앱 환경설정의 '시나리오 폴더'를 이 PC의 경로로 바꾸거나 비워 두세요(없어도 동작).") }
    }
}

# 정리 ------------------------------------------------------------------------------
$todo.Add('바탕화면의 "SHADOW Helper"를 더블클릭해 앱 열기 → 환경설정에서 "Morphic 로그인" → 내 Morphic 프로젝트 고르기.')

Write-Output ''
if ($failed.Count) {
    Say '결과' "실패한 단계가 $($failed.Count)개 있습니다."
    $failed | ForEach-Object { Write-Output "  - $_" }
}
else { Say '결과' '설치가 끝났습니다.' }
Write-Output ''
Write-Output '[직접 할 일]'
$n = 1
foreach ($item in $todo) { Write-Output "  $n. $item"; $n++ }

if ($failed.Count) { exit 1 }
exit 0
