@echo off
rem 윈도우용 DiskExplorer.exe 만들기 (윈도우 10/11, 파이썬 3.10 이상 필요)
rem 사용법: 이 파일을 더블클릭하거나, 프로젝트 폴더에서 win\build-exe.bat
chcp 65001 >nul
cd /d "%~dp0\.."
python -m pip install --upgrade pyinstaller || goto :fail
python -m PyInstaller --noconfirm --onefile --console --name DiskExplorer ^
  --add-data "app\static;static" --exclude-module tkinter ^
  --distpath dist --workpath build-win --specpath build-win app\server.py || goto :fail
echo.
echo 완료: dist\DiskExplorer.exe
exit /b 0
:fail
echo.
echo 실패했습니다. 위 메시지를 확인해 주세요.
pause
exit /b 1
