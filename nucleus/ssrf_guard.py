# -*- coding: utf-8 -*-
"""
ssrf_guard.py —— SSRF防护

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 服务器端请求伪造防护与URL校验
机制: 函数式模块，包含4个工具函数
定位: 安全治理层
"""

import ipaddress
import json
import logging
import socket
import threading
import time                    # ★493.98 刀9：DNS 缓存 TTL / 熔断计时
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

#: ★382刀10（T-382-SSRF分类）：三类拦截分开计数 —— 改前三类混在一起（实测 DNS_FAIL 27 /
#:   PRIVATE_ADDR 2 / 其他 4），只能靠人肉匹配中文文案，没法做趋势。
#:   ★只加计数、不改任何判定：`is_safe_http_url` 的返回值与语义逐字不变。
_M382_BLOCK_COUNTS = {"DNS_FAIL": 0, "PRIVATE_ADDR": 0, "OTHER": 0}
_M382_BLOCK_LOCK = threading.Lock()


def _m382_bump(kind: str) -> None:
    """★382刀10（T-382-SSRF分类）：给某一类拦截计数（容错：任何异常都不影响判定）。"""
    try:
        with _M382_BLOCK_LOCK:
            _M382_BLOCK_COUNTS[str(kind)] = int(
                _M382_BLOCK_COUNTS.get(str(kind), 0)) + 1
    except Exception as _be:
        # ★382刀10：计数失败绝不影响安全判定，但**不许静默**（铁律176/cw2 门禁）
        silent_exc(_be, where="ssrf_guard::_m382_bump", level="debug")


def ssrf_block_stats() -> dict:
    """★382刀10（T-382-SSRF分类）：三类拦截计数快照 + 合计（供诊断/日报读取）。"""
    try:
        with _M382_BLOCK_LOCK:
            _d = dict(_M382_BLOCK_COUNTS)
    except Exception as _de:
        silent_exc(_de, where="ssrf_guard::ssrf_block_stats", level="debug")
        _d = {}
    _d["total"] = sum(int(v) for v in _d.values())
    return _d


def reset_ssrf_block_stats() -> None:
    """★382刀10（T-382-SSRF分类）：清空计数（**仅供测试/诊断**）。"""
    with _M382_BLOCK_LOCK:
        for _k in list(_M382_BLOCK_COUNTS):
            _M382_BLOCK_COUNTS[_k] = 0

try:  # ★360刀0-2：埋点失败要留痕，但守卫本身不能被埋点依赖拖垮
    from nucleus._silent_except import silent_exc
except Exception:  # pragma: no cover —— 守卫模块必须自洽
    def silent_exc(_e, where="", level="warning"):
        logging.getLogger("pulse").getChild(__name__).warning("silent_exc 不可用(%s): %s", where, _e)

_LOGGER = logging.getLogger("pulse").getChild(__name__)


# 允许抓取的协议
_ALLOWED_SCHEMES = ("http", "https")

# 受信任主机（管理员显式配置，非外部输入派生）：
# - config.REMOTE_API_CONFIG.api_url 主机（用户自有模型接口，可能是本地 Ollama / 局域网 vLLM）
# - 本地 Ollama 服务主机（ollama_base_url，默认 localhost:11434）
# 这些主机即使解析到私网/环回也允许访问（本地优先部署是核心用法）。
# 但云元数据 169.254.169.254 / 0.0.0.0 / link-local 始终硬拒绝，防凭据泄漏。
_TRUSTED_HARD_BLOCK = {"169.254.169.254", "0.0.0.0", "::1", "::", "fe80::1"}
_TRUSTED_CACHE = None


def _trusted_hosts() -> set:
    """受信任主机集合（缓存）。仅包含管理员在配置中显式声明的端点。"""
    global _TRUSTED_CACHE
    if _TRUSTED_CACHE is not None:
        return _TRUSTED_CACHE
    _hosts = {"localhost", "127.0.0.1"}
    try:
        import config as _cfg
        _api = getattr(_cfg, "REMOTE_API_CONFIG", {}).get("api_url", "")
        if _api:
            _h = urlparse(_api).hostname
            if _h:
                _hosts.add(_h.lower())
        # ★第98批 T-98a：渠道池每个渠道的 api_url 同样是管理员显式配置的模型接口，
        #   与顶层单端点同属「本地优先部署」语义（火山方舟/智谱等 SaaS 端点）。
        #   原实现只取顶层 REMOTE_API_CONFIG.api_url，漏掉了渠道池，导致 ark 等
        #   渠道主机不在受信任集合 → 落入 DNS 解析 → 生产环境把火山域名解析到内网
        #   IP 时被 SSRF 防护误拦（渠道失败率 33%）。此处补齐，使所有配置过的模型
        #   端点都享受「私网/环回豁免」（仍强制 http/https，且云元数据等保留地址
        #   始终在 _TRUSTED_HARD_BLOCK 中硬拒绝）。
        for _ch in getattr(_cfg, "REMOTE_API_CHANNELS", {}).get("default_channels", []) or []:
            _cu = (_ch or {}).get("api_url", "")
            if _cu:
                _chh = urlparse(_cu).hostname
                if _chh:
                    _hosts.add(_chh.lower())
        # ★第98批 T-98a：显式额外白名单开关（默认含火山方舟域名）。运维可在不改代码
        #   的情况下追加受信任主机/域名。见 config.SSRF_TRUSTED_EXTRA_HOSTS。
        for _h in getattr(_cfg, "SSRF_TRUSTED_EXTRA_HOSTS", ()) or ():
            if _h:
                _hosts.add(_h.lower())
        _ollama = getattr(_cfg, "OLLAMA_BASE_URL", "") or "http://localhost:11434"
        _oh = urlparse(_ollama).hostname
        if _oh:
            _hosts.add(_oh.lower())
    except Exception as e:
        # ★主线第77批：受信任主机解析失败必须留痕。
        #   此处为 fail-closed（集合变小 → 判定更严格），安全方向正确；
        #   但静默会导致「合法 API 被拒却查不到原因」，排查成本极高。
        # ★493.129 P1-13：升 warning（方向仍是 fail-closed，只加可见性）
        _LOGGER.warning("受信任主机集合解析失败（按最小集合处理）: %s: %s",
                        type(e).__name__, e)
    _TRUSTED_CACHE = _hosts
    return _hosts


#: ★493.98 刀9：DNS 解析超时（秒）——`getaddrinfo` 本身无 timeout，靠线程池兜
_M49398_DNS_TIMEOUT_S = 3.0
#: 负缓存 TTL（秒）——同一 host 的成功/失败都缓存，避免 26 次重复解析
_M49398_DNS_TTL_S = 60.0
#: 同 host 连续失败达到此次数 ⇒ 熔断（TTL 内直接拒，不再发 DNS 查询）
_M49398_DNS_FAIL_THRESHOLD = 3

#: host -> (expire_ts, ok: bool, why: str, addrs: tuple)
_M49398_DNS_CACHE: dict = {}
#: host -> (连续失败次数, opened_at, cooldown_s)
#: ★493.110 刀2（G-36-N1）：由 `(count, last_ts)` 扩为三元组——加**冷却期**与**退避档位**。
#:   改前判据只看 count ⇒ 累计 3 次失败后**本进程内永久拒**（熔断后不再解析，
#:   清计数又只在成功分支 ⇒ 死锁）。现在 count 达阈值后还要看
#:   `now - opened_at < cooldown_s`：冷却到期就放行一次 half-open 试探。
_M49398_DNS_FAIL: dict = {}
_DNS_CACHE_LOCK = None


def _m493110_cfg_num(name: str, default: float) -> float:
    """★493.110 刀2：读熔断参数（只有 None 才算缺省；0 是有效值）。"""
    try:
        import config as _c
        _v = getattr(_c, name, None)
        return float(default if _v is None else _v)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::_m493110_cfg_num.%s" % name, level="debug")
        return float(default)


def _m493110_fail_threshold() -> int:
    return max(1, int(_m493110_cfg_num("M493110_DNS_CIRCUIT_FAIL_THRESHOLD",
                                       _M49398_DNS_FAIL_THRESHOLD)))


def _m493110_cooldown_s() -> float:
    return max(0.0, _m493110_cfg_num("M493110_DNS_CIRCUIT_COOLDOWN_S", 30.0))


def _m493110_max_s() -> float:
    return max(_m493110_cooldown_s(),
               _m493110_cfg_num("M493110_DNS_CIRCUIT_MAX_S", 600.0))


def _m49398_dns_lock():
    """懒初始化锁（避免模块导入期建锁带来的 fork 问题）。"""
    global _DNS_CACHE_LOCK
    if _DNS_CACHE_LOCK is None:
        import threading
        _DNS_CACHE_LOCK = threading.Lock()
    return _DNS_CACHE_LOCK


def _m49398_dns_fast_fail_on() -> bool:
    """★493.98 刀9：DNS 快速失败开关（默认开；关 ⇒ 逐字回旧的无超时同步解析）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M493100_DNS_FAST_FAIL", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::_m49398_dns_fast_fail_on", level="debug")
        return True


def _m49398_dns_resolve(host: str):
    """★493.98 刀9：**有超时 + 负缓存 + 熔断**的 DNS 解析。

    返回 `(ok: bool, why: str, addrs: tuple)`：
      · ok=True  ⇒ `addrs` 为解析到的地址字符串元组，`why=""`；
      · ok=False ⇒ `why` 为 **`dns_timeout`** / **`dns_unresolved`** /
        **`dns_circuit_open`**（细分，不塞一个桶）。

    为什么必须熔断：实测 `lite.duckduckgo.com` 在 TUN 环境下 26 次解析全失败
    （有时私网 `192.168.50.53`、有时解析不出来），每次都等满 3s ⇒ 单轮被拖到分钟级。
    """
    _h = str(host or "").strip().lower()
    if not _h:
        return False, "dns_unresolved", ()

    if not _m49398_dns_fast_fail_on():
        # 回滚路径：旧行为（无 timeout、无缓存）
        try:
            _infos = socket.getaddrinfo(_h, None)
        except socket.gaierror as _e_rb:
            # 回滚路径也要计数（否则 DNS 失败在 `ssrf_block_stats` 里看不见）
            _m382_bump("DNS_FAIL")
            silent_exc(_e_rb, where="ssrf_guard::_m49398_dns_resolve.rollback",
                       level="debug")
            return False, "dns_unresolved", ()
        return True, "", tuple(str(_i[4][0]) for _i in _infos)

    _now = time.time()
    with _m49398_dns_lock():
        # ① 缓存命中（成功/失败都缓存）
        _c = _M49398_DNS_CACHE.get(_h)
        if _c and float(_c[0]) > _now:
            return bool(_c[1]), str(_c[2]), tuple(_c[3] or ())
        # ② 熔断：连续失败达阈值**且仍在冷却期内**才拒。
        #   ★493.110 刀2（G-36-N1）：改前只看 count ⇒ 累计 3 次后永久拒（死锁）。
        #   现在冷却到期（`now - opened_at >= cooldown_s`）一律**放行一次 half-open 试探**：
        #   成功 ⇒ 下面 `_ok` 分支 pop；失败 ⇒ 重新计时并翻倍退避。
        _f = _M49398_DNS_FAIL.get(_h)
        if _f:
            _f_count = int(_f[0]) if len(_f) > 0 else 0
            _f_opened = float(_f[1]) if len(_f) > 1 else 0.0
            _f_cd = (float(_f[2]) if len(_f) > 2 else _m493110_cooldown_s())
            if (_f_count >= _m493110_fail_threshold()
                    and _now - _f_opened < max(0.0, _f_cd)):
                return False, "dns_circuit_open", ()

    # ③ 有超时的解析（线程池 + future.result(timeout)）
    _ok = False
    _why = "dns_unresolved"
    _addrs = ()
    try:
        import concurrent.futures as _cf
        global _M49398_DNS_POOL
        if _M49398_DNS_POOL is None:
            _M49398_DNS_POOL = _cf.ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="dns49398")
        _fut = _M49398_DNS_POOL.submit(socket.getaddrinfo, _h, None)
        try:
            _infos = _fut.result(timeout=_M49398_DNS_TIMEOUT_S)
            _addrs = tuple(str(_i[4][0]) for _i in _infos)
            _ok = True
            _why = ""
        except _cf.TimeoutError as _e_to:
            silent_exc(_e_to, where="ssrf_guard::_m49398_dns_resolve.timeout",
                       level="debug")
            _why = "dns_timeout"
            _fut.cancel()
        except socket.gaierror as _e_dns:
            silent_exc(_e_dns, where="ssrf_guard::_m49398_dns_resolve.gaierror",
                       level="debug")
            _why = "dns_unresolved"
        except Exception as _e_oth:  # noqa: BLE001
            silent_exc(_e_oth, where="ssrf_guard::_m49398_dns_resolve.other",
                       level="warning")
            _why = "dns_unresolved"
    except Exception as _e_pool:  # noqa: BLE001
        silent_exc(_e_pool, where="ssrf_guard::_m49398_dns_resolve.pool",
                   level="warning")
        # 线程池建不起来 ⇒ 退化同步（宁可慢，不可全拒）
        try:
            _infos = socket.getaddrinfo(_h, None)
            _addrs = tuple(str(_i[4][0]) for _i in _infos)
            _ok = True
            _why = ""
        except socket.gaierror as _e_dg:
            _m382_bump("DNS_FAIL")
            silent_exc(_e_dg, where="ssrf_guard::_m49398_dns_resolve.degrade",
                       level="debug")
            _ok, _why = False, "dns_unresolved"

    # ④ 写缓存 + 计数
    with _m49398_dns_lock():
        _M49398_DNS_CACHE[_h] = (_now + _M49398_DNS_TTL_S, _ok, _why, _addrs)
        if _ok:
            _M49398_DNS_FAIL.pop(_h, None)
        else:
            # ★493.110 刀2（G-36-N1）：`(count, opened_at, cooldown_s)` 三元组。
            #   首次跨过阈值 ⇒ 首档冷却；half-open 再失败 ⇒ 翻倍（上限 MAX_S）。
            _prev = _M49398_DNS_FAIL.get(_h)
            _n = (int(_prev[0]) + 1) if _prev else 1
            _thr = _m493110_fail_threshold()
            if _n >= _thr:
                _prev_cd = (float(_prev[2]) if _prev and len(_prev) > 2
                            else _m493110_cooldown_s())
                if _prev and int(_prev[0]) >= _thr:
                    _cd = min(max(_prev_cd, _m493110_cooldown_s()) * 2.0,
                              _m493110_max_s())
                else:
                    _cd = _m493110_cooldown_s()
            else:
                _cd = _m493110_cooldown_s()
            _M49398_DNS_FAIL[_h] = (_n, _now, _cd)
    return _ok, _why, _addrs


#: DNS 解析线程池（模块级单例）
_M49398_DNS_POOL = None


def shutdown_dns_pool(wait: bool = True) -> None:
    """★493.387 刀6：退出时有界关闭 dns49398 线程池（幂等、异常自吞；总等待≤1.0s）。"""
    global _M49398_DNS_POOL
    try:
        with _m49398_dns_lock():
            _p = _M49398_DNS_POOL
            _M49398_DNS_POOL = None
        if _p is None:
            return
        try:
            _p.shutdown(wait=False, cancel_futures=True)
        except Exception as _e_sh:
            silent_exc(_e_sh, "ssrf_guard.shutdown_dns_pool.shutdown", level="debug")
        _deadline = time.time() + 1.0
        for _t in list(getattr(_p, "_threads", ()) or ()):
            _rem = _deadline - time.time()
            if _rem <= 0:
                break
            try:
                _t.join(timeout=min(0.25, _rem))
            except Exception as _e_j:
                silent_exc(_e_j, "ssrf_guard.shutdown_dns_pool.join", level="debug")
    except Exception as _e:
        silent_exc(_e, "ssrf_guard.shutdown_dns_pool", level="debug")


def m49398_dns_stats() -> dict:
    """★493.98 刀9：DNS 缓存/熔断统计（供 health / 诊断读）。"""
    with _m49398_dns_lock():
        _now = time.time()
        return {
            "enabled": _m49398_dns_fast_fail_on(),
            "timeout_s": _M49398_DNS_TIMEOUT_S,
            "ttl_s": _M49398_DNS_TTL_S,
            "fail_threshold": _M49398_DNS_FAIL_THRESHOLD,
            "cache_entries": len(_M49398_DNS_CACHE),
            "cached_live": sum(1 for _v in _M49398_DNS_CACHE.values()
                               if float(_v[0]) > _now),
            "cached_neg": sum(1 for _v in _M49398_DNS_CACHE.values()
                              if float(_v[0]) > _now and not _v[1]),
            "fail_streaks": {k: int(v[0]) for k, v in _M49398_DNS_FAIL.items()},
            "circuit_open_hosts": [k for k, v in _M49398_DNS_FAIL.items()
                                   if int(v[0]) >= _M49398_DNS_FAIL_THRESHOLD],
        }


def reset_dns_cache_for_tests() -> None:
    """单测用清空（不动活体状态的其他部分）。"""
    with _m49398_dns_lock():
        _M49398_DNS_CACHE.clear()
        _M49398_DNS_FAIL.clear()


# ========== ★493.444 A165：搜索源 HTTP 层按 host 熔断 + 健康检查 ==========
# 总开关默认 False：关时 safe_get_with_hops 不读不写本段任何状态/日志（逐字同基线）。
_M49444_LOCK = None
#: host -> {count: 连续失败次数, opened_at: 最近失败时间, cooldown_s: 当前冷却, blocked_logged: bool}
_M49444_HOSTS: dict[str, dict[str, Any]] = {}
_M49444_STATS: dict[str, int] = {
    "blocked": 0, "opened": 0, "probe_success": 0, "probe_fail": 0,
}


def _m49444_lock():
    global _M49444_LOCK
    if _M49444_LOCK is None:
        _M49444_LOCK = threading.Lock()
    return _M49444_LOCK


def _m49444_circuit_on() -> bool:
    """★493.444 A165：搜索源 HTTP 熔断总开关（默认 False；关=零行为变化）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M49444_SEARCH_SOURCE_CIRCUIT", False))
    except Exception as _e:
        silent_exc(_e, where="ssrf_guard::_m49444_circuit_on", level="debug")
        return False


def _m49444_fail_threshold() -> int:
    return max(1, int(_m493110_cfg_num("M49444_SEARCH_CIRCUIT_FAIL_THRESHOLD", 3)))


def _m49444_cooldown_s() -> float:
    return max(0.0, _m493110_cfg_num("M49444_SEARCH_CIRCUIT_COOLDOWN_S", 30.0))


def _m49444_max_s() -> float:
    return max(_m49444_cooldown_s(),
               _m493110_cfg_num("M49444_SEARCH_CIRCUIT_MAX_S", 600.0))


def _m49444_host_of(url_or_host: Any) -> str:
    _s = str(url_or_host or "").strip()
    if not _s:
        return ""
    if "://" in _s:
        try:
            return str(urlparse(_s).hostname or "").strip().lower()
        except ValueError as _e:
            silent_exc(_e, where="ssrf_guard::_m49444_host_of", level="debug")
            return ""
    return _s.split("/")[0].split(":")[0].strip().lower()


def _m49444_record_http_failure(host_or_url: Any, now: float | None = None) -> None:
    """记录一次 HTTP 源失败：连续失败达阈值 → 熔断；half-open 再失败 → 冷却翻倍（封顶 MAX_S）。"""
    if not _m49444_circuit_on():
        return
    _h = _m49444_host_of(host_or_url)
    if not _h:
        return
    try:
        _now = float(now) if now is not None else time.time()
        _thr = _m49444_fail_threshold()
        _base = _m49444_cooldown_s()
        _max = _m49444_max_s()
        _evt = None
        with _m49444_lock():
            _prev = _M49444_HOSTS.get(_h) or {"count": 0, "opened_at": 0.0,
                                              "cooldown_s": _base}
            _prev_n = int(_prev.get("count", 0) or 0)
            _n = _prev_n + 1
            if _n >= _thr:
                _prev_cd = float(_prev.get("cooldown_s", _base) or _base)
                if _prev_n >= _thr:
                    _cd = min(max(_prev_cd, _base) * 2.0, _max)
                    _M49444_STATS["probe_fail"] = int(
                        _M49444_STATS.get("probe_fail", 0)) + 1
                    _evt = ("probe_fail", _n, _cd)
                else:
                    _cd = _base
                    _M49444_STATS["opened"] = int(
                        _M49444_STATS.get("opened", 0)) + 1
                    _evt = ("opened", _n, _cd)
            else:
                _cd = _base
            _M49444_HOSTS[_h] = {"count": _n, "opened_at": _now,
                                 "cooldown_s": _cd, "blocked_logged": False}
        if _evt is not None:
            if _evt[0] == "probe_fail":
                _LOGGER.warning(
                    "circuit_open HTTP 搜索源 half-open 试探失败 host=%s "
                    "fail_streak=%d cooldown=%.1fs", _h, _evt[1], _evt[2])
            else:
                _LOGGER.warning(
                    "circuit_open HTTP 搜索源熔断 host=%s fail_streak=%d "
                    "cooldown=%.1fs", _h, _evt[1], _evt[2])
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::_m49444_record_http_failure", level="debug")


def _m49444_record_http_success(host_or_url: Any) -> None:
    """HTTP 成功：清除该 host 失败连击；若原为熔断/half-open ⇒ 恢复闭合。"""
    if not _m49444_circuit_on():
        return
    _h = _m49444_host_of(host_or_url)
    if not _h:
        return
    try:
        _thr = _m49444_fail_threshold()
        _recovered = False
        with _m49444_lock():
            _prev = _M49444_HOSTS.pop(_h, None)
            if _prev is not None and int(_prev.get("count", 0) or 0) >= _thr:
                _M49444_STATS["probe_success"] = int(
                    _M49444_STATS.get("probe_success", 0)) + 1
                _recovered = True
        if _recovered:
            _LOGGER.info("circuit_closed HTTP 搜索源恢复 host=%s", _h)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::_m49444_record_http_success", level="debug")


def _m49444_circuit_allow(host_or_url: Any) -> tuple[bool, str]:
    """请求前检查：熔断冷却期内拒；冷却到期放行一次 half-open 试探。"""
    if not _m49444_circuit_on():
        return True, ""
    _h = _m49444_host_of(host_or_url)
    if not _h:
        return True, ""
    try:
        _now = time.time()
        _thr = _m49444_fail_threshold()
        _blocked = False
        _rem = 0.0
        _log_now = False
        with _m49444_lock():
            _e = _M49444_HOSTS.get(_h)
            if _e is not None and int(_e.get("count", 0) or 0) >= _thr:
                _cd = float(_e.get("cooldown_s", _m49444_cooldown_s()) or 0.0)
                _opened = float(_e.get("opened_at", 0.0) or 0.0)
                _rem = _opened + _cd - _now
                if _rem > 0.0:
                    _blocked = True
                    _M49444_STATS["blocked"] = int(
                        _M49444_STATS.get("blocked", 0)) + 1
                    if not _e.get("blocked_logged"):
                        _e["blocked_logged"] = True
                        _log_now = True
        if _blocked:
            if _log_now:
                _LOGGER.warning(
                    "circuit_open HTTP 搜索源熔断冷却中 host=%s remaining=%.1fs",
                    _h, _rem)
            return False, "circuit_open: 源熔断"
        return True, ""
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::_m49444_circuit_allow", level="debug")
        return True, ""


def m49444_search_circuit_stats() -> dict:
    """★493.444 刀2：只读健康检查（对齐 m49398_dns_stats 形态；不写路径/不触发请求）。"""
    try:
        _now = time.time()
        _thr = _m49444_fail_threshold()
        _base = _m49444_cooldown_s()
        _max = _m49444_max_s()
        _hosts: dict[str, Any] = {}
        _streaks: dict[str, int] = {}
        _open: list[str] = []
        _half: list[str] = []
        with _m49444_lock():
            _entries = dict(_M49444_HOSTS)
            _stats = dict(_M49444_STATS)
        for _h, _e in sorted(_entries.items()):
            _n = int(_e.get("count", 0) or 0)
            _cd = float(_e.get("cooldown_s", _base) or _base)
            _opened = float(_e.get("opened_at", 0.0) or 0.0)
            _rem = 0.0
            if _n >= _thr:
                _rem = max(0.0, _opened + _cd - _now)
                if _rem > 0.0:
                    _state = "open"
                    _open.append(_h)
                else:
                    _state = "half_open"
                    _half.append(_h)
            else:
                _state = "closed"
            _hosts[_h] = {
                "state": _state,
                "fail_streak": _n,
                "cooldown_s": round(_cd, 3),
                "remaining_s": round(_rem, 3),
                "half_open": _state == "half_open",
                "opened_at": round(_opened, 3),
            }
            _streaks[_h] = _n
        return {
            "enabled": _m49444_circuit_on(),
            "fail_threshold": _thr,
            "cooldown_s": _base,
            "max_s": _max,
            "hosts": _hosts,
            "fail_streaks": _streaks,
            "circuit_open_hosts": sorted(_open),
            "half_open_hosts": sorted(_half),
            "circuit_blocked_total": int(_stats.get("blocked", 0)),
            "circuit_open_events": int(_stats.get("opened", 0)),
            "half_open_probe_success": int(_stats.get("probe_success", 0)),
            "half_open_probe_fail": int(_stats.get("probe_fail", 0)),
        }
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::m49444_search_circuit_stats", level="debug")
        return {"enabled": False, "hosts": {}, "fail_streaks": {},
                "circuit_open_hosts": [], "half_open_hosts": []}


#: 别名：health/诊断读入口
m49444_search_circuit_health = m49444_search_circuit_stats


def reset_m49444_search_circuit_for_tests() -> None:
    """★493.444：单测重置（仅清内存熔断状态/统计，不触盘/不触网络）。"""
    try:
        with _m49444_lock():
            _M49444_HOSTS.clear()
            for _k in list(_M49444_STATS):
                _M49444_STATS[_k] = 0
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::reset_m49444_search_circuit_for_tests",
                   level="debug")


def is_safe_http_url(url: str) -> tuple[bool, str]:
    """
    返回 (是否允许, 拒绝原因)。

    仅允许公网 http/https；解析主机后拒绝任何非公网地址
    （环回 / 私网 / 链路本地 / 保留 / 组播 / 未指定）。
    例外：管理员在配置中显式声明的模型接口 / 本地 Ollama 主机（见 _trusted_hosts）
    即使解析到私网/环回也允许，以支持本地优先部署；但云元数据等保留地址始终硬拒绝。
    """
    try:
        parsed = urlparse(url)
    except ValueError as _e177:
        silent_exc(_e177, where="nucleus/ssrf_guard.py::is_safe_http_url.347", level="debug")
        return False, "URL 解析失败"

    if parsed.scheme not in _ALLOWED_SCHEMES:
        _m382_bump("OTHER")
        return False, f"不支持的协议: {parsed.scheme}"

    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "缺少主机名"

    # 硬安全底线：云元数据 / 未指定 / 保留地址，即使“受信任”也拒绝
    if host in _TRUSTED_HARD_BLOCK:
        _m382_bump("PRIVATE_ADDR")
        return False, f"拒绝云元数据/保留地址: {host}"

    # 受信任主机（管理员显式配置）：允许私网/环回，仍要求 http/https（上方已校验）
    if host in _trusted_hosts():
        return True, ""

    # ★493.98 刀9（E-01，G-21）：**DNS 负缓存 + 超时 + 熔断**。
    #   改前 `socket.getaddrinfo(host, None)` **没有 timeout** —— DNS 卡住就
    #   阻塞整轮（历史上有 5 条私网解析 + 443 超时，肺锁被放大到 512s）。
    #   现在走 `_m49398_dns_resolve`：60s 负缓存 + 3s 超时 + 连续 3 次失败熔断。
    _dns_ok, _dns_why, _dns_addrs = _m49398_dns_resolve(host)
    if not _dns_ok:
        _m382_bump("DNS_FAIL")
        return False, _dns_why

    for addr in (_dns_addrs or ()):
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as _m369_e:
            silent_exc(_m369_e, where="nucleus/ssrf_guard.py:is_safe_http_url",
                       level="debug")
            continue
        # 注：2001::1（Teredo 占位）is_global=False，仍会被正确拦截。
        if not ip.is_global:
            _m382_bump("PRIVATE_ADDR")
            return False, f"private_ip: {host} -> {addr}"

    return True, ""


# ══════════════════════════════════════════════════════════════════════
# ★493.94 刀2（P0，H2S-02）：**统一出站 URL 守卫**（所有「打开/抓取」出口唯一守门）
# ══════════════════════════════════════════════════════════════════════
#
# 与 `is_safe_http_url` 的分工（**本批不接线，接线是 B1 / H2S-04**）：
#   · `is_safe_http_url`：既有实现，做 DNS 解析 + `is_global` 判定，
#     **不校验白名单**，且被 40+ 处调用（模型端点/下载等），不能随便改语义；
#   · `validate_outbound_url`：**新增**，面向「用户可控 URL 的出站访问」
#     （open_url / deep_search），做**静态**校验 + **严格白名单**，
#     **不做 DNS**（可离线单测；DNS 层由调用方按需叠加 is_safe_http_url）。
#
# 洞鉴指出的三个绕过点，这里逐条堵住：
#   H32 `split("/")[2]` 取 host → 改用 `urlparse(url).hostname`
#   `_wildcard_match` 的 `re.search` 子串匹配 → 改为**精确 host 或 `.suffix`**
#   `https://allowed@evil/` userinfo → 显式拒绝
#
# **fail-closed**：白名单为空 ⇒ **全部拒绝**（刀3 的语义「空即拒」）。

#: 本批新增：默认拒绝的 IP 字面量族（其实整个「IP 字面量」都拒，见 :_is_ip_literal）
_M49394_HARD_BLOCK_HOSTS = {
    "169.254.169.254",     # AWS/阿里云元数据
    "0.0.0.0",             # 未指定
    "::", "::1",           # IPv6 未指定 / 环回
    "metadata.google.internal",
}


def _m49394_host_in_list(host: str, patterns) -> bool:
    """★493.94 刀2：**精确 host 或 `.suffix` 后缀**匹配（**禁止子串匹配**）。

    语义（与任务书一致）：
      · `pattern == "baidu.com"` ⇒ 命中 `baidu.com` 与 `www.baidu.com`；
      · 命中要求**点边界**：`evilbaidu.com` **不命中** `baidu.com`；
      · pattern 写成 `.baidu.com` 与 `baidu.com` **等价**（前导点会被剥掉）。

    为什么不用 `re.search`：`re.search("baidu.com", "evil.example/?next=https://a.baidu.com/")`
    会命中——子串匹配把「查询串里提到白名单域名」当成「主机是白名单」，这正是
    洞鉴 §4.1 第 7 条用例要防的绕过。
    """
    _h = str(host or "").strip().lower().rstrip(".")
    if not _h:
        return False
    for _p in (patterns or ()):
        _pp = str(_p or "").strip().lower().lstrip(".").rstrip(".")
        if not _pp:
            continue
        if _h == _pp or _h.endswith("." + _pp):
            return True
    return False


def _m49394_is_ip_literal(host: str) -> bool:
    """★493.94 刀2：host 是否为 **IP 字面量**（v4 或 v6，含方括号包裹的 v6）。"""
    _h = str(host or "").strip()
    if _h.startswith("[") and _h.endswith("]"):
        _h = _h[1:-1]
    if not _h:
        return False
    try:
        ipaddress.ip_address(_h)
        return True
    except ValueError:
        # 不是 IP 字面量（最常见路径：普通域名）——**做一次计数**而不是空 return。
        # ★493.314 刀3：普通域名必抛，已有 _m382_bump 计数，删掉重复的 silent_exc 记账。
        _m382_bump("NOT_IP_LITERAL")
        return False


def validate_outbound_url(url: str,
                          whitelist=None,
                          blacklist=None,
                          enforce_whitelist: bool = True) -> tuple[bool, str]:
    """★493.94 刀2（P0，H2S-02）：**统一出站 URL 校验**（所有「打开/抓取」出口唯一守门）。

    返回 `(是否允许, 拒绝原因)`——与 `is_safe_http_url` 同签名，便于 B1 接线时直接替换。

    参数：
      · `whitelist` / `blacklist`：显式传入优先；`None` 时读
        `config.CONTROLLER_PERMISSION["url_whitelist" / "url_blacklist"]`。

    判定顺序（**任一不过即拒**）：
      1. `urlparse(url).hostname` 取 host（**不用** `split("/")[2]`，堵 H32）；
      2. 协议只允许 `http` / `https`（`file:` / `\\\\host\\share` / `javascript:` 全拒）；
      3. 拒绝 **userinfo**（`https://allowed@evil/` → host 是 evil，不能靠 user 混过去）；
      4. 拒绝 **IP 字面量**（含 `127.0.0.1` / `192.168.1.1` / `169.254.169.254`）；
      5. 拒绝硬黑名单（云元数据 / 未指定 / `::1`）；
      6. 黑名单命中 ⇒ 拒绝（**黑优先于白**）；
      7. **白名单为空 ⇒ 拒绝**（fail-closed；这是刀3「空即拒」的落地点）；
      8. 白名单命中（精确 / `.suffix`）⇒ 放行；否则拒绝。

    **不做 DNS**：本函数是**静态**校验，可离线单测、不会因 DNS 污染误判。
    DNS 层的 `is_global` 判定由调用方按需叠加 `is_safe_http_url`（B1 会两层都过）。
    """
    # ---- 读白/黑名单 ----
    _wl = whitelist
    _bl = blacklist
    if _wl is None or _bl is None:
        try:
            import config as _c
            _perm = getattr(_c, "CONTROLLER_PERMISSION", {}) or {}
            if _wl is None:
                _wl = _perm.get("url_whitelist") or []
            if _bl is None:
                _bl = _perm.get("url_blacklist") or []
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="ssrf_guard::validate_outbound_url.cfg",
                       level="debug")
            _wl = _wl if _wl is not None else []
            _bl = _bl if _bl is not None else []

    # ---- ① hostname（不是 split）----
    _raw = str(url or "").strip()
    if not _raw:
        return False, "空 URL"
    try:
        _p = urlparse(_raw)
    except ValueError as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::validate_outbound_url.parse",
                   level="debug")
        return False, "URL 解析失败"

    # ---- ①b 长度上限（★493.94 裁决1 补3）----
    if len(_raw) > 2048:
        return False, f"URL 过长（{len(_raw)} > 2048）"

    # ---- ①c 控制字符（★493.94 裁决1 补3）----
    # 控制字符（0x00-0x1f、0x7f）在浏览器/urllib 里可能被截断或解释成别的语义
    # （如 `%00` 之后的路径被忽略），是典型的解析器差异绕过面。
    if any(ord(_ch) < 0x20 or ord(_ch) == 0x7f for _ch in _raw):
        return False, "URL 含控制字符"

    # ---- ② 协议 ----
    _scheme = str(_p.scheme or "").lower()
    if _scheme not in _ALLOWED_SCHEMES:
        return False, f"不支持的协议: {_scheme or '<无>'}（仅允许 http/https）"

    # ---- ②b 端口（★493.94 裁决1 补1）----
    # 只允许默认端口（None）/ 80 / 443。非标端口（:8080/:0/:99999）一律拒——
    # 内网服务大多跑在非标端口，放行等于给 SSRF 开侧门。
    # 注意：`parsed.port` 对 `:99999` 会抛 ValueError（超出 0-65535），必须捕获。
    try:
        _port = _p.port
    except ValueError as _e_port:
        silent_exc(_e_port, where="ssrf_guard::validate_outbound_url.port",
                   level="debug")
        return False, "端口非法（超出 0-65535）"
    if _port is not None and int(_port) not in (80, 443):
        return False, f"拒绝非标端口: {_port}（只允许默认/80/443）"

    # ---- ③ userinfo ----
    # `https://zhihu.com@evil.example/` ⇒ username="zhihu.com", hostname="evil.example"
    # 这类 URL 在浏览器里会把 zhihu.com 当「用户名」、真正访问 evil.example，
    # 但人眼容易误读成「访问知乎」⇒ 一律拒绝，不给「看起来像白名单」的机会。
    if _p.username is not None or _p.password is not None:
        return False, "拒绝含 userinfo 的 URL（形如 https://allowed@evil/）"

    _host = str(_p.hostname or "").strip().lower().rstrip(".")
    if not _host:
        return False, "缺少主机名"

    # ---- ③b host 长度 / label / IDNA（★493.94 裁决1 补3）----
    # 253 = DNS 全名上限；63 = 单 label 上限。超限的 host 在不同解析器里
    # 行为不一致（截断/报错），是绕过面。
    if len(_host) > 253:
        return False, f"host 过长（{len(_host)} > 253）"
    if _host.startswith(".") or _host.endswith("."):
        return False, f"host 首尾有点号: {_host}"
    for _label in _host.split("."):
        if not (1 <= len(_label) <= 63):
            return False, f"host label 长度非法（{len(_label)}）: {_label[:20]}"
    # IDNA 编码：把 Unicode 域名转 punycode，失败即说明是畸形/伪造域名。
    # 成功时**用 punycode 形态继续判定**（避免「Unicode 看起来像白名单」）。
    try:
        _host_ascii = _host.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError) as _e_idna:
        silent_exc(_e_idna, where="ssrf_guard::validate_outbound_url.idna",
                   level="debug")
        return False, "host IDNA 编码失败（畸形/伪造域名）"
    if _host_ascii != _host:
        _host = _host_ascii.lower()

    # ---- ④ IP 字面量 ----
    if _m49394_is_ip_literal(_host):
        return False, f"拒绝 IP 字面量: {_host}"

    # ---- ⑤ 硬黑名单 + localhost（★493.94 裁决1 补2）----
    # `localhost` / `foo.localhost` 必须硬拒：它按 RFC6761 恒解析到回环，
    # 白名单若误配 `localhost` 就等于把回环放进来。
    if _host == "localhost" or _host.endswith(".localhost"):
        return False, f"拒绝 localhost: {_host}"
    if _host in _M49394_HARD_BLOCK_HOSTS:
        return False, f"拒绝云元数据/保留地址: {_host}"

    # ---- ⑥ 黑名单（黑优先于白）----
    if _m49394_host_in_list(_host, _bl):
        return False, f"命中黑名单: {_host}"

    # ---- ⑥.5 ★493.96 刀2：搜索/抓取路径**跳过白名单**（只做 ①-⑥ SSRF 静态检查）----
    #
    # 为什么需要：`url_whitelist` 只有 5 个起步域，但**搜索入口**
    # （sogou/google/lite.duckduckgo）和**深度搜索的文章链接**是**任意域**
    # ⇒ 白名单 fail-closed 会把它们**全拒**（刀2 的断流）。
    #
    # 语义边界（必须说清）：
    #   · `enforce_whitelist=True`（默认，用于 `open_url`）：
    #     「用户可控的出站打开」⇒ 必须白名单，未列即拒；
    #   · `enforce_whitelist=False`（用于搜索/抓取）：
    #     「系统自己要读的页面」⇒ **不做域名白名单**，但**仍然**：
    #     只允许 http/https、拒非标端口、拒 userinfo、拒 IP 字面量、
    #     拒 localhost、拒云元数据、拒黑名单 —— SSRF 该拦的一条不少。
    #   两层的差别**只是**「要不要域名白名单」，不是「要不要安全」。
    if not enforce_whitelist:
        return True, ""

    # ---- ⑦ 白名单为空 ⇒ 全拒（fail-closed，刀3「空即拒」）----
    _wl_clean = [str(x).strip() for x in (_wl or []) if str(x or "").strip()]
    if not _wl_clean:
        return False, "白名单为空 ⇒ 全拒（fail-closed）"

    # ---- ⑧ 白名单命中 ----
    if _m49394_host_in_list(_host, _wl_clean):
        return True, ""
    return False, f"主机不在白名单: {_host}"


#: ★493.96 刀5（H2S-07）：抓取最多跟几跳重定向
M49396_MAX_REDIRECT_HOPS = 3

#: 视为「重定向」的状态码
_REDIRECT_CODES = (301, 302, 303, 307, 308)


def classify_fetch_failure_reason(why: str) -> str:
    """★493.491 LOG-03-03：把 safe_get_with_hops 的失败原因映射为稳定审计分类。

    只读纯函数：不改写 `why` 原文/返回三元组，仅按固定口径归类：
      · request_error:* 且含 timeout（大小写不敏感）→ request_timeout；其余 → request_error
      · redirect_* / https_to_http_downgrade / too_many_hops → redirect_denied
      · validate_reject:* / dns_reject:* → ssrf_rejected
      · circuit_* → circuit_open
      · 其他/空 → fetch_failed
    """
    _w = str(why or "").strip()
    if not _w:
        return "fetch_failed"
    if _w.startswith("request_error:"):
        if "timeout" in _w.lower():
            return "request_timeout"
        return "request_error"
    if (_w.startswith("redirect_")
            or _w.startswith("https_to_http_downgrade")
            or _w.startswith("too_many_hops")):
        return "redirect_denied"
    if _w.startswith("validate_reject:") or _w.startswith("dns_reject:"):
        return "ssrf_rejected"
    if _w.startswith("circuit_"):
        return "circuit_open"
    return "fetch_failed"


def m49395_fetch_redirect_strict() -> bool:
    """★493.96 刀5：逐跳校验开关（默认 True；False ⇒ 回退旧「允许自动跟随」）。"""
    try:
        import config as _c
        return bool(getattr(_c, "M49395_FETCH_REDIRECT_STRICT", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="ssrf_guard::m49395_fetch_redirect_strict",
                   level="debug")
        return True


def safe_get_with_hops(session, url: str, max_hops: int = M49396_MAX_REDIRECT_HOPS,
                       timeout: float = 5.0, deadline: float | None = None, **kwargs):
    """★493.96 刀5（H2S-07）：**逐跳校验**的 GET（堵 302 到内网的 SSRF 绕过）。

    返回 `(resp | None, final_url: str, reason: str)`。
    `reason == ""` 表示成功；否则是被拒原因（调用方应 WARN/审计，**不得回退**到自动跟随）。

    ### 为什么必须逐跳

    `requests` 默认 `allow_redirects=True`：首跳是 `https://public.com/r`（合法），
    服务端 302 到 `http://127.0.0.1:8080/admin` —— **首跳校验看不出问题**，
    但 requests 会自动跟过去 ⇒ 完整 SSRF。所以必须
    `allow_redirects=False` + **每一跳都重新校验**。

    ### 校验顺序（**不能反**）

    1. `validate_outbound_url(..., enforce_whitelist=False)` —— 静态层：
       协议/端口/userinfo/IP 字面量/localhost/云元数据/黑名单；
    2. `is_safe_http_url(...)` —— DNS 层：解析后 `is_global`（补 nip.io 这类）

    先 1 后 2：静态层能拦掉的（`file://`、`127.0.0.1`）不必浪费一次 DNS 查询。

    ### 红线

    · 最多 `max_hops` 跳（默认 3），超出即拒；
    · `seen` 集合防 A→B→A 循环；
    · **https → http 拒绝**（降级会泄漏已加密的查询/凭据）；http → https 允许；
    · 失败返回 `None` + reason，**绝不回退到 `allow_redirects=True`**；
    · ★493.230：`deadline` 为整次抓取（含全部跳转）的总预算秒数，默认 None = 旧行为；
      超预算返回 `deadline_exceeded`，每跳请求超时取 `min(timeout, 剩余预算)`（不放大）。
    """
    from urllib.parse import urljoin

    _cur = str(url or "").strip()
    if not _cur:
        return None, "", "empty_url"

    _t0 = time.monotonic()
    _seen: set[str] = set()
    _m49444_enabled = _m49444_circuit_on()
    for _hop in range(max_hops + 1):
        # ---- 每跳都要过两道校验 ----
        _ok1, _why1 = validate_outbound_url(_cur, enforce_whitelist=False)
        if not _ok1:
            return None, _cur, f"validate_reject: {_why1}"
        _ok2, _why2 = is_safe_http_url(_cur)
        if not _ok2:
            return None, _cur, f"dns_reject: {_why2}"

        if _cur in _seen:
            return None, _cur, "redirect_loop"
        _seen.add(_cur)

        _hop_timeout = timeout
        if deadline is not None:
            _left = float(deadline) - (time.monotonic() - _t0)
            if _left <= 0.05:
                return None, _cur, "deadline_exceeded"
            _hop_timeout = min(float(timeout), _left)

        # ★493.444 A165 刀1：按 host HTTP 熔断（默认关；关时不读写任何状态）
        _m49444_host = _m49444_host_of(_cur) if _m49444_enabled else ""
        if _m49444_enabled:
            _m49444_ok, _m49444_why = _m49444_circuit_allow(_m49444_host)
            if not _m49444_ok:
                return None, _cur, _m49444_why

        try:
            _resp = session.get(_cur, allow_redirects=False,
                                timeout=_hop_timeout, **kwargs)
        except Exception as _e:  # noqa: BLE001
            if _m49444_enabled:
                _m49444_record_http_failure(_m49444_host)
            silent_exc(_e, where="ssrf_guard::safe_get_with_hops.request",
                       level="warning")
            return None, _cur, f"request_error: {type(_e).__name__}"

        _code = int(getattr(_resp, "status_code", 0) or 0)
        if _code not in _REDIRECT_CODES:
            if _m49444_enabled:
                if 200 <= _code < 400:
                    _m49444_record_http_success(_m49444_host)
                else:
                    _m49444_record_http_failure(_m49444_host)
            return _resp, _cur, ""
        if _m49444_enabled:
            _m49444_record_http_success(_m49444_host)

        # ---- 重定向：取 Location 并校验下一跳 ----
        _loc = ""
        try:
            _loc = str((getattr(_resp, "headers", {}) or {}).get("Location") or "")
        except Exception as _e_h:  # noqa: BLE001
            silent_exc(_e_h, where="ssrf_guard::safe_get_with_hops.location",
                       level="debug")
            _loc = ""
        if not _loc:
            return None, _cur, f"redirect_{_code}_without_location"

        _nxt = urljoin(_cur, _loc)
        # ※ https → http 拒绝（降级）；http → https 允许
        if _cur.lower().startswith("https://") and _nxt.lower().startswith("http://"):
            return None, _cur, f"https_to_http_downgrade: {_nxt[:120]}"
        _cur = _nxt

    return None, _cur, f"too_many_hops(>{max_hops})"


def _m473_timeout_as_result_on() -> bool:
    """★473刀10 灰度开关：读超时是否按「失败结果」返回（True=新行为）。

    False ⇒ `except TimeoutError` 分支直接 `raise`，恢复旧的冒泡行为。
    """
    try:
        import config as _c473t
        return bool(getattr(_c473t, "ENABLE_M473_HTTP_TIMEOUT_AS_RESULT", True))
    except Exception as _e473t:
        silent_exc(_e473t, where="ssrf_guard::_m473_timeout_as_result_on", level="debug")
        return True


def _m360_finish_safe(rid: str, ok: bool, usage=None, error: str = "") -> None:
    """★473刀10：付费埋点收尾的**共用安全包装**（rid 为空直接跳过）。

    抽出来的原因：读超时分支要新建一个 handler，而 cw2 门禁按 handler 指纹
    判「静默异常回潮」—— 在该处再内联一层 try/except 会新增一组同形嵌套 handler。
    集中到本函数后，新分支只需一行调用，零新增嵌套。
    """
    if not rid:
        return
    try:
        from nucleus.llm.paid_api_trace import finish as _m360_finish
        _m360_finish(rid, bool(ok), usage, error)
    except Exception as _m360fe:
        silent_exc(_m360fe, where="ssrf_guard::_m360_finish_safe", level="debug")


# ───────────── 493.34 刀5：safe_http_json 直连 LLM 调用统一记账 ─────────────
# 根因（493.33 刀9 已定位）：ssrf_guard 直连的付费 LLM 调用只进 paid_api_trace
# 日志层，从不进 call_recorder 账本（daily_tokens by_channel）⇒ 付费占比恒为 0。
# 修复：在 safe_http_json 成功/失败分支统一调 note_direct_llm_call，并移除散落在
# pulse_inner_world_knowledge / PulseInnerWorld / SafeEvolutionExecutor 的 6 处手动调用。
_M363_LLM_ENDPOINTS_CACHE = None


def _m363_is_llm_endpoint(url: str) -> bool:
    """URL 是否命中已知远程 LLM 渠道 endpoint（用于直连记账判定，避免污染非 LLM 出站台账）。

    ★493.34 刀5 修正：config.REMOTE_API_CHANNELS 是嵌套结构（``default_channels``
    为渠道列表），须深入列表反查 api_url，不可直接遍历顶层 .values()。
    """
    global _M363_LLM_ENDPOINTS_CACHE
    if not url:
        return False
    if _M363_LLM_ENDPOINTS_CACHE is None:
        try:
            import config as _c
            _s = set()
            _rac = getattr(_c, "REMOTE_API_CHANNELS", {}) or {}
            _chs = []
            if isinstance(_rac, dict):
                _dc = _rac.get("default_channels")
                if isinstance(_dc, list):
                    _chs = _dc
                else:
                    _chs = [v for v in _rac.values() if isinstance(v, dict)]
            for _ch in _chs:
                if isinstance(_ch, dict) and _ch.get("api_url"):
                    _s.add(str(_ch.get("api_url")))
            _M363_LLM_ENDPOINTS_CACHE = _s
        except Exception as _e:
            silent_exc(_e, where="nucleus.ssrf_guard::_m363_is_llm_endpoint 缓存", level="debug")
            _M363_LLM_ENDPOINTS_CACHE = set()
    _u = str(url)
    return any(_e in _u for _e in _M363_LLM_ENDPOINTS_CACHE)


def _m363_ledger_call(url: str, model: str, usage, ok: bool, error: str = "") -> None:
    """★493.34 刀5：统一记账直连 LLM 调用。仅对命中已知渠道 endpoint 的请求生效。"""
    if not _m363_is_llm_endpoint(url):
        return
    try:
        from nucleus.llm.call_recorder import note_direct_llm_call as _m363_note
        _m363_note(url=str(url or ""), model=str(model or ""),
                   usage=usage if isinstance(usage, dict) else None,
                   caller="ssrf_guard.safe_http_json", ok=bool(ok),
                   error=str(error or "")[:200])
    except Exception as _e:
        silent_exc(_e, where="nucleus.ssrf_guard::safe_http_json 直连记账", level="debug")


def safe_http_json(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[bool, Any]:
    """
    经 SSRF 防护的统一 HTTP JSON 请求封装。

    所有出站 HTTP 请求应优先走此函数，避免各模块自行调用
    urllib/requests 而绕过 is_safe_http_url 校验。
    返回 (是否成功, 解析后的 JSON 或错误信息字符串)。
    """
    _allowed, _reason = is_safe_http_url(url)
    if not _allowed:
        _m382_bump("OTHER")
        return False, f"SSRF 防护拦截: {_reason}"
    # ★第360批 刀0-2：统一 JSON 出口的付费埋点（append-only，失败静默不阻断）
    _m360_rid = ""
    try:
        from nucleus.llm.paid_api_trace import begin as _m360_begin
        _m360_model = ""
        try:
            if data:
                _m360_model = str((json.loads(data.decode("utf-8", "ignore")) or {})
                                  .get("model", "") or "")
        except Exception as _m360me:
            silent_exc(_m360me, where="nucleus.ssrf_guard::safe_http_json 埋点取 model", level="debug")
            _m360_model = ""
        _m360_rid = _m360_begin(url, _m360_model,
                                caller="ssrf_guard.safe_http_json", payload=data)
    except Exception as _m360e:
        silent_exc(_m360e, where="nucleus.ssrf_guard::safe_http_json 埋点 begin", level="debug")
    try:
        _req = urllib.request.Request(
            url, data=data, headers=headers or {}, method=method
        )
        # ★480 刀9（台账 S5）：此前是裸 `urlopen`，**默认跟随 30x**。
        #   守卫只做首跳静态判定 ⇒ 公网 URL 回 302 到 `169.254.169.254`
        #   或 `127.0.0.1`，重定向目标**完全没有再校验**，直达云元数据/内网。
        #   现在默认不跟随（逐跳重校要改写 handler，风险更大）；
        #   确有渠道正常依赖重定向时，置 config.SSRF_ALLOW_REDIRECT=True 回滚。
        _m480_opener = _m480_get_opener()
        if _m480_opener is None:
            with urllib.request.urlopen(_req, timeout=timeout) as _resp:
                _parsed = json.loads(_resp.read().decode("utf-8"))
        else:
            with _m480_opener.open(_req, timeout=timeout) as _resp:
                _parsed = json.loads(_resp.read().decode("utf-8"))
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, True,
                             _parsed.get("usage") if isinstance(_parsed, dict) else None)
            except Exception as _m360e:
                silent_exc(_m360e, where="nucleus.ssrf_guard::safe_http_json 埋点 finish", level="debug")
        # ★493.34 刀5：直连 LLM 调用统一记账（仅命中已知渠道 endpoint 时）
        _m363_ledger_call(url, _m360_model,
                          _parsed.get("usage") if isinstance(_parsed, dict) else None,
                          True)
        return True, _parsed
    except urllib.error.HTTPError as _e:
        # ★465刀1：HTTPError 是 URLError 的**子类**，原先被下面那条宽分支接走，
        #   响应体（真正说明原因的部分）被丢弃 ⇒ 上游只能看到
        #   「请求失败: HTTP Error 429: Too Many Requests」，分不清
        #   「免费额度耗尽 / 并发被限 / 参数错」。
        #   实测（465 探针，2026-11-06）：智谱 429 的正文是
        #   {"error":{"code":"1305","message":"该模型当前访问量过大，请您稍后再试"}}；
        #   阿里云百炼 403 的正文是 AllocationQuota.FreeTierOnly（免费额度耗尽）。
        #   这两条正文才是可判读的判据，丢了就只能瞎猜。
        #   ★只补正文、不改任何既有分支的返回格式与判定。
        _m465_on = True
        try:
            import config as _c465g
            _m465_on = bool(getattr(_c465g, "ENABLE_M465_HTTP_ERROR_BODY", True))
        except Exception as _m465ge:
            silent_exc(_m465ge, where="nucleus.ssrf_guard::safe_http_json 465开关", level="debug")
            _m465_on = True
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, False,
                             error=(f"HTTP {_e.code}") if _m465_on else "URLError")
            except Exception as _m360e:
                silent_exc(_m360e, where="nucleus.ssrf_guard::safe_http_json 埋点 finish", level="debug")
        if not _m465_on:
            # 灰度关闭 → 与旧行为**逐字一致**（旧路径由 URLError 宽分支接住）
            return False, f"请求失败: {_e}"
        _m465_body = ""
        try:
            _m465_body = _e.read().decode("utf-8", "ignore")
        except Exception as _m465be:
            silent_exc(_m465be, where="nucleus.ssrf_guard::safe_http_json 读错误正文", level="debug")
            _m465_body = ""
        _m465_txt = " ".join(str(_m465_body).split())[:400] or str(_e.reason)
        silent_exc(_e, where="nucleus.ssrf_guard::safe_http_json HTTP错误", level="debug")
        _m363_ledger_call(url, _m360_model, None, False, error=f"HTTP {_e.code}")
        return False, f"HTTP {_e.code}: {_m465_txt}"
    except urllib.error.URLError as _e:
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, False, error="URLError")
            except Exception as _m360e:
                silent_exc(_m360e, where="nucleus.ssrf_guard::safe_http_json 埋点 finish", level="debug")
        _m363_ledger_call(url, _m360_model, None, False, error="URLError")
        return False, f"请求失败: {_e}"
    except (ValueError, json.JSONDecodeError) as _e:
        if _m360_rid:
            try:
                from nucleus.llm.paid_api_trace import finish as _m360_finish
                _m360_finish(_m360_rid, False, error="响应解析失败")
            except Exception as _m360e:
                silent_exc(_m360e, where="nucleus.ssrf_guard::safe_http_json 埋点 finish", level="debug")
        _m363_ledger_call(url, _m360_model, None, False, error="响应解析失败")
        return False, f"响应解析失败: {_e}"
    except TimeoutError as _e:
        # ★473刀10：读超时（socket 级）此前**没有任何分支接**。
        #   `TimeoutError`（3.10+ 是 `socket.timeout` 的别名）是 OSError 的子类，
        #   但**不是** `urllib.error.URLError` 的子类 ⇒ 上面那条 `except URLError`
        #   接不住，异常直接冒泡出本函数，打破「一律返回 (bool, data)」的契约。
        #   实测（2026-10-02 ~ 11-07 三份轮转日志）：SafeEvolutionExecutor 那 51 条
        #   `[LLM修复] 修复建议生成异常，本轮 LLM 通道降级返回 None` ——
        #   **100% 都是** `TimeoutError: The read operation timed out`。
        #   冒泡让它们绕过 465 的失败记账三件套（`_m465_last_fail` 归类 /
        #   `_m465_fail_streak` 连击熔断 / `_m451` 连续 3 次才 WARNING），于是：
        #   每轮刷一条 WARNING、熔断永不因超时开启、渠道健康度看不到超时。
        #   全仓 grep 确认**没有一处**调用点 `except TimeoutError`（tcp_client /
        #   PulseCodeSandbox 那三处与 HTTP 无关）⇒ 补分支不改任何既有语义。
        #   归类仍记 `error`（`_m465_fail_kind` 的既有规格：超时**不换道** ——
        #   换到另一个慢渠道只会把本轮耗时成倍拉长）。
        if not _m473_timeout_as_result_on():
            raise  # 灰度关闭 ⇒ 恢复旧的冒泡行为（逐字回滚）
        silent_exc(_e, where="ssrf_guard::safe_http_json 读超时", level="debug")
        _m360_finish_safe(_m360_rid, False, error="TimeoutError")
        _m363_ledger_call(url, _m360_model, None, False, error="TimeoutError")
        return False, f"请求失败: 读超时: {_e}"


# ========== ★E6（T-SSRF分类留痕-1）：拒收分六类计数 ==========
# 为什么要有（烛微 362 候选 E6）：原实现把三类拒收混在一起统计
# （DNS_FAIL 27 / PRIVATE_ADDR 2 / 其他 4），于是「拒收到底集中在哪里」答不出来 ——
# 而三类的处置方向完全相反：
#   * dns_fail     ⇒ 多半是 DNS 环境/污染（换解析或换源），不是有人在内网探测；
#   * private_addr ⇒ **真的解析到了内网**，是 SSRF 判据在起作用（安全事件面）；
#   * 其他         ⇒ 输入/配置问题（协议拼错、主机名空、云元数据硬拦）。
# 混着统计会把「DNS 抖动」读成「安全事件」，也会把真实内网探测埋进噪声里。
#
# 为什么在**末尾重新绑定**而不是在函数体内加计数：
#   函数体内有 6 处 `return False` 与 2 处 `except`，改任何一处都会变更静默 except 指纹；
#   **改函数名同样会变**（cw2 指纹含 qualname）。末尾包一层则 def 名与函数体一字不动，
#   指纹不变，而分类计数仍单点。

_M367_REJECT_GROUP = {
    "dns_fail": "dns_fail",
    "private_addr": "private_addr",
    "hard_block": "other",
    "scheme": "other",
    "no_host": "other",
    "url_parse": "other",
    "other": "other",
}

#: 判定顺序即优先级：先认更具体的 reason 前缀
_M367_REJECT_RULES = (
    ("dns_fail", "dns_unresolved"),
    ("dns_fail", "dns_timeout"),
    ("dns_fail", "dns_circuit_open"),
    ("private_addr", "private_ip"),
    ("dns_fail", "无法解析主机"),
    ("private_addr", "拒绝非公网地址"),
    ("hard_block", "拒绝云元数据"),
    ("scheme", "不支持的协议"),
    ("no_host", "缺少主机名"),
    ("url_parse", "URL 解析失败"),
)

_M367_REJECT_COUNTS: dict = {}


def m367_classify_reject(reason: str) -> str:
    """把拒收 reason 文本归到细类（纯函数，便于测试与复算）。"""
    _r = str(reason or "")
    for _kind, _prefix in _M367_REJECT_RULES:
        if _prefix in _r:
            return _kind
    return "other"


def _m367_bump(kind: str) -> None:
    # int 自增在 GIL 下不保证原子，但这是**计数**不是判据：丢掉一两次计数
    # 只影响读数精度，不影响任何安全判定。不为此引入锁（热路径：每次 HTTP 前调用）。
    _M367_REJECT_COUNTS[kind] = int(_M367_REJECT_COUNTS.get(kind, 0)) + 1


#: 捕获原函数（同名重新绑定后仍可回指）
_m367_raw_is_safe_http_url = is_safe_http_url


def _m367_counted_is_safe_http_url(url: str) -> tuple:
    """包装器：判据完全由原函数决定，此处**只**做分类计数。"""
    _ok, _why = _m367_raw_is_safe_http_url(url)
    if not _ok:
        _m367_bump(m367_classify_reject(_why))
    return _ok, _why


#: 对外仍是同名可调用对象（模块内后续函数运行时查全局 ⇒ 自动拿到包装版）
is_safe_http_url = _m367_counted_is_safe_http_url


def m367_ssrf_reject_stats() -> dict:
    """★E6：SSRF 拒收分类读数（只读拷贝）。

    Returns:
        `{"schema", "total", "by_kind", "by_group"}`
        —— `total=0` 表示**本进程尚无拒收**，**不是**「网络很安全」，别无样本当健康。
    """
    _by_kind = dict(_M367_REJECT_COUNTS)
    _by_group: dict = {}
    for _k, _n in _by_kind.items():
        _g = _M367_REJECT_GROUP.get(_k, "other")
        _by_group[_g] = int(_by_group.get(_g, 0)) + int(_n)
    return {"schema": "m367.ssrf_reject/v1",
            "total": sum(int(v) for v in _by_kind.values()),
            "by_kind": _by_kind, "by_group": _by_group}


def _m367_reset_reject_stats() -> None:
    """清空计数（**仅供测试**；生产不要调）。"""
    _M367_REJECT_COUNTS.clear()


# ============ ★480 刀9：禁跟随重定向（台账 S5） ============
class _M480NoRedirect(urllib.request.HTTPRedirectHandler):
    """把任何 30x 当成错误抛出，绝不再发第二次请求。

    台账 S5：守卫只校验**首跳** URL，而 `urlopen` 默认跟随重定向
    ⇒ 公网 URL 回 `302 Location: http://169.254.169.254/...` 就能绕过全部判据。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            getattr(req, "full_url", ""), int(code),
            f"SSRF 守卫拒绝跟随重定向 → {str(newurl)[:200]}",
            headers, fp)


def _m480_allow_redirect() -> bool:
    """★480 刀9：是否允许跟随重定向（缺省 False = 禁，安全优先）。"""
    import sys as _sys
    _c = _sys.modules.get("config")
    _v = False if _c is None else getattr(_c, "SSRF_ALLOW_REDIRECT", False)
    if _v is None:
        return False
    if isinstance(_v, str):
        return _v.strip().lower() in ("1", "true", "yes", "on")
    return bool(_v)


_M480_OPENER = None


def _m480_get_opener():
    """禁跟随 opener；允许重定向时返回 None（调用方退回裸 urlopen）。"""
    global _M480_OPENER
    if _m480_allow_redirect():
        return None
    if _M480_OPENER is None:
        _M480_OPENER = urllib.request.build_opener(_M480NoRedirect)
    return _M480_OPENER


# ============ ★493.470 A200 WP5b：urllib strict 出站（PulseLung 两处 urlopen 收口） ============
_M49470_ORIG_URLOPEN = urllib.request.urlopen


def m49470_strict_urlopen(req, timeout=None):
    """★493.470 WP5b：strict 重定向/SSRF 守卫版 urlopen。

    - 入口重新过 `validate_outbound_url`（静态）+ `is_safe_http_url`（DNS）；
    - `m49395_fetch_redirect_strict()` 为 True（默认）⇒ 永不自动跟随重定向：
      任何 30x 直接拒绝（含 Location 指向私网/链路本地/云元数据）；
    - 开关显式关闭时才退回裸 urlopen（旧行为，便于回滚）。
    """
    _url = str(getattr(req, "full_url", "") or req or "")
    _ok1, _why1 = validate_outbound_url(_url, enforce_whitelist=False)
    if not _ok1:
        raise ValueError(f"[SSRF] strict reject: {_url} -> {_why1}")
    _ok2, _why2 = is_safe_http_url(_url)
    if not _ok2:
        raise ValueError(f"[SSRF] strict dns reject: {_url} -> {_why2}")
    if not m49395_fetch_redirect_strict():
        return urllib.request.urlopen(req, timeout=timeout)
    if urllib.request.urlopen is not _M49470_ORIG_URLOPEN:
        # 测试/替身替换了 urlopen：仍检查返回 30x，禁止跟随（含危险 Location）
        _resp = urllib.request.urlopen(req, timeout=timeout)
        _code = int(getattr(_resp, "status", None)
                    or getattr(_resp, "code", 0) or 0)
        if _code in _REDIRECT_CODES:
            from urllib.parse import urljoin as _m49470_urljoin
            _loc = str((getattr(_resp, "headers", {}) or {}).get("Location") or "")
            _nxt = _m49470_urljoin(_url, _loc) if _loc else ""
            _ok3, _why3 = ((False, "missing_location") if not _nxt
                           else validate_outbound_url(_nxt, enforce_whitelist=False))
            raise ValueError(
                f"[SSRF] strict redirect blocked: {_url} -> {_nxt or '(none)'} ({_why3})")
        return _resp
    _opener = urllib.request.build_opener(_M480NoRedirect)
    try:
        return _opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as _he:
        if int(getattr(_he, "code", 0) or 0) in _REDIRECT_CODES:
            raise ValueError(
                f"[SSRF] strict redirect blocked: {_url} -> {getattr(_he, 'reason', '')}") from _he
        raise
