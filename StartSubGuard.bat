@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 subguard_launcher.py web
) else (
    where python >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        python subguard_launcher.py web
    ) else (
        echo [ERROR] Python 3.10+ was not found on PATH.
        echo Install Python from https://www.python.org/downloads/ and try again.
        pause
        exit /b 1
    )
)

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo SubGuard exited with an error code %ERRORLEVEL%.
    pause
)
endlocal
