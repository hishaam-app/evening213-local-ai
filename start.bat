@echo off
title evening213 local
cd /d "%~dp0"

if exist "dist\evening213 local\evening213 local.exe" (
  start "" "dist\evening213 local\evening213 local.exe"
  exit /b 0
)

where python >nul 2>nul || (echo Python is not installed. Get it from https://www.python.org/downloads/ & pause & exit /b 1)

if not exist ".venv\Scripts\python.exe" (
  echo First start: setting things up...
  python -m venv .venv || (pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || (pause & exit /b 1)
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" app\desktop.py
) else (
  ".venv\Scripts\python.exe" app\desktop.py
)
