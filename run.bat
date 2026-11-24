@echo off
chcp 65001 >nul
rem SHADOW Helper 실행. 처음 한 번은 필요한 패키지를 받느라 조금 걸립니다.
rem 이미 켜져 있으면 끄고 다시 켭니다(scripts\stop-running-app.ps1). 프롬프트를 쓰는 중이면 먼저 물어봅니다.
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv가 설치되어 있지 않습니다. https://docs.astral.sh/uv/ 에서 설치한 뒤 다시 실행해 주세요.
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
uv run shadow-helper %*
if errorlevel 1 pause
