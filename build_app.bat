@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-build.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "from pathlib import Path; from scripts.run_windows import download_model; p = Path('data/models/yolo26n.pt'); p.exists() or download_model(p)"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --distpath dist --workpath build packaging\edgesentinel.spec
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "import shutil; print(shutil.make_archive('dist/EdgeSentinel-Windows', 'zip', 'dist', 'EdgeSentinel'))"
if errorlevel 1 goto failed
echo.
echo 완료: dist\EdgeSentinel\EdgeSentinel.exe
exit /b 0

:failed
echo 앱을 만들지 못했습니다. 위의 메시지를 확인하세요.
exit /b 1
