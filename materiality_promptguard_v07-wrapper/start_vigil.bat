@echo off
setlocal
cd /d "%~dp0"
title Vigil - Agent Assurance

if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else (
    set "PYTHON_EXE=python"
)

%PYTHON_EXE% --version >nul 2>&1
if errorlevel 1 (
    echo Python was not found. Install Python 3.10 or newer and enable Add Python to PATH.
    pause
    exit /b 1
)

%PYTHON_EXE% -c "import fastapi, uvicorn, requests, openpyxl, jinja2, multipart, dotenv, pypdf, docx" >nul 2>&1
if errorlevel 1 (
    echo Installing Vigil requirements. This may take a minute the first time...
    %PYTHON_EXE% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Dependency installation failed. See the error above.
        pause
        exit /b 1
    )
)

start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8000'"
%PYTHON_EXE% -m uvicorn vigil.app:app --host 127.0.0.1 --port 8000
pause
