# -*- coding: utf-8 -*-
"""
PulseCore.py —— 脉冲核心

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 脉冲信号生成与传播核心引擎
机制: 基于PulseCore类实现，包含10个核心方法
定位: 脉冲核心层
"""

import threading
import time
import logging

logger = logging.getLogger("pulse.resonance")

# 204批·刀3：共振权重映射默认增量（发射频次语义；pulse 无 amplitude，固定步长）
_RESONANCE_DEFAULT_DELTA = 1.0

# 207批·刀2：共振映射分布 INFO 采样周期（仅 RESONANCE_WEIGHT_MAP_ENABLED=True 时计数）
_RESONANCE_DISTRIBUTE_EVERY = 500

from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from nucleus._silent_except import silent_exc
from utils.pulse_tracer import log_emit
from nucleus.const import (
    ChatEvent,
    EarEvent,
    Event,
    HeartEvent,
    InterestEvent,
    KnowledgeEvent,
    MouthEvent,
    ReflectionEvent,
    SubconsciousEvent,
    SystemEvent,
    VascularEvent,
)

# ★暂缓项1：脉冲结构 TypedDict 契约（编译期检查，零运行时开销）
from nucleus.pulse_types import DEFAULT_AMPLITUDE, Pulse

# 层级默认映射表（当 emit 未指定 layer 时自动推断）
_DEFAULT_LAYER_MAP = {
    HeartEvent.BEAT: "L0",
    HeartEvent.ALIVE: "L0",
    SystemEvent.BOOT: "L0",
    SystemEvent.STOP: "L0",
    SystemEvent.ALARM: "L0",
    SystemEvent.ERROR: "L0",
    VascularEvent.SILENT_ORGAN: "L0",
    Event.CHAT_MESSAGE: "L1",
    ChatEvent.INITIATIVE: "L1",
    MouthEvent.SPEAK: "L1",
    MouthEvent.REPLY: "L1",
    EarEvent.HEARD: "L1",
    EarEvent.INTENT_DETECTED: "L1",
    ReflectionEvent.INSIGHT: "L1",
    InterestEvent.CHANGED: "L1",
    KnowledgeEvent.WRITTEN: "L2",
    KnowledgeEvent.COMPRESSED: "L2",
    KnowledgeEvent.RAW: "L2",
    Event.DIGEST_KNOWLEDGE: "L2",
    "purge.check": "L3",
    "purge.result": "L3",
    Event.CURIOSITY_TICK: "L3",
    SubconsciousEvent.EXPLORE: "L3",
}


def _m483_emit_deadline_ms(layer, explicit):
    """★483刀3：emit 单点写 deadline_ms。显式优先，否则按层查兜底表。

    读配置失败 / 值坏 ⇒ 0（= 该条不设 SLA），绝不猜一个会丢脉冲的值。
    """
    if explicit is not None:
        if isinstance(explicit, bool) or not isinstance(explicit, (int, float)):
            return 0
        return max(0, int(explicit))
    import config as _cfg483
    _tbl = getattr(_cfg483, "PULSE_DEADLINE_MS_BY_LAYER", None)
    if not isinstance(_tbl, dict):
        return 0
    _v = _tbl.get(str(layer or ""), 0)
    if isinstance(_v, bool) or not isinstance(_v, (int, float)):
        return 0
    return max(0, int(_v))


class PulseCore:
    """
    脉冲核心引擎（v9.5 终极完整版）
    
    管理所有脉冲的完整生命周期。
    脉冲的实际路由由 InfoField 按 layer 异步分发。
    """

    def __init__(self, max_completed_fingerprints: int = 5000):
        # 493.7-2.1：类级单例注册（供 action_executor 取 PulseCore 实例发控制事件）
        PulseCore._instance = self
        self._completed_fingerprints: OrderedDict = OrderedDict()
        self._max_fingerprints = max_completed_fingerprints

        self._execution_lock = threading.Lock()

        # 全局统计
        self._total_emitted = 0
        self._total_completed = 0
        self._total_timeout = 0
        self._total_duplicated = 0
        # ★493.109 刀1（烛微 #4）：**per-event 发射计数**（只读观测；不改 total_* 语义）。
        #   为什么要建：`link_status` 只判"订阅关系"，`emitted=0` 也照报 connected
        #   ——「声明存在」被读成「链路畅通」。本表给每个事件类型一个真实发射次数。
        #   并发：复用 `_counter_lock`（:126），不新增锁；热路径只做一次 dict 自增。
        self._event_emit_counts: dict[str, int] = {}

        # v9.5 新增: 按 layer 的发射统计
        self._layer_stats: dict[str, int] = {"L0": 0, "L1": 0, "L2": 0, "L3": 0}
        self._layer_stats_lock = threading.Lock()
        # ★7-1/P1-13：_total_emitted 参与 pulse_id 生成（:151），
        #   属「读-改-写后再读」的标识计数器而非纯统计：并发下两个脉冲
        #   可能自增后读到同一个值，序号不再单调。
        #   单独一把锁，不与 _execution_lock 混用——既避免扩大临界区，
        #   也避免与既有锁块嵌套（threading.Lock 不可重入，嵌套即死锁）。
        self._counter_lock = threading.Lock()

        self.info_field = None
        self.oscillon_field = None
        self._classical_mode = True

        # v9.5: 是否启用自动 layer 推断
        self._auto_layer = True

    # ========== 框架注入接口 ==========

    def set_info_field(self, info_field):
        self.info_field = info_field
    def set_oscillon_field(self, oscillon_field):
        self.oscillon_field = oscillon_field
        self._classical_mode = False
    def is_classical_mode(self) -> bool:
        return self._classical_mode

    # ========== 脉冲创建（v9.5 终极版） ==========

    def emit(self, source_organ: str, event_type: str,
             payload: dict | None = None, priority: int = 5,
             ttl_ns: int = 5_000_000_000,
             layer: str | None = None,
             intent: str | None = None,
             target_organ: str = "",
             deadline_ms: int | None = None) -> Pulse:
        """
        创建一个脉冲（v9.5: 原生支持 layer）。
        
        Args:
            source_organ: 来源器官名称
            event_type:  事件类型（如 HeartEvent.BEAT）
            payload:     载荷数据
            priority:    优先级 0-10
            ttl_ns:      有效期（纳秒），默认 5 秒
            deadline_ms: 执行 SLA（毫秒，483批）。None ⇒ 按层查默认表；
                         显式值优先。字段与 ttl_ns 同级，**不进 payload**。
            layer:       脉冲层级（v9.5 新增）。
                          - 'L0' 生命线（心跳/熔断/告警）
                          - 'L1' 实时交互（对话/意图）
                          - 'L2' 认知思考（知识/推理）
                          - 'L3' 后台自主（清理/演化）
                          - None 时自动推断（默认规则 + 兜底 L1）
        Returns:
            完整的 Pulse 字典
            
        """
        # ★第224批·刀1：wire 侧断言——target_organ 必须为 str。
        #   追源根因：BasePulseOrgan._emit(...)→_send(...) 位置参数错位（_send 第3位形参
        #   恰为 target_organ，却收到 _emit 传入的整型 priority）→ int 3 幽灵注入 wire 本体。
        #   共振入口 _resonance_weight_update 直读 wire 本体（不经 log_emit 归一层），
        #   故须在 emit 构建处拦截：非 str 归一为空串并告警，闭环幽灵突触。
        if not isinstance(target_organ, str):
            logger.warning(
                "PulseCore.emit: target_organ 非 str 类型=%.80r（疑似 _emit→_send 位置参数错位幽灵源，已归一为空串；organ=%s event=%s）",
                target_organ, source_organ, event_type)
            target_organ = ""
        with self._counter_lock:
            self._total_emitted += 1
            # ★493.109 刀1（烛微 #4）：per-event 发射计数（复用本锁，不新增锁）。
            #   热路径零日志、零 IO、零异常抛出（dict 自增在锁内开销可忽略）。
            _m493109_et = str(event_type)
            self._event_emit_counts[_m493109_et] = (
                self._event_emit_counts.get(_m493109_et, 0) + 1)
            # 立刻取回本次自增后的序号供下方 pulse_id 使用。
            # 若出了锁再读 self._total_emitted，可能读到别的线程已改写的
            # 值，两个脉冲就会拿到相同序号——那样加锁也就失去意义。
            _emit_seq = self._total_emitted

        # 自动推断 layer（如果未显式指定）
        if layer is None and self._auto_layer:
            layer = self._infer_layer(event_type)
        elif layer is None:
            layer = "L1"
        # ★379刀3（DJ4-02）：显式 L3 的生命线/节拍/快照类，按语义归 L1。
        #   为什么必须修在 emit 收口而不是各发射点：发射点散在 117 处，
        #   逐处改必然漏；而"事件语义 → 层级"是一条规则，应只有一处真源。
        layer = self._m379_resolve_layer(event_type, layer)

        # 更新 layer 统计
        with self._layer_stats_lock:
            if layer in self._layer_stats:
                self._layer_stats[layer] += 1
            else:
                self._layer_stats[layer] = 1

        pulse_id = (
            f"pulse:{source_organ}:{event_type}:"
            f"{time.time_ns()}:{_emit_seq}"
        )

        pulse: Pulse = {
            "pulse_id": pulse_id,
            "source_organ": source_organ,
            "event_type": event_type,
            "priority": priority,
            "layer": layer,                       # v9.5: 层级标记
            "intent": intent or "",               # P1预埋落地: 脉冲意图标记
            "timestamp_ns": time.time_ns(),
            # 五维信息（预留）
            "time_dim": {"created_at": time.time()},
            "space_dim": {"path": ""},
            "state_dim": {"state": "active"},
            "logic_dim": {"call_chain": [source_organ]},
            "memory_dim": {"frequency_signature": 0.0, "linked_nodes": [], "hebbian_weight": 0.0},
            # 载荷与生命周期
            "payload": payload or {},
            "ttl_ns": ttl_ns,
            "status": "created",
            "amplitude": DEFAULT_AMPLITUDE,
            "target_organ": target_organ,   # 207批·刀1：标注制目标器官（语义标注，非路由键）
        }
        # ★483刀3：deadline_ms 必须与 ttl_ns 同级（**不能进 payload** ——
        #   business_fingerprint 对 payload 全字段精确哈希，塞进去会让同一业务
        #   事件每次 emit 产生不同指纹 ⇒ 去重直接失效）。117 个发射点一个都不改，
        #   只在这唯一收口处按层兜底；显式形参优先。
        pulse["deadline_ms"] = _m483_emit_deadline_ms(layer, deadline_ms)
        # ★第226批（新方向·方向调整引导）：log_emit 下沉到 emit 内部 → 单点全覆盖双轨
        #   原打点仅挂 BasePulseOrgan._send 且受 DEBUG_PULSE_TRACE 门控；直连 pulse_core.emit
        #   的轨B（PulseEyes.stream_frame / heart.beat / info_field.publish(emit) 等）绕过 _send
        #   → 97.5% emit 未命中（join 断裂）。下沉后两轨合一（均经此单点打点）。
        import config
        if getattr(config, "DEBUG_PULSE_TRACE", False):
            log_emit(source_organ, event_type, layer, pulse_id,
                     pulse.get("amplitude", DEFAULT_AMPLITUDE),
                     pulse.get("target_organ", ""),
                     ttl_ns=pulse.get("ttl_ns", None),
                     correlation_id=pulse.get("payload", {}).get("correlation_id", ""))
        # 203批·接入执行后端：默认关闭（SPIKE_BACKEND_ENABLED=False）零行为变化；
        # 开启后调用 PythonSNNBackend.emit（当前为空实现，真实脉冲流接线待后续批次）。
        self._spike_backend_emit(pulse)
        self._resonance_weight_update(pulse)  # 204批·刀3：共振权重映射接入（默认关）
        return pulse

    # ========== 执行后端接入（203批） ==========

    def _get_spike_backend(self):
        """惰性取脉冲执行后端；默认关闭返回 None（零运行时开销）。

        接入点仅 PulseCore（守 202 批「未授权接入点」口径），不触碰器官代码。
        """
        import config
        if not getattr(config, "SPIKE_BACKEND_ENABLED", False):
            return None
        from nucleus.synapsys.SpikeExecutionBackend import get_spike_backend
        return get_spike_backend()

    def _spike_backend_emit(self, pulse) -> None:
        """发射侧接入：将脉冲交给执行后端（默认关闭即零行为）。"""
        backend = self._get_spike_backend()
        if backend is not None:
            backend.emit(pulse)

    def on_spike(self, spike) -> None:
        """收到一个脉冲（203批·接入执行后端，仅转发，不改分发逻辑）。

        任务书称 PulseCore 有 on_spike 方法，实测为前置分析误记（PulseCore 无此方法）；
        此处按意图补一个纯转发薄方法，受同一开关门控。
        """
        backend = self._get_spike_backend()
        if backend is not None:
            backend.on_spike(spike)

    # ========== 共振权重映射接入（204批·刀3·D#2解封）==========

    def _get_resonance_detector(self):
        """惰性取共振检测器单例；默认关闭返回 None（零运行时开销）。"""
        import config
        if not getattr(config, "RESONANCE_WEIGHT_MAP_ENABLED", False):
            return None
        from nucleus.synapsys.ResonanceDetector import get_detector
        return get_detector()

    def _resonance_weight_update(self, pulse) -> None:
        """发射侧接入共振权重映射（默认关闭即零行为）。

        207批·刀2（B5 案C回退式）：post = target_organ if 非空 else event_type
        （时间轴自然插值，无迁移刀）。encoding_type 记双口径：
        'real' = post 取自器官声明的真实 target_organ；
        'simplified' = target_organ 为空、回退到 event_type（简化对）。
        仅 RESONANCE_WEIGHT_MAP_ENABLED=True 时执行；每 N 次更新打分布 INFO（生死闸）。
        """
        detector = self._get_resonance_detector()
        if detector is not None:
            _tgt = pulse.get("target_organ", "") or ""
            if _tgt:
                _post = _tgt
                _enc = "real"
            else:
                _post = pulse.get("event_type", "")
                _enc = "simplified"
            detector.update_weight(
                pulse.get("source_organ", ""),
                _post,
                _RESONANCE_DEFAULT_DELTA,
                encoding_type=_enc,
            )
            # 207批·刀2：映射点分布生死闸（仅启用时计数）
            self._resonance_update_count = getattr(self, "_resonance_update_count", 0) + 1
            if self._resonance_update_count % _RESONANCE_DISTRIBUTE_EVERY == 0:
                _dist = detector.get_mapping_distribution()
                logger.info("PulseCore.resonance 映射分布: 累计=%d 突触=%d real=%d simplified=%d",
                            self._resonance_update_count, _dist["synapses"],
                            _dist["real"], _dist["simplified"])

    #: ★379刀3（DJ4-02）：**生命线 / 节拍 / 器官互调 / 快照巡检**类事件前缀。
    #:   这类事件的性质是"系统活着就会一直发"，不是"自主推理"，按任务书规则归 L1。
    #:   ★刻意不含 `eyes.`：相机帧占全量 74.78%，而 L2/L3 才带 TTL+随机降载
    #:   （InfoField:634/642），把它挪进 L1 等于拆掉泄压阀 ⇒ 队列必炸。
    _M379_LIFELINE_PREFIXES = (
        "heart.", "energy.", "touch.", "spinal.", "hormones.",
        "proprioception.", "metrics.", "curiosity.",
        "system.status.", "snapshot.", "organ.",
    )

    #: ★379刀3（DJ4-02）：已经是 L0/L1 的不动（只纠正"高报"为 L3 的那些）。
    _M379_LOWERABLE_LAYERS = ("L2", "L3")

    def _m379_is_lifeline(self, event_type: str) -> bool:
        """事件是否属生命线/节拍/快照巡检类（纯字符串判定，无副作用）。"""
        _e = str(event_type or "")
        return any(_e.startswith(_p) for _p in self._M379_LIFELINE_PREFIXES)

    def _m379_resolve_layer(self, event_type: str, layer: str) -> str:
        """★379刀3（DJ4-02）：把生命线类的 L2/L3 **归一到 L1**（灰度开关可关）。

        返回最终层级。关闭开关时原样返回（逐字回到改前行为）。
        """
        if layer not in self._M379_LOWERABLE_LAYERS:
            return layer
        if not self._m379_lifeline_fix_on():
            return layer
        if not self._m379_is_lifeline(event_type):
            return layer
        self._m379_note_downgrade(event_type, layer)
        return "L1"

    @staticmethod
    def _m379_lifeline_fix_on() -> bool:
        """灰度开关 `ENABLE_M379_LIFELINE_LAYER`（默认开：本批 P0 要的就是它生效）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M379_LIFELINE_LAYER", True))
        except Exception as _e:
            silent_exc(_e, where="PulseCore::_m379_lifeline_fix_on", level="debug")
            return True

    def _m379_note_downgrade(self, event_type: str, was: str) -> None:
        """每个 (event_type, 原层) 只记一次 —— 热路径上 9 万次 emit 不能逐条打日志。"""
        try:
            _seen = self.__dict__.setdefault("_m379_downgrades", set())
            _k = (str(event_type or ""), str(was))
            if _k in _seen:
                return
            _seen.add(_k)
            logger.info("[379刀3] 生命线归层 %s→L1（原层 %s；每类只记一次）",
                        event_type, was)
        except Exception as _e:
            silent_exc(_e, where="PulseCore::_m379_note_downgrade", level="debug")

    def _infer_layer(self, event_type: str) -> str:
        """
        根据事件类型推断默认层级（v9.5 新增）。
        如果无匹配则返回 'L1'。

        ★379刀3（DJ4-02）：先过生命线规则 —— 避免"显式没传 layer 时"漏判。
        ★484刀2：注册表开启时它是唯一真源；关闭时逐字回旧路径（D8 双路径）。
        """
        if self._m484_registry_on():
            from nucleus.event_layers import EVENT_LAYER_MAP, UNKNOWN_LAYER
            _hit = EVENT_LAYER_MAP.get(str(event_type or ""))
            if _hit is not None:
                return _hit
            logger.warning("[484刀2] 事件未登记分层，兜底 %s: %s",
                           UNKNOWN_LAYER, event_type)
            return UNKNOWN_LAYER
        if self._m379_is_lifeline(event_type) and self._m379_lifeline_fix_on():
            return "L1"
        if event_type in _DEFAULT_LAYER_MAP:
            return _DEFAULT_LAYER_MAP[event_type]
        return "L1"

    @staticmethod
    def _m484_registry_on() -> bool:
        """484-2 灰度开关（默认开，置 False 逐字回旧路径）。"""
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M484_EVENT_REGISTRY", True))
        except Exception as _e:
            silent_exc(_e, where="PulseCore::_m484_registry_on", level="debug")
            return True

    def set_auto_layer(self, enabled: bool):
        """启用/禁用自动 layer 推断"""
        self._auto_layer = enabled

    # ========== 脉冲分发（保留兼容，调度由 InfoField 主导） ==========

    def dispatch(self, pulse: dict[str, Any],
                 handler: Callable | None = None,
                 timeout_ns: int = 3_000_000_000) -> dict[str, Any]:
        """
        分发一个脉冲（v9.5: 保留原有同步分发逻辑）。
        实际业务调度由 InfoField 按 layer 异步分发，此方法作为兜底或测试用。
        注意：timeout_ns 为「事后审计阈值」——Python 无法中断运行中的 handler，
        超时仅标记状态并计入统计，不会真正中止执行。
        """
        pulse_id = pulse.get("pulse_id", "unknown")

        # ★INFRA-1修复: 幂等键改为「业务指纹」而非唯一 pulse_id，
        #   使真正重复的业务事件能被去重；无业务载荷时回退 pulse_id（保持原行为）
        dedup_key = self._business_fingerprint(pulse) if pulse.get("payload") else pulse_id

        if self._is_duplicate(dedup_key):
            with self._counter_lock:
                self._total_duplicated += 1
            pulse["status"] = "duplicate"
            return {"status": "duplicate", "pulse_id": pulse_id, "reason": "已执行过"}

        if handler is None:
            self._mark_completed(dedup_key)
            pulse["status"] = "completed"
            return {"status": "completed", "pulse_id": pulse_id, "note": "无处理函数"}

        start_ns = time.time_ns()
        try:
            result = handler(pulse)
            elapsed_ns = time.time_ns() - start_ns
            if elapsed_ns > timeout_ns:
                with self._counter_lock:
                    self._total_timeout += 1
                pulse["status"] = "timeout"
                self._mark_completed(dedup_key)
                return {"status": "timeout", "pulse_id": pulse_id, "elapsed_ms": elapsed_ns / 1_000_000}

            self._mark_completed(dedup_key)
            with self._counter_lock:
                self._total_completed += 1
            pulse["status"] = "completed"
            return {"status": "completed", "pulse_id": pulse_id, "result": result, "elapsed_ms": elapsed_ns / 1_000_000}
        except Exception as e:
            silent_exc(e, where="nucleus/pulse/PulseCore.py::dispatch.473", level="debug")
            elapsed_ns = time.time_ns() - start_ns
            with self._counter_lock:
                self._total_timeout += 1
            pulse["status"] = "error"
            self._mark_completed(dedup_key)
            return {"status": "error", "pulse_id": pulse_id, "error": str(e), "elapsed_ms": elapsed_ns / 1_000_000}

    # ========== 并发竞争消解 ==========

    def sort_by_priority(self, pulses: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(pulses, key=lambda p: (-p.get("priority", 5), p.get("timestamp_ns", 0)))

    def destroy(self, pulse: dict[str, Any]):
        pulse["status"] = "destroyed"
        pulse["payload"] = None

    # ========== 幂等保护 ==========

    def business_fingerprint(self, pulse: dict[str, Any]) -> str:
        """公开封装 _business_fingerprint，供信息场调用（规则14）"""
        return self._business_fingerprint(pulse)

    def _business_fingerprint(self, pulse: dict[str, Any]) -> str:
        """返回脉冲的业务级指纹（稳定去重键）。

        代表同一业务事件的不同脉冲（相同来源/类型/目标/意图/载荷）
        会折叠为同一指纹，从而实现真正的重复事件去重；
        与原先基于唯一 pulse_id 的去重相比，不会再因 time.time_ns()
        与 _total_emitted 而永远不命中。
        """
        import hashlib
        import json
        payload = pulse.get("payload") or {}
        payload_key = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        source = pulse.get("source_organ", "")
        event_type = pulse.get("event_type", "")
        target = pulse.get("target_organ", "") or pulse.get("target", "")
        intent = pulse.get("intent", "") or ""
        base = f"{source}|{event_type}|{target}|{intent}|{payload_key}"
        digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:32]
        return f"biz:{digest}"

    def _is_duplicate(self, pulse_id: str) -> bool:
        with self._execution_lock:
            return pulse_id in self._completed_fingerprints

    def notify_completed(self, pulse: dict[str, Any] | None = None) -> None:
        """★P0修复：公开完成通知接口，供 InfoField 分发完成后调用。

        原 _total_completed 只在未被实际调用的 execute() 中增加，
        导致运行日志显示"发射9857 完成0"。
        """
        try:
            if pulse and pulse.get("payload"):
                _key = self._business_fingerprint(pulse)
            else:
                _key = pulse.get("pulse_id", "unknown") if pulse else "unknown"
            with self._execution_lock:
                self._completed_fingerprints[_key] = time.time()
                while len(self._completed_fingerprints) > self._max_fingerprints:
                    self._completed_fingerprints.popitem(last=False)
                self._total_completed += 1
        except Exception as e:
            silent_exc(e, where="nucleus.pulse.PulseCore::notify_completed L294", level="debug")

    def _mark_completed(self, pulse_id: str):
        with self._execution_lock:
            self._completed_fingerprints[pulse_id] = time.time()
            while len(self._completed_fingerprints) > self._max_fingerprints:
                self._completed_fingerprints.popitem(last=False)

    # ========== 统计信息（v9.5 增强） ==========

    def get_stats(self) -> dict[str, Any]:
        with self._layer_stats_lock:
            layer_counts = dict(self._layer_stats)
        # ★493.109 刀1（烛微 #4）：per-event 发射计数的**拷贝**（不返回内部 dict 本体，
        #   防止外部修改；读也在 `_counter_lock` 内，避免读到自增中途）。
        with self._counter_lock:
            _m493109_event_counts = dict(self._event_emit_counts)
        return {
            "total_emitted": self._total_emitted,
            "total_completed": self._total_completed,
            "total_timeout": self._total_timeout,
            "total_duplicated": self._total_duplicated,
            "event_emitted": _m493109_event_counts,   # ★493.109 刀1：{event_type: 次数}
            "cached_fingerprints": len(self._completed_fingerprints),
            "layer_stats": layer_counts,              # v9.5 新增
            "auto_layer": self._auto_layer,           # v9.5 新增
            "classical_mode": self._classical_mode,
        }


# ========== 自测 ==========
if __name__ == "__main__":
    print("=== PulseCore v9.5 终极版自测 ===\n")

    core = PulseCore()

    # 1. layer 显式指定
    p0 = core.emit("心脏", HeartEvent.BEAT, priority=7, layer="L0")
    assert p0["layer"] == "L0", "显式 layer 失败"
    print(f"1. 显式 L0: layer={p0['layer']} ✅")

    # 2. 自动推断 layer
    p1 = core.emit("胃", Event.DIGEST_KNOWLEDGE)
    assert p1["layer"] == "L2", f"自动推断失败: {p1['layer']}"
    print(f"2. 自动推断 L2: event=digest.knowledge, layer={p1['layer']} ✅")

    p2 = core.emit("耳朵", Event.CHAT_MESSAGE)
    assert p2["layer"] == "L1", f"自动推断失败: {p2['layer']}"
    print(f"3. 自动推断 L1: event=chat.message, layer={p2['layer']} ✅")

    p3 = core.emit("潜意识", Event.CURIOSITY_TICK)
    # ★379刀3：curiosity.* 属"节拍类"，按新规则归 L1（原断言 L3 是改前口径）。
    assert p3["layer"] == "L1", f"自动推断失败: {p3['layer']}"
    print(f"4. 节拍类归 L1: event={Event.CURIOSITY_TICK}, layer={p3['layer']} ✅")

    # 未知事件默认 L1
    p4 = core.emit("未知", Event.UNKNOWN_EVENT)
    assert p4["layer"] == "L1", f"未知事件默认失败: {p4['layer']}"
    print(f"5. 默认 L1: event=unknown.event, layer={p4['layer']} ✅")

    # 6. 分层统计
    stats = core.get_stats()
    print(f"6. 分层统计: {stats['layer_stats']}")

    # 7. 幂等保护
    def handler(p): return {"ok": True}
    r1 = core.dispatch(p0, handler=handler)
    r2 = core.dispatch(p0, handler=handler)
    assert r2["status"] == "duplicate", "幂等保护失效"
    print(f"7. 幂等保护: {r2['status']} ✅")

    print(f"\n8. 总览: 发射{stats['total_emitted']} 完成{stats['total_completed']} 超时{stats['total_timeout']} 重复{stats['total_duplicated']}")
    print("=== 自测全部通过 ===")


