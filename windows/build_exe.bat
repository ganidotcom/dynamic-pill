@echo off
setlocal
cd /d "%~dp0\.."
python -m pip install --upgrade pip
python -m pip install -r windows\requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name DynamicPill-windows-x64 ^
  --paths . ^
  --hidden-import src.config ^
  --hidden-import src.spring ^
  --hidden-import src.themes ^
  --hidden-import windows.win_services ^
  --hidden-import windows.pill_win ^
  windows\main_win.py
echo Built: dist\DynamicPill-windows-x64.exe
