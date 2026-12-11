@echo off
title Pokemon Champions Battle Logger CN
cd /d "%~dp0"
echo ========================================================
echo   Pokemon Champions Battle Logger (CN + ViT-1025 + 30FPS)
echo ========================================================
echo Stopping any previous instance on port 8765...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8765" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 1 /nobreak >nul
echo Starting local server at http://127.0.0.1:8765 ...
start "" http://127.0.0.1:8765
python app.py 8765
pause
