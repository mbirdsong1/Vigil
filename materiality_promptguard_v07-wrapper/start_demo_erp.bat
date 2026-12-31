@echo off
cd /d "%~dp0"
echo Demo ERP: http://127.0.0.1:8002
python -m uvicorn demo_erp:app --host 127.0.0.1 --port 8002
pause
