# -*- coding: utf-8 -*-
"""493.33 刀2：器官锁持有期间的外部 IO 预算（纯函数、零副作用、可单测）。

背景（烛微第三十一阶段实测，pid42044，09:49→17:33）：L2 背压 851 次拒绝 /
2229 次超限放行，``InfoField._m479_lock_wait`` 单次最大 **1,724,497 ms
(=28.74 min)**、413 次累计 119,162,915 ms。

★定位结论（与任务书「内在世界某个操作持锁时间太长」的差异）：
- 等待的不是 ``PulseInnerWorld`` 自己那把 ``_conversation_memory_lock``
  （``PulseInnerWorld.py:11215/11242`` 两小段，衰减循环与写盘都在锁外），
  而是 ``nucleus/field/InfoField.py:1498`` 的**每器官串行锁** ``_lk``：
  ``_dispatch_handler`` 在 ``_lk.acquire()`` 之后、``_lk.release()`` 之前
  调用 ``_call_handler_safe``（:1510），即**整个 handler 都持锁**。
- 持锁最久的 handler 是 ``PulseInnerWorld.on_pulse``（:546）→
  ``_generate_branch_with_model``（:16498），里面有两段外部阻塞 IO：
  ``ChannelConcurrency.acquire(blocking=True, timeout=45)``（:16717-16719）
  与 ``safe_http_json(timeout=45)``（:16733-16736）。单个 handler 最多可
  持器官锁 ~90s；L2 8 线程排队等待同一器官锁 ⇒ 累计/最大等待被放大。
- 28.7min 是**单次**最大值（不是 7h 累计），但代码里没有能持锁 28.7min 的
  长循环；只能说「测得一次超长等待」，无法从磁盘遥测证明是哪一行持了 28.7min
  （这三个数只在 docs/烛微*分析报告 里，是上一代进程的内存读数）。

★最小修复（遵守任务书 §六「不动 InfoField 派发/节流核心」）：
  不去改 ``_dispatch_handler`` / ``_admit_layer_task``，而是在持锁 handler
  一侧把外部 IO 限时：渠道许可等待 45s→5s、HTTP 45s→10s，超时即快速失败
  返回 None（原有 ``if not _m32_slot: return None`` 分支已是这个语义），
  并加纯观测：handler 耗时 >1s 记 WARNING。

本模块只放纯判据，供 PulseInnerWorld 调用与单测，不触碰派发核心。
"""
from __future__ import annotations

#: 渠道许可等待上限（秒）。默认 5s，0/负数表示不启用限时（回退原 45s）。
CHANNEL_PERMIT_TIMEOUT_SEC = 5.0
#: 内在世界分支生成的 HTTP 上限（秒）。
HTTP_TIMEOUT_SEC = 10.0
#: 持锁 handler 耗时告警线（毫秒），对应任务书「单次锁等待 <1s」。
SLOW_HANDLER_WARN_MS = 1000.0


def bounded_timeout(requested_sec: float, cap_sec: float) -> float:
    """把请求的超时压到预算内。cap<=0 表示不启用（原样返回）。"""
    _r = float(requested_sec)
    _c = float(cap_sec)
    if _c <= 0:
        return _r
    return min(_r, _c)


def slow_handler_verdict(elapsed_ms: float,
                         warn_ms: float = SLOW_HANDLER_WARN_MS) -> dict:
    """纯判据：handler 是否超时。用于 WARNING 与观测，不改行为。"""
    _e = float(elapsed_ms)
    return {"elapsed_ms": round(_e, 3), "warn_ms": float(warn_ms),
            "slow": _e > float(warn_ms),
            "over_budget_ms": round(max(0.0, _e - float(warn_ms)), 3)}


def io_budget(channel_sec: float, http_sec: float,
              permit_cap: float = CHANNEL_PERMIT_TIMEOUT_SEC,
              http_cap: float = HTTP_TIMEOUT_SEC) -> dict:
    """给定原始超时，返回限速后的预算与削减量（可单测、可审计）。"""
    _p = bounded_timeout(channel_sec, permit_cap)
    _h = bounded_timeout(http_sec, http_cap)
    return {
        "channel_permit_sec": _p, "http_sec": _h,
        "channel_saved_sec": round(float(channel_sec) - _p, 3),
        "http_saved_sec": round(float(http_sec) - _h, 3),
        "max_lock_hold_sec": round(_p + _h, 3),
        "note": "器官锁内最大外部 IO 时长；原为 channel+http=90s",
    }


def summarize_lock_waits(samples) -> dict:
    """★493.469 A184-6：锁等待样本汇总（p95/最长/样本数）。

    p95 采用 nearest-rank：排序后取索引 ceil(0.95*n)-1（n>=1）。
    空样本返回 samples=0 / p95_ms=0.0 / max_ms=0.0（不编造非零）。
    """
    _vals = []
    try:
        for _v in (samples or []):
            try:
                _f = float(_v)
            except (TypeError, ValueError) as _e_bad:
                from nucleus._silent_except import silent_exc
                silent_exc(_e_bad, where="lock_budget.summarize_lock_waits.sample", level="debug")
                continue
            if _f >= 0:
                _vals.append(_f)
    except Exception as _e_sw:
        from nucleus._silent_except import silent_exc
        silent_exc(_e_sw, where="lock_budget.summarize_lock_waits", level="debug")
        _vals = []
    if not _vals:
        return {"samples": 0, "p95_ms": 0.0, "max_ms": 0.0, "avg_ms": 0.0}
    _vals.sort()
    _n = len(_vals)
    import math as _math
    _idx = max(0, min(_n - 1, int(_math.ceil(0.95 * _n)) - 1))
    return {
        "samples": _n,
        "p95_ms": round(_vals[_idx], 3),
        "max_ms": round(_vals[-1], 3),
        "avg_ms": round(sum(_vals) / _n, 3),
    }
