@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up WicKompress environment...
  python -m venv .venv || goto :error
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :error
)
.venv\Scripts\python.exe -m wickompress gui
if errorlevel 1 pause
exit /b 0
:error
echo Setup failed. See the messages above.
pause
exit /b 1
