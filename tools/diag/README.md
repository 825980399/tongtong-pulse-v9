# 诊断工具（M2 内存取证）

> 建立：2026-11-26 星轨（D1 工具选型定案后）
> 用途：回答"M2 那 3.3GB 私有匿名大块到底是谁分配的"

## 一、三件套与路径

| 件 | 路径 | 是否随框架迁移 | 说明 |
|---|---|---|---|
| **录制器 wpr** | `C:\Windows\System32\wpr.exe` | ❌ 不迁（系统自带） | Windows 10/11 内置，`wpr -profiles` 可列内置配置 |
| **分析器 PerfView** | `D:\Tools\PerfView\PerfView.exe` | ✅ **随 D 盘整体迁** | 单文件绿色版，22.3MB，Microsoft 签名 Valid，v4.0.2 |
| **采集脚本** | `tools\diag\etw_collect.ps1` | ✅ 在仓库内 | 只封装"录"，不封装"看" |

> **为什么录制器不搬**：`wpr.exe` 依赖系统注册的 ETW provider 与内核驱动，复制到别处不能工作。移植时只要新机器也是 Win10/11，`wpr` 天然就在。
> **为什么分析器放 D:\Tools 而不是仓库内**：22MB 二进制进 git 会永久膨胀仓库；放 D 盘同分区，随 `D:\` 整体备份/迁移即可。本 README 记录它的位置，移植后按此路径找。

## 二、为什么不用 UMDH（D1 结论留档）

| 维度 | ETW（wpr+PerfView，已选） | UMDH（已排除） |
|---|---|---|
| 抓什么 | **VirtualAlloc 每次要块的大小+调用栈** | 只跟 HeapAlloc（小对象堆） |
| 对 M2 有效性 | ✅ M2 是 6,893.7MiB `MEM_PRIVATE` **私有匿名**（89 个 ≥16MiB 区合计 3.3GB），正是 VirtualAlloc 形态 | ❌ 对大块基本看不见 |
| 是否要重启曈曈 | ❌ 不用，内核旁路 attach | ✅ 必须 `gflags +ust` 后重启才生效 |
| 运行开销 | 低（事件驱动） | 高（每分配记栈，成倍拖慢） |
| 安装 | wpr 自带 + PerfView 单文件 | 需装 Debugging Tools，且对 >2GB 堆支持差 |

**WPA（Windows Performance Analyzer）没装上**：ADK `adksetup.exe` 在本机返 `0x80070005`，带 `/log`、换提权均初始化前失败；本机 `Program Files` 可写，**不是权限问题**，是安装器自身跑不起来。PerfView 能读同一份 ETL，够用，不追。

## 三、用法

```powershell
# 默认：VirtualAllocation + Heap，120 秒，输出到 data\monitor\etw\
pwsh -File tools\diag\etw_collect.ps1 -Seconds 120

# 只抓虚拟分配
pwsh -File tools\diag\etw_collect.ps1 -Seconds 60 -Profiles VirtualAllocation

# 上次丢事件了，加大缓冲重录
pwsh -File tools\diag\etw_collect.ps1 -Seconds 120 -BufferKB 8192
```

采集完用 PerfView 打开 ETL：

```
D:\Tools\PerfView\PerfView.exe "D:\xinrenlei\tongtong-pulse-v9\data\monitor\etw\m2_etw_YYYYMMDD_HHMMSS.etl"
```

看什么：CPU Stacks / Any Stacks 里按调用栈聚合的 commit 排行，找占大头的栈顶。

## 四、红线

1. **不停框架**：ETW 是内核旁路，attach 即可，不许为取证停曈曈。
2. **输出只落 `data\monitor\etw\`**（`data/` 已 gitignore），不许进仓库。
3. 单次采集 ≤ 30 分钟；ETL 体积按 5 秒 351MB 的量级估算，先小后大。
4. 采集前必须 `wpr -cancel` 清残留（脚本已内置），否则会话冲突。
