@echo off
cd /d "%~dp0"

rem 优先启动已打包的 EXE，避免误用没有安装依赖的系统 Python。
if exist "dist_new\微信自动回复4\微信自动回复4.exe" (
  start "" "dist_new\微信自动回复4\微信自动回复4.exe"
  exit /b
)
if exist "dist\微信自动回复4\微信自动回复4.exe" (
  start "" "dist\微信自动回复4\微信自动回复4.exe"
  exit /b
)

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" WeChatAuto4.py
  exit /b
)
if exist "..\wechat-ai-reply\.venv\Scripts\python.exe" (
  "..\wechat-ai-reply\.venv\Scripts\python.exe" WeChatAuto4.py
  exit /b
)

echo 未找到已打包的 EXE，也未找到带依赖的 .venv。
echo 请安装 requirements.txt，或先构建 EXE 后再运行。
pause
