@echo off
chcp 65001 >nul
setlocal
title LVceks
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

where python >nul 2>nul
if %errorlevel%==0 (
    python app\server.py
) else (
    py -3 app\server.py
)

if errorlevel 1 pause
endlocal
