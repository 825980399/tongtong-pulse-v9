# 曈曈PulseNet v9.5 完整项目架构书
**整理日期**：2026-11-11
**总代码规模**：247个Python文件 + 6个Cython模块，核心代码约28万行

---

## 顶层目录结构
```
tongtong-pulse-v9/
├── main.py                     # 进程总入口
├── config.py                   # 全局配置中心（所有开关/渠道/阈值）
├── requirements.txt            # Python依赖
├── nucleus/                    # 内核层（脉冲总线/运行时/语义内核）
├── organs/                     # 仿生器官层（大脑/五脏/感知/运动/免疫）
├── utils/                      # 通用工具库
├── tools/                      # 运维/CI/分析脚本
├── ui/                         # 控制台/Web UI
├── data/                       # 运行时数据（监控/知识/日志）
├── logs/                       # 运行日志
└── docs/                       # 项目文档
```

---

## 一、根目录核心入口
| 文件 | 功能 |
|---|---|
| `main.py` | 曈曈主进程入口：启动所有器官、跑主循环、处理补丁自动apply/重启逻辑、加载所有器官到脉冲总线 |
| `config.py` | 全局配置中心：所有功能开关、LLM渠道配置、队列阈值、模型优先级、TTL参数全部在这里定义 |
| `cython_compile.py` | Cython模块编译脚本，把.pyx编译成.pyd |
| `run_dev.py` | 开发模式启动脚本，带热重载 |

---

## 二、nucleus/ 内核层（脉冲总线+运行时底座）
### nucleus/field/ 信息场（全局脉冲总线，所有器官通过它通信）
| 文件 | 功能 |
|---|---|
| `InfoField.py` | 核心：全局信息场，脉冲广播/条件匹配/分层路由/发布订阅，是所有器官通信的总线 |
| `event_layers.py` | 事件分层路由：L0生命线/L1对话/L2认知/L3后台，控制不同事件走哪个优先级队列 |
| `fanout_baseline.py` | 扇出统计基线：记录每个事件正常被多少个器官订阅，异常扇出告警 |

### nucleus/runtime/ 运行时指标
| 文件 | 功能 |
|---|---|
| `runtime_metrics.py` | 全进程运行指标：内存监控、GC统计、线程数、队列深度、健康度评分 |
| `gates.py` | CI/运行时门禁：事件字符串检查、静默except检查、语义守恒检查 |

### nucleus/llm/ LLM渠道层
| 文件 | 功能 |
|---|---|
| `channel_balance.py` | 渠道负载均衡：按优先级/成功率/当前负载选最优LLM渠道 |
| `channel_state_store.py` | 渠道健康账本：记录每个渠道成功/失败次数、熔断状态、月度复活时间 |

### nucleus/qica/ 本地语义内核（自主语义理解）
| 文件 | 功能 |
|---|---|
| `QICA.py` | 快速意图分类器：本地毫秒级判断用户问题意图，不走大模型 |
| `rules.py` | QICA规则词表：所有意图的关键词/正则规则 |

### nucleus/reasoning/ 推理层
| 文件 | 功能 |
|---|---|
| `local_ops.py` | 本地推理算子：sum/mean/count/ratio/quantify，不用大模型就能算 |
| `channel_client.py` | LLM统一调用客户端：封装所有渠道的HTTP请求、超时、错误处理 |
| `evidence_injection.py` | 证据注入：回答前把本地检索到的证据拼进prompt |
| `graceful_apply.py` | 补丁优雅应用：热加载补丁不重启主进程 |

### nucleus/self_index/ 自我索引（493批新建）
| 文件 | 功能 |
|---|---|
| `schema.py` | Self-Index统一结构：器官/事件/意图/连接关系四层结构 |
| `exporters.py` | 导出器：从运行时/代码动态导出器官清单、订阅关系、意图映射 |
| `store.py` | 本地缓存+落盘：把索引存到data/self_index/*.json |
| `fastpath.py` | 自我查询快速路径：听到"你有多少器官"本地直接答，不调大模型 |

---

## 三、organs/ 仿生器官层
### organs/brain/ 大脑层
| 文件 | 功能 |
|---|---|
| `PulseCortex.py` | 大脑皮层：对话总调度，接收用户输入、路由意图、委派推理任务、watchdog超时兜底 |
| `PulseInnerWorld.py` | 内在世界：多步推理执行、本地知识检索、深度思考、自我反思 |
| `pulse_inner_world_support.py` | 内在世界支撑：硬编码短语应答、规则匹配、基础逻辑判断 |

### organs/body/ 五脏六腑
| 文件 | 功能 |
|---|---|
| `PulseHeart.py` | 心脏：全局心跳、系统状态上报、负载检测 |
| `PulseStomach.py` | 胃：知识消化，把输入的文本消化成知识节点存进记忆库 |
| `PulseLiver.py` | 肝：知识吸收、语义关联发现、重复内容去重 |
| `PulseLung.py` | 肺：LLM调用出口，实际发HTTP请求到各大模型渠道，处理响应 |
| `PulseKidney.py` | 肾：数据过滤、敏感信息检测、垃圾信息清理 |

### organs/motor/ 运动层
| 文件 | 功能 |
|---|---|
| `PulseMouth.py` | 嘴：把回答输出到控制台/Web UI，控制说话节奏、过滤超时后的重复输出 |

### organs/senses/ 感知层
| 文件 | 功能 |
|---|---|
| `PulseEye.py` | 眼睛：Web UI看到用户进来、视觉输入处理 |
| `PulseEar.py` | 耳朵：语音输入、语音识别桥接 |
| `sensory_bridge.py` | 感官桥：本地Python sidecar桥接，处理TTS/语音输出 |

### organs/immune/ 免疫层
| 文件 | 功能 |
|---|---|
| `PulseWhiteCell.py` | 白细胞：安全检查，补丁语法校验、敏感操作拦截、异常拦截 |

### organs/core/ 核心系统
| 文件 | 功能 |
|---|---|
| `PulseSystemManager.py` | 系统管理器：器官生命周期管理、启动/停止/重启、线程池调度 |
| `PulseMetricsCollector.py` | 指标收集器：汇总所有器官的运行指标 |
| `PulseTouch.py` | 触觉层：用户交互触发、主动表达、定时器 |

---

## 四、utils/ 通用工具库
| 文件 | 功能 |
|---|---|
| `atomic_io.py` | 原子写文件：防止写一半崩溃损坏数据 |
| `pulse_tracer.py` | 链路追踪：记录每个对话从进来到出去经过了哪几跳 |
| `thread_budget.py` | 线程预算：控制全局线程数，防止无限开线程 |
| `thread_priority.py` | 线程优先级：把对话线程优先级调高，后台线程调低 |
| `time_utils.py` | 时间工具：时间戳、超时计算、TTL判断 |
| `causal_chain.py` | 因果链：记录每个脉冲的上下游依赖关系 |
| `dead_letter_ledger.py` | 死信账本：处理失败、超时的消息存起来后续重试 |
| `safe_hw_probe.py` | 硬件探针：读CPU/内存/磁盘使用率 |

---

## 五、tools/ 运维与CI工具
| 目录 | 功能 |
|---|---|
| `tools/ci/` | CI门禁脚本：pre-commit检查、语义守恒、事件字符串校验 |
| `tools/xingrui/` | 星轨专用脚本：台账快照、门禁运行、文档格式化 |
| `tools/m492_annotate_suggest.py` | 492批：意图样本建议标注脚本 |

---

## 六、核心数据流
```
用户输入 → PulseEye(感知) → PulseCortex(大脑皮层路由)
  → QICA本地意图分类 → Self-Index fastpath（自我问题本地答）
  → 走不通 → PulseInnerWorld(多步推理)
  → 需要大模型 → PulseLung(选渠道调LLM)
  → PulseMouth(嘴输出)
同时所有步骤都通过InfoField(信息场)广播给所有器官监听
```

---

## 补充：全量生产代码文件清单（无遗漏）

### 根目录其他文件
| 文件 | 功能 |
|---|---|
| `pulse_doctor.py` | 曈曈体检脚本：一键跑全维度健康检查、输出诊断报告 |
| `build_cython_all.py` | 一键编译所有Cython扩展模块 |
| `install_deps.py` | 一键安装所有依赖 |
| `start_pulse.bat` | Windows一键启动脚本 |

### nucleus/ 根目录其他文件
| 文件 | 功能 |
|---|---|
| `ssrf_guard.py` | HTTP安全护栏：禁止访问内网/敏感地址，防SSRF攻击 |
| `m490_diag.py` | 490批诊断工具：层观测写放大、证据注入埋点 |
| `m492_hypothesis_log.py` | 492批假设日志：记录多步推理的假设生成、后续支持证据 |
| `dialogue_process_trace.py` | 对话链路追踪：记录每个对话从进来到嘴输出的全跳数 |
| `organ_inventory.py` | 器官清单：静态扫描所有器官类，输出器官名称/位置/方法数 |
| `audit_problem_pool.py` | 审计问题池：记录所有待修复的问题，供自主进化引擎处理 |
| `patch_failure_experience.py` | 补丁失败经验库：记录哪些补丁修过什么bug，避免重复踩坑 |

### nucleus/evolution/ 自主进化闭环
| 文件 | 功能 |
|---|---|
| `EvolutionLoop.py` | 进化主循环：定期生成补丁、提交审批、应用补丁 |
| `LLMEvolutionEngine.py` | LLM驱动的进化引擎：用大模型生成自我优化补丁 |
| `approval_bridge.py` | 审批桥：连接自动审批和人工审批，verified/pending/approved状态流转 |
| `baseline_probe.py` | 红基线探针：每次补丁应用前跑基线测试，确保不破坏现有功能 |
| `EvolutionEffectVerifier.py` | 进化效果验证：补丁应用后跑测试，验证是不是真的修好了问题 |
| `cooldown_policy.py` | 冷却策略：补丁连续失败后进入冷却，避免无限重试 |
| `repair_funnel.py` | 修复漏斗：把生成的补丁按风险分级，低风险自动过，高风险人工审 |
| `self_verdict.py` | 自我裁决：判断这个补丁值不值得应用、有没有副作用 |
| `criteria_window.py` | 评分窗口：滚动统计最近补丁修复率，低于阈值就降级 |

### nucleus/reasoning/ 推理层其他文件
| 文件 | 功能 |
|---|---|
| `PatchManager.py` | 补丁管理器：pending_patches.json队列管理、补丁入队/出队/审批 |
| `SafeEvolutionExecutor.py` | 安全执行器：沙箱里跑补丁验证，崩了不影响主进程 |
| `AdaptiveQueryStrategyGenerator.py` | 自适应查询策略：根据用户问题类型选最优推理路径 |
| `m488_event_ledger.py` | 488批事件账本：记录每个事件的emitted/matched/handled/dropped |

### organs/ 其他器官
| 路径 | 功能 |
|---|---|
| `organs/brain/PulseCodeLearner.py` | 代码学习器：自动读自己的代码，生成器官职责说明书 |
| `organs/brain/PulseInterestModel.py` | 兴趣模型：记录曈曈对不同主题的兴趣度，主动探索新领域 |
| `organs/body/PulseNerve.py` | 神经：脉冲快速传导，低延迟消息通道 |
| `organs/body/PulseBlood.py` | 血液：数据流动，在器官之间传知识节点 |
| `organs/body/PulseBone.py` | 骨骼：结构支撑，全局配置/常量定义 |
| `organs/body/PulseHormone.py` | 内分泌：情绪/状态激素调节，影响推理模式 |
| `organs/body/PulseLegs.py` | 双腿：动作执行，执行外部操作/代码修改 |
| `organs/body/PulseDream.py` | 做梦：后台离线整理记忆、生成联想 |
| `organs/body/PulseUnconscious.py` | 潜意识：后台运行的无意识思考、动机生成 |
| `organs/immune/PulseAntibody.py` | 抗体：检测到异常时自动清除坏数据/坏补丁 |
| `organs/immune/PulseVaccine.py` | 疫苗：把修复后的问题加入免疫库，以后不再犯 |

### tools/ci/ 全量门禁脚本（35个）
| 文件 | 功能 |
|---|---|
| `cw2_t2e_ci_gate_silent_except.py` | 静默except门禁：禁止裸except:pass |
| `cw3_consistency_gate.py` | 语义守恒门禁：PulseInnerWorld AST指标不能随便变 |
| `cw3_ctx_stale_read_gate.py` | 陈旧读门禁：防止读到过期的配置/状态 |
| `check_silent_exc_arity.py` | 静默except参数检查 |
| `check_event_strings_gate.py` | 事件字符串门禁：所有事件名必须用常量不能写裸字符串 |
| `check_nul_files_gate.py` | NUL文件检查：防止提交空文件 |
| `check_pii_final_scan.py` | PII扫描：禁止提交身份证/密钥等敏感信息 |
| `check_red_baseline_gate.py` | 红基线门禁：不能让本来过的测试变红 |
| `check_requirements_declared_imports.py` | 依赖检查：import的库必须在requirements里 |
| `check_thread_spawn_baseline.py` | 线程数基线：不能随便开新线程超过基线 |
| `install_precommit_hook.py` | pre-commit钩子一键安装 |
| `size_ratchet.py` | 代码体积棘轮：不能随便加文件超过大小基线 |
| `trace_source_gate.py` | 链路追踪完整性检查 |
| `verify_fingerprint_gate.py` | 指纹校验：改了代码必须更新指纹 |

### tools/ 其他脚本
| 路径 | 功能 |
|---|---|
| `tools/xingrui/ledger_snapshot.py` | 星轨台账快照：一键导出当前批次进度/提交记录 |
| `tools/xingrui/gates_run.py` | 一键跑所有CI门禁 |
| `tools/xingrui/doc_style.py` | 文档格式校验 |
| `tools/xingrui/isolate_commit.py` | 隔离提交：把改动单独拆commit |
| `tools/xingrui/freeze_round.py` | 冻结轮次：停施工跑全量回归 |
| `tools/xingrui/memory_steady_report.py` | 内存稳态报告：分析内存增长是否正常 |
| `tools/senses/sensory_bridge.py` | TTS语音输出桥接脚本 |
| `tools/semantic/encoder_sidecar.py` | 语义编码sidecar：3.12 sidecar跑本地embedding |
| `tools/regression/dialog_regression.py` | 对话回归测试：跑历史对话确保不答非所问 |
| `tools/stress/collect_stress_baseline.py` | 压测基线采集 |

### ui/ 界面层
| 文件 | 功能 |
|---|---|
| `cli_main.py` | 命令行控制台交互界面 |
| `web_server.py` | Web UI后端：跑Web聊天界面 |

---

## 七、当前版本v9.5 正在做的核心方向
1. **Self-Index身体索引**：让曈曈能回答关于自己身体的问题，不套大模型模板
2. **自主语义理解**：核心语言理解自己做，大模型只是外脑，断网也能听懂基本话
3. **多步推理落地**：本地算子真跑通，计数/计算类问题不用大模型瞎编
4. **渠道健康治理**：所有LLM渠道统一熔断，403自动跳过，每月15号自动复活
