@echo off
REM ============================================================
REM Smart Cloud Cost & Idle Resource Guardian - one-shot setup + run (Windows)
REM Double-click this file (or run from cmd) inside the project folder.
REM ============================================================
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found in PATH. Install Python 3.10+ from python.org
  echo         and tick "Add python.exe to PATH" during installation.
  pause
  exit /b 1
)

if not exist venv (
  echo [1/4] Creating virtual environment...
  python -m venv venv
  if errorlevel 1 ( echo [ERROR] Could not create venv. & pause & exit /b 1 )
) else (
  echo [1/4] Virtual environment already exists.
)

call venv\Scripts\activate.bat

echo [2/4] Installing dependencies (this can take a few minutes the first time)...
python -m pip install --upgrade pip -q
pip install -r requirements.txt -q
if errorlevel 1 ( echo [ERROR] pip install failed - check your internet connection. & pause & exit /b 1 )

if not exist .env (
  echo [3/4] Creating .env from .env.example...
  copy .env.example .env >nul
  echo.
  echo  >>> IMPORTANT: Notepad will open .env. Fill in:
  echo      DB_PASSWORD = your guardian_app MySQL password
  echo      SECRET_KEY  = any long random string
  echo      (AWS / SMTP / FCM values are optional - see README.md section 5-6)
  echo    Save and close Notepad, then run this script again.
  echo.
  notepad .env
  pause
  exit /b 0
)

echo [3/4] Applying additional-table migrations (idempotent)...
flask init-app
if errorlevel 1 (
  echo [ERROR] Migration failed - is MySQL running and .env correct?
  echo         See README.md section 8 (Troubleshooting).
  pause
  exit /b 1
)

echo [4/4] Starting the application...
echo.
echo  ================================================
echo   Open in your browser:  http://127.0.0.1:5000
echo   First visit creates the ADMIN account.
echo   Optional demo data:  python database\seed_data.py
echo  ================================================
echo.
python run.py
pause
