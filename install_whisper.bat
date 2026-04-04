@echo off
title Installing Whisper + ffmpeg
echo.
echo ============================================================
echo  KEYSEC Nexus - Installing Whisper STT + ffmpeg
echo ============================================================
echo.

:: Activate venv
call venv\Scripts\activate.bat

echo [1/4] Upgrading pip and build tools...
python -m pip install --upgrade pip setuptools wheel --quiet

echo [2/4] Installing PyTorch (CPU only - smaller download)...
pip install torch --index-url https://download.pytorch.org/whl/cpu --quiet
if %errorlevel% neq 0 (
    echo  PyTorch from pytorch.org failed, trying PyPI...
    pip install torch --quiet
)

echo [3/4] Installing openai-whisper...
pip install openai-whisper --prefer-binary --quiet
if %errorlevel% neq 0 (
    echo  Standard install failed, trying with no-build-isolation...
    pip install openai-whisper --no-build-isolation --quiet
)

echo [4/4] Installing ffmpeg-python...
pip install ffmpeg-python pydub --quiet

echo.
echo ============================================================
echo  Checking ffmpeg binary...
echo ============================================================
ffmpeg -version >nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo  [WARN] ffmpeg.exe not found in PATH.
    echo  Checking if ffmpeg.exe is in this folder...
    if exist "ffmpeg.exe" (
        echo  [OK] Found ffmpeg.exe here.
        echo  Copying to venv\Scripts\ so it is always available...
        copy ffmpeg.exe venv\Scripts\ffmpeg.exe >nul
        copy ffmpeg.exe venv\Scripts\ffprobe.exe >nul 2>&1
    ) else (
        echo.
        echo  ffmpeg is REQUIRED for audio transcription.
        echo  Download the Windows build from:
        echo    https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip
        echo.
        echo  Extract and place ffmpeg.exe in this folder:
        echo    %CD%\ffmpeg.exe
        echo.
        echo  OR add ffmpeg to your system PATH.
    )
) else (
    echo  [OK] ffmpeg found in PATH.
)

echo.
echo ============================================================
echo  Verifying installs...
echo ============================================================
python -c "import whisper; print('[OK] whisper version:', whisper.__version__)" 2>nul || echo [FAIL] whisper not installed
python -c "import torch; print('[OK] torch version:', torch.__version__)" 2>nul || echo [FAIL] torch not installed
python -c "import pydub; print('[OK] pydub OK')" 2>nul || echo [FAIL] pydub not installed

echo.
echo ============================================================
echo  Done. Restart KEYSEC with debug.bat
echo ============================================================
pause
