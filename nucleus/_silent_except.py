# -*- coding: utf-8 -*-
"""★主线第78批 T2：静默异常统一可见化。

把全项目的 `except ...: pass`（静默吞掉异常）改为 `silent_exc(e, where)`，
记录异常类型与信息，不再让错误无声消失（铁律10：核心文件禁 except:pass）。

灰度开关：config.FEATURE['enable_silent_except_logging']（默认 True=开启=记录）。
关闭时退回原 `pass` 行为（零回归）。所有调用均走 DEBUG 级，生产默认日志级别下
不刷屏，仅在开启 DEBUG 时可见——既「不再静默」又「不 intrusion 热路径」。
"""
import logging

try:
    from config import FEATURE as _FEATURE
except Exception:  # pragma: no cover - 配置缺失时安全降级
    _FEATURE = {}


_M49390_SOFT_LAST: dict[str, float] = {}
_M49390_SOFT_WINDOW_SEC = 60.0


def _m49390_note_soft_safe(where: str, e: BaseException) -> None:
    """★493.90 刀4（P2，补 493.88 偏差9）：把 warning 级静默异常喂给 G3 软伤队列。

    三条硬约束（任务书）：
      (a) **防递归**：`note_soft` 内部抛异常时**绝不再回调 `silent_exc`**
          （否则 silent_exc → note_soft → silent_exc 无限递归）；
      (b) **限流**：同一 `where` 60s 内最多 1 条（避免热路径刷爆软伤队列）；
      (c) **只报 warning**：debug/info 级一律不报（量太大且无用户可见影响）。

    开关关（默认）时立即返回，**零行为**。
    """
    try:
        import config as _c
        if not bool(getattr(_c, "ENABLE_M49390_SOFT_REPORT_WIRING", False)):
            return
        import time as _t
        _now = _t.time()
        _k = str(where or "")[:120]
        _last = float(_M49390_SOFT_LAST.get(_k) or 0.0)
        if _now - _last < _M49390_SOFT_WINDOW_SEC:
            return
        _M49390_SOFT_LAST[_k] = _now
        # 限流表有界（防内存泄漏）
        if len(_M49390_SOFT_LAST) > 512:
            for _old in list(_M49390_SOFT_LAST)[:256]:
                _M49390_SOFT_LAST.pop(_old, None)
        from nucleus.soft_injury import note_soft as _note
        # 只传类型名（不传异常文本，避免把敏感信息写进软伤库）
        _note("silent_exc", "soft_observe",
              _evidence=f"{type(e).__name__} @{_k}")
    except Exception:  # noqa: BLE001
        # ★必须**绝不**回调 silent_exc（防无限递归）；这里是本函数唯一的静默点，
        #   由上方 BLE001 豁免指令（noqa 注释）与下方说明共同说明其必要性。
        return


def silent_exc(e: Exception, where: str = "", level: str = "debug") -> None:
    """记录一处被静默捕获的异常（类型 + 信息 + 位置）。

    where 形如 "main.py:29"，便于回溯。level 控制日志级别（默认 debug，不刷屏）；
    调用方可传 "warning" 提升可见度。灰度关闭时直接返回（复现原 pass 行为）。

    ★493.90 刀4：`level="warning"` 且 `ENABLE_M49390_SOFT_REPORT_WIRING=True` 时，
    额外喂一条 G3 软伤（带 60s 同 where 限流 + 防递归）。
    """
    if not _FEATURE.get("enable_silent_except_logging", True):
        return
    _lvl = level if level in ("debug", "info", "warning", "error", "critical") else "debug"
    getattr(logging.getLogger("pulse.silent_except"), _lvl)(
        f"[静默异常可见化] {where} {type(e).__name__}: {e}"
    )
    # ★493.90 刀4：只有 warning 才进软伤（debug/info 量太大一律不报）
    if _lvl == "warning":
        _m49390_note_soft_safe(where, e)
