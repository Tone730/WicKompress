@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  python -m venv .venv || goto :error
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :error
)
.venv\Scripts\python.exe -m pip install -q pyinstaller || goto :error

echo Building portable GUI executable...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean WicKompress.spec || goto :error
echo Building portable CLI executable...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean wickompress-cli.spec || goto :error

echo.
echo Done. Executables are in .\dist\
dir dist
exit /b 0
:error
echo Build failed. See the messages above.
exit /b 1
