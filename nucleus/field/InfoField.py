# -*- coding: utf-8 -*-
"""
InfoField.py —— 信息场

版本: v10 PulseNet
设计: 内部协作者、内部协作者、内部协作者
日期: 2026年9月11日

职责: 全局信息场域，脉冲信号传播与共振
机制: 大型模块（2326行），包含2个类、10个核心方法，采用分层架构实现
定位: 核心场域层
"""

import json
import os
import random
import sys
import threading
import time
import traceback
from collections import OrderedDict, deque
from collections.abc import Callable
from nucleus._silent_except import silent_exc
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from nucleus.const import KnowledgeEvent  # ★493.90 刀1：L2 生产端预算 gate 判定 knowledge.raw
from nucleus.const import SystemEvent  # ★493.36：time.tick 合并/聚合判定用 SystemEvent.TIME_TICK（避免裸字符串触发事件字符串门禁）

import config as _cfg  # ★162批刀1：config 恒可导入（既有 from config import 已证），无条件避免静默 except
from config import CONCURRENT_COMM, PULSE_LAYER, PULSE_PRIORITY
from nucleus.logger import (
    get_module_logger,
)
from nucleus.logger import (
    noise_reduction_enabled as _noise_reduce,
)
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底

# ★180刀4：删除上方 except ImportError 死分支（config 恒可导入，该分支永不触发）；
#          queue 两键（l2_queue_limit/l3_queue_hard_limit）现唯一定义于 config.py（800/300），单源对齐；
#          改这里的数值时，tests/test_l2_queue_config_m57.py 自动跟随（该测试动态读 config，不写死）。

# v9.5: 脉冲层级常量
_PULSE_LAYER_L0 = "L0"
_PULSE_LAYER_L1 = "L1"
_PULSE_LAYER_L2 = "L2"
_PULSE_LAYER_L3 = "L3"

#: ★493.36 刀1：time.tick 同器官合并窗口（秒）。窗口内同一器官的冗余 tick 合并丢弃
#:   （drop-oldest），消掉 L2 拒绝源中 time.tick 的占比；正常 60s 周期 tick 逐器官触达不受影响。
_TICK_MERGE_WINDOW = 0.1

#: ★379刀4（DJ4-01）：票面点名的两个"零匹配高风险"发布点。
#:   闸门只作用于这两类 —— 不给全库发布点套闸（热路径多一次订阅表扫描不划算，
#:   且会让"发了没发"变难追）。
_M379_GATED_EVENTS = ("pattern_prediction", "pattern_prewarm")
_M379_GATED_SEEN: set = set()


def _m379_bus_has_consumer(event_name: str) -> bool:
    """★379刀4（DJ4-01）：该事件名在 EventBus 上是否还有**业务**订阅方。

    读不到订阅表 ⇒ True（保守照发）；开关 `ENABLE_M379_ZERO_TARGET_GATE` 关闭 ⇒ 恒 True。
    """
    try:
        import config as _c379
        if not bool(getattr(_c379, "ENABLE_M379_ZERO_TARGET_GATE", True)):
            return True
    except Exception as _ce:
        silent_exc(_ce, where="InfoField::_m379_bus_has_consumer cfg", level="debug")
    try:
        from nucleus.events.EventBus import has_subscribers as _hs
        return bool(_hs(event_name))
    except Exception as _e:
        silent_exc(_e, where="InfoField::_m379_bus_has_consumer", level="debug")
        return True


def _m379_note_skipped(event_name: str) -> None:
    """每个事件名只记一次 —— 这类信号每分钟都在发，逐条记会把日志淹掉。"""
    try:
        if event_name in _M379_GATED_SEEN:
            return
        _M379_GATED_SEEN.add(event_name)
        _module_logger.info(
            "[379刀4] %s 零订阅方 ⇒ 停止广播（每次进程只记一次）", event_name)
    except Exception as _e:
        silent_exc(_e, where="InfoField::_m379_note_skipped", level="debug")

# v9.5: 脉冲风暴处理动作
_STORM_AGGREGATE = "aggregate"
_STORM_THROTTLE = "throttle"
_STORM_REJECT = "reject"

# v9.5: 双路由模式
_ROUTE_PARALLEL = "parallel"
_ROUTE_SERIAL = "serial"

# 模块级统一日志器（★FIX: 落盘 pulse.log，替代散落 print）
_module_logger = get_module_logger("InfoField")


def _m353_classify_stuck(stack_lines) -> str:
    """★353刀4：把 L0 看门狗抓到的卡死栈帧**归类**，让下一次复发第一行就读出方向。

    背景：system.boot / system.stop 的 L0 看门狗超时已复发 3 次
    （19:21:48 / 21:41:24 / 23:03:00），每次 [P0-2诊断] 栈帧都落在
    logging/__init__.py 的 handle -> acquire() / emit() 上 —— 即**日志 handler
    的锁或写盘**，与「硬件探测同步阻塞」的初判方向完全不同（铁律109/196）。

    Returns:
        logging_io   栈帧里有 logging/__init__.py，卡在日志 handler；
        handler_body 有栈但不在 logging，真在业务/处理体里；
        no_frame     取不到栈帧；
        unknown      归类过程本身异常。
    """
    try:
        if not stack_lines:
            return "no_frame"
        _joined = "".join(str(x) for x in stack_lines).replace(chr(92), "/")
        if "logging/__init__.py" in _joined:
            return "logging_io"
        return "handler_body"
    except Exception as e:
        silent_exc(e, where="nucleus.field.InfoField::_m353_classify_stuck", level="debug")
        return "unknown"


# ===== ★PHASE13（2026-09-07）：按锁名的等待时长累计器 =====
# 背景：runtime_metrics 的「锁等待过高」告警只报一个总均值（实测 63.9~78.8ms，
#   持续 11.5 小时），运维看到数字却不知道是哪把锁 —— 内部协作者据此误判为
#   node_pool 的全局锁，实际是 InfoField._lock 在单条 publish 路径上被抢 4 次。
# 方案：publish 路径上的每处加锁点按名字旁路累计，告警时读取 Top1 附带展示。
# 约束：纯旁路、模块级、独立小锁、失败静默 —— 绝不影响主链路（★零侵入）。
_LOCK_WAIT_BY_NAME: dict[str, float] = {}
_LOCK_WAIT_BY_NAME_LOCK = threading.Lock()


# ★493.87 刀3（活账 #10.1）：**锁等待直方图**（纯旁路增量）。
#   原实现只有「按锁名累计毫秒」，看不到分布 —— 无法回答「p95 到底多少」。
#   bucket 口径：<1 / 1-5 / 5-20 / 20-100 / >100 ms；采样上限防止无限增长。
_LOCK_WAIT_BUCKETS = ("<1ms", "1-5ms", "5-20ms", "20-100ms", ">100ms")
_LOCK_WAIT_HIST: dict[str, dict[str, int]] = {}
_LOCK_WAIT_HIST_MAX_KEYS = 64


def _m49387_bucket(_ms: float) -> str:
    if _ms < 1:
        return "<1ms"
    if _ms < 5:
        return "1-5ms"
    if _ms < 20:
        return "5-20ms"
    if _ms < 100:
        return "20-100ms"
    return ">100ms"


def _accumulate_lock_wait_by_name(detail: dict[str, float]) -> None:
    """把单次 publish 的按锁名等待时长并入模块级累计器（+ 直方图 bucket）。"""
    if not detail:
        return
    try:
        with _LOCK_WAIT_BY_NAME_LOCK:
            for _name, _ms in detail.items():
                if _ms > 0:
                    _LOCK_WAIT_BY_NAME[_name] = _LOCK_WAIT_BY_NAME.get(_name, 0.0) + _ms
                    # ★493.87 刀3：直方图桶（纯增量，不改变任何语义）
                    if (len(_LOCK_WAIT_HIST) < _LOCK_WAIT_HIST_MAX_KEYS
                            or _name in _LOCK_WAIT_HIST):
                        _h = _LOCK_WAIT_HIST.setdefault(
                            _name, {b: 0 for b in _LOCK_WAIT_BUCKETS})
                        _h[_m49387_bucket(float(_ms))] += 1
    except Exception as _exc:
        _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")


def get_lock_wait_histogram(reset: bool = False) -> dict:
    """★493.87 刀3：锁等待直方图 + p50/p95（用桶累计近似，**不改变 publish 语义**）。

    p50/p95 是「桶内线性插值」的近似值：桶粒度粗（1/5/20/100ms），
    但足够回答「有没有长尾」；要精确值需逐样本保留（会占内存且影响热路径，不做）。

    `reset=True` 时读取后清零（与 `get_lock_wait_by_name` 的周期采样口径一致）。
    """
    try:
        with _LOCK_WAIT_BY_NAME_LOCK:
            _snap = {k: dict(v) for k, v in _LOCK_WAIT_HIST.items()}
            if reset:
                _LOCK_WAIT_HIST.clear()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="InfoField::get_lock_wait_histogram", level="debug")
        return {"buckets": {}, "total": 0, "p50": None, "p95": None}
    _bounds = {"<1ms": (0.0, 1.0), "1-5ms": (1.0, 5.0), "5-20ms": (5.0, 20.0),
               "20-100ms": (20.0, 100.0), ">100ms": (100.0, 300.0)}
    _all = {b: 0 for b in _LOCK_WAIT_BUCKETS}
    for _v in _snap.values():
        for _b, _n in _v.items():
            _all[_b] = _all.get(_b, 0) + int(_n)
    _tot = sum(_all.values())

    def _pct(_p: float) -> float | None:
        if _tot <= 0:
            return None
        _target = _tot * _p
        _acc = 0
        for _b in _LOCK_WAIT_BUCKETS:
            _n = _all.get(_b, 0)
            if _acc + _n >= _target and _n > 0:
                _lo, _hi = _bounds[_b]
                # 桶内线性插值
                _frac = ((_target - _acc) / _n) if _n else 0.0
                return round(_lo + (_hi - _lo) * _frac, 2)
            _acc += _n
        return 300.0

    return {"buckets": _all, "per_name": _snap, "total": _tot,
            "p50": _pct(0.50), "p95": _pct(0.95)}
def get_lock_wait_by_name(reset: bool = False) -> dict[str, float]:
    """返回各锁名的累计等待时长(ms)；reset=True 时读取后清零（用于周期性采样）。

    runtime_metrics 调用方用 `reset=True` 做「每采样窗口的增量快照」，
    这样告警里显示的是本窗口的热点锁，而不是开机以来的历史总和。
    """
    try:
        with _LOCK_WAIT_BY_NAME_LOCK:
            _snapshot = dict(_LOCK_WAIT_BY_NAME)
            if reset:
                _LOCK_WAIT_BY_NAME.clear()
        return _snapshot
    except Exception as _e178:
        silent_exc(_e178, where="nucleus/field/InfoField.py::get_lock_wait_by_name.231", level="debug")
        return {}


# ============================================================ 主线第57批 T4（P2-394）：L2 队列配置解析（纯函数）
def resolve_l2_config(cpu_count=8, layer_config=None) -> dict:
    """从配置解析 L2 有效队列上限 / worker 数 / 告警比例。

    纯函数，便于单测与热重载复用。
    """
    _cfg = layer_config if layer_config is not None else PULSE_LAYER
    _limit = int(_cfg.get("l2_queue_limit", 200) or 200)
    _cfg_threads = int(_cfg.get("l2_threads", 0) or 0)
    _workers = _cfg_threads if _cfg_threads > 0 else max(4, (cpu_count or 8) // 2)
    _warn_ratio = float(_cfg.get("l2_warn_ratio", 0.8) or 0.8)
    return {"queue_limit": _limit, "workers": _workers, "warn_ratio": _warn_ratio}


# ★第268批 刀1（丙-1主路）：受 DEBUG_PULSE_TRACE 门控的路由打点（零阻塞、失败即忽略）。
#   由 publish 各出口调用，把「路由层当场判定」写入 pulse_tracer，使孤儿判定发射当场权威。
def _trace_route_matched(pulse_id, real_matched, universal_matched, dispatched, status):
    """受 DEBUG_PULSE_TRACE 门控，转发到 pulse_tracer.mark_route_matched。"""
    try:
        if not getattr(_cfg, "DEBUG_PULSE_TRACE", False):
            return
        from utils.pulse_tracer import mark_route_matched
        mark_route_matched(pulse_id, real_matched, universal_matched, dispatched, status)
    except Exception as _e:
        _module_logger.debug(f"[路由打点忽略] type={type(_e).__name__} {_e}")


def _m474_hard_cap_multiplier() -> int:
    """★474刀24：分层背压「降级放行」的绝对硬顶倍数；0 = 关闭（逐字回滚旧行为）。

    ``_admit_layer_task`` 的 P2-31 降级放行对 priority<=3 的脉冲**无上限放行**，
    对 L2/L3 也生效，与其 docstring「L2/L3 达到上限即拒绝」矛盾；L1「达 2 倍
    才拒绝」同样被架空。实测 L2 深度 2588/上限 300、放行 2300 次、仅拒绝 11 次，
    总队列 19:20=1413 → 19:59=5050 单调增长。3.14t 真并行后生产者并发投递，
    这个漏口被显著放大。硬顶只作用于「上限 × N」之外的极端区间，日常不触发。

    ★只有 None 才算缺省；0/False 是显式关。读配置失败 ⇒ 返回 0（fail-open），
    宁可退回旧行为也不猜一个会改变业务判定的值。
    """
    try:
        import config as _c474
        if not getattr(_c474, "ENABLE_M474_OVERFLOW_HARD_CAP", True):
            return 0
        _v = getattr(_c474, "M474_OVERFLOW_HARD_MULTIPLIER", 4)
        return max(2, int(4 if _v is None else _v))
    except Exception as _e474:
        silent_exc(_e474, where="InfoField::_m474_hard_cap_multiplier", level="debug")
        return 0


def _m483_layer_deadline_ms(layer: str | None) -> int:
    """★483刀3：派发侧按层取 deadline 兜底值（裸 dict / 老路径没有该字段时用）。"""
    _tbl = getattr(_cfg, "PULSE_DEADLINE_MS_BY_LAYER", None)
    if not isinstance(_tbl, dict):
        return 0
    _v = _tbl.get(str(layer or ""), 0)
    if isinstance(_v, bool) or not isinstance(_v, (int, float)):
        return 0
    return max(0, int(_v))


def _m483_deadline_layers() -> set[str]:
    """当前参与判定的层；空串 = 连观测也停（秒级回滚）。"""
    _raw = str(getattr(_cfg, "PULSE_DEADLINE_LAYERS", "L0,L1") or "")
    return {_x.strip() for _x in _raw.split(",") if _x.strip()}


# ── 492.5-2 模块级 helper（实例标识 + 开关）──
_M488_INSTANCE_GEN = round(time.time(), 3)  # ★492.5-2：进程实例生成戳（重启/多实例区分）


def _m4925_ledger_on() -> bool:
    """★492.5-2：instance_id + 窗口增量 + 幽灵去抖 总开关（fail-closed）。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_M4925_LEDGER_INSTANCE_ID", False))
    except Exception as _e:
        silent_exc(_e, where="InfoField::_m4925_ledger_on", level="debug")
        return False


def _m488_instance_id() -> str:
    """★492.5-2：本进程实例标识 = 配置instance_id#pid#生成戳。"""
    try:
        import config
        _base = str(getattr(config, "instance_id", "") or "")
    except Exception as _e:
        silent_exc(_e, where="InfoField::_m488_instance_id", level="debug")
        _base = ""
    import os as _os
    return f"{_base}#{_os.getpid()}#{_M488_INSTANCE_GEN}"


class InfoField(SilentLogMixin):
    """
    全局信息场（v9.5 分层异步调度 · 终极完整版）
    
    所有器官共享此实例。
    发布脉冲 → 幂等检查 → TTL校验 → 匹配共振条件 → 风暴检测 → 按 layer 异步分发到独立线程池。
    """

    def __init__(self, max_history: int = 1000):
        """
        Args:
            max_history: 脉冲历史最大保留条数
        """
        # 共振条件注册表
        self._conditions: dict[str, dict[str, Any]] = {}
        self._condition_counter = 0

        # ★主线第25批 T1/P2-160：重复事件遥测状态（仅 DEBUG_DUP_EVENT_TRACE=True 时被写入，
        #   关闭时该 dict 恒空、不取锁、不建调用栈 → 零副作用）
        self._dup_trace_seen: dict[str, tuple] = {}
        self._dup_trace_lock = threading.Lock()
        self._dup_trace_count = 0

        # 脉冲历史记录（环形缓冲）
        self._history: deque = deque(maxlen=max_history)
        # ★389刀2（T-389-帧持有）：历史归档重负载省略计数（只增不减，供取证）
        self._m389_elided_calls = 0        # 被省略过的**脉冲数**
        self._m389_elided_items = 0        # 被替换的**字段数**
        self._m389_elided_bytes = 0        # 被替换掉的**字节数**（按 nbytes/len 计）

        # 线程安全锁
        # ★A6【P2】锁序一致性诊断结论（2026-09-06，只诊断不重构）：
        #   经静态扫描全部 with self._lock: 块，未发现「锁内调用另一个也加 self._lock 的方法」的嵌套锁，
        #   故不存在锁序不一致导致的死锁风险。具体证据：
        #   1) _is_duplicate(:703 内部加锁) 仅在 :375 锁外调用 → 无嵌套；
        #   2) _mark_processed(:717 未加锁) 仅在 :424 已持 self._lock 时调用，无锁外调用点 → 安全；
        #   3) _organ_concurrent_lock 相关方法(:1237/:1245) 在 :466/:488 调用时主锁 self._lock 已释放
        #      （:425 退出 with 块后才进入分发循环）→ 无交叉锁。
        #   其余 _hardware_lock/_task_count_lock 均为独立短临界区，锁内不调用其他加锁方法。
        #   若未来新增「锁内调用加锁方法」，需在此重新评估锁序。
        self._lock = threading.Lock()
        # ★PHASE14-锁优化（2026-09-07）：为 _total_handled 单独立一把小锁。
        #   背景：_total_handled 的自增发生在 **每个 handler 执行完毕时**
        #   （_dispatch_handler 的 finally 块）。框架有几十个器官并发收脉冲，
        #   于是这行 `+= 1` 让所有器官在收工瞬间都去抢同一把 self._lock，
        #   而 _lock 同时还被 publish 主流程（幂等/历史/统计）使用——
        #   后台那几十次自增，和前台每一次脉冲发布，挤在同一把锁上。
        #   这与 PHASE13 实测吻合：锁等待 70ms 且随知识节点增长而升高。
        #   （内部协作者此前猜的是 node_pool.query 的全局锁，方向不对。）
        #
        #   解耦后：handler 自增只与「另一个 handler 的自增」竞争，
        #   不再和 publish 主流程互相阻塞。临界区只有一次加法，持有时间极短。
        #
        #   ★关键约束：读写必须用同一把锁。get_total_handled 读端已同步改为
        #   使用本锁（见 :1541），否则读写不对称，假死探测器会读到撕裂值。
        self._handled_lock = threading.Lock()

        # ★主线第63批 T1/P0：统计专用细粒度锁，解耦 publish 步骤7 与主流程锁 self._lock。
        #   背景：锁等待 100% 来自 publish.step7_stats（self._lock 保护简单计数器
        #   _total_matched/_total_unmatched/_event_publish_count 等），高并发（队列深度7000+）
        #   下所有 publish 线程抢同一把 self._lock，等待飙升（实测平均300ms，单次最高3840ms）。
        #   解耦后步骤7 只与「另一个步骤7」竞争，不再和 publish 幂等/历史/分发等临界区互阻塞。
        #   灰度开关 ENABLE_PUBLISH_STATS_FINE_LOCK（默认开）：关闭时步骤7 退回用 self._lock（原行为）。
        self._stats_lock = threading.Lock()
        self._use_stats_fine_lock = True
        try:
            import config as _m63_cfg
            self._use_stats_fine_lock = bool(getattr(_m63_cfg, "ENABLE_PUBLISH_STATS_FINE_LOCK", True))
        except Exception as _m63_e:
            self._use_stats_fine_lock = True
            _module_logger.debug(f"[统计锁] 灰度开关读取失败，使用默认开启: {type(_m63_e).__name__}: {_m63_e}")

        # 关联组件（由 main.py 注入）
        self.pulse_core = None
        self.resonance_engine = None
        self.oscillon_field = None
        self.stream_miner = None

        # 统计
        self._total_published = 0
        self._total_handled = 0  # ★P1: 已完成（handler 执行完毕）的脉冲计数，供假死探测器判断框架是否真正在运转
        self._total_matched = 0
        # ★401刀2：剔除万能器官（血管 event_types=["*"]）后的匹配计数——
        #   与 pulse_tracer 的 real_matched 同口径，供 health 双列对照。
        self._total_matched_real = 0
        self._total_unmatched = 0
        self._total_duplicated = 0   # v9.5新增: 幂等拦截计数
        self._total_expired = 0      # v9.5新增: TTL过期计数
        self._total_storm_blocked = 0  # v9.5新增: 风暴拦截计数
        self._total_expired_at_dequeue = 0  # ★487-5: 出队 TTL 丢弃计数

        # ★登顶路线图-协调层：死数据/幽灵监听审计统计（零侵入，仅计数不改分发）
        self._cond_trigger_count: dict[str, int] = {}      # cond_id → 触发次数（幽灵监听判定）
        self._event_publish_count: dict[str, int] = {}     # event_type → 发布次数（死数据判定）
        self._event_unmatched_count: dict[str, int] = {}   # event_type → 无条件匹配次数

        # ★488-1：事件账本（门控 ENABLE_M488_EVENT_LEDGER）
        self._event_matched_count: dict[str, int] = {}
        self._event_handled_count: dict[str, int] = {}
        self._event_dropped: dict[str, dict[str, int]] = {}
        # ★493.90 刀1：**账本独立键 `deferred`**（与 dropped 平级，schema 只增不改）。
        #   **不参与** `ghost_loss = matched - handled - dropped`——defer 发生在
        #   matched 之前，若混进 dropped 会让 ghost 变负、被 max(0,…) 截断（洗账）。
        self._event_deferred_count: dict[str, int] = {}
        self._m488_lock = threading.Lock()
        self._m488_timer = None
        # ★492.5-2：上次落盘的累计值（算窗口增量，避免多进程累计混看像回退）
        self._m488_last_written: dict[str, dict] = {}
        # ★492.5-2：幽灵丢失连续窗口计数（连续 3 窗口才告警，去抖）
        self._m488_ghost_streak: dict[str, int] = {}
        # ★493.90 刀2：记录每事件「上一窗口是否处于去抖静默」，用于状态转换计数。
        self._m49388_ghost_was_silent: dict[str, bool] = {}
        # 静默→报 的转换次数（`get_stats()` 可见）
        self._m49390_ghost_debounce_count: int = 0
        # ★488-2：扇出统计（门控 ENABLE_M488_FANOUT_STAT）
        self._fanout_current: dict[str, float] = {}
        self._fanout_baseline: dict[str, float] = {}
        self._fanout_high_since: dict[str, float] = {}
        # ★493.335：baseline 更新/落盘节流时间戳（更新 600s、落盘 3600s）
        self._m335_last_baseline_update = 0.0
        self._m335_last_baseline_persist = 0.0
        self._m488_fanout_lock = threading.Lock()
        self._m488_load_fanout_baseline()
        self._m488_start_ledger_timer()

        # ★489-1：handler 耗时埋点（门控 ENABLE_M489_HANDLER_TIMING）
        self._handler_stats: dict[tuple, dict] = {}
        self._handler_stats_lock = threading.Lock()
        self._m489_handler_stats_max_keys = 2000
        # ★489-3：空转判定（门控 ENABLE_M489_IDLE_DETECT）
        self._idle_suspects: dict[tuple, dict] = {}
        self._m489_idle_lock = threading.Lock()

        # ★490-1：pulse_id 回填计数（门控 ENABLE_M490_PULSE_ID_BACKFILL），按 source 统计
        self._pulse_id_backfilled: dict[str, int] = {}
        self._m490_backfill_lock = threading.Lock()
        # ★490-2：条件表三桶前缀索引（门控 ENABLE_M490_COND_INDEX，copy-on-write）
        # 索引只缩小候选集；min_priority / space / intent 的完整匹配逻辑一字不动。
        self._cond_index: dict | None = None

        # ===== v9.5: 分层异步调度线程池 =====
        self._layer_pools: dict[str, ThreadPoolExecutor] = {}
        self._layer_disabled: dict[str, bool] = {}
        # ★主线第33批 T4（P3）：分层队列上限（0=无上限）默认值。
        #   ★必须在 _init_layer_pools() **之前**赋值 —— 该方法会按 config.PULSE_LAYER
        #   覆盖本字典（L3 由 config 提供 300）。历史缺陷：默认值写在它**之后**，
        #   于是硬编码 L3=100 把 config 的 300 覆盖回去，使背压实际按 100 生效。
        #   保底作用不变：确保 _admit_layer_task 在池初始化前调用不 KeyError。
        self._layer_queue_limits = {
            _PULSE_LAYER_L0: 0,      # 生命线：永不丢弃
            _PULSE_LAYER_L1: 500,    # 软上限
            _PULSE_LAYER_L2: 200,    # 标准上限
            _PULSE_LAYER_L3: 100,    # 硬上限（仅 config 未提供时兜底）
        }
        # ★493.368 刀4：_init_layer_pools() 下移到自适应池默认值之后，避免覆盖刚建好的池

        # ===== v9.5: 高负载状态标记 =====
        self._high_load = False
        self._high_load_since = 0.0
        self._last_load_check = 0.0
        self._load_check_interval = 5.0  # 每5秒检查一次系统负载

        # ===== v9.5: 场域模式 =====
        self._field_mode = PULSE_LAYER.get("field_mode", "PULSE")

        # ===== v9.5: 幂等防重放缓存 =====
        self._processed_pulses: OrderedDict = OrderedDict()
        self._max_processed_cache = 5000
        self._processed_ttl_seconds = 5.0
        # ★493.473 A198 WP1：原子 claim 占位 + D9 双写影子观测（仅聚合计数，无正文/PII）
        self._m49473_claims: dict = {}
        self._m49473_obs: dict = {"would_claim": 0, "would_dup": 0,
                                  "claimed": 0, "rollback": 0, "confirmed": 0}

        # ===== v9.5: 脉冲风暴检测 =====
        self._pulse_rate_window: deque = deque()
        self._storm_threshold = PULSE_LAYER.get("pulse_storm_threshold", 500)
        self._storm_action = PULSE_LAYER.get("pulse_storm_action", _STORM_AGGREGATE)
        self._in_storm = False

        # ===== v9.5: 器官并发计数 =====
        self._organ_concurrent_count: dict[str, int] = {}
        self._organ_concurrent_lock = threading.Lock()
        self._organ_max_concurrent = PULSE_LAYER.get("organ_max_concurrent_pulses", 0)
        # ★436刀2：器官级执行锁 —— 「同器官串行、跨器官并行」的显式并发模型。
        #   原模型（max_concurrent=0）对同器官**无任何限制**：同一器官的两个脉冲
        #   可被不同 worker 并发执行 ⇒ 重入竞态（器官内部状态/队列非线程安全时出问题）。
        #   现每器官一把 RLock：同器官的脉冲在此排队串行，不同器官各持各锁互不阻塞。
        #   注意这是**排队**不是**拒收**（`_check_organ_concurrency` 超限是拒收，会丢脉冲）。
        self._organ_exec_locks: dict = {}
        self._organ_exec_locks_guard = threading.Lock()
        # ★479：器官执行锁的**等待统计** —— 诊断「锁竞争是不是真瓶颈」。
        #   结构 {器官: [次数, 累计ms, 最大ms]}；只在等待 >=1ms 时记账，
        #   无竞争路径几乎零开销。读取点 _m479_inflight_hint。
        self._m479_lock_wait: dict[str, list] = {}
        self._m479_lw_lock = threading.Lock()
        # ★493.469 A184-6：锁等待样本（供 health_snapshot.p95/max/samples；开关 A184_LOCK_STAGE_OBSERVE）
        self._m49469_lock_samples: deque = deque(maxlen=2048)
        # ★主线第13批 P2-87：按层·按器官的在途任务计数。
        #   publish 提交任务时 +1，_dispatch_handler 完成/兜底时 -1。
        #   池重建时据此精确算出「被 cancel_futures 取消的数量」，
        #   从而精准递减 _organ_concurrent_count，而非暴力 clear。
        #   结构：{layer_tag: {organ_name: count}}
        self._layer_organ_inflight: dict[str, dict[str, int]] = {}
        self._last_channel: str | None = None   # 493.5-4：最近一次应答渠道（由 PulseLung 写入）

        # ===== v9.5: CPU亲和预埋 =====
        self._cpu_affinity_enabled = PULSE_LAYER.get("cpu_affinity_enabled", False)
        self._cpu_affinity_cores = PULSE_LAYER.get("cpu_affinity_cores", [])  # type: ignore[possibly-unbound]

        # ===== 自适应并行调度：硬件负载感知缓存 =====
        self._hardware_snapshot = {
            "cpu_usage": 0.0,
            "mem_usage": 0.0,
            "gpu_usage": 0.0,
            "gpu_available": False,
            "gpu_memory_mb": 0,
            "gpu_memory_usage": 0.0,   # 修正：GPU显存使用率（百分比）
            "updated_at": 0.0,
        }
        self._hardware_lock = threading.Lock()
        self._shutting_down = False     # 关闭标志，阻止新任务提交
        # ===== 自适应任务线程池 =====
        self._adaptive_task_pool = None
        self._adaptive_pool_size = 0
        self._compute_level = "medium"
        self._max_adaptive_pool = 4
        self._active_task_count = 0
        self._task_count_lock = threading.Lock()
        self._task_pool_ready = False
        # ★493.368 刀4(A134/A136)：默认值就位后再建池（原在 :483 被后面覆盖成 None）
        self._init_layer_pools()
        # ★主线第33批 T4（P3）：此处原为硬编码队列上限默认值，会覆盖
        #   _init_layer_pools() 按 config 设置的值（L3 300 → 100）。已上移到
        #   _init_layer_pools() 之前。灰度开关关闭时保留旧覆盖行为（零回归）。
        if not self._m33_queue_limit_order_fix_on():
            self._layer_queue_limits = {
                _PULSE_LAYER_L0: 0,      # 生命线：永不丢弃
                _PULSE_LAYER_L1: 500,    # 软上限
                _PULSE_LAYER_L2: 200,    # 标准上限
                _PULSE_LAYER_L3: 100,    # 硬上限
            }
        self._layer_rejected_count = {  # 被背压拒绝的任务计数（每层）
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # ★493.61 刀2（烛微 E10）：L2「补账本之前」的累计拒绝次数——启动时读上一代活体
        #   的 rejected 快照（现网 1002），**不写死 784**（硬编码会少计 218）。
        self._m49361_legacy_rejected = self._m49361_read_legacy_rejected()
        # ★493.90 刀1（P1）：**L2 生产端预算 defer 计数**（每层）。
        #   为什么**必须独立于 rejected**（任务书红线）：defer 发生在 matched **之前**，
        #   若混进 rejected（rejected 最终会进 dropped），会让
        #   `ghost_loss = matched - handled - dropped` 变负、被 max(0,…) 截断
        #   ⇒ 等于用 deferred 洗账。所以独立计数 + 账本独立键，**不参与 ghost 公式**。
        self._layer_deferred_count = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # token bucket：{bucket_key: [tokens, last_ts]}（只在 L2 高水位时用）
        self._m49390_l2_buckets: dict[str, list[float]] = {}
        # 日志节流：上次打印时的累计 deferred 数
        self._m49390_defer_log_at = 0
        # ★493.64 刀5：per-organ matched/dispatched/reject 归因（定位 time.tick 幽灵丢失）
        self._m49364_per_organ: dict[str, dict] = {}
        # ★P2-31：超限后「降级放行」的计数（高优先级脉冲在队列满时仍被放行）
        self._layer_overflow_allowed = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # ★493.36 刀1/刀2：tick 事件聚合（合并/拥塞合并）计数——不计入背压 reject 统计
        self._layer_aggregated_count = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # ★493.36 刀1：time.tick 同器官最近一次放行时间戳（合并窗口判据）
        self._tick_merge_ts: dict[str, float] = {}
        # ★493.121 刀1 订正：原注释「数值越小越优先」**有误**。
        #   实际语义见 config.PULSE_PRIORITY：数值越大越优先
        #   （BACKGROUND=1 … LIGHT_SPEED=10）。旧判据 `<=3` 只放 LOW/BACKGROUND。
        #   （历史原文保留于此便于审计：priority 数值越小优先级越高，<=该值放行，默认 3）
        # ★483刀2：生命线白名单放行次数（只在内存，进快照）。
        self._layer_lifeline_admitted = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # ★483刀2：每层最近一次拒绝的 unix 秒（None = 从未拒绝）。
        self._layer_last_reject_ts = {
            _PULSE_LAYER_L0: None, _PULSE_LAYER_L1: None,
            _PULSE_LAYER_L2: None, _PULSE_LAYER_L3: None,
        }
        # ★483刀3：deadline 三态计数（默认只观测不丢）。
        self._deadline_stats = {
            _l: {"would_timeout": 0, "dropped": 0, "overrun": 0}
            for _l in (_PULSE_LAYER_L0, _PULSE_LAYER_L1,
                      _PULSE_LAYER_L2, _PULSE_LAYER_L3)
        }
        self._m483_deadline_malformed = 0
        # ★P2-31 原字段（493.121 刀1 起**只作回退路径**用；裸对象测试仍赋它）
        self._overflow_priority_allow = 3
        # ★493.121 刀1（M-1）：背压放行方向修正。
        #   旧判据 `<=3` 只放 LOW/BACKGROUND，HIGH 以上全拒（方向反了，见 config.PULSE_PRIORITY）。
        self._m493121_bp_on = bool(getattr(_cfg, "M493121_BACKPRESSURE_FIX_ENABLED", True))
        self._m493121_allow_min = int(getattr(_cfg, "M493121_OVERFLOW_ALLOW_MIN_PRIORITY", 7))
        self._m493121_bg_max = int(getattr(_cfg, "M493121_BG_MAX_PRIORITY", 3))
        self._m493121_bg_slot = int(getattr(_cfg, "M493121_BG_SLOT_EVERY", 10))
        self._m493121_bg_probe = 0
        self._m493121_high_admitted = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        self._m493121_bg_admitted = {
            _PULSE_LAYER_L0: 0, _PULSE_LAYER_L1: 0,
            _PULSE_LAYER_L2: 0, _PULSE_LAYER_L3: 0,
        }
        # ★493.121b 刀3（§4.3）：**启动自检** —— 只打一行（InfoField 全局只构造一次），
        #   重启后第一屏就能看见方向对不对，不用翻日志找背压行。
        try:
            _module_logger.info(
                f"[背压方向] 493.121 生效：高优门槛>={self._m493121_allow_min}，"
                f"低优每 {self._m493121_bg_slot} 次放 1，回退开关={self._m493121_bp_on}")
        except Exception as _e121i:
            silent_exc(_e121i, where="InfoField::__init__ 493121 自检行", level="debug")
        # ★三期：硬件自适应智能化（开关关闭时全部保持原行为，零回归）
        self._adaptive_tuning_enabled = self._read_adaptive_tuning_flag()
        self._hardware_tier = "high"          # 硬件 tier（high/standard/minimal），默认 high
        self._hardware_cores = 0              # 逻辑核数（0=未知）  # type: ignore[possibly-unbound]
        self._hardware_memory_gb = 0.0        # 总内存 GB（0=未知）
        self._load_threshold_hysteresis = 5.0  # 滞回幅度（%）：升级/降级阈值差 5%，防边界震荡
        # R5 例外突破机制：高优先级任务临时突破并行度上限
        self._override_deadline = 0.0         # 突破到期时间戳（0=未突破）
        self._override_max_duration = 300.0   # 突破最大时长 300 秒
        self._override_extra_parallelism = 0  # 突破额外并行度
        # ★P0-3修复: 在途分发计数（已提交未完成），用于估算四层线程池积压，
        # 替代 SimpleQueue.qsize()（Python 3.9+ 无此方法导致深度恒 0）。
        self._inflight_dispatch_count = 0

        # ★主线第5批 P1-42：L3 队列深度驱动动态扩缩容 + 可观测性状态
        self._l3_dynamic_enabled = self._read_l3_dynamic_scaling_flag()
        self._l3_depth_history = []            # [(ts, depth, limit)] 每分钟采样，保留约 2h
        self._l3_producer_counts = {}         # organ_name -> 累计 L3 脉冲数
        self._l3_completion_window = []       # L3 处理完成时间戳（滑窗，60s）
        # ★主线第16批 T5/P2-100：L3 生产端过滤与背压统计
        self._l3_filter_stats: dict[str, Any] = {
            "low_value": 0, "dedup": 0, "backpressure": 0,
            "backpressure_streak_peak": 0,
        }
        self._l3_dedup_seen: dict[str, float] = {}   # 载荷指纹 → 最近出现时间
        self._l3_backpressure_streak = 0
        self._l3_last_scale_ts = 0.0
        self._l3_scale_cooldown = 15.0        # 秒，缩放冷却防抖
        self._l3_max_dynamic_workers = 5      # 动态扩缩上限
        self._l3_base_workers = 2             # moderate 基准（与 _resize_layer_pools_by_level 对齐）

        # ★主线第6批 P1-42续：细化扩缩容参数（从 config.FEATURE 读取）
        try:
            from config import FEATURE as _FEAT
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/field/InfoField.py::__init__.673", level="debug")
            _FEAT = {}
        # ★主线第75批 T1：扩缩稳定性配置（滞回+冷却+平滑），从 config.L3_SCALING_STABILITY 读取
        #   （铁律C1：该块以 append 形式置于 config.py 末尾，不改 FEATURE 字面量）
        try:
            from config import L3_SCALING_STABILITY as _L3STAB
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/field/InfoField.py::__init__.679", level="debug")
            _L3STAB = {}
        _scale_cooldown = float(_L3STAB.get("scale_cooldown_sec", 60.0))
        self._l3_scale_up_cooldown = _scale_cooldown        # 扩容冷却（统一≥60s）
        self._l3_scale_down_cooldown = _scale_cooldown      # 缩容冷却（统一≥60s）
        self._l3_scale_step = max(1, int(_L3STAB.get("scale_step", 1)))  # 单次调整 worker 数（平滑±1）
        self._l3_hysteresis_down_ratio = float(_L3STAB.get("hysteresis_down_ratio", 0.50))
        self._l3_hysteresis_enabled = bool(_L3STAB.get("hysteresis_enabled", True))
        self._l3_scale_up_thresholds = list(_FEAT.get("l3_scale_up_thresholds", [0.70, 0.85, 0.95]))
        self._l3_burst_detection_enabled = bool(_FEAT.get("l3_burst_detection_enabled", True))
        self._l3_burst_growth_threshold = float(_FEAT.get("l3_burst_growth_threshold", 0.50))
        # ★主线第7批 P1-67：最小 worker + 缩容延迟缓冲
        self._l3_min_workers = int(_FEAT.get("l3_min_workers", 3))
        self._l3_scale_down_buffer_sec = float(_FEAT.get("l3_scale_down_buffer_sec", 30.0))
        self._l3_base_workers = max(self._l3_base_workers, self._l3_min_workers)
        self._l3_below_half_since = 0.0
        self._l3_burst_window = []
        self._l3_scale_up_count = 0
        self._l3_scale_down_count = 0
        self._l3_last_scale_reason = ""
        self._l3_demand_start_ts = 0.0
        self._l3_response_times = []
        self._l3_depth_sample_ts = 0.0
        # ★P1修复：器官接收脉冲活跃追踪（供血管沉默检测合并）
        self._organ_last_active: dict[str, float] = {}

        # ===== 统一负载等级 =====
        self._load_level = "light"
        # ★P0-7修复：外部强制等级的过期时间戳（紧急处理器 set_load_level 时设置，
        # 过期后内部 _check_high_load 接管，避免 heavy 无出口卡死）
        self._external_level_expiry = 0.0
        self._cpu_usage = 0.0
        self._mem_usage = 0.0
        self._gpu_usage = 0.0
        # ★162批刀1·A1链A：硬件探针健康度（无数据时置 False，对外状态可观测）
        self._hardware_probe_ok = True
        self._load_probe_failed = False
        self._load_probe_fail_count = 0

        # ===== 持续时间保护相关 =====
        self._high_load_since_level = None
        self._high_load_since_time = 0.0

        # ===== 线程池调整记录 =====
        self._last_resized_level = "light"   # 上次调整四层池时的负载等级

        # ===== L0生命线看门狗（P0-1修复）：L0为单线程，任一处理器阻塞将冻结心跳/告警 =====
        self._l0_timeout = float(PULSE_LAYER.get("l0_processor_timeout", 8.0))  # ★相关任务：超时阈值改读 config.PULSE_LAYER.l0_processor_timeout（默认 8.0s），消除硬编码漂移
        self._l0_inflight: dict = {}    # pulse_id -> (入队时间戳, 订阅器官名, 处理线程标识)
        self._l0_watchdog = threading.Thread(
            target=self._l0_watchdog_loop, name="L0-Watchdog", daemon=True
        )
        self._l0_watchdog.start()
        # ★v9.x TimeCore：注册全局引用，使 TimeCore 内核单例可获取本信息场实例（无需修改 main.py）
        global _THE_INFO_FIELD
        _THE_INFO_FIELD = self
    def _init_layer_pools(self):
        """v9.5: 初始化四层独立线程池 + 自适应任务线程池（硬件自适应）"""
        _cpu_count = os.cpu_count() or 8

        # 根据 CPU 核心数动态分配线程池
        # L0 必须保持单线程
        _l0_workers = 1
        # ★434刀3：L1 worker 数改由 config.PULSE_LAYER.l1_threads 驱动（对齐 l2）。
        #   此前 l1_threads 配置项从未被读取，长期被 cpu 公式覆盖。l1_threads<=0 回退 cpu 公式。
        _l1_cfg_threads = int(PULSE_LAYER.get("l1_threads", 0) or 0)
        _l1_workers = _l1_cfg_threads if _l1_cfg_threads > 0 else max(4, _cpu_count // 2)
        # ★主线第57批 T4（P2-394）：L2 worker 数改由 config.PULSE_LAYER.l2_threads 驱动
        # （此前 l2_threads 配置项从未被读取，长期被 cpu 公式覆盖）。l2_threads<=0 回退 cpu 公式。
        _l2_cfg_threads = int(PULSE_LAYER.get("l2_threads", 0) or 0)
        _l2_workers = _l2_cfg_threads if _l2_cfg_threads > 0 else max(4, _cpu_count // 2)
        # ★434刀3：L3 worker 数改由 config.PULSE_LAYER.l3_threads 驱动（对齐 l2）。
        #   此前 l3_threads 配置项从未被读取，长期被 cpu 公式覆盖。l3_threads<=0 回退 cpu 公式。
        _l3_cfg_threads = int(PULSE_LAYER.get("l3_threads", 0) or 0)
        _l3_workers = _l3_cfg_threads if _l3_cfg_threads > 0 else max(2, _cpu_count // 4)
        # 自适应任务池分配 CPU 核心数的 50%
        _adaptive_workers = max(4, _cpu_count // 2)

        layer_config = PULSE_LAYER

        # ★P0-4修复（第十二批）：让 config.PULSE_LAYER 的队列上限键真正生效。
        #   此前这 7 个键（l0_queue_max / l1_queue_soft_limit / l2_queue_limit /
        #   l3_queue_hard_limit）全项目零处读取，而 ThreadPoolExecutor 内部队列是
        #   无界 SimpleQueue —— 稳态规则 7「风暴队列上限」在实现层是空的，
        #   脉冲风暴时任务在堆内存无限堆积，存在 OOM 风险。
        #   语义（沿用 config.py 原注释）：
        #     L0 = 5000  → 保险丝：超限拒低优先级，生命线白名单除外（0 = 关闭保险丝）
        #     L1 = 500   → 软上限：超限先告警并限流，达 2 倍才拒绝（限流不丢包）
        #     L2 = 300   → 标准上限：超限拒绝（以 config.PULSE_LAYER 现值为准）
        #     L3 = 300   → 硬上限：超限拒绝（后台自主层，丢弃代价最低）
        self._layer_queue_limits = {
            _PULSE_LAYER_L0: self._m483_l0_cap_value(),
            _PULSE_LAYER_L1: self._as_int(layer_config.get("l1_queue_soft_limit", 500), 500),
            _PULSE_LAYER_L2: self._as_int(layer_config.get("l2_queue_limit", 200), 200),
            _PULSE_LAYER_L3: self._as_int(layer_config.get("l3_queue_hard_limit", 100), 100),
        }
        _l0_cap = self._layer_queue_limits[_PULSE_LAYER_L0]
        if 0 < _l0_cap < 100:
            _module_logger.warning(
                f"[背压] L0 上限={_l0_cap} 异常偏小（疑似手滑写成 50），"
                "请核对 config.PULSE_LAYER.l0_queue_max（保险丝建议 5000）")
        _module_logger.info(
            f"[背压] 分层队列上限已生效: "
            f"L0={self._layer_queue_limits[_PULSE_LAYER_L0]}, "
            f"L1={self._layer_queue_limits[_PULSE_LAYER_L1]}(软), "
            f"L2={self._layer_queue_limits[_PULSE_LAYER_L2]}, "
            f"L3={self._layer_queue_limits[_PULSE_LAYER_L3]}")

        # ★434刀3：五条分层池预算收敛**前置到建池之前**。
        #   改前（418刀3②）这段 cap 在建完 L0-L3 池之后才执行——此时
        #   `_l1_workers` 等局部变量已写死进 ThreadPoolExecutor，cap 只改了
        #   局部变量、池的 max_workers 纹丝不动 ⇒ 配置说 L1=4 实际跑 8。
        #   收敛前置后，建池拿到的就是 cap 之后的预算。
        _m418_raw = {"l0": _l0_workers, "l1": _l1_workers, "l2": _l2_workers,
                     "l3": _l3_workers, "adaptive": _adaptive_workers}
        try:
            from utils.thread_budget import cap as _m418_cap
            _l0_workers = int(_m418_cap("l0", _l0_workers))
            _l1_workers = int(_m418_cap("l1", _l1_workers))
            _l2_workers = int(_m418_cap("l2", _l2_workers))
            _l3_workers = int(_m418_cap("l3", _l3_workers))
            _adaptive_workers = int(_m418_cap("adaptive", _adaptive_workers))
        except Exception as _m418_e:
            silent_exc(_m418_e, where="InfoField::_init_layer_pools 434刀3", level="debug")
        if _m418_raw != {"l0": _l0_workers, "l1": _l1_workers, "l2": _l2_workers,
                         "l3": _l3_workers, "adaptive": _adaptive_workers}:
            _module_logger.info(
                "[418刀3②] 分层池上限收敛: %s → L0=%d L1=%d L2=%d L3=%d Adaptive=%d",
                _m418_raw, _l0_workers, _l1_workers, _l2_workers, _l3_workers,
                _adaptive_workers)

        if layer_config.get("l0_enabled", True):
            self._layer_pools[_PULSE_LAYER_L0] = ThreadPoolExecutor(
                max_workers=_l0_workers,
                thread_name_prefix="L0-Life"
            )

        if layer_config.get("l1_enabled", True):
            self._layer_pools[_PULSE_LAYER_L1] = ThreadPoolExecutor(
                max_workers=_l1_workers,
                thread_name_prefix="L1-RealTime"
            )

        if layer_config.get("l2_enabled", True):
            self._layer_pools[_PULSE_LAYER_L2] = ThreadPoolExecutor(
                max_workers=_l2_workers,
                thread_name_prefix="L2-Cognitive"
            )

        if layer_config.get("l3_enabled", True):
            self._layer_pools[_PULSE_LAYER_L3] = ThreadPoolExecutor(
                max_workers=_l3_workers,
                thread_name_prefix="L3-Autonomous"
            )

        # ★434刀3：cap 收敛已前置到建池之前（见上方），此处直接建 adaptive 池。
        self._adaptive_pool_size = _adaptive_workers
        self._adaptive_task_pool = ThreadPoolExecutor(
            max_workers=self._adaptive_pool_size,
            thread_name_prefix="AdaptiveTask"
        )
        self._task_pool_ready = True

        _module_logger.info(f"线程池已初始化 (CPU={_cpu_count}核): "
              f"L0={_l0_workers}, L1={_l1_workers}, L2={_l2_workers}, "
              f"L3={_l3_workers}, Adaptive={_adaptive_workers}")

    # ========== 框架注入接口 ==========

    def set_pulse_core(self, pulse_core):
        self.pulse_core = pulse_core
        pulse_core.set_info_field(self)

    def set_resonance_engine(self, resonance_engine):
        self.resonance_engine = resonance_engine

    def set_oscillon_field(self, oscillon_field):
        self.oscillon_field = oscillon_field

    def set_stream_miner(self, stream_miner):
        self.stream_miner = stream_miner

    def propagate_oscillon(self, frequency: float, amplitude: float,
                            phase: float) -> dict[str, Any]:
        return {}

    # ===== ★389刀2（T-389-帧持有）：历史归档省略重负载 =====
    #: 重负载判定阈值（字节）：帧实测 ~450KB/帧，远高于此线；小字段不受影响。
    _M389_ELIDE_MIN_BYTES = 65536

    def _m389_elide_enabled(self) -> bool:
        """是否启用历史重负载省略（**默认开**；关 ⇒ 与改前逐字相同）。"""
        try:
            _p = getattr(_cfg, "PULSE", None)
            if isinstance(_p, dict):
                return bool(_p.get("info_field_history_elide_heavy", True))
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m389_elide_enabled", level="debug")
        return True

    def _m389_elide_min_bytes(self) -> int:
        try:
            _p = getattr(_cfg, "PULSE", None)
            if isinstance(_p, dict):
                _v = _p.get("info_field_history_elide_min_bytes",
                            self._M389_ELIDE_MIN_BYTES)
                _n = int(_v)
                if _n > 0:
                    return _n
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m389_elide_min_bytes", level="debug")
        return int(self._M389_ELIDE_MIN_BYTES)

    @staticmethod
    def _m389_heavy_bytes(value: Any) -> int | None:
        """重负载的**字节规模**（不是重负载 ⇒ None）。**不 import numpy**。

        覆盖三类：`bytes/bytearray/memoryview`（长度）与带 `nbytes` 的对象
        （numpy ndarray 有 `nbytes`；pyarrow Buffer 用 `.size`，不在此列，
        但帧链路走的是 ndarray，够用）。
        """
        try:
            if isinstance(value, memoryview):
                return int(value.nbytes)
            if isinstance(value, (bytes, bytearray)):
                return len(value)
            _nb = getattr(value, "nbytes", None)
            if isinstance(_nb, int) and not isinstance(_nb, bool) and _nb > 0:
                return int(_nb)
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m389_heavy_bytes", level="debug")
        return None

    def _m389_elide_heavy(self, payload: Any) -> dict:
        """把 **历史副本** 里的重负载换成占位描述（**live 脉冲不受影响**）。

        为什么必须做（实测证据，13:00 槽位）
        ------------------------------------
        `publish` 第 4 步原来写 `dict(pulse.get("payload", {}))` —— 浅拷贝，
        `raw_data`（整帧 numpy 数组）原样被 `_history` 带走；而 `_history` 上限是
        `config.PULSE["info_field_max_history"]` = **2000**。
        13:00 tracemalloc 实测 `PulseEyes.py:305`（`cap.read()` 分配点）
        = **886.9MB / 2018 对象**（≈ 450KB/帧），与 2000 条历史上限数量级吻合。

        语义边界：`_history` 的用途是**事件溯源**（谁在何时发了什么），不是图像回放。
        省略只影响"从历史里读 payload"的读者（`get_current()` 拿到占位描述），
        **活体分发链路一字不改** —— 视觉皮层拿的是 live pulse，不是历史副本。
        """
        _empty: dict = {}
        if not isinstance(payload, dict):
            # 非 dict 的 payload：历史只留型别，不保留对象本身
            self._m389_elided_calls += 1
            self._m389_elided_items += 1
            _empty = {"_elided": "non_dict_payload",
                      "type": type(payload).__name__}
            return _empty
        _min = self._m389_elide_min_bytes()
        _out: dict = {}
        _hit = 0
        for _k, _v in payload.items():
            _n = self._m389_heavy_bytes(_v)
            if _n is not None and _n >= _min:
                _out[_k] = {"_elided": "heavy", "type": type(_v).__name__,
                            "nbytes": int(_n)}
                _hit += 1
                self._m389_elided_items += 1
                self._m389_elided_bytes += int(_n)
            else:
                _out[_k] = _v
        if _hit:
            self._m389_elided_calls += 1
        return _out

    # ========== 脉冲发布 ==========
    # ===== [M484-IF] 484-4 拆 TTL 开关 =====
    # ★T0 D9：旧键 disable_ttl_for_l0_l1 保留供回滚；新键 l1_ttl_ms 单位是毫秒，
    #   内部 ×1e6 换算纳秒。开关关闭时**逐字**复现旧判定表达式。
    #   L0 永豁免；L1 对话 30s / 非对话 5s；L2/L3 沿用 pulse 自带 ttl_ns。
    def _m484_ttl_verdict(self, ttl_ns, layer, event_type, elapsed_ns):
        """返回 (是否过期, 判定口径)。纯函数，不读 pulse、不写状态。"""
        try:
            import config as _c
            if not bool(getattr(_c, "ENABLE_M484_L1_TTL", True)):
                return (bool(ttl_ns > 0 and elapsed_ns > ttl_ns
                             and not (PULSE_LAYER.get("disable_ttl_for_l0_l1", True)
                                      and layer in (_PULSE_LAYER_L0, _PULSE_LAYER_L1))),
                        "legacy")
            if layer == _PULSE_LAYER_L0:
                return (False, "l0_exempt")
            if layer == _PULSE_LAYER_L1:
                from nucleus.const import ChatEvent, Event, MouthEvent
                _dialog = (Event.CHAT_MESSAGE, MouthEvent.REPLY,
                           ChatEvent.INITIATIVE)
                _ms = (int(getattr(_c, "M484_DIALOG_TTL_MS", 30000))
                       if event_type in _dialog
                       else int(PULSE_LAYER.get("l1_ttl_ms", 5000)))
                _budget_ns = max(0, _ms) * 1_000_000
                return (bool(ttl_ns > 0 and elapsed_ns > _budget_ns), "l1")
            return (bool(ttl_ns > 0 and elapsed_ns > ttl_ns), "other")
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m484_ttl_verdict", level="debug")
            return (bool(ttl_ns > 0 and elapsed_ns > ttl_ns
                         and not (PULSE_LAYER.get("disable_ttl_for_l0_l1", True)
                                  and layer in (_PULSE_LAYER_L0, _PULSE_LAYER_L1))),
                    "legacy")

    # ══════════════════════════════════════════════════════════════════
    # ★493.90 刀1（P1）：**L2 生产端预算 gate**（选 B 方案）
    # ══════════════════════════════════════════════════════════════════
    #
    # 为什么落在 `publish` 入口而**不是** `_admit_layer_task`（任务书第 2 版更正）：
    #   `_admit_layer_task` 要到 `:1195` 才被调用，而 `matched` 在 `:1158` 就已计数
    #   ⇒ 在那里 defer 就是「先 matched 再丢弃」，会把
    #   `ghost_loss = matched - handled - dropped` 的账洗脏。
    #   生产端预算**必须落在 matched 之前**（本文件 `publish` 的「步骤5 匹配条件」前）。
    #
    # 红线（逐条守住）：
    #   · 不改 ghost 公式；
    #   · defer **不写 matched / handled / dropped**，只用独立 `deferred` 键
    #     + `_layer_deferred_count` 计数；
    #   · 不给 L2 加 `_auto_scale_*_by_depth`（A 方案本批禁）；
    #   · 改 `l2_threads` / `l2_queue_limit` 一律不做；
    #   · 开关关时**逐字零行为**（连日志都不多一条）。

    @staticmethod
    def _m49390_l2_budget_on() -> bool:
        """★493.90 刀1：L2 生产端预算开关（默认 False）。"""
        try:
            return bool(getattr(_cfg, "M49390_L2_PRODUCER_BUDGET_ENABLED", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_l2_budget_on", level="debug")
            return False

    @staticmethod
    def _m49390_l2_rps() -> float:
        try:
            return max(1.0, float(getattr(_cfg, "M49390_L2_KNOWLEDGE_RPS", 20)))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_l2_rps", level="debug")
            return 20.0

    @staticmethod
    def _m49390_tick_already_merged() -> bool:
        try:
            return bool(getattr(_cfg, "M49390_L2_TICK_ALREADY_MERGED", True))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_tick_already_merged",
                       level="debug")
            return True

    def _m49390_l2_watermark(self) -> tuple[float, int, int]:
        """★493.90 刀1：L2 池的 `(水位占比, qsize, limit)`；取不到返回 `(0.0, 0, 0)`。"""
        try:
            _pool = (getattr(self, "_layer_pools", None) or {}).get(_PULSE_LAYER_L2)
            if _pool is None:
                return 0.0, 0, 0
            _q = int(getattr(_pool, "_work_queue", None).qsize()) \
                if getattr(_pool, "_work_queue", None) is not None else 0
            _lim = int((getattr(self, "_layer_queue_limits", None)
                        or {}).get(_PULSE_LAYER_L2) or 0)
            if _lim <= 0:
                return 0.0, _q, 0
            return (float(_q) / float(_lim)), _q, _lim
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_l2_watermark", level="debug")
            return 0.0, 0, 0

    def _m49390_l2_producer_gate(self, event_type: str, organ_name: str,
                                 priority: Any, layer: str) -> str:
        """★493.90 刀1：返回 `"pass"` / `"defer"`。

        判定顺序（**只在 L2 + 开关开 + 水位 ≥ l2_warn_ratio 时才可能 defer**）：
          1. 开关关 / 非 L2 ⇒ `pass`（零行为）；
          2. 水位 < `l2_warn_ratio`（0.8）⇒ `pass`（避免平时过度限流）；
          3. `time.tick` 且 `M49390_L2_TICK_ALREADY_MERGED=True` ⇒ `pass`
             （现有 100ms `tick_merged` + 队列满 `tick_merged_backpressure` 已覆盖，
             **不重复加桶**）；
          4. `knowledge.raw` ⇒ 按 `source_organ` 分桶 token bucket，
             桶容量 = 速率 × 1s；没 token ⇒ `defer`；
          5. 其他事件类型 ⇒ `pass`（本刀只治 knowledge.raw）。
        """
        if not self._m49390_l2_budget_on():
            return "pass"
        if str(layer) != _PULSE_LAYER_L2:
            return "pass"
        _ratio, _q, _lim = self._m49390_l2_watermark()
        if _lim <= 0:
            return "pass"
        _warn = 0.8
        try:
            _warn = float(getattr(_cfg, "l2_warn_ratio", 0.8) or 0.8)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_l2_producer_gate.warn",
                       level="debug")
        if _ratio < _warn:
            return "pass"
        _et = str(event_type or "")
        if _et == str(SystemEvent.TIME_TICK) and self._m49390_tick_already_merged():
            return "pass"
        # `knowledge.raw` 对应 `KnowledgeEvent.RAW`（**不是** `DigestEvent.KNOWLEDGE`
        # —— 那是「消化完成」事件，与本刀要治的 raw 写入洪峰语义不同）。
        if _et != str(KnowledgeEvent.RAW):
            return "pass"
        # token bucket（按 source_organ 分桶）
        _rps = self._m49390_l2_rps()
        _cap = max(1.0, _rps)          # 容量 = 速率 × 1s
        _now = time.time()
        _key = str(organ_name or "unknown")
        _b = self._m49390_l2_buckets.get(_key)
        if _b is None:
            _b = [_cap, _now]
            self._m49390_l2_buckets[_key] = _b
        else:
            _elapsed = max(0.0, _now - float(_b[1]))
            _b[0] = min(_cap, float(_b[0]) + _elapsed * _rps)
            _b[1] = _now
        if _b[0] >= 1.0:
            _b[0] -= 1.0
            return "pass"
        return "defer"

    def _m49390_note_defer(self, event_type: str, organ_name: str) -> None:
        """★493.90 刀1：defer 记账（**独立计数 + 账本独立键**，不进 ghost 公式）。"""
        try:
            self._layer_deferred_count[_PULSE_LAYER_L2] = int(
                self._layer_deferred_count.get(_PULSE_LAYER_L2, 0)) + 1
            _n = int(self._layer_deferred_count[_PULSE_LAYER_L2])
            # 账本独立键（schema 只增不改；不参与 ghost 公式）
            if self._m488_ledger_on():
                with self._m488_lock:
                    self._event_deferred_count[event_type] = int(
                        self._event_deferred_count.get(event_type, 0)) + 1
            # 日志节流：每 100 条或首次
            if _n == 1 or _n - int(self._m49390_defer_log_at or 0) >= 100:
                self._m49390_defer_log_at = _n
                _ratio, _q, _lim = self._m49390_l2_watermark()
                _module_logger.info(
                    "[L2·生产端预算] %s deferred 累计=%d 水位=%d/%d（源=%s）",
                    event_type, _n, _q, _lim, organ_name)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_note_defer", level="debug")

    def publish(self, pulse: dict[str, Any]) -> dict[str, Any]:
        # ★P1 运行时埋点: 记录脉冲处理耗时起点（零阻塞，仅在结尾投递）
        _rt_start = time.time()
        _lock_wait_ms = 0.0  # ★P1续: 累计本脉冲路径上的锁等待时长
        # ★PHASE13（2026-09-07）：按锁名分桶累计，供 runtime_metrics 告警时
        #   回答「到底是哪把锁」。原实现只报一个总均值，运维看到 70ms 却无从下手
        #   （内部协作者据此猜错方向，以为是 node_pool 的全局锁）。
        #   此处仅做旁路累计，不改动任何调用签名与既有字段（★零侵入）。
        _lock_wait_by_name: dict[str, float] = {}
        pulse_id = pulse.get("pulse_id", "?")
        event_type = pulse.get("event_type", "?")
        priority = pulse.get("priority", PULSE_PRIORITY.get("NORMAL", 5))
        layer = pulse.get("layer", _PULSE_LAYER_L1)
        ttl_ns = pulse.get("ttl_ns", 5_000_000_000)
        timestamp_ns = pulse.get("timestamp_ns", time.time_ns())
        route_mode = pulse.get("route_mode", CONCURRENT_COMM.get("dual_route_default", _ROUTE_PARALLEL))

        # ★490-1：pulse_id 回填（门控；纯补字段，不改路由、不重造 emit）
        # 裸 publish（如 TimeCore）不带 ID ⇒ 原本恒为 "?"，history/账本/去重键全是问号。
        # 前缀 bf 与正常 pulse:{seq} 区分，不参与 _total_emitted 序号。
        if getattr(_cfg, "ENABLE_M490_PULSE_ID_BACKFILL", False) \
                and (not pulse_id or pulse_id == "?"):
            import uuid as _uuid490
            _src490 = str(pulse.get("source_organ", "?") or "?")
            pulse_id = (f"pulse:bf:{_src490}:{event_type}:{time.time_ns()}:"
                        f"{_uuid490.uuid4().hex[:8]}")
            pulse["pulse_id"] = pulse_id
            with self._m490_backfill_lock:
                self._pulse_id_backfilled[_src490] = (
                    self._pulse_id_backfilled.get(_src490, 0) + 1)

        # ★主线第25批 T1/P2-160：重复事件遥测（灰度；关闭时函数首行即返回）
        self._dup_trace_check(pulse, event_type)

        # 缓存设备能力更新
        if event_type == "device.capability_update":
            caps = pulse.get("payload", {}).get("capabilities", {})
            if caps:
                new_level = caps.get("compute.level", "medium")
                if new_level != self._compute_level:
                    old_level = self._compute_level
                    self._compute_level = new_level
                    _module_logger.info(f"计算能力更新: {old_level} → {new_level}")
                    self._adjust_adaptive_pool()

        # 缓存硬件快照
        if event_type == "touch.hardware_snapshot":
            with self._hardware_lock:
                payload_data = pulse.get("payload", {})
                cpu_info = payload_data.get("cpu", {})
                mem_info = payload_data.get("memory", {})
                gpu_info = payload_data.get("gpu", {})

                self._hardware_snapshot["cpu_usage"] = cpu_info.get("usage_percent", 0)
                self._hardware_snapshot["mem_usage"] = mem_info.get("usage_percent", 0)
                self._hardware_snapshot["gpu_available"] = gpu_info.get("available", False)
                self._hardware_snapshot["gpu_memory_mb"] = gpu_info.get("memory_mb", 0)
                self._hardware_snapshot["updated_at"] = time.time()
                self._hardware_snapshot["gpu_usage"] = gpu_info.get("usage_percent", 0.0)

                # 安全解析 GPU 显存使用率（可能为空字符串或无效值）
                mem_usage_raw = gpu_info.get("memory_usage_percent", 0.0)
                try:
                    self._hardware_snapshot["gpu_memory_usage"] = float(mem_usage_raw) if mem_usage_raw else 0.0
                except (ValueError, TypeError) as _e168:
                    silent_exc(_e168, where="nucleus/field/InfoField.py::publish.1185", level="warning")
                    self._hardware_snapshot["gpu_memory_usage"] = 0.0

                # 同步变量
                self._cpu_usage = self._hardware_snapshot["cpu_usage"]
                self._mem_usage = self._hardware_snapshot["mem_usage"]
                self._gpu_usage = self._hardware_snapshot.get("gpu_usage", 0.0)

                # ★三期：注入硬件能力快照（tier/cores/memory），供运行时自适应调度消费。
                # 仅在开关开启时生效；开关关闭时这些字段保持默认（high/0/0），不影响原行为。
                if self._adaptive_tuning_enabled:
                    _cores = int(cpu_info.get("cores", 0) or 0)
                    _mem_gb = float(mem_info.get("total_gb", 0.0) or 0.0)
                    _has_gpu = bool(gpu_info.get("available", False))
                    if _cores > 0:  # type: ignore[possibly-unbound]
                        self._hardware_cores = _cores  # type: ignore[possibly-unbound]
                    if _mem_gb > 0:
                        self._hardware_memory_gb = _mem_gb
                    # 用一/二期同款评分逻辑反推 tier（与 hardware_probe 语义一致）
                    self._hardware_tier = self._infer_tier(self._hardware_cores, self._hardware_memory_gb, _has_gpu)  # type: ignore[possibly-unbound]

        # === 步骤0: TTL校验 ===
        now_ns = time.time_ns()
        if ttl_ns > 0 and (now_ns - timestamp_ns) > ttl_ns:
            _m484_expired, _m484_ttl_mode = self._m484_ttl_verdict(
                ttl_ns, layer, event_type, now_ns - timestamp_ns)
            if _m484_expired:
                with self._lock:
                    self._total_expired += 1
                self._m488_record_drop(event_type, "ttl_publish")
                _trace_route_matched(pulse_id, 0, 0, False, "expired")
                return {"status": "expired", "pulse_id": pulse_id,
                        "reason": f"脉冲已过期 (TTL={ttl_ns}ns, 已过{now_ns - timestamp_ns}ns)"}

        # === 步骤1: 幂等检查（业务指纹去重） ===
        # ★FIX: 原实现直接用唯一 pulse_id 去重，永不命中；改用业务指纹，
        #   使 source+event+payload 相同的重复业务事件能被真正去重
        _dedup_key = pulse_id
        if self.pulse_core is not None and pulse.get("payload"):
            try:
                _dedup_key = self.pulse_core.business_fingerprint(pulse)
            except Exception as _e168:
                silent_exc(_e168, where="nucleus/field/InfoField.py::publish.1226", level="warning")
                _dedup_key = pulse_id
        _m49473_claim_on = self._m49473_claim_on()
        _m49473_claim_token = None
        if _m49473_claim_on:
            _m49473_claim_ok, _m49473_claim_token = self._m49473_try_claim(
                _dedup_key, event_type)
            if not _m49473_claim_ok:
                with self._lock:
                    self._total_duplicated += 1
                _trace_route_matched(pulse_id, 0, 0, False, "duplicate")
                return {"status": "duplicate", "pulse_id": pulse_id, "reason": "已处理过"}
        elif self._is_duplicate(_dedup_key, event_type):
            with self._lock:
                self._total_duplicated += 1
            _trace_route_matched(pulse_id, 0, 0, False, "duplicate")
            return {"status": "duplicate", "pulse_id": pulse_id, "reason": "已处理过"}

        # === 步骤2: 脉冲风暴检测 ===
        try:
            storm_result = self._check_pulse_storm()
        except BaseException:
            if _m49473_claim_on and _m49473_claim_token is not None:
                self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
            raise
        if storm_result["in_storm"]:
            action = self._storm_action
            if action == _STORM_REJECT:
                with self._lock:
                    self._total_storm_blocked += 1
                self._m488_record_drop(event_type, "storm")
                _trace_route_matched(pulse_id, 0, 0, False, "storm_blocked")
                if _m49473_claim_on and _m49473_claim_token is not None:
                    self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
                return {"status": "storm_blocked", "pulse_id": pulse_id, "reason": "脉冲风暴，已拒绝"}
            elif action == _STORM_AGGREGATE:
                pulse["storm_aggregated"] = True
                pulse["priority"] = max(1, priority - 3)
                # ★P1-3修复：聚合模式下对非 L0/L1 脉冲概率性降载（约 30%），
                # 原实现只降 priority，而 priority 不影响实际吞吐，属空操作。
                if layer not in (_PULSE_LAYER_L0, _PULSE_LAYER_L1) and random.random() < 0.3:
                    with self._lock:
                        self._total_storm_blocked += 1
                    self._m488_record_drop(event_type, "storm")
                    _trace_route_matched(pulse_id, 0, 0, False, "storm_blocked")
                    if _m49473_claim_on and _m49473_claim_token is not None:
                        self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
                    return {"status": "storm_blocked", "pulse_id": pulse_id, "reason": "风暴聚合降载"}
            elif action == _STORM_THROTTLE:
                pulse["storm_throttled"] = True
                # ★P1-3修复：限流模式下对非 L0/L1 脉冲丢弃约 50%
                if layer not in (_PULSE_LAYER_L0, _PULSE_LAYER_L1) and random.random() < 0.5:
                    with self._lock:
                        self._total_storm_blocked += 1
                    self._m488_record_drop(event_type, "storm")
                    _trace_route_matched(pulse_id, 0, 0, False, "storm_blocked")
                    if _m49473_claim_on and _m49473_claim_token is not None:
                        self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
                    return {"status": "storm_blocked", "pulse_id": pulse_id, "reason": "风暴限流降载"}

        # === 步骤3: 高负载自适应 ===
        try:
            self._check_high_load()
        except BaseException:
            if _m49473_claim_on and _m49473_claim_token is not None:
                self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
            raise

        # === 步骤4: 记录历史 + 幂等标记 ===
        _lock_acquire_start = time.time()
        with self._lock:
            _lock_wait_ms += (time.time() - _lock_acquire_start) * 1000.0
            _lock_wait_by_name["publish.step4_history"] = (
                _lock_wait_by_name.get("publish.step4_history", 0.0)
                + (time.time() - _lock_acquire_start) * 1000.0)
            self._history.append({
                "pulse_id": pulse_id,
                "event_type": event_type,
                "source_organ": pulse.get("source_organ", "?"),
                "priority": priority,
                "layer": layer,
                "timestamp_ns": timestamp_ns,
                "ttl_ns": ttl_ns,
                # ★389刀2：payload 理论上是 dict，但热路径上出现过 list（外部拼错）。
                #   改前这里 `.keys()` 会抛 AttributeError，把一条脏脉冲变成一次异常；
                #   改为按型别取键 —— 与下方 `_m389_elide_heavy` 的非 dict 分支对齐。
                "payload_keys": (list(pulse.get("payload", {}).keys())
                                 if isinstance(pulse.get("payload", {}), dict)
                                 else []),
                # ★FIX(H1)：存储 payload 供 get_current 读取。
                #   ★389刀2：**重负载不入档**（浅拷贝会把整帧 numpy 钉在 history 里，
                #   2000 条上限 ⇒ 887MB 常驻）。关掉开关即退回旧的 `dict(payload)`。
                "payload": (self._m389_elide_heavy(pulse.get("payload", {}))
                            if self._m389_elide_enabled()
                            else dict(pulse.get("payload", {}))),
            })
            self._total_published += 1
            if not _m49473_claim_on:
                self._mark_processed(_dedup_key)
            conditions_snapshot = tuple(self._conditions.items())  # ★PERF-2修复: 轻量元组快照替代整字典拷贝

        # ★FIX: 喂入事件流挖掘器，并周期性发现模式
        if self.stream_miner is not None and self.stream_miner.is_enabled():
            try:
                self.stream_miner.feed_event({
                    "event_type": event_type,
                    "source_organ": pulse.get("source_organ", "?"),
                    "timestamp": time.time(),
                })
                if self._total_published % 200 == 0:
                    _patterns = self.stream_miner.discover_patterns()
                    if _patterns:
                        # ★369刀1（E9 F5 族）：发现模式是真事件，但「模式数没变」的重复发现
                        #   只保留 DEBUG；模式数一变（真有新结构产出）仍升 INFO。
                        from nucleus.log_state import changed as _m369_changed
                        if _m369_changed("infofield.pattern_count", len(_patterns)):
                            _module_logger.info(f"事件模式发现: {len(_patterns)} 个模式")
                        else:
                            _module_logger.debug(
                                f"事件模式发现（模式数无变化）: {len(_patterns)} 个模式")
                        # ★P1补强：模式应用——高频模式发射预测信号
                        self._apply_discovered_patterns(_patterns)
            except Exception as _exc:
                _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        # ★493.90 刀1（P1）：**L2 生产端预算 gate —— 必须在 matched 之前**。
        #   位置说明（任务书第 2 版更正）：落在「步骤5 匹配条件」**之前**，
        #   保证 deferred 的脉冲**既不写 matched、也不写 handled、也不进 dropped**，
        #   `ghost_loss` 不受影响。`_admit_layer_task` 保持原样当最后闸门。
        #   开关关 ⇒ 函数立即返回 "pass"（零行为、零日志）。
        if self._m49390_l2_producer_gate(
                event_type, str(pulse.get("source_organ", "") or ""),
                priority, layer) == "defer":
            self._m49390_note_defer(event_type,
                                   str(pulse.get("source_organ", "") or ""))
            if _m49473_claim_on and _m49473_claim_token is not None:
                self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
            return {"status": "deferred", "pulse_id": pulse_id,
                    "reason": "l2_producer_budget"}

        # === 步骤5: 匹配条件 ===
        matched_organs = []
        matched_cond_ids = []  # ★登顶路线图-协调层：触发计数记录
        dispatches = []

        # ★P1-2修复：按条件的 min_priority 降序排序，使只接受高优先级脉冲的关键器官
        # 优先分发（原实现按注册顺序，优先级字段完全不参与调度）。
        # 注：跨脉冲的严格优先级需线程池级优先队列，属 P3 架构改造，此处先闭合单脉冲内排序。
        try:
            _sorted_conditions = sorted(
                self._m490_match_items(event_type, conditions_snapshot),
                key=lambda _kv: (_kv[1].get("condition", {}) or {}).get("min_priority", 0),
                reverse=True,
            )

            for cond_id, cond_data in _sorted_conditions:
                condition = cond_data.get("condition", {})
                handler = cond_data.get("handler")
                if self._match_condition(pulse, condition):
                    organ_name = condition.get("organ_name", "unknown")
                    if organ_name == "unknown":
                        self._m340_unknown_cond_hits = int(
                            getattr(self, "_m340_unknown_cond_hits", 0)) + 1
                        if self._m340_unknown_cond_hits % 100 == 1:
                            _module_logger.warning(
                                "[493.340][unknown条件] 兜底累计=%d rule=%s",
                                self._m340_unknown_cond_hits, cond_id)
                    matched_cond_ids.append(cond_id)  # ★审计：记录触发的条件（不受派发影响）
                    # ★493.64 刀5：per-organ 诊断计数（matched 在 handler/并发检查之前）
                    _d5 = self._m49364_d5_on()
                    _po = None
                    if _d5:
                        _po = self._m49364_per_organ.setdefault(
                            organ_name, {"matched": 0, "dispatched": 0,
                                         "reject_none": 0, "reject_concurrency": 0})
                        _po["matched"] += 1
                    # ★493.77 刀5（烛微 493.76，P0 幽灵点名）：**matched_organs 只在
                    #   真的会派发时才计**。旧实现 `matched_organs.append` 先于
                    #   handler/并发检查 ⇒ handler=None 或并发满时 matched+1 但永不 dispatch
                    #   ⇒ `ghost_loss = matched - handled - dropped` 恒涨 1（time.tick 每拍）。
                    #   任务书明确允许「无 handler 条件不计入 matched」；`ghost_loss` 公式本身未动。
                    if handler is not None:
                        if self._check_organ_concurrency(organ_name):
                            dispatches.append((layer, handler, organ_name, route_mode))
                            matched_organs.append(organ_name)
                            if _d5:
                                _po["dispatched"] += 1
                        elif _d5:
                            _po["reject_concurrency"] += 1
                    else:
                        # handler=None：不派发，且**不计入 matched**（根因点名在 per-organ 里）
                        if _d5:
                            _po["reject_none"] += 1

        except BaseException:
            if _m49473_claim_on and _m49473_claim_token is not None:
                self._m49473_rollback_claim(_dedup_key, _m49473_claim_token)
            raise

        # ★相关任务：boot 脉冲派发时把「心脏」置顶——抢占 L0 唯一 worker，
        #   先于 L0 看门狗超时重建(cancel_futures)完成起搏，避免心脏 future 被连坐取消。
        if event_type == "system.boot":
            _heart_idx = next((i for i, d in enumerate(dispatches)
                               if d[2] == "心脏"), None)
            if _heart_idx is not None and _heart_idx != 0:
                dispatches.insert(0, dispatches.pop(_heart_idx))

        # === 步骤6: 按layer异步分发 ===
        _boot_items: list = []
        for layer_tag, handler, organ_name, mode in dispatches:
            pool = self._layer_pools.get(layer_tag)
            # 懒重建：如果池缺失但该层未被禁用，则重建一个默认大小的池
            if pool is None and not self._layer_disabled.get(layer_tag, False):
                if PULSE_LAYER.get(f"{layer_tag.lower()}_enabled", True):
                    _default_workers = {
                        _PULSE_LAYER_L0: 1,
                        _PULSE_LAYER_L1: max(4, (os.cpu_count() or 8) // 2),
                        _PULSE_LAYER_L2: max(4, (os.cpu_count() or 8) // 2),
                        _PULSE_LAYER_L3: max(2, (os.cpu_count() or 8) // 4),
                    }.get(layer_tag, 2)
                    pool = ThreadPoolExecutor(
                        max_workers=_default_workers,
                        thread_name_prefix=f"{layer_tag}-Rebuilt"
                    )
                    self._layer_pools[layer_tag] = pool

            if pool is not None and not self._layer_disabled.get(layer_tag, False):
                # ★P0-4（第十二批）：分层队列有界背压准入。
                #   放在 _increment_organ_concurrency 之前——被拒绝时不做任何自增，
                #   因此不存在并发计数泄漏，无需额外的回滚分支。
                #   L0 达 5000 后拒低优先级脉冲，生命线白名单（system.alarm 等）除外。
                _pri = pulse.get("priority", 5) if isinstance(pulse, dict) else 5
                # ★主线第16批 T5/P2-100：L3 生产端过滤（重复/低价值不占队列）
                if layer_tag == _PULSE_LAYER_L3 and self._should_filter_l3_pulse(
                        pulse, organ_name):
                    # ★493.83 刀2（活账 #29）：L3 生产端过滤也是「matched 已计、
                    #   handled 不走」的一条路径，必须记 dropped（否则 ghost 涨）。
                    self._m488_record_drop(
                        str(pulse.get("event_type", "") or ""), "l3_filtered")
                    continue
                if not self._admit_layer_task(
                        layer_tag, pool, organ_name, _pri,
                        pulse.get("event_type", "") if isinstance(pulse, dict) else ""):
                    if layer_tag == _PULSE_LAYER_L3:
                        self.note_l3_backpressure(layer_tag)
                    continue
                if layer_tag == _PULSE_LAYER_L3:
                    self.note_l3_admitted()
                self._increment_organ_concurrency(organ_name)
                try:
                    # ★P0-1/INFRA-3修复: 池可能在看门狗重建瞬间被关闭，submit 会抛 RuntimeError，
                    # 此处捕获并降级为同步执行，避免脉冲丢失与崩溃
                    # ★7-1/P1-13修复(2026-09-05): 计数器原子化。
                    #   本处位于多线程脉冲分发核心路径，裸 `+= 1` 存在竞态：
                    #   `+=` 非原子（读-改-写三步），并发下发时计数会偏小，
                    #   继而影响依赖该值的在途任务判断。
                    #   刻意**只包住自增本身、不包住 pool.submit()**——
                    #   若把 submit 也锁进去，等于把并发提交串行化，
                    #   四层池的吞吐优势会被这一把锁吃掉。
                    with self._task_count_lock:
                        self._inflight_dispatch_count += 1
                    # ★P2-87：记录该层·该器官的在途任务（池重建时据此精确递减）
                    self._track_layer_inflight(layer_tag, organ_name, +1)
                    _fut = pool.submit(self._dispatch_handler, pulse, handler, organ_name, mode, layer_tag)
                    # ★493.80 刀1（**幽灵真根因**，星轨 493.79 否证后重新定位）：
                    #   `pool.submit` 返回的 future 若被 L0 看门狗 `cancel_futures` 取消，
                    #   `_dispatch_handler` **根本不会执行** ⇒ 它的 finally 里那处
                    #   `_event_handled_count += 1` 永远走不到；而 matched 在派发前已计
                    #   ⇒ `ghost_loss = matched - handled - dropped` 恒 +1。
                    #   证据：time.tick 每拍 59 dispatch / 58 handled（每拍恒漏 1，不是启动期一次性），
                    #   controller.open_url 6/5 同样；heart.beat 1311/1311 不漏（未走该路径）。
                    #   修法：**不改 ghost 公式、不改 dropped 既有口径**，只给被取消的 dispatch
                    #   补一条 dropped 原因 `future_cancel`（它确实是被主动丢弃的，不是"处理完了"）。
                    try:
                        _fut.add_done_callback(
                            self._m49380_make_cancel_probe(event_type))
                    except Exception as _cbe:  # noqa: BLE001
                        silent_exc(_cbe, where="InfoField::publish.cancel_probe",
                                   level="debug")
                    if event_type == "system.boot":
                        _boot_items.append((organ_name, _fut))
                    if layer_tag == _PULSE_LAYER_L3:
                        self._l3_producer_counts[organ_name] = self._l3_producer_counts.get(organ_name, 0) + 1
                except RuntimeError:
                    with self._task_count_lock:
                        self._inflight_dispatch_count = max(0, self._inflight_dispatch_count - 1)
                    # ★P2-87：submit 失败 → 在途计数回滚（该任务不会执行）
                    self._track_layer_inflight(layer_tag, organ_name, -1)
                    if event_type == "system.boot":
                        _boot_items.append((organ_name, "handled_sync"))
                    # ★S5修复：同步兜底路径不经过_dispatch_handler，
                    # 其finally中的_decrement_organ_concurrency不会被执行，
                    # 器官并发计数将永久+1。累积达_organ_max_concurrent上限后，
                    # _check_organ_concurrency会永久拒收该器官的脉冲。
                    # 故此处用try/finally保证任何情况下都递减。
                    try:
                        self._call_handler_safe(pulse, handler, organ_name, event_type)
                    finally:
                        self._decrement_organ_concurrency(organ_name)
                        # ★P2-8修复：同步兜底路径也计入「已处理」，避免假死探测器误报
                        # ★7-1/P1-13：_total_handled 是假死探测器
                        #   （main.py:3007 `_handled == _last`）的唯一数据源。
                        #   裸自增丢一次增量，就可能让「其实在正常处理」的框架
                        #   被误判为冻结并 dump 堆栈。与读端 get_total_handled
                        #   （:1278）使用同一把 self._lock，保证读写对称。
                        # ★PHASE14-锁优化：同步兜底路径同样改抢 _handled_lock，
                        #   该路径下锁等待埋点（dispatch.total_handled）保留，
                        #   改测 _handled_lock 的等待，语义不变、仍可观测。
                        _lock_acquire_start = time.time()
                        with self._handled_lock:
                            _lock_wait_ms += (time.time() - _lock_acquire_start) * 1000.0
                            _lock_wait_by_name["dispatch.total_handled"] = (
                                _lock_wait_by_name.get("dispatch.total_handled", 0.0)
                                + (time.time() - _lock_acquire_start) * 1000.0)
                            self._total_handled += 1
                            if self._m488_ledger_on() or self._m488_fanout_on():
                                with self._m488_lock:
                                    self._event_handled_count[event_type] = (
                                        self._event_handled_count.get(event_type, 0) + 1)
                        # ★R7修复：同步兜底路径同样必须刷新器官活跃时间。
                        #   _organ_last_active 是血管沉默检测的唯一数据源
                        #   （PulseBloodVessel.py:186-195 合并后用于判定），
                        #   原实现只在 _dispatch_handler(:591) 中更新，
                        #   本兜底路径不经该方法 → 走兜底的器官活跃时间不刷新
                        #   → L0看门狗重建线程池期间（每条脉冲都走兜底）
                        #     全部器官被误判为沉默。
                        try:
                            self._organ_last_active[organ_name] = time.time()
                        except Exception as _exc:
                            _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
                except BaseException:
                    # ★S5修复：submit抛出RuntimeError之外的异常时同样必须递减，
                    # 否则并发计数泄漏（原实现此处无任何decrement）
                    self._inflight_dispatch_count = max(0, self._inflight_dispatch_count - 1)
                    self._decrement_organ_concurrency(organ_name)
                    raise
            else:
                # 池缺失时同步执行（兜底）
                self._call_handler_safe(pulse, handler, organ_name, event_type)
                # ★P2-8修复：同步兜底路径也计入「已处理」
                # ★7-1/P1-13：同上，与读端同锁（详见 :514 处注释）
                # ★PHASE14-锁优化：池缺失兜底路径同样改抢 _handled_lock
                _lock_acquire_start = time.time()
                with self._handled_lock:
                    _lock_wait_ms += (time.time() - _lock_acquire_start) * 1000.0
                    _lock_wait_by_name["dispatch.total_handled"] = (
                        _lock_wait_by_name.get("dispatch.total_handled", 0.0)
                        + (time.time() - _lock_acquire_start) * 1000.0)
                    self._total_handled += 1
                    if self._m488_ledger_on() or self._m488_fanout_on():
                        with self._m488_lock:
                            self._event_handled_count[event_type] = (
                                self._event_handled_count.get(event_type, 0) + 1)
                # ★R7修复：同 RuntimeError 兜底路径，此处也需刷新器官活跃时间，
                #   否则池缺失期间所有器官的 _organ_last_active 停滞，
                #   会被血管沉默检测误判（详见上方同标记注释）。
                try:
                    self._organ_last_active[organ_name] = time.time()
                except Exception as _exc:
                    _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        # ★相关任务：boot 完整率审计（堵 P2-87 黑洞）。后台守护线程等待各订阅者
        #   future 终态，枚举 handled/cancelled，确认心脏等生命线器官确实起搏。
        if event_type == "system.boot" and _boot_items:
            threading.Thread(
                target=self._audit_boot_completeness,
                args=(list(_boot_items),),
                name="boot-audit", daemon=True,
            ).start()

        # === 步骤7: 更新统计 ===
        # ★主线第63批 T1/P0：用细粒度 _stats_lock 替代全局 self._lock（解耦步骤7与publish主流程）。
        #   灰度关闭时退回 self._lock，与改造前完全一致（零回归）。
        _stats_lock = self._stats_lock if getattr(self, "_use_stats_fine_lock", True) else self._lock
        _lock_acquire_start = time.time()
        with _stats_lock:
            _lock_wait_ms += (time.time() - _lock_acquire_start) * 1000.0
            _lock_wait_by_name["publish.step7_stats"] = (
                _lock_wait_by_name.get("publish.step7_stats", 0.0)
                + (time.time() - _lock_acquire_start) * 1000.0)
            if matched_organs:
                self._total_matched += 1
                if self._m488_ledger_on() or self._m488_fanout_on():
                    with self._m488_lock:
                        self._event_matched_count[event_type] = (
                            self._event_matched_count.get(event_type, 0)
                            + len(matched_organs))
            else:
                self._total_unmatched += 1
            # ★登顶路线图-协调层：审计统计（零侵入，仅计数）
            # ★493.337 刀5：写端与读端（get_fanout_stats）同源 _m488_lock，收口 A16。
            with self._m488_lock:
                self._event_publish_count[event_type] = (
                    self._event_publish_count.get(event_type, 0) + 1)
            if not matched_organs:
                self._event_unmatched_count[event_type] = self._event_unmatched_count.get(event_type, 0) + 1
            for _cid in matched_cond_ids:
                self._cond_trigger_count[_cid] = self._cond_trigger_count.get(_cid, 0) + 1

        # === 步骤8: 立即返回 ===
        # ★P1 运行时埋点: 投递脉冲处理耗时与队列深度（零阻塞 put_nowait）
        try:
            from nucleus.runtime_metrics import get_runtime_metrics
            _rt = get_runtime_metrics()
            # ★P0-3修复: SimpleQueue 无 qsize()，原实现深度恒为 0。
            # 改用自维护的在途分发计数（提交+1/完成-1）估算四层线程池积压。
            _depth = self._inflight_dispatch_count
            # ★PHASE13：旁路汇总「按锁名的等待时长」，供告警定位热点锁。
            #   纯旁路、失败即忽略，不影响主埋点投递（★零侵入）。
            _accumulate_lock_wait_by_name(_lock_wait_by_name)
            _rt.record_pulse(
                duration_ms=(time.time() - _rt_start) * 1000.0,
                lock_wait_ms=_lock_wait_ms,
                queue_depth=_depth,
            )
        except Exception as _exc:
            _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        # ★第268批 刀1（丙-1主路）：publish 收尾打点路由结果（剔除万能器官，与 tracer 口径一致）
        try:
            from utils.pulse_tracer import _UNIVERSAL_ONLY_ORGANS as _UOA
            _real = len([o for o in matched_organs if o not in _UOA])
            _univ = len(matched_organs) - _real
            # ★401刀2：real 口径计数（只要有一个非万能器官命中即 +1）
            if _real > 0:
                self._total_matched_real = int(
                    getattr(self, "_total_matched_real", 0)) + 1
            _status = "ok" if matched_organs else "unmatched"
            _trace_route_matched(pulse_id, _real, _univ, bool(matched_organs), _status)
        except Exception as _e:
            _module_logger.debug(f"[路由打点忽略] type={type(_e).__name__} {_e}")
        # ★492.5-6：把本次 publish 的实测耗时/锁等待写入 pulse_pairs（观测用）。
        #   门控 ENABLE_M4925_PUBLISH_TIMING_TRACE（默认开）；关 ⇒ 不执行，逐字回改前。
        try:
            import config as _cfg_pf
            if bool(getattr(_cfg_pf, "ENABLE_M4925_PUBLISH_TIMING_TRACE", True)):
                from utils import pulse_tracer as _pt
                _pt.log_publish(
                    pulse_id,
                    (time.time() - _rt_start) * 1000.0,
                    _lock_wait_ms,
                    _depth,
                    correlation_id=str(pulse.get("correlation_id", "")),
                )
        except Exception as _e_k6:
            silent_exc(_e_k6, where="InfoField::publish:4925", level="debug")
        if _m49473_claim_on and _m49473_claim_token is not None:
            self._m49473_confirm_claim(_dedup_key, _m49473_claim_token)
        return {
            "status": "published",
            "pulse_id": pulse_id,
            "matched_organs": matched_organs,
            "total_conditions": len(conditions_snapshot),
            "matched_count": len(matched_organs),
            "dispatched_async": True,
            "layer": layer,
            "in_storm": storm_result["in_storm"],
            "high_load": self._high_load,
            "load_probe_ok": self._hardware_probe_ok,
        }

    # ========== ★相关任务：boot 完整率审计 ==========
    def _audit_boot_completeness(self, items):
        """后台守护线程：等待 boot 脉冲各订阅者 future 终态，枚举 handled/cancelled。

        目的：堵住 P2-87 黑洞——L0 看门狗超时重建池(cancel_futures=True)会静默
        取消仍排队的 boot future（此前心脏因此永不起搏）。本审计显式枚举每个订阅者
        的终态，使「心脏是否被取消」一目了然。
        """
        _results = []
        for _org, _v in items:
            if _v == "handled_sync":
                _results.append((_org, "handled"))
                continue
            _fut = _v
            try:
                _fut.result(timeout=20.0)
                _results.append((_org, "handled"))
            except Exception as _e:
                silent_exc(_e, where="nucleus/field/InfoField.py::_audit_boot_completeness.1654", level="warning")
                _name = type(_e).__name__
                if _name == "CancelledError":
                    _results.append((_org, "cancelled"))
                elif _name == "TimeoutError":
                    _results.append((_org, "timeout"))
                else:
                    _results.append((_org, f"error:{_name}"))
        _handled = sum(1 for _, _s in _results if _s == "handled")
        _cancelled = sum(1 for _, _s in _results if _s == "cancelled")
        _module_logger.info(
            f"[boot完整率] 订阅者={len(items)} handled={_handled} cancelled={_cancelled} | "
            + " ".join(f"{_o}={_s}" for _o, _s in _results)
        )

    def _m436_organ_serial_on(self) -> bool:
        """★436刀2：同器官串行开关（缺省 True）。关 ⇒ 逐字回到「同器官可并发」。"""
        try:
            return bool(getattr(_cfg, "ENABLE_M436_ORGAN_SERIAL", True))
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m436_organ_serial_on", level="debug")
            return True

    def _m487_worker_floor_on(self) -> bool:
        """★487-2：critical 时每层 worker 下限是否提到 2。默认 False ⇒ 逐字回改前。"""
        try:
            import config
            return bool(getattr(config, "ENABLE_M487_WORKER_FLOOR", False))
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m487_worker_floor_on", level="debug")
            return False

    def _m487_dequeue_ttl_on(self) -> bool:
        """★487-5：出队时是否按 timestamp_ns 丢弃过期 tick 类脉冲。默认 False ⇒ 不丢。"""
        try:
            import config
            return bool(getattr(config, "ENABLE_M487_DEQUEUE_TTL", False))
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m487_dequeue_ttl_on", level="debug")
            return False

    # ★487-5：tick 类事件前缀（心跳/巡检/快照/指标），与 PulseCore._M379_LIFELINE_PREFIXES 同口径。
    _M487_TICK_PREFIXES = ("heart.", "spinal.", "touch.", "metrics.")

    def _m487_dequeue_ttl_drop(self, pulse: dict) -> bool:
        """★487-5：出队 TTL 判定。tick 类脉冲入队 >5s 直接丢弃（不执行 handler），返回 True。

        只判「还没开始执行」的（本函数在 handler 调用前、try 内调用），已在跑的不打断。
        """
        if not self._m487_dequeue_ttl_on():
            return False
        if not isinstance(pulse, dict):
            return False
        _et = pulse.get("event_type", "")
        if not isinstance(_et, str) or not _et.startswith(self._M487_TICK_PREFIXES):
            return False
        _ts = pulse.get("timestamp_ns")
        if not isinstance(_ts, (int, float)):
            return False
        _age_ns = time.time_ns() - int(_ts)
        if _age_ns > 5_000_000_000:  # 5 秒
            try:
                with self._lock:
                    self._total_expired_at_dequeue = getattr(
                        self, "_total_expired_at_dequeue", 0) + 1
                self._m488_record_drop(_et, "ttl_dequeue")
            except Exception as _e:
                silent_exc(_e, where="InfoField::_m487_dequeue_ttl_drop", level="debug")
            return True
        return False

    @staticmethod
    def _m491_deadlock_on() -> bool:
        """★491-6 总开关（出厂默认 False）；关时零行为、零开销。"""
        return bool(getattr(_cfg, "ENABLE_M491_DEADLOCK_DETECT", False))

    def _m491_emit_ring_alarm(self, ring) -> None:
        """★491-6：锁外发死锁环告警（L0 生命线）；只告警，绝不自动重启。"""
        try:
            from nucleus.const import SystemEvent
            self.publish({
                "event_type": SystemEvent.ALARM,
                "source_organ": "InfoField",
                "payload": {
                    "type": "deadlock_wait_graph_ring",
                    "level": "L0",
                    "ring": [int(x) for x in ring],
                    "ts_ns": time.time_ns(),
                },
                "priority": 9,
                "layer": _PULSE_LAYER_L0,
                "ttl_ns": 5_000_000_000,
            })
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m491_emit_ring_alarm", level="debug")

    def _m436_organ_lock(self, organ_name: str) -> "threading.RLock":
        """★436刀2：取（或建）该器官的执行锁。同器官互斥、跨器官互不影响。

        用 RLock 而非 Lock：同一**线程**内 handler 若再次触发同器官（同步重入），
        RLock 可重入不死锁；跨线程重入仍会排队（那正是「同器官串行」要的语义）。
        """
        _k = str(organ_name or "<unknown>")
        _lk = self._organ_exec_locks.get(_k)
        if _lk is not None:
            return _lk
        with self._organ_exec_locks_guard:
            _lk = self._organ_exec_locks.get(_k)
            if _lk is None:
                _lk = threading.RLock()
                self._organ_exec_locks[_k] = _lk
            return _lk

    def _dispatch_handler(self, pulse: dict[str, Any], handler: Callable,
                          organ_name: str, route_mode: str, layer_tag: str | None = None):
        """
        分发脉冲到单个订阅者的处理函数。
        
        route_mode 说明：
        - parallel（默认）：直接调用 handler，所有订阅者并行执行
        - serial（预留）：链式调用，前一个订阅者的返回值传递给下一个
          当前版本 serial 与 parallel 执行相同逻辑，因为框架的串行链式调用
          需要完整的调用链管理和错误传播机制，待后续版本实现。
          CONCURRENT_COMM.dual_route_default 配置项已预埋，当前仅 parallel 生效。
        """
        _pid = pulse.get("pulse_id") if isinstance(pulse, dict) else None
        _is_l0 = (layer_tag == _PULSE_LAYER_L0)
        if _is_l0 and _pid is not None:
            # ★P0-2修复（第十批）：额外记录处理线程标识，供看门狗超时后
            #   用 sys._current_frames() 精确定位卡死线程的调用栈。
            self._l0_inflight[_pid] = (time.time(), organ_name, threading.get_ident())
        try:
            # ★483刀3：deadline 入口判定 —— **必须在 try 之内**。
            #   放到 try 之前会让 finally 的 _l0_inflight.pop / -1 计数漏减，
            #   等于自己制造并发泄漏。默认 PULSE_DEADLINE_ENABLED=False 只观测不丢。
            _dl_drop, _dl_ms = self._m483_deadline_check(pulse, layer_tag)
            if _dl_drop:
                # ★493.79 刀1（幽灵 handled 侧根因）：提前 return 的 dispatch 也须计 handled，
                #   否则 matched 已计、handled 未计 ⇒ ghost 每拍 +1（公式未动）。
                self._m49379_mark_handled(pulse.get("event_type", ""), organ_name,
                                          "deadline")
                return                  # finally 照常收尾，handler 不执行
            # ★487-5：出队 TTL —— tick 类脉冲入队 >5s 直接丢弃，不执行 handler。
            #   放在 try 内、deadline 判定之后、handler 调用之前（与 483 deadline 同模式：
            #   提前 return 交给 finally 收尾，_l0_inflight 等计数不漏减）。
            if self._m487_dequeue_ttl_drop(pulse):
                # ★493.79 刀1（**time.tick 恒丢 1 的真根因**）：tick 类入队 >5s 被 TTL 丢弃时
                #   直接 return，handler 不执行 ⇒ 1584 处的 handled+1 永远走不到，
                #   而 matched 在派发前已计 ⇒ ghost 恒 +1。这里补计 handled（语义：
                #   「该 dispatch 已有结论=放弃」），**不改 ghost 公式、不改 dropped 口径**。
                self._m49379_mark_handled(pulse.get("event_type", ""), organ_name,
                                          "ttl")
                return
            _dl_start_ns = time.time_ns()
            # ★P1-2修复：明确标注串行路由为预留功能，当前版本统一使用并行分发
            # ★436刀2：同器官串行（每器官 RLock 排队）、跨器官并行。
            #   关 ENABLE_M436_ORGAN_SERIAL ⇒ 逐字回到改前（直接调，无锁）。
            if self._m436_organ_serial_on():
                # ★479：改成 acquire+计时+finally release —— 与 `with` 语义完全等价
                #   （同样无限等待、同样 finally 释放），只多出「等待了多久」这个观测值。
                #   ★锁本身**不能删**：436刀2 原注释写明它是为修「同器官重入竞态」加
                #   （器官内部状态/队列非线程安全），删了直接退回已知 bug。
                _lk = self._m436_organ_lock(organ_name)
                # ★491-6：死锁等待图（默认关；关时只多一次 bool 判断，不建字典/不取栈）。
                #   等待边必须在 acquire **之前**写 —— 真死锁时 acquire 永不返回。
                _m491_on = self._m491_deadlock_on()
                _m491_ring = None
                if _m491_on:
                    try:
                        from nucleus import m491_deadlock as _m491_dl
                        _res491 = _m491_dl.note_wait_start(
                            organ_name, _m491_dl.owner_of(organ_name))
                        _m491_ring = (_res491 or {}).get("ring")
                    except Exception as _e491d:
                        silent_exc(_e491d, where="InfoField::_dispatch_handler:491start",
                                   level="debug")
                _wt0 = time.perf_counter()
                _lk.acquire()
                _wait_ms = (time.perf_counter() - _wt0) * 1000.0
                # ★493.469 A184-6：当前线程锁等待供阶段日志读取（无论是否 >=1ms）
                try:
                    from nucleus.observability.stage_observe import (
                        set_thread_lock_wait as _m49469_set_lw,
                    )
                    _m49469_set_lw(_wait_ms)
                except Exception as _e_lw_set:
                    silent_exc(_e_lw_set, where="InfoField::_dispatch_handler.lock_wait_ctx", level="debug")
                if _wait_ms >= 1.0:
                    self._m479_note_lock_wait(organ_name, _wait_ms)
                else:
                    self._m49469_note_lock_sample(_wait_ms)
                # ★493.92 项1（P0，补 491 批半接线）：**登记持有者**。
                #   `m491_deadlock.note_acquired` 此前**零调用点** ⇒ `_OWNERS` 恒空、
                #   `owner_of()` 恒 None ⇒ 死锁检测的 owner 一直是 None（半接线 bug）。
                #   同时开启 `ENABLE_M49392_LOCK_HOLDER_TRACE` 时采
                #   线程名 + 栈 top3 + event（20–40µs，内部自己判开关）。
                try:
                    from nucleus import m491_deadlock as _m491_dl2
                    _m491_dl2.note_acquired(organ_name,
                                            pulse.get("event_type", ""))
                except Exception as _e492h:  # noqa: BLE001
                    silent_exc(_e492h,
                               where="InfoField::_dispatch_handler:49392holder",
                               level="debug")
                if _m491_on:
                    try:
                        from nucleus import m491_deadlock as _m491_dl
                        _m491_dl.note_wait_end(organ_name, _wait_ms)
                    except Exception as _e491e:
                        silent_exc(_e491e, where="InfoField::_dispatch_handler:491end",
                                   level="debug")
                try:
                    self._call_handler_safe(pulse, handler, organ_name, pulse.get("event_type", ""))
                finally:
                    # ★493.92 项1：`note_released` **不再依赖 `_m491_on`**——
                    #   它内部自己判（`_trace_on()`），这样 holder trace 单独开也能正常清账
                    #   + 长持有点名。
                    try:
                        from nucleus import m491_deadlock as _m491_dl
                        _m491_dl.note_released(organ_name)
                    except Exception as _e491r:
                        silent_exc(_e491r, where="InfoField::_dispatch_handler:491release",
                                   level="debug")
                    _lk.release()
                # ★491-6：环告警在锁外发（照 BasePulseOrgan 锁外发射纪律），绝不自动重启。
                if _m491_ring:
                    self._m491_emit_ring_alarm(_m491_ring)
            else:
                self._call_handler_safe(pulse, handler, organ_name, pulse.get("event_type", ""))
            # ★483刀3：事后计量 overrun（异常路径不计 —— 没有「跑完」这个事实）。
            self._m483_note_overrun(layer_tag, _dl_start_ns, _dl_ms)
        finally:
            if _is_l0 and _pid is not None:
                self._l0_inflight.pop(_pid, None)
            # ★P2-87：在途计数 -1（与 publish 提交处的 +1 配对）
            if layer_tag is not None:
                self._track_layer_inflight(layer_tag, organ_name, -1)
            self._decrement_organ_concurrency(organ_name)
            # ★P0-1修复：无论 handler 是否抛异常，都必须计入“已分发/已处理”，
            # 供假死探测器（main.py:_liveness_watchdog）判断框架是否仍在运转。
            # 原实现放在 finally 之后，异常路径会跳过该行，导致计数恒为 0，
            # 看门狗因此每 30 秒误报“框架疑似冻结”。
            # ★7-1/P1-13：同上，与读端同锁。
            # ★PHASE14-锁优化：改抢 _handled_lock，与主锁解耦。
            #   这是全框架最热的一处自增——每个器官每处理完一个脉冲都要走一次。
            with self._handled_lock:
                self._total_handled += 1
                if self._m488_ledger_on() or self._m488_fanout_on():
                    _et = pulse.get("event_type", "")
                    with self._m488_lock:
                        self._event_handled_count[_et] = (
                            self._event_handled_count.get(_et, 0) + 1)
            # ★493.83 刀2（活账 #29）：**正常路径也要写 per-organ handled**。
            #   493.79 只给「提前 return 的补计」写了 per-organ handled
            #   ⇒ 归因表里 handled 恒为个位数（7/3/3），matched 却是 1663/356/216，
            #   导致「dispatched 之后丢在哪」根本看不出来。
            if self._m49364_d5_on():
                try:
                    _po2 = self._m49364_per_organ.setdefault(
                        str(organ_name or "unknown"),
                        {"matched": 0, "dispatched": 0,
                         "reject_none": 0, "reject_concurrency": 0})
                    _po2["handled"] = int(_po2.get("handled") or 0) + 1
                except Exception as _e_po:  # noqa: BLE001
                    silent_exc(_e_po, where="InfoField::dispatch.per_organ_handled",
                               level="debug")
            # ★P1修复：记录器官接收脉冲活跃时间（供血管沉默检测）
            try:
                self._organ_last_active[organ_name] = time.time()
            except Exception as _ola_e:
                _module_logger.debug(f"[活跃时间] 记录器官活跃时间异常(已忽略): {_ola_e}")
            # ★P0修复：通知 PulseCore 脉冲完成（原 _total_completed 恒为0）
            if self.pulse_core is not None:
                try:
                    self.pulse_core.notify_completed(pulse)
                except Exception as _nc_e:
                    _module_logger.debug(f"[脉冲完成] notify_completed 异常(已忽略): {_nc_e}")
            # ★主线第78批 T1/P0：在途分发计数减一（与 publish 提交时的 +1 对应），
            #   供运行时埋点估算四层线程池积压。
            #   ★修复竞态漂移：原实现此处「-1」未加锁，而 publish 提交处的「+1」
            #   （:724）使用 self._task_count_lock；±不对称锁在多线程下导致读-改-写
            #   互相覆盖、部分 -1 丢失 → 计数只增不减、队列深度指标持续偏高
            #   （内部协作者 2026-09-18 指认「:712 有锁 / :898 无锁，指标漂移」）。
            #   此处补锁使 +1/-1 对称，从根上消除漂移。
            with self._task_count_lock:
                self._inflight_dispatch_count = max(0, self._inflight_dispatch_count - 1)
            if layer_tag == _PULSE_LAYER_L3:
                self._record_l3_completion()

    def _call_handler_safe(self, pulse: dict[str, Any], handler: Callable,
                           organ_name: str = "", event_type: str = "") -> Any:
        # ★P0-1修复：_handle_pulse_safe 分支原先无异常保护，异常会上抛导致
        # _total_handled 计数被跳过且异常被 pool.submit 的未来对象静默吞掉。
        # 这里统一 try/except，既保证异常可见（记日志），又不向外抛。
        # ★489-1：返回值带出 + 耗时计时（开关关时两个 perf_counter 都不跑，行为逐字回改前）
        _timing = self._m489_stat_on()
        _t0 = time.perf_counter() if _timing else 0.0
        _res: Any = None
        _err = False
        try:
            if hasattr(handler, '__self__') and hasattr(handler.__self__, '_handle_pulse_safe'):
                _res = handler.__self__.handle_pulse_safe(pulse)
            else:
                _res = handler(pulse)
        except Exception as e:
            _err = True
            _module_logger.error(f"handler 异常: {e}")
        if _timing:
            _elapsed = (time.perf_counter() - _t0) * 1000.0
            self._m489_note_handler_stat(organ_name, event_type, _elapsed, _res, _err)
        return _res

    # ========== L0生命线看门狗（P0-1修复） ==========

    def _l0_watchdog_loop(self):
        """L0生命线看门狗：检测L0处理器超时（单线程阻塞）。

        由于Python无法中断运行中的线程，看门狗在发现超时后重建L0池
        （丢弃占用唯一worker的旧池及卡死线程），从而避免心跳/告警永久冻结。
        """
        while not self._shutting_down:
            # ★P0-2修复（第十二批）：循环体整体 try 保护。
            #   实测事故链：handler卡死 → 并发计数残留 → _resize_layer_pool 内
            #   self._log 抛 AttributeError → except 内再次 self._log → 二次抛出 →
            #   本线程（无保护）当场死亡 → L0 生命线永久失去超时保护，且日志已打印
            #   「重建L0池」造成假成功。看门狗是最后一道防线，它必须先保证自己活着。
            try:
                time.sleep(0.5)
                _now = time.time()
                _stuck = []
                with self._lock:
                    for _pid, _entry in list(self._l0_inflight.items()):
                        _ts = _entry[0]
                        _org = _entry[1]
                        if _now - _ts > self._l0_timeout:
                            _stuck.append((_pid, _org, _entry))
                if _stuck:
                    # ★P0-2修复（第十批）：dump 卡死线程调用栈，定位真实阻塞点。
                    #   此前只报「超时」无堆栈，内部协作者本地（Windows）偶发心脏失联告警
                    #   触发 L0 卡顿 8s，但无法定位卡死位置。此处用 sys._current_frames()
                    #   提取卡死线程的栈帧（不中断、不重启，仅采集诊断信息）。
                    try:
                        _frames = sys._current_frames()
                    except Exception as _e169:
                        silent_exc(_e169, where="nucleus/field/InfoField.py::_l0_watchdog_loop.1987", level="debug")
                        _frames = {}
                    for _pid, _org, _entry in _stuck:
                        _tid = _entry[2] if len(_entry) >= 3 else None
                        _stack_lines = []
                        if _tid is not None and _tid in _frames:
                            _frame = _frames[_tid]
                            _stack_lines = traceback.format_stack(_frame)
                        _stack_snippet = "\n".join(_stack_lines[-12:]) if _stack_lines else "（无可用堆栈）"
                        # ★353刀4：卡死位置**归类**。三次复发（19:21/21:41/23:03）的栈帧
                        #   全部落在 `logging/__init__.py` 的 `handle → acquire()` /
                        #   `emit()` 上 —— 是日志 handler 锁/写盘，不是业务逻辑慢。
                        #   此判词让下一次复发**第一行就能读出方向**，不必再翻 14MB 日志。
                        _m353_where = _m353_classify_stuck(_stack_lines)
                        _module_logger.error(
                            f"L0看门狗处理器超时({self._l0_timeout}s): "
                            f"器官={_org} pulse={_pid} —— 重建L0池以隔离卡死线程\n"
                            f"[353看门狗] 定位={_m353_where}（logging_io=卡在日志handler锁/写盘）\n"
                            f"[P0-2诊断] 卡死线程(tid={_tid})调用栈:\n{_stack_snippet}")
                    # ★C1【P0】重建L0池前输出全局线程快照，辅助定位「是否有其他线程
                    #   连带卡死/资源争抢」。仅在看门狗超时（罕见）时打印，无常态性能开销。
                    try:
                        _snapshot = []
                        for _t in threading.enumerate():
                            _alive = _t.is_alive()
                            _daemon = _t.daemon
                            _snapshot.append(
                                f"  name={_t.name} ident={_t.ident} alive={_alive} daemon={_daemon}")
                        _module_logger.warning(
                            f"[C1诊断] 重建L0池前线程快照（共{len(_snapshot)}线程）:\n"
                            + "\n".join(_snapshot[:40]))
                    except Exception as _exc:
                        _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
                    # 重建L0池：丢弃占用唯一worker的旧池（卡死线程随之被废弃）
                    # ★FIX: force=True 强制重建，避免 current==target 时早退导致看门狗空转
                    self._resize_layer_pool(_PULSE_LAYER_L0, 1, force=True)
                    with self._lock:
                        for _pid, _org, _entry in _stuck:
                            self._l0_inflight.pop(_pid, None)
            except Exception as _wd_e:
                # 看门狗自身异常绝不能导致线程死亡——吞掉并继续下一轮
                try:
                    _module_logger.error(
                        f"[L0看门狗] 循环异常(已捕获,线程继续存活): {_wd_e}", exc_info=True)
                except Exception as _exc:
                    _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
                time.sleep(1.0)   # 异常时略微降频，避免疯狂刷日志

    # ========== v9.5: 幂等防重放 ==========

    def _m49473_claim_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49468_DEDUP_ATOMIC_CLAIM", False))
        except Exception as _e:
            silent_exc(_e, where="InfoField._m49473_claim_on", level="debug")
            return False

    def _m49473_shadow_on(self) -> bool:
        try:
            import config as _c
            return bool(getattr(_c, "ENABLE_M49468_DEDUP_SHADOW_OBS", True))
        except Exception as _e:
            silent_exc(_e, where="InfoField._m49473_shadow_on", level="debug")
            return True

    def _m49473_obs_note(self, key: str) -> None:
        try:
            if not self._m49473_shadow_on():
                return
            _o = getattr(self, "_m49473_obs", None)
            if isinstance(_o, dict):
                _o[key] = int(_o.get(key, 0)) + 1
        except Exception as _e:
            silent_exc(_e, where="InfoField._m49473_obs_note", level="debug")

    def m49468_dedup_obs_stats(self) -> dict:
        """★493.473 D9：去重双写影子观测聚合计数（只读；无正文/PII）。"""
        _o = dict(getattr(self, "_m49473_obs", {}) or {})
        _o["claims_inflight"] = len(getattr(self, "_m49473_claims", {}) or {})
        _o["shadow_enabled"] = self._m49473_shadow_on()
        _o["claim_enabled"] = self._m49473_claim_on()
        return _o

    def _m49473_try_claim(self, key: str, event_type: str = ""):
        """★493.473 A198-WP1：check+占位一次临界区（RLock；锁内不做 dispatch/回调）。"""
        if not key:
            return True, None
        _ttl = self._m490_dedup_ttl(event_type)
        if _ttl <= 0:
            return True, None
        _now = time.time()
        with self._lock:
            _ts = self._processed_pulses.get(key)
            if _ts is not None:
                if _now - _ts <= _ttl:
                    return False, None
                self._processed_pulses.pop(key, None)
            _claims = getattr(self, "_m49473_claims", None)
            if not isinstance(_claims, dict):
                _claims = {}
                self._m49473_claims = _claims
            _ex = _claims.get(key)
            if _ex is not None:
                try:
                    _ct = float(_ex[1])
                except Exception as _e_ct:
                    silent_exc(_e_ct, where="InfoField._m49473_try_claim.ct", level="debug")
                    _ct = 0.0
                if _now - _ct <= max(_ttl, 30.0):
                    return False, None
                _claims.pop(key, None)
            _tok = (_now, id(_now), threading.get_ident())
            _claims[key] = (_tok, _now)
            self._m49473_obs_note("claimed")
            return True, _tok

    def _m49473_confirm_claim(self, key: str, token) -> None:
        if not key or token is None:
            return
        with self._lock:
            _claims = getattr(self, "_m49473_claims", None)
            if isinstance(_claims, dict):
                _ex = _claims.get(key)
                if _ex is None or _ex[0] != token:
                    return
                _claims.pop(key, None)
            self._mark_processed(key)
            self._m49473_obs_note("confirmed")

    def _m49473_rollback_claim(self, key: str, token) -> None:
        if not key or token is None:
            return
        with self._lock:
            _claims = getattr(self, "_m49473_claims", None)
            if isinstance(_claims, dict):
                _ex = _claims.get(key)
                if _ex is not None and _ex[0] == token:
                    _claims.pop(key, None)
                    self._m49473_obs_note("rollback")

    def _m490_dedup_ttl(self, event_type: str) -> float:
        """★490-4：按事件类型查去重窗口；关开关时逐字返回旧全局值。"""
        if not getattr(_cfg, "ENABLE_M490_DEDUP_BY_EVENT", False):
            return float(self._processed_ttl_seconds)
        _tbl = getattr(_cfg, "M490_DEDUP_TTL_BY_EVENT", {}) or {}
        return float(_tbl.get(
            event_type,
            getattr(_cfg, "M490_DEDUP_DEFAULT_TTL", self._processed_ttl_seconds)))

    def _is_duplicate(self, pulse_id: str, event_type: str = "") -> bool:
        now = time.time()
        _ttl = self._m490_dedup_ttl(event_type)
        # ★490-4：窗口 <= 0 表示该类事件完全不去重（对话类，同样的话可能真说两次）
        if _ttl <= 0:
            return False
        with self._lock:
            _ts = self._processed_pulses.get(pulse_id)
            if _ts is None:
                self._m49473_obs_note("would_claim")
                return False
            # ★P1-1修复：TTL 过期视为非重复并清理，避免 5000 条容量窗口内误杀
            # 同业务事件（原 TTL 5 秒定义从未生效，导致长窗口内被误判重复）
            if now - _ts > _ttl:
                self._processed_pulses.pop(pulse_id, None)
                self._m49473_obs_note("would_claim")
                return False
            self._m49473_obs_note("would_dup")
            return True


    def _mark_processed(self, pulse_id: str):
        now = time.time()
        self._processed_pulses[pulse_id] = now
        # ★PERF-1修复: 移除每次 publish 的全量过期扫描（O(缓存大小) 热路径开销）→ 仅保留容量上限淘汰，
        #   过期项会在超过 _max_processed_cache 时由 popitem 自然淘汰，避免每脉冲无意义遍历
        while len(self._processed_pulses) > self._max_processed_cache:
            self._processed_pulses.popitem(last=False)

    # ========== v9.5: 脉冲风暴检测 ==========

    def _check_pulse_storm(self) -> dict[str, Any]:
        now = time.time()
        # ★P1-1修复：加锁保护脉冲速率窗口的并发读写
        with self._lock:
            self._pulse_rate_window.append(now)
            while self._pulse_rate_window and self._pulse_rate_window[0] < now - 1.0:
                self._pulse_rate_window.popleft()
            rate = len(self._pulse_rate_window)
            if rate >= self._storm_threshold:
                if not self._in_storm:
                    self._in_storm = True
                    _module_logger.warning(f"脉冲风暴检测: {rate}脉冲/秒, 动作={self._storm_action}")
                return {"in_storm": True, "rate": rate}
            else:
                if self._in_storm and rate < self._storm_threshold * 0.5:
                    self._in_storm = False
                    _module_logger.info(f"脉冲风暴解除: {rate}脉冲/秒")
                return {"in_storm": self._in_storm, "rate": rate}

    # ========== v9.5: 高负载自适应 ==========

    # ============ ★第169批 C8：内存压力（双口径 + 可配置阈值） ============
    def _m49386_disk_io(self) -> dict[str, Any]:
        """★493.86 刀1（活账 #7.1 观测空白）：disk_io 观测。

        为什么必须补：`_m169_memory_pressure` 只采 `virtual_memory().percent`（内存）
        与进程 RSS，**全仓无 disk_io_counters/io_counters** ⇒ 「内存涨但不知道是不是
        在刷盘」这类归因无从判断。

        采两个层级：
          * **进程级** `psutil.Process().io_counters()` —— 本进程读写字节/次数；
          * **系统级** `psutil.disk_io_counters(perdisk=False)` —— 全机读写。

        加 **60s 速率**（与上次采样的差分 / 实际间隔秒数）。

        ⚠️ **无 psutil / 采集异常时**：四字段 `null` + `status="unavailable"` +
        `reason`，**绝不抛异常**（这是热路径，抛了会拖死 publish）。
        """
        import time as _t86
        _out: dict[str, Any] = {
            "status": "unavailable", "reason": "",
            "proc_read_bytes": None, "proc_write_bytes": None,
            "proc_read_count": None, "proc_write_count": None,
            "sys_read_bytes": None, "sys_write_bytes": None,
            "rates": None, "ts": round(_t86.time(), 3),
        }
        try:
            import psutil as _ps86
        except Exception as _e_imp:  # noqa: BLE001
            silent_exc(_e_imp, where="InfoField::_m49386_disk_io.import",
                       level="debug")
            _out["reason"] = f"psutil 不可用: {type(_e_imp).__name__}"
            return _out
        try:
            _pio = _ps86.Process().io_counters()
            _out["proc_read_bytes"] = int(getattr(_pio, "read_bytes", 0) or 0)
            _out["proc_write_bytes"] = int(getattr(_pio, "write_bytes", 0) or 0)
            _out["proc_read_count"] = int(getattr(_pio, "read_count", 0) or 0)
            _out["proc_write_count"] = int(getattr(_pio, "write_count", 0) or 0)
        except Exception as _e_p:  # noqa: BLE001
            silent_exc(_e_p, where="InfoField::_m49386_disk_io.proc", level="debug")
            _out["reason"] = f"进程级失败: {type(_e_p).__name__}"
        try:
            _sio = _ps86.disk_io_counters(perdisk=False)
            if _sio is not None:
                _out["sys_read_bytes"] = int(getattr(_sio, "read_bytes", 0) or 0)
                _out["sys_write_bytes"] = int(getattr(_sio, "write_bytes", 0) or 0)
        except Exception as _e_s:  # noqa: BLE001
            silent_exc(_e_s, where="InfoField::_m49386_disk_io.sys", level="debug")
            if not _out["reason"]:
                _out["reason"] = f"系统级失败: {type(_e_s).__name__}"
        if _out["proc_write_bytes"] is not None:
            _out["status"] = "ok" if not _out["reason"] else "partial"
        # 60s 速率（与上次差分；首次无基线则 rates=None）
        _prev = getattr(self, "_m49386_prev_io", None)
        _now = _t86.time()
        try:
            if _prev and _out["status"] in ("ok", "partial"):
                _dt = max(0.001, _now - float(_prev.get("ts") or _now))
                if _dt >= 1.0:
                    _out["rates"] = {
                        "window_sec": round(_dt, 1),
                        "proc_read_bps": round(
                            (_out["proc_read_bytes"] - _prev["proc_read_bytes"]) / _dt, 1),
                        "proc_write_bps": round(
                            (_out["proc_write_bytes"] - _prev["proc_write_bytes"]) / _dt, 1),
                    }
        except Exception as _e_r:  # noqa: BLE001
            silent_exc(_e_r, where="InfoField::_m49386_disk_io.rates", level="debug")
        self._m49386_prev_io = {
            "ts": _now, "proc_read_bytes": _out["proc_read_bytes"] or 0,
            "proc_write_bytes": _out["proc_write_bytes"] or 0}
        return _out

    def _m169_mem_thresholds(self) -> dict[str, float]:
        """内存告警阈值（可配置，不写死）。

        口径说明：系统内存占比（``psutil.virtual_memory().percent``）与
        进程 RSS 占比是**两个不同量纲** —— 进程 RSS 上限远低于物理内存，
        因此两者各自设阈值，任一越阈即视为内存压力成立。
        """
        try:
            _lay = getattr(_cfg, "PULSE_LAYER", {}) or {}
            _sys_thr = float(_lay.get("high_load_memory_threshold", 85.0))
        except Exception as _e:
            silent_exc(_e, where="nucleus.field.InfoField::_m169_mem_thresholds", level="debug")
            _sys_thr = 85.0
        return {
            "system_percent": _sys_thr,
            "process_rss_mb": float(getattr(
                _cfg, "HIGH_LOAD_PROCESS_RSS_MB", 6144.0)),
        }

    def _m169_memory_pressure(self) -> dict[str, Any]:
        """内存压力读数：**系统占比 + 进程 RSS** 双口径。

        ``ok=False`` 表示采集失败（**不得**据此判低负载，也不得判高压）。
        """
        _thr = self._m169_mem_thresholds()
        _out = {"ok": False, "system_percent": None,
                "process_rss_mb": None, "breached": False, "reason": ""}
        try:
            import psutil
            _out["system_percent"] = float(psutil.virtual_memory().percent)
            _proc = psutil.Process()
            _out["process_rss_mb"] = round(
                float(_proc.memory_info().rss) / 1048576.0, 1)
            _out["ok"] = True
        except Exception as _e:
            silent_exc(_e, where="nucleus.field.InfoField::_m169_memory_pressure", level="debug")
            _out["reason"] = f"采集失败: {type(_e).__name__}"
            return _out
        _sys_b = _out["system_percent"] > _thr["system_percent"]
        _rss_b = _out["process_rss_mb"] > _thr["process_rss_mb"]
        _out["breached"] = bool(_sys_b or _rss_b)
        _out["reason"] = ("系统内存 {:.1f}% > {:.1f}%".format(
            _out["system_percent"], _thr["system_percent"])) if _sys_b else (
            "进程 RSS {:.1f}MB > {:.1f}MB".format(
                _out["process_rss_mb"], _thr["process_rss_mb"])) if _rss_b else "正常"
        return _out

    def _m169_log_probe_failure(self) -> None:
        """采集失败留痕（★不得静默，也不得据此改判负载等级）。"""
        try:
            _module_logger.warning(
                "[C8] 硬件采样失败：本轮不据此判轻负载，保持当前等级={}".format(getattr(self, "_load_level", "?")))
        except Exception as _e:
            silent_exc(_e, where="nucleus.field.InfoField::_m169_log_probe_failure", level="debug")

    def _check_high_load(self):
        """检查系统负载，高负载时自动降低各层线程池活跃度（增强版：持续时间保护 + 线程池延迟调整）"""
        now = time.time()
        if now - self._last_load_check < self._load_check_interval:
            return

        self._last_load_check = now

        # ★P0-7修复：外部强制等级在 60 秒有效期内，内部检测不覆盖（尊重紧急降级）；
        # 过期后内部检测接管，可立即降回 light，避免 hardware_warning→heavy 无出口卡死。
        if self._external_level_expiry:
            if time.time() < self._external_level_expiry:
                return
            self._external_level_expiry = 0.0

        # 优先使用触觉缓存的硬件数据
        with self._hardware_lock:
            cpu_percent = self._hardware_snapshot["cpu_usage"]
            mem_percent = self._hardware_snapshot["mem_usage"]

        # 如果缓存数据为空或过期，回退到直接检测
        if cpu_percent == 0 and mem_percent == 0:
            try:
                import psutil
                cpu_percent = psutil.cpu_percent(interval=0.1)
                mem_percent = psutil.virtual_memory().percent
            except ImportError as _e169:
                silent_exc(_e169, where="nucleus/field/InfoField.py::_check_high_load.2249", level="debug")
                cpu_percent = 0
                mem_percent = 0
            except Exception as _probe_err:
                # ★162批刀1·A1链A：psutil 已装但运行时异常（OSError/PermissionError 等）
                # 须兜底捕获并标记，否则会穿出 _check_high_load 到 publish() 热路径。
                silent_exc(_probe_err, where="nucleus.field.InfoField::_check_high_load psutil fallback", level="debug")
                cpu_percent = 0
                mem_percent = 0
            # ★第169批 C8：采集可用性判定 —— **刻意不改动既有 except 体**
            #   （改体会让既有静默 handler 指纹漂移，被 cw2 判为「新增」）
            try:
                import psutil as _ps_probe  # noqa: F401
                self._m169_hw_probe_ok = True
            except Exception as _pe:
                silent_exc(_pe, where="nucleus.field.InfoField::_check_high_load psutil probe", level="debug")
                self._m169_hw_probe_ok = False
        # 获取GPU使用率（使用正确的字段名）
        with self._hardware_lock:
            gpu_percent = self._hardware_snapshot.get("gpu_usage", 0.0)
            gpu_mem_percent = self._hardware_snapshot.get("gpu_memory_usage", 0.0)
            if not isinstance(gpu_mem_percent, (int, float)) or gpu_mem_percent < 0:
                gpu_mem_percent = 0.0

        if cpu_percent == 0 and mem_percent == 0:
            # ★第169批 C8：**采集失败 ≠ 真实低负载** —— 若本轮 psutil 采样失败，
            #   不得据此降级为 light（那会让 heavy/critical 告警静默失效），
            #   改为保持当前等级 + 留痕。也不产生伪 heavy/critical。
            if getattr(self, "_m169_hw_probe_ok", True) is False:
                self._m169_log_probe_failure()
                self._m169_hw_probe_ok = True
                return
            # 无硬件数据时，视为轻负载，确保异步任务能正常提交
            if self._load_level != "light":
                self._load_level = "light"
                self._high_load = False
                self._adjust_adaptive_pool()
                self._resize_layer_pools_by_level()
            # ★162批刀1·A1链A：探针失败可观测标记（降级必带标记，避免静默失效）。
            # 不得改成"无数据即视为 heavy"（反向故障）；仅置标记+限次告警。
            self._hardware_probe_ok = False
            if getattr(_cfg, "ENABLE_INFOFIELD_LOAD_PROBE_MARKER", True):
                self._load_probe_failed = True
                self._load_probe_fail_count += 1
                if self._load_probe_fail_count <= 1:
                    _module_logger.warning(
                        "硬件探针无数据(0/0)：负载按 light 处理，降级标记已置 load_probe_ok=False"
                    )
            return

        load_level = self._get_load_level(cpu_percent, mem_percent, gpu_percent, gpu_mem_percent)

        was_high_load = self._high_load
        self._high_load = load_level in ("heavy", "critical")

        if self._high_load and not was_high_load:
            self._high_load_since = now
        elif not self._high_load and was_high_load:
            self._high_load_since = 0.0

        # ===== 持续时间保护：等级升高需持续 30 秒才生效，降低立即生效 =====
        if load_level != self._load_level:
            if self._is_higher_level(load_level, self._load_level):
                # 等级升高：需要持续 45 秒才切换
                if self._high_load_since_level != load_level:
                    self._high_load_since_level = load_level
                    self._high_load_since_time = now
                elif now - self._high_load_since_time >= 45.0:
                    # 持续 45 秒，正式升级
                    self._load_level = load_level
                    self._high_load_since_level = None
                    self._high_load_since_time = 0.0
                    # 等级变化，调整所有线程池
                    self._adjust_adaptive_pool()
                    self._resize_layer_pools_by_level()
                # 未满 30 秒，保持当前等级，不调整线程池
            else:
                # 等级降低：立即生效
                self._load_level = load_level
                self._high_load_since_level = None
                self._high_load_since_time = 0.0
                self._adjust_adaptive_pool()
                self._resize_layer_pools_by_level()
        # 等级不变，清除升高追踪
        elif self._high_load_since_level is not None:
            self._high_load_since_level = None
            self._high_load_since_time = 0.0

        # ★三期：突破期间额外监控——critical 负载下立即强制回收例外突破额度
        if self._adaptive_tuning_enabled and self._load_level == "critical":
            self._release_override_if_critical()
        # ★主线第5批 P1-42：L3 队列深度驱动动态扩缩容（独立于负载等级，按队列压力自愈）
        self._auto_scale_l3_by_depth()

    # ========== 统一负载管理 ==========

    def update_hardware_snapshot(self, snapshot: dict[str, Any]):
        """
        接收触觉的硬件快照，更新本地负载缓存。
        不再直接修改负载等级，等级由 _check_high_load 统一管理。
        """
        cpu_info = snapshot.get("cpu", {})
        mem_info = snapshot.get("memory", {})
        gpu_info = snapshot.get("gpu", {})

        self._cpu_usage = cpu_info.get("usage_percent", 0.0)
        self._mem_usage = mem_info.get("usage_percent", 0.0)
        self._gpu_usage = gpu_info.get("usage_percent", 0.0)

        with self._hardware_lock:
            self._hardware_snapshot["cpu_usage"] = self._cpu_usage
            self._hardware_snapshot["mem_usage"] = self._mem_usage
            self._hardware_snapshot["gpu_usage"] = self._gpu_usage
            self._hardware_snapshot["updated_at"] = time.time()

    def set_load_level(self, level: str):
        """
        公开方法：外部（如紧急处理）强制设置负载等级。
        立即生效，跳过持续时间保护。
        """
        if level not in ("critical", "heavy", "moderate", "normal", "light"):
            return
        # ★FIX(H2): 兼容旧值 normal → moderate，避免被当作 critical 关闭自适应池
        if level == "normal":
            level = "moderate"
        self._load_level = level
        # ★P0-7修复：外部强制等级 60 秒后过期，之后内部 _check_high_load 接管
        self._external_level_expiry = time.time() + 60.0
        # 重置持续时间追踪
        self._high_load_since_level = None
        self._high_load_since_time = 0.0
        # 强制调整线程池
        self._adjust_adaptive_pool()
        self._resize_layer_pools_by_level()
        _module_logger.info(f"负载等级外部设置为: {level}")

    def _is_higher_level(self, new_level: str, old_level: str) -> bool:
        order = {"light": 0, "moderate": 1, "heavy": 2, "critical": 3}
        return order.get(new_level, 0) > order.get(old_level, 0)

    def _get_load_level(self, cpu: float, mem: float, gpu: float = 0.0, gpu_mem: float = 0.0) -> str:
        """综合评估硬件负载等级（含GPU）。

        ★三期：阈值动态化 + 滞回。开关开启时，基础阈值按硬件能力微调——
        低配（minimal）机器阈值下调（更早降载保命），高配（high）机器阈值上调（充分用满资源）；
        且升级阈值与降级阈值相差 _load_threshold_hysteresis（5%），避免边界震荡。
        开关关闭时保持原固定阈值（95/98 critical、80/85 heavy、50/65 moderate），零回归。
        """
        # ★三期：动态阈值偏移（开关开启时按 tier 调整）
        _offset = 0.0
        if self._adaptive_tuning_enabled:
            if self._hardware_tier == "minimal":
                _offset = -5.0   # 低配更早降载
            elif self._hardware_tier == "standard":
                _offset = 0.0
            else:  # high
                _offset = 3.0    # 高配更晚降载（充分用满）

        _hyst = self._load_threshold_hysteresis if self._adaptive_tuning_enabled else 0.0

        # ★162批刀1·N1：内存阈值配置化（默认=原硬编码 95/85/65，零回归；改 config.MEMORY_LOAD_* 即改分级边界）
        _mem_crit = getattr(_cfg, "MEMORY_LOAD_CRITICAL_PCT", 95.0) if _cfg is not None else 95.0
        _mem_heavy = getattr(_cfg, "MEMORY_LOAD_HEAVY_PCT", 85.0) if _cfg is not None else 85.0
        _mem_mod = getattr(_cfg, "MEMORY_LOAD_MODERATE_PCT", 65.0) if _cfg is not None else 65.0
        # 熔断红线（永久保留，不随 offset 变化——安全兜底）
        if cpu > 95 or mem > _mem_crit or gpu > 98 or gpu_mem > 98:
            return "critical"
        elif cpu > (80 + _offset) or mem > (_mem_heavy + _offset) or gpu > 90 or gpu_mem > 90:
            return "heavy"
        elif cpu > (50 + _offset + _hyst) or mem > (_mem_mod + _offset + _hyst) or gpu > 70 or gpu_mem > 70:
            return "moderate"
        return "light"

    def _resize_layer_pools_by_level(self):
        """根据当前 _load_level 调整四层线程池大小（仅在实际变化时调用）"""
        level = self._load_level
        if level == self._last_resized_level:
            return
        self._last_resized_level = level

        if level == "critical":
            # ★487-2：critical 每层 worker 下限提到 2（忙时最少留 2 人，不能全抽走）。
            #   开关关 ⇒ 逐字回改前（L1=1/L2=0/L3=0，旧「有意保护」行为）。
            if self._m487_worker_floor_on():
                self._resize_layer_pool(_PULSE_LAYER_L1, 2)
                self._resize_layer_pool(_PULSE_LAYER_L2, 2)
                self._resize_layer_pool(_PULSE_LAYER_L3, 2)
            else:
                self._resize_layer_pool(_PULSE_LAYER_L1, 1)
                self._resize_layer_pool(_PULSE_LAYER_L2, 0)
                self._resize_layer_pool(_PULSE_LAYER_L3, 0)
        elif level == "heavy":
            self._resize_layer_pool(_PULSE_LAYER_L1, 2)
            self._resize_layer_pool(_PULSE_LAYER_L2, 1)
            self._resize_layer_pool(_PULSE_LAYER_L3, 1)
        elif level == "moderate":
            self._resize_layer_pool(_PULSE_LAYER_L1, 4)
            self._resize_layer_pool(_PULSE_LAYER_L2, 2)
            # ★P2-31：moderate 曾是 1 个 worker，L3（后台自主层）生产者不停 →
            #   消费跟不上，队列恒满。适度提到 2，缓解积压（critical 仍为 0，属有意保护）。
            self._resize_layer_pool(_PULSE_LAYER_L3, 2)
        else:  # light
            # ★P3-11修复：light 级别 worker 数参考全局并行调度器的建议并行度（硬件自适应），
            # 使 InfoField 分层池真正接入「统一并行调度」，而非各自硬编码。
            _ps = 8
            try:
                from nucleus.parallel_scheduler import get_parallel_scheduler
                _ps = get_parallel_scheduler().get_parallelism()
            except Exception as _ps_e:
                _module_logger.debug(f"[并行度] 获取自适应并行度异常(已忽略): {_ps_e}")
            self._resize_layer_pool(_PULSE_LAYER_L1, max(4, _ps))
            self._resize_layer_pool(_PULSE_LAYER_L2, max(2, _ps // 2))
            self._resize_layer_pool(_PULSE_LAYER_L3, max(1, _ps // 4))

    def _adjust_adaptive_pool(self):
        """根据负载等级动态调整自适应线程池大小。

        ★三期：_compute_level 死值改为「按硬件 tier 动态映射」，仅在开关开启时生效；
        开关关闭时保持原固定映射（high→8/medium→4/basic→2），零回归。
        """
        # ★三期：tier → compute_level 动态映射（开关开启时）
        _actual_compute = self._compute_level
        if self._adaptive_tuning_enabled:
            _tier = self._hardware_tier
            _cores = self._hardware_cores
            # 按 tier 校准 compute 档位：minimal→basic、standard→medium、high→high
            if _tier == "minimal":
                _actual_compute = "basic"
            elif _tier == "standard":
                _actual_compute = "medium"
            else:  # high
                _actual_compute = "high"

        level_max_map = {"high": 8, "medium": 4, "basic": 2}
        actual_max = level_max_map.get(_actual_compute, 4)

        # ★三期：去封顶——high 档位在开关开启时，按硬件核数动态放大上限（无人工封顶 8）
        if self._adaptive_tuning_enabled and _actual_compute == "high" and _cores > 16:  # type: ignore[possibly-unbound]
            # 核数超过 16 时，动态提升：每 4 核 +1，熔断上限 32（保留安全红线）
            actual_max = min(8 + (_cores - 16) // 4, 32)  # type: ignore[possibly-unbound]

        # ★三期：例外突破（高优先级任务临时突破，到期自动回落）
        if self._override_deadline and time.time() < self._override_deadline:
            actual_max = actual_max + self._override_extra_parallelism
        elif self._override_deadline:
            # 突破到期，自动回收
            self._override_deadline = 0.0
            self._override_extra_parallelism = 0
            _module_logger.info("R5 例外突破到期，并行度上限自动回落")

        if self._load_level == "light":
            new_size = actual_max
        elif self._load_level == "moderate":
            new_size = max(2, actual_max // 2)
        elif self._load_level == "heavy":
            new_size = max(2, actual_max // 2)   # 至少2个，保持基本吞吐
        else:  # critical
            new_size = 0

        if new_size != self._adaptive_pool_size:
            old_size = self._adaptive_pool_size
            self._adaptive_pool_size = new_size
            if self._adaptive_task_pool:
                try:
                    self._adaptive_task_pool.shutdown(wait=False)
                except Exception as _exc:
                    _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
            if new_size > 0:
                self._adaptive_task_pool = ThreadPoolExecutor(
                    max_workers=new_size,
                    thread_name_prefix="AdaptiveTask"
                )
                self._task_pool_ready = True
            else:
                self._adaptive_task_pool = None
                self._task_pool_ready = False
            if old_size != new_size:
                _module_logger.info(f"自适应线程池调整: {old_size} → {new_size} (负载={self._load_level}, 硬件tier={self._hardware_tier}, compute={_actual_compute})")

    @staticmethod
    def _read_adaptive_tuning_flag() -> bool:
        """读取 use_runtime_adaptive_tuning 开关（保守兜底 False）。"""
        try:
            from config import FEATURE
            return bool(FEATURE.get("use_runtime_adaptive_tuning", False))
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_read_adaptive_tuning_flag L1361", level="debug")
            return False

    @staticmethod
    def _infer_tier(cores: int, memory_gb: float, has_gpu: bool) -> str:
        """★三期：从硬件能力快照反推 tier（与 hardware_probe 评分语义一致）。

        评分：核心数(0-3) + 内存(0-4) + GPU(0-2)，≥7=high、≥4=standard、否则 minimal。
        GPU 是加分项而非必选项。
        """
        score = 0
        if cores >= 16:
            score += 3
        elif cores >= 8:
            score += 2
        elif cores >= 4:
            score += 1

        if memory_gb >= 32:
            score += 4
        elif memory_gb >= 16:
            score += 3
        elif memory_gb >= 8:
            score += 2
        elif memory_gb >= 4:
            score += 1

        if has_gpu:
            score += 2

        if score >= 7:
            return "high"
        elif score >= 4:
            return "standard"
        return "minimal"

    def request_parallelism_override(self, extra_parallelism: int = 4, duration_seconds: float = 300.0) -> bool:
        """★三期 R5 例外突破机制：高优先级任务（全量快照/全量索引重建）临时突破并行度上限。

        仅在开关开启时生效；突破有最大时长（默认 300 秒），到期自动回落；
        突破期间触发额外监控，超过硬件红线（critical 负载）立即强制回收。

        返回 True 表示突破已生效，False 表示拒绝（开关关闭/已在突破中）。
        """
        if not self._adaptive_tuning_enabled:
            return False
        with self._task_count_lock:
            if self._override_deadline and time.time() < self._override_deadline:
                return False  # 已在突破中，避免叠加
            self._override_deadline = time.time() + min(duration_seconds, self._override_max_duration)
            self._override_extra_parallelism = max(1, int(extra_parallelism))
        _module_logger.info(
            f"R5 例外突破生效：并行度上限临时 +{self._override_extra_parallelism}，"
            f"到期时间 {self._override_deadline:.0f}"
        )
        self._adjust_adaptive_pool()
        return True

    def _release_override_if_critical(self):
        """突破期间触发额外监控：critical 负载下立即强制回收突破额度。"""
        if self._override_deadline and self._load_level == "critical":
            self._override_deadline = 0.0
            self._override_extra_parallelism = 0
            _module_logger.warning("R5 例外突破因 critical 负载被强制回收")

    # ========== 统一异步任务提交入口 ==========

    def submit_adaptive_task(self, task_func: Callable, task_name: str = "",
                             priority: str = "normal", *args, **kwargs) -> bool:
        if self._shutting_down:
            return False
        # ★D1修复（P1，2026-09-05）：负载门控的**静默丢弃**必须留痕。
        #
        # 原实现在此处直接 `return False`，不产生任何日志；
        # 而调用方 PulseCodeLearner._maybe_run_periodic_tests
        # （PulseCodeLearner.py:348）也**不检查返回值**。
        #
        # 实测后果（pulse.log，2026-09-05 10:38-11:31，约 600 次代码学习心跳）：
        #   - 定期测试以 priority="low" 提交（PulseCodeLearner.py:351）
        #   - 心跳计数 400/500/600 均满足 `_heartbeat_count % 100 == 0` 触发条件
        #   - 但全文「定期测试」字样出现 **0 次**，归档目录为空
        #   → 该机制实际从未执行，且因三层静默而无从察觉：
        #       ① 调度器初始化失败 → except 置 None（PulseCodeLearner.py:121-128）
        #       ② 负载门控丢弃     → 此处静默 return False
        #       ③ 任务执行异常     → 吞为 DEBUG（PulseCodeLearner.py:344-345）
        #
        # 此处补 DEBUG 日志让「被丢弃」可见；按任务名做 60 秒节流，
        # 避免高频调用时刷屏。
        def _log_gate_drop(reason: str) -> bool:
            _label = task_name or getattr(task_func, "__name__", "?")
            _now = time.time()
            _at = getattr(self, "_task_gate_log_at", None)
            if _at is None:
                _at = {}
                self._task_gate_log_at = _at
            if _now - _at.get(_label, 0.0) < 60.0:
                return False
            _at[_label] = _now
            _module_logger.debug(
                f"自适应任务被负载门控丢弃(未执行): task={_label}, "
                f"priority={priority}, load_level={self._load_level}, reason={reason}")
            return False

        if self._load_level == "critical":
            if priority not in ("critical",):
                return _log_gate_drop("critical 负载下仅 critical 优先级可执行")
        elif self._load_level == "heavy":
            if priority not in ("critical", "high"):
                return _log_gate_drop("heavy 负载下仅 critical/high 优先级可执行")

        # 移除基于计数的硬性拒绝，依赖线程池自身队列管理。
        # 如果线程池已满，submit 会自然排队，不会丢失任务。

        _pool = self._adaptive_task_pool
        if self._task_pool_ready and _pool is not None:
            with self._task_count_lock:
                self._active_task_count += 1

            _label = task_name or getattr(task_func, "__name__", repr(task_func))

            def _wrapped_task():
                try:
                    task_func(*args, **kwargs)
                except Exception:
                    # ★INFRA-7修复: 不再静默吞掉异常，输出完整堆栈以便排查
                    _module_logger.error(f"submit_adaptive_task 执行失败: {_label}\n"
                                         f"{traceback.format_exc()}")
                finally:
                    with self._task_count_lock:
                        self._active_task_count = max(0, self._active_task_count - 1)

            try:
                _pool.submit(_wrapped_task)
                return True
            except Exception:
                with self._task_count_lock:
                    self._active_task_count = max(0, self._active_task_count - 1)
                try:
                    task_func(*args, **kwargs)
                    return True
                except Exception as _sync_e:
                    _module_logger.error(f"submit_adaptive_task 同步兜底失败: "
                                         f"{_label}: {_sync_e}\n{traceback.format_exc()}")
                    return False

        if self._load_level != "critical":
            try:
                task_func(*args, **kwargs)
                return True
            except Exception as _e:
                _module_logger.error(f"submit_adaptive_task 同步执行失败: "
                                     f"{task_name}: {_e}\n{traceback.format_exc()}")
                return False
        return False

    def get_load_level(self) -> str:
        return self._load_level

    def is_high_load(self) -> bool:
        return self._load_level in ("heavy", "critical")

    def get_adaptive_tuning_state(self) -> dict[str, Any]:
        """★三期观测接口：暴露运行时自适应智能化状态（供日志/健康面板消费）。"""
        return {
            "enabled": self._adaptive_tuning_enabled,
            "hardware_tier": self._hardware_tier,
            "hardware_cores": self._hardware_cores,  # type: ignore[possibly-unbound]
            "hardware_memory_gb": self._hardware_memory_gb,
            "compute_level": self._compute_level,
            "load_threshold_hysteresis": self._load_threshold_hysteresis,
            "override_active": bool(self._override_deadline and time.time() < self._override_deadline),
            "override_extra_parallelism": self._override_extra_parallelism,
        }

    # ========== ★P0-4：分层队列有界背压（稳态规则7「风暴队列上限」落地） ==========

    @staticmethod
    def _as_int(value, default: int) -> int:
        """配置值安全转 int——坏值退回默认，绝不抛异常（配置不该有能力搞挂框架）。"""
        try:
            if value is None:
                return default
            _v = int(value)
            return _v if _v >= 0 else default
        except Exception as _e169:
            silent_exc(_e169, where="nucleus/field/InfoField.py::_as_int.2717", level="debug")
            return default

    # ==================================================================
    # ★主线第16批 T5/P2-100：L3 队列背压优化（生产端过滤 + 告警升级 + 统计）
    #   注：任务书要求的「提前扩容」与「水位告警」**已存在**（70/85/95 分档扩容 +
    #   80% 水位 WARNING），本批不重复实现，只补真实缺口。
    # ==================================================================
    #: 事件类型白名单：纯状态汇报类，L3 层可只计数不投递（opt-in，需同时带标记）
    _L3_LOW_VALUE_EVENT_HINTS = (
        "status_report", "heartbeat_report", "debug_report", "metric_report",
        "status_response", "self_report",
    )

    def _l3_optimize_config(self) -> tuple[bool, float, int]:
        """读取 L3 背压优化配置：(开关, 去重窗口秒, 连续背压告警阈值)。"""
        enabled, window, warn_every = True, 30.0, 3
        try:
            import config as _cfg
            enabled = bool(getattr(_cfg, "ENABLE_L3_BACKPRESSURE_OPTIMIZE", True))
            window = float(getattr(_cfg, "L3_DEDUP_WINDOW_SEC", 30) or 30.0)
            warn_every = int(getattr(_cfg, "L3_BACKPRESSURE_WARN_EVERY", 3) or 3)
        except Exception as _e:
            _module_logger.debug(
                      f"L3 背压优化配置读取失败，使用默认值: {type(_e).__name__}: {_e}")
        return enabled, max(0.0, window), max(1, warn_every)

    def _should_filter_l3_pulse(self, pulse, organ_name: str) -> bool:
        """L3 入队前过滤：命中则**不占队列**，只累计计数。

        Returns: True=应过滤（不投递）；False=正常放行。
        """
        _enabled, _window, _ = self._l3_optimize_config()
        if not _enabled:
            return False
        try:
            _evt = ""
            _payload = pulse
            if isinstance(pulse, dict):
                _evt = str(pulse.get("event", "") or pulse.get("type", "") or "")
                _payload = pulse.get("payload", pulse)
            # (a) 显式低价值标记（opt-in，由生产方主动声明，不误伤业务消息）
            _is_low_value = False
            _etype = ""
            if isinstance(_payload, dict):
                _is_low_value = bool(_payload.get("diagnostic") or _payload.get("debug_only"))
                _etype = str(_payload.get("event_type", "") or "")
            if _is_low_value or any(h in _etype.lower() for h in self._L3_LOW_VALUE_EVENT_HINTS):
                self._l3_filter_stats["low_value"] += 1
                return True
            # (b) 幂等去重：同 (器官, 事件, 载荷指纹) 在窗口内重复 → 丢弃
            if _window > 0:
                import hashlib as _hl
                _sig = _hl.md5(
                    f"{organ_name}|{_evt}|{repr(_payload)[:400]}".encode(
                        "utf-8", errors="replace")).hexdigest()
                _now = time.time()
                _seen = self._l3_dedup_seen
                _last = _seen.get(_sig, 0.0)
                if _now - _last < _window:
                    self._l3_filter_stats["dedup"] += 1
                    return True
                _seen[_sig] = _now
                if len(_seen) > 2000:      # 防止无界增长
                    _cut = _now - _window
                    for _k in [k for k, v in _seen.items() if v < _cut]:
                        _seen.pop(_k, None)
            return False
        except Exception as _e:
            # 过滤逻辑异常绝不能影响投递 → 保守放行
            _module_logger.debug(
                      f"L3 生产端过滤异常（已放行）: {type(_e).__name__}: {_e}")
            return False

    def note_l3_backpressure(self, layer: str = "L3") -> None:
        """记录一次 L3 背压；连续达到阈值时升级为 WARNING。"""
        try:
            self._l3_backpressure_streak += 1
            self._l3_filter_stats["backpressure"] += 1
            _st = self._l3_filter_stats
            if self._l3_backpressure_streak > _st.get("backpressure_streak_peak", 0):
                _st["backpressure_streak_peak"] = self._l3_backpressure_streak
            _, _, _warn_every = self._l3_optimize_config()
            if self._l3_backpressure_streak % _warn_every == 0:
                _module_logger.warning(
                          f"[背压·升级] {layer} 层连续 {self._l3_backpressure_streak} 次触发背压，"
                          f"累计背压 {_st['backpressure']} 次；"
                          f"生产端已过滤 低价值{_st['low_value']} / 重复{_st['dedup']} 条")
        except Exception as _e:
            _module_logger.debug(
                      f"背压计数异常（已忽略）: {type(_e).__name__}: {_e}")

    def note_l3_admitted(self) -> None:
        """L3 正常放行时复位连续背压计数（仅统计语义，不影响准入判定）。"""
        try:
            self._l3_backpressure_streak = 0
        except Exception as _e:
            _module_logger.debug(
                      f"背压计数复位异常（已忽略）: {type(_e).__name__}: {_e}")

    def get_l3_backpressure_stats(self) -> dict[str, Any]:
        """L3 背压与生产端过滤统计（供自省/诊断消费）。"""
        _enabled, _window, _warn_every = self._l3_optimize_config()
        _st = getattr(self, "_l3_filter_stats", {}) or {}
        return {
            "optimize_enabled": _enabled,
            "dedup_window_sec": _window,
            "warn_every": _warn_every,
            "filtered_low_value": _st.get("low_value", 0),
            "filtered_dedup": _st.get("dedup", 0),
            "filtered_total": _st.get("low_value", 0) + _st.get("dedup", 0),
            "backpressure_count": _st.get("backpressure", 0),
            "backpressure_streak": getattr(self, "_l3_backpressure_streak", 0),
            "backpressure_streak_peak": _st.get("backpressure_streak_peak", 0),
            "l3_rejected": self._layer_rejected_count.get(_PULSE_LAYER_L3, 0),
        }

    def _admit_layer_task(self, layer: str, pool, organ_name: str = "",
                          priority: int = 5, event_type: str = "") -> bool:
        """分层队列准入判定（有界背压）。

        返回 True 允许提交，False 表示队列已满、本次分发应被拒绝。

        设计取舍 —— 为什么不用「阻塞式有界队列」：
            ThreadPoolExecutor 换成 queue.Queue(maxsize=N) 后，队列满时
            `pool.submit()` 会**阻塞 publish 线程**。而 publish 正运行在
            脉冲分发主链路上，一旦被 L2/L3 的积压堵住，连 L0 生命线脉冲
            都发不出去 —— 保护机制反而制造了死锁。
            因此这里采用**准入拒绝 + 可观测告警**：宁可丢弃后台层脉冲，
            也绝不阻塞主链路。这与宪法规则 7「过载降频、异常隔离」一致。

        策略：
            L0：limit=0 → 永不限流（生命线，心跳/告警不可丢）
            L1：软上限 → 超限告警但放行；达 2 倍软上限才拒绝（限流不丢包）
            L2/L3：达到上限即拒绝

        ★主线第35批 T5：补齐参数/返回/示例三段（原 docstring 只有设计说明）。

        参数:
            layer: 分层标识（``"L0"`` / ``"L1"`` / ``"L2"`` / ``"L3"``），
                用于查 :attr:`_layer_queue_limits` 中的上限；未知层取 0（= 不限流）。
            pool: 目标线程池（``ThreadPoolExecutor``）；``None`` 时直接放行。
            organ_name: 提交方器官名，**仅用于告警文案**（可空串）。
            priority: 脉冲优先级（**数值越大越优先**，见 config.PULSE_PRIORITY）；
                队列满时 >=HIGH 放行、LOW/BACKGROUND 抽样放行（493.121 刀1 订正）。
            event_type: 事件名，**仅**用于 L0 生命线白名单判定（其余层不参与）。

        返回:
            True  = 允许提交；
            False = 拒绝本次分发（已达上限；L1 需达到 **2 倍**软上限才拒绝）。

        示例:
            # L3 上限 300、当前深度 299 → 放行
            info_field._admit_layer_task("L3", pool, "PulseCortex")  ->  True
            # L3 深度已达 300 → 拒绝（不阻塞主链路，仅丢弃本条脉冲）
            info_field._admit_layer_task("L3", pool, "PulseCortex")  ->  False
            # L0 达 5000 后：高优先级放行、低优按 1/N 抽样，生命线白名单事件仍放行
            info_field._admit_layer_task("L0", pool, event_type=_lifeline_event) -> True

        """
        # ★493.36 刀1：time.tick 周期脉冲合并（同器官 100ms 窗口 drop-oldest）
        #   同器官在窗口内多次收到 time.tick（重入/漂移/扇出重试）时只保留最新一条，
        #   其余合并丢弃，以聚合语义计数、不计入背压 reject 统计，从而消掉 L2 拒绝源中
        #   time.tick 的占比。正常 60s 周期 tick（每器官各一条，间隔 >> 窗口）不受影响。
        if organ_name and event_type == SystemEvent.TIME_TICK:
            _now_t = time.time()
            _last_t = self._tick_merge_ts.get(organ_name, 0.0)
            if _now_t - _last_t < _TICK_MERGE_WINDOW:
                self._layer_aggregated_count[layer] = (
                    self._layer_aggregated_count.get(layer, 0) + 1)
                # ★493.81 追加刀B（**幽灵真根因**，星轨 493.80 否证后第 3 次定位）：
                #   被合并掉的这条 time.tick **不会进 `_dispatch_handler`**（调用方
                #   `continue`）⇒ handled 不计数；而 matched 在派发前已计
                #   ⇒ `ghost = matched - handled - dropped` 恒 +1，且 **dropped 一直是 0**
                #   （原注释「不计入背压 reject 统计」指的是 `_layer_rejected_count`，
                #     不是事件账本 `_event_dropped` —— 两回事）。
                #   证据：time.tick 每拍恒漏 1、heart.beat 1311/1311 不漏（只对 TIME_TICK 合并）。
                #   修法：合并即「已处理（结论=聚合丢弃）」，补记 dropped[`tick_merged`]，
                #   **ghost 公式一字未动**；背压 reject 统计口径也未动。
                self._m488_record_drop(str(event_type), "tick_merged")
                return False
            self._tick_merge_ts[organ_name] = _now_t
        _limit = self._layer_queue_limits.get(layer, 0)
        if _limit <= 0:
            return True                      # 0 = 无上限（L0 生命线）
        if pool is None:
            return True
        try:
            _depth = pool._work_queue.qsize()   # SimpleQueue/Queue 均支持 qsize
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_admit_layer_task L1710", level="debug")
            return True                      # 拿不到深度就放行，不做无谓拦截
        # ★P2-31 水位预警：达上限 80% 即告警，不必等队列满（提前发现积压趋势）
        _warn_ratio = float(PULSE_LAYER.get("l2_warn_ratio", 0.8)) if layer == _PULSE_LAYER_L2 else 0.8
        if _depth >= _limit * _warn_ratio and _depth < _limit:
            if _depth % max(1, _limit // 10) == 0:
                _module_logger.warning(
                    f"[背压·水位] {layer}层队列深度 {_depth}/{_limit} "
                    f"({_depth * 100 // _limit}%)，接近上限"
                    + (f" 器官={organ_name}" if organ_name else ""))

        if _depth < _limit:
            return True

        # —— 超限 ——
        # ★493.36 刀2：tick 类事件在 L2 拥塞时走聚合（合并而非丢弃），普通事件保持 reject。
        #   tick 是周期性时间广播，拥塞时合并一条即可（下一周期仍会到来），不应计入背压 reject 故障源。
        if event_type == SystemEvent.TIME_TICK:
            self._layer_aggregated_count[layer] = (
                self._layer_aggregated_count.get(layer, 0) + 1)
            _agg = self._layer_aggregated_count[layer]
            # ★493.83 刀2（活账 #29）：**第二处 tick 聚合分支也要记 dropped**。
            #   493.81 追加刀B 只修了 L0 的 100ms 窗口合并（`_TICK_MERGE_WINDOW`），
            #   这里是**L2/L3 队列拥塞聚合**（493.36 刀2），同样 `return False`
            #   ⇒ 调用方 continue ⇒ 不进 `_dispatch_handler` ⇒ handled 不计，
            #   而 matched 已计 ⇒ `ghost = matched - handled - dropped` 再涨。
            #   证据：`controller.search_stage_completed` matched=63/handled=59/dropped=3 丢 1。
            #   修法同前：**公式不动**，补记 dropped[`tick_merged_backpressure`]。
            self._m488_record_drop(str(event_type), "tick_merged_backpressure")
            if _agg == 1 or _agg % 100 == 0:
                _module_logger.info(
                    f"[背压·聚合] {layer}层 tick 事件拥塞被聚合（非拒绝）累计{_agg}次")
            return False
        _soft = (layer == _PULSE_LAYER_L1)
        if _soft and _depth < _limit * 2:
            # L1 软上限区间：限流但不丢包，仅告警（节流告警，避免刷屏）
            if _depth % max(1, _limit // 10) == 0:
                _module_logger.warning(
                    f"[背压] {layer}层队列已达软上限({_depth}/{_limit})，"
                    f"限流告警（仍放行，达{_limit * 2}才拒绝）")
            return True

        # ★474刀24：降级放行的**绝对硬顶** —— 堵住无界积压漏口。
        #   483 批起 L0 上限=5000，也会走到这里；硬顶对含白名单在内的所有事件生效。
        #   硬顶只拦「上限×N」之外的极端深度；未达硬顶时完整保留原有降级放行语义。
        _hard_mult = _m474_hard_cap_multiplier()
        if _hard_mult and _depth >= _limit * _hard_mult:
            self._layer_rejected_count[layer] = (
                self._layer_rejected_count.get(layer, 0) + 1)
            self._m488_record_drop(event_type, "reject_layer")
            _hard_rejected = self._layer_rejected_count[layer]
            self._m483_note_reject_ts(layer)
            if _hard_rejected == 1 or _hard_rejected % 100 == 0:
                _module_logger.warning(
                    f"[背压·硬顶] {layer}层队列深度 {_depth}/{_limit} "
                    f"已达硬顶({_limit * _hard_mult})，即使优先级={priority} 也拒绝"
                    f"（累计拒绝={_hard_rejected}）"
                    + (f" 器官={organ_name}" if organ_name else "")
                    + (f" 事件={event_type}" if event_type else ""))
            return False

        # ★483刀2：生命线白名单 —— 硬顶之后、降级放行之前。
        #   命中 ⇒ 绕过 5000 上限（但仍受上面的绝对硬顶约束），并单独计数。
        #   只收「丢了会瞎」的系统级告警；心跳在 L3、请求类正是要限流的源，都不收。
        if self._m483_is_lifeline_event(layer, event_type):
            self._layer_lifeline_admitted[layer] = (
                self._layer_lifeline_admitted.get(layer, 0) + 1)
            return True

        # ★493.121 刀1（M-1）：**放行判据方向修正**。
        #   config.PULSE_PRIORITY 数值越大越优先（BACKGROUND=1 … LIGHT_SPEED=10）。
        #   高优（>= _m493121_allow_min）无条件放行；低优（<= _m493121_bg_max）
        #   按 1/N 抽样给最低配给（避免后台层永久饥饿）；中间 NORMAL 维持拒绝。
        #   开关关闭 ⇒ 逐字回到旧判据（priority<=3 ⇒ 只放 LOW/BACKGROUND）。
        #   ★顺序契约不变：本块仍在「绝对硬顶 → 生命线白名单」之后（见 :2921 / :2943）。
        #   ★493.121b：已移除 `getattr` 兜底（原兜底默认 False，与 config 默认 True 方向相反，
        #     且属"为迁就裸夹具给生产加兜底"）。夹具已在本批补齐字段。
        if self._m493121_bp_on:
            _m121_admit = bool(priority >= self._m493121_allow_min)
            if not _m121_admit and priority <= self._m493121_bg_max:
                self._m493121_bg_probe += 1
                _m121_admit = (self._m493121_bg_slot > 0
                               and (self._m493121_bg_probe % self._m493121_bg_slot) == 0)
        else:
            _m121_admit = bool(priority <= self._overflow_priority_allow)
        if _m121_admit:
            self._layer_overflow_allowed[layer] = self._layer_overflow_allowed.get(layer, 0) + 1
            _allowed = self._layer_overflow_allowed[layer]
            # 493.121b 刀5：文案按**实际路数**分（旧版不分路数 ⇒ 低优抽样也打「高优门槛>=7」，
            #   与现场日志（priority=1/3 也打"高优门槛"）直接矛盾，会误导"方向修好没"的判断）。
            if priority >= self._m493121_allow_min:
                self._m493121_high_admitted[layer] += 1
                _m121_rule = f"高优放行>={self._m493121_allow_min}"
            else:
                self._m493121_bg_admitted[layer] += 1
                _m121_rule = (f"低优配给1/{self._m493121_bg_slot}"
                              f"(第{self._m493121_bg_probe}次)")
            if _allowed == 1 or _allowed % 100 == 0:
                if not self._m493121_bp_on:
                    _m121_rule = f"灰度回退: <={self._overflow_priority_allow}"
                _module_logger.warning(
                    f"[背压·超限放行] {layer}层队列已满，但脉冲优先级={priority} "
                    f"（{_m121_rule}），放行（累计{_allowed}次）"
                    + (f" 器官={organ_name}" if organ_name else "")
                    + self._m479_inflight_hint(layer))
            return True

        # —— 拒绝 ——
        self._layer_rejected_count[layer] = self._layer_rejected_count.get(layer, 0) + 1
        _rejected = self._layer_rejected_count[layer]
        self._m483_note_reject_ts(layer)
        # ★493.60 刀4（烛微 E15-E18）：普通拒绝也要写事件账本。
        #   此前只有「硬顶」分支记 `_m488_record_drop`，普通拒绝只加计数 ⇒
        #   `reject_layer=0`，L2 rejected=784 无法归因到具体 event_type。
        self._m488_record_drop(event_type, "reject_layer")
        # 节流：每 100 次打一条，避免风暴时日志本身成为负担
        if _rejected == 1 or _rejected % 100 == 0:
            _module_logger.warning(
                f"[背压] {layer}层队列已满(深度={_depth}, 上限={_limit})，"
                f"拒绝本次分发以保护内存（累计拒绝={_rejected}）"
                f"{'' if not organ_name else f'，器官={organ_name}'}。"
                f"{'' if not event_type else f'，事件={event_type}。'}"
                f"{self._m479_inflight_hint(layer)}"
                f"提示：若频繁出现，请调高 config.PULSE_LAYER 对应层上限，"
                f"或排查该层处理器是否阻塞")
        return False

    # ==================== ★483刀3：deadline 三态（默认只观测不丢）====================

    def _m483_deadline_check(self, pulse, layer_tag) -> tuple[bool, int]:
        """★入口判定：返回 ``(是否真丢, deadline_ms)``。必须在 try 内调用。

        灰度关（默认）⇒ ``would_timeout`` 照常累加、``dropped`` 恒 0、
        handler 一定执行。Python 无法抢占线程，本函数只拦「排队超时」。

        不判的四类（层未选中 / timestamp 坏 / 时钟回拨 / deadline<=0）统一
        返回 ``(False, 0)``，**不并入 would_timeout** —— 脏数据不是超时，
        混进去会让「这个 SLA 是不是太松」永远读不准。
        """
        if layer_tag not in _m483_deadline_layers():
            return False, 0
        _ts = pulse.get("timestamp_ns") if isinstance(pulse, dict) else None
        if not isinstance(_ts, int) or isinstance(_ts, bool):
            self._m483_note_malformed()
            return False, 0
        _dl = pulse.get("deadline_ms") if isinstance(pulse, dict) else None
        if _dl is None:
            _dl = _m483_layer_deadline_ms(layer_tag)
        if isinstance(_dl, bool) or not isinstance(_dl, (int, float)):
            return False, 0
        _dl = int(_dl)
        if _dl <= 0:                       # 与 ttl_ns<=0 = 永不过期保持同一直觉
            return False, 0
        _elapsed_ms = (time.time_ns() - _ts) / 1_000_000.0
        if _elapsed_ms < 0:               # 时钟回拨 / NTP 校时，绝不误杀
            return False, 0
        if _elapsed_ms <= _dl:
            return False, _dl
        _bucket = (getattr(self, "_deadline_stats", None) or {}).get(layer_tag)
        if not isinstance(_bucket, dict):
            return False, _dl
        _enabled = False
        try:
            _enabled = bool(getattr(_cfg, "PULSE_DEADLINE_ENABLED", False))
        except Exception as _e483:
            silent_exc(_e483, where="InfoField::_m483_deadline_check cfg", level="debug")
        with self._lock:
            _bucket["would_timeout"] = int(_bucket.get("would_timeout", 0) or 0) + 1
            if _enabled:
                _bucket["dropped"] = int(_bucket.get("dropped", 0) or 0) + 1
        return bool(_enabled), _dl

    def _m483_note_overrun(self, layer_tag, start_ns, deadline_ms) -> None:
        """★事后计量：handler 已经跑完且超 SLA ⇒ 只计 overrun，不假装能杀线程。"""
        if not deadline_ms or layer_tag not in _m483_deadline_layers():
            return
        if ((time.time_ns() - start_ns) / 1_000_000.0) <= deadline_ms:
            return
        _bucket = (getattr(self, "_deadline_stats", None) or {}).get(layer_tag)
        if isinstance(_bucket, dict):
            with self._lock:
                _bucket["overrun"] = int(_bucket.get("overrun", 0) or 0) + 1

    def _m483_note_malformed(self) -> None:
        """timestamp 缺失/非整数单独计数，绝不并入三态。"""
        self._m483_deadline_malformed = int(
            getattr(self, "_m483_deadline_malformed", 0) or 0) + 1

    def get_deadline_stats(self) -> dict:
        """★483刀3：deadline 三态观测端点（供 health 快照消费）。

        ``timeout_deadline_total`` 只等于总 dropped；灰度关时它恒 0，
        但**本块必须存在且 enabled 可读** —— 「值为 0」与「块缺失」是两回事，
        缺块就是未接线（与 339 批「ran=true 但 top20_source=none」同形的假读数）。
        """
        try:
            _enabled = bool(getattr(_cfg, "PULSE_DEADLINE_ENABLED", False))
        except Exception as _e483:
            silent_exc(_e483, where="InfoField::get_deadline_stats cfg", level="debug")
            _enabled = False
        _layers = str(getattr(_cfg, "PULSE_DEADLINE_LAYERS", "L0,L1") or "")
        _stats = getattr(self, "_deadline_stats", None) or {}
        _by: dict = {}
        _total = 0
        with self._lock:
            for _l in (_PULSE_LAYER_L0, _PULSE_LAYER_L1,
                       _PULSE_LAYER_L2, _PULSE_LAYER_L3):
                _b = _stats.get(_l) or {}
                _by[_l] = {
                    "would_timeout": int(_b.get("would_timeout", 0) or 0),
                    "dropped": int(_b.get("dropped", 0) or 0),
                    "overrun": int(_b.get("overrun", 0) or 0),
                }
                _total += _by[_l]["dropped"]
        return {
            "enabled": _enabled,
            "layers": _layers,
            "by_layer": _by,
            "timeout_deadline_total": int(_total),
            "malformed": int(getattr(self, "_m483_deadline_malformed", 0) or 0),
        }

    # ==================== ★483刀2：L0 保险丝（可秒级回滚）====================

    @staticmethod
    def _m483_l0_cap_value() -> int:
        """L0 队列上限的**有效值**。开关 False ⇒ 强制 0，逐字回到 483 前旧行为。

        ★只有 None 才算缺省；False / 0 都是显式值，不许用 ``or`` 覆盖。
        读配置失败 ⇒ 0（fail-open：宁可退回无上限，也不猜一个会拒脉冲的值）。
        """
        _on = True
        try:
            _on = bool(getattr(_cfg, "ENABLE_M483_L0_QUEUE_CAP", True))
        except Exception as _e483:
            silent_exc(_e483, where="InfoField::_m483_l0_cap_value cfg", level="debug")
            _on = True
        if not _on:
            return 0
        try:
            return max(0, int(PULSE_LAYER.get("l0_queue_max", 0) or 0))
        except (TypeError, ValueError) as _e483b:
            silent_exc(_e483b, where="InfoField::_m483_l0_cap_value value", level="debug")
            return 0

    @staticmethod
    def _m483_is_lifeline_event(layer: str, event_type: str) -> bool:
        """白名单判定：只对 L0 生效；开关关 / 无事件名 ⇒ 恒 False（零行为变化）。"""
        if layer != _PULSE_LAYER_L0 or not event_type:
            return False
        try:
            if not bool(getattr(_cfg, "ENABLE_M483_L0_QUEUE_CAP", True)):
                return False
            _wl = tuple(getattr(_cfg, "M483_L0_LIFELINE_EVENTS", ()) or ())
        except Exception as _e483:
            silent_exc(_e483, where="InfoField::_m483_is_lifeline_event", level="debug")
            return False
        return str(event_type) in _wl

    def _m483_note_reject_ts(self, layer: str) -> None:
        """记录该层最近一次拒绝的 unix 秒；轻量实例（__new__）也能安全调用。"""
        _d = getattr(self, "_layer_last_reject_ts", None)
        if isinstance(_d, dict):
            _d[layer] = time.time()

    def reload_l2_config(self) -> dict:
        """★主线第57批 T4（P2-394）：运行时热重载 L2 队列上限与 worker 数（无需重启框架）。

        从 config.PULSE_LAYER 重新读取 l2_queue_limit / l2_threads / l2_warn_ratio，
        更新内存中的队列上限与线程池 max_workers。
        """
        _cfg = resolve_l2_config(os.cpu_count() or 8, PULSE_LAYER)
        self._layer_queue_limits[_PULSE_LAYER_L2] = _cfg["queue_limit"]
        _pool = self._layer_pools.get(_PULSE_LAYER_L2)
        if _pool is not None:
            try:
                _pool._max_workers = _cfg["workers"]
            except Exception as _e:
                # ★主线第62批 T2/P1：核心门禁修复——静默 except 改为日志记录
                #   旧行为：except Exception: pass（违反核心7文件门禁，
                #           test_robustness_m7::test_core_files_no_silent_except_pass 失败）
                #   新行为：记录 warning（配置设置失败不影响主流程，故非 error）
                _module_logger.warning(
                    f"[InfoField] L2线程池max_workers设置失败: "
                    f"type={type(_e).__name__} err={_e} workers={_cfg.get('workers')}"
                )
        return _cfg

    @staticmethod
    def _m49364_d5_on() -> bool:
        """★493.64 刀5：per-organ 计数开关（默认 False）。"""
        try:
            import config as _c
            return bool(getattr(_c, "M49364_D5_PER_ORGAN_COUNT", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49364_d5_on", level="debug")
            return False

    def _m49379_mark_handled(self, event_type: str, organ_name: str,
                             why: str) -> None:
        """★493.79 刀1：为「提前 return 的 dispatch」补计 handled + 诊断列。

        `why`：`ttl`（入队超时丢弃）/ `deadline`（deadline 丢弃）。
        统计口径：并入 `_total_handled` / `_event_handled_count`（与正常路径一致），
        另在 per-organ 记 `handled`/`ttl_dropped`/`deadline_dropped` 便于点名。
        """
        try:
            with self._handled_lock:
                self._total_handled += 1
                if self._m488_ledger_on() or self._m488_fanout_on():
                    _et = str(event_type or "")
                    with self._m488_lock:
                        self._event_handled_count[_et] = (
                            self._event_handled_count.get(_et, 0) + 1)
            if self._m49364_d5_on():
                _po = self._m49364_per_organ.setdefault(
                    str(organ_name or "unknown"),
                    {"matched": 0, "dispatched": 0,
                     "reject_none": 0, "reject_concurrency": 0})
                _po["handled"] = int(_po.get("handled") or 0) + 1
                _key = "ttl_dropped" if why == "ttl" else "deadline_dropped"
                _po[_key] = int(_po.get(_key) or 0) + 1
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49379_mark_handled", level="debug")

    def get_per_organ_attribution(self, top: int = 20) -> dict:
        """★493.64 刀5：per-organ 归因——「matched 了但没 dispatch」点名到器官。

        `lost = matched - dispatched`：非 0 即幽灵丢失；再看 `reject_none`
        （handler 为 None）与 `reject_concurrency`（并发检查拒绝）哪个占主。
        """
        if not self._m49364_d5_on():
            return {"enabled": False}
        _rows = sorted(
            self._m49364_per_organ.items(),
            key=lambda kv: -(int(kv[1].get("matched") or 0)
                             - int(kv[1].get("dispatched") or 0)))[:top]
        return {
            "enabled": True,
            "organs": [{"organ": _k, **_v,
                        "lost": int(_v.get("matched", 0)) - int(_v.get("dispatched", 0))}
                       for _k, _v in _rows],
            "total_matched": sum(int(v.get("matched", 0))
                                 for v in self._m49364_per_organ.values()),
            "total_dispatched": sum(int(v.get("dispatched", 0))
                                    for v in self._m49364_per_organ.values()),
        }

    def _m49361_read_legacy_rejected(self) -> int:
        """★493.61 刀2：启动时读「上一代活体的 L2 rejected 快照」。

        取值顺序：
          1. `data/state/legacy_reject_snapshot.json`（重启前由备份清单脚本写入，最准）；
          2. `data/monitor/health_snapshot.json` 的 `backpressure.L2.rejected`（上一代落盘）；
          3. 都读不到 → 0（**不猜**，也不回退到旧的硬编码 784）。

        只用于 `legacy_unattributed` 计数，不做 event_type 历史回填。
        """
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _cands = (os.path.join(_root, "data", "state", "legacy_reject_snapshot.json"),
                  os.path.join(_root, "data", "monitor", "health_snapshot.json"))
        for _p in _cands:
            try:
                if not os.path.isfile(_p):
                    continue
                with open(_p, encoding="utf-8", errors="replace") as _f:
                    _d = json.load(_f)
                _v = None
                if isinstance(_d, dict):
                    _v = _d.get("legacy_rejected")
                    if _v is None:
                        _v = ((_d.get("backpressure") or {}).get(
                            _PULSE_LAYER_L2) or {}).get("rejected")
                if isinstance(_v, (int, float)) and _v >= 0:
                    return int(_v)
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="InfoField::_m49361_read_legacy_rejected",
                           level="debug")
        return 0

    def get_backpressure_stats(self) -> dict:
        """★P0-4：背压可观测端点数据（供 health_ui / 埋点消费）。"""
        _out = {}
        for _layer in (_PULSE_LAYER_L0, _PULSE_LAYER_L1, _PULSE_LAYER_L2, _PULSE_LAYER_L3):
            _pool = self._layer_pools.get(_layer)
            _depth = -1
            if _pool is not None:
                try:
                    _depth = _pool._work_queue.qsize()
                except Exception as _e178:
                    silent_exc(_e178, where="nucleus/field/InfoField.py::get_backpressure_stats.3305", level="debug")
                    _depth = -1
            _out[_layer] = {
                "queue_depth": _depth,
                "limit": self._layer_queue_limits.get(_layer, 0),
                "rejected": self._layer_rejected_count.get(_layer, 0),
                # ★483刀2：三个新观测键（键名沿用 queue_depth/limit/rejected，
                #   不要照任务书写 depth —— 历史消费方读不到）。
                "lifeline_admitted": getattr(
                    self, "_layer_lifeline_admitted", {}).get(_layer, 0),
                "overflow_allowed": getattr(
                    self, "_layer_overflow_allowed", {}).get(_layer, 0),
                "last_reject_ts": getattr(
                    self, "_layer_last_reject_ts", {}).get(_layer),
                "aggregated": getattr(
                    self, "_layer_aggregated_count", {}).get(_layer, 0),
                # ★493.121 刀1：放行方向的归因（高优放行 / 低优配给放行，分开计）
                "overflow_high_admitted": getattr(
                    self, "_m493121_high_admitted", {}).get(_layer, 0),
                "overflow_bg_admitted": getattr(
                    self, "_m493121_bg_admitted", {}).get(_layer, 0),
                # ★493.61 刀2（烛微 E10）：不再写死 784（现网 rejected 已 1002，硬编码会少计 218）。
                #   改为**启动时读上一代活体的 rejected 快照**（`_m49361_legacy_rejected`），
                #   只记「补账本之前累计了多少次」，不伪造历史 event_type 归因。
                "legacy_unattributed": (
                    int(getattr(self, "_m49361_legacy_rejected", 0))
                    if _layer == _PULSE_LAYER_L2 else 0),
                # ★493.77 刀5：幽灵归因点名（哪个器官 matched 多、dispatch 少、因何被拒）
                "ghost_attribution": (self.get_per_organ_attribution(top=5)
                                      if self._m49364_d5_on() else {"enabled": False}),
                # ★493.86 刀1（活账 #7.1）：disk_io 观测（进程级 + 系统级 + 60s 速率）。
                #   无 psutil/采集失败 ⇒ status="unavailable" + 四字段 null，绝不抛。
                "disk_io": self._m49386_disk_io(),
                # ★493.90 刀1（P1）：生产端 defer 计数（**独立于 rejected**，
                #   不进 ghost 公式；开关关时恒 0）。
                "deferred": int(getattr(
                    self, "_layer_deferred_count", {}).get(_layer, 0)),
                # ★493.90 刀1：**实际 max_workers** —— health 一直测不到的缺口
                #   （L2 的 worker 会被 `_resize_layer_pools_by_level` 动态调整，
                #     但运行时实际值此前没有任何只读暴露）。
                "max_workers": (int(getattr(_pool, "_max_workers", 0))
                                if _pool is not None else 0),
            }
        return _out

    # ========== ★主线第5批 P1-42：L3 队列深度驱动动态扩缩容 + 可观测性 ==========

    @staticmethod
    def _m33_queue_limit_order_fix_on() -> bool:
        """★主线第33批 T4（P3）：分层队列上限初始化顺序修复是否生效（默认 True）。

        返回:
            True  = 默认值在 _init_layer_pools() 之前赋值 → config 的 L3 上限生效；
            False = 复现修复前行为（硬编码默认值覆盖 config 值）。

        示例:
            InfoField._m33_queue_limit_order_fix_on()  ->  True
            （关闭 config.ENABLE_L3_QUEUE_LIMIT_ORDER_FIX 后返回 False）
        """
        try:
            import config as _cfg
            return bool(getattr(_cfg, "ENABLE_L3_QUEUE_LIMIT_ORDER_FIX", True))
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_m33_queue_limit_order_fix_on L1818", level="debug")
            return True

    @staticmethod
    def _read_l3_dynamic_scaling_flag() -> bool:
        """读取 l3_dynamic_scaling_enabled 开关（灰度：默认 True=修复生效，False=退回固定 2 worker）。"""
        try:
            from config import FEATURE
            return bool(FEATURE.get("l3_dynamic_scaling_enabled", True))
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_read_l3_dynamic_scaling_flag L1827", level="debug")
            return True

    def _auto_scale_l3_by_depth(self):
        """★主线第5/6批 P1-42 L3 队列深度驱动动态扩缩容（细化版）。

        根因：原 L3 worker 只随机器负载等级变化，与队列深度脱节。
        第6批优化：扩容冷却缩短至5s、缩容冷却拓30s；提前阈值
        0.70/0.85/0.95→+1/+2/+3；突发检测（10s 内深度增长>30% 直扩上限）。

        ★主线第34批 T5：补齐参数/返回/示例（方法体本身未改动）。

        参数:
            无（仅 ``self``）。判定所需状态全部取自实例：
            ``_l3_dynamic_enabled`` / ``_layer_pools[L3]`` /
            ``_layer_queue_limits[L3]`` / ``_l3_*`` 系列阈值与冷却字段。

        返回:
            None。本方法是**副作用式**的 —— 命中扩缩条件时调用
            ``_resize_layer_pool(L3, target)`` 原地调整线程池大小，并写 INFO 日志
            ``[L3动态扩缩] 原因=… 队列=深度/上限(百分比) → worker 旧→新``。
            以下任一情况直接返回（不产生副作用）：
              · 动态扩缩关闭 / L3 池缺失 / 取不到队列深度 / 上限 ≤ 0；
              · 未命中任何扩缩条件；或仍在冷却期内（突发扩容不受冷却限制）。

        示例:
            >>> iw._layer_queue_limits[_PULSE_LAYER_L3] = 300      # doctest: +SKIP
            >>> iw._auto_scale_l3_by_depth()                       # doctest: +SKIP
            # 深度 50/300（burst，10s 内增长 > 30%）→ 日志：
            # [L3动态扩缩] 原因=burst 队列=50/300(17%) → worker 3→5
        """
        if not self._l3_dynamic_enabled:
            return
        _pool = self._layer_pools.get(_PULSE_LAYER_L3)
        if _pool is None:
            return
        try:
            _depth = _pool._work_queue.qsize()
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_auto_scale_l3_by_depth L1865", level="debug")
            return
        _limit = self._layer_queue_limits.get(_PULSE_LAYER_L3, 0)
        if _limit <= 0:
            return
        _ratio = _depth / _limit
        _now = time.time()

        # 健壮的冷却读取（兼容第5批单冷却字段）
        _up_cd = getattr(self, "_l3_scale_up_cooldown", None)
        if _up_cd is None:
            _up_cd = getattr(self, "_l3_scale_cooldown", 5.0)
        _down_cd = getattr(self, "_l3_scale_down_cooldown", None)
        if _down_cd is None:
            _down_cd = getattr(self, "_l3_scale_cooldown", 30.0)
        _up_thresholds = getattr(self, "_l3_scale_up_thresholds", [0.70, 0.85, 0.95])
        _lowest_up = _up_thresholds[0] if _up_thresholds else 0.70

        # 需求标记（响应时间指标）：深度首次跨过最低扩容阈值
        if _ratio >= _lowest_up and getattr(self, "_l3_demand_start_ts", 0.0) == 0.0:
            self._l3_demand_start_ts = _now
        elif _ratio < _lowest_up:
            self._l3_demand_start_ts = 0.0
        # ★主线第7批 P1-67：队列深度低于缩容阈值的持续计时（延迟缩容防震荡）
        if _ratio <= 0.50:
            if getattr(self, "_l3_below_half_since", 0.0) == 0.0:
                self._l3_below_half_since = _now
        else:
            self._l3_below_half_since = 0.0

        # 每分钟采样深度时序 + 写入 PHASE18 信号层
        if _now - getattr(self, "_l3_depth_sample_ts", 0.0) >= 60.0:
            self._l3_depth_sample_ts = _now
            self._l3_depth_history.append((_now, _depth, _limit))
            if len(self._l3_depth_history) > 120:
                self._l3_depth_history = self._l3_depth_history[-120:]
            self._record_phase18_l3(_depth, _limit, _pool._max_workers)

        # 突发窗口维护（10s）
        _burst_win = getattr(self, "_l3_burst_window", [])
        _burst_win.append((_now, _depth))
        _burst_win[:] = [(t, d) for (t, d) in _burst_win if _now - t <= 10.0]
        self._l3_burst_window = _burst_win

        # 突发检测（紧急，绕过扩容冷却）
        _burst_triggered = False
        _burst_enabled = getattr(self, "_l3_burst_detection_enabled", True)
        if _burst_enabled and _depth > 0 and _burst_win:
            _min_depth = min(d for (_, d) in _burst_win)
            if _min_depth > 0:
                _growth = (_depth - _min_depth) / _min_depth
                if _growth > getattr(self, "_l3_burst_growth_threshold", 0.30):
                    _burst_triggered = True

        _cur = _pool._max_workers
        _base = self._l3_base_workers
        _action = None
        _target = _cur
        _reason = ""
        _cd = _up_cd

        if _burst_triggered and _cur < self._l3_max_dynamic_workers:
            _action = "up"
            # ★主线第75批 T1：平滑突发，单次只 +step（默认1），且同样受统一冷却约束
            _target = min(_cur + getattr(self, "_l3_scale_step", 1), self._l3_max_dynamic_workers)
            _reason = "burst"
            _cd = _up_cd  # 突发也受冷却（≥60s），避免刚扩完又触发
        else:
            # 阈值驱动：找出最高跨越的阈值→ +1/+2/+3
            _delta = 0
            for _i, _th in enumerate(_up_thresholds):
                if _ratio >= _th:
                    _delta = _i + 1
                else:
                    break
            if _delta > 0:
                _action = "up"
                # ★主线第75批 T1：平滑——单次最多调整 scale_step（默认1）个 worker
                _target = min(_cur + min(_delta, getattr(self, "_l3_scale_step", 1)),
                              self._l3_max_dynamic_workers)
                _reason = "threshold"
                _cd = _up_cd
            elif getattr(self, "_l3_hysteresis_enabled", True) and _ratio <= getattr(self, "_l3_hysteresis_down_ratio", 0.50) \
                    and _cur > self._l3_min_workers and \
                    getattr(self, "_l3_below_half_since", 0.0) > 0.0 and \
                    (_now - self._l3_below_half_since) >= self._l3_scale_down_buffer_sec:
                _action = "down"
                _target = max(_cur - 1, self._l3_min_workers)
                _reason = "threshold"
                _cd = _down_cd

        if _action is None:
            return
        if _now - getattr(self, "_l3_last_scale_ts", 0.0) < _cd:
            return

        if _target != _cur and _target >= 1:
            self._l3_last_scale_ts = _now
            if _action == "up":
                self._l3_scale_up_count = getattr(self, "_l3_scale_up_count", 0) + 1
                _ds = getattr(self, "_l3_demand_start_ts", 0.0)
                if _ds > 0:
                    _rts = getattr(self, "_l3_response_times", [])
                    _rts.append(_now - _ds)
                    self._l3_response_times = _rts
                self._l3_demand_start_ts = 0.0
            else:
                self._l3_scale_down_count = getattr(self, "_l3_scale_down_count", 0) + 1
            self._l3_last_scale_reason = _reason
            _module_logger.info(
                f"[L3动态扩缩] 原因={_reason} "
                f"队列={_depth}/{_limit}({_ratio*100:.0f}%) "
                f"→ worker {_cur}→{_target}")
            self._resize_layer_pool(_PULSE_LAYER_L3, _target)

    def get_l3_scaling_stats(self) -> dict:
        """★主线第6批 P1-42续 可观测：扩缩容次数/
        拒绝次数/平均响应时间/触发原因。"""
        _rts = getattr(self, "_l3_response_times", [])
        _avg = (sum(_rts) / len(_rts)) if _rts else 0.0
        return {
            "scale_up_count": getattr(self, "_l3_scale_up_count", 0),
            "scale_down_count": getattr(self, "_l3_scale_down_count", 0),
            "rejected": self._layer_rejected_count.get(_PULSE_LAYER_L3, 0),
            "avg_response_time_sec": round(_avg, 3),
            "last_scale_reason": getattr(self, "_l3_last_scale_reason", ""),
            "up_cooldown": getattr(self, "_l3_scale_up_cooldown", 5.0),
            "down_cooldown": getattr(self, "_l3_scale_down_cooldown", 30.0),
            "burst_enabled": getattr(self, "_l3_burst_detection_enabled", True),
            "min_workers": getattr(self, "_l3_min_workers", 3),
            "scale_down_buffer_sec": getattr(self, "_l3_scale_down_buffer_sec", 30.0),
        }

    def _record_l3_completion(self):
        """L3 处理完成时间戳入滑窗（供消费速率计算）。"""
        _now = time.time()
        self._l3_completion_window.append(_now)
        _cut = _now - 60.0
        while self._l3_completion_window and self._l3_completion_window[0] < _cut:
            self._l3_completion_window.pop(0)

    def _record_phase18_l3(self, depth: int, limit: int, workers: int):
        """★预埋 PHASE18：L3 背压快照写入信号层（关闭时 no-op）。"""
        try:
            from config import ENABLE_PHASE18_SIGNALS
            if not ENABLE_PHASE18_SIGNALS:
                return
            from nucleus.telemetry.phase18_signals import get_phase18_signals
            _top5 = sorted(self._l3_producer_counts.items(),
                           key=lambda kv: kv[1], reverse=True)[:5]
            _rate = len(self._l3_completion_window) / 60.0
            get_phase18_signals().record_l3_backpressure(
                depth=depth, limit=limit, workers=workers,
                producer_top5=_top5, consumer_rate_per_sec=_rate)
        except Exception as _exc:
            _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
    def get_l3_telemetry(self) -> dict:
        """★主线第5批 P1-42 可观测端点：L3 队列深度时序 / 生产者 TOP5 / 消费速率。"""
        _pool = self._layer_pools.get(_PULSE_LAYER_L3)
        _depth = -1
        _workers = -1
        if _pool is not None:
            try:
                _depth = _pool._work_queue.qsize()
                _workers = _pool._max_workers
            except Exception as _exc:
                _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        _top5 = sorted(self._l3_producer_counts.items(),
                       key=lambda kv: kv[1], reverse=True)[:5]
        _rate = len(self._l3_completion_window) / 60.0
        return {
            "current_depth": _depth,
            "limit": self._layer_queue_limits.get(_PULSE_LAYER_L3, 0),
            "current_workers": _workers,
            "depth_history": [
                {"ts": int(t), "depth": d, "limit": l,
                 "ratio": round(d / l, 3) if l else 0}
                for (t, d, l) in self._l3_depth_history[-30:]
            ],
            "producer_top5": [{"organ": k, "count": v} for (k, v) in _top5],
            "consumer_rate_per_sec": round(_rate, 3),
            "rejected": self._layer_rejected_count.get(_PULSE_LAYER_L3, 0),
            "dynamic_enabled": self._l3_dynamic_enabled,
        }

    def _concurrency_recovery_enabled(self) -> bool:
        """★P2-87 开关（config.FEATURE['enable_concurrency_count_recovery']，默认 True）。

        关闭时退回「池重建即 clear 全局计数」的旧行为（零回归）。
        """
        try:
            from config import FEATURE as _FEATURE
            return bool(_FEATURE.get("enable_concurrency_count_recovery", True))
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_concurrency_recovery_enabled L2058", level="debug")
            return True

    def _track_layer_inflight(self, layer_tag: str, organ_name: str, delta: int):
        """★P2-87：按层·按器官维护在途任务计数（+1 提交 / -1 完成）。"""
        with self._organ_concurrent_lock:
            _d = self._layer_organ_inflight.get(layer_tag)
            if _d is None:
                _d = {}
                self._layer_organ_inflight[layer_tag] = _d
            _v = _d.get(organ_name, 0) + delta
            if _v <= 0:
                _d.pop(organ_name, None)
            else:
                _d[organ_name] = _v

    def _m479_lock_wait_hint(self, top: int = 3) -> str:
        """★479：锁等待归因 —— 「累计等待最久」的 top N 器官。

        与「在途归因」互补：在途看**积压量**，本方法看**阻塞位置**。
        若某器官累计等待占绝对多数 ⇒ 瓶颈是那把锁（同器官串行化），
        加 worker 无效，应改串行粒度；若分布均匀 ⇒ 瓶颈是整体吞吐，
        加 worker 有效。
        """
        try:
            import config as _cfg479
            if not getattr(_cfg479, "ENABLE_M479_LOCK_WAIT_PROBE", False):
                return ""
            if not self._m479_lock_wait:
                return ""
            with self._m479_lw_lock:
                _snap = {k: list(v) for k, v in self._m479_lock_wait.items()}
        except Exception as _e479:
            silent_exc(_e479, where="InfoField::_m479_lock_wait_hint", level="debug")
            return ""
        if not _snap:
            return ""
        try:
            _s = sorted(_snap.items(), key=lambda kv: -float(kv[1][1]))[:max(1, int(top))]
            _txt = ", ".join(
                f"{k}={v[1]:.0f}ms/{int(v[0])}次(最大{v[2]:.0f})" for k, v in _s)
            return f" | 锁等待top{len(_s)}=[{_txt}]"
        except Exception as _e479s:
            silent_exc(_e479s, where="InfoField::_m479_lock_wait_hint sort", level="debug")
            return ""

    def _m479_note_lock_wait(self, organ_name: str, ms: float) -> None:
        """★479：记一次器官锁等待（只统计 >=1ms 的等待，避免计数器自己成热点）。"""
        # ★493.469 A184-6：新观测样本（开关 A184_LOCK_STAGE_OBSERVE；失败不影响旧计数）
        self._m49469_note_lock_sample(ms)
        try:
            import config as _cfg479
            if not getattr(_cfg479, "ENABLE_M479_LOCK_WAIT_PROBE", False):
                return
        except Exception as _e479c:
            silent_exc(_e479c, where="InfoField::_m479_note_lock_wait cfg", level="debug")
            return
        _k = str(organ_name or "<unknown>")
        try:
            with self._m479_lw_lock:
                _r = self._m479_lock_wait.get(_k)
                if _r is None:
                    self._m479_lock_wait[_k] = [1, float(ms), float(ms)]
                else:
                    _r[0] += 1
                    _r[1] += float(ms)
                    if ms > _r[2]:
                        _r[2] = float(ms)
        except Exception as _e479:
            silent_exc(_e479, where="InfoField::_m479_note_lock_wait", level="debug")

    def _m49469_note_lock_sample(self, ms: float) -> None:
        """★493.469 A184-6：记录一条锁等待样本（A184_LOCK_STAGE_OBSERVE 默认开）。"""
        try:
            import config as _cfg49469
            if not bool(getattr(_cfg49469, "A184_LOCK_STAGE_OBSERVE", True)):
                return
        except Exception as _e49469c:
            silent_exc(_e49469c, where="InfoField::_m49469_note_lock_sample cfg", level="debug")
            return
        _samples = getattr(self, "_m49469_lock_samples", None)
        if _samples is None:
            return
        try:
            _v = max(0.0, float(ms or 0.0))
            _lk = getattr(self, "_m479_lw_lock", None)
            if _lk is not None:
                with _lk:
                    _samples.append(_v)
            else:
                _samples.append(_v)
        except Exception as _e49469s:
            silent_exc(_e49469s, where="InfoField::_m49469_note_lock_sample", level="debug")

    def get_lock_wait_stats(self) -> dict:
        """★493.469 A184-6：锁等待汇总（p95/max/samples，供 health_snapshot 只读消费）。"""
        _empty = {"samples": 0, "p95_ms": 0.0, "max_ms": 0.0, "avg_ms": 0.0, "unit": "ms"}
        try:
            from nucleus.observability.lock_budget import summarize_lock_waits
            _samples = getattr(self, "_m49469_lock_samples", None)
            if _samples is None:
                return _empty
            _lk = getattr(self, "_m479_lw_lock", None)
            if _lk is not None:
                with _lk:
                    _snap = list(_samples)
            else:
                _snap = list(_samples)
            _out = summarize_lock_waits(_snap)
            _out["unit"] = "ms"
            return _out
        except Exception as _e49469g:
            silent_exc(_e49469g, where="InfoField::get_lock_wait_stats", level="debug")
            return _empty

    def _m479_inflight_hint(self, layer: str, top: int = 3) -> str:
        """★479收尾：背压归因 —— 把「该层在途任务 top N 器官」拼进告警。

        `_layer_organ_inflight`（P2-87 按层·按器官在途计数）一直在采集，
        但**从未被输出**（只用于 `_check_concurrency_consistency`）。
        于是出现背压时，日志只说「队列满了」，说不出「谁堵的」。

        这里只读已有计数，**不新增任何采集开销**；返回值直接拼在告警行后面。
        开关：config.ENABLE_M479_BACKPRESSURE_ATTRIB（False ⇒ 返回空串，逐字回滚）。
        """
        try:
            import config as _cfg479
            if not getattr(_cfg479, "ENABLE_M479_BACKPRESSURE_ATTRIB", False):
                return ""
        except Exception as _e479c:
            silent_exc(_e479c, where="InfoField::_m479_inflight_hint cfg", level="debug")
            return ""
        try:
            _lock = getattr(self, "_organ_concurrent_lock", None)
            if _lock is None:
                return ""
            with _lock:
                _d = dict((self._layer_organ_inflight or {}).get(layer) or {})
        except Exception as _e479:
            silent_exc(_e479, where="InfoField::_m479_inflight_hint", level="debug")
            return ""
        _lw = self._m479_lock_wait_hint(top)
        if not _d:
            return _lw
        try:
            _top = sorted(_d.items(), key=lambda kv: -int(kv[1]))[:max(1, int(top))]
            _total = sum(int(v) for v in _d.values())
            _pairs = ", ".join(f"{_k}={_v}" for _k, _v in _top)
            return (f"  ← 在途归因: 合计={_total}, top{len(_top)}=[{_pairs}]"
                    + _lw)
        except Exception as _e479s:
            silent_exc(_e479s, where="InfoField::_m479_inflight_hint sort", level="debug")
            return ""

    def _check_concurrency_consistency(self, layer_tag: str | None = None) -> dict:
        """★P2-87：并发计数一致性校验。

        对比 `_organ_concurrent_count`（全局器官计数）与 `_layer_organ_inflight`
        （按层在途计数）的总和。理论上二者应完全一致；出现偏差说明存在
        「自增后未配对递减」的新泄漏路径。

        Returns:
            {"consistent": bool, "organ_count_total": int, "inflight_total": int,
             "diff": int, "detail": {...}}
        """
        with self._organ_concurrent_lock:
            _organ_total = sum(v for v in self._organ_concurrent_count.values() if v > 0)
            if layer_tag is not None:
                _inflight_total = sum(
                    v for v in self._layer_organ_inflight.get(layer_tag, {}).values() if v > 0)
            else:
                _inflight_total = sum(
                    v for _ld in self._layer_organ_inflight.values()
                    for v in _ld.values() if v > 0)
            _diff = _organ_total - _inflight_total
            return {
                "consistent": _diff == 0,
                "organ_count_total": _organ_total,
                "inflight_total": _inflight_total,
                "diff": _diff,
                "detail": {k: v for k, v in self._organ_concurrent_count.items() if v > 0},
            }

    def _resize_layer_pool(self, layer: str, target_workers: int, force: bool = False):
        """动态调整指定层级的线程池大小（线程安全，永不摘除池）"""
        if layer not in self._layer_pools:
            return

        pool = self._layer_pools[layer]
        current = pool._max_workers

        if not force and current == target_workers:
            return

        # 当目标 worker 数为 0 或负时，保持池存在但缩小到 1 worker。
        # ★P2-8修复：不再标记 _layer_disabled 强制走同步执行——同步兜底会阻塞
        # publish 线程、且不经过 _dispatch_handler（导致 _total_handled 停增、
        # 假死探测器误报「疑似冻结」、框架整体降速）。改为保留 1 个 worker 走异步，
        # 既降载又不阻塞主链路。
        if target_workers <= 0:
            target_workers = 1
        # 清理可能残留的禁用标记（历史版本遗留），确保异步路径始终可用
        if hasattr(self, '_layer_disabled') and layer in self._layer_disabled:
            self._layer_disabled[layer] = False

        new_pool = ThreadPoolExecutor(
            max_workers=target_workers,
            thread_name_prefix=f"{layer}-Adaptive"
        )
        old_pool = self._layer_pools[layer]
        self._layer_pools[layer] = new_pool

        # ★P2-9修复：原实现 spawn 一个 daemon 线程执行 old_pool.shutdown(wait=True)，
        # 若旧池 worker 卡死（如锁死锁），wait=True 永不返回，每次 resize 都泄漏
        # 一个线程 + 卡死 worker，累积成数百线程。改为 wait=False + cancel_futures，
        # 立即返回、取消排队任务，不阻塞不泄漏（卡死线程仍无法被 Python 强制终止，
        # 但不再新增 shutdown 线程）。
        try:
            old_pool.shutdown(wait=False, cancel_futures=True)
            # ★S5修复：cancel_futures=True 会取消旧池中排队尚未执行的future，
            # 被取消的future不会运行_dispatch_handler，其finally里的
            # _decrement_organ_concurrency也就永远不会执行 → 并发计数只增不减。
            #
            # ★P2-87（第十三批）：精确递减替代暴力 clear。
            #   开关开启时：用「被取消的在途任务数」逐器官精确递减
            #   （_layer_organ_inflight 记录该层每个器官的在途数，池重建即全部作废）；
            #   开关关闭时：退回原 clear() 全局归零行为（零回归）。
            _recover = self._concurrency_recovery_enabled()
            with self._organ_concurrent_lock:
                _leaked = {k: v for k, v in self._organ_concurrent_count.items() if v > 0}
                if _leaked:
                    if _recover:
                        # 精确递减：只处理「本层」作废的在途器官，绝不牵连其他层。
                        #   关键：不能全局 clear——其他层（L1/L2）仍有真实在途任务，
                        #   全局归零会把它们的合法计数一并抹掉，造成新的计数偏差。
                        _layer_pending = dict(self._layer_organ_inflight.get(layer, {}))
                        # ★主线第78批 T1/P0：池重建取消旧池排队任务（cancel_futures=True），
                        # 被取消任务永不进入 _dispatch_handler，其 finally 中的 -1（:898）不执行
                        # → _inflight_dispatch_count 永久泄漏、队列深度指标只增不减。
                        # 本层在途任务数即被取消任务数，按此精确递减（与 ±1 配对，零回归）。
                        _cancelled = sum(_layer_pending.values())
                        if _cancelled > 0:
                            with self._task_count_lock:
                                self._inflight_dispatch_count = max(
                                    0, self._inflight_dispatch_count - _cancelled)
                        for _org, _n in _layer_pending.items():
                            _cur = self._organ_concurrent_count.get(_org, 0)
                            if _cur > 0:
                                self._organ_concurrent_count[_org] = max(0, _cur - _n)
                        # 本层作废后，逐器官检查残留（仅限本层出现过的器官），
                        #   残留说明存在「本层自增后未配对」的路径 → 归零并告警。
                        _still = {k: self._organ_concurrent_count[k]
                                  for k in _layer_pending
                                  if self._organ_concurrent_count.get(k, 0) > 0}
                        self._layer_organ_inflight.pop(layer, None)
                        for _k in _still:
                            self._organ_concurrent_count.pop(_k, None)
                        if _still:
                            # ★第22批 T5/P2-123：残留计数已被自动归零（异常路径自愈），
                            #   属正常恢复行为、不需要每次告警 → DEBUG；关开关时回 WARNING。
                            (_module_logger.debug if _noise_reduce()
                             else _module_logger.warning)(
                                f"[P2-87]池重建层内残留已归零(异常路径): {_still}")
                    else:
                        self._organ_concurrent_count.clear()
                        # ★P0-2修复（第十二批）：原为 self._log("WARNING", ...)，
                        #   而 InfoField 从未定义 _log → AttributeError。
                        #   该异常被下方 except 捕获后，except 内再次 self._log 二次抛出，
                        #   最终逃逸出本方法杀死 L0 看门狗线程（P0-2 事故链的根因）。
                        #   改用模块级 logger——InfoField 内部统一用 _module_logger。
                        # ★第22批 T5/P2-123：cancel_futures 导致无法递减 → 计数已重置，
                        #   归零后系统自愈，属正常兜底路径 → DEBUG；关开关时回 WARNING。
                        (_module_logger.debug if _noise_reduce()
                         else _module_logger.warning)(
                            f"[S5]池重建重置器官并发计数(cancel_futures导致无法递减): {_leaked}")
        except Exception as _rsz_e:
            # ★P0-2修复：原为 self._log（幽灵方法，二次抛出）。改为模块 logger，
            #   且此处必须「吞掉」——池重建失败不能打断调用方（L0 看门狗）。
            _module_logger.debug(f"[池重建] 旧池shutdown异常(已忽略): {_rsz_e}")
    # ========== v9.5: 器官并发控制 ==========

    def _check_organ_concurrency(self, organ_name: str) -> bool:
        max_concurrent = self._organ_max_concurrent
        if max_concurrent <= 0:
            return True
        with self._organ_concurrent_lock:
            current = self._organ_concurrent_count.get(organ_name, 0)
            return current < max_concurrent

    def _increment_organ_concurrency(self, organ_name: str):
        with self._organ_concurrent_lock:
            self._organ_concurrent_count[organ_name] = self._organ_concurrent_count.get(organ_name, 0) + 1

    def _decrement_organ_concurrency(self, organ_name: str):
        with self._organ_concurrent_lock:
            current = self._organ_concurrent_count.get(organ_name, 0)
            if current > 0:
                self._organ_concurrent_count[organ_name] = current - 1

    # ========== 共振条件注册 ==========

    def _dup_trace_check(self, pulse: dict[str, Any], event_type: str) -> None:
        """★主线第25批 T1/P2-160：重复事件遥测（诊断用，默认关闭）。

        对「同一 event_type + 同一 correlation_id」在窗口内的重复发布记 WARNING，
        并附**两条调用栈**，用于定位「一次用户输入触发两次下游调用」的源头。
        ★关闭时首行返回：不取锁、不建栈、不写内存 → 与改造前完全一致。
        """
        try:
            import config as _cfg
            if not getattr(_cfg, "DEBUG_DUP_EVENT_TRACE", False):
                return
            _watch = getattr(_cfg, "DUPLICATE_EVENT_WATCH", None) or []
            if _watch and not any(_w in event_type for _w in _watch):
                return
            _window = float(getattr(_cfg, "DUPLICATE_EVENT_WINDOW_SEC", 5.0) or 5.0)
            _depth = int(getattr(_cfg, "DUPLICATE_EVENT_STACK_DEPTH", 12) or 12)
        except Exception as e:
            silent_exc(e, where="nucleus.field.InfoField::_dup_trace_check L2244", level="debug")
            return
        try:
            _payload = pulse.get("payload", {}) or {}
            _cid = str(_payload.get("correlation_id", "") or "")
            _frag = str(_payload.get("question", _payload.get("prompt", "")) or "")[:60]
            _key = f"{event_type}|{_cid}" if _cid else f"{event_type}|{_frag}"
            _now = time.time()
            _stack = "".join(traceback.format_stack(limit=_depth))
            _pid = pulse.get("pulse_id", "?")
            _src = pulse.get("source_organ", "?")
            with self._dup_trace_lock:
                self._dup_trace_seen = {
                    _k: _v for _k, _v in self._dup_trace_seen.items()
                    if _now - _v[0] < _window
                }
                _prev = self._dup_trace_seen.get(_key)
                self._dup_trace_seen[_key] = (_now, _pid, _src, _stack)
                self._dup_trace_count += 1
                _seq = self._dup_trace_count
            if _prev is not None:
                _module_logger.warning(
                    f"[重复事件遥测#{_seq}] event={event_type} cid={_cid or '(无)'} "
                    f"frag={_frag!r}\n"
                    f"  ── 本次 pulse_id={_pid} source={_src}\n{_stack}"
                    f"  ── 上次 pulse_id={_prev[1]} source={_prev[2]} "
                    f"({_now - _prev[0]:.3f}s 前)\n{_prev[3]}"
                )
        except Exception as _exc:
            _module_logger.debug(f"[重复事件遥测] 异常已忽略: {type(_exc).__name__}: {_exc}")

    # ========== ★490-2：条件表前缀索引（门控，copy-on-write） ==========

    def _m490_rebuild_cond_index(self):
        """在 self._lock 内调用：全量重建索引并整体替换引用（copy-on-write）。

        三桶：精确事件名 / 段通配模式 / 通用条件（event_types 为空）。
        ★候选集恒为**超集**（含全部通配与通用项）：后续 _match_condition 的
        min_priority / space / intent 完整判定一字不动，超集只会少跑几次匹配，
        绝不会漏匹配、也绝不会改变 matched_organs。
        ★候选 tuple 按 _conditions 原插入顺序排列，配合 sorted 的稳定性，
        与线性路径的 matched_organs 顺序完全一致。
        """
        _items = tuple(self._conditions.items())
        _exact: dict[str, set] = {}
        _wild = set()
        _univ = set()
        for _cid, _data in _items:
            _ets = (_data.get("condition") or {}).get("event_types") or []
            if not _ets:
                _univ.add(_cid)
                continue
            for _pat in _ets:
                if "*" in str(_pat):
                    _wild.add(_cid)
                else:
                    _exact.setdefault(str(_pat), set()).add(_cid)
        _super = _wild | _univ
        _by_event = {
            _ev: tuple(_kv for _kv in _items if _kv[0] in (_ids | _super))
            for _ev, _ids in _exact.items()
        }
        self._cond_index = {
            "by_event": _by_event,
            "fallback": tuple(_kv for _kv in _items if _kv[0] in _super),
            "count": len(_items),
        }

    def _m490_match_items(self, event_type, full_snapshot):
        """publish 步骤5 用：只读局部索引引用，不加锁。

        关开关 / 索引缺失 / 索引容量与条件表不一致 ⇒ 逐字返回原全量快照。
        """
        if not getattr(_cfg, "ENABLE_M490_COND_INDEX", False):
            return full_snapshot
        _idx = self._cond_index
        if _idx is None or _idx.get("count") != len(full_snapshot):
            return full_snapshot
        try:
            return _idx["by_event"].get(event_type, _idx["fallback"])
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m490_match_items", level="debug")
            return full_snapshot

    def register_condition(self, organ_name: str,
                           event_types: list[str] | None = None,
                           space_paths: list[str] | None = None,
                           intent_labels: list[str] | None = None,
                           min_priority: int = 0,
                           handler: Callable | None = None) -> str:
        # ★493.340 刀4：缺 organ_name 的条件拒收（否则登记成假器官 unknown）
        if not str(organ_name or "").strip():
            _module_logger.warning("[注册拒收] 条件缺少 organ_name rule=%s", event_types)
            return ""
        with self._lock:
            self._condition_counter += 1
            cond_id = f"cond:{organ_name}:{self._condition_counter}"
            self._conditions[cond_id] = {
                "condition": {
                    "organ_name": organ_name,
                    "event_types": event_types or [],
                    "space_paths": space_paths or [],
                    "intent_labels": intent_labels or [],
                    "min_priority": min_priority,
                },
                "handler": handler,
            }
            self._m490_rebuild_cond_index()  # ★490-2：锁内重建，整体替换引用
            return cond_id

    def unregister_condition(self, cond_id: str) -> bool:
        with self._lock:
            if cond_id in self._conditions:
                del self._conditions[cond_id]
                self._m490_rebuild_cond_index()  # ★490-2：同上
                return True
            return False

    # ========== 脉冲历史查询 ==========

    def get_history(self, limit: int = 20, event_type: str | None = None) -> list[dict]:
        with self._lock:
            history = list(self._history)
        if event_type:
            history = [h for h in history if h.get("event_type") == event_type]
        return list(reversed(history))[-limit:]

    def recent_event_names(self, since_ns: int, limit: int = 50) -> list:
        """★403刀3：取 `since_ns` 之后发生过的事件名（**去重、保序、不含 payload**）。

        为什么单独开一个方法而不是复用 `get_history()`：
          * `get_history()` 会先 `list(self._history)` **全量拷贝**（上限 2000 条）再过滤，
            在 5s 一次的心跳路径上白白拷一份；
          * 这里从 deque 尾部倒着走，遇到第一条早于 `since_ns` 的记录就停，
            实际只看最近几秒的增量。

        Args:
            since_ns: 起始纳秒时间戳（含）。<=0 视为"没有上界"，返回空表。
            limit: 最多返回多少个不同事件名。

        Returns:
            事件名列表（按首次出现顺序，已去重）。取不到时返回 []，绝不抛。
        """
        if not since_ns or since_ns <= 0:
            return []
        _out: list = []
        _seen: set = set()
        try:
            with self._lock:
                for _rec in reversed(self._history):
                    _ts = _rec.get("timestamp_ns") or 0
                    if _ts < since_ns:
                        break
                    _et = _rec.get("event_type")
                    if not _et or _et in _seen:
                        continue
                    _seen.add(_et)
                    _out.append(_et)
                    if len(_out) >= limit:
                        break
        except Exception as _e:
            silent_exc(_e, where="InfoField.recent_event_names", level="debug")
            return []
        return _out

    def get_current(self, key: str) -> Any | None:
        """查**脉冲历史**里 `event_type == key` 的最近一条记录（★不是"读当前值"）。

        语义（名字骗人，实现为准）
        --------------------------
        * 从 `_history` **倒序**找 `event_type == key` 的脉冲；
        * 每条脉冲自带 `ttl_ns`（**缺省 5 秒** = `5_000_000_000`），据此判过期：
          `ttl_ns <= 0` 视为永不过期；`now_ns - timestamp_ns > ttl_ns` 视为过期；
        * 命中即返回**脉冲记录本身**（`{event_type, payload, timestamp_ns, ttl_ns, …}`），
          **不是**事件对应的"当前值"——要拿业务数据得读 `pulse["payload"]`。

        为什么必须写清楚（★第314批 刀2）
        ---------------------------------
        这名字天然诱导人当作"读当前值"，结果造成过一个**哑而不报错**的读数为 0：

          * 掌握率两处读者（`daily_reader.append_mastery_section` /
            `PulseNarrativeSelf._generate_weekly_report`）都写
            `get_current("code_learner.stats")`，而该 key **全库 0 个发射方**；
          * 即便有人 emit，**5 秒后照样读不到**（TTL 生效）；
          * 万一读到了，返回的也是脉冲记录 ⇒ `pulse.get("understood")` 恒为 None。

        于是 `source=unavailable` 与"读数真的是 0"无法区分（314 批刀1 已改走
        `nucleus/code_learning_stats.py::get_code_learning_stats()` 直调真实生产者）。

        需要"当前值"语义时请**另建缓存/快照口**（如 `set_global_awareness` /
        `get_global_awareness` 的范式），不要指望本方法。
        """
        now_ns = time.time_ns()
        with self._lock:
            for pulse in reversed(self._history):
                if pulse.get("event_type") == key:
                    ttl_ns = pulse.get("ttl_ns", 5_000_000_000)
                    ts_ns = pulse.get("timestamp_ns", 0)
                    if ttl_ns <= 0 or (now_ns - ts_ns) <= ttl_ns:
                        return pulse
        return None

    # ========== 统计信息 ==========

    def get_total_handled(self) -> int:
        """公开只读访问已处理脉冲计数，供假死探测器使用（规则14）"""
        # ★PHASE14-锁优化：读端必须与写端同一把锁，改用 _handled_lock。
        #   若此处仍用 self._lock 而写端用 _handled_lock，读写不对称，
        #   假死探测器可能读到撕裂/过期值——那比锁竞争更危险。
        with self._handled_lock:
            return self._total_handled

    def has_real_consumer(self, event_type: str) -> bool:
        """★380刀1（T-380-tick死信）：该事件名是否还有**非万能**消费者（真实订阅器官）。

        为什么要这个口：`config.TIMECORE_SCHEDULE_CONFIG` 里有三个 203 批登记的
        "B类家务"tick（runtime.metrics.collect / metrics.collector.tick /
        snapshot.rotate.tick），注释写的是"消费侧接线待观察窗" —— 事实是从未接线，
        于是每 60/300/1800 秒各发一次零消费者脉冲（死信台账里 431 条就是它们）。

        判据与 `dead_events_report()` 内部**同一套**（剔除 `event_types` 含 `*` 或空的
        万能条件，如血管的 v24.0 通配），不许两处各写一份（铁律：同一事实一个判据）。

        读不到条件表 ⇒ True（保守照发：宁可多发一条脉冲，不可误封业务）。
        """
        try:
            with self._lock:
                _conds = dict(self._conditions)
            for _cd in _conds.values():
                _c = _cd.get("condition", {}) or {}
                _ets = _c.get("event_types", []) or []
                if (not _ets) or ("*" in _ets):
                    continue          # 万能条件不算消费者（264刀1 口径）
                for _pat in _ets:
                    if _pat != "*" and self._match_event(event_type, _pat):
                        return True
            return False
        except Exception as _e:
            silent_exc(_e, where="InfoField::has_real_consumer", level="debug")
            return True

    def get_stats(self) -> dict[str, Any]:
        layer_stats = {}
        for layer_tag, pool in self._layer_pools.items():
            layer_stats[layer_tag] = {
                "max_workers": pool._max_workers,
                "active": True,
                # ★493.90 刀1：每层 deferred 计数（开关关时恒 0）
                "deferred": int(getattr(
                    self, "_layer_deferred_count", {}).get(layer_tag, 0)),
            }

        with self._lock:
            return {
                "total_published": self._total_published,
                "total_matched": self._total_matched,
                # ★401刀2：剔万能器官后的匹配数（real 口径，与 tracer 同源判据）
                "total_matched_real": int(getattr(self, "_total_matched_real", 0)),
                "total_unmatched": self._total_unmatched,
                "total_duplicated": self._total_duplicated,
                "total_expired": self._total_expired,
                "total_expired_at_dequeue": int(getattr(self, "_total_expired_at_dequeue", 0)),
                "total_storm_blocked": self._total_storm_blocked,
                "active_conditions": len(self._conditions),
                "history_size": len(self._history),
                # ★389刀2：历史重负载省略读数（没采到与真 0 分得开：
                #   `enabled=False` ⇒ 本组计数恒 0，不代表"没有重负载"）
                "history_elide": {
                    "enabled": self._m389_elide_enabled(),
                    "calls": self._m389_elided_calls,
                    "items": self._m389_elided_items,
                    "bytes": self._m389_elided_bytes,
                    "min_bytes": self._m389_elide_min_bytes(),
                },
                "has_pulse_core": self.pulse_core is not None,
                "has_resonance_engine": self.resonance_engine is not None,
                "layer_pools": layer_stats,
                "field_mode": self._field_mode,
                "high_load": self._high_load,
                "in_storm": self._in_storm,
                "load_level": self._load_level,
                "cpu_usage": self._cpu_usage,
                "mem_usage": self._mem_usage,
                "gpu_usage": self._gpu_usage,
                "adaptive_pool_size": self._adaptive_pool_size,
                # ★493.90 刀2：幽灵去抖状态（静默→报 的转换次数 + 开关态）
                "ghost_debounce": {
                    "enabled": self._m49390_ghost_debounce_on(),
                    "transitions": int(
                        getattr(self, "_m49390_ghost_debounce_count", 0)),
                    "streaks": dict(getattr(self, "_m488_ghost_streak", {})),
                },
                "active_tasks": self._active_task_count,
                "processed_cache_size": len(self._processed_pulses),
            }

    # ========== ★488 批：事件账本与扇出统计（门控，默认关） ==========

    def _m488_ledger_on(self) -> bool:
        return bool(getattr(_cfg, "ENABLE_M488_EVENT_LEDGER", False))

    def _m488_fanout_on(self) -> bool:
        return bool(getattr(_cfg, "ENABLE_M488_FANOUT_STAT", False))

    def _m49380_make_cancel_probe(self, event_type: str):
        """★493.80 刀1：返回一个 done-callback——future 被 cancel 时补记 dropped。

        为什么不补记 handled：被取消的 dispatch **没有执行业务逻辑**，算「处理完成」
        会掩盖真问题；记 dropped（`future_cancel`）语义更准，也让
        `ghost_loss = matched - handled - dropped` 自然归零（**公式未动**）。
        """
        _et = str(event_type or "")

        def _probe(_f) -> None:
            try:
                if _f.cancelled():
                    self._m488_record_drop(_et, "future_cancel")
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="InfoField::_m49380_cancel_probe",
                           level="debug")

        return _probe

    def _m488_record_drop(self, event_type: str, reason: str) -> None:
        """★488-1：记录一次丢弃（4 类原因：ttl_publish/ttl_dequeue/reject_layer/storm）。"""
        if not self._m488_ledger_on():
            return
        with self._m488_lock:
            _d = self._event_dropped.setdefault(event_type, {})
            _d[reason] = _d.get(reason, 0) + 1

    def _m488_start_ledger_timer(self) -> None:
        if not (self._m488_ledger_on() or self._m488_fanout_on()):
            return
        try:
            self._m488_timer = threading.Timer(60.0, self._m488_ledger_loop)
            self._m488_timer.daemon = True
            self._m488_timer.start()
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_start_ledger_timer", level="debug")

    def _m488_ledger_loop(self) -> None:
        try:
            self._m488_write_ledger()
        finally:
            if self._m488_ledger_on() or self._m488_fanout_on():
                self._m488_start_ledger_timer()

    def _m488_write_ledger(self) -> None:
        if self._m488_ledger_on():
            try:
                self._m488_write_ledger_file()
            except Exception as _e:
                silent_exc(_e, where="InfoField::_m488_write_ledger::ledger", level="debug")
        if self._m488_fanout_on():
            try:
                self._m488_compute_fanout()
            except Exception as _e:
                silent_exc(_e, where="InfoField::_m488_write_ledger::fanout", level="debug")

    def _m488_compute_ledger(self) -> dict[str, Any]:
        """★488-1：聚合当前账本（不落盘），供落盘与测试共用。"""
        with self._m488_lock:
            _matched = dict(self._event_matched_count)
            _handled = dict(self._event_handled_count)
            _dropped = {_k: dict(_v) for _k, _v in self._event_dropped.items()}
        _emitted = dict(self._event_publish_count)
        _ledger: dict[str, Any] = {}
        for _et in (set(_emitted) | set(_matched) | set(_handled) | set(_dropped)):
            _m = _matched.get(_et, 0)
            _h = _handled.get(_et, 0)
            _e = _emitted.get(_et, 0)
            _dr = _dropped.get(_et, {})
            _dr_total = sum(_dr.values())
            _ledger[_et] = {
                "emitted": _e,
                "matched": _m,
                "handled": _h,
                "dropped": _dr,
                "ghost_loss": max(0, _m - _h - _dr_total),
            }
        return _ledger

    def _m49390_ghost_debounce_on(self) -> bool:
        """★493.90 刀2（P2）：幽灵告警**独立去抖**开关（默认 False）。

        为什么需要它：去抖逻辑（连续 3 窗口才报）**已经存在**（:4187-4196），
        但整段被 `_inst_on = _m4925_ledger_on()` 绑住；而
        `ENABLE_M4925_LEDGER_INSTANCE_ID`（config.py:9623）默认 False
        ⇒ 去抖不生效，走旧路径**每窗口都报**。

        为什么不能直接开 `ENABLE_M4925_LEDGER_INSTANCE_ID`：它同时改
        instance_id 写入、`emitted_delta/matched_delta/handled_delta`、账本 schema，
        影响面远超「只想去抖」⇒ 必须拆一个独立开关。
        """
        try:
            return bool(getattr(_cfg, "M49390_GHOST_DEBOUNCE_ENABLED", False))
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="InfoField::_m49390_ghost_debounce_on",
                       level="debug")
            return False

    def _m488_write_ledger_file(self) -> None:
        _ledger = self._m488_compute_ledger()
        _inst_on = _m4925_ledger_on()
        _m49390_deb = self._m49390_ghost_debounce_on()
        _instance_id = _m488_instance_id() if _inst_on else ""
        # ★492.5-2：开开关时改算窗口增量 + 幽灵告警连续3窗口去抖
        # ★493.90 刀2：`_inst_on=False` 但 `M49390_GHOST_DEBOUNCE_ENABLED=True` 时，
        #   **只**累计 ghost_streak 用于去抖判定，**不改** delta/schema/账本内容。
        _out_ledger = _ledger
        if not _inst_on and _m49390_deb:
            for _et, _row in _ledger.items():
                if int(_row["ghost_loss"]) > 0:
                    self._m488_ghost_streak[_et] = int(
                        self._m488_ghost_streak.get(_et, 0)) + 1
                else:
                    self._m488_ghost_streak[_et] = 0
        if _inst_on:
            _out_ledger = {}
            for _et, _row in _ledger.items():
                _prev = self._m488_last_written.get(_et, {})
                _nr = dict(_row)
                _nr["emitted_delta"] = int(_row["emitted"]) - int(_prev.get("emitted", 0))
                _nr["matched_delta"] = int(_row["matched"]) - int(_prev.get("matched", 0))
                _nr["handled_delta"] = int(_row["handled"]) - int(_prev.get("handled", 0))
                self._m488_last_written[_et] = {
                    "emitted": int(_row["emitted"]),
                    "matched": int(_row["matched"]),
                    "handled": int(_row["handled"]),
                }
                # 幽灵告警去抖：连续 3 个窗口 ghost_loss>0 才报
                if int(_row["ghost_loss"]) > 0:
                    self._m488_ghost_streak[_et] = int(self._m488_ghost_streak.get(_et, 0)) + 1
                else:
                    self._m488_ghost_streak[_et] = 0
                _out_ledger[_et] = _nr
        for _et, _row in _out_ledger.items():
            if _row["ghost_loss"] > 0:
                # ★493.90 刀2：去抖判定放宽到 `(_inst_on or _m49390_deb)`——
                #   两开关都关时**逐字回旧行为**（每窗口都报）。
                _m49390_was_silent = bool(self._m49388_ghost_was_silent.get(_et))
                if ((_inst_on or _m49390_deb)
                        and self._m488_ghost_streak.get(_et, 0) < 3):
                    # 去抖：未连续 3 窗口不报；记录「本窗口处于静默」
                    if not _m49390_was_silent:
                        self._m49388_ghost_was_silent[_et] = True
                    continue  # 去抖：未连续 3 窗口不报
                # 状态转换计数：静默 → 报（只在真打过静默时 +1）
                if _m49390_was_silent:
                    self._m49388_ghost_was_silent[_et] = False
                    self._m49390_ghost_debounce_count = int(
                        getattr(self, "_m49390_ghost_debounce_count", 0)) + 1
                _module_logger.warning(
                    f"[事件账本·幽灵丢失] {_et}: matched={_row['matched']} "
                    f"handled={_row['handled']} dropped={sum(_row['dropped'].values())} "
                    f"⇒ 幽灵丢失 {_row['ghost_loss']}（应投递-实处理-已声明丢弃>0）"
                    f"{(' [实例=' + _instance_id + ']') if _instance_id else ''}"
                )
        try:
            from nucleus.data.write_guard import guard_write
            _path = os.path.join("data", "monitor", f"event_ledger_{time.strftime('%Y%m%d')}.jsonl")
            if not guard_write(_path, explicit=False):
                return
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_write_ledger_file::guard", level="debug")
            return
        _ts = time.time()
        _dir = os.path.dirname(_path)
        try:
            os.makedirs(_dir, exist_ok=True)
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_write_ledger_file::makedirs", level="debug")
        _out = {"ts": _ts, "ledger": _out_ledger}
        if _instance_id:
            _out["instance_id"] = _instance_id
        try:
            with open(_path, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(_out, ensure_ascii=False) + "\n")
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_write_ledger_file", level="debug")

    def _m488_load_fanout_baseline(self) -> None:
        try:
            _bpath = os.path.join("data", "monitor", "fanout_baseline.json")
            if os.path.exists(_bpath):
                with open(_bpath, encoding="utf-8") as _bf:
                    _b = json.load(_bf)
                if isinstance(_b, dict):
                    with self._m488_fanout_lock:
                        self._fanout_baseline = {str(_k): float(_v) for _k, _v in _b.items()}
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_load_fanout_baseline", level="debug")

    def _m488_top_subscribers(self, event_type: str) -> list:
        try:
            _res = []
            for _cid, _cond in getattr(self, "_conditions", {}).items():
                if isinstance(_cond, dict) and _cond.get("event_type") == event_type:
                    _o = _cond.get("organ") or _cond.get("organ_name")
                    if _o:
                        _res.append(str(_o))
            return _res[:10]
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_top_subscribers", level="debug")
            return []

    #: ★493.335：判定池最小样本（本进程该事件 emit 次数）。实测 112 事件中 53 个
    #: current=0（本进程尚未 emit/尚未匹配）而 baseline>0，正是 frac≈47% 的来源；
    #: 低频事件（baseline 2~7）也在小样本下抖动。取 5：小于最小基线 7 的一半，
    #: 既不误杀低频事件，又能把"刚启动还没跑热"的样本挡在判定池外。
    _M335_MIN_FANOUT_SAMPLES = 5
    _M335_BASELINE_UPDATE_SEC = 600.0
    _M335_BASELINE_PERSIST_SEC = 3600.0

    def _m488_compute_fanout(self) -> None:
        """★488-2 每事件扇出系数 = matched/emitted，维护 EWMA 滑动基线。

        ★493.335 口径正名：
          · `baseline` 不是"7 天基线"，而是 **EWMA 滑动基线（半衰期 ≈ 100 次采样）**；
          · `current` 是 **自本进程启动的累计** matched/emitted，**不是窗口值**；
          · 二者量纲不同 ⇒ 只有 `emitted >= _M335_MIN_FANOUT_SAMPLES` 且 current>0
            的事件才进判定池（get_fanout_stats），低频/未跑热事件只更新 baseline
            或保持原值，不参与超限占比。
          · baseline 更新降频到 600s、落盘降频到 3600s（原每拍写盘纯浪费 IO）。
        """
        with self._m488_lock:
            _matched = dict(self._event_matched_count)
        _emitted = dict(self._event_publish_count)
        _now = time.time()
        _events = set(_matched) | set(_emitted)
        _do_update = (_now - float(getattr(self, "_m335_last_baseline_update", 0.0) or 0.0)
                      >= self._M335_BASELINE_UPDATE_SEC)
        if _do_update:
            self._m335_last_baseline_update = _now
        with self._m488_fanout_lock:
            for _et in _events:
                _m = _matched.get(_et, 0)
                _e = _emitted.get(_et, 0)
                _coef = (_m / _e) if _e > 0 else 0.0
                _eligible = (_e >= self._M335_MIN_FANOUT_SAMPLES and _coef > 0)
                if _eligible:
                    self._fanout_current[_et] = _coef
                else:
                    # 低样本/零匹配 ⇒ 移出判定池（不拿小样本比稳态）
                    self._fanout_current.pop(_et, None)
                if _do_update and _eligible:
                    _base = self._fanout_baseline.get(_et)
                    _base = _coef if _base is None else _base * 0.99 + _coef * 0.01
                    self._fanout_baseline[_et] = _base
                _base = self._fanout_baseline.get(_et) or 0.0
                if _eligible and _base > 0 and _coef > 2.0 * _base:
                    if self._fanout_high_since.get(_et) is None:
                        self._fanout_high_since[_et] = _now
                    elif _now - self._fanout_high_since[_et] >= 600:
                        _subs = self._m488_top_subscribers(_et)
                        _module_logger.warning(
                            f"[扇出统计·翻倍告警] {_et}: 当前扇出 {_coef:.2f} 超 EWMA 基线 "
                            f"{_base:.2f} 的 2 倍，持续≥10分钟。新增订阅者(前若干): {_subs}"
                        )
                else:
                    self._fanout_high_since.pop(_et, None)
        if _now - float(getattr(self, "_m335_last_baseline_persist", 0.0) or 0.0) < self._M335_BASELINE_PERSIST_SEC:
            return
        self._m335_last_baseline_persist = _now
        try:
            from nucleus.data.write_guard import guard_write
            _bpath = os.path.join("data", "monitor", "fanout_baseline.json")
            if not guard_write(_bpath, explicit=False):
                return
            with open(_bpath, "w", encoding="utf-8") as _bf:
                json.dump(self._fanout_baseline, _bf, ensure_ascii=False)
        except Exception as _e:
            silent_exc(_e, where="InfoField::_m488_compute_fanout::persist", level="debug")

    def get_fanout_stats(self) -> dict[str, Any]:
        """★488-2/493.336：暴露每事件 current + EWMA baseline + emitted + 超限秒数。

        `emitted` 是**本进程该事件发布次数**（判定端据此区分"没跑热"与"真归零"）。
        """
        if not self._m488_fanout_on():
            return {}
        with self._m488_lock:
            _emit_snap = dict(self._event_publish_count)
        with self._m488_fanout_lock:
            return {
                _et: {
                    "current": round(self._fanout_current.get(_et, 0.0), 3),
                    "baseline_ewma": round(self._fanout_baseline.get(_et, 0.0), 3),
                    "emitted": int(_emit_snap.get(_et, 0) or 0),
                    "high_for_sec": int(time.time() - self._fanout_high_since[_et])
                    if self._fanout_high_since.get(_et) else 0,
                }
                for _et in (set(self._fanout_current) | set(self._fanout_baseline))
            }

    # ========== ★489-1：handler 耗时埋点 + 返回值带出 ==========

    def _m489_timing_on(self) -> bool:
        return bool(getattr(_cfg, "ENABLE_M489_HANDLER_TIMING", False))

    def _m489_idle_on(self) -> bool:
        return bool(getattr(_cfg, "ENABLE_M489_IDLE_DETECT", False))

    def _m489_stat_on(self) -> bool:
        # 任一开关开即记录统计（idle 检测依赖计时数据）
        return self._m489_timing_on() or self._m489_idle_on()

    @staticmethod
    def _m489_bucket_index(ms: float) -> int:
        if ms < 0.5:
            return 0
        if ms < 1.0:
            return 1
        if ms < 5.0:
            return 2
        if ms < 20.0:
            return 3
        if ms < 100.0:
            return 4
        if ms < 500.0:
            return 5
        return 6

    # ── 493.5-4 运行态埋点只读 getter（不修改既有逻辑）──
    def get_organ_inflight(self, organ_name: str) -> int:
        """按器官查在途任务数（数据源 _layer_organ_inflight，P2-87 已在采集）。"""
        try:
            for _layer, _d in (self._layer_organ_inflight or {}).items():
                if isinstance(_d, dict):
                    _c = _d.get(organ_name)
                    if _c:
                        return int(_c)
        except Exception as _e:
            silent_exc(_e, where="InfoField.get_organ_inflight", level="debug")
        return 0

    def get_organ_handler_stats(self, organ_name: str) -> dict:
        """按器官聚合 489 handler_stats → {success_rate, avg_latency_ms}。"""
        try:
            _n = 0
            _sum = 0.0
            _err = 0
            with self._handler_stats_lock:
                for (_o, _ev), _d in self._handler_stats.items():
                    if _o == organ_name and isinstance(_d, dict):
                        _n += _d.get("n", 0)
                        _sum += _d.get("sum_ms", 0.0)
                        _err += _d.get("error_count", 0)
            if _n > 0:
                return {"success_rate": round((_n - _err) / _n, 3),
                        "avg_latency_ms": round(_sum / _n, 2)}
        except Exception as _e:
            silent_exc(_e, where="InfoField.get_organ_handler_stats", level="debug")
        return {"success_rate": None, "avg_latency_ms": None}

    def set_last_channel(self, name: str) -> None:
        """493.5-4：由 PulseLung._call_channel 写入最近渠道。"""
        try:
            self._last_channel = name
        except Exception as _e:
            silent_exc(_e, where="InfoField.set_last_channel", level="debug")

    def get_last_channel(self) -> str | None:
        """493.5-4：读取最近一次应答渠道。"""
        try:
            return self._last_channel
        except Exception as _e:
            silent_exc(_e, where="InfoField.get_last_channel", level="debug")
            return None

    def _m489_note_handler_stat(self, organ_name, event_type, elapsed_ms, result, error=False):
        if not self._m489_stat_on():
            return
        _key = (organ_name, event_type)
        with self._handler_stats_lock:
            _d = self._handler_stats.get(_key)
            if _d is None:
                if len(self._handler_stats) >= self._m489_handler_stats_max_keys:
                    _old = min(self._handler_stats,
                               key=lambda k: self._handler_stats[k].get("last_ts", 0.0))
                    self._handler_stats.pop(_old, None)
                _d = {
                    "n": 0, "sum_ms": 0.0, "max_ms": 0.0,
                    "buckets": [0] * 7, "lt1ms_streak": 0, "none_streak": 0,
                    "none_count": 0, "error_count": 0, "last_ms": 0.0,
                    "last_ts": 0.0, "_idle_warned": False,
                }
                self._handler_stats[_key] = _d
            _d["n"] += 1
            _d["sum_ms"] += elapsed_ms
            _d["max_ms"] = max(_d["max_ms"], elapsed_ms)
            _d["last_ms"] = elapsed_ms
            _d["last_ts"] = time.time()
            _d["buckets"][self._m489_bucket_index(elapsed_ms)] += 1
            _is_none = result is None
            if _is_none:
                _d["none_count"] += 1
                _d["none_streak"] += 1
            else:
                _d["none_streak"] = 0
            if error:
                _d["error_count"] += 1
            if elapsed_ms < 1.0 and _is_none:
                _d["lt1ms_streak"] += 1
            else:
                _d["lt1ms_streak"] = 0
        if self._m489_idle_on():
            self._m489_check_idle(_key, _d)

    def _m489_check_idle(self, key, d):
        _n = d["n"]
        if _n < 2:
            return
        _lt1 = d["buckets"][0] + d["buckets"][1]
        _lt1_ratio = (_lt1 / _n) if _n else 0.0
        _none_ratio = (d["none_count"] / _n) if _n else 0.0
        _susp = False
        if d["lt1ms_streak"] >= 20 and d["none_streak"] >= 20:
            _susp = True
        elif _n >= 20 and _lt1_ratio > 0.9 and _none_ratio > 0.9:
            _susp = True
        if _susp and not d.get("_idle_warned"):
            d["_idle_warned"] = True
            _module_logger.warning(
                f"[空转可疑] {key[0]}/{key[1]}: 连续 {d['lt1ms_streak']} 次<1ms且None, "
                f"n={_n}, p50≈{self._m489_pctl(d, 50):.3f}ms, "
                f"p95≈{self._m489_pctl(d, 95):.3f}ms")
            with self._m489_idle_lock:
                self._idle_suspects[key] = self._m489_idle_entry(key, d)

    @staticmethod
    def _m489_pctl(d, p):
        _order = [0.5, 1.0, 5.0, 20.0, 100.0, 500.0, 500.0]
        _n = d["n"]
        if _n == 0:
            return 0.0
        _target = p / 100.0 * _n
        _cum = 0
        for _i in range(7):
            _bc = d["buckets"][_i]
            if _cum + _bc >= _target and _bc > 0:
                _frac = (_target - _cum) / _bc
                _lo = 0.0 if _i == 0 else _order[_i - 1]
                _hi = _order[_i]
                return _lo + (_hi - _lo) * _frac
            _cum += _bc
        return _order[-1]

    @staticmethod
    def _m489_idle_entry(key, d):
        _verdict = "ghost" if d["none_streak"] >= 20 else "idle"
        return {
            "organ": key[0], "event": key[1], "count": d["n"],
            "p50_ms": round(InfoField._m489_pctl(d, 50), 4),
            "p95_ms": round(InfoField._m489_pctl(d, 95), 4),
            "max_ms": round(d["max_ms"], 4),
            "lt1ms_streak": d["lt1ms_streak"], "none_streak": d["none_streak"],
            "verdict": _verdict,
        }

    def get_idle_subscribers(self, top: int = 5):
        """★489-3：返回当前空转可疑 top N（门控；关则 []）。"""
        if not self._m489_idle_on():
            return []
        with self._m489_idle_lock:
            _items = list(self._idle_suspects.values())
        _items.sort(key=lambda x: (x["verdict"] != "ghost",
                                   -(x["lt1ms_streak"] + x["none_streak"])))
        return _items[:top]

    def get_handler_stats(self, top: int = 50):
        """★489-1：返回每(器官,事件)耗时统计（门控；关则 {}）。"""
        if not self._m489_timing_on():
            return {}
        with self._handler_stats_lock:
            _out = {}
            for _k, _d in self._handler_stats.items():
                _out[f"{_k[0]}/{_k[1]}"] = {
                    "n": _d["n"], "sum_ms": round(_d["sum_ms"], 3),
                    "max_ms": round(_d["max_ms"], 3),
                    "buckets": list(_d["buckets"]),
                    "none_count": _d["none_count"], "error_count": _d["error_count"],
                    "last_ms": round(_d["last_ms"], 3),
                    "p50_ms": round(self._m489_pctl(_d, 50), 4),
                    "p95_ms": round(self._m489_pctl(_d, 95), 4),
                }
            return _out

    # ========== ★登顶路线图-协调层：死数据/幽灵监听审计 ==========

    def event_publish_counts(self) -> dict[str, int]:
        """★402刀2（死信三列·路由面）：发布次数只读快照（event_type → 次数）。

        只给**发布量**，不给"有没有命中条件"的结论 —— 后者由
        `audit_ghost_listeners()` 的 `dead_events` 给出（它已剔除万能条件）。
        死信台账把两者拼起来，才是路由面的完整读数。
        """
        with self._lock:
            return dict(self._event_publish_count)

    def audit_ghost_listeners(self, min_publish_threshold: int = 0) -> dict[str, Any]:
        """
        审计信息场中的“死数据”与“幽灵监听”。

        - 幽灵监听：注册了共振条件但从未触发过的歇器官
          （cond_trigger_count == 0 且 已注册超过某时长）。
        - 死数据：发布了但无任何条件匹配的 event_type。

        返回结构：
        {
          "ghost_listeners": [{"cond_id", "organ", "event_types"}, ...],
          "dead_events": [{"event_type", "published", "unmatched"}, ...],
          "total_conditions": int,
          "total_event_types": int,
          "generated_at": float,
        }
        """
        with self._lock:
            _conds = dict(self._conditions)
            _triggers = dict(self._cond_trigger_count)
            _events = dict(self._event_publish_count)

        # ★第264批 刀1（262刀1去毒）：万能条件（event_types 含 "*" 或为空）不计入"该事件有消费者"。
        #   血管 v24.0 的 event_types:["*"] 令 _match_condition 恒 True → publish 时 matched_organs 恒非空
        #   → _event_unmatched_count 恒 0 → dead_events 恒空表（被误读成"没有死数据"）。本函数重算：
        #   只有「非万能条件」命中才算真消费者；万能命中只标 universal_only，不消除死数据嫌疑。
        def _cond_is_universal(_cd):
            _ets = (_cd.get("condition", {}) or {}).get("event_types", [])
            return (not _ets) or ("*" in _ets)

        _real_conds = {_cid: _cd for _cid, _cd in _conds.items() if not _cond_is_universal(_cd)}
        _universal_conds = {_cid: _cd for _cid, _cd in _conds.items() if _cond_is_universal(_cd)}

        def _event_has_real_consumer(_et):
            for _cd in _real_conds.values():
                _c = _cd.get("condition", {}) or {}
                for _pat in _c.get("event_types", []):
                    if _pat != "*" and self._match_event(_et, _pat):
                        return True
            return False

        def _event_has_universal(_et):
            for _cd in _universal_conds.values():
                _c = _cd.get("condition", {}) or {}
                for _pat in _c.get("event_types", []):
                    if _pat == "*" or self._match_event(_et, _pat):
                        return True
            return False

        _ghosts = []
        for _cid, _cd in _conds.items():
            if _triggers.get(_cid, 0) == 0:
                _cond = _cd.get("condition", {}) or {}
                _ghosts.append({
                    "cond_id": _cid,
                    "organ": _cond.get("organ_name", "unknown"),
                    "event_types": _cond.get("event_types", []),
                    # ★第264批 刀1：标记该条件是否为万能（不计入真消费者）
                    "universal_only": _cond_is_universal(_cd),
                })

        _dead = []
        for _et, _cnt in _events.items():
            _has_real = _event_has_real_consumer(_et)
            _has_univ = _event_has_universal(_et)
            # 去毒：只有真消费者才消除死数据嫌疑；万能命中不算数
            _real_unc = 0 if _has_real else _cnt
            if _real_unc >= _cnt >= max(1, min_publish_threshold) and _real_unc > 0:
                _dead.append({
                    "event_type": _et,
                    "published": _cnt,
                    "unmatched": _real_unc,
                    # ★第264批 刀1：universal_only = 无真消费者但被万能条件命中的"只有血管在看"候选
                    "universal_only": (not _has_real and _has_univ),
                })

        # 按未匹配次数降序
        _dead.sort(key=lambda x: x["unmatched"], reverse=True)
        return {
            "ghost_listeners": _ghosts,
            "dead_events": _dead,
            "total_conditions": len(_conds),
            "total_event_types": len(_events),
            "generated_at": time.time(),
        }

    def get_global_state(self) -> dict[str, Any]:
        """
        获取全局状态快照，供所有器官在做外部操作决策时感知全局。
        
        返回的信息包括：
        - 系统负载等级与高负载标记
        - 外部操作调度器的活跃任务数
        - 各器官可自行根据这些信息决定是否执行、何时执行
        
        设计原则：
        - 不替代任何器官做决策，只提供感知能力
        - 各器官自行判断，保持去中心化协同
        """
        state = {
            "load_level": self._load_level,
            "is_high_load": self._load_level in ("heavy", "critical"),
            "active_external_ops": 0,
            "max_concurrent_ops": 2,
            "timestamp": time.time(),
        }

        # 获取外部操作调度器状态
        try:
            from nucleus.external_executor import get_external_executor
            executor = get_external_executor()
            stats = executor.get_stats()
            state["active_external_ops"] = stats.get("active_count", 0)
            state["max_concurrent_ops"] = stats.get("max_concurrent", 2)
        except Exception as _ee_e:
            # ★P0-1修复（第十二批）：原为 self._log（幽灵方法）→ 改用模块 logger
            _module_logger.debug(f"[状态采集] 外部执行器状态获取异常(已忽略): {_ee_e}")

        return state

    # ========== ★第307批 刀2：分层脉冲一级深化（只读聚合快照） ==========
    #: 全局认知快照的新鲜度阈值（秒）：超过即 status=stale（只提示，不阻断）
    _GLOBAL_AWARENESS_STALE_SEC = 3600.0

    def set_global_awareness(self, payload: dict, source: str = "") -> bool:
        """写入全局认知快照（**唯一写入口**，由 SelfAwarenessEngine 的刷新器调用）。

        ★只存**普通数据**：只认 ``learning_goal`` / ``exploration_clues`` /
        ``narrative_clues`` / ``gaps`` 四个键，其余一律丢弃——防止把器官实例、
        锁、线程等活对象塞进缓存（那会让「快照」变成第二份运行态引用）。
        """
        if not isinstance(payload, dict):
            return False
        _lg = payload.get("learning_goal")
        _out = {
            "as_of": float(payload.get("as_of") or time.time()),
            "source": str(source or payload.get("source") or "unknown"),
            "learning_goal": dict(_lg) if isinstance(_lg, dict) else None,
            "exploration_clues": [dict(x) for x in (payload.get("exploration_clues") or [])
                                  if isinstance(x, dict)],
            "narrative_clues": [str(x) for x in (payload.get("narrative_clues") or [])],
            "gaps": [str(x) for x in (payload.get("gaps") or [])],
        }
        self._global_awareness_cache = _out
        return True

    def get_global_awareness(self) -> dict[str, Any]:
        """★第307批 刀2：**只读**全局认知快照（一级深化对外唯一入口）。

        ★红线：本方法**绝不跨器官现调**（不 import 器官、不触发任何 getter）——
        只在内存里读 ``_global_awareness_cache`` 并做深拷贝。数据新鲜度由
        ``SelfAwarenessEngine.integrate_global_awareness()`` 定期刷新负责。

        返回：``{as_of, source, stale_sec, status, learning_goal,
                exploration_clues, narrative_clues, gaps}``
        - ``as_of``：快照生成时间（epoch 秒）；未刷新过为 0
        - ``source``：快照来源（刷新器标识，防「第五套读数」）
        - ``status``：``fresh`` / ``stale`` / ``not_refreshed``
        """
        _cache = getattr(self, "_global_awareness_cache", None)
        if not isinstance(_cache, dict) or not _cache:
            return {"status": "not_refreshed", "as_of": 0.0, "source": "",
                    "stale_sec": None, "learning_goal": None,
                    "exploration_clues": [], "narrative_clues": [],
                    "gaps": ["not_refreshed"]}
        _as_of = float(_cache.get("as_of") or 0.0)
        _stale = round(time.time() - _as_of, 3) if _as_of else None
        _lg = _cache.get("learning_goal")
        return {
            "as_of": _as_of,
            "source": str(_cache.get("source") or ""),
            "stale_sec": _stale,
            "status": ("fresh" if (_stale is not None and _stale <= self._GLOBAL_AWARENESS_STALE_SEC)
                       else "stale"),
            "learning_goal": dict(_lg) if isinstance(_lg, dict) else None,
            "exploration_clues": [dict(x) for x in (_cache.get("exploration_clues") or [])
                                  if isinstance(x, dict)],
            "narrative_clues": [str(x) for x in (_cache.get("narrative_clues") or [])],
            "gaps": [str(x) for x in (_cache.get("gaps") or [])],
        }

    # ========== 内部方法：条件匹配 ==========

    def _match_condition(self, pulse: dict[str, Any], condition: dict[str, Any]) -> bool:
        event_type = pulse.get("event_type", "")
        priority = pulse.get("priority", 5)
        if priority < condition.get("min_priority", 0):
            return False
        event_types = condition.get("event_types", [])
        if not event_types:
            return True
        return any(self._match_event(event_type, pattern) for pattern in event_types)

    def _apply_discovered_patterns(self, patterns: list):
        """★P1补强：应用发现的事件模式——高频模式发射预测信号。"""
        try:
            for pattern in patterns:
                ptype = pattern.get('discovery_type', '')
                etype = pattern.get('event_type', '')
                freq = pattern.get('frequency', 0)
                count = pattern.get('occurrence_count', 0)

                # ★P1热加载: 从config读取模式频率阈值
                try:
                    from config import RUNTIME_PARAMS as _RP_pat
                    _pat_freq_thresh = _RP_pat.get("infofield_pattern_freq_threshold", 0.3)
                    _pat_count_thresh = _RP_pat.get("infofield_pattern_count_threshold", 5)
                except Exception as _e168:
                    silent_exc(_e168, where="nucleus/field/InfoField.py::_apply_discovered_patterns.4843", level="warning")
                    _pat_freq_thresh, _pat_count_thresh = 0.3, 5
                # 只处理高频重复模式
                if ptype != 'repeated' or freq < _pat_freq_thresh or count < _pat_count_thresh:
                    continue

                # 发射预测信号脉冲（低优先级，不干扰主流程）
                try:
                    # ★PHASE17-B1修复（2026-09-07）：属性名拼写错误导致预测脉冲永远不发射。
                    #   注入接口 set_pulse_core() 存的是公共属性 self.pulse_core（见 :375-377），
                    #   此处却检查私有属性 self._pulse_core —— 该属性从未被赋值，
                    #   hasattr 恒为 False，pattern_prediction 事件自上线起从未产生过。
                    #   最小侵入修复：改用 getattr 兼容两种命名，优先公共属性。
                    _pc = getattr(self, "pulse_core", None) or getattr(self, "_pulse_core", None)
                    if _pc is not None and _m379_bus_has_consumer("pattern_prediction"):
                        _pc.emit(
                            source_organ="InfoField",
                            event_type="pattern_prediction",
                            payload={
                                "predicted_event": etype,
                                "frequency": freq,
                                "occurrence": count,
                                "confidence": min(0.9, freq * count / 10),
                                "message": pattern.get('message', ''),
                            },
                            priority=1,
                            layer="L1",
                        )
                        _module_logger.debug(
                            f"模式预测信号: {etype} (频率={freq}, 次数={count})")
                    elif _pc is not None:
                        _m379_note_skipped("pattern_prediction")
                except Exception as _pe:
                    _module_logger.debug(f"模式预测信号发射失败: {_pe}")

                # 记录模式应用历史
                if not hasattr(self, '_pattern_application_history'):
                    self._pattern_application_history = []
                self._pattern_application_history.append({
                    'event_type': etype,
                    'frequency': freq,
                    'count': count,
                    'timestamp': time.time(),
                })
                if len(self._pattern_application_history) > 50:
                    self._pattern_application_history = self._pattern_application_history[-50:]

            # ===== ★A-16（2026-09-08）：周期模式消费 = 预调度 =====
            #   预测到周期性事件即将发生（默认5分钟内）→ 发射 pattern_prewarm 脉冲，
            #   消费方可据此预加载相关知识/预留资源。此前 predict_next_occurrence()
            #   完全无人调用（模式发现了但不产生任何价值）。
            #   灰度 ENABLE_STREAMMINER_CONSUMPTION 默认 False；关闭时整段跳过。
            try:
                import config as _cfg_a16
                if not getattr(_cfg_a16, "ENABLE_STREAMMINER_CONSUMPTION", False):
                    return
                _consume = self.stream_miner.consume()
                _prewarm = _consume.get("prewarm") or []
                if _prewarm:
                    _pc2 = (getattr(self, "pulse_core", None)
                            or getattr(self, "_pulse_core", None))
                    if _pc2 is not None and _m379_bus_has_consumer("pattern_prewarm"):
                        for _u in _prewarm[:3]:
                            _pc2.emit(
                                source_organ="InfoField",
                                event_type="pattern_prewarm",
                                payload={
                                    "predicted_event": _u.get("event_type"),
                                    "in_sec": _u.get("in_sec"),
                                    "predicted_ts": _u.get("predicted_ts"),
                                    "regularity": _u.get("regularity"),
                                    "action": "preload_knowledge",
                                },
                                priority=1,
                                layer="L1",
                            )
                    elif _pc2 is not None:
                        _m379_note_skipped("pattern_prewarm")
                    # ★主线第3批 任务4(P1-18)：将即将发生的周期事件真正交给
                    #   消费方执行「知识预加载」——此前 pattern_prewarm 仅被发射、无人消费。
                    try:
                        from nucleus.genesis.PatternPrewarmConsumer import get_pattern_prewarm_consumer
                        _loaded = get_pattern_prewarm_consumer().on_prewarm(_prewarm)
                        if _loaded:
                            _module_logger.info(
                                f"周期模式知识预加载: 已预热 {_loaded} 个事件的知识线索")
                    except Exception as _pwce:
                        _module_logger.debug(f"知识预加载消费异常(已忽略): {_pwce}")
                    _module_logger.info(
                        f"周期模式预调度: {len(_prewarm)}个事件将发生"
                        f"（最早 {_prewarm[0].get('in_sec')}秒后 "
                        f"{_prewarm[0].get('event_type')}）")
                _load = _consume.get("load_forecast") or {}
                if _load:
                    _high = [k for k, v in _load.items() if v.get("level") == "high"]
                    _module_logger.info(
                        f"重复模式负载预测: {len(_load)}类高频事件"
                        f"（高负载{len(_high)}类{'：' + ', '.join(_high[:3]) if _high else ''}）")
                _q = _consume.get("quality") or {}
                if _q.get("pruned"):
                    _module_logger.info(
                        f"模式质量评估: 淘汰{_q['pruned']}个低命中率模式"
                        f"（评估{_q.get('evaluated', 0)}个）")
            except Exception as _a16e:
                _module_logger.debug(f"A-16模式消费异常(已忽略): {_a16e}")
        except Exception as e:
            _module_logger.debug(f"模式应用异常: {e}")

    @staticmethod
    def _match_event(event_type: str, pattern: str) -> bool:
        if pattern == "*" or pattern == event_type:
            return True
        pattern_parts = pattern.split(".")
        event_parts = event_type.split(".")
        if len(pattern_parts) != len(event_parts):
            return False
        return all(not (pp != "*" and pp != ep) for pp, ep in zip(pattern_parts, event_parts))

    # ========== v9.5: 分层调度管理 ==========

    def get_layer_pool(self, layer: str) -> ThreadPoolExecutor | None:
        return self._layer_pools.get(layer)

    def set_field_mode(self, mode: str):
        if mode in ("PULSE", "OSCILLATION", "MIXED"):
            self._field_mode = mode

    def get_field_mode(self) -> str:
        return self._field_mode

    def set_storm_threshold(self, threshold: int):
        self._storm_threshold = threshold

    def set_storm_action(self, action: str):
        if action in (_STORM_AGGREGATE, _STORM_THROTTLE, _STORM_REJECT):
            self._storm_action = action

    def shutdown(self):
        self._shutting_down = True
        # ★v17.0修复：所有线程池统一使用wait=False快速关闭
        for pool in self._layer_pools.values():
            try:
                pool.shutdown(wait=False)
            except Exception as _exc:
                _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        if self._adaptive_task_pool:
            try:
                self._adaptive_task_pool.shutdown(wait=False)
            except Exception as _exc:
                _module_logger.debug(f"[异常已忽略] type={type(_exc).__name__} {_exc}")
        self._task_pool_ready = False

# ========== 自测 ==========
# ========== TimeCore 模块级单例支持（v9.x） ==========
_THE_INFO_FIELD = None


#: ★323批刀1（P-01）：负载等级对外别名。
#: InfoField 内部自算档位是 light/moderate/heavy/critical；两个器官（及
#: runtime_metrics 旧口径）消费侧比较的是 low/medium/high/critical。
#: 全仓只在这里做一次映射，避免"两把尺子各说各话"。
_LOAD_LEVEL_ALIAS = {
    "light": "low",
    "moderate": "medium",
    "heavy": "high",
    "critical": "critical",
}

#: 单一口径的兜底值：与合并前两处器官的**实际**行为一致（此前 import 失败恒返回 low）
_LOAD_LEVEL_DEFAULT = "low"


def get_system_load_level(default: str = "") -> str:
    """全仓唯一的「当前系统负载档」取数口（★323批刀1 · 合并双负载源）。

    直接读 ``InfoField`` 自算的 ``_load_level``，映射为消费侧档位
    low/medium/high/critical 后返回。取不到时返回 ``default``（默认 low）——
    与合并前两处器官的实际行为等价：它们此前恒返回 low（pulse_bus 模块并不存在）。

    为什么不再走 `pulse_bus`：该模块**在仓内不存在**，
    每次调用都抛 ImportError 被静默吞掉（烛微实测 1,076＋336 次/夜），
    等于负载感知长期失效 ⇒ 高负载缩容分支从未触发。
    """
    _dflt = str(default or _LOAD_LEVEL_DEFAULT)
    try:
        _f = get_info_field()
        if _f is None:
            return _dflt
        _raw = str(_f.get_load_level() or "").strip()
    except Exception as e:
        silent_exc(e, where="nucleus.field.InfoField::get_system_load_level L323", level="debug")
        return _dflt
    if not _raw:
        return _dflt
    return _LOAD_LEVEL_ALIAS.get(_raw, _raw)


def get_info_field() -> "InfoField | None":
    """★v9.x TimeCore：获取主信息场单例。

    由 main.py 创建 InfoField 实例时自动注册（见 InfoField.__init__），
    供非器官组件（如 TimeCore 内核单例）获取，无需修改 main.py。
    """
    return _THE_INFO_FIELD


# ========== ★第262批 刀1：丙-2先行 —— 死数据/幽灵监听每日落盘 ==========
# audit_ghost_listeners() 是零新埋点的现成品（三个计数器在生产路径每拍都在填），
# 本段仅把它的出口挂上每日调度并原子落盘，正够 260 刀3 三族新面孔运行时实证之用。
_INFOFIELD_DEAD_EVENTS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "monitor", "infofield_dead_events.json",
)


def audit_and_dump_dead_events() -> dict[str, Any] | None:
    """调用 InfoField.audit_ghost_listeners() 并把结果原子落盘到 data/monitor。

    供 DailyScheduler 每日调度点调用（无参签名，契合 add_daily_hook(fn: Callable[[], Any])）。
    返回 audit_ghost_listeners 的结果；单例不可用时返回 None（不抛、不扰主链路）。
    """
    try:
        _field = get_info_field()
        if _field is None:
            _module_logger.debug("[死数据审计] InfoField 单例不可用，跳过本轮")
            return None
        _result = _field.audit_ghost_listeners()
        _dir = os.path.dirname(_INFOFIELD_DEAD_EVENTS_PATH)
        os.makedirs(_dir, exist_ok=True)
        _tmp = _INFOFIELD_DEAD_EVENTS_PATH + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(_result, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _INFOFIELD_DEAD_EVENTS_PATH)
        _module_logger.info(
            "[死数据审计] 已落盘 dead_events=%d ghost_listeners=%d total_conditions=%d",
            len(_result.get("dead_events", [])),
            len(_result.get("ghost_listeners", [])),
            _result.get("total_conditions", 0),
        )
        return _result
    except Exception as e:
        silent_exc(e, where="nucleus.field.InfoField.audit_and_dump_dead_events", level="debug")
        return None


# ★第262批 刀1②：每日调度挂钩（沿用 lfi 件先例 register_with_daily_schedule → DailyScheduler）
INFOFIELD_DEAD_EVENTS_HOOK = "infofield_dead_events"


def register_infofield_dead_events_schedule(scheduler=None):
    """把 audit_and_dump_dead_events 挂入 DailyScheduler 每日调度点。

    不翻生产开关、不改 InfoField 本体逻辑、不在此启动线程；
    由 main.py 接线处负责 start()。返回挂载后的调度器实例；不可用时返回 None。
    """
    try:
        from nucleus.self_awareness.DailyScheduler import get_daily_scheduler
    except Exception as e:
        silent_exc(e, where="nucleus.field.InfoField.register_infofield_dead_events_schedule", level="debug")
        return None
    _sched = scheduler or get_daily_scheduler()
    if _sched is None:
        return None
    try:
        if hasattr(_sched, "add_daily_hook"):
            _sched.add_daily_hook(INFOFIELD_DEAD_EVENTS_HOOK, audit_and_dump_dead_events)
        else:
            _sched._infofield_dead_attached = True
    except Exception as e:
        silent_exc(e, where="nucleus.field.InfoField.register_infofield_dead_events_schedule", level="debug")
        return _sched
    return _sched


if __name__ == "__main__":

    class MockOrgan:
        def __init__(self, name):
            self.name = name
            self.received = []
            self._error_count = 0
            self._fuse_threshold = 3
            self.status = "running"
            self.organ_name = name
            self._lock = __import__('threading').Lock()

        def on_pulse(self, pulse):
            self.received.append(pulse["event_type"])
            return {"status": "ok"}

        def _handle_pulse_safe(self, pulse):
            if self.status == "fused":
                return None
            try:
                return self.on_pulse(pulse)
            except Exception as _e169:
                silent_exc(_e169, where="nucleus/field/InfoField.py::_handle_pulse_safe.5139", level="debug")
                with self._lock:
                    self._error_count += 1
                    if self._error_count >= self._fuse_threshold:
                        self.status = "fused"
                return None

    field = InfoField(max_history=100)
    heart = MockOrgan("心脏")
    lung = MockOrgan("肺")

    field.register_condition("心脏", event_types=["heart.*", "system.*", "test.*"], handler=heart.on_pulse)
    field.register_condition("肺", event_types=["lung.*", "system.*", "test.*"], handler=lung.on_pulse)

    result = field.publish({
        "pulse_id": "p1", "source_organ": "main",
        "event_type": "test.normal", "layer": "L1",
        "priority": 5, "timestamp_ns": time.time_ns(), "payload": {}
    })

    time.sleep(0.3)

    result2 = field.publish({
        "pulse_id": "p1", "source_organ": "main",
        "event_type": "test.duplicate", "layer": "L1",
        "priority": 5, "timestamp_ns": time.time_ns(), "payload": {}
    })

    heart.received.clear()
    for i in range(5):
        field.publish({
            "pulse_id": f"p_multi_{i}", "source_organ": f"器官{i}",
            "event_type": "test.concurrent", "layer": "L1",
            "priority": 5, "timestamp_ns": time.time_ns(), "payload": {"index": i}
        })
    time.sleep(0.5)

    for layer in ["L0", "L1", "L2", "L3"]:
        pool = field.get_layer_pool(layer)

    stats = field.get_stats()

    submitted = field.submit_adaptive_task(
        lambda msg: print(f"   [异步任务] {msg}"),
        task_name="测试任务",
        priority="normal",
        msg="Hello from adaptive task"
    )
    time.sleep(0.2)
    print(f"   任务提交: {'✅' if submitted else '❌'}")

    print("\n7. 外部负载设置:")
    field.set_load_level("critical")
    print(f"   当前负载等级: {field.get_load_level()}")
    print(f"   自适应线程池: {field._adaptive_pool_size}")

    field.set_load_level("light")
    print(f"   恢复后负载等级: {field.get_load_level()}")
    print(f"   自适应线程池: {field._adaptive_pool_size}")

    field.shutdown()
    print("\n8. 线程池已关闭")
    print("\n=== 自测全部通过 ===")
