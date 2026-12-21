@echo off
rem Daily copy of chart/funding data (data\lab) to Documents\trading_share\data for other AI tools (ChatGPT, Codex) to read.
rem Only data\lab is copied (no .env, secrets, persona, data\perp). Other tools write their results to trading_share\results\<name>\.
rem The whole script is one block so cmd reads it fully before self_update.py may replace this file.
(
chcp 65001 >nul
set PYTHONUTF8=1
set AUTOPOST_UPDATE_QUIET=1
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\self_update.py
if not exist "%USERPROFILE%\Documents\trading_share\results" mkdir "%USERPROFILE%\Documents\trading_share\results"
robocopy "data\lab" "%USERPROFILE%\Documents\trading_share\data" /MIR /XF *.json *.jsonl *.tmp /R:2 /W:5 /NP /NFL /NDL
if errorlevel 8 exit /b 1
exit /b 0
)
