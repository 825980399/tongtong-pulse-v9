# -*- coding: utf-8 -*-
"""
api_rate_limiter.py —— API限流器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 令牌桶算法限制外部API调用频率，防止超限
机制: 基于APIRateLimiter类实现，包含9个核心方法
定位: 外部调用防护层
"""

import contextlib
import threading

from nucleus._silent_except import silent_exc


class APIRateLimiter:
    """远程 API 限流器：并发信号量 + **per-account RPM 令牌桶**。

    ★493.77 刀3（烛微 493.76）：原实现只有 `threading.Semaphore(max_concurrent)`，
    `rate_limit_per_minute` 只是配置项**从未参与限流** ⇒ 同一 `ZHIPU_API_KEY`
    跨模型并发打满，触发 1302（账户速率）。

    现在：
      * `rate_limit_per_minute > 0` 时启用**滑动窗口令牌桶**（每 `account_key` 一个桶）；
      * `account_key` 默认 `"default"`（老调用方行为不变：仍只受并发限流）；
      * 桶满 ⇒ `acquire` 立即返回 False（由上层判 `rate_limited` 退避），**不阻塞等待**，
        避免令牌桶把主循环拖死。
    """

    def __init__(self, max_concurrent: int = 3,
                 rate_limit_per_minute: int = 0,
                 bucket_window_sec: float = 60.0):
        self._semaphore = threading.Semaphore(max_concurrent)
        self._max_concurrent = max_concurrent
        self._rpm = int(rate_limit_per_minute or 0)
        self._window = float(bucket_window_sec or 60.0)
        # account_key -> deque[ts]（滑动窗口）
        self._buckets: dict[str, "deque[float]"] = {}
        self._bucket_hits = 0
        self._bucket_rejects = 0
        self._total_acquired = 0
        self._total_released = 0
        self._lock = threading.Lock()

    def _bucket_allow(self, account_key: str) -> bool:
        """滑动窗口 RPM 判定（`_rpm<=0` 直接放行）。"""
        if self._rpm <= 0:
            return True
        import time as _t
        from collections import deque as _dq
        _now = _t.time()
        _key = str(account_key or "default")
        with self._lock:
            _b = self._buckets.get(_key)
            if _b is None:
                _b = _dq()
                self._buckets[_key] = _b
            while _b and (_now - _b[0]) > self._window:
                _b.popleft()
            if len(_b) >= self._rpm:
                self._bucket_rejects += 1
                return False
            _b.append(_now)
            self._bucket_hits += 1
            return True

    def acquire(self, timeout: float = 30.0, account_key: str | None = None) -> bool:
        """获取一个API调用许可，超时/桶满返回False。"""
        if not self._bucket_allow(str(account_key or "default")):
            return False
        if self._semaphore.acquire(timeout=timeout):
            with self._lock:
                self._total_acquired += 1
            return True
        return False

    def release(self):
        """释放API调用许可"""
        self._semaphore.release()
        with self._lock:
            self._total_released += 1

    def get_stats(self):
        with self._lock:
            in_use = self._total_acquired - self._total_released
        return {
            "max_concurrent": self._max_concurrent,
            "total_acquired": self._total_acquired,
            "total_released": self._total_released,
            "in_use": in_use,
        }


_api_limiter = None
_api_limiter_lock = threading.Lock()


def get_api_limiter() -> APIRateLimiter:
    global _api_limiter
    if _api_limiter is None:
        with _api_limiter_lock:
            if _api_limiter is None:
                # ★PHASE12-P1-5（2026-09-06）：20 → 8，并外置到 config。
                #   原硬编码 20 路并发打同一个 API Key，极易触发上游限流（429/超时），
                #   且失败重试会让并发路数不降反升。收敛到 8 并交由 config 控制，
                #   运维按上游配额直接调 REMOTE_API_CONFIG["max_concurrent"] 即可。
                # ★493.77 刀3：把 `rate_limit_per_minute` 真正接进限流（此前只是配置项）
                _api_limiter = APIRateLimiter(
                    max_concurrent=_read_max_concurrent(),
                    rate_limit_per_minute=_read_rpm())
    return _api_limiter


def _read_rpm() -> int:
    """读 `LLM_CALL_CONFIG["rate_limit_per_minute"]`；0/非法 ⇒ 0（不限流，向后兼容）。"""
    try:
        _v = get_llm_call_config().get("rate_limit_per_minute", 0)
        if isinstance(_v, bool) or not isinstance(_v, (int, float)):
            return 0
        return max(0, min(6000, int(_v)))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="api_rate_limiter::_read_rpm", level="debug")
        return 0


def _read_max_concurrent() -> int:
    """★PHASE12-P1-5：从 config.REMOTE_API_CONFIG 读取并发上限，失败回落 8。

    与 SafeEvolutionExecutor 的参数外置保持同一套路：
    延迟导入 config 规避循环导入；任何异常都回落保守值，绝不让配置问题
    拖垮远程调用链路（宁可用保守并发，也不能起不来）。
    """
    _default = 8
    try:
        import config as _cfg
        _raw = getattr(_cfg, "REMOTE_API_CONFIG", {})
        _val = _raw.get("max_concurrent", _default) if isinstance(_raw, dict) else _default
        if isinstance(_val, bool) or not isinstance(_val, (int, float)):
            return _default
        _val = int(_val)
        # 下界 1（至少允许一路），上界 64（超过即视为误填，无实际意义）
        return max(1, min(64, _val))
    except Exception as _e177:
        silent_exc(_e177, where="nucleus/api_rate_limiter.py::_read_max_concurrent.147", level="debug")
        return _default


def shutdown_api_limiter() -> None:
    """★P0批次3：复位 APIRateLimiter 单例，满足器官零状态（规则4）。

    原停机流程未清理该全局单例，重启时会复用带残留占用计数的旧实例。
    此处显式置空，使下次获取重建全新零状态实例。
    """
    global _api_limiter
    _api_limiter = None


def get_llm_call_config() -> dict:
    """★主线第8批 任务3 P2-56/57/58：读取 LLM_CALL_CONFIG，缺失回落保守默认。

    与 _read_max_concurrent 同套路：延迟导入 config 规避循环导入；任何异常都回落
    到与原硬编码一致的默认值，保证「配置缺失也能正常运行」。
    浅合并 timeout_by_purpose，避免上游只改部分用途超时导致 KeyError。
    """
    _default = {
        "default_model": "deepseek-v4-flash",
        "timeout_by_purpose": {
            "evolution": 30,
            "reflection": 60,
            "general": 60,
            "inner_world_refine": 15,
            "inner_world_chat": 20,
            "spiritual": 30,
            "controller": 10,
        },
        "enable_rate_limit": True,
        "rate_limit_per_minute": 20,
    }
    try:
        import config as _cfg
        _raw = getattr(_cfg, "LLM_CALL_CONFIG", None)
        if isinstance(_raw, dict):
            _merged = dict(_default)
            _merged.update(_raw)
            _t = _raw.get("timeout_by_purpose")
            if isinstance(_t, dict):
                _merged["timeout_by_purpose"] = {**_default["timeout_by_purpose"], **_t}
            return _merged
    except Exception as e:
        __import__("logging").getLogger(__name__).warning("api_rate_limiter.py:125: %s: %s", type(e).__name__, e)
    return _default


def account_key_for(api_key: str, api_url: str = "") -> str:
    """★493.79 刀2：按 **API Key 指纹**分桶（同一 Key 跨模型共享一个桶 = 治 1302）。

    - key 为空 ⇒ `"default"`（不臆造）；
    - 厂商前缀从 `api_url` 推断（bigmodel→zhipu、deepseek→deepseek、volces→ark、
      scnet→scnet），推断不出用 `"generic"`；
    - 只取 sha256 前 12 位，**不泄露 key**。
    """
    _k = str(api_key or "")
    if not _k:
        return "default"
    import hashlib
    _u = str(api_url or "").lower()
    if "bigmodel" in _u:
        _v = "zhipu"
    elif "deepseek" in _u:
        _v = "deepseek"
    elif "volces" in _u:
        _v = "ark"
    elif "scnet" in _u:
        _v = "scnet"
    elif "modelscope" in _u:
        _v = "modelscope"
    elif "aliyuncs" in _u:
        _v = "bailian"
    else:
        _v = "generic"
    return f"{_v}-{hashlib.sha256(_k.encode('utf-8')).hexdigest()[:12]}"


@contextlib.contextmanager
def api_rate_limited(enabled: bool = True, acquire_timeout: float = 30.0,
                     account_key: str | None = None):
    """★主线第8批 任务3 P2-58：统一远程 API 并发限流接入点（上下文管理器）。

    在 enable_rate_limit 时获取/释放全局 API 并发许可（APIRateLimiter 信号量），
    与 PulseLung 既有的 acquire/release 行为一致；关闭时直接放行（零副作用）。
    各 LLM 调用方统一用 `with api_rate_limited(...)` 接入，取代散落的硬编码。
    """
    if not enabled:
        yield False
        return
    _limiter = get_api_limiter()
    # ★493.77 刀3：account_key 让「同一 API Key 跨模型」共享一个令牌桶（治 1302）
    _acquired = _limiter.acquire(timeout=acquire_timeout, account_key=account_key)
    try:
        yield _acquired
    finally:
        if _acquired:
            _limiter.release()
