# 493.37 刀1：注册 Windows 每日计划任务，每天 09:00 生成当日复核文件。
#
# 管理员 PowerShell 执行一次：
#   powershell -ExecutionPolicy Bypass -File tools/m49337_register_daily_task.ps1
# 可选参数：
#   -Time 09:30 -TaskName "TongTong_DailyReview_49337" -Python "D:\Program Files\Python312\python.exe"
#
# 说明：本任务独立于活体（不重启活体也生效）；活体内 tools/daily_rebuild.py 亦有
#       同挂点（重启后每日自动跑），两路互不依赖，构成双保险。
param(
    [string]$Time = "09:00",
    [string]$TaskName = "TongTong_DailyReview_49337",
    [string]$Python = "python"
)
$Root = Split-Path -Parent $PSScriptRoot
$Script = Join-Path $Root "tools\m49337_daily_review_auto.py"
if (-not (Test-Path $Script)) { Write-Error "找不到 $Script"; exit 1 }
$Action = "`"$Python`" `"$Script`""
Write-Host "[493.37] 注册计划任务 $TaskName，每日 $Time 触发：$Action"
schtasks /Create /TN $TaskName /SC DAILY /ST $Time /TR $Action /RL LIMITED /F
if ($LASTEXITCODE -eq 0) {
    Write-Host "[493.37] 已注册。验证：schtasks /Query /TN $TaskName"
    Write-Host "[493.37] 立即跑一次：schtasks /Run /TN $TaskName"
} else {
    Write-Warning "[493.37] 注册失败（可能需管理员权限）。可手动创建计划任务，命令："
    Write-Host "schtasks /Create /TN $TaskName /SC DAILY /ST $Time /TR $Action /F"
    exit 1
}
