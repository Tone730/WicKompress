@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up WicKompress environment...
  python -m venv .venv || goto :error
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :error
)
.venv\Scripts\python.exe -m wickompress %*
exit /b %errorlevel%
:error
echo Setup failed. See the messages above.
exit /b 1
