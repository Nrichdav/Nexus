@echo off
title Fix Ollama Connection
cd /d D:\keysec-nexus\keysec-nexus
call venv\Scripts\activate.bat

echo Results will be saved to ollama_test.txt
echo.

(
echo ============================================================
echo  Ollama Fix Log - %date% %time%
echo ============================================================
echo.

echo [1/3] Upgrading ollama package...
pip install ollama --upgrade

echo.
echo [2/3] Testing Ollama connection...
python -c "
import ollama
try:
    models = ollama.list()
    print('[OK] Connected to Ollama!')
    for m in models.get('models', []):
        print('     model:', m.get('name', m.get('model', '?')))
except Exception as e:
    print('[FAIL]', type(e).__name__, str(e))
"

echo.
echo [3/3] Testing generation...
python -c "
import ollama
try:
    r = ollama.generate(model='llama3.2', prompt='Say hello', stream=False)
    print('[OK] Response:', r['response'][:60])
except Exception as e:
    print('[FAIL]', type(e).__name__, str(e))
"

echo.
echo ============================================================
echo  Done.
echo ============================================================
) > ollama_test.txt 2>&1

echo Output saved to ollama_test.txt
type ollama_test.txt
pause
