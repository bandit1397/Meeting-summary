@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Keep models and caches on D: (C: is nearly full)
if not defined HF_HOME set HF_HOME=D:\huggingface
if not defined PIP_CACHE_DIR set PIP_CACHE_DIR=D:\Temp\pip-cache
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
set PYTHONIOENCODING=utf-8
if not exist .venv\Scripts\python.exe (
  echo [setup] First run: installing. This takes a few minutes...
  py -3.12 -m venv .venv || goto :error
  .venv\Scripts\python -m pip install --prefer-binary -e . || goto :error
)
.venv\Scripts\python -c "import meeting_summary" 2>nul || .venv\Scripts\python -m pip install --prefer-binary -e . || goto :error
netstat -ano | findstr /r /c:":8000 .*LISTENING" >nul && (
  echo.
  echo [!] The program is already running in another window ^(port 8000^).
  echo     Close that other black window first, then run run.bat again.
  echo.
  pause
  goto :eof
)
start "" http://localhost:8000
.venv\Scripts\python -m meeting_summary %*
echo.
echo The program has stopped.
pause
goto :eof
:error
echo Setup failed.
pause
