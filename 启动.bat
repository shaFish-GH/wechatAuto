@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" WeChatAuto4.py
) else (
  python WeChatAuto4.py
)
