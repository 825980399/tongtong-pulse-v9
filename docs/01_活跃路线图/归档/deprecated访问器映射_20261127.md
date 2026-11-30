# `@deprecated` 访问器映射（493.124 刀5）

> 编制：路灯（CodeBuddy CN）｜ 2026-11-27
> **范围**：`config.py` 内 36 个废弃访问器（`grep -c "@deprecated" config.py` = **36**）。
> 全仓 74 处 `@deprecated`，其中 `tests/` 6 处不在本刀范围。
> **本批一个都没有删。** 调用点数 = `git grep -n "<name>" -- "*.py"` 的命中行数（**含函数自身的 `def` 行**）。

---

## 一句话结论

**36 个访问器里，35 个的命中数 = 1（只有自己的定义行）⇒ 零业务调用；**
只有 `get_pulse()` 命中 **5**（定义 + 4 处引用，见下）。

⇒ 这批废弃层**事实上已经是死代码**，删除风险极低，但**删除属独立动作**（需按 v10 迁移计划统一执行）。

---

## 映射表

| # | 旧访问器 | 定义行 | 建议新入口 | 调用点（实测） | 处置 |
|---:|---|---:|---|---:|---|
| 1 | `get_pulse` | 5346 | `config.PULSE`（dict 直读） | **5** | 保留（唯一有引用的） |
| 2 | `get_pulse_layer` | 5351 | `config.PULSE_LAYER` | 1 | 待 v10 删 |
| 3 | `get_concurrent_comm` | 5356 | `config.CONCURRENT_COMM` | 1 | 待 v10 删 |
| 4 | `get_node_pool_config` | 5361 | `config.NODE_POOL_CONFIG` | 1 | 待 v10 删 |
| 5 | `get_snapshot_config` | 5366 | `config.SNAPSHOT_CONFIG` | 1 | 待 v10 删 |
| 6 | `get_purge_config` | 5371 | `config.PURGE_CONFIG` | 1 | 待 v10 删 |
| 7 | `get_knowledge_tree_config` | 5376 | `config.KNOWLEDGE_TREE_CONFIG` | 1 | 待 v10 删 |
| 8 | `get_hebbian_config` | 5381 | `config.HEBBIAN_CONFIG` | 1 | 待 v10 删 |
| 9 | `get_feature_switches` | 5386 | `config.FEATURE_SWITCHES` | 1 | 待 v10 删 |
| 10 | `get_observability_config` | 5391 | `config.OBSERVABILITY_CONFIG` | 1 | 待 v10 删 |
| 11 | `get_controller_permission` | 5396 | `config.CONTROLLER_PERMISSION` | 1 | 待 v10 删 |
| 12 | `get_evolution_config` | 5582 | `config.EVOLUTION_CONFIG` | 1 | 待 v10 删 |
| 13 | `get_liver_config` | 5587 | `config.LIVER_CONFIG` | 1 | 待 v10 删 |
| 14 | `get_stomach_config` | 5592 | `config.STOMACH_CONFIG` | 1 | 待 v10 删 |
| 15 | `get_instinct_config` | 5597 | `config.INSTINCT_CONFIG` | 1 | 待 v10 删 |
| 16 | `get_self_awareness_config` | 5602 | `config.SELF_AWARENESS_CONFIG` | 1 | 待 v10 删 |
| 17 | `get_inner_world_config` | 5607 | `config.INNER_WORLD_CONFIG` | 1 | 待 v10 删 |
| 18 | `get_inner_world_advanced_config` | 5612 | `config.INNER_WORLD_ADVANCED_CONFIG` | 1 | 待 v10 删 |
| 19 | `get_narrative_config` | 5617 | `config.NARRATIVE_CONFIG` | 1 | 待 v10 删 |
| 20 | `get_growth_config` | 5622 | `config.GROWTH_CONFIG` | 1 | 待 v10 删 |
| 21 | `get_risk_patterns` | 5627 | `config.RISK_PATTERNS` | 1 | 待 v10 删 |
| 22 | `get_headless_browser_config` | 5632 | `config.HEADLESS_BROWSER_CONFIG` | 1 | 待 v10 删 |
| 23 | `get_social_emotions_config` | 5637 | `config.SOCIAL_EMOTIONS_CONFIG` | 1 | 待 v10 删 |
| 24 | `get_ethics_config` | 5642 | `config.ETHICS_CONFIG` | 1 | 待 v10 删 |
| 25 | `get_skin_config` | 5647 | `config.SKIN_CONFIG` | 1 | 待 v10 删 |
| 26 | `get_hardware_alert_config` | 5652 | `config.HARDWARE_ALERT_CONFIG` | 1 | 待 v10 删 |
| 27 | `get_life_state_config` | 5657 | `config.LIFE_STATE_CONFIG` | 1 | 待 v10 删 |
| 28 | `get_environment_config` | 5662 | `config.ENVIRONMENT_CONFIG` | 1 | 待 v10 删 |
| 29 | `get_question_detection_config` | 5667 | `config.QUESTION_DETECTION_CONFIG` | 1 | 待 v10 删 |
| 30 | `get_subconscious_config` | 5672 | `config.SUBCONSCIOUS_CONFIG` | 1 | 待 v10 删 |
| 31 | `get_cortex_config` | 5677 | `config.CORTEX_CONFIG` | 1 | 待 v10 删 |
| 32 | `get_interest_model_config` | 5682 | `config.INTEREST_MODEL_CONFIG` | 1 | 待 v10 删 |
| 33 | `get_heart_emotion_modulation` | 5687 | `config.HEART_EMOTION_MODULATION` | 1 | 待 v10 删 |
| 34 | `get_narrative_values_config` | 5692 | `config.NARRATIVE_VALUES_CONFIG` | 1 | 待 v10 删 |
| 35 | `get_search_scheduler_config` | 5697 | `config.SEARCH_SCHEDULER_CONFIG` | 1 | 待 v10 删 |
| 36 | `get_external_executor_config` | 5702 | `config.EXTERNAL_EXECUTOR_CONFIG` | 1 | 待 v10 删 |

> **"建议新入口"一律是 `config.<常量>` 直读**——这些访问器本质就是 `return CONST` 的包装。
> 逐个常量名**未逐一核对**（按函数名机械推断），实际迁移时需以 `config.py` 的真名为准。

---

## 复验命令

```bash
# 总数
grep -c "@deprecated" config.py        # → 36

# 单个访问器的真实调用点（含 def 行）
git grep -n "get_pulse" -- "*.py" | wc -l
```

**⚠ 口径**：`git grep` 会同时命中 `def get_pulse(...)` 与 `@deprecated` 装饰器之外的注释，
所以"1"= 只有定义自身；"5"= 定义 + 4 处真实引用。

---

## 本批不做

- 不删任何一个访问器（红线 §0-5）。
- 不改它们的实现（哪怕只是加个 `# TODO`）。
- 不合并/不重命名 `config.py` 里的常量。
