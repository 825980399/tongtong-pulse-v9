# Spec · 洞鉴全维度全逻辑链路深度审查（2026-11-24）

> 用途：在写正式报告前固化审查口径、证据账本、结论与验收标准，避免交付潦草或口径漂移。
> 性质：只读审查的**交付规格**；不涉及生产代码改动。

## 1. 目标与边界

- 交付物：`docs/洞鉴与星轨对话/分析报告/洞鉴_全维度全逻辑链路深度审查_20261124.md`
- 依据：`docs/洞鉴与星轨对话/任务书/洞鉴_全维度全逻辑链路深度审查_20261124.md`
- 基线 HEAD：`e345df4f521cf243fc7b9ebee0f759f40e9fc1c3`（2026-11-24T18:49:13）
- 取证时间：2026-11-24 18:52–19:06；活体 `pid27932@20261124-114741`，uptime ≈26,249s，threads 90，RSS 8,480.9MB
- 边界：不改代码/config/data，不启停进程，不跑 pytest/门禁，不发输入，不 git 提交
- 证据分级：已证（源码/数据可复算）/ 推断（由链路推出）/ 测不到（未跑/无数据）

## 2. 一句话主结论（报告一页结论的锚）

**曈曈的“器官、事件、审计、状态持久化”骨架是真的；但“进化出口、裁决回写、告警消费、可信度降权、记忆归因”这五条消费侧链路仍停在“有生产、无有效消费”，所以它是一个能跑的生命体，还不是一个能自我纠错的生命体。**

## 3. 必须写进报告的硬结论（均已复核）

### 3.1 P0

1. **进化出口停摆 4 天**：最后 `submitted>0`=11-20 22:20:25；补丁最后生成 11-20 14:47:48、最后应用 11-20 14:50:59（`data/patches/patch_history.json`）；今日 `submitted=0`（`data/metrics/evolution_effectiveness.json:last`）。
2. **裁决放行 ≠ 落地**：`self_verdict_ledger.jsonl` 134 条 final 中 `verdict=apply` 77 条，`applied=true` **0 条**（77/77 未应用）。
3. **`official_verdict` 仍是 `NOT_RUN`**（`data/reports/gate/official_verdict.json`，as_of 11-22 16:13:30）；消费者 4 处只读，读到的是常量；`patch_execution_dispatch.py:308/312` 对非 OPEN 一律 deferred。
4. **`patch_chain.state=ok` 是假绿**：`PulseMetricsCollector.py:667` 只在 `queue>0` 时判 degraded；`last_gen_at` 仅采集器自用（`PulseMetricsCollector.py:526-638`），无 watchdog/UI 读，4 天停摆不可见。
5. **审计告警只写不读**：`controller_audit_alerts` 仅 `PulseMetricsCollector.py:3423/3430` 写，全仓 0 读者；1h 窗口 total=6，`denied_spike` 门槛 20，告警永不触发。
6. **知识可信度只标不用**：`knowledge_trust.policy=annotate`、`penalty_active=false`、`queries=9/seen=27/seen_untrusted=0`；493.99 自述 `_knowledge_retrieve` 返回类型无法携带元数据。
7. **记忆归因面不可用**：`memory_by_organ.coverage=0.0015`（14,940/10,130,533），`rss_separable=false`，top10 合计约 52MB vs RSS 8,481MB（0.6%）。

### 3.2 P1

8. **状态双源漂移**：情绪内存 `满足/0.196` vs 持久 `满足/0.248`（`emotion_state.json` v23，11:48）；`life_state` 内存 interval 300/300 vs 持久 180/600（v90，15:41）。
9. **双审计一活一死**：`controller_audit.log` 146 行（success 69/denied 45/error 32）；`action_audit.jsonl` 已归档（仅手动工具读）。
10. **四套 URL 门禁 + 两套白名单**：`_check_permission`、`validate_outbound_url`、`is_safe_http_url`、`_check_domain_permission`；`url_whitelist`(5 域) vs `domain_whitelist`(15+ 域)。
11. **事件面大量沉默**：186 个唯一事件中 95 个今日账本零出现；28 个无窄订阅；`PulseBloodVessel` 的 `["*"]` 通配掩盖零投递。
12. **事件计数口径不一**：`pulse.emitted=13,733` vs `completed=111,813`；`heart.beat` handled 45,456 > matched 44,574（+882）。
13. **世界模型“看着健康、验证已死”**：hit_rate 0.9004，但 `effect_verify_state=stale`、age=339,821s（3.93 天）。
14. **工具面名义存在**：hourly `controller.operations=13`、`files_read=0`、`urls_opened=4`。
15. **68% vs 0% 是口径混用**：68.4%=`problem_fixed_true 67 / applied_total 98`（累计）；0%=滚动 50 轮 `fix_rate`。上一版报告把两者写成“断崖”需在本文**纠正**；真实停摆点是 11-20 22:20。

### 3.3 P2

16. `link_status` 只监控 3 条链（eye→visual→chat→mouth），67 个运行器官未覆盖。
17. 设计文档 24 份：✅11 / 🟡10 / ❌1 / ⏸2；暂缓 7 份全 ⏸；空头设计清单 10 项。
18. 七柱：自知 41.28%（call_graph）、自主 applied 7/98 且 4 天断档、自进 submitted=0、通神 0.5934、联世 0.9004、具身 57 器官在观测、育我 WAL 4.1 次/天。
19. 三指标：转速不可算（无 submitted→verdict 配对）、精度 0.0714（7/98）、吞吐 0（official）/2.14 圈/天（self_verdict 旁证，非验收口径）。

## 4. 报告结构（正式交付）

1. 报告头：HEAD/取证时间/PID/边界/证据分级
2. 〇 一页结论（白话 10 条 + 一句话拍板）
3. 一 维度1 全逻辑链路
   - 1.1 产出（≥5 证据 + 去向表）
   - 1.2 消费（≥5 证据 + 消费者矩阵）
   - 1.3 孤岛（≥5 证据 + 量化：95/186 事件、8 类产物）
   - 1.4 逻辑冲突（≥5 证据）
   - 1.5 逻辑未闭环（≥5 证据，断链位置具名）
   - 1.6 逻辑薄弱（≥5 证据 + 补强方向）
   - 1.7 逻辑缺陷（≥5 证据，P0/P1/P2 分级）
   - 1.8 维度1 汇总表
4. 二 维度2 设计文档落地（24+7 表 + 统计 + 空头清单）
5. 三 维度3 七柱 + 三指标（目标/实测/缺口/顺序 + 三指标断链）
6. 四 维度4 对标（Agent / LLM / 人类认知 三表，每格“已具备/薄弱/缺失/建议”）
7. 五 新债务清单（编号 + 白话 + 去向：路灯/烛微/星轨自办/暂缓）
8. 六 自我审查置信度（硬证据/推断/测不到 三列）
9. 七 给小林的一句话拍板

## 5. 关键证据账本（报告中引用）

| 编号 | 锚点 | 值/结论 |
|---|---|---|
| H1 | `data/monitor/health_snapshot.json` | pid27932；beat 1953；threads 90；RSS 8480.9MB；is_leak_signal=true |
| H2 | `data/monitor/health_snapshot_hourly.json` | organs 67 runtime/56 declared；nodes 17,412（9842/7430/140）；controller 13/0/4；link_status 3 条 |
| H3 | `data/monitor/controller_audit.log` | 146 行；success 69/denied 45/error 32；今日 67 行 |
| H4 | `nucleus/observability/controller_audit_reader.py:140/268/316` | snapshot/health_summary/check_alerts 读侧已落 |
| H5 | `organs/core/PulseMetricsCollector.py:3421-3430` | controller_audit 入 health；alerts 只写无读 |
| H6 | `data/metrics/evolution_effectiveness.json` | rounds 51；zero_streak 153；history 50 全 0；submitted 0 |
| H7 | `data/patches/patch_history.json` | 112 条；applied 98；verified 111；problem_fixed 67；末次 11-20 14:50 |
| H8 | `data/patches/self_verdict_ledger.jsonl` | final 134；apply 77；applied_true 0 |
| H9 | `data/reports/gate/official_verdict.json` | NOT_RUN；as_of 11-22 16:13:30 |
| H10 | `data/patches/pending_patches.json` | `[]`；11-24 11:48 归档；resolved 19 条 |
| H11 | `organs/core/PulseMetricsCollector.py:660-670` | queue=0/apply=0 ⇒ state=ok |
| H12 | `data/world_model/hit_rate_state.json` + health | hit 0.9004；effect_verify stale 339,821s |
| H13 | health `memory_by_organ` | coverage 0.0015；attributed 14,940；rss_separable=false |
| H14 | health `knowledge_trust` | policy annotate；penalty_active=false；seen_untrusted 0 |
| H15 | health `drain` | encoder.stdout live；lines 0；7h |
| H16 | `data/metrics/llm_dependency.json:derived` | llm_call 25,217；local_decision 0.5934；dependency 0.4066 |
| H17 | `emotion_state.json` v23 / health | 0.248 vs 0.196 |
| H18 | `life_state.json` v90 / health | 180/600 vs 300/300；3.5h 未落盘 |
| H19 | `nucleus/const.py` 事件类 | 186 唯一事件；今日账本 93 个；95 个零出现；28 个无窄订阅 |
| H20 | `nucleus/field/InfoField.py:3902/4762` | 唯一订阅入口 register_condition |
| H21 | 事件账本 11-24 | heart.beat 1938/44574/44825；time.tick 427/25193/24766 |
| H22 | health `backpressure` | L0-L3 rejected 0；L2 aggregated 436；L3 depth 4 |
| H23 | health `organ_lock_wait` | 肝 1823 次/529s；内在世界 393 次/max 73.8s；肺 25 次/max 21.6s |
| H24 | health `social_emotions` | 感激/自豪/愧疚/羞耻 全 0 |
| H25 | `data/self_awareness/analyzer_runs.jsonl` | call_graph 53.6s；解析率 41.28% |
| H26 | `docs/04_设计文档`（24）/`暂缓考虑`（7） | 11/10/1/2；7 全 ⏸ |
| H27 | `nucleus/knowledge_access_layer.py` 消费 | 仅胃/肝/肾 3 器官接入 |
| H28 | `PulseHormones.py:447-458/970-1006` | 情绪双落盘 |
| H29 | `PulseLiver.py:345` | self_origin_audit.jsonl 写 7423 行/3.6MB，0 读者 |
| H30 | `utils/pulse_tracer.py:960` | pulse_orphans_*.jsonl 0 读者（pulse_orphans.json 有 UI 读） |

## 6. 债务编号与去向规则

- 编号：续用 `G-23` 起，避免与既往 G-01~G-22 冲突。
- 去向四选一：排路灯（小刀即可）/ 排烛微（需前置分析）/ 星轨自办（跨批裁决）/ 暂缓（记录）。
- 每条必须含：P 级、白话结论、证据锚点、建议去向。

## 7. 验收标准

1. 报告文件存在，章节 〇~七齐全，维度1 七类每类 ≥5 条具名证据。
2. 每个数字可回溯到 `file:line` 或 `data/` 文件 + 字段；无“应该/大概”。
3. 明确纠正上一版“68%→0% 断崖”的口径误读。
4. 七柱/三指标全部为重跑值，不引用 10-21 台账旧值。
5. 新债务清单 G-23 起连续编号，含去向。
6. 结尾给出“给小林的一句话拍板”。

## 8. 需批准的事项

- 批准本 spec 后，按第 4 节结构直接产出正式报告（预计 700–900 行，与烛微同级细度）。
- 不在本任务中施工、不排批次、不改代码。
