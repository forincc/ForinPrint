@echo off
chcp 65001 >nul
title ForinPrint 跨平台打印客户端
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] 正在首次初始化 Python 虚拟环境并安装依赖，请稍候...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 未检测到 Python 3，请先从 python.org 安装 Python 3.10+ 并勾选 Add to PATH。
        pause
        exit /b 1
    )
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接。
        pause
        exit /b 1
    )
)

echo [2/2] 正在启动 ForinPrint 桌面客户端与打印服务...
".venv\Scripts\python.exe" run_server.py
pause
