@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python app\server.py --host 0.0.0.0 --port 8765
) else (
  py -3 app\server.py --host 0.0.0.0 --port 8765
)
pause
