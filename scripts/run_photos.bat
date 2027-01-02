@echo off
rem Photo store: screen new photos in photo_store now (double-click). The daily childhood post also does this.
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
".venv\Scripts\python.exe" -m naver_autopost photos
pause
exit /b
)
