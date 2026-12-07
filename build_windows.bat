@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo  ZapretDesk - Windows portable build
echo ==========================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python launcher "py" was not found.
    echo Install Python 3.11 or newer, then run this file again.
    pause
    exit /b 1
)

py -3 -m venv .venv
if errorlevel 1 goto :error

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto :error

python -m pip install customtkinter pystray psutil pyperclip pillow pyinstaller
if errorlevel 1 goto :error

python -m PyInstaller --noconfirm --clean --windowed --onedir ^
  --name ZapretDesk ^
  --icon "ZapretDesk_Flowseal_icon.ico" ^
  --add-data "ZapretDesk_Flowseal_icon.ico;." ^
  --collect-all customtkinter ^
  --collect-all pystray ^
  --collect-all PIL ^
  --hidden-import pystray.backends._win32 ^
  --hidden-import PIL._tkinter_finder ^
  main.py

if errorlevel 1 goto :error

echo.
echo Build complete:
echo %CD%\dist\ZapretDesk\
echo.
echo IMPORTANT: Test the folder on Windows before publishing.
pause
exit /b 0

:error
echo.
echo BUILD FAILED. Read the error above.
pause
exit /b 1
