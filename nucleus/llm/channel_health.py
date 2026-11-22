# -*- coding: utf-8 -*-
"""
channel_health.py —— 渠道健康度

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: LLM渠道健康监测与熔断管理
机制: 基于ChannelHealthTracker类实现，包含9个核心方法
定位: LLM治理层
"""

from __future__ import annotations

import threading
import time

from nucleus._silent_except import silent_exc


def _m49382_next_day_zero_ts(now: float | None = None) -> float:
    """★493.82 刀7（小林 2026-11-20 20:59 裁决）：**次日 00:00:00** 的本地时间戳。

    为什么不用「固定 300 秒」：免费渠道当天额度耗尽（403 Free quota exhausted）后，
    5 分钟就放行 ⇒ 又被拉起来继续打已耗尽的渠道 ⇒ 跨轮累计到 48 次空烧
    （20:52-20:58 现场实测）。改成「熔断到次日 0 点」，既止损又不浪费次日
    免费额度重置后可以再用的机会。
    """
    _now = time.time() if now is None else float(now)
    _lt = time.localtime(_now)
    _today_zero = time.mktime(
        (_lt.tm_year, _lt.tm_mon, _lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return _today_zero + 86400.0


class ChannelHealthTracker:
    """渠道健康度跟踪器（内存态、线程安全）。"""

    def __init__(
        self,
        window_size: int = 10,
        circuit_break_threshold: int = 3,
        circuit_break_seconds: float = 300.0,
        circuit_break_until_next_day: bool = True,
    ) -> None:
        self.window_size = window_size
        self.circuit_break_threshold = circuit_break_threshold
        self.circuit_break_seconds = circuit_break_seconds
        # ★493.82 刀7：True ⇒ 熔断到**次日 0 点**（默认，按小林裁决）；
        #   False ⇒ 回退旧的「固定 circuit_break_seconds」（灰度/回滚开关）。
        self.circuit_break_until_next_day = bool(circuit_break_until_next_day)
        self._lock = threading.Lock()
        # name -> {"success": int, "fail": int, "consecutive_fail": int,
        #          "total_latency": float, "calls": int, "open_until": float}
        self._stats: dict[str, dict] = {}

    # ---------- 内部 ----------
    def _slot(self, name: str) -> dict:
        return self._stats.setdefault(
            name,
            {
                "success": 0,
                "fail": 0,
                "consecutive_fail": 0,
                "total_latency": 0.0,
                "calls": 0,
                "open_until": 0.0,
            },
        )

    # ---------- 写 ----------
    def record(self, name: str, success: bool, latency: float = 0.0,
               detail: str = "", status_code: int | None = None) -> None:
        """记录一次调用结果并更新健康度。

        ★493.92 项2（P1，治 493.92 刀1 的 E 类缺口）：
        原实现**根本不写 `last_error`**——`llm_channel_state.json` 里的
        `last_error=http_error` 是**别的组件**写的，只记了分类名，
        **看不出是 400/401/403/429/5xx 哪种**（刀1 的 E 类 7 条全卡在这）。

        现在：失败时若传了 `detail` / `status_code`，写进
        `last_error`（形如 `http=400 Access denied for model ...`）与
        `last_status_code`；**不传则行为不变**（旧调用零影响）。

        参数：
          · `detail`：错误体前 N 字（调用方自行脱敏，**不要传 key**）；
          · `status_code`：HTTP 状态码（能拿到就传，拿不到留 None）。
        """
        with self._lock:
            s = self._slot(name)
            s["calls"] += 1
            s["total_latency"] += max(0.0, float(latency or 0.0))
            if success:
                s["success"] += 1
                s["consecutive_fail"] = 0
                s["open_until"] = 0.0
                s["last_error"] = ""        # ★成功即清（保持「最近一次」语义）
                s["last_status_code"] = None
            else:
                s["fail"] += 1
                s["consecutive_fail"] += 1
                # ★493.92 项2：把错误明细落进 last_error（**不再只有分类名**）
                if status_code is not None or detail:
                    _parts = []
                    if status_code is not None:
                        _parts.append(f"http={int(status_code)}")
                    if detail:
                        _parts.append(str(detail)[:160])
                    s["last_error"] = " ".join(_parts)
                    s["last_status_code"] = (int(status_code)
                                             if status_code is not None else None)
                if s["consecutive_fail"] >= self.circuit_break_threshold:
                    # ★493.90 刀4：记录本次是否为**首次**打开（原 open_until<=0），
                    #   用于「同一渠道一次打开只记 1 条软伤」。
                    _m49390_first_open = float(s.get("open_until") or 0.0) <= 0.0
                    # ★493.82 刀7：熔断到**次日 0 点**（不再固定 300 秒）
                    if self.circuit_break_until_next_day:
                        s["open_until"] = _m49382_next_day_zero_ts()
                        s["break_reason"] = (
                            f"连续失败 {s['consecutive_fail']} 次熔断，"
                            f"**次日 00:00 自动恢复**（免费额度次日重置）")
                    else:
                        s["open_until"] = time.time() + self.circuit_break_seconds
                        s["break_reason"] = (
                            f"连续失败 {s['consecutive_fail']} 次熔断，"
                            f"{self.circuit_break_seconds:.0f}s 后半开")
                    # ★493.90 刀4（补 493.88 偏差9）：熔断置位喂 G3 软伤。
                    #   只在**首次打开**（原 open_until<=0）时记 1 条，避免每轮重记。
                    if _m49390_first_open:
                        try:
                            import config as _c49390
                            if bool(getattr(_c49390,
                                            "ENABLE_M49390_SOFT_REPORT_WIRING",
                                            False)):
                                from nucleus.soft_injury import note_soft as _ns
                                _ns("channel_health", "soft_degraded",
                                    _evidence=(f"channel={name} "
                                               f"reason={s.get('break_reason')}"))
                        except Exception as _e49390:  # noqa: BLE001
                            silent_exc(_e49390,
                                       where="channel_health::note_soft",
                                       level="debug")

    # ---------- 读 ----------
    def is_available(self, name: str) -> bool:
        """渠道当前是否可用（未熔断或熔断已到期）。

        ★493.82 刀7：按日熔断时加**双重判定**——`open_until` 已过，或
        「熔断日期 ≠ 今天」（跨日视为恢复）。后者防「进程跨天运行时
        `open_until` 因时钟/夏令时微差差几毫秒仍然不可用」。
        """
        with self._lock:
            s = self._stats.get(name)
            if not s:
                return True
            _ou = float(s.get("open_until", 0.0) or 0.0)
            if _ou <= 0:
                return True
            _now = time.time()
            if _now >= _ou:
                return True
            if self.circuit_break_until_next_day:
                _a, _b = time.localtime(_now), time.localtime(_ou)
                # **只有「今天已经晚于 open_until 所在日」才算跨日恢复**；
                #   `open_until` 在明天时今天当然不可用（初版写 `!=` 导致熔断形同失效）。
                if (_a.tm_year, _a.tm_yday) > (_b.tm_year, _b.tm_yday):
                    return True
            return False

    def success_rate(self, name: str) -> float:
        """成功率（无调用记录时返回 1.0，视为健康）。"""
        with self._lock:
            s = self._stats.get(name)
            if not s or s["calls"] == 0:
                return 1.0
            return s["success"] / s["calls"]

    def avg_latency(self, name: str) -> float:
        """平均延迟（秒）。"""
        with self._lock:
            s = self._stats.get(name)
            if not s or s["calls"] == 0:
                return 0.0
            return s["total_latency"] / s["calls"]

    def consecutive_fails(self, name: str) -> int:
        with self._lock:
            s = self._stats.get(name)
            return int(s["consecutive_fail"]) if s else 0

    def snapshot(self) -> dict:
        """全量健康度快照（日志 / 诊断用）。

        ★493.82 刀7：补 `open_until` / `break_reason`——否则日志里只能看到
        `available=False`，看不出「是熔断到次日 0 点」还是「永久失效」。
        """
        with self._lock:
            _now = time.time()
            _out = {}
            for k, v in self._stats.items():
                _ou = float(v.get("open_until", 0.0) or 0.0)
                _avail = _now >= _ou
                if not _avail and self.circuit_break_until_next_day and _ou > 0:
                    _a, _b = time.localtime(_now), time.localtime(_ou)
                    if (_a.tm_year, _a.tm_yday) > (_b.tm_year, _b.tm_yday):
                        _avail = True
                _out[k] = {
                    "success_rate": (v["success"] / v["calls"]) if v["calls"] else 1.0,
                    "avg_latency": (v["total_latency"] / v["calls"]) if v["calls"] else 0.0,
                    "consecutive_fail": v["consecutive_fail"],
                    "calls": v["calls"],
                    "available": _avail,
                    "open_until": _ou,
                    "break_reason": v.get("break_reason", ""),
                    # ★493.92 项2：暴露最近一次错误明细（刀1 的 E 类缺口靠这两个字段解）
                    "last_error": v.get("last_error", ""),
                    "last_status_code": v.get("last_status_code"),
                }
            return _out

    def reset(self, name: str | None = None) -> None:
        """清零指定渠道（或全部）健康度。"""
        with self._lock:
            if name is None:
                self._stats.clear()
            else:
                self._stats.pop(name, None)


# ========== ★480 刀1：进程级单例（channel_client 上报口） ==========
#
# 为什么要有这一层：
#   `nucleus/reasoning/channel_client.py::_report_health` 每次渠道调用都执行
#   `from nucleus.llm.channel_health import get_channel_health`，但本模块此前
#   **只有类、没有这个函数** ⇒ 每次都 ImportError ⇒ 被 silent_exc 吞成 DEBUG
#   ⇒「渠道健康度」这本账从来没被写进去过，`is_available()` 永远 True、
#   `success_rate()` 永远 1.0，熔断机制等于不存在。
#
# 为什么参数从 config 取：
#   `organs/body/PulseLung._get_channel_health()` 早就用
#   `config.REMOTE_API_CHANNELS["health"]` 的 window_size / threshold / seconds
#   构造自己的实例。单例必须用**同一份参数**，否则两本账口径不同。
#   ★但实例仍各自持有（本刀不合并 PulseLung 的实例）—— 合并会改 core 文件
#     的读路径，风险与本刀收益不成正比，留作后续单独立项。
_GLOBAL_TRACKER: ChannelHealthTracker | None = None
_GLOBAL_LOCK = threading.Lock()


def _build_tracker_from_config() -> ChannelHealthTracker:
    """按 config.REMOTE_API_CHANNELS["health"] 构造；取不到就用类默认值。"""
    _kw = {}
    try:
        import config as _cfg
        _h = (getattr(_cfg, "REMOTE_API_CHANNELS", None) or {}).get("health", {}) or {}
        _kw = {
            "window_size": int(_h.get("window_size", 10)),
            "circuit_break_threshold": int(_h.get("circuit_break_threshold", 10)),
            "circuit_break_seconds": float(_h.get("circuit_break_seconds", 300)),
            # ★493.82 刀7：按日熔断（默认 True）；False 回退固定秒数
            "circuit_break_until_next_day": bool(
                _h.get("circuit_break_until_next_day", True)),
        }
    except Exception as _e:
        silent_exc(_e, where="channel_health::_build_tracker_from_config",
                   level="debug")
        _kw = {}
    try:
        return ChannelHealthTracker(**_kw)
    except Exception as _e:
        silent_exc(_e, where="channel_health::_build_tracker_from_config 构造",
                   level="warning")
        return ChannelHealthTracker()


def get_channel_health() -> ChannelHealthTracker:
    """取进程级共享的渠道健康度跟踪器（惰性构造，线程安全）。

    返回对象与 `PulseLung._get_channel_health()` 的实例**互不影响**，
    但参数同源（同一份 config），口径不会分叉。
    """
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is not None:
        return _GLOBAL_TRACKER
    with _GLOBAL_LOCK:
        if _GLOBAL_TRACKER is None:
            _GLOBAL_TRACKER = _build_tracker_from_config()
    return _GLOBAL_TRACKER


def reset_channel_health() -> None:
    """丢弃单例并把统计清零（测试 / 热重载用）。"""
    global _GLOBAL_TRACKER
    with _GLOBAL_LOCK:
        if _GLOBAL_TRACKER is not None:
            try:
                _GLOBAL_TRACKER.reset()
            except Exception as _e:
                silent_exc(_e, where="channel_health::reset_channel_health",
                           level="debug")
        _GLOBAL_TRACKER = None
