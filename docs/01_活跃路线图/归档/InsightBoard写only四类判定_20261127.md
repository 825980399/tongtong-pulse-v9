# InsightBoard 四类"写-only"判定表（493.124 刀3）

> 编制：路灯（CodeBuddy CN）｜ 2026-11-27
> **本批只出判定表，不实现任何接读**（`functions/health_ui.py` 属红线文件）。

---

## 一、事实底账

### 四类的写入口（实测）

| type | 写入口 | 频率 |
|---|---|---|
| `life_posture` | `organs/identity/PulseSelfAwareness.py:1006`、`:1033` | 姿态变化时 |
| `life_posture_feedback` | `nucleus/SurvivalOrchestrator.py:361` | 分层动作回写时 |
| `cross_domain_analogy` | `organs/brain/PulseInnerWorld.py:6231` | 跨域类比成立时 |
| `autonomous_probe` | `nucleus/self_probe.py:485` | 自主探查产出时 |

### 消费方实测

- `functions/health_ui.py:1490-1503` 的 `_health_types` 只含 **11 类**：
  `comprehensive_diagnosis` / `startup_health` / `model_quality_feedback` /
  `boundary_reinforcement` / `knowledge_contradiction` / `modification_suggestion` /
  `eureka_moment` / `evolution_plan` / `code_health_improvement` /
  `knowledge_association` / `temporal_self_insight`
  —— **不含上述四类**。
- `:1461 board.query(limit=20)` 的"进化事件时间线"会按时间捞最近 20 条
  ⇒ 四类**可能被动带出**，但**无稳定标签、不可检索**。
- 结论：四类**实质写-only**（写了没人按类型读）。

---

## 二、判定表

| type | ① 是否值得接读 | ② 若接读的最小实现位置（**不实施**） | ③ 风险 | ④ 建议排到哪批 |
|---|---|---|---|---|
| `life_posture` | **值得**。姿态是"生命体感"的骨架，且它已有 `life_posture_feedback` 成对回写 ⇒ 时间线上看得出"姿态→反馈"闭环，价值密度最高 | `functions/health_ui.py` 的 `_health_types` 加 `life_posture`（一行），并给 `:1461` 的 timeline 增加按 type 过滤参数 | **低**。只读展示，不改写入；但 `_health_types` 是红线区内改动，需小林批 | **127 之后的"观测批"**（需单独批准改 `health_ui`） |
| `life_posture_feedback` | **值得，但必须与 `life_posture` 同批**。单独接它只会看到"反馈"看不到"被反馈的姿态"，语义断裂 | 同上（同一个 `_health_types` 字段组） | **低**（同上）；若分批接会误导读者 | 与 `life_posture` **同批** |
| `cross_domain_analogy` | **中等价值**。类比是"跨域连接"的证据，对判断"知识是否真的连通"有用；但条数可能稀疏、单条信息量低 | 同上 | **中**：类比内容可能含长文本/路径，展示时需截断（`health_ui` 现有渲染按 type 有长度上限，新增 type 要确认） | **观测批**，排 `life_posture` 之后 |
| `autonomous_probe` | **偏低**。自主探查是"内部动作日志"，与"生命状态"相关性弱；接读的边际价值低于前两类 | 同上 | **中**：与自愈/降级日志可能重复，接读前要先去重 | **观测批**，最后接（或明确不接，只留 JSONL） |

---

## 三、总体结论

1. **四类都"实质写-only"成立**（`_health_types` 不含它们）。
2. **建议接读顺序**：`life_posture` + `life_posture_feedback`（同批）→ `cross_domain_analogy` → `autonomous_probe`（可不接）。
3. **本批零实现**：`health_ui.py` 是红线，一行未动。
4. 接读时必须同时做：① `_health_types` 注册 ② timeline 的 type 过滤 ③ 长文本截断 ④ 与既有 11 类的渲染一致性 —— **这是 4 个动作，不是一个"加一行"**。
