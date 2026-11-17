# 烛微：进程化架构设计（ProcessBus + 结果回流 + write-behind）

- **日期**：2026-11-10
- **执行**：烛微（只读设计，不写实现）
- **依据**：当前仓库实测（进程/线程/脉冲/落盘）+ 479 语义桥的两次踩坑经验
- **定位**：把"主进程管状态与定序、子进程做无状态计算"落成可施工的契约
- **边界**：本文只定义接口、字段、队列语义、验收命令；不含代码

---

## 〇、三条硬约束（先写在最前）

1. **状态归属不跨进程**：`PulseNodePool` / `KnowledgeTree` / 各器官内存状态只属于主进程。子进程不许持有、不许缓存、不许"顺手改一下"。
2. **主进程永不在总线路径上阻塞等子进程**：所有跨进程调用都是"提交 + 结果事件回流"，带 deadline，超时即弃并计数。
3. **子进程不加载完整框架**：每个 worker 只 import 自己需要的模块；否则 5GB RSS × N 会直接把机器吃穿。

违反任何一条，方案都会比现在更差。

---

## 一、现状与问题（为什么需要这套）

| 事实 | 证据 | 后果 |
|---|---|---|
| 单进程、157 线程、16 核 | `health_snapshot.threads.n=157` | 超订，切换开销大于计算 |
| 重任务在主进程线程池 | `submit_adaptive_task` → `_adaptive_task_pool`（`InfoField.py:2076-2095`）；内在世界周期任务 `PulseInnerWorld.py:5502-5510` | 一个 35s handler 占住 worker，队列积压 |
| 进程池只服务补丁验证 | `ReasoningWorkerPool.py:41-68`；调用点仅 `ParamPatchManager.py:456/913/1562` | 8–9 个进程的能力基本闲置 |
| 已有成功子进程先例 | `bridge_encoder.py:17-42`（3.12 sidecar + HTTP） | 证明"HTTP loopback + 超时 + 重启"可行 |
| 管道方案失败过 | 同文件 :23-31：`WinError 6`、`readline()` 挂死 | **禁止 stdin/stdout 作为生产 IPC** |
| 落盘很重 | Parquet 快照 11–12s；`memory_by_organ` 326ms | 主进程集中写盘必须异步化 |
| 脉冲扇出大 | 心跳 18 份、digest 6 份 | 跨进程广播要按"主题"而不是"每器官一次" |

---

## 二、目标拓扑

```
┌───────────────────────── 主进程（State + Ordering + Persistence）─────────────────────────┐
│  InfoField：publish / 路由 / 去重 / 历史 / 定序（唯一写者）                                │
│  Heart：heart.beat / time.tick（唯一时钟）                                                │
│  State：PulseNodePool / KnowledgeTree / 器官内存状态（唯一归属）                          │
│  Stateful handlers：肝压缩、胃写池、潜意识取种、皮层对话链                                │
│  Result Inbox：收子进程结果 → 转成事件重新入总线                                          │
│  Write-behind：内存队列 → 批量落盘（不阻塞总线）                                          │
│  ProcessRegistry：子进程门牌号 / 心跳 / lag / 状态                                        │
└──────────────────────────────────────────────────────────────────────────────────────────┘
                 ▲ 结果事件（HTTP/共享内存）                │ 提交任务（HTTP，带 deadline）
                 │                                          ▼
┌───────────────────────── 子进程（Stateless Compute）──────────────────────────────────────┐
│  llm-worker ×N        推理/生成        encoder-sidecar  语义编码（已有）                  │
│  sandbox-worker       代码执行         io-worker        搜索/OCR/视觉                     │
│  digest-preworker     关键词/伦理预审（只回传结果，写池在主进程）                          │
│  统一约束：固定 max_inflight、有界队列、不 import 主框架、崩溃可重启                       │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 什么留、什么走

| 能力 | 位置 | 理由 |
|---|---|---|
| InfoField / 心跳 / 去重 / 历史 | **主** | 单写者、全局序 |
| 节点池读写、知识树 | **主** | 15,334 节点，跨进程访问会慢一个量级 |
| 肝压缩/融合、胃写节点、潜意识取种、皮层主链 | **主** | 直接依赖共享状态 |
| LLM 调用、嵌入 | **子** | 纯 IO，无共享状态 |
| 代码沙箱、OCR、搜索 | **子** | IO/崩溃隔离 |
| digest 的关键词/伦理预审 | **子** | 纯计算；结果回传，写池在主 |
| 所有结果落盘 | **主** | 一致性 + 单一写者 |

---

## 三、ProcessRegistry（门牌号）

### 3.1 文件与结构

`data/monitor/process_registry.json`（主进程写、子进程只读自己的条目；写入走 write-behind，不阻塞）。

```
{
  "schema": "process_registry/1",
  "boot_id": "pid40028@20261110-110958",
  "updated_at": 1794249999.12,
  "main": {"pid": 40028, "started_at": ..., "threads": 157, "rss_mb": 5769},
  "workers": {
    "llm-1": {
      "pid": 41001, "role": "llm", "endpoint": "http://127.0.0.1:51231",
      "python": "3.12.9", "started_at": ..., "last_heartbeat": ...,
      "state": "ready",              // starting|ready|busy|degraded|dead
      "capabilities": ["chat", "reason"],
      "topics": ["llm.call"],
      "max_inflight": 4, "inflight": 1, "queue_depth": 0,
      "stats": {"ok": 128, "fail": 2, "p95_ms": 1830, "last_error": ""},
      "restart_count": 0, "dead_since": null
    }
  }
}
```

### 3.2 字段语义（施工必须逐条实现）

| 字段 | 类型 | 语义 | 判据 |
|---|---|---|---|
| `state` | enum | `starting/ready/busy/degraded/dead` | `dead` 由主进程根据心跳超时判定，不由子进程自报 |
| `last_heartbeat` | float | 子进程每 1s 自报 | 主进程判定：>5s → `degraded`；>15s → `dead` |
| `inflight` | int | 已接未完成的任务数 | 超过 `max_inflight` 拒绝新任务（429 语义） |
| `queue_depth` | int | 子进程内部排队数 | 与 `inflight` 分开；队列有界 |
| `p95_ms` | int | 最近 200 次耗时 p95 | 用于主进程选路 |
| `restart_count` | int | 重启次数 | >5 进入 `dead`，不再自动拉起 |
| `topics` | list | 该 worker 接受的主题 | 主进程按主题路由，不广播 |

### 3.3 生命周期

```
主进程 spawn → 子进程自报 describe → 主进程记 starting
→ 子进程 ready 心跳 → ready
→ 任务到达 → busy → 完成 → ready
→ 心跳超时 5s → degraded（降权，不选新任务）
→ 心跳超时 15s → dead（不再选路；保留条目供排查）
→ 重启 ≤5 次；超过则 dead 且需人工介入
```

---

## 四、控制面协议与结果事件 schema

### 4.1 传输

- **HTTP/1.1 over 127.0.0.1**（与 `bridge_encoder` 同路线，已验证）；
- 请求：`POST /rpc`，body 为 JSON（<64KB）或 msgpack（大 payload）；
- 响应：同步只回"已受理/被拒"，**结果另走结果事件**；
- 超时：连接 2s / 读 30s（长任务用 `202 + task_id` 异步）。

### 4.2 请求信封

| 字段 | 说明 |
|---|---|
| `schema` | `"pulse_call/1"` |
| `task_id` | 主进程生成，全局唯一 |
| `correlation_id` | 对话/脉冲链 id，用于串联 |
| `pulse_id` | 原始脉冲 id（幂等键之一） |
| `method` | `describe` / `get_state` / `submit` / `cancel` |
| `topic` | `llm.call` / `digest.pre` / `sandbox.exec` … |
| `payload` | 业务参数 |
| `deadline_ms` | 绝对截止（主进程时钟），子进程超时即弃 |
| `priority` | 0–10，子进程队列按此排序 |
| `idempotency_key` | 默认 `pulse_id + method`，重复提交返回同一结果 |

### 4.3 结果事件（回流主进程的唯一形态）

```
{
  "schema": "pulse_result/1",
  "result_id": "res:digest-pre-1:1024",
  "task_id": "task:digest:1794249999123:7",
  "correlation_id": "dlg:12:...",
  "pulse_id": "pulse:代码学习:digest.knowledge:...:8812",
  "worker": "digest-pre-1",
  "topic": "digest.pre",
  "status": "ok",                     // ok|failed|timeout|cancelled|rejected
  "started_at": ..., "finished_at": ..., "elapsed_ms": 41,
  "payload": {"keywords": [...], "abstraction": 0.62},
  "artifacts": [{"kind": "json", "path": "data/tmp/m490/..."}],
  "error": null,                      // 或 {"code":"timeout","message":"...","retryable":true}
  "attempt": 1,
  "worker_seq": 1024                  // 子进程内单调，用于检测丢结果
}
```

### 4.4 错误分类（决定重试与否）

| code | 含义 | 可重试 |
|---|---|---|
| `timeout` | 超过 deadline | ✅（换 worker） |
| `worker_dead` | 子进程没了 | ✅（换 worker） |
| `overload` | 队列满/超过 max_inflight | ✅（退避后） |
| `bad_payload` | 参数不合法 | ❌ |
| `internal` | 子进程内部异常 | 视情况，默认 1 次 |
| `cancelled` | 主进程取消 | ❌ |

---

## 五、Result Inbox（结果回流）

### 5.1 位置与职责

主进程内一个**单消费者**线程 + 有界队列（默认 10,000）：

```
子进程 → HTTP/共享内存 → Inbox 入队 → 单线程消费
  → 按 result_id 去重 → 转成事件 → info_field.publish(...) → 进入原语义链
```

**为什么单消费者**：保证同一 `correlation_id` 的结果按到达顺序进入总线；多消费者会打乱对话链。

### 5.2 转成什么事件

不直接把结果塞给某个 handler，而是**重新入总线**，让现有路由规则决定谁接：

- 默认 `Event.WORKER_RESULT`（新增，**必须先在 `nucleus/event_layers.py` 注册为 L2**，否则 484 注册表会把它兜底到 L3）；
- 若结果需要回到原语义链（如 digest 写完），由主进程的状态 handler 消费后发原事件（`knowledge.written`）。

这样"子进程"对现有 124 个订阅条件**完全透明**。

### 5.3 背压与丢弃

| 情况 | 行为 |
|---|---|
| Inbox > 80% | 暂停向低优先级 worker 提交新任务 |
| Inbox 满 | 拒收新结果，回 `rejected`，子进程重试（有上限） |
| 对话类结果 | **永不丢弃**（单独保留位，占容量 20%） |
| 重复 `result_id` | 丢弃并计 `dup_result` |

---

## 六、Write-behind（主进程落盘）

### 6.1 为什么不能同步写

实测：Parquet 快照一次 11–12s；`_history` 追加在 `InfoField._lock` 内（:886-911）。同步写会把总线拖成磁盘速度。

### 6.2 结构

```
业务线程 → append(record) → 内存队列（有界 50,000）
                              ↓ 后台 writer 线程
                        批量 200 条 / 每 500ms（先到先触发）
                              ↓
                        按类型分文件追加 → 定期 fsync
```

### 6.3 记录类型与文件

| 类型 | 文件 | 频率 |
|---|---|---|
| 脉冲账本 | `data/monitor/event_ledger_YYYYMMDD.jsonl` | 60s 聚合行 |
| 对话链 | `data/monitor/dialog_latency_YYYYMMDD.jsonl` | 每跳一行 |
| 结果日志 | `data/monitor/worker_results_YYYYMMDD.jsonl` | 每条结果一行 |
| 进程注册表 | `data/monitor/process_registry.json` | 状态变化时 |

### 6.4 崩溃恢复（spool-first）

1. `append()` 先把记录写到 `data/monitor/spool/pending.jsonl`（追加，不 fsync）；
2. writer 批量搬到最终文件后，在 spool 里记 offset；
3. 重启时从 offset 之后重放；
4. 最终文件按日轮转，spool 每 5 分钟压缩一次。

**为什么 spool-first**：宁可多写一次顺序追加，也不要"主进程崩了丢掉最后 500ms 的结果"。

### 6.5 fsync 策略

- 普通记录：每 5s 或每 2,000 条 fsync 一次；
- 生命线/告警：立即 fsync；
- 磁盘满：停止写低优先级，保留 `system.alarm`，发 L0。

---

## 七、数据面（可选，仅第 5 步用）

当且仅当第 4 步压测证明"脉冲跨进程"是瓶颈时，才启用共享内存环形队列：

| 项 | 设计 |
|---|---|
| 粒度 | 每 `(producer → consumer)` 一条 SPSC ring |
| 槽 | 4KB 固定；头部 64B：`{seq, len, topic_id, priority, ts_ns, flags}` |
| 容量 | 4096 槽（约 16MB/条 ring） |
| 溢出 | 按优先级：低优丢弃并计数；高优阻塞生产者（仅限非总线线程） |
| 大对象 | 槽内放句柄，实体走临时共享块 |
| 监控 | `lag = write_seq - read_seq`，>50% 告警 |

**默认不开**：控制面 HTTP 的 50–100µs 对秒级 handler 完全够用。

---

## 八、五步迁移与验收

> 每步都必须"可回滚 + 可验收 + 不改变现有语义"。开关默认 `False`。

### 第 1 步：Registry + 只读查询（不动数据流）

**做什么**：主进程维护 `process_registry.json`，子进程（先用现有 encoder sidecar 试点）每 1s 心跳。

**验收**：

```bash
python tools/m490_registry.py --list
```
**过**：输出 JSON，含 `main` 与 `workers`；每个 worker 有 `state/last_heartbeat/inflight/max_inflight`；`state ∈ {starting,ready,busy,degraded,dead}`。

```bash
python -c "import json,time;d=json.load(open('data/monitor/process_registry.json',encoding='utf-8'));w=d['workers'];print(len(w), [(k,v['state'],round(time.time()-v['last_heartbeat'],1)) for k,v in w.items()])"
```
**过**：心跳年龄 <5s；状态不为 `dead`。
**判失败**：文件不存在、或 `last_heartbeat` 不更新。

### 第 2 步：搬无状态 IO（代码沙箱 / OCR / 搜索）

**做什么**：抽 `sandbox-worker`，主进程通过 `submit` 调用，结果以 `WORKER_RESULT` 回流。

**验收**：

```bash
python tools/m490_call.py --worker sandbox --method ping
```
**过**：`{"status":"ok","rtt_ms":<100}`。

```bash
python tools/m490_call.py --worker sandbox --method exec --payload '{"code":"print(1+1)"}'
```
**过**：`status=ok`，`payload.stdout` 含 `2`，结果行出现在 `worker_results_YYYYMMDD.jsonl`。

```bash
python -c "import json;d=json.load(open('data/monitor/health_snapshot.json',encoding='utf-8'));print(d['threads']['n'])"
```
**过**：迁移后主进程线程数比迁移前**下降 ≥3**（同负载、同一时间窗）。

### 第 3 步：统一 LLM worker

**做什么**：把散在 `PulseLung` 等处的渠道调用收敛到 `llm-worker`；主进程只发任务、收结果。

**验收**：

```bash
python tools/m490_load.py --worker llm --n 20 --concurrency 4
```
**过**：成功率 ≥19/20；p95 ≤ 迁移前基线的 **1.2×**；`worker_results` 新增 20 行；主进程 `threads.n` 不升。

```bash
python -c "import json;d=json.load(open('data/monitor/process_registry.json',encoding='utf-8'));print(d['workers']['llm-1']['stats'])"
```
**过**：`ok>=19`、`fail<=1`、`last_error` 为空或可解释。

### 第 4 步：digest 预处理外移（写池仍在主进程）

**做什么**：子进程只做关键词/伦理预审，返回结构化结果；主进程 `PulseStomach._do_digest` 负责建节点、写池。

**验收**：

```bash
python tools/m490_digest_ab.py --n 100
```
**过**：
- `node_pool` 总数增量与改造前一致（同一批 100 条）；
- 主进程 CPU 时间（`/proc` 或 psutil `cpu_times`）下降 **≥25%**；
- `event_ledger` 中 `digest.knowledge` 的 `handled/matched` ≥99%；
- 0 条 `ghost loss`。

**判失败**：节点数不一致（说明写池路径被拆坏）、或出现重复节点。

### 第 5 步：节点池服务化（决策门，不默认做）

**做什么**：只有当第 4 步后主进程仍是瓶颈才考虑。

**验收（决策门）**：

```bash
python tools/m490_gate.py --check node_pool_rpc
```
**过**：输出 `NOT_NEEDED`（主进程 node_pool 相关 CPU <30%）→ **到此为止，不实施**。
**才做**：输出 `NEEDED` 且附三条证据（CPU 占比、RPC 预估延迟、内存预算）。

---

## 九、不变量（施工时必须逐条守住）

1. **单一写者**：节点池/知识树只在主进程写；子进程只读快照或提交"写入意图"。
2. **不 pickle 器官对象**：锁、线程、文件句柄都不可序列化；跨进程只传 dict/bytes。
3. **子进程不 import 主框架**：只 import 所需模块；启动时记录 `rss_mb`，>500MB 告警。
4. **固定 max_inflight**：禁止"按需无限开线程"；线程数上限 = `max_inflight + 2`。
5. **主进程不阻塞**：总线路径上任何跨进程调用都必须异步 + deadline。
6. **至少一次 + 幂等**：结果可能重复，消费端按 `result_id` 去重。
7. **顺序只在单生产者内**：`worker_seq` 只保证同一 worker 内有序，不做全局有序承诺。
8. **失败可见**：子进程死亡 → registry `dead` + `orphaned` 计数，不静默重投。

---

## 十、观测与告警

新增 `health_snapshot.processes`：

```
{"main":{"threads":157,"rss_mb":5769},
 "workers":{"llm-1":{"state":"ready","inflight":1,"p95_ms":1830,"lag":0}},
 "inbox":{"depth":12,"capacity":10000,"dup":0,"rejected":0},
 "writebehind":{"queue":34,"flushed":12800,"spool_lag_s":0.4}}
```

告警阈值：

| 指标 | 阈值 |
|---|---|
| worker 心跳 | >5s WARNING，>15s ERROR |
| inbox 深度 | >80% WARNING |
| write-behind 队列 | >80% WARNING；spool lag >60s ERROR |
| 单 worker p95 | >2× 基线 WARNING |
| `ghost loss` | >0 ERROR |

---

## 十一、回滚开关

| 开关 | 默认 | 作用 |
|---|---|---|
| `ENABLE_M490_PROCESS_BUS` | False | 总开关；关 → 全部走现有主进程线程 |
| `ENABLE_M490_RESULT_INBOX` | False | 结果回流；关 → 调用方同步等待（旧行为） |
| `ENABLE_M490_WRITEBEHIND` | False | 关 → 同步落盘（旧行为） |
| `M490_WORKERS` | `{}` | 逐 worker 启用/禁用 |

每个开关都必须做到"关掉逐字回旧行为"，并用单测固化。

---

## 十二、明确不做

- ❌ 不用 `multiprocessing.Manager()` 共享对象（每次属性访问一次 RPC）；
- ❌ 不用 stdin/stdout 管道做生产 IPC（479 已踩坑）；
- ❌ 不在 Windows 上用 `fork`；
- ❌ 不让子进程持有节点池副本（内存 ×N、一致性崩）；
- ❌ 不为"快"引入 Redis/ZeroMQ/gRPC（单机额外故障域）；
- ❌ 不在第 1–4 步没跑通前做节点池分片。

---

## 十三、证据索引

| 结论 | 证据 |
|---|---|
| 重任务在主进程线程池 | `InfoField.py:2076-2095`；`PulseInnerWorld.py:5502-5510` |
| 进程池仅用于补丁验证 | `ReasoningWorkerPool.py:41-68`；`ParamPatchManager.py:456/913/1562` |
| 子进程 + HTTP 先例与失败教训 | `nucleus/semantic/bridge_encoder.py:17-42` |
| 管道不可靠 | 同文件 :23-31（WinError 6 / readline 挂死） |
| 落盘成本 | Parquet 快照 11–12s；`memory_by_organ` 326ms |
| 扇出 | 心跳 18、digest 6（本轮实测） |
| 线程/条件规模 | `threads.n=157`；`active_conditions=124` |
| 节点池规模 | 15,334 节点 |

---

*烛微 · 2026-11-10 · 只读设计，未改任何生产代码、配置与数据*
