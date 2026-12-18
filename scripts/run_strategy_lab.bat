@echo off
rem Strategy lab: re-run every trading-style backtest weekly and rebuild the lab tab (output/market/lab.html).
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
set MARKET_LAB_TAB=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
".venv\Scripts\python.exe" -m perp_bot lab --notify %*
".venv\Scripts\python.exe" -m market_dashboard lab --upload
exit /b
)
