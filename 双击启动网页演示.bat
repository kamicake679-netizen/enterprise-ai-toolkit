@echo off
setlocal
cd /d "%~dp0"
title enterprise-ai-toolkit Web Demo

echo ==============================================================
echo   enterprise-ai-toolkit - 企业经营智能分析 Web 工作台
echo ==============================================================
echo.

if not exist ".venv\Scripts\python.exe" goto no_venv

echo [1/2] 正在启动本地 Web 服务：http://127.0.0.1:7860
echo [2/2] 浏览器将自动打开；如需停止服务，直接关闭本窗口即可。
echo.

".venv\Scripts\python.exe" -m web_demo.app --host 127.0.0.1 --port 7860 --open
goto end

:no_venv
echo [错误] 未检测到虚拟环境 .venv\Scripts\python.exe
echo 请先在项目根目录执行：
echo   python -m venv .venv
echo   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
echo.

:end
echo.
echo 服务已退出。
pause
