@echo off
setlocal
rem Build Windows EXE (v1.2, QR Platba)
python -m venv .venv
if errorlevel 1 exit /b 1
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
set ICON_FLAG=
if exist app.ico set ICON_FLAG=--icon app.ico
pyinstaller --name EkonomikaStavby --onefile --windowed %ICON_FLAG% ekonomika_mvp.py
echo Hotovo: .\dist\EkonomikaStavby.exe
pause
