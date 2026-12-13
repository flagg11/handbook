@echo off
setlocal EnableExtensions
cd /d "%~dp0" || exit /b 1
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" goto noenv
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto crash
exit /b 0

:noenv
echo Virtual environment not found. Run setup.bat first.
echo.
pause
exit /b 1

:crash
echo.
echo The server stopped with an error, see the message above.
pause
exit /b 1
