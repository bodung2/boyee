@echo off
rem Perp mark-price gap watcher: records Hyperliquid mark / impact prices every few seconds. Never places orders.
rem Runs 58 minutes; the hourly task (hidden) starts it again. Stops by itself after 7 days and sends the result by Telegram.
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
set AUTOPOST_UPDATE_QUIET=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
".venv\Scripts\python.exe" -m perp_bot gapwatch collect --notify %*
exit /b
)
