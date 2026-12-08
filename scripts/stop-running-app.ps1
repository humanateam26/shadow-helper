# SHADOW Helper가 이미 켜져 있으면 끈다. run.bat이 앱을 켜기 전에 부른다.
#
# - 앱은 8765~8769 중 비어 있는 포트로 켜지므로 그 범위를 모두 보고, SHADOW Helper만 끈다(다른 프로그램은 그냥 둔다).
#   --port로 포트를 정해 켤 때만 그 포트를 다른 프로그램이 쓰고 있으면 끄지 않고 1을 돌려준다.
# - 켜져 있는 앱에서 프롬프트를 쓰는 중이면(다시 켜면 처음부터 다시 써야 함) 물어본다. 그만두면 2를 돌려준다.
#   Morphic 생성과 depth-your-3d 전처리는 앱이 꺼져도 계속되고 다시 켜면 이어서 확인하므로 묻지 않는다.
# - run.bat으로 켠 예전 창(cmd)도 같이 닫는다. 에이전트용 MCP 어댑터(shadow-helper-mcp)는 건드리지 않는다.
# 이 파일은 Windows PowerShell 5.1이 한글을 읽도록 UTF-8(BOM)으로 저장한다.

param([Parameter(ValueFromRemainingArguments = $true)][string[]]$AppArgs)

# 포트를 정해 주면(--port, SHADOW_HELPER_PORT) 그 포트만 본다. 아니면 앱이 쓰는 범위 8765~8769를 모두 본다(src/shadow_helper/ports.py).
$fixed = $null
if ($env:SHADOW_HELPER_PORT) { $fixed = [int]$env:SHADOW_HELPER_PORT }
for ($i = 0; $i -lt $AppArgs.Count; $i++) {
    if ($AppArgs[$i] -eq '--port' -and $i + 1 -lt $AppArgs.Count) { $fixed = [int]$AppArgs[$i + 1] }
    elseif ($AppArgs[$i] -like '--port=*') { $fixed = [int]($AppArgs[$i].Split('=')[1]) }
}
$ports = if ($fixed) { @($fixed) } else { 8765..8769 }
$wantDemo = $AppArgs -contains '--demo'  # 데모를 켤 때는 데모만, 실제 앱을 켤 때는 실제 앱만 끈다

function Get-Listeners([int]$Port) {
    @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
}

function Test-App($Proc) {
    # 앱 본체: run.bat·uv run으로 켜면 ...\shadow-helper.exe, MCP 어댑터가 켜면 python -m shadow_helper
    $line = [string]$Proc.CommandLine
    return ($line -match 'shadow-helper(\.exe)?"?(\s|$)' -or $line -match '-m\s+shadow_helper(\s|$)') -and $line -notmatch 'shadow-helper-mcp'
}

function Test-Launcher($Proc) {
    # 앱을 띄운 쪽: uv, uv가 만든 shadow-helper.exe, run.bat을 돌리는 cmd. MCP 어댑터와 그 밖의 셸에서는 멈춘다.
    $line = [string]$Proc.CommandLine
    if ($line -match 'shadow-helper-mcp') { return $false }
    if ($Proc.Name -ieq 'cmd.exe') { return $line -match 'run\.bat' }
    if ($Proc.Name -ieq 'python.exe') { return Test-App $Proc }  # .venv의 python이 shadow-helper.exe를 한 번 더 감싼다
    return ($Proc.Name -ieq 'uv.exe' -and $line -match 'run\s+shadow-helper') -or $Proc.Name -ieq 'shadow-helper.exe'
}

$stopped = @()
foreach ($port in $ports) {
    $listeners = Get-Listeners $port
    if ($listeners.Count -eq 0) { continue }

    $procs = @($listeners | ForEach-Object { Get-CimInstance Win32_Process -Filter "ProcessId=$_" } | Where-Object { $_ })
    $others = @($procs | Where-Object { -not (Test-App $_) })
    if ($others.Count -gt 0) {
        if ($fixed) {
            Write-Host "포트 $port 을(를) SHADOW Helper가 아닌 프로그램이 쓰고 있어 끄지 않았습니다: $(($others | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ', ')"
            Write-Host "그 프로그램을 끄거나, --port 없이 켜서 비어 있는 포트를 쓰게 해 주세요."
            exit 1
        }
        continue  # 다른 프로그램의 포트. 앱은 비어 있는 다른 포트로 켜진다.
    }
    $procs = @($procs | Where-Object { ([string]$_.CommandLine -match '--demo') -eq $wantDemo })
    if ($procs.Count -eq 0) { continue }

    try {
        $header = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/header" -TimeoutSec 5
        if ($header.drafting -gt 0) {
            Write-Host "켜져 있는 앱(포트 $port)에서 프롬프트를 쓰는 중입니다($($header.drafting)개). 다시 켜면 그 초안은 처음부터 다시 만들어야 합니다."
            $answer = Read-Host "그래도 끄고 다시 켤까요? (y/N)"
            if ($answer -notmatch '^\s*[yY]') { exit 2 }
        }
        if ($header.generating -gt 0) { Write-Host "생성 중인 테이크 $($header.generating)개는 Morphic에서 계속 진행되고, 다시 켜면 이어서 받습니다." }
    } catch {
        # 앱이 응답하지 않으면(멈춘 경우) 묻지 않고 끈다.
    }

    foreach ($proc in $procs) {
        # 위로 올라가며 앱을 띄운 런처(uv, shadow-helper.exe, run.bat의 cmd)까지 찾아 그 아래를 통째로 끈다.
        $root = $proc
        while ($root.ParentProcessId) {
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($root.ParentProcessId)"
            if (-not $parent -or -not (Test-Launcher $parent)) { break }
            $root = $parent
        }
        Write-Host "이미 켜져 있는 SHADOW Helper를 끕니다 (포트 $port, PID $($proc.ProcessId))."
        & taskkill.exe /T /F /PID $root.ProcessId | Out-Null
    }
    $stopped += $port
}

foreach ($port in $stopped) {
    for ($i = 0; $i -lt 40 -and (Get-Listeners $port).Count -gt 0; $i++) { Start-Sleep -Milliseconds 250 }
    if ((Get-Listeners $port).Count -gt 0) {
        Write-Host "앱을 껐지만 포트 $port 이(가) 아직 비지 않았습니다. 잠시 뒤 다시 실행해 주세요."
        exit 1
    }
}
exit 0
