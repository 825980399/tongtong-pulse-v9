# world_model 不可达归因与 K1a 预案（493.92 刀6）

> **只读诊断**：**未执行 K1a 重建**、未启停进程、未改开关。

## 一、现状读数

- `pulse.log` 中 `world_model` + 「实例不可达/崩溃」匹配：**4 条**
- `pulse.log` 中 `K1b` 相关行：**8 条**
- `data/monitor/recovery_result.json` 存在：**True**
- `M49350_K1A_REBUILD_FLAG` 当前值：**False**（False ⇒ 从未真重建）

### 采样（最多 10 条原始行）

```
world_model 实例不可达（崩溃）⇒ 软恢复不可行，需人工介入  pid=30076 gen=pid30076@20261122-004930
world_model 实例不可达（崩溃）⇒ 软恢复不可行，需人工介入  pid=30076 gen=pid30076@20261122-004930
world_model 实例不可达（崩溃）⇒ 软恢复不可行，需人工介入  pid=30076 gen=pid30076@20261122-004930
world_model 实例不可达（崩溃）⇒ 软恢复不可行，需人工介入  pid=30076 gen=pid30076@20261122-004930
```


## 二、根因假设（按可能性排序，附判据）

| # | 假设 | 判据 | 本批能否确认 |
|---|---|---|---|
| H1 | **实例真崩**（进程内异常导致对象不可用） | 同窗有 Traceback / `crash` 产物 | **否**（烛微已归因 11-22 无真 Traceback，是优雅停止 + 系统 Event 1074） |
| H2 | **引用丢失**（registry 里对象被替换/清空） | `organs['world_model']` 为 None 但实例仍在别处 | **否**（需活体注入检查，本批只读） |
| H3 | **弱引用被回收** | 用 `weakref` 持有 | **否**（`main.py` 注册表用的是强引用 dict） |
| H4 | **长任务占住导致超时性判定为不可达** | 与刀5 的 55.8min 锁等待同窗 | **部分**（时间窗重叠，见 §三） |

**结论**：H4 与 H1/H2 都能解释「K1b 软恢复 8 次仍失败」，但**本批无法在不停框架前提下判定**——需要 `recovery_result.json` 的 `old/new pid/gen` 字段（当前缺失或未落盘）。

## 三、与 #2 停摆 / 进化闭环的关联评估

- `world_model` 不可达 28 次，与 `内在世界` 锁等待（55.8min）、tick 停摆（26–50min）**时间窗同量级**；
- 若 `world_model` 的 handler 也在同一个 per-organ 串行锁上，则三者是**同一条消费侧故障链**（长任务 → 锁等待 → 停摆 → 判不可达 → K1b）；
- **判据缺失**：现有日志无法证明「world_model handler 与内在世界共锁」。需刀5 §4.2 的 `holder` 埋点才能定论。

## 四、K1a 受控真重建预案（**不执行**）

### 4.1 现有链路（已读源码）

```
PulseEmergencyHandler.py:250-284  →  先 K1a（若 M49350_K1A_REBUILD_FLAG）
                                   →  失败再 K1b 软恢复
                                   →  都失败则 K1c 认账（需人工）
main.py::PulseFramework.restart_organ  →  反注册旧 cond_ids → stop 旧
                                        → 按登记 spec 造新实例
                                        → 重新 register → 失败回滚旧实例
```

### 4.2 预案参数

| 项 | 建议值 | 理由 |
|---|---|---|
| 开关 | `M49350_K1A_REBUILD_FLAG=True`（**逐器官灰度**，先只开 world_model） | 当前全关，一次全开风险大 |
| 触发方式 | **手动一次**（运维脚本调 `restart_organ('world_model')`），不自动 | 首次必须可回滚、可观察 |
| 判定字段 | `recovery_result.json`：`old_pid/new_pid/old_gen/new_gen/registry_ok/elapsed_ms` | 现有 schema 已有前四项，**需补 `registry_ok`** |
| 失败回滚 | `restart_organ` 内部已回滚到旧实例；外层再判 `registry_ok=False` ⇒ 不切流量 | 已有实现 |
| **是否需停框架** | **不需要**（`restart_organ` 是热替换单器官），但**首次建议在低峰窗 + 有人值守** | 心跳/其他器官不受影响 |

### 4.3 执行前置（缺一不可）

1. 先按刀5 §4.2 加 `holder` 埋点，**确认 world_model 到底是崩了还是被锁住**；
2. 若确认「被锁住」，**K1a 重建无用**（新实例还是会被同一个长任务占住）⇒ 应先修长任务；
3. 若确认「真崩」，再开 K1a 灰度。

## 五、证据位置

- `logs/pulse.log`（2,837,261 字符）
- `organs/core/PulseEmergencyHandler.py:250-284`
- `main.py::PulseFramework.restart_organ`
- `data/monitor/recovery_result.json`（存在）