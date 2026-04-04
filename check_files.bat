@echo off
echo ============================================================
echo  KEYSEC File Structure Check
echo ============================================================
echo.
echo Checking templates\reports\ folder...
if exist "templates\reports\" (
    echo [OK] templates\reports\ folder EXISTS
    dir "templates\reports\" /b
) else (
    echo [MISSING] templates\reports\ folder DOES NOT EXIST
    echo Creating it now...
    mkdir "templates\reports"
    echo [CREATED] templates\reports\ created. Now place the 3 html files inside it.
)

echo.
echo Checking templates\admin\ folder...
if exist "templates\admin\" (
    echo [OK] templates\admin\ folder EXISTS
    dir "templates\admin\" /b
) else (
    echo [MISSING] templates\admin\ folder DOES NOT EXIST
    mkdir "templates\admin"
    echo [CREATED] templates\admin\ created.
)

echo.
echo Checking routes\reports.py...
if exist "routes\reports.py" (
    echo [OK] routes\reports.py EXISTS
) else (
    echo [MISSING] routes\reports.py DOES NOT EXIST
)

echo.
echo Checking services\export_service.py...
if exist "services\export_service.py" (
    echo [OK] services\export_service.py EXISTS
) else (
    echo [MISSING] services\export_service.py DOES NOT EXIST
)

echo.
echo Checking templates\comms\upload.html...
if exist "templates\comms\upload.html" (
    echo [OK] templates\comms\upload.html EXISTS
) else (
    echo [MISSING] templates\comms\upload.html DOES NOT EXIST
)

echo.
echo Checking templates\entities\timeline.html...
if exist "templates\entities\timeline.html" (
    echo [OK] templates\entities\timeline.html EXISTS
) else (
    echo [MISSING] templates\entities\timeline.html DOES NOT EXIST
)

echo.
echo Full templates folder listing:
dir "templates\" /s /b *.html 2^>nul

echo.
pause
