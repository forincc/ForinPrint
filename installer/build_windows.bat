@echo off
chcp 65001 >nul
title ForinPrint Windows 客户端与安装包一键构建
cd /d "%~dp0\.."

echo ============================================================
echo   ForinPrint Windows 客户端与安装程序构建脚本
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] 创建 Python 虚拟环境...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 未检测到 Python 3.10+，请先安装 Python。
        pause
        exit /b 1
    )
)

echo [2/4] 安装项目依赖与 PyInstaller...
".venv\Scripts\pip.exe" install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [错误] 依赖安装失败。
    pause
    exit /b 1
)

echo [3/4] 生成应用图标并打包 ForinPrint.exe...
".venv\Scripts\python.exe" installer\make_icon.py
".venv\Scripts\pyinstaller.exe" --noconfirm --clean ForinPrint.spec
if errorlevel 1 (
    echo [错误] PyInstaller 打包失败。
    pause
    exit /b 1
)

echo [4/4] 检查 Inno Setup 6 以生成 Windows 安装程序...
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"

if defined ISCC (
    "%ISCC%" installer\ForinPrint.iss
    echo.
    echo [完成] 已生成 Windows 安装程序: installer\Output\ForinPrint_Setup_2.0.0.exe
) else (
    echo.
    echo [完成] 已生成桌面端程序: dist\ForinPrint\ForinPrint.exe
    echo [提示] 如需生成 .exe 安装向导，请安装 Inno Setup 6 后重新运行本脚本，或直接编译 installer\ForinPrint.iss
)
echo.
pause
