@echo off
rem Market momentum dashboard entry point for Windows Task Scheduler (double-click also works).
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
rem Show the private 'strategy lab' tab on PC pages only (the public site is built by GitHub Actions).
set MARKET_LAB_TAB=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
".venv\Scripts\python.exe" -m market_dashboard run --notify %*
exit /b
)
