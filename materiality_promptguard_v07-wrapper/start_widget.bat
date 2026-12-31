@echo off
cd /d "%~dp0"
echo Widget preview: http://127.0.0.1:8001/widget
echo Access key is in vigil\widget_key.txt
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8001/widget'"
python -m uvicorn vigil.widget:app --host 127.0.0.1 --port 8001
pause
