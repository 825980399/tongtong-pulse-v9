# -*- coding: utf-8 -*-
"""
runtime_metrics.py —— 运行时指标

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 框架运行时性能指标采集与统计
机制: 基于RuntimeMetrics类实现，包含10个核心方法
定位: 监控层
"""

import logging
import os
import queue
import sys
import threading
import time
import traceback
from collections import deque
from typing import Any

from config import TIMEOUT_CONFIG
from nucleus._silent_except import silent_exc  # 主线第78批 T2：静默异常可见化
from nucleus.logging.sanitizer import sanitize

#: ★418刀3①：锁等待均值的时间窗（秒）。120s ≈ 4 个采样周期，
#:   短到不会被半小时前的尖峰污染，长到在低流量下仍有样本。
_M418_LOCK_WAIT_WINDOW_SEC = 120.0
_M418_LOCK_WAIT_MAXLEN = 2000


def _m418_lock_window_on() -> bool:
    """`ENABLE_M418_LOCK_WAIT_WINDOW`（缺省 True；关掉逐字回旧公式）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M418_LOCK_WAIT_WINDOW", True))
    except Exception as e:
        silent_exc(e, "runtime_metrics.py:_m418_lock_window_on", level="debug")
        return True


def _m418_lock_window_avg(waits, stamps, now) -> tuple:
    """时间窗内的锁等待均值与样本数，返回 `(avg_ms, samples)`。

    三条口径：
      · 只统计 `now - window` 之后的样本（**按时间老化**，不按条数）；
      · 样本**含 0 值** —— 分母是「这段时间里发生过多少次发布」；
      · 窗口内没有样本 ⇒ `(0.0, 0)`，并把 0 样本这件事交给调用方展示
        （不许把「没样本」写成「等待为 0」，但也不许让它继续报旧峰值）。
    """
    if waits is None or stamps is None:
        return 0.0, 0
    try:
        _n = min(len(waits), len(stamps))
    except Exception as _e:                      # pragma: no cover - 防御
        silent_exc(_e, where="nucleus.runtime_metrics::_m418_lock_window_avg", level="debug")
        return 0.0, 0
    if not _n:
        return 0.0, 0
    _lo = float(now) - _M418_LOCK_WAIT_WINDOW_SEC
    _sum, _cnt = 0.0, 0
    try:
        _w = list(waits)[-_n:]
        _t = list(stamps)[-_n:]
        for _i in range(_n):
            if float(_t[_i]) >= _lo:
                _sum += float(_w[_i])
                _cnt += 1
    except Exception as e:
        silent_exc(e, "runtime_metrics.py:_m418_lock_window_avg", level="debug")
        return 0.0, 0
    if not _cnt:
        return 0.0, 0
    return round(_sum / _cnt, 3), _cnt


class RuntimeMetrics:
    """运行时指标采集器（零阻塞异步聚合）。

    ★主线B（可观测性与运维）增强：
      - B1：pulse_avg_ms 从「累计加权平均」改为「滑动窗口平均」，避免长时间
        运行后新样本权重趋近 0 导致指标「冻结」（累计 count 越来越大，
        单个新样本对平均值的贡献 → 0，无法反映近期状态）。
      - B2：新增时间序列环形缓冲（_history deque），按采样间隔记录指标快照，
        供健康面板展示历史趋势、供自适应调度看近期变化。
      - B3：新增告警阈值联动——pulse_errors 突增 / lock_wait 过高 /
        queue_depth 过深时，主动写 WARNING/ERROR 告警日志并记入快照。
    """

    def __init__(self):
        self._queue: queue.Queue = queue.Queue(maxsize=5000)
        self._lock = threading.Lock()
        self._metrics: dict[str, Any] = {
            "pulse_count": 0,
            "pulse_errors": 0,
            "pulse_avg_ms": 0.0,
            "pulse_max_ms": 0.0,
            "lock_wait_total_ms": 0.0,
            "lock_wait_count": 0,
            "queue_max_depth": 0,
            "thread_count": 0,
            "reentry_count": 0,
            "error_snapshots": [],
            # ★B3：最近告警（含触发时间/类型/阈值/实际值），供面板展示
            "alerts": [],
        }
        self._max_snapshots = 20
        self._running = False
        self._thread: threading.Thread | None = None
        # ★B3：最近一次瞬时队列深度（区别于 queue_max_depth 的峰值），
        #   用于告警判断——峰值不会下降，若用峰值做阈值会「一旦超阈值就持续告警」。
        self._last_queue_depth = 0
        # ★B156-5 票④：该瞬时值的真实采样时刻；陈旧锁存检测（值久未刷新即视为陈旧）。
        self._last_queue_depth_at = 0.0
        # ★主线第78批 T1：队列深度趋势窗口（每采样点记录一次瞬时深度，供趋势告警）
        self._queue_depth_window: list = []
        self._queue_depth_window_max = 12
        # ★主线第78批 T3：内存占用趋势窗口（每采样点记录一次 mem_percent，供趋势/高水位告警）
        self._mem_percent_window: list = []
        self._mem_percent_window_max = 12
        # ★主线第78批 T3：内存高水位阈值（>=80% 触发告警，呼应任务书验收<80%）
        self._mem_percent_alert = 80.0
        self._mem_percent_trend_delta = 10.0  # 窗口内涨幅>=10pct 且逼近阈值即趋势告警

        # ===== ★B1：滑动窗口平均（deque maxlen，只保留近期样本）=====
        # 累计平均 bug：pulse_count 单调递增，长时间运行后新样本权重→0。
        # 改为只保留最近 N 个脉冲耗时，pulse_avg_ms 反映「近期」而非「累计」。
        self._pulse_durations: deque = deque(maxlen=500)  # 最近 500 次脉冲耗时
        # ★418刀3①：条数窗 → 时间窗；样本含 0 值。
        self._lock_waits: deque = deque(maxlen=_M418_LOCK_WAIT_MAXLEN)
        self._lock_wait_ts: deque = deque(maxlen=_M418_LOCK_WAIT_MAXLEN)

        # ===== ★B2：时间序列环形缓冲（供历史趋势展示）=====
        self._history: deque = deque(maxlen=720)  # 默认保留 720 个采样点
        self._sample_interval = 5.0               # 每 5 秒采样一次（可配）
        self._last_sample_at = 0.0

        # ===== ★B3：告警阈值（走 config 可配，这里设默认值）=====
        self._alert_thresholds = {
            "pulse_errors_per_sample": 3,   # 单个采样周期内错误数 ≥3 → 告警
            "lock_wait_avg_ms": 50.0,       # 平均锁等待 ≥50ms → 告警
            "queue_max_depth": 1000,        # 队列峰值深度 ≥1000 → 告警
        }
        self._max_alerts = 20               # 最近告警保留条数
        self._last_alert_at = 0.0           # 告警去抖时间戳
        self._alert_cooldown = 30.0         # 告警冷却（秒），避免刷屏
        # ★B156-5 票④：队列深度告警去重状态（上次告警值/时刻）
        self._queue_alert_last_depth = None
        self._queue_alert_last_at = 0.0
        # ★427刀4：ramp 期与稳态的分界。进程启动后前 10 分钟在加载组件/建索引，
        #   RSS 是**台阶式上涨**，与泄漏无关；把这段算进"泄漏率"就是 1815MB/min
        #   那个假读数的来源。`_created_at` 只在本对象创建时取一次。
        self._created_at = time.time()
        self._m427_rss_at_10min: float | None = None
        # ★433刀4：基线的**采样时刻**必须与基线值同源存下 —— 原实现只存值，
        #   每拍用 deque 里"当前第一个 ≥ ramp 的点"重算，老样本被挤出后该点
        #   一路后滑 ⇒ 基线越来越高、斜率窗口从 10min 拉到 61.8min。
        self._m427_rss_at_10min_ts: float | None = None

    def start(self):
        """启动聚合线程。"""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._aggregate_loop, daemon=True, name="RuntimeMetricsAggregator"
        )
        self._thread.start()

    def stop(self):
        self._running = False

    def record_pulse(self, duration_ms: float, lock_wait_ms: float = 0.0, queue_depth: int = 0):
        """记录一次脉冲处理（无锁投递，不阻塞主链路）。"""
        try:
            self._queue.put_nowait(("pulse", duration_ms, lock_wait_ms, queue_depth))
        except queue.Full as _se:
            silent_exc(_se, "runtime_metrics.py:101", level="debug")

    def record_error(self, pulse_type: str, error: str, traceback_text: str, lock_held: bool = False):
        """记录异常现场快照（脉冲类型 + 错误 + 调用栈 + 锁状态）。"""
        try:
            self._queue.put_nowait(("error", pulse_type, error, traceback_text, lock_held))
        except queue.Full as _se:
            silent_exc(_se, "runtime_metrics.py:108", level="debug")

    def record_reentry(self, task_name: str):
        """记录周期任务重入触发。"""
        try:
            self._queue.put_nowait(("reentry", task_name))
        except queue.Full as _se:
            silent_exc(_se, "runtime_metrics.py:115", level="debug")

    def _aggregate_loop(self):
        """独立聚合线程：批量消费队列，更新指标（避免主链路被埋点拖慢）。"""
        while self._running:
            try:
                _item = self._queue.get(timeout=TIMEOUT_CONFIG['queue_get'])
            except queue.Empty:
                # 队列空时仍推进时间序列采样（保证低流量下也有趋势点）
                self._maybe_sample_history()
                continue
            _kind = _item[0]
            with self._lock:
                if _kind == "pulse":
                    _, _dur, _lock_wait, _depth = _item
                    self._metrics["pulse_count"] += 1
                    # ★B1：滑动窗口平均（只保留最近 N 个样本，反映近期状态）
                    self._pulse_durations.append(_dur)
                    self._metrics["pulse_avg_ms"] = round(
                        sum(self._pulse_durations) / len(self._pulse_durations), 3
                    )
                    self._metrics["pulse_max_ms"] = max(self._metrics["pulse_max_ms"], _dur)
                    # ★418刀3①：样本**含 0 值**，并带上采样时刻。
                    #   只收非 0（旧行为）会让「平均等待」变成「发生过等待的那些次的
                    #   平均」—— 系统越空闲、报出来的均值越高，方向反了。
                    if _lock_wait > 0:
                        self._metrics["lock_wait_total_ms"] += _lock_wait
                        self._metrics["lock_wait_count"] += 1
                    if _m418_lock_window_on():
                        self._lock_waits.append(float(_lock_wait))
                        self._lock_wait_ts.append(time.time())
                    elif _lock_wait > 0:
                        self._lock_waits.append(_lock_wait)
                    self._metrics["queue_max_depth"] = max(self._metrics["queue_max_depth"], _depth)
                    self._last_queue_depth = _depth
                    self._last_queue_depth_at = time.time()  # ★B156-5 票④：记录真实采样时刻
                    self._metrics["thread_count"] = threading.active_count()
                elif _kind == "error":
                    _, _ptype, _err, _tb, _lock_held = _item
                    self._metrics["pulse_errors"] += 1
                    _snap = {
                        "pulse_type": _ptype,
                        "error": _err[:200],
                        "traceback": _tb[:1500],
                        "lock_held": _lock_held,
                        "thread_count": threading.active_count(),
                        "timestamp": time.time(),
                    }
                    self._metrics["error_snapshots"].append(_snap)
                    if len(self._metrics["error_snapshots"]) > self._max_snapshots:
                        self._metrics["error_snapshots"] = self._metrics["error_snapshots"][-self._max_snapshots:]
                elif _kind == "reentry":
                    self._metrics["reentry_count"] += 1
            # 每次消费后推进时间序列采样 + 告警检测
            self._maybe_sample_history()

    def _maybe_sample_history(self) -> None:
        """★B2：按采样间隔把当前指标快照写入时间序列环形缓冲；并做 B3 告警检测。"""
        _now = time.time()
        if _now - self._last_sample_at < self._sample_interval:
            return
        self._last_sample_at = _now
        with self._lock:
            # ★418刀3①：改用**时间窗**均值（旧实现是条数窗 ⇒ 空闲期不老化）。
            _lock_wait_avg, _lock_wait_n = _m418_lock_window_avg(
                self._lock_waits, getattr(self, "_lock_wait_ts", None), _now)
            _point = {
                "ts": _now,
                "pulse_count": self._metrics["pulse_count"],
                "pulse_errors": self._metrics["pulse_errors"],
                "pulse_avg_ms": self._metrics["pulse_avg_ms"],
                "pulse_max_ms": self._metrics["pulse_max_ms"],
                "lock_wait_avg_ms": _lock_wait_avg,
                # ★418刀3①：均值必须自带**分母**，否则「50ms over 3 个样本」
                #   和「50ms over 400 个样本」在监控上长得一模一样。
                "lock_wait_samples": _lock_wait_n,
                "lock_wait_window_sec": _M418_LOCK_WAIT_WINDOW_SEC,
                "queue_max_depth": self._metrics["queue_max_depth"],
                "thread_count": self._metrics["thread_count"],
                "reentry_count": self._metrics["reentry_count"],
                # ★主线第66批 T1.4：内存时序（供增长率趋势与泄漏定位）
                "mem_rss_mb": self.get_memory_usage().get("rss_mb", 0.0),
                "mem_percent": self.get_memory_usage().get("percent", 0.0),
            }
            # ★主线第78批 T1：记录瞬时队列深度进趋势窗口
            self._queue_depth_window.append(self._last_queue_depth)
            if len(self._queue_depth_window) > self._queue_depth_window_max:
                self._queue_depth_window.pop(0)
            # ★主线第78批 T3：记录内存占用进趋势窗口
            self._mem_percent_window.append(_point.get("mem_percent", 0.0))
            if len(self._mem_percent_window) > self._mem_percent_window_max:
                self._mem_percent_window.pop(0)
            self._history.append(_point)
        # ★B156-5 票①：降频闭环生产者——周期性评估负载等级并下发到自适应控制器。
        #   assess_load_level 汇总队列深度/CPU/内存 → LOW/MEDIUM/HIGH/CRITICAL，
        #   经 set_level 推给 AdaptiveFrequencyController，使已接线的 5 个 should_execute
        #   消费点（胃/器官扫描/代码学习/经验库清理/冷存 compaction）真正随负载降频。
        #   等级恒 LOW 时因子 1.0，与改造前行为完全一致（防御性能力）。
        self._sync_adaptive_level()
        # ★B3：告警检测（在锁外做，避免阻塞）
        self._check_alerts(_point)

    def _sync_adaptive_level(self) -> None:
        """★B156-5 票①：降频闭环生产者——采集当前负载并下发等级到自适应控制器。

        每采样周期（_maybe_sample_history）调用一次。读取实时队列深度 / CPU / 内存，
        经 assess_load_level 评估等级后 set_level 推给控制器。等级恒 LOW 时与改造前一致。
        """
        try:
            _sys = self.get_system_load()
            _lv = assess_load_level(
                queue_depth=self.get_queue_depth(),
                cpu_percent=_sys.get("cpu_percent"),
                memory_percent=_sys.get("memory_percent"),
                snapshot_saving=False,
            )
            get_adaptive_controller().set_level(_lv)
        except Exception as _se:
            silent_exc(_se, "runtime_metrics.py:_sync_adaptive_level", level="debug")

    def _check_alerts(self, point: dict[str, Any]) -> None:
        """★B3：告警阈值联动——异常指标主动写告警日志，并记入快照。"""
        _now = time.time()
        # 告警冷却：避免同一异常持续刷屏
        if _now - self._last_alert_at < self._alert_cooldown:
            return
        _alerts = []
        _thr = self._alert_thresholds

        # 用「上一采样点 vs 当前」估算单采样周期内新增错误数
        _prev_errors = 0
        if len(self._history) >= 2:
            _prev_errors = self._history[-2].get("pulse_errors", 0)
        _new_errors = point.get("pulse_errors", 0) - _prev_errors
        if _new_errors >= _thr["pulse_errors_per_sample"]:
            _alerts.append({
                "type": "pulse_errors_spike",
                "level": "ERROR",
                "message": f"脉冲错误突增: 近{self._sample_interval:.0f}秒新增{_new_errors}个错误",
                "threshold": _thr["pulse_errors_per_sample"],
                "actual": _new_errors,
                "timestamp": _now,
            })

        _lock_wait = point.get("lock_wait_avg_ms", 0.0)
        if _lock_wait >= _thr["lock_wait_avg_ms"]:
            # ★PHASE13（2026-09-07）：告警附带「热点锁」定位。
            #   原告警只有「平均 70ms」，运维无从下手（星轨据此误判为 node_pool
            #   的全局锁，实际是 InfoField._lock 在单条 publish 上被抢 4 次）。
            #   此处延迟读取 InfoField 的按锁名累计器（reset=True 取本窗口增量），
            #   把耗时最高的锁及其占比拼进消息，让告警自带答案。
            _hot_lock_msg = ""
            try:
                from nucleus.field.InfoField import get_lock_wait_by_name

                _by_name = get_lock_wait_by_name(reset=True)
                if _by_name:
                    _total = sum(_by_name.values()) or 1.0
                    _top = sorted(_by_name.items(), key=lambda kv: -kv[1])[:2]
                    _parts = [f"{_n} {_v:.0f}ms({_v / _total * 100:.0f}%)"
                              for _n, _v in _top]
                    _hot_lock_msg = f"，主要来源: {' | '.join(_parts)}"
            except Exception as _se:
                silent_exc(_se, "runtime_metrics.py:241", level="debug")
            _alerts.append({
                "type": "lock_wait_high",
                "level": "WARNING",
                "message": f"锁等待过高: 平均{_lock_wait:.1f}ms{_hot_lock_msg}",
                "threshold": _thr["lock_wait_avg_ms"],
                "actual": round(_lock_wait, 1),
                "timestamp": _now,
            })

        _depth = self._last_queue_depth  # 用瞬时值而非峰值，避免超阈值后持续告警
        if _depth >= _thr["queue_max_depth"]:
            # ★B156-5 票④：告警值过期标记——陈旧锁存不再反复告警。
            #   (a) 陈旧：_last_queue_depth 距上次真实采样超过 _QUEUE_DEPTH_STALE_TTL 即视为
            #       陈旧锁存（如队列已排空但仍报旧高值），不再告警；
            #   (b) 重复：与上次同值告警间隔 < _QUEUE_DEPTH_ALERT_REPEAT_TTL 则抑制，
            #       根治 X-3「14890 逐字相同反复告警 8 次」。
            _age = _now - self._last_queue_depth_at
            # 哨兵值 0.0 表示「无有效采样时刻」→ 不按陈旧抑制（fail-open，避免误吞真实告警）
            _stale = self._last_queue_depth_at > 0.0 and _age > _QUEUE_DEPTH_STALE_TTL
            _repeat = (
                self._queue_alert_last_depth is not None
                and abs(_depth - (self._queue_alert_last_depth or 0)) <= _QUEUE_DEPTH_STALE_TOL
                and (_now - self._queue_alert_last_at) < _QUEUE_DEPTH_ALERT_REPEAT_TTL
            )
            if not _stale and not _repeat:
                _alerts.append({
                    "type": "queue_depth_high",
                    "level": "WARNING",
                    "message": f"队列深度过高: {_depth}",
                    "threshold": _thr["queue_max_depth"],
                    "actual": _depth,
                    "timestamp": _now,
                    # ★B156-5 票④：告警值携带过期时间戳，供面板判断新鲜度
                    "expires_at": _now + _QUEUE_DEPTH_ALERT_TTL,
                })
                self._queue_alert_last_depth = _depth
                self._queue_alert_last_at = _now
        # ★主线第78批 T1：队列深度趋势告警（早期预警）。
        #   绝对阈值只能在「已破阈」后告警；趋势告警在深度持续爬升、尚未破阈时
        #   即提前示警，给运维缓冲窗口。窗口来自每采样点记录的 _last_queue_depth。
        _w = self._queue_depth_window
        if len(_w) >= 6:
            _rising = all(_w[i] <= _w[i + 1] for i in range(len(_w) - 1))
            _delta = _w[-1] - _w[0]
            # 仅当：持续上升 + 涨幅显著 + 尚未触发绝对阈值告警 时示警
            if _rising and _delta >= 800 and 0 < _w[-1] < _thr["queue_max_depth"]:
                _alerts.append({
                    "type": "queue_depth_trend_rising",
                    "level": "WARNING",
                    "message": (f"队列深度持续上升(趋势告警): 近{len(_w)}采样点从"
                                f"{_w[0]}升至{_w[-1]}(+{_delta})"),
                    "threshold": _thr["queue_max_depth"],
                    "actual": _w[-1],
                    "timestamp": _now,
                })

        # ★主线第78批 T3：内存占用告警（呼应任务书验收「内存<80%」）。
        #   (a) 高水位：mem_percent 越过阈值即告警，给运维明确「已超验收线」信号；
        #   (b) 趋势：窗口内持续上升且逼近阈值但未破阈时提前示警，避免陡增措手不及。
        _mp = point.get("mem_percent", 0.0)
        if _mp >= self._mem_percent_alert:
            _alerts.append({
                "type": "mem_percent_high",
                "level": "WARNING",
                "message": f"内存占用过高: {_mp:.1f}%(阈值{self._mem_percent_alert:.0f}%)",
                "threshold": self._mem_percent_alert,
                "actual": round(_mp, 1),
                "timestamp": _now,
            })
        _mw = self._mem_percent_window
        if len(_mw) >= 6:
            _m_rising = all(_mw[i] <= _mw[i + 1] for i in range(len(_mw) - 1))
            _m_delta = _mw[-1] - _mw[0]
            if _m_rising and _m_delta >= self._mem_percent_trend_delta and 0 < _mw[-1] < self._mem_percent_alert:
                _alerts.append({
                    "type": "mem_percent_trend_rising",
                    "level": "WARNING",
                    "message": (f"内存占用持续上升(趋势告警): 近{len(_mw)}采样点从"
                                f"{_mw[0]:.1f}%升至{_mw[-1]:.1f}%(+{_m_delta:.1f})"),
                    "threshold": self._mem_percent_alert,
                    "actual": round(_mw[-1], 1),
                    "timestamp": _now,
                })

        if not _alerts:
            return
        self._last_alert_at = _now
        with self._lock:
            for _a in _alerts:
                self._metrics["alerts"].append(_a)
                if len(self._metrics["alerts"]) > self._max_alerts:
                    self._metrics["alerts"] = self._metrics["alerts"][-self._max_alerts:]
        # 写告警日志（用标准 logging，挂 pulse.module.runtime_metrics）
        try:
            import logging
            _logger = logging.getLogger("pulse.module.runtime_metrics")
            for _a in _alerts:
                if _a["level"] == "ERROR":
                    _logger.error(_a["message"])
                else:
                    _logger.warning(_a["message"])
        except Exception as _se:
            silent_exc(_se, "runtime_metrics.py:298", level="debug")

    def get_queue_depth(self) -> int:
        """★第64批 T4：获取当前瞬时队列深度（供自适应缓存 TTL 参考）。

        返回 _last_queue_depth（最近一次记录的队列瞬时深度），区别于 queue_max_depth 峰值。
        B3 告警已改用瞬时值避免「超阈值后持续告警」，此处复用同一字段保证自适应口径一致。
        """
        with self._lock:
            return int(self._last_queue_depth)

    # _m64_t4_get_queue_depth_done

    def get_system_load(self) -> dict[str, Any]:
        """★主线第65批 T2/P1：统一系统负载查询接口（供各模块自适应调用）。

        返回 cpu_percent / queue_depth / memory_percent / load_level(low|medium|high|critical)。
        ★优先 psutil；不可用时安全降级（cpu/memory 记 0.0，load_level 仅由 queue_depth 推断）。
        口径与任务书一致：CPU 40%/70% 与队列 2000/5000 为 medium/high 分界。
        """
        _qd = self.get_queue_depth()
        _cpu = 0.0
        _mem = 0.0
        try:
            import psutil
            _cpu = float(psutil.cpu_percent(interval=None))
            _mem = float(psutil.virtual_memory().percent)
        except Exception as _se:
            silent_exc(_se, "runtime_metrics.py:326", level="debug")
        _level = "low"
        # ★第169批 C8：内存维度参与分级（与 InfoField 口径对齐）。
        #   默认阈值较高 -> 既有 CPU/队列判定**零回归**；内存真的高时才升档。
        _mc, _mh, _mm = self._m169_mem_level_thresholds()
        if _cpu > 85.0 or _qd > 10000 or _mem > _mc:
            _level = "critical"
        elif _cpu > 70.0 or _qd > 5000 or _mem > _mh:
            _level = "high"
        elif _cpu > 40.0 or _qd > 2000 or _mem > _mm:
            _level = "medium"
        return {
            "cpu_percent": round(_cpu, 1),
            "queue_depth": int(_qd),
            "memory_percent": round(_mem, 1),
            "load_level": _level,
        }

    def _m169_mem_level_thresholds(self) -> tuple[float, float, float]:
        """★第169批 C8：内存分级阈值（critical / high / medium），可配置。

        默认取 95 / 90 / 85（系统内存占比），与 InfoField 的
        ``high_load_memory_threshold`` 同族；阈值较高以保证既有
        CPU/队列驱动的判定**零回归**。
        """
        try:
            import config as _c
            return (float(getattr(_c, "RUNTIME_MEM_LEVEL_CRITICAL", 95.0)),
                    float(getattr(_c, "RUNTIME_MEM_LEVEL_HIGH", 90.0)),
                    float(getattr(_c, "RUNTIME_MEM_LEVEL_MEDIUM", 85.0)))
        except Exception as _e:
            silent_exc(_e, where="nucleus.runtime_metrics::_m169_mem_level_thresholds", level="debug")
            return (95.0, 90.0, 85.0)

    def get_memory_usage(self) -> dict[str, Any]:
        """★主线第65批 T5/P2：进程内存占用快照（排查内存增长用）。

        返回 rss_mb / vms_mb / percent（psutil 可用时）；否则降级为 0。
        """
        _rss = 0.0
        _vms = 0.0
        _pct = 0.0
        try:
            import psutil
            _p = psutil.Process()
            _mi = _p.memory_info()
            _rss = _mi.rss / (1024.0 * 1024.0)
            _vms = _mi.vms / (1024.0 * 1024.0)
            _pct = float(_p.memory_percent())
        except Exception as _se:
            silent_exc(_se, "runtime_metrics.py:357", level="debug")
        return {"rss_mb": round(_rss, 1), "vms_mb": round(_vms, 1),
                "percent": round(_pct, 1)}

    def _m403_alarm_transition(self, logger, key: str, triggered: bool,
                               alarm_msg: str, recover_msg: str,
                               renotify_sec: float | None = None) -> None:
        """★403刀4③：阈值告警状态机（正常→超阈值 WARNING / 持续节流 / 恢复 INFO）。

        ★450刀6：`renotify_sec` 允许调用方指定「持续态多久再报一次」，缺省沿用
          `_M403_ALARM_THROTTLE_S`（30s）—— **既有调用方一字未改**。
          为什么需要：30s 节流对「采样间隔 ~40s」等于没有节流（每拍都超 30s），
          内存告警实测 26 条/29 分钟。

        为什么必须做：RSS 超阈值后本方法每 10s 被调一次，现场 21 分钟刷了 150 条
        一模一样的 WARNING，真正的异常全被淹掉。告警应该是**状态变化**的通知，
        不是"每次采样都念一遍"。
        """
        _st = _M403_ALARM_STATE.setdefault(str(key), {"state": "normal", "last": 0.0})
        _now = time.time()
        # ★450刀6：重报间隔可由调用方指定；缺省仍是 403 的 30s（既有调用方零改动）
        try:
            _ren = (_M403_ALARM_THROTTLE_S if renotify_sec is None
                    else max(0.0, float(renotify_sec)))
        except Exception as _ren_e:
            silent_exc(_ren_e, where="runtime_metrics._m403_alarm_transition ren", level="debug")
            _ren = _M403_ALARM_THROTTLE_S
        try:
            if triggered:
                if _st["state"] != "alarm":
                    logger.warning(alarm_msg)
                    _st["state"] = "alarm"
                    _st["last"] = _now
                elif (_now - float(_st.get("last") or 0.0)) >= _ren:
                    # 持续超阈值：30s 才允许再念一次（证明还活着，但不再刷屏）
                    logger.warning(alarm_msg)
                    _st["last"] = _now
            else:
                if _st["state"] == "alarm":
                    logger.info(recover_msg)
                    _st["state"] = "normal"
                    _st["last"] = _now
        except Exception as _e:
            silent_exc(_e, where="runtime_metrics._m403_alarm_transition", level="debug")

    def check_memory_alarm(self, threshold_percent: float = 80.0) -> bool:
        """★主线第65批 T5：内存超阈值告警（True=触发）。调用方自行决定降载/GC。

        ★主线第66批 T1.4：保留原签名/返回（bool），行为不变；
        增强版见 check_memory_alarm_detailed（返回结构化字典 + 增长率 + 可选自动GC）。
        """
        import logging
        _logger = logging.getLogger("pulse.module.runtime_metrics")
        _pct = self.get_memory_usage().get("percent", 0.0)
        _hit = _pct >= float(threshold_percent)
        # ★403刀4③：改状态机（原实现每次调用都 warning，10s 一次刷屏）
        self._m403_alarm_transition(
            _logger, "memory_percent_simple", _hit,
            "[运行时指标] 内存使用率 %.1f%% ≥ 阈值 %.1f%%，建议降载/触发 GC"
            % (_pct, float(threshold_percent)),
            "[运行时指标] 内存使用率已回落至 %.1f%%（阈值 %.1f%%），告警解除"
            % (_pct, float(threshold_percent)))
        return _hit

    def get_memory_growth_report(self, window_samples: int | None = None,
                                 window_sec: float | None = None) -> dict[str, Any]:
        """★427刀4：内存增长率**结构化**报告（带窗口、相位、启动基线）。

        为什么必须换口径（任务书 P0-04）：原 `get_memory_growth_rate` 是短窗
        瞬时斜率（60 样本 × 5s ≈ 5 分钟窗），同一天里给出过 1815MB/min 与
        -0.119MB/min 两个**相反**读数 —— 同一个指标无法用来判断有没有泄漏。
        根因不是采样错了，是把两种物理过程塞进同一个数字：

          · **ramp 期**：加载组件/建索引 ⇒ RSS 台阶式上涨，与泄漏无关；
          · **稳态**：组件齐了以后还在涨，才是真的泄漏。

        故本口径把它们拆开：

          `phase`                      `ramp`（uptime < 10min）/ `steady` / `cold`
          `growth_mb_per_min`          窗口内斜率（窗口多长由 `window_sec` 如实给出）
          `window_sec` / `window_samples`
                                       窗口的真实时长与样本数（**必带**，否则读数不可比）
          `is_leak_signal`             仅 `steady` 且斜率 ≥ 阈值才 True；ramp 期恒 False
          `rss_at_10min`               启动后 10 分钟那一刻的 RSS（稳态基线）
          `steady_growth_mb_per_min`   相对 `rss_at_10min` 的斜率 —— **排除启动阶跃后
                                       的真实泄漏率**（任务书点名的那条）

        Args:
            window_samples: 条数窗（旧口径，与 `get_memory_growth_rate` 兼容）。
            window_sec: 时间窗（秒）；与 `window_samples` 同给时**时间窗优先**。

        ★只加不改：`get_memory_growth_rate()` 的签名与标量返回逐字保留，
          内部改调本函数取值 —— 既有调用方零感知，且斜率只有一个算法真源。
        """
        _out: dict[str, Any] = {
            "growth_mb_per_min": 0.0, "window_sec": 0.0, "window_samples": 0,
            "phase": "cold", "is_leak_signal": False, "rss_now": 0.0,
            "rss_at_10min": None, "steady_growth_mb_per_min": None,
            # ★433刀4：稳态斜率的真实窗口（秒）。不带窗口的 MB/min 不可比。
            "steady_window_sec": None,
            "uptime_sec": 0.0, "ramp_sec": 0.0, "sample_interval_sec": 0.0,
        }
        try:
            import config as _c427
            _ramp = float(getattr(_c427, "MEMORY_RAMP_SEC", 600.0) or 600.0)
            _thr = float(getattr(_c427, "MEMORY_GROWTH_ALARM_MB_PER_MIN", 10.0) or 10.0)
        except Exception as _ce427:
            silent_exc(_ce427, where="runtime_metrics::get_memory_growth_report config", level="debug")
            _ramp, _thr = 600.0, 10.0
        _out["ramp_sec"] = _ramp
        _out["sample_interval_sec"] = float(getattr(self, "_sample_interval", 5.0) or 5.0)
        try:
            _now = time.time()
            _created = float(getattr(self, "_created_at", _now) or _now)
            _uptime = max(0.0, _now - _created)
            _out["uptime_sec"] = round(_uptime, 1)
            _pts = [p for p in list(self._history) if p.get("mem_rss_mb")]
            if len(_pts) < 2:
                return _out
            # 窗口选择：时间窗优先；只给条数时按样本数（与旧口径逐字一致）
            if window_sec is not None and float(window_sec) > 0:
                _cut = _now - float(window_sec)
                _win = [p for p in _pts if float(p.get("ts") or 0.0) >= _cut]
                if len(_win) < 2:
                    _win = _pts[-2:]          # 样本不足 ⇒ 退到最近两点，window_sec 如实报
            else:
                _n = int(window_samples) if window_samples else 60
                _win = _pts[-max(2, _n):]
            _span = float(_win[-1]["ts"]) - float(_win[0]["ts"])
            _out["window_samples"] = len(_win)
            _out["window_sec"] = round(_span, 3)
            _out["rss_now"] = round(float(_win[-1]["mem_rss_mb"] or 0.0), 3)
            if _span > 0:
                # ★不做 round：`get_memory_growth_rate()` 的返回值必须与 421 原实现
                #   **逐位一致**（它是既有调用方的契约）。观测面要 3 位小数的地方
                #   （`check_memory_alarm_detailed`）本来就自己 round。
                _out["growth_mb_per_min"] = (
                    float(_win[-1]["mem_rss_mb"] or 0.0)
                    - float(_win[0]["mem_rss_mb"] or 0.0)) / (_span / 60.0)
            # 启动基线：**只在"真的是 ramp 后第一个点"时缓存一次**，之后一律用缓存。
            #   病因（433 T0 实测）：原实现每拍把 deque 里「第一个 ≥ ramp 的点」
            #   重新赋给 `_m427_rss_at_10min`。deque maxlen=720、采样 5s ⇒ 只保留
            #   最近 60 分钟；老样本被挤出后这个"第一个点"一路后滑 ⇒ 基线越滑越高、
            #   斜率窗口从 10 分钟拉到 61.8 分钟。生产实测 rss_at_10min=5890.2 /
            #   rss_now=6112.5 / 61.8min ⇒ steady_growth=3.599MB/min（假读数）。
            #   改为「只缓存一次」后，基线一旦落定就不再漂移。
            if self._m427_rss_at_10min is None:
                _iv433 = float(getattr(self, "_sample_interval", 5.0) or 5.0)
                # 容差：给 10 个采样周期 / 至少 600s 的落地余量。超出余量的点说明
                # 本进程第一次调本函数时 deque 里已没有 ramp 后首个样本（老进程），
                # 此时**宁可不缓存**（读数留 None），也不拿一个偏晚的样本冒充基线。
                _grace433 = max(600.0, 10.0 * _iv433)
                for _p in _pts:
                    _ts433 = float(_p.get("ts") or 0.0)
                    if (_ts433 - _created) < _ramp:
                        continue
                    if (_ts433 - _created) <= (_ramp + _grace433):
                        self._m427_rss_at_10min = float(_p.get("mem_rss_mb") or 0.0)
                        self._m427_rss_at_10min_ts = _ts433
                    break      # 只认第一个 ≥ ramp 的点；偏晚的点宁可不要
            if self._m427_rss_at_10min is not None:
                _base433 = float(self._m427_rss_at_10min)
                _out["rss_at_10min"] = round(_base433, 3)
                _bts433 = self._m427_rss_at_10min_ts
                if _bts433 is None:
                    # 旧对象（热更新/反序列化）可能只有值没有时刻 ⇒ 补记当前可用最早点
                    _bts433 = float(_win[-1]["ts"])
                _dsec433 = float(_win[-1]["ts"]) - float(_bts433)
                _out["steady_window_sec"] = round(_dsec433, 1)
                _dt = _dsec433 / 60.0
                if _dt > 0:
                    _out["steady_growth_mb_per_min"] = (
                        _out["rss_now"] - _base433) / _dt
            # 相位：ramp 期的高斜率**不是泄漏**，必须标出来
            _out["phase"] = "ramp" if _uptime < _ramp else "steady"
            _out["is_leak_signal"] = bool(
                _out["phase"] == "steady" and _out["growth_mb_per_min"] >= _thr)
            return _out
        except Exception as e:
            silent_exc(e, where="nucleus.runtime_metrics::get_memory_growth_report", level="debug")
            return _out

    def get_memory_growth_rate(self, window_samples: int = 60) -> float:
        """★主线第66批 T1.4：估算内存增长率（MB/分钟）。

        取最近 window_samples 个含内存快照的历史点，用 (末RSS-首RSS)/跨度分钟。
        无足够样本或 psutil 不可用时安全返回 0.0（绝不抛异常）。

        ★427刀4：算法收敛到 `get_memory_growth_report`（单一真源）。
          **签名与返回类型逐字不变**，条数窗口口径也与原实现一致（同样取
          `_mem_pts[-window_samples:]` 的首末两点算跨度），故既有调用方零感知。
          要看窗口多长、是不是 ramp 期，请用 `get_memory_growth_report()`。
        """
        try:
            return float(self.get_memory_growth_report(
                window_samples=window_samples).get("growth_mb_per_min") or 0.0)
        except Exception as e:
            silent_exc(e, where="nucleus.runtime_metrics::get_memory_growth_rate L440", level="debug")
            return 0.0

    # ==================== ★449刀1：稳态窗 + 阶跃标记 ====================
    #
    # 病因（实测盘面，2026-11-04 19:18~19:20）：
    #   三条 WARNING 相隔 40s 连着刷，而 RSS 几乎没动（4770.8 → 4773.7 → 4771.2MB）：
    #       增长率 183.934MB/分  → 93.076 → 92.307
    #   同一个 40 秒内，同一个指标给出 184 与 92 两个读数 —— 因为分子是 5 分钟窗内
    #   两点之差，分母是两点跨度：**短窗里任何一次 GC/分配抖动都会被除成"每分钟"**。
    #   这不是"内存涨了"，是"短窗算不出速率"。
    #
    # 本刀的口径（任务书 §刀1）：
    #   · `steady`（稳态增长率）= 最近 `M449_MEM_STEADY_WINDOW_SEC`（默认 30 分钟）的平均；
    #   · `instant`（瞬时增长率）= 最近 `M449_MEM_INSTANT_WINDOW_SEC`（默认 5 分钟），
    #     只作为"突增"的输入，**不再单独决定告警**；
    #   · 突增（spike）告警要同时满足三条：instant ≥ 阈值 ∧ instant ≥ 2×max(steady, 阈值)
    #     ∧ 该状态持续 ≥ `M449_MEM_SPIKE_HOLD_SEC`（默认 300s）；
    #   · 阶跃（step）：瞬时窗内 RSS 最低点 → 当前值 的增量 ≥ `M449_MEM_STEP_JUMP_MB`
    #     （默认 1024MB），单独标一种模式（这类是加载大组件，不是泄漏）；
    #   · **真泄漏照样抓**：steady 本身 ≥ 阈值（默认 10MB/min）就直接告警 ——
    #     泄漏的特征正是"稳态一直在涨"，这时 instant/steady 的比值接近 1，
    #     光看比值反而会漏。两条判据是**并列**的，不是替代。

    def _m449_growth_verdict(self, now: float | None = None) -> dict:
        """★449刀1：返回 ``{mode, alarm, instant, steady, ratio, step_delta, held_sec, ...}``。

        ``mode`` 取值：``""``（不告警）/ ``step`` / ``steady_leak`` / ``spike``。
        **纯观测**：不写盘、不改任何判定，只有 `_m449_note` 负责留痕。
        """
        _now = float(now if now is not None else time.time())
        _out = {
            "mode": "", "alarm": False, "instant": 0.0, "steady": 0.0,
            "ratio": 0.0, "step_delta": 0.0, "held_sec": 0.0,
            "threshold": 10.0, "ratio_thr": 2.0, "hold_sec": 300.0,
            "step_mb": 1024.0, "phase": "", "why": "",
            # ★493.120 刀1（P1）：**判据假闭环**修复的观测字段（只增不改，默认 False/0.0）。
            #   `leak_suspect` 取 `_leak_cond` 真值（含 `_cov_ok` 护栏）；
            #   `leak_steady` 是实测稳态斜率（MB/分，3 位）。
            "leak_suspect": False, "leak_steady": 0.0,
        }
        try:
            import config as _c449
            _on = bool(getattr(_c449, "ENABLE_M449_MEM_STEADY_ALARM", True))
            _inst_w = float(getattr(_c449, "M449_MEM_INSTANT_WINDOW_SEC", 300.0) or 300.0)
            _stdy_w = float(getattr(_c449, "M449_MEM_STEADY_WINDOW_SEC", 1800.0) or 1800.0)
            _ratio = float(getattr(_c449, "M449_MEM_SPIKE_RATIO", 2.0) or 2.0)
            _hold = float(getattr(_c449, "M449_MEM_SPIKE_HOLD_SEC", 300.0) or 300.0)
            _step_mb = float(getattr(_c449, "M449_MEM_STEP_JUMP_MB", 1024.0) or 1024.0)
            _thr = float(getattr(_c449, "MEMORY_GROWTH_ALARM_MB_PER_MIN", 10.0) or 10.0)
            # ★450刀6：稳态窗覆盖率下限（见 config 同名注释里的 26 条假泄漏实测）
            _cov_ratio = float(getattr(
                _c449, "M450_MEM_STEADY_COVER_RATIO", 0.9) or 0.9)
        except Exception as _e:
            silent_exc(_e, where="runtime_metrics::_m449_growth_verdict config", level="debug")
            _on, _inst_w, _stdy_w = True, 300.0, 1800.0
            _ratio, _hold, _step_mb, _thr = 2.0, 300.0, 1024.0, 10.0
            _cov_ratio = 0.9
        _out.update({"threshold": _thr, "ratio_thr": _ratio,
                     "hold_sec": _hold, "step_mb": _step_mb})
        # ★492.5-5：稳态斜率符号修正开关（默认开）。关 ⇒ 回退旧 abs(_s) 行为。
        _sign_fix = bool(getattr(_c449, "ENABLE_M4925_MEM_LEAK_SIGN_FIX", True))
        if not _on:
            return _out
        try:
            _inst = self.get_memory_growth_report(window_sec=_inst_w)
            _stdy = self.get_memory_growth_report(window_sec=_stdy_w)
            _i = float(_inst.get("growth_mb_per_min") or 0.0)
            _s = float(_stdy.get("growth_mb_per_min") or 0.0)
            _out["instant"], _out["steady"] = round(_i, 3), round(_s, 3)
            _out["phase"] = str(_stdy.get("phase") or "")
            # 阶跃：瞬时窗内的最低 RSS → 当前 RSS
            _pts = [p for p in list(self._history) if p.get("mem_rss_mb")]
            _cut = _now - _inst_w
            _win = [p for p in _pts if float(p.get("ts") or 0.0) >= _cut]
            if _win:
                _min = min(float(p.get("mem_rss_mb") or 0.0) for p in _win)
                _out["step_delta"] = round(
                    float(_win[-1].get("mem_rss_mb") or 0.0) - _min, 1)
            # ramp 期的高斜率不是泄漏（既有 427 口径，不重复计一次告警）
            _floor = max(_thr, 1e-9)
            _out["ratio"] = round(_i / max(abs(_s), _floor), 3) if _i > 0 else 0.0
            _spike_cond = (_i >= _thr) and (_i >= _ratio * max(abs(_s), _floor))
            # ★450刀6：稳态斜率必须**真的覆盖**了稳态窗，才允许判泄漏。
            #   病因（11-04 20:09~20:28 实测）：进程 19:59:32 启动，稳态基点是
            #   「ramp 后第一个样本」= 20:09 左右 —— 此时内存仍在爬升（预热尾巴），
            #   于是 (rss_now - 基点)/分钟 被算成 130~136MB/分，判成 steady_leak；
            #   而同期**瞬时 −0.2MB/分、RSS 纹丝不动**，两者直接矛盾。
            #   判据：`steady_window_sec >= 稳态窗 × M450_MEM_STEADY_COVER_RATIO`。
            #   覆盖不足时**不判**（宁可不报，也不拿预热斜率冒充泄漏）。
            _cov_s = _stdy.get("steady_window_sec")
            _cov_ok = (isinstance(_cov_s, (int, float))
                       and float(_cov_s) >= float(_stdy_w) * float(_cov_ratio))
            _out["steady_window_sec_read"] = (
                round(float(_cov_s), 1) if isinstance(_cov_s, (int, float)) else None)
            _out["steady_cover_ok"] = bool(_cov_ok)
            _leak_cond = bool(_cov_ok) and (_s if _sign_fix else abs(_s)) >= _thr
            _step_cond = _out["step_delta"] >= _step_mb
            # 持续窗：只有"连续满足"才算，抖动一次就清零
            _since = getattr(self, "_m449_spike_since", None)
            if _spike_cond:
                if _since is None:
                    self._m449_spike_since = _now
                    _since = _now
                _out["held_sec"] = round(max(0.0, _now - float(_since)), 1)
            else:
                self._m449_spike_since = None
                _out["held_sec"] = 0.0
            _held = _out["held_sec"] >= _hold
            if _out["phase"] == "ramp":
                _out["mode"], _out["why"] = "", "ramp 期不判增长（427 口径）"
            elif _step_cond:
                # ★493.120 刀1（P1）：**判据假闭环修复** —— 阶跃命中时**不得把结论写死成
                #   "非泄漏"**。13:35:08 实证：稳态 **76.4MB/分**（阈值 50.0，超标 53%）
                #   本已符合 `_leak_cond`，却被同期 **+2032MB** 阶跃抢判成"加载组件，非泄漏"
                #   ⇒ 告警自证清白，M2 长期没被治。
                #   本刀只**加字段 + 改文案**：step 仍在前（不改顺序、不动 ramp 分支）、
                #   阈值/GC/`_leak_cond` 护栏（含 `_cov_ok`）一个字不动。
                _out["mode"] = "step"
                _out["leak_suspect"] = bool(_leak_cond)
                _out["leak_steady"] = round(float(_s), 3)
                if _leak_cond:
                    _out["why"] = (
                        f"阶跃 +{_out['step_delta']:.0f}MB ≥ {_step_mb:.0f}MB"
                        f"（加载组件形态）；同时稳态 {_s:.1f} MB/分"
                        f" ≥ 阈值 {_thr:.1f}，leak_suspect=true")
                elif (_s if _sign_fix else abs(_s)) >= _thr:
                    # 斜率**确实超阈值**、但稳态窗覆盖不足（450刀6 护栏）⇒ 不判泄漏。
                    # 文案必须如实写"覆盖不足"，不许说成"< 阈值"（那是撒谎）。
                    _cov_shown = (float(_cov_s) if isinstance(_cov_s, (int, float))
                                  else 0.0)
                    _out["why"] = (
                        f"阶跃 +{_out['step_delta']:.0f}MB ≥ {_step_mb:.0f}MB"
                        f"（加载组件形态）；稳态 {_s:.1f} MB/分 ≥ 阈值 {_thr:.1f}"
                        f"，但稳态窗只覆盖 {_cov_shown:.0f}s"
                        f" < 需 {float(_stdy_w) * float(_cov_ratio):.0f}s"
                        f" ⇒ 不判泄漏（450刀6 护栏），leak_suspect=false")
                else:
                    _out["why"] = (
                        f"阶跃 +{_out['step_delta']:.0f}MB ≥ {_step_mb:.0f}MB"
                        f"（加载组件形态）；稳态 {_s:.1f} MB/分"
                        f" < 阈值 {_thr:.1f}，leak_suspect=false")
            elif _leak_cond:
                _out["mode"] = "steady_leak"
                _out["why"] = (f"稳态 {_s:.1f}MB/min ≥ 阈值 {_thr:.1f}"
                               "（持续增长=真泄漏形态）")
            elif _spike_cond and _held:
                _out["mode"] = "spike"
                _out["why"] = (f"瞬时 {_i:.1f} 是稳态 {_s:.1f} 的 "
                               f"{_out['ratio']:.1f} 倍，且已持续 {_out['held_sec']:.0f}s")
            else:
                _out["why"] = (f"未达告警条件（瞬时={_i:.1f} 稳态={_s:.1f} "
                               f"比值={_out['ratio']:.2f} 持续={_out['held_sec']:.0f}s）")
                if (not _cov_ok) and (_s if _sign_fix else abs(_s)) >= _thr:
                    _out["why"] += (
                        f"；稳态 {_s:.1f} 虽越阈值，但稳态窗只覆盖 "
                        f"{(float(_cov_s) if isinstance(_cov_s, (int, float)) else 0.0):.0f}s"
                        f" < 需 {float(_stdy_w) * float(_cov_ratio):.0f}s"
                        " ⇒ 不判泄漏（预热尾巴尚未出窗，450刀6）")
            # ★493.120b 刀1（N1）：**统一口径** —— `leak_suspect` / `leak_steady` 必须在
            #   **所有分支**一致。旧实现只在 `step` 分支赋值 ⇒ `mode="steady_leak"` 却
            #   落盘 `leak_suspect=false`，**自相矛盾**，读 JSON 的人会被这一个字段带偏。
            #   `step` 分支那两行保留（冗余但清晰，防后续重构丢字段）。
            #   ⚠ `:798` 的 `if not _on: return _out` 提前返回**不补**（开关关时默认 False 是正确语义）。
            _out["leak_suspect"] = bool(_leak_cond)
            _out["leak_steady"] = round(float(_s), 3)
            _out["alarm"] = bool(_out["mode"])
            return _out
        except Exception as _e:
            silent_exc(_e, where="runtime_metrics::_m449_growth_verdict 计算", level="warning")
            return _out

    def _m493120_append_gc_trough(self, rss_before, rss_after, triggers,
                                  objects, pause_ms) -> None:
        """★493.120 刀2（P1）：**M2 自动 GC 谷底序列**（append-only，纯观测）。

        为什么：M2 是锯齿（爬到 ~8.7GB 触 `MEMORY_AUTO_GC_RSS_MB=8192` 自动 GC，
        回落 6.0GB）。锯齿本身**不证明**有没有泄漏 —— 判据是「**每一轮谷底是否在抬升**」，
        而现有日志只有告警解除时的一条 RSS，凑不齐干净谷底序列。

        ★493.120b 刀2（N2）：改为「**GC 前 / GC 后**」双字段。
          旧实现只采 `_rss`（`gc.collect()` **之前**的值）⇒ 实测八拍里七拍钉在
          7.63~7.74GB，采到的是一串**常数**，白跑一个重启周期。

        **分析口径（后续归因按这个读，不要再猜）**：
          · **`rss_after` 序列 = 谷底序列** —— 判「每轮谷底是否抬升」用它；
          · **`rss_before - rss_after` = 本轮 GC 实际降幅** —— ≈0 说明 GC 对本轮无效
            （吃住 RSS 的是 GC 碰不到的大块内存）；
          · **`rss_before[i+1]`** ≈ 上一轮 `rss_after` + 一个采样周期的自然增长，可作交叉校验。

        红线（逐条）：
          · **不读回该文件参与任何判据**（只写）；
          · 不改 GC 触发频率/三闸顺序；
          · 不新增告警；失败只 `silent_exc(level="debug")`，绝不影响 GC。
        """
        try:
            import json as _json120
            from nucleus.proc_gen import proc_gen_str as _pgs120
            # `_m493120_root` 是**测试注入钩子**（单测指 tmp，避免写生产）；
            # 活体恒为 None ⇒ 用模块路径派生项目根。
            _root = (getattr(self, "_m493120_root", None)
                     or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            _p = os.path.join(_root, "data", "reports", "memory",
                              "m2_gc_troughs.jsonl")
            os.makedirs(os.path.dirname(_p), exist_ok=True)
            with open(_p, "a", encoding="utf-8") as _f:
                _f.write(_json120.dumps({
                    "ts": round(float(time.time()), 2),
                    "pid": os.getpid(),
                    "gen": str(_pgs120()),
                    # ★493.120b 刀2：删掉旧的单体 `rss_mb`（GC 前值），改双字段
                    "rss_before": round(float(rss_before or 0.0), 1),
                    "rss_after": round(float(rss_after or 0.0), 1),
                    "trigger": (",".join(str(_t) for _t in (triggers or []))
                                or "unknown"),
                    "objects": int(objects or 0),
                    "pause_ms": round(float(pause_ms or 0.0), 2),
                }, ensure_ascii=False) + "\n")
        except Exception as _e120:  # noqa: BLE001
            silent_exc(_e120,
                       where="RuntimeMetrics::_m493120_append_gc_trough",
                       level="debug")

    def _m449_note(self, verdict: dict) -> None:
        """★449刀1：把**模式变化/真告警**写进留痕（不逐拍刷，只在有意义时写）。

        为什么不是每拍都写：5s 一拍、8 小时 = 5760 行，留痕会变成另一个噪声源。
        只在「本次 mode ≠ 上次 mode」或「本次真的告警」时落一行。
        """
        try:
            import json as _json449

            import config as _c449n
            if not bool(getattr(_c449n, "ENABLE_M449_MEM_TRACE", True)):
                return
            _mode = str((verdict or {}).get("mode") or "")
            _last = getattr(self, "_m449_last_mode", "")
            if _mode == _last:
                return
            self._m449_last_mode = _mode
            _rel = str(getattr(_c449n, "M449_MEM_TRACE_PATH",
                               "data/reports/memory_alarm_trace.jsonl") or "")
            if not _rel:
                return
            if not os.path.isabs(_rel):
                _rel = os.path.join(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))), _rel)
            if "pytest" in sys.modules:
                _def = os.path.join(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))),
                    "data/reports/memory_alarm_trace.jsonl")
                if os.path.normcase(os.path.normpath(_rel)) == os.path.normcase(
                        os.path.normpath(_def)):
                    return
            _dir = os.path.dirname(_rel)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            _row = dict(verdict or {})
            _row["ts"] = time.time()
            _row["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(_rel, "a", encoding="utf-8") as _f:
                _f.write(_json449.dumps(_row, ensure_ascii=False) + "\n")
        except Exception as _e:
            silent_exc(_e, where="runtime_metrics::_m449_note", level="debug")

    def check_memory_alarm_detailed(self, threshold_percent: float = 80.0,
                                    auto_gc: bool = False) -> dict[str, Any]:
        """★主线第66批 T1.4：内存告警增强——同时监控使用率与增长率，可选自动GC。

        返回 {triggered, percent, rss_mb, growth_mb_per_min, gc_triggered}。
        ★auto_gc 受 ENABLE_MEMORY_AUTO_GC 闸门控制（默认关 → 零回归，不自动回收）；
          增长率阈值 MEMORY_GROWTH_ALARM_MB_PER_MIN（默认 10.0）。
        ★增长率超阈值即判定「疑似内存泄漏」，即便使用率尚低也告警。
        """
        import gc
        import logging
        _logger = logging.getLogger("pulse.module.runtime_metrics")
        try:
            import config as _c
            _enable_gc = bool(getattr(_c, "ENABLE_MEMORY_AUTO_GC", False))
            _growth_thr = float(getattr(_c, "MEMORY_GROWTH_ALARM_MB_PER_MIN", 10.0))
            # ★364刀B1②：RSS 阈值接入（8GB 保守线，任务书明确不擅自降到 6.5GB）
            _rss_thr = float(getattr(_c, "MEMORY_AUTO_GC_RSS_MB", 8192.0))
        except Exception as _ce364:
            _enable_gc, _growth_thr, _rss_thr = False, 10.0, 8192.0
            # ★不得纯 assign：配置读不出来时三闸会全部退到保守默认，
            #   若这里不吭声，「GC 不开」就永远查不出是配置问题还是闸没接。
            _logger.warning("[364B1] 内存GC配置读取失败，按保守默认值"
                            "(关/10.0MB/min/8192MB): %s: %s",
                            type(_ce364).__name__, _ce364)
        _u = self.get_memory_usage()
        _pct = _u.get("percent", 0.0)
        _rss = _u.get("rss_mb", 0.0)
        # ★427刀4：同时取结构化报告（窗口/相位/基线），标量口径不变
        _grep427 = self.get_memory_growth_report(window_sec=float(
            getattr(self, "_sample_interval", 5.0) or 5.0) * 60.0)
        _growth = float(_grep427.get("growth_mb_per_min") or 0.0)
        # ★449刀1：growth 闸改由「稳态窗 + 阶跃 + 持续」判定；
        #   瞬时 5 分钟斜率只作为 spike 的输入，不再单独决定告警（19:18 实测
        #   40 秒内给出 184 与 92 两个读数，全是短窗除法噪声）。
        _m449 = self._m449_growth_verdict()
        self._m449_note(_m449)
        # ★364刀B1②：三闸并列 —— 使用率≥阈值 或 RSS≥8GB 或 增长率≥阈值。
        #   原判据缺 RSS 阈值 ⇒ `MEMORY_AUTO_GC_RSS_MB=8192.0` 是个**读了没人用**的配置
        #   （366 星轨现场复核：8192 阈值未接入判据）。
        _triggers: list = []
        if _pct >= float(threshold_percent):
            _triggers.append("percent")
        if _rss >= _rss_thr:
            _triggers.append("rss")
        if _m449.get("alarm"):
            _triggers.append("growth")
        _triggered = bool(_triggers)
        _gc_done = False
        if _triggered:
            try:
                # ★364刀B1②：告警按**真实闸因**说清楚，不再用 else 兜着。
                # ★403刀4③：三条分支合并为一条消息并走状态机 —— 原来每次采样最多打 3 条
                #   WARNING，10s 一轮，21 分钟 150 条，全是同一件事。
                _msg = (
                    f"[运行时指标] 内存告警（闸因={','.join(_triggers)}，"
                    f"模式={_m449.get('mode') or '-'}）：使用率 {_pct:.1f}%"
                    f"（阈值 {threshold_percent:.1f}%），RSS={_rss:.1f}MB"
                    f"（自动GC阈值 {_rss_thr:.1f}MB），"
                    f"瞬时 {(_m449.get('instant') or 0.0):.1f}MB/分 / "
                    f"稳态 {(_m449.get('steady') or 0.0):.1f}MB/分"
                    f"（阈值 {_growth_thr}），阶跃 +{(_m449.get('step_delta') or 0.0):.0f}MB"
                    f"｜{_m449.get('why') or ''}")
                # ★450刀6：持续态重报间隔改 600s（30s 节流对 40s 采样等于没有）
                try:
                    _m450_ren = float(getattr(_c, "M450_MEM_RENOTIFY_SEC", 600.0) or 600.0)
                except Exception as _ren_e:
                    silent_exc(_ren_e, "runtime_metrics.py:_m450_ren", level="debug")
                    _m450_ren = 600.0
                self._m403_alarm_transition(
                    _logger, "memory_detailed", True, _msg,
                    "[运行时指标] 内存告警解除（使用率 %.1f%%，RSS=%.1fMB）" % (_pct, _rss),
                    renotify_sec=_m450_ren)
            except Exception as _se:
                silent_exc(_se, "runtime_metrics.py:435", level="debug")
            if auto_gc and _enable_gc:
                # ★364刀B1③：`gc.collect()` 是 **STW** 暂停，必须留痕
                #   （回收对象数 + 暂停时长 + 触发闸因），否则「回收有没有用、
                #   有没有把主循环卡住」只能靠猜。
                _gc_t0 = time.perf_counter()
                try:
                    _collected = int(gc.collect())
                    _gc_done = True
                    _gc_pause_ms = round((time.perf_counter() - _gc_t0) * 1000.0, 3)
                    # ★493.120b 刀2（N2）：**GC 后立即重读 RSS**（谷底真值）。
                    #   旧实现采的是 `_rss`（GC **前**的值）⇒ 一串常数。
                    #   不缓存这次读数（缓存就失去"GC 后"的意义）；失败退 0.0 仍落一行。
                    try:
                        _rss_after = float(
                            (self.get_memory_usage() or {}).get("rss_mb") or 0.0)
                    except Exception as _e_ra:  # noqa: BLE001
                        silent_exc(_e_ra,
                                   where="runtime_metrics::gc_trough rss_after",
                                   level="debug")
                        _rss_after = 0.0
                    _gc_stats = {"collected": _collected, "pause_ms": _gc_pause_ms,
                                 "triggers": list(_triggers),
                                 "rss_mb": round(float(_rss), 1),
                                 "percent": round(float(_pct), 1)}
                    _last_auto_gc.append(_gc_stats)
                    if len(_last_auto_gc) > 20:
                        del _last_auto_gc[:-20]
                    # ★403刀4③：GC 是**正常行为**，不该占 WARNING。
                    #   `_last_auto_gc` 与返回值 `gc_triggered` 仍照常给观测面，
                    #   需要看的时候按 DEBUG 打开即可。
                    _logger.debug(
                        "[运行时指标] 自动GC完成：回收 %d 个对象，暂停 %.2fms，闸因=%s，"
                        "RSS=%.1fMB 使用率=%.1f%%",
                        _collected, _gc_pause_ms, ",".join(_triggers), _rss, _pct)
                    # ★493.120 刀2（P1）：**GC 谷底序列采集**（与"自动GC完成"同一路径）。
                    #   纯观测 append，不读回、不改 GC 行为；失败只留 debug 痕。
                    self._m493120_append_gc_trough(
                        rss_before=_rss, rss_after=_rss_after,
                        triggers=_triggers, objects=_collected,
                        pause_ms=_gc_pause_ms)
                except Exception as _se:
                    silent_exc(_se, "runtime_metrics.py:441", level="debug")
        else:
            # 未触发 ⇒ 只有"从告警恢复到正常"这一刻才留 INFO（重复调用不会再打）
            try:
                self._m403_alarm_transition(
                    _logger, "memory_detailed", False, "",
                    "[运行时指标] 内存告警解除（使用率 %.1f%%，RSS=%.1fMB）" % (_pct, _rss))
            except Exception as _se:
                silent_exc(_se, "runtime_metrics.py:441b", level="debug")
        return {"triggered": _triggered, "percent": _pct, "rss_mb": _rss,
                "growth_mb_per_min": round(_growth, 3), "gc_triggered": _gc_done,
                # ★364刀B1②③：闸因与回收读数一起返回（观测面可直接读）
                "triggers": list(_triggers), "rss_threshold_mb": _rss_thr,
                "auto_gc_last": (dict(_last_auto_gc[-1]) if _last_auto_gc else None),
                # ★427刀4：让读数**自带可比性** —— 不带窗口的 MB/min 无法判断
                #   是 5 分钟抖了一下还是真泄漏；不带相位会把启动阶跃当泄漏。
                "growth_window_sec": _grep427.get("window_sec"),
                "growth_window_samples": _grep427.get("window_samples"),
                "growth_phase": _grep427.get("phase"),
                "is_leak_signal": _grep427.get("is_leak_signal"),
                "rss_at_10min": _grep427.get("rss_at_10min"),
                "steady_growth_mb_per_min": _grep427.get("steady_growth_mb_per_min"),
                # ★433刀4：稳态斜率的真实窗口（秒）—— 与 steady_growth 同源，
                #   用于一眼看出"这个速率是几分钟算出来的"。
                "steady_window_sec": _grep427.get("steady_window_sec"),
                "uptime_sec": _grep427.get("uptime_sec"),
                # ★449刀1：判定明细（模式/稳态/瞬时/持续时长），观测面直接可读
                "m449_mode": _m449.get("mode") or "",
                "m449_steady_mb_per_min": _m449.get("steady"),
                "m449_instant_mb_per_min": _m449.get("instant"),
                "m449_held_sec": _m449.get("held_sec"),
                "m449_step_delta_mb": _m449.get("step_delta"),
                # ★450刀6：稳态窗覆盖率（判 leak 的前置条件，观测面必须能看见）
                "m449_steady_window_sec_read": _m449.get("steady_window_sec_read"),
                "m449_steady_cover_ok": _m449.get("steady_cover_ok")}

    # _m65_t2_get_system_load_done

    def get_snapshot(self) -> dict[str, Any]:
        """获取当前指标快照（供代码学习/健康报告查询）。"""
        with self._lock:
            _s = dict(self._metrics)
            _s["error_snapshots"] = list(self._metrics["error_snapshots"])
            _s["alerts"] = list(self._metrics["alerts"])
            _s["thread_count"] = threading.active_count()
            # ★418刀3①：与告警同口径（时间窗 + 含 0 值），避免两处算法漂移
            _s["lock_wait_avg_ms"] = _m418_lock_window_avg(
                self._lock_waits, self._lock_wait_ts, time.time())[0]
            _s["lock_wait_samples"] = _m418_lock_window_avg(
                self._lock_waits, self._lock_wait_ts, time.time())[1]
            # ★426 刀1：线程池清单（只读）。回答「每个池上限多少、实际起了几个、
            #   队列里排了几个」——改前只能靠 faulthandler 转储逐块数，且那份转储
            #   里同一批线程会重复出现（90 段 dump 不能相加）。这里直接按线程名前缀
            #   反查，一个进程一份，不重复。
            try:
                from utils.thread_budget import inventory as _m426_inv
                _inv = _m426_inv()
                _s["thread_pools"] = _inv.get("pools", [])
                _s["thread_budget_total"] = _inv.get("budget_total")
            except Exception as _e:
                silent_exc(_e, where="runtime_metrics::get_snapshot 426刀1", level="debug")
            return _s

    def get_history(self, limit: int = 120) -> list[dict[str, Any]]:
        """★B2：获取时间序列历史（供健康面板展示趋势、自适应调度看近期变化）。"""
        with self._lock:
            return list(self._history)[-limit:]

    def update_alert_thresholds(self, thresholds: dict[str, float]) -> None:
        """★B3：运行时更新告警阈值（供 config 热加载）。"""
        with self._lock:
            for _k, _v in thresholds.items():
                if _k in self._alert_thresholds and isinstance(_v, (int, float)):
                    self._alert_thresholds[_k] = float(_v)


# 模块级单例（双检锁）
_metrics: RuntimeMetrics | None = None
_metrics_lock = threading.Lock()


#: ★403刀4③：阈值告警状态机（key -> {"state": "normal"/"alarm", "last": ts}）
_M403_ALARM_STATE: dict = {}
#: 持续超阈值时的重复告警间隔（秒）—— 票面：30 秒内不重复打
_M403_ALARM_THROTTLE_S = 30.0

#: ★364刀B1③：最近 20 次自动 GC 的读数（进程内，供观测面读取）
_last_auto_gc: list = []


def get_runtime_metrics() -> RuntimeMetrics:
    """获取 RuntimeMetrics 单例。"""
    global _metrics
    if _metrics is None:
        with _metrics_lock:
            if _metrics is None:
                _metrics = RuntimeMetrics()
                _metrics.start()
    return _metrics


def shutdown_runtime_metrics() -> None:
    """★P0批次3：停止并复位 RuntimeMetrics 单例，满足器官零状态（规则4）。

    原停机流程只调用 get_runtime_metrics().stop() 释放线程，但全局变量 _metrics 仍持有
    已停止的实例，重启时 get_runtime_metrics() 会复用旧实例而非重建。此处显式置空，
    使下次获取重建全新零状态实例。
    """
    global _metrics
    _inst = _metrics
    _metrics = None
    if _inst is not None:
        _sd = getattr(_inst, "shutdown", None) or getattr(_inst, "stop", None)
        if _sd is not None:
            try:
                _sd()
            except Exception as _se:
                silent_exc(_se, "runtime_metrics.py:506", level="debug")


# ===== ★主线第67批 T4/P1：队列深度自适应降频机制 =====
#   背景：高负载时非关键操作（胃消化 / 器官扫描 / 代码学习 / 经验库清理 / 冷存 compaction）
#   仍按原频率执行，会与关键操作争抢 CPU 与 IO，形成「越忙越积压」的恶性循环。
#   机制：按负载等级自动拉长非关键操作的执行间隔；关键操作（对话 / 心跳 / 快照保存）
#   走白名单，任何等级下都不降频。
#   ★T0偏差：实测 L3 队列 0~52/300，任务书「队列深度 2000+」前提不成立；
#     本机制作为防御性能力实现，负载正常时完全不改变任何行为（LOW 系数 1.0）。

ADAPTIVE_FREQ_WHITELIST = ("对话响应", "心跳", "生命体征", "快照保存",
                           "chat", "heartbeat", "snapshot_save")

# 操作名 -> 正常间隔（秒）
ADAPTIVE_FREQ_BASE = {
    # ★487-1：stomach_digest 已从受管名单移除（消费类任务绝不暂停；
    #   PulseStomach 运行时仍会 register("stomach_digest", 30) 重新登记，
    #   其是否可被 CRITICAL 暂停由 ENABLE_M487_UNPAUSE_DIGEST 短路控制）。
    "organ_scan": 300.0,
    "code_learning": 60.0,
    "experience_cleanup": 300.0,
    "cold_compaction": 600.0,
}

# 负载等级 -> 间隔放大系数；None 表示暂停（不执行）
ADAPTIVE_FREQ_FACTOR = {"LOW": 1.0, "MEDIUM": 1.3, "HIGH": 2.0, "CRITICAL": None}
_VALID_LEVELS = ("LOW", "MEDIUM", "HIGH", "CRITICAL")

# ★B156-5 票④：队列深度告警值过期/去重参数
_QUEUE_DEPTH_STALE_TTL = 120.0        # 距上次真实采样 >120s 视为陈旧锁存，不告警
_QUEUE_DEPTH_STALE_TOL = 0            # 同值容差（=0：完全相同才判重复）
_QUEUE_DEPTH_ALERT_REPEAT_TTL = 600.0  # 同值告警最小间隔 600s（防 X-3 反复告警）
_QUEUE_DEPTH_ALERT_TTL = 600.0        # 告警值 fresh 窗口（写入 expires_at）


def _adaptive_enabled() -> bool:
    """自适应降频总开关（默认开）。关闭 → should_execute 恒 True，零行为变化。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_ADAPTIVE_FREQUENCY", True))
    except Exception as e:
        silent_exc(e, where="nucleus.runtime_metrics::_adaptive_enabled L582", level="debug")
        return True


def _m487_unpause_digest_on() -> bool:
    """★487-1：CRITICAL 等级下是否仍恒执行 stomach_digest（消费类任务不许停）。

    默认 False ⇒ 逐字回改前（stomach_digest 仍受 CRITICAL 暂停约束）。
    ★注意：仅删 ADAPTIVE_FREQ_BASE 里的条目**不足以**解除暂停——暂停由
    `CRITICAL → ADAPTIVE_FREQ_FACTOR["CRITICAL"]=None → get_interval 返回 inf`
    这一**等级级**机制驱动，与是否预登记无关。真正生效的是本短路。
    """
    try:
        import config
        return bool(getattr(config, "ENABLE_M487_UNPAUSE_DIGEST", False))
    except Exception as e:
        silent_exc(e, where="nucleus.runtime_metrics::_m487_unpause_digest_on", level="debug")
        return False


def _adaptive_threshold(name: str, default: float) -> float:
    try:
        import config
        return float(getattr(config, name, default) or default)
    except Exception as _e177:
        silent_exc(_e177, where="nucleus/runtime_metrics.py::_adaptive_threshold.1299", level="debug")
        return default


def assess_load_level(queue_depth=None, cpu_percent=None, memory_percent=None,
                      snapshot_saving: bool = False) -> str:
    """★T4：评估系统负载等级 -> LOW / MEDIUM / HIGH / CRITICAL。
    各维度取最高等级（保守优先）：任一维度告急即整体升级。"""
    _med = _adaptive_threshold("QUEUE_DEPTH_THRESHOLD_MEDIUM", 100)
    _high = _adaptive_threshold("QUEUE_DEPTH_THRESHOLD_HIGH", 200)
    _crit = _adaptive_threshold("QUEUE_DEPTH_THRESHOLD_CRITICAL", 300)
    _level = "LOW"

    if queue_depth is not None:
        try:
            _q = float(queue_depth)
            if _q >= _crit:
                _level = "CRITICAL"
            elif _q >= _high:
                _level = "HIGH"
            elif _q >= _med:
                _level = "MEDIUM"
        except (TypeError, ValueError) as _se:
            silent_exc(_se, "runtime_metrics.py:570", level="debug")

    if cpu_percent is not None:
        try:
            _c = float(cpu_percent)
            if _c > 85:
                _level = "CRITICAL"
            elif _c > 70 and _level != "CRITICAL":
                _level = "HIGH"
            elif _c > 50 and _level == "LOW":
                _level = "MEDIUM"
        except (TypeError, ValueError) as _se:
            silent_exc(_se, "runtime_metrics.py:582", level="debug")

    if memory_percent is not None:
        try:
            _m = float(memory_percent)
            if _m > 90 and _level != "CRITICAL":
                _level = "CRITICAL"
        except (TypeError, ValueError) as _se:
            silent_exc(_se, "runtime_metrics.py:590", level="debug")

    # 快照保存中：至少视为 MEDIUM（保存本身吃 IO，不宜再叠加非关键操作）
    if snapshot_saving and _level == "LOW":
        _level = "MEDIUM"
    return _level


class AdaptiveFrequencyController:
    """★T4：统一管理非关键操作的执行频率。
    用法：操作执行前 `if get_adaptive_controller().should_execute("stomach_digest"): ...`
    关键操作（白名单）恒返回 True，绝不被降频。"""

    def __init__(self) -> None:
        self._base = dict(ADAPTIVE_FREQ_BASE)
        self._last_run = {}
        self._level = "LOW"
        self._level_since = 0.0  # ★B156-5 票③：当前等级生效时刻（可观测）
        self._skipped = {}
        self._executed = {}
        self._skip_log_at = {}   # ★B156-5 票③：各操作跳过日志节流时间戳
        # ★366刀N2：暂停→解除双向留痕（同一 schema，供 live 复核成对读）
        self._pause_events: list = []
        self._paused_ops: dict = {}   # 操作名 → 被 CRITICAL 暂停的时刻

    def register(self, name: str, base_interval: float) -> None:
        """注册/覆盖一个非关键操作的正常间隔（秒）。"""
        self._base[str(name)] = float(base_interval or 0.0)

    def set_level(self, level: str) -> None:
        if level in _VALID_LEVELS:
            if level != self._level:
                _old = self._level
                _ts = time.time()
                # ★B156-5 票③：等级变化可观测（闭环是否随负载升降一目了然）
                try:
                    import logging
                    _logger = logging.getLogger("pulse.module.runtime_metrics")
                    _logger.info(f"[自适应降频] 负载等级变化: {_old} → {level}")
                except Exception as _e:
                    silent_exc(_e, "runtime_metrics.py:AdaptiveFrequencyController.set_level", level="debug")
                self._level = level
                self._level_since = _ts
                # ★366刀N2：双向留痕 —— 只有"进/出暂停"才是关键事件，普通升降仍走 INFO
                _was_paused = ADAPTIVE_FREQ_FACTOR.get(_old, 1.0) is None
                _now_paused = ADAPTIVE_FREQ_FACTOR.get(level, 1.0) is None
                if _now_paused and not _was_paused:
                    self._emit_pause_event("pause", scope="level", name="全局",
                                           from_level=_old, to_level=level,
                                           reason="负载达 CRITICAL ⇒ 非关键操作暂停")
                elif _was_paused and not _now_paused:
                    self._emit_pause_event("resume", scope="level", name="全局",
                                           from_level=_old, to_level=level,
                                           reason="负载回落 ⇒ 非关键操作恢复可执行")

    def get_level(self) -> str:
        return self._level

    def is_critical_op(self, name: str) -> bool:
        """关键操作判定（白名单，大小写不敏感）。"""
        _n = str(name or "")
        return any(_w.lower() in _n.lower() for _w in ADAPTIVE_FREQ_WHITELIST)

    def get_interval(self, name: str) -> float:
        """当前负载等级下的实际执行间隔；关键操作恒 0（不限流）。"""
        _base = float(self._base.get(str(name), 0.0) or 0.0)
        if self.is_critical_op(name):
            return 0.0
        if not _adaptive_enabled():
            return _base
        _f = ADAPTIVE_FREQ_FACTOR.get(self._level, 1.0)
        if _f is None:
            return float("inf")  # CRITICAL：暂停执行
        return _base * float(_f)

    def should_execute(self, name: str, now=None) -> bool:
        """是否应执行该操作。关键操作恒 True；开关关闭恒 True。"""
        if self.is_critical_op(name):
            return True
        # ★487-1：消费类 stomach_digest 在任何等级恒执行（越堵越要消费，不能拔排水泵）。
        #   开 ENABLE_M487_UNPAUSE_DIGEST 时，stomach_digest 永不进入 CRITICAL 暂停分支；
        #   开关关 ⇒ 不进入此分支，逐字回改前（CRITICAL 时仍按原机制暂停）。
        if str(name) == "stomach_digest" and _m487_unpause_digest_on():
            return True
        if not _adaptive_enabled():
            return True
        _iv = self.get_interval(name)
        if _iv == float("inf"):
            self._skipped[str(name)] = self._skipped.get(str(name), 0) + 1
            # ★366刀N2：登记"该操作已被暂停"，供恢复时成对留痕（重复暂停只更新首次时刻）
            self._paused_ops.setdefault(str(name), time.time())
            # ★B156-5 票③：CRITICAL 暂停属重要事件，按操作节流记 WARNING
            self._log_skip(name, True)
            return False
        _now = float(now if now is not None else time.time())
        _last = float(self._last_run.get(str(name), 0.0) or 0.0)
        if _last > 0 and (_now - _last) < _iv:
            self._skipped[str(name)] = self._skipped.get(str(name), 0) + 1
            # ★B156-5 票③：MEDIUM/HIGH 节流可观测（DEBUG，按操作节流）
            self._log_skip(name, False)
            return False
        self._last_run[str(name)] = _now
        self._executed[str(name)] = self._executed.get(str(name), 0) + 1
        # ★366刀N2：从"暂停"恢复执行 ⇒ 记 resume_exec（不受 300s 节流压制，低频关键事件）
        _paused_at = self._paused_ops.pop(str(name), None)
        if _paused_at is not None:
            self._emit_pause_event("resume_exec", scope="op", name=str(name),
                                   to_level=self._level,
                                   duration_s=round(max(0.0, _now - float(_paused_at)), 2),
                                   reason="操作恢复执行")
        return True

    def _emit_pause_event(self, event: str, *, scope: str, name: str,
                          from_level: str | None = None,
                          to_level: str | None = None,
                          duration_s: float | None = None,
                          reason: str = "") -> dict:
        """★366刀N2：暂停/解除事件的**统一 schema**（暂停、解除、操作恢复共用一套字段）。

        为什么要统一：过去"暂停"有 WARNING（`_log_skip`）、"解除"只有一条等级变化 INFO，
        两边字段各不相同，日志里配不成对 ⇒ 高压窗过去后无法回答"停了多久、有没有恢复"。
        `duration_s` 只在解除类事件有值（暂停类为 None）。
        """
        _rec = {"ts": time.time(), "event": str(event), "scope": str(scope),
                "name": str(name), "from_level": from_level,
                "to_level": to_level, "duration_s": duration_s,
                "reason": str(reason or "")[:120]}
        self._pause_events.append(_rec)
        if len(self._pause_events) > 50:
            del self._pause_events[:-50]
        try:
            import logging
            _logger = logging.getLogger("pulse.module.runtime_metrics")
            # ★493.92 刀3（P1）：**`duration=-s` 负值显示修复**。
            #
            # 根因不是「时间戳算负」（`:1344` 已有 `max(0.0, ...)` 保护），
            # 而是**格式串把 None 渲染成了负数形态**：
            #   旧：`_fmt = "... duration=%ss 因=%s"`，`duration_s=None` 时
            #       值位填 `"-"` ⇒ 拼出 `duration=-s`（看着像负数，实际是「无时长」）。
            # 修法（任务书要求：`pause` 时刻无时长则打印 `duration=进行中`）：
            #   · `None` ⇒ `duration=进行中`（暂停/观察类，尚未结束，无时长可言）；
            #   · 有值 ⇒ `duration=1370.5s`（单位由值自带，**不再在格式串里写死 `s`**）；
            #   · 负数（理论不该出现）⇒ 归零并标注 `(clamped)`，不静默藏起来。
            _dur = _rec["duration_s"]
            if _dur is None:
                _dur_txt = "进行中"
            else:
                _dv = float(_dur)
                if _dv < 0:
                    _dur_txt = "0s(clamped)"
                else:
                    _dur_txt = f"{_dv:g}s"
            _fmt = ("[自适应降频] %s scope=%s name=%s %s→%s"
                    " duration=%s 因=%s")
            _msg = _fmt % (_rec["event"], _rec["scope"], _rec["name"],
                           _rec["from_level"] or "-", _rec["to_level"] or "-",
                           _dur_txt, _rec["reason"] or "-")
            # 解除类事件用 INFO（要能在常规日志里看到），暂停类用 WARNING
            if _rec["event"] == "pause":
                _logger.warning(_msg)
            else:
                _logger.info(_msg)
        except Exception as _e:
            silent_exc(_e, "runtime_metrics.py:AdaptiveFrequencyController._emit_pause_event", level="debug")
        return _rec

    def get_pause_resume_events(self, limit: int = 20) -> list:
        """★366刀N2：读最近若干条暂停/解除事件（只读拷贝，供心跳/健康检查出口）。"""
        _n = max(1, int(limit))
        return [dict(x) for x in self._pause_events[-_n:]]

    def pause_resume_stats(self) -> dict:
        """★366刀N2：暂停/解除计数与当前挂起状态（只读）。

        `paused_ops` 是**当前仍被暂停**的操作（恢复时会被移出）；为空＝没有挂起暂停。
        计数按**事件次数**计，不去重（同一操作反复进出会多次计数）。
        """
        _cnt: dict = {}
        for _r in self._pause_events:
            _cnt[_r.get("event")] = int(_cnt.get(_r.get("event"), 0)) + 1
        return {"level": self._level, "since": self._level_since,
                "events": _cnt, "paused_ops": sorted(self._paused_ops),
                "paused_ops_n": len(self._paused_ops)}

    def _log_skip(self, name: str, paused: bool) -> None:
        """★B156-5 票③：should_execute 跳过可观测——节流后按级别记录。

        paused=True（CRITICAL 暂停）记 WARNING；否则 DEBUG。每个操作每 300s 至多一条，
        避免高频调用点（如代码学习每脉冲询问）刷屏。等级为 LOW 时不记录（无实际降频）。
        """
        if self._level == "LOW":
            return
        _now = time.time()
        _key = str(name)
        _last = float(self._skip_log_at.get(_key, 0.0) or 0.0)
        if _now - _last < 300.0:
            return
        self._skip_log_at[_key] = _now
        try:
            import logging
            _logger = logging.getLogger("pulse.module.runtime_metrics")
            if paused:
                _logger.warning(f"[自适应降频] 操作「{name}」已暂停(CRITICAL等级)")
            else:
                _logger.debug(f"[自适应降频] 操作「{name}」节流跳过(等级={self._level})")
        except Exception as _e:
            silent_exc(_e, "runtime_metrics.py:AdaptiveFrequencyController._log_skip", level="debug")

    def get_stats(self) -> dict:
        """控制器状态（等级 / 已注册操作 / 跳过与执行计数）。"""
        return {
            "level": self._level,
            "enabled": _adaptive_enabled(),
            "registered": sorted(self._base.keys()),
            "skipped": dict(self._skipped),
            "executed": dict(self._executed),
            "whitelist": list(ADAPTIVE_FREQ_WHITELIST),
        }


_ADAPTIVE_CONTROLLER = None


def get_adaptive_controller() -> AdaptiveFrequencyController:
    """AdaptiveFrequencyController 全局单例。"""
    global _ADAPTIVE_CONTROLLER
    if _ADAPTIVE_CONTROLLER is None:
        _ADAPTIVE_CONTROLLER = AdaptiveFrequencyController()
    return _ADAPTIVE_CONTROLLER

# _m67_t4_adaptive_done


# ===== ★主线第104批 T-104c（D169）：logger.ERROR -> error_snapshots 桥接 =====
# 现状偏差：此前仅 BasePulseOrgan._handle_pulse 的脉冲异常路径调用 record_error，
#   大量 logging.error(...) 仍不进 error_snapshots（"9类故障面板全盲"部分成立）。
# 机制：在框架根 logger("pulse") 挂一个 Handler，ERROR/CRITICAL 记录自动转成 error_snapshots，
#   面板/HTTP 即可见（health_ui 已在读 error_snapshots）。
# 安全：silent_exc 仅打 DEBUG 且不走 ERROR，本 Handler 不会形成递归。

class ErrorCaptureHandler(logging.Handler):
    """★T-104c：把 pulse.* 命名空间下 ERROR/CRITICAL 日志自动记入 error_snapshots。"""

    def __init__(self, level: int = logging.ERROR):
        super().__init__(level=level)
        self._reentrant = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._reentrant:
            return
        try:
            self._reentrant = True
            _rt = get_runtime_metrics()
            _tb = ""
            if record.exc_info:
                _tb = sanitize("".join(traceback.format_exception(*record.exc_info)))
            _rt.record_error(
                pulse_type=record.name or "log",
                error=sanitize(record.getMessage()),
                traceback_text=_tb,
                lock_held=False,
            )
        except Exception as _e:
            # 桥接失败绝不影响主链路；打节流 DEBUG，不递归 ERROR handler
            logging.getLogger("pulse.silent_except").debug("error_snapshot 桥接失败: %s", _e)
        finally:
            self._reentrant = False


_error_capture_installed = False


def install_error_capture(logger_name: str = "pulse") -> bool:
    """★T-104c：在框架根 logger 上安装 ErrorCaptureHandler（幂等）。返回是否本次新安装。"""
    global _error_capture_installed
    if _error_capture_installed:
        return False
    try:
        _lg = logging.getLogger(logger_name)
        for _h in _lg.handlers:
            if isinstance(_h, ErrorCaptureHandler):
                _error_capture_installed = True
                return False
        _h = ErrorCaptureHandler(level=logging.ERROR)
        _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        _lg.addHandler(_h)
        _error_capture_installed = True
        return True
    except Exception as _e:
        logging.getLogger("pulse.framework").warning("安装 ERROR 捕获失败: %s", _e)
        return False


# _m104c_error_capture_done
