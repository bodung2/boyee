@echo off
rem Perp bot controller: reads commands from the phone web app (bot tab) and the trading Telegram bot every minute,
rem applies them to the paper bot and uploads its status. Runs 58 minutes; the hourly task (hidden) starts it again.
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
set AUTOPOST_UPDATE_QUIET=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
".venv\Scripts\python.exe" -m perp_bot control --loop %*
exit /b
)
