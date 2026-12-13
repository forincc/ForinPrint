@echo off
chcp 65001 >nul
setlocal
title ForinPrint 跨平台远程打印
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run_app
echo [1/2] 正在首次初始化 Python 虚拟环境并安装依赖，请稍候...
python -m venv .venv
if errorlevel 1 goto err_python
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 goto err_pip

:run_app
echo [2/2] 正在启动 ForinPrint 托盘服务...
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" run_server.py
    exit /b 0
)
".venv\Scripts\python.exe" run_server.py
pause
exit /b 0

:err_python
echo [错误] 未检测到 Python 3，请先从 python.org 安装 Python 3.10+ 并勾选 Add to PATH。
pause
exit /b 1

:err_pip
echo [错误] 依赖安装失败，请检查网络连接。
pause
exit /b 1
