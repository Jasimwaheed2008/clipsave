@echo off
cd /d %~dp0
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -U -r requirements.txt
start "" /b cmd /c "timeout /t 5 >nul & start http://127.0.0.1:8000"
uvicorn app:app --port 8000
pause
