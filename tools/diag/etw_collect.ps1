<#
ETW 采集封装（M2 内存取证专用）
================================================
谁写的：星轨 2026-11-26（D1 定案后封装）
为什么：M2 那 3.3GB 私有匿名大块要"谁分配的"证据，走 ETW 而非 UMDH。
        理由见 docs/01_活跃路线图/当前债务总账_v5.4_20261126.md 的 D1 条。

组成（两件分离，方便框架移植）：
  录制器  C:\Windows\System32\wpr.exe         ← Windows 系统自带，**不能也不该搬到 D 盘**
  分析器  D:\Tools\PerfView\PerfView.exe     ← 单文件绿色版，随 D 盘整体迁移即可
  本脚本  tools\diag\etw_collect.ps1          ← 只封装"录"，不封装"看"

用法：
  pwsh -File tools\diag\etw_collect.ps1 -Seconds 120
  pwsh -File tools\diag\etw_collect.ps1 -Seconds 60 -Profiles Heap
  pwsh -File tools\diag\etw_collect.ps1 -Seconds 30 -BufferKB 8192

注意：
  * 必须管理员权限（wpr 要内核会话）
  * 不需要停曈曈、不需要重启（ETW 是内核旁路）
  * 输出默认落 data\monitor\etw\（data/ 已在 .gitignore，不进库）
  * 若 wpr 报 "dropped N events"，加大 -BufferKB 重录
#>

param(
    [int]$Seconds = 120,
    [string[]]$Profiles = @("VirtualAllocation", "Heap"),
    [string]$OutDir = (Join-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) "data\monitor\etw"),
    [int]$BufferKB = 0
)

$ErrorActionPreference = 'Stop'
$wpr = "C:\Windows\System32\wpr.exe"

if (-not (Test-Path -LiteralPath $wpr)) {
    throw "找不到 wpr.exe（这台机器不是 Windows 10/11？）"
}

if ($Seconds -lt 10 -or $Seconds -gt 1800) {
    throw "-Seconds 只接受 10~1800（太短抓不到分配，太长文件过大）"
}

if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

# 清掉可能残留的会话（上一次异常中断时会留下）
& $wpr -cancel 2>&1 | Out-Null

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$etl = Join-Path $OutDir "m2_etw_$stamp.etl"

$startArgs = @()
foreach ($p in $Profiles) {
    $startArgs += @("-start", $p)
}
$startArgs += "-filemode"
if ($BufferKB -gt 0) {
    $startArgs += @("-buffersize", "$BufferKB")
}

Write-Host ("[ETW] 启动采集 profiles={0} 时长={1}s buffer={2}" -f ($Profiles -join "+"), $Seconds, $(if ($BufferKB -gt 0) { "$BufferKB KB" } else { "默认" })) -ForegroundColor Cyan

$out = & $wpr @startArgs 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ETW] 启动失败，wpr 原话：" -ForegroundColor Red
    Write-Host $out
    throw "wpr -start 失败（exit=$LASTEXITCODE）"
}
Write-Host "[ETW] 已开始，正在采集…" -ForegroundColor Green

$remain = $Seconds
while ($remain -gt 0) {
    $step = [Math]::Min(10, $remain)
    Start-Sleep -Seconds $step
    $remain -= $step
    if ($remain -gt 0) { Write-Host ("[ETW] 剩余 {0}s" -f $remain) }
}

Write-Host "[ETW] 停止并落盘…" -ForegroundColor Cyan
$stopOut = & $wpr -stop $etl 2>&1 | Out-String
Write-Host $stopOut

if (-not (Test-Path -LiteralPath $etl)) {
    throw "ETL 未生成（wpr -stop 失败）"
}

$sizeMB = [math]::Round((Get-Item -LiteralPath $etl).Length / 1MB, 1)
Write-Host ("[ETW] 完成：{0}  ({1} MB)" -f $etl, $sizeMB) -ForegroundColor Green

if ($stopOut -match "dropped\s+(\d+)\s+events") {
    $n = [int]$Matches[1]
    Write-Host ("[ETW] ⚠ 丢了 {0} 个事件 —— 用 -BufferKB 8192 或更大重录" -f $n) -ForegroundColor Yellow
}

Write-Host ""
Write-Host "下一步（人工看）：" -ForegroundColor Cyan
Write-Host ("  D:\Tools\PerfView\PerfView.exe `"{0}`"" -f $etl)
Write-Host "  在 PerfView 里打开后，看 CPU Stacks / Any Stacks 里按调用栈聚合的占用排行。"
