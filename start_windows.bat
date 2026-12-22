@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\ready.txt" goto run

echo 처음 실행이라 필요한 프로그램을 설치합니다. 몇 분 걸릴 수 있습니다.
if exist ".venv\Scripts\python.exe" goto install
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>nul
if errorlevel 1 (
  echo Python 3.12 이상이 필요합니다. https://www.python.org/downloads/ 에서 설치한 뒤 다시 실행하세요.
  pause
  exit /b 1
)
py -3 -m venv .venv
if errorlevel 1 goto failed

:install
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-windows.txt
if errorlevel 1 goto failed
echo ok> ".venv\ready.txt"

:run
".venv\Scripts\python.exe" scripts\run_windows.py %*
if errorlevel 1 pause
exit /b

:failed
echo 설치하지 못했습니다. 인터넷 연결을 확인하고 다시 실행하세요.
pause
exit /b 1
