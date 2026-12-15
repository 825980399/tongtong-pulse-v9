@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "data" mkdir "data"
echo {"reason": "user_stop_by_bat"}> "data\shutdown_request.json"
echo 已请求优雅停机，等待中...
set /a SEC=%1
if "%SEC%"=="" set SEC=90
set /a N=0
:wait_loop
if not exist "data\runtime_started.json" (
  echo 检测到进程已优雅退出。
  goto :eof
)
if %N% GEQ %SEC% (
  echo 优雅停机超时，可执行 taskkill /F /IM python.exe
  goto :eof
)
ping -n 2 127.0.0.1 >nul
set /a N+=1
goto wait_loop
