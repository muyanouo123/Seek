@echo off
setlocal
chcp 936 >nul
title 深度研究 Agent
cd /d "%~dp0"

REM ============ 前置检查 ============
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 未找到虚拟环境 .venv，请先执行：
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
if not exist ".env" (
    echo [错误] 未找到 .env 配置，请先复制 .env.example 为 .env 并填上 API Key
    pause
    exit /b 1
)

set "PY=%CD%\.venv\Scripts\python.exe"

:MENU
cls
echo ============================================
echo     深度研究 Agent  (G:\Aiagent1)
echo ============================================
echo     1  命令行研究：输入主题，终端出报告
echo     2  Web 界面：浏览器里流式看研究过程
echo     3  MCP 服务器：供 Claude 等客户端调用
echo     4  跑评测：固定问题集打分
echo     0  退出
echo ============================================
set /p "CHOICE=请输入编号后回车："

if "%CHOICE%"=="1" goto CLI
if "%CHOICE%"=="2" goto WEB
if "%CHOICE%"=="3" goto MCP
if "%CHOICE%"=="4" goto EVAL
if "%CHOICE%"=="0" exit /b 0
goto MENU

:CLI
echo.
set /p "QUERY=请输入研究主题："
if "%QUERY%"=="" goto MENU
echo 开始研究，请稍候（可能需要几分钟）...
echo.
"%PY%" main.py "%QUERY%"
echo.
pause
goto MENU

:WEB
REM 8001 已被占用 = 服务已在跑，直接开浏览器
netstat -ano | findstr /c:":8001 " >nul 2>&1
if %errorlevel%==0 (
    echo [提示] 8001 端口已有服务在运行，直接打开浏览器：
    start "" "http://127.0.0.1:8001"
    pause
    goto MENU
)
echo 正在启动 Web 服务（127.0.0.1:8001）...
start "深度研究 Web" "%PY%" -m uvicorn web.app:app --host 127.0.0.1 --port 8001
timeout /t 2 >nul
start "" "http://127.0.0.1:8001"
echo Web 服务已在独立窗口启动，关闭那个窗口即停止服务。
echo 浏览器地址：http://127.0.0.1:8001
pause
goto MENU

:MCP
echo MCP 服务器（stdio）运行中，等待客户端连接...
echo 按 Ctrl+C 停止。
echo.
"%PY%" mcp_server.py
echo.
pause
goto MENU

:EVAL
echo 开始跑评测（4 题，约 10-15 分钟），结果写入 eval_output\results.json ...
echo.
"%PY%" -m eval.run_eval
echo.
pause
goto MENU
