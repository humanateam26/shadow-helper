@echo off
chcp 65001 >nul
rem SHADOW Helper 실행. 처음 한 번은 필요한 패키지를 받느라 조금 걸립니다.
rem 이미 켜져 있으면 끄고 다시 켭니다(scripts\stop-running-app.ps1). 프롬프트를 쓰는 중이면 먼저 물어봅니다.
cd /d "%~dp0"
rem 방금 설치한 uv는 탐색기가 아직 모를 수 있어(설치 전 PATH), 설치기들이 넣는 곳을 덧붙인다.
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"
for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_*") do if exist "%%D\uv.exe" set "PATH=%PATH%;%%D"
if exist "%USERPROFILE%\.local\bin\uv.exe" set "PATH=%PATH%;%USERPROFILE%\.local\bin"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv가 설치되어 있지 않습니다. 이 폴더에서 scripts\install.ps1을 실행하거나, Claude에게 "SHADOW Helper 설치해 줘"라고 해 주세요.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-running-app.ps1" %*
if errorlevel 2 (
  echo 켜져 있는 앱을 그대로 두었습니다.
  pause
  exit /b 0
)
if errorlevel 1 (
  pause
  exit /b 1
)
rem 노이즈 제거 보호 마스크용 모델(약 138MB)이 없으면 받는다. 처음 한 번만 걸리고, 못 받아도 앱은 켜진다(처음 쓸 때 다시 받는다).
uv run python -m shadow_helper.weights
if errorlevel 1 echo 보호 마스크 모델을 다 받지 못했습니다. 앱은 그대로 켜고, 보호 마스크를 처음 쓸 때 다시 받습니다.
uv run shadow-helper %*
if errorlevel 1 pause
