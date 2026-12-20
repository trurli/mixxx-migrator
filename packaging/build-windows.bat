@echo off
rem Builds the Windows installer packaging\build\Output\mixxx-migrator-setup-<version>.exe
rem
rem Prerequisites:
rem   - Python >= 3.11 with PyInstaller:   pip install pyinstaller
rem   - Inno Setup 6 with ISCC.exe on PATH
rem
rem Usage:  packaging\build-windows.bat
setlocal
cd /d "%~dp0\.."

for /f "tokens=2" %%v in ('python mixxx-migrator.py --version') do set "VERSION=%%v"
if not defined VERSION (
    echo ERROR: could not determine version from mixxx-migrator.py --version
    exit /b 1
)
echo version: %VERSION%

pyinstaller --onefile --clean --name mixxx-migrator ^
    --distpath packaging\build\dist --workpath packaging\build\pyi ^
    --specpath packaging\build mixxx-migrator.py
if errorlevel 1 exit /b 1

ISCC.exe /DAppVersion=%VERSION% packaging\setup.iss
if errorlevel 1 exit /b 1

echo built: packaging\build\Output\mixxx-migrator-setup-%VERSION%.exe
