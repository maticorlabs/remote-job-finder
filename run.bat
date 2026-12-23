@echo off
cd /d "%~dp0"
python job_finder.py run --open %*
echo.
pause
