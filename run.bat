@echo off
rem SHADOW Helper 실행. 처음 한 번은 필요한 패키지를 받느라 조금 걸립니다.
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv가 설치되어 있지 않습니다. https://docs.astral.sh/uv/ 에서 설치한 뒤 다시 실행해 주세요.
  pause
  exit /b 1
)
uv run shadow-helper %*
if errorlevel 1 pause
