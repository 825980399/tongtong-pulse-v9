# 补丁链 degraded 归因（493.92 刀7）

> **只读诊断**：**不真实 apply**、不写 marker/receipts、不改半接线。

## 一、现状读数

- **测不到**：未找到 `patch_chain*` 状态文件（`data/monitor/`、`data/patches/` 均无）。任务书所述 `state=degraded / apply=0 / pending=1` 来自星轨侧读数。

- `pulse.log` 中 `apply ... applied=N` 匹配：**0 条**
- `pending=N` 匹配：**18 条**
- `marker` 出现：**0** 次；`receipt` 出现：**0** 次
- 「候选=0 / 生成 0 条」类匹配：**1 条**
- `SelfVerifier` 出现：**1** 次

## 二、链条拆解（apply → marker → commit）

| 环节 | 位置 | 可能卡点 |
|---|---|---|
| ① 候选生成 | LLM 渠道（见刀1） | **渠道全 A/B 类 ⇒ 候选 0** |
| ② 分诊/入库 | `pending` 队列 | `pending=1` 说明**至少有 1 条进来过** |
| ③ 验证 | `SelfVerifier.py:32-62` | 验证失败 ⇒ 不 apply |
| ④ apply | `apply=0` | **从未成功应用** |
| ⑤ marker/receipt | 写盘 | 两者缺失 ⇒ **④没成功，⑤自然不会触发** |

## 三、卡点定位（按证据强度排序）

### 3.1 最强嫌疑：**① 候选生成侧断流**

- 依据：刀1 显示 **A 类 key 失效 + B 类额度耗尽** 合计占多数渠道；`pulse.log` 有 `HTTP 400 Access denied` 42 次、十余渠道「近 200 轮 0 成功被跳过」；
- 若 LLM 调不通 ⇒ **根本产不出补丁候选** ⇒ `apply=0` 是**结果**不是原因。

### 3.2 次强嫌疑：**`main.py:4980` 半接线（只传 `applied` 未传 `files`）**

- 烛微 S25 指出该调用只传了 `applied`，**`files` 为空**；
- 若 marker 链依赖 `files` 定位改动文件，则**即使 apply 成功也不会写 marker**；
- **本批只读，未验证**——需看 `patch_chain` 的 `files` 字段是否为空（本次状态文件缺失，无法核实）。

### 3.3 待排：②③ 分诊/验证

- `pending=1` 说明有 1 条停在队列；是「验证未过」还是「验证没跑」，需 `SelfVerifier` 的日志（本次 `SelfVerifier` 仅出现 1 次，**证据不足以定论**）。

## 四、补丁链恢复的最小动作（三选一，按代价排序）

| 方案 | 动作 | 代价 | 适用 |
|---|---|---|---|
| **A（最省）** | **等渠道恢复**（修 A 类 key / 等 B 类额度重置） | 0 行代码 | 确认卡在 ① 时 |
| **B（最小改）** | 修 `main.py:4980` 半接线（补传 `files`） | 1 行 + 单测 | 确认卡在 ⑤ 时 |
| **C（可验证）** | 手动补一次 apply（用 pending 那 1 条走完整链路） | 需人工 + 可回滚 | 想快速定位卡点时 |

**建议顺序**：先 A（观察渠道恢复后 `apply` 是否动）→ 不动再 B → 仍不动用 C 做单条验证。

## 五、证据位置

- `logs/pulse.log`（1,908,101 字符）
- `nucleus/self_awareness/SelfVerifier.py:32-62`
- `main.py:4980`（`applied` 半接线）
- `tools/evolution/auto_commit_own_patches.py`