@echo off
REM Run the full pytest suite (70 tests) against the real MySQL database.
REM Without MySQL reachable, tests fall back to SQLite automatically.
cd /d "%~dp0"
if exist venv\Scripts\activate.bat call venv\Scripts\activate.bat
set TEST_DB=mysql
pytest
pause
