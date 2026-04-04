@echo off
setlocal enabledelayedexpansion

echo ============================================================
echo   KEYSEC Nexus Intelligence
echo   Air-Gapped Corrections Intelligence Platform
echo ============================================================

:: Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found.
    pause
    exit /b 1
)
echo [OK] Python detected.

:: Create venv if missing
if not exist venv (
    echo [CREATE] Creating virtual environment...
    python -m venv venv
)

call venv\Scripts\activate.bat

:: Dependencies
echo [CHECK] Dependencies...
venv\Scripts\python -c "import flask, flask_sqlalchemy, flask_login, sqlalchemy, flask_socketio, eventlet, ollama" >nul 2>&1
if errorlevel 1 (
    echo [INSTALL] Installing core dependencies...
    venv\Scripts\pip install --upgrade pip setuptools wheel
    venv\Scripts\pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
    echo [OK] Core dependencies installed.
) else (
    echo [OK] Core dependencies already satisfied.
)

:: Whisper + PyTorch (CPU) - only install if missing
echo [CHECK] Whisper & PyTorch...
venv\Scripts\python -c "import whisper; print('Whisper OK')" >nul 2>&1
if errorlevel 1 (
    echo [INSTALL] Installing Whisper + PyTorch CPU (this may take 5-10 minutes)...
    venv\Scripts\pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cpu
    venv\Scripts\pip install openai-whisper
    if errorlevel 1 (
        echo [ERROR] Whisper installation failed.
        echo If using Python 3.14, switch to Python 3.11 or 3.12 for Whisper.
        pause
        exit /b 1
    )
    echo [OK] Whisper + PyTorch installed.
) else (
    echo [OK] Whisper already installed.
)

:: Ensure ffmpeg is in venv\Scripts (for pydub)
if not exist venv\Scripts\ffmpeg.exe (
    echo [WARNING] ffmpeg.exe not found in venv\Scripts.
    echo Please copy ffmpeg.exe and ffprobe.exe into venv\Scripts\ manually for audio support.
)

:: Create instance folder
if not exist instance mkdir instance
echo [OK] Instance folder ready.

:: Launch
echo [START] Launching KEYSEC Nexus Intelligence...
echo.
python run.py

pause
