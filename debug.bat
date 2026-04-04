@echo off
title KEYSEC Debug
echo ============================================================
echo  KEYSEC Nexus - Debug Launcher
echo ============================================================
echo.

:: Activate venv first
call venv\Scripts\activate.bat

:: Run and keep window open
cmd /k "python run.py"
