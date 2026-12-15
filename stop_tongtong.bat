@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "data" mkdir "data"
set "SEC=%~1"
if "%SEC%"=="" set "SEC=90"
set /a SEC_N=%SEC%
if exist "data\shutdown_ack.json" del /q "data\shutdown_ack.json"
echo {"reason": "user_stop_by_bat"}> "data\shutdown_request.json"
echo 已请求优雅停机，等待中...
set "HAD_MARKER=0"
if exist "data\runtime_started.json" set "HAD_MARKER=1"
set "WAIT_ACK=%SEC_N%"
if "%HAD_MARKER%"=="0" if %WAIT_ACK% GTR 5 set "WAIT_ACK=5"
set /a N=0
:wait_ack_loop
if exist "data\shutdown_ack.json" goto :got_ack
if %N% GEQ %WAIT_ACK% goto :no_ack
ping -n 2 127.0.0.1 >nul
set /a N+=1
goto :wait_ack_loop
:no_ack
if "%HAD_MARKER%"=="1" (
  echo 未收到停机确认，可执行 taskkill /F /IM python.exe
) else (
  echo 未检测到运行中的曈曈
)
goto :eof
:got_ack
echo 已收到停机确认，等待进程退出...
set /a M=0
:wait_exit_loop
if not exist "data\runtime_started.json" (
  echo 已优雅退出。
  goto :eof
)
if %M% GEQ %SEC_N% (
  echo 已收到停机确认但进程未在 %SEC_N% 秒内退出，可执行 taskkill /F /IM python.exe
  goto :eof
)
ping -n 2 127.0.0.1 >nul
set /a M+=1
goto :wait_exit_loop
