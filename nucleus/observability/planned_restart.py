# -*- coding: utf-8 -*-
"""493.32 刀3：每 N 小时「计划内重启」判据（纯函数、零副作用、默认关闭）。

背景：493.31 把 1.54h +1605MB 定性为「native 分配主导」，493.32 用
tracemalloc replay 证伪（``tools/m49332_native_probe.py``：GC 浅口径只覆盖
8.15%，``json.dumps`` 单轮 ~835MB 大 str 才是真实峰值）。实测 RSS 是**启动
30~90min 的爬坡**后进入平台（gen0 8.55h 仅 +461MB、health_snapshot
``is_leak_signal=false``），不是无界泄漏。

因此本模块不把「重启」当根治，只作为可选的兜底容器：
- 默认 ``interval_hours <= 0`` ⇒ 恒不重启（零回归）；
- 判据只看**挂钟 uptime**（不依赖 RSS 阈值，避免与既有 12GB 自重启互相打架）；
- 纯函数，可单测，不读盘、不写盘、不 log、不 exit。

调用方（main.py 10s tick）负责在返回 True 时打日志并走既有
``_spawn_self_restart()`` + ``sys.exit(0)`` 路径。
"""
from __future__ import annotations

#: 默认关闭（0 小时）。任务书的「每 N 小时计划内重启」是可选项，不是默认行为。
PLANNED_RESTART_INTERVAL_HOURS = 0.0
#: 单次进程生命周期内最多触发 1 次（防抖，避免重启循环）。
PLANNED_RESTART_MAX_PER_PROCESS = 1


def should_planned_restart(
    uptime_sec: float,
    interval_hours: float = PLANNED_RESTART_INTERVAL_HOURS,
    already_restarted: int = 0,
    max_per_process: int = PLANNED_RESTART_MAX_PER_PROCESS,
) -> dict:
    """纯判据：是否应执行「计划内重启」。

    Args:
        uptime_sec: 进程挂钟运行秒数（``time.time() - psutil.Process().create_time()``）。
        interval_hours: 计划间隔小时；<=0 表示功能关闭。
        already_restarted: 本进程已触发次数。
        max_per_process: 每进程上限。

    Returns:
        {should, reason, interval_hours, uptime_hours, next_due_hours}
    """
    _iv = float(interval_hours or 0.0)
    _up_h = max(0.0, float(uptime_sec)) / 3600.0
    if _iv <= 0:
        return {"should": False, "reason": "disabled_by_default",
                "interval_hours": _iv, "uptime_hours": round(_up_h, 4),
                "next_due_hours": None}
    if already_restarted >= max_per_process:
        return {"should": False, "reason": "per_process_cap_reached",
                "interval_hours": _iv, "uptime_hours": round(_up_h, 4),
                "next_due_hours": None}
    if _up_h < _iv:
        return {"should": False, "reason": "not_due_yet",
                "interval_hours": _iv, "uptime_hours": round(_up_h, 4),
                "next_due_hours": round(_iv - _up_h, 4)}
    return {"should": True, "reason": "uptime_interval_due",
            "interval_hours": _iv, "uptime_hours": round(_up_h, 4),
            "next_due_hours": 0.0}
