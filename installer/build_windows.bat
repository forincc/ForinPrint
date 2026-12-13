@echo off
chcp 65001 >nul
setlocal
title ForinPrint Windows Portable Builder
cd /d "%~dp0\.."

echo ============================================================
echo   ForinPrint Windows 绿色免安装版 一键构建
echo ============================================================

if exist ".venv\Scripts\python.exe" goto install_deps
echo [1/4] 创建 Python 虚拟环境...
python -m venv .venv
if errorlevel 1 goto err_python

:install_deps
echo [2/4] 安装项目依赖与 PyInstaller...
".venv\Scripts\pip.exe" install -r requirements.txt pyinstaller
if errorlevel 1 goto err_pip

echo [3/4] 生成应用图标并打包 ForinPrint.exe...
if exist "dist\ForinPrint" rmdir /S /Q "dist\ForinPrint"
if exist "dist\ForinPrint_Windows_Portable.zip" del /F /Q "dist\ForinPrint_Windows_Portable.zip"
".venv\Scripts\python.exe" installer\make_icon.py
if errorlevel 1 goto err_build
".venv\Scripts\pyinstaller.exe" --noconfirm --clean ForinPrint.spec
if errorlevel 1 goto err_build

if not exist "dist\ForinPrint\_internal\PIL\_imaging*.pyd" goto err_pil

echo [4/4] 组装便携包并生成标准 ZIP...
if not exist "dist\ForinPrint\clients" mkdir "dist\ForinPrint\clients"
copy /Y "clients\print_cli.py" "dist\ForinPrint\clients\" >nul
copy /Y "README.md" "dist\ForinPrint\" >nul

if exist "data\bin\cloudflared.exe" copy /Y "data\bin\cloudflared.exe" "dist\ForinPrint\cloudflared.exe" >nul
if not exist "dist\ForinPrint\cloudflared.exe" if exist "%LOCALAPPDATA%\ForinPrint\bin\cloudflared.exe" copy /Y "%LOCALAPPDATA%\ForinPrint\bin\cloudflared.exe" "dist\ForinPrint\cloudflared.exe" >nul

".venv\Scripts\python.exe" -c "import zipfile; from pathlib import Path; root=Path('dist/ForinPrint'); z=zipfile.ZipFile('dist/ForinPrint_Windows_Portable.zip','w',zipfile.ZIP_DEFLATED); [z.write(p, Path('ForinPrint')/p.relative_to(root)) for p in sorted(root.rglob('*')) if p.is_file()]; z.close()"
if errorlevel 1 goto done_no_zip

echo.
echo [完成] 绿色版程序 : dist\ForinPrint\ForinPrint.exe
echo [完成] 绿色便携包 : dist\ForinPrint_Windows_Portable.zip
echo [提示] 将整个 ForinPrint 文件夹拷到任意 Win10/Win11 电脑即可双击运行，无需安装 Python！
echo.
pause
exit /b 0

:done_no_zip
echo.
echo [完成] 绿色版程序 : dist\ForinPrint\ForinPrint.exe
echo [提示] ZIP 压缩未成功，可直接使用 dist\ForinPrint 文件夹。
echo.
pause
exit /b 0

:err_python
echo [错误] 未检测到 Python 3.10+，请先在本开发机安装 Python 并勾选 Add to PATH。
pause
exit /b 1

:err_pip
echo [错误] 依赖安装失败，请检查网络连接。
pause
exit /b 1

:err_pil
echo [错误] 打包校验失败：缺少 PIL._imaging 扩展文件，请删除 build 与 dist 后重试。
pause
exit /b 1

:err_build
echo [错误] PyInstaller 打包失败，请查看上方报错信息。
pause
exit /b 1
