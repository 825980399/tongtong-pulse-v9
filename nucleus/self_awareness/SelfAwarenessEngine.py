# -*- coding: utf-8 -*-
"""
SelfAwarenessEngine.py —— PHASE18 阶段一：自我认知引擎核心

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 提供"自我认知画像"的统一数据模型与调度框架——把分散在各处的静态分析能力
      （代码健康 / 运行时健康 / 知识健康 / 进化健康 / 产出-消费 / 虚假闭环）汇总为
      一份可序列化、可合并、可报告的 SelfAwarenessProfile。
机制: 引擎以「分析器注册表」组织能力：任何模块通过 register_analyzer 注册
      `func(engine) -> dict`，`run_all_analyses()` 按注册顺序执行并汇总到画像。
      单个分析器在独立 daemon 线程中执行并 `join(timeout)`，超时即放弃等待、
      丢弃结果并打 WARNING —— 保证慢分析器**不拖垮调用方**。
定位: PHASE18 的**地基**（阶段一核心）。★红线：全部为静态分析，不触发任何运行时
      保存/加载，不参与框架主流程；默认开关 `ENABLE_SELF_AWARENESS_ENGINE=True`
      但**启动时只初始化、不自动分析**（避免拖慢启动）。

开关（config）:
    ENABLE_SELF_AWARENESS_ENGINE  总开关（默认 True）；关闭时 run_all_analyses 直接返回
    SELF_AWARENESS_TIMEOUT_SEC    单个分析器超时（默认 30 秒）
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger
from nucleus.self_awareness.health_bands import level_v1  # ★199刀2：层②分级带单一真源
# ★405刀1：分片缓存 + 运行账本（缓存/账本失败绝不影响分析器，见该模块 docstring）
from nucleus.self_awareness.AnalyzerCache import (
    get_analyzer_cache,
    peek_analyzer_cache,
    log_analyzer_run,
    prune_analyzer_runs,
    tree_sig,
)

_logger = get_module_logger("SelfAwarenessEngine")

#: 分析器签名：接收引擎，返回该维度的分析结果 dict。
AnalyzerFunc = Callable[["SelfAwarenessEngine"], dict]


# ★493.476 A198-WP5：协作取消 token + 开关 + 模块级单飞锁
def _m49476_cancel_enabled() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M49468_ENGINE_CANCEL", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="SelfAwarenessEngine._m49476_cancel_enabled", level="debug")
        return False


class _AbortToken:
    """轻量协作取消 token（属性 `aborted`；超时/新一代/取消后旧线程失效）。"""

    def __init__(self, engine: Any = None, gen: int = 0) -> None:
        self.engine = engine
        self.gen = int(gen)
        self._evt = threading.Event()
        self.reason = ""

    @property
    def aborted(self) -> bool:
        if self._evt.is_set():
            return True
        if self.engine is not None and int(getattr(self.engine, "_run_gen", self.gen)) != self.gen:
            return True
        return False

    def cancel(self, reason: str = "") -> None:
        self.reason = str(reason or "")
        self._evt.set()


_M49468_INTEGRATE_LOCK = threading.RLock()


# ★493.481 A198-WP6：开关读取 / .dirty 路径与原子读写工具（常见路径全在调用时读 config）
def _m49481_cfg(name: str, default: Any = None) -> Any:
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="SelfAwarenessEngine._m49481_cfg", level="debug")
        return default


def _m49481_flag(name: str) -> bool:
    try:
        return bool(_m49481_cfg(name, False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="SelfAwarenessEngine._m49481_flag", level="debug")
        return False


def _m49481_dirty_root(engine: Any = None, project_root: str | None = None) -> str:
    if project_root:
        return os.path.abspath(str(project_root))
    _inj = getattr(engine, "_m49481_project_root", None) if engine is not None else None
    if _inj:
        return os.path.abspath(str(_inj))
    return os.path.abspath(_project_root())


def _m49481_dirty_path(engine: Any = None, project_root: str | None = None) -> str:
    """.dirty 标记路径：基于项目根/测试注入根解析；测试环境默认根命中生产区时重定向。"""
    try:
        _root = _m49481_dirty_root(engine, project_root)
    except Exception as _e_r:  # noqa: BLE001
        silent_exc(_e_r, where="SelfAwarenessEngine._m49481_dirty_path.root", level="debug")
        _root = os.path.abspath(os.getcwd())
    _p = os.path.join(_root, "data", "call_graph", ".dirty")
    try:
        from nucleus._env import is_test_env as _is_test
        if _is_test():
            _prod = os.path.join(_project_root(), "data", "call_graph")
            _rp_p = os.path.realpath(_p)
            _rp_prod = os.path.realpath(_prod)
            if _rp_p == _rp_prod or _rp_p.startswith(_rp_prod + os.sep):
                _alt = os.path.join(tempfile.gettempdir(),
                                    f"pulse_test_call_graph_{os.getpid()}")
                os.makedirs(_alt, exist_ok=True)
                return os.path.join(_alt, ".dirty")
    except Exception as _e_iso:  # noqa: BLE001
        silent_exc(_e_iso, where="SelfAwarenessEngine._m49481_dirty_path.iso", level="debug")
    return _p


def _m49481_read_dirty(path: str) -> dict | None:
    """读 .dirty：不存在 ⇒ None；存在但坏 ⇒ {}（仍视为有标记，交 tick 重建清掉）。"""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as _f:
            _d = json.load(_f)
        return _d if isinstance(_d, dict) else {}
    except ValueError as _e_v:  # noqa: BLE001
        silent_exc(_e_v, where="SelfAwarenessEngine._m49481_read_dirty.json", level="debug")
        return {}
    except OSError as _e_o:  # noqa: BLE001
        silent_exc(_e_o, where="SelfAwarenessEngine._m49481_read_dirty.os", level="debug")
        return None


def _m49481_dirty_payload(payload: dict, now: float) -> dict:
    _pl = payload if isinstance(payload, dict) else {}
    _paths: list = []
    _raw_paths = _pl.get("changed_paths")
    if isinstance(_raw_paths, list):
        _paths = [str(_x) for _x in _raw_paths if str(_x)]
    else:
        for _k in ("changed_files", "added", "removed"):
            for _x in (_pl.get(_k) or []):
                _paths.append(str(_x))
    _count = 0
    for _k in ("changed_count", "added_count", "removed_count"):
        try:
            _count += int(_pl.get(_k) or 0)
        except (TypeError, ValueError) as _e_c:  # noqa: BLE001
            silent_exc(_e_c, where="SelfAwarenessEngine._m49481_dirty_payload.count",
                       level="debug")
    if _count <= 0:
        try:
            _count = int(_pl.get("count") or 0)
        except (TypeError, ValueError) as _e_c2:  # noqa: BLE001
            silent_exc(_e_c2, where="SelfAwarenessEngine._m49481_dirty_payload.count2",
                       level="debug")
            _count = 0
    if _count <= 0:
        _count = len(_paths)
    return {"ts": float(now), "changed_paths": _paths[:50], "count": int(_count)}


def _m49481_write_dirty_marker(engine: Any, payload: dict, now: float) -> dict:
    """★493.481 WP3：只原子写 .dirty（不建图）；失败安全返回、不影响主链。"""
    _path = _m49481_dirty_path(engine)
    _doc = _m49481_dirty_payload(payload, now)
    try:
        from nucleus.data.atomic_io import atomic_write_json
        _wr = atomic_write_json(_path, _doc, explicit=True,
                                component="SelfAwarenessEngine.dirty_marker")
        if not getattr(_wr, "ok", False):
            _logger.warning("[493.481][WP3] 写 .dirty 失败（不影响主链）: %s",
                            getattr(_wr, "error", "") or "write_failed")
            return {"status": "dirty_failed", "count": int(_doc["count"])}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="SelfAwarenessEngine._m49481_write_dirty_marker",
                   level="debug")
        _logger.warning("[493.481][WP3] 写 .dirty 异常（不影响主链）: %s: %s",
                        type(_e).__name__, _e)
        return {"status": "dirty_failed", "count": int(_doc["count"])}
    return {"status": "dirty_marked", "count": int(_doc["count"]),
            "changed_paths": len(_doc["changed_paths"])}


def _m49481_rebuild_dirty_only(now: float, force: bool, interval_sec: float) -> dict:
    """★493.481 WP3：dirty-only tick —— 有 .dirty 则建图并成功后删标记；无则跳过。"""
    global _M324_GRAPH_REBUILD_TS
    try:
        _eng = get_self_awareness_engine()
    except Exception as _e_ge:  # noqa: BLE001
        silent_exc(_e_ge, where="SelfAwarenessEngine._m49481_rebuild_dirty_only.engine",
                   level="debug")
        _logger.warning("[493.481][WP3] 取自我认知引擎失败: %s: %s",
                        type(_e_ge).__name__, _e_ge)
        return {"status": "error",
                "error": "%s: %s" % (type(_e_ge).__name__, str(_e_ge)[:160])}
    _dpath = _m49481_dirty_path(_eng)
    _mark = _m49481_read_dirty(_dpath)
    if _mark is None:
        _logger.debug("[493.481][WP3] 无 .dirty 标记，跳过建图")
        return {"status": "skipped_no_dirty", "interval_sec": interval_sec}
    _M324_GRAPH_REBUILD_TS = now
    try:
        _health = _eng.integrate_call_graph()
    except Exception as e:  # noqa: BLE001
        _logger.warning("[493.481][WP3] 图重建失败（保留 .dirty 待下轮）: %s: %s",
                        type(e).__name__, e)
        return {"status": "error",
                "error": "%s: %s" % (type(e).__name__, str(e)[:160]),
                "dirty": True}
    _status = (str(_health.get("status") or "")
               if isinstance(_health, dict) else "")
    if _status in ("busy", "cancelled"):
        _logger.info("[493.481][WP3] 图重建本轮 %s，保留 .dirty 待下轮", _status)
        return {"status": _status, "dirty": True}
    if not _health:
        _logger.info("[493.481][WP3] 图重建返回空（保留 .dirty 待下轮）")
        return {"status": "empty", "dirty": True}
    _dump = str((_health.get("graph_dump") if isinstance(_health, dict) else "") or "")
    if not _dump:
        _logger.warning("[493.481][WP3] 图重建未产出落盘文件（保留 .dirty 待下轮）")
        return {"status": "error", "error": "graph_dump_empty", "dirty": True}
    _mtime = 0.0
    if os.path.isfile(_dump):
        try:
            _mtime = float(os.path.getmtime(_dump))
        except OSError as e:  # noqa: BLE001
            silent_exc(e, where="SelfAwarenessEngine._m49481_rebuild_dirty_only.mtime",
                       level="debug")
            _logger.debug("[493.481][WP3] 图 mtime 读取失败: %s", e)
    _gfile = os.path.basename(_dump) if _dump else ""
    try:
        from nucleus.self_inspector import update_review_graph_identity
        update_review_graph_identity(graph_file=_gfile, graph_mtime=_mtime,
                                     source="tick_rebuild")
    except Exception as e:  # noqa: BLE001
        silent_exc(e, where="SelfAwarenessEngine._m49481_rebuild_dirty_only.identity",
                   level="debug")
        _logger.debug("[493.481][WP3] 图身份回写失败: %s: %s",
                      type(e).__name__, e)
    _cleared = False
    try:
        os.remove(_dpath)
        _cleared = True
    except OSError as _e_rm:  # noqa: BLE001
        silent_exc(_e_rm, where="SelfAwarenessEngine._m49481_rebuild_dirty_only.remove",
                   level="debug")
        _logger.warning("[493.481][WP3] .dirty 删除失败（下轮会重试）: %s: %s",
                        type(_e_rm).__name__, _e_rm)
    _stats = (dict(_health.get("graph_stats") or {})
              if isinstance(_health, dict) else {})
    _logger.info("[493.481][WP3] dirty 图重建完成 graph=%s mtime=%.0f edges_total=%s "
                 "unresolved=%s external=%s 间隔=%.0fs dirty_cleared=%s",
                 _gfile or "-", _mtime, _stats.get("total_calls", "?"),
                 _stats.get("unresolved_calls", "?"),
                 _stats.get("external_calls", "?"), interval_sec, _cleared)
    return {"status": "rebuilt", "graph_file": _gfile, "graph_mtime": _mtime,
            "interval_sec": interval_sec, "stats": _stats,
            "dirty_cleared": _cleared}

#: ★第307批 刀2：全局认知刷新的**器官来源注册表**（与
#: `patch_execution_dispatch.set_dispatch_framework` 同范式——装配层注入一次）。
_AWARENESS_ORGANS: Any = None


def set_awareness_organs(organs: Any) -> None:
    """注入活体器官表（main.py 装配后调用；未注入时刷新器返回 ``no_organs``）。"""
    global _AWARENESS_ORGANS
    _AWARENESS_ORGANS = organs


def _pick_organ(organs: Any, *keys: str) -> Any:
    """★307刀2：按多套命名从器官表里取活体器官（dict / 对象皆可）。

    兼容三类键：中文器官名（`"潜意识"`）、属性名（`"subconscious"`）、
    类名（`"PulseSubconscious"`）——装配层怎么放就怎么取，不为命名打架。
    """
    if organs is None:
        return None
    for _k in keys:
        try:
            if isinstance(organs, dict) and organs.get(_k) is not None:
                return organs.get(_k)
            _v = getattr(organs, _k, None)
            if _v is not None:
                return _v
        except Exception as e:  # 取器官失败按「没有」处理，不污染刷新
            silent_exc(e, where="nucleus.self_awareness.SelfAwarenessEngine::_pick_organ", level="debug")
    return None


def _call_getter(organ: Any, name: str, gaps: list, tag: str,
                 kwargs: dict | None = None) -> Any:
    """★307刀2：调一个**只读 getter**，缺失/异常都记进 gaps，绝不抛出去。"""
    if organ is None:
        gaps.append("%s:missing" % tag)
        return None
    _fn = getattr(organ, name, None)
    if _fn is None or not callable(_fn):
        gaps.append("%s:no_getter(%s)" % (tag, name))
        return None
    try:
        return _fn(**(kwargs or {}))
    except Exception as e:
        silent_exc(e, where="nucleus.self_awareness.SelfAwarenessEngine::_call_getter", level="debug")
        gaps.append("%s:error(%s)" % (tag, type(e).__name__))
        return None

#: 画像中所有"字典型"字段名（汇总结果的合法落点）。
_PROFILE_DICT_FIELDS = (
    "code_health",
    "runtime_health",
    "knowledge_health",
    "evolution_health",
    "production_consumption",
    "fake_loops",
    # ★主线第20批 T3：PHASE18 阶段二「动静结合」的两个动态维度
    "runtime_events",
    "organ_activity",
    # ★主线第21批 T3：跨文件调用图 → 代码结构健康度（P3-3）
    "call_graph_health",
    # ★443刀2：PHASE18 第 7/8 维（性能基线 / 数据一致性）
    "perf_baseline",
    "data_consistency",
    "extra",
)


def _engine_enabled() -> bool:
    """读取引擎总开关（默认 True）。config 不可用时按开启处理。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_SELF_AWARENESS_ENGINE", True))
    except Exception as e:  # 开关读取不得影响业务
        _logger.debug("读取自我认知引擎开关失败，按开启处理: %s: %s",
                      type(e).__name__, e)
        return True


def _timeout_sec() -> float:
    """读取单分析器超时秒数（默认 30）。"""
    try:
        import config
        return float(getattr(config, "SELF_AWARENESS_TIMEOUT_SEC", 30))
    except Exception as e:
        _logger.debug("读取分析器超时配置失败，用默认 30s: %s: %s",
                      type(e).__name__, e)
        return 30.0


#: ★405刀1：分析器超时分级（秒）。
#: 背景：此前 5 个分析器串行 + 统一 30s。call_graph 单跑实测 18–20s
#:   （Pass1 6.2s + Pass2 14.0s），框架满载时被 GIL 争抢可拉到 100s+ ⇒ 必然超时、
#:   结果被丢弃、画像三维空。分级后 call_graph 给到 120s，留足争抢余量。
_TIMEOUT_TIERS = {
    "call_graph": 120.0,
    "knowledge_quality": 60.0,
}
#: 未列入分级的分析器用这个（与历史 SELF_AWARENESS_TIMEOUT_SEC 默认值一致）
_DEFAULT_ANALYZER_TIMEOUT = 30.0


def _analyzer_timeout_sec(name: str, fallback: float | None = None) -> float:
    """按分析器名取分级超时。

    优先级（高 → 低）：
      1. ``config.ANALYZER_TIMEOUT_OVERRIDES[name]``（运维热调，无需改码）
      2. 内置分级 ``_TIMEOUT_TIERS``
      3. 调用方传入的 ``fallback``（引擎构造参数 ``timeout_sec``）
      4. ``config.SELF_AWARENESS_TIMEOUT_SEC`` / 30s

    ★把 fallback 放在分级**之后**是刻意的：构造参数是「全局默认」，
    分级是「按分析器特调」，特调应当赢。否则实例化时传一次 30 就等于把
    分级表整体废掉。
    """
    _nm = str(name or "")
    try:
        import config
        _ov = getattr(config, "ANALYZER_TIMEOUT_OVERRIDES", None)
        if isinstance(_ov, dict) and _nm in _ov:
            _v = float(_ov[_nm])
            if _v > 0:
                return _v
    except Exception as _e:
        silent_exc(_e, where="SelfAwarenessEngine::_analyzer_timeout_sec", level="debug")
    if _nm in _TIMEOUT_TIERS:
        return _TIMEOUT_TIERS[_nm]
    if fallback is not None and float(fallback) > 0:
        return float(fallback)
    return _timeout_sec()


# ----------------------------------------------------------------------
# ★405刀1：分析器独立线程池（2 worker）
# ----------------------------------------------------------------------
_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
_POOL_WORKERS: int | None = None


def _pool_workers() -> int:
    """读 ``config.ANALYZER_POOL_WORKERS``（默认 2；0 = 不启用异步）。

    ★426 刀1：再过一道预算表（`self_awareness`=2）。这个池是"少一个 worker 就少一条
    分析结论"的池，预算与现值相同 —— 登记是为了让总量可见，不是来砍它的。
    """
    try:
        import config
        _n = max(0, int(getattr(config, "ANALYZER_POOL_WORKERS", 2)))
        if _n <= 0:
            return 0
        from utils.thread_budget import cap as _m426_cap
        return int(_m426_cap("self_awareness", _n))
    except Exception as _e:
        silent_exc(_e, where="SelfAwarenessEngine::_pool_workers", level="debug")
        return 2


def get_analyzer_pool() -> ThreadPoolExecutor | None:
    """取分析器线程池（懒建；worker 数配为 0 时返回 None）。

    ★为什么要独立池：分析器跑在**框架主循环之外**，不能占用请求/对话线程。
    这是任务书 405 刀1「异步化」的落点，配置为 0 即完全退回同步语义。
    """
    global _POOL, _POOL_WORKERS
    _n = _pool_workers()
    if _n <= 0:
        return None
    with _POOL_LOCK:
        if _POOL is None or _POOL_WORKERS != _n:
            if _POOL is not None:
                _POOL.shutdown(wait=False)
            _POOL = ThreadPoolExecutor(max_workers=_n,
                                       thread_name_prefix="SelfAwarenessPool")
            _POOL_WORKERS = _n
            try:
                from utils.thread_budget import register as _m426_reg
                _m426_reg("self_awareness", _POOL)
            except Exception as _m426_e:
                silent_exc(_m426_e, where="SelfAwarenessEngine::register 426刀1", level="debug")
            _logger.info("[405刀1] 分析器线程池已建立：%d worker", _n)
        return _POOL


def reset_analyzer_pool() -> None:
    """测试用：销毁线程池（下次取用时按当前配置重建）。"""
    global _POOL, _POOL_WORKERS
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.shutdown(wait=False)
        _POOL = None
        _POOL_WORKERS = None


def _cache_enabled() -> bool:
    """分片缓存总开关（``config.ANALYZER_CACHE_ENABLED``，默认 True）。"""
    try:
        import config
        return bool(getattr(config, "ANALYZER_CACHE_ENABLED", True))
    except Exception as _e:
        silent_exc(_e, where="SelfAwarenessEngine::_cache_enabled", level="debug")
        return True


def _project_root() -> str:
    """项目根目录（`nucleus/self_awareness/xxx.py` 上溯 3 层）。

    ★注意：这是**本文件位置**推导的"代码所在项目"，与"运行时 cwd"无关，
    静态分析类集成（LogAnalyzer / CodeReviewEngine）都应基于它。
    """
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def _integration_enabled(attr: str, default: bool = True) -> bool:
    """读取某个整合开关（默认 True；config 不可用时按默认值）。"""
    try:
        import config
        return bool(getattr(config, attr, default))
    except Exception as e:  # 开关读取不得影响业务
        _logger.debug("读取整合开关 %s 失败，按默认值 %s: %s: %s",
                      attr, default, type(e).__name__, e)
        return default


# ===== ★443刀2：PHASE18 第 7/8 维的参数读取 =====
def _m443_cfg(name: str, default):
    """读 config 的同名配置；缺失/异常 ⇒ default（读配置不得影响分析器）。"""
    try:
        import config
        return getattr(config, name, default)
    except Exception as e:
        _logger.debug("读取配置 %s 失败，用默认值 %r: %s: %s", name, default,
                      type(e).__name__, e)
        return default


def _m443_perf_modules() -> tuple[str, ...]:
    """参与性能基线测量的模块（相对项目根，'/' 分隔）。"""
    _v = _m443_cfg("M443_PERF_MODULES", (
        "config.py",
        "nucleus/knowledge_access_layer.py",
        "organs/body/PulseLiver.py",
    ))
    if isinstance(_v, str):
        _v = (_v,)
    _out = tuple(str(x).replace("\\", "/") for x in (_v or ()) if str(x).strip())
    return _out


def _m443_perf_ratio() -> float:
    """退化判定倍数（now / baseline > 该值 ⇒ 记一条 regression）。"""
    try:
        _v = float(_m443_cfg("M443_PERF_REGRESSION_RATIO", 1.5))
    except (TypeError, ValueError) as e:
        _logger.debug("M443_PERF_REGRESSION_RATIO 取值非法，回落 1.5: %s", e)
        return 1.5
    return _v if _v > 1.0 else 1.5


def _m443_perf_repeats() -> int:
    try:
        _v = int(_m443_cfg("M443_PERF_REPEATS", 3))
    except (TypeError, ValueError) as e:
        _logger.debug("M443_PERF_REPEATS 取值非法，回落 3: %s", e)
        return 3
    return max(_v, 1)


def _m443_perf_timeout() -> float:
    try:
        _v = float(_m443_cfg("M443_PERF_TIMEOUT_SEC", 20.0))
    except (TypeError, ValueError) as e:
        _logger.debug("M443_PERF_TIMEOUT_SEC 取值非法，回落 20.0: %s", e)
        return 20.0
    return _v if _v > 0 else 20.0


def _m443_baseline_path(override: str | None = None) -> str:
    """性能基线文件绝对路径（override 供测试注入）。"""
    _rel = str(_m443_cfg("M443_PERF_BASELINE_PATH",
                         "data/monitor/perf_baseline.json") or "")
    _p = override or _rel
    return _p if os.path.isabs(_p) else os.path.join(_project_root(), _p)


def _m443_load_baseline(path: str) -> dict:
    """读基线；不存在/损坏 ⇒ 空 dict（**不猜**，下次重记）。"""
    try:
        from nucleus.data.DataAccessLayer import safe_read_json
        _d = safe_read_json(path, default={})
        return dict(_d) if isinstance(_d, dict) else {}
    except Exception as e:
        _logger.debug("读性能基线失败（按空基线处理）: %s: %s", type(e).__name__, e)
        return {}


def _m443_save_baseline(path: str, data: dict, allow_write: bool = True) -> bool:
    """写基线；失败只留痕（基线写不进去不该让整维失败）。"""
    if not allow_write:
        return False
    try:
        from nucleus.data.DataAccessLayer import safe_write_json
        _dir = os.path.dirname(path)
        if _dir:
            os.makedirs(_dir, exist_ok=True)
        return bool(safe_write_json(path, data, backup=False))
    except Exception as e:
        _logger.warning("写性能基线失败（本次读数仅入报告）: %s: %s",
                        type(e).__name__, e)
        return False


def _m443_data_sample_limit() -> int:
    try:
        _v = int(_m443_cfg("M443_DATA_SAMPLE_LIMIT", 200))
    except (TypeError, ValueError) as e:
        _logger.debug("M443_DATA_SAMPLE_LIMIT 取值非法，回落 200: %s", e)
        return 200
    return _v if _v > 0 else 200


def _structure_rescan_enabled() -> bool:
    """★第311批 刀2：结构变化 → 图重扫 的消费者开关（默认 **False**，影子先开一窗）。

    用 `getattr(config, KEY, DEFAULT)` 读（与 M92 守卫同范式）⇒ 不需在 config.py
    预先声明，避免动配置登记册（register_columns）的列基线。
    """
    try:
        import config
        return bool(getattr(config, "ENABLE_STRUCTURE_RESCAN", False))
    except Exception as e:  # 开关读取失败按「关」处理，绝不因配置异常触发重扫
        _logger.debug("读取 ENABLE_STRUCTURE_RESCAN 失败，按 False: %s: %s",
                      type(e).__name__, e)
        return False


#: ★364刀B2：最近一次结构重扫的耗时读数（模块级，供观测面/自检读取）
_m364_last_rescan: dict = {}


def m364_last_rescan() -> dict:
    """★364刀B2：读最近一次结构重扫的耗时与差集（只读拷贝）。"""
    return dict(_m364_last_rescan or {})


def _structure_rescan_interval() -> float:
    """两次重扫之间的最小间隔（秒）；读不到按 300s。"""
    try:
        import config
        return max(0.0, float(getattr(config, "RESCAN_MIN_INTERVAL_SEC", 300.0)))
    except Exception as e:
        _logger.debug("读取 RESCAN_MIN_INTERVAL_SEC 失败，按 300s: %s: %s",
                      type(e).__name__, e)
        return 300.0


# ===== ★324批刀1：调用图重建的**独立节拍**（根治"活体不产新图"）=====
# 324 实测根因（不是"节拍失效"，是**压根没有小时级图节拍**）：
#   · 生产唯一图落盘路径 = DailyScheduler **每日 03:00** 的 `run_all_analyses()`
#     → `integrate_call_graph()` → `dump_graph_snapshot()`
#     ⇒ 11:37 重启后下一次日调度是**次日 03:00**，"12:37 后无新图"是设计如此；
#   · `interval=3600` 属**派单钩子**（patch_execution_dispatch），与图重建无关
#     （323 刀6 曾把两者混为一谈，本批订正）；
#   · 16:26 有 `unresolved_samples_*.jsonl` 无 graph_*.json，是因为 dispatch/ledger
#     两处直接 `CallGraphAnalyzer().analyze()`——**analyze 会 dump_samples，不会 dump_graph**。
# 本函数给图重建一个显式 tick 入口：挂既有 60s 轮询，按 `CALL_GRAPH_REBUILD_INTERVAL_SEC`
# 自节流（默认 3600s；单次全量 AST 实测 ≈16.5s，占空比 ≈0.46%）。
_M324_GRAPH_REBUILD_TS = 0.0


def _graph_rebuild_interval() -> float:
    """图重建最小间隔（秒）；读不到按 3600s，下限 60s（防误配成 0 打爆 CPU）。"""
    try:
        import config
        return max(60.0, float(getattr(config, "CALL_GRAPH_REBUILD_INTERVAL_SEC", 3600.0)))
    except Exception as e:
        _logger.debug("读取 CALL_GRAPH_REBUILD_INTERVAL_SEC 失败，按 3600s: %s: %s",
                      type(e).__name__, e)
        return 3600.0


def rebuild_graph_snapshot(now: float | None = None, force: bool = False) -> dict:
    """★324批刀1：按节拍重建并落盘调用图（唯一入口，供 tick 钩子/运维调用）。

    口径：只走既有 `integrate_call_graph()`（同一把尺子），不新造图；
    落盘失败只留痕不影响节拍；返回值永远带 `status`，不返回 None。
    """
    global _M324_GRAPH_REBUILD_TS
    _now = float(time.time() if now is None else now)
    _iv = _graph_rebuild_interval()
    # ★493.481 WP3：开关开 ⇒ 只消费 .dirty 标记；关 ⇒ 逐字旧路径（忽略遗留 .dirty 不删）
    if _m49481_flag("M49480_STRUCT_CHANGE_DIRTY_ONLY"):
        return _m49481_rebuild_dirty_only(_now, force, _iv)
    if not force and _M324_GRAPH_REBUILD_TS and (_now - _M324_GRAPH_REBUILD_TS) < _iv:
        return {"status": "skipped_not_due",
                "elapsed_sec": round(_now - _M324_GRAPH_REBUILD_TS, 1),
                "interval_sec": _iv}
    _M324_GRAPH_REBUILD_TS = _now
    try:
        _eng = get_self_awareness_engine()
        _health = _eng.integrate_call_graph()
    except Exception as e:
        _logger.warning("[324刀1] 图重建失败（不影响节拍）: %s: %s",
                        type(e).__name__, e)
        return {"status": "error", "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    if isinstance(_health, dict) and str(_health.get("status") or "") == "busy":
        _logger.info("[324刀1/493.481] 图重建本轮 busy ⇒ 跳过（不记失败）")
        return {"status": "busy"}
    if not _health:
        _logger.info("[324刀1] 图重建返回空（开关关闭或异常）")
        return {"status": "empty"}
    _dump = str(_health.get("graph_dump") or "")
    _mtime = 0.0
    if _dump and os.path.isfile(_dump):
        try:
            _mtime = float(os.path.getmtime(_dump))
        except OSError as e:
            _logger.debug("[324刀1] 图 mtime 读取失败: %s", e)
    _gfile = os.path.basename(_dump) if _dump else ""
    try:
        from nucleus.self_inspector import update_review_graph_identity
        update_review_graph_identity(graph_file=_gfile, graph_mtime=_mtime,
                                     source="tick_rebuild")
    except Exception as e:
        _logger.debug("[324刀1] 图身份回写失败: %s: %s", type(e).__name__, e)
    _stats = dict(_health.get("graph_stats") or {})
    _logger.info("[324刀1] 图重建完成 graph=%s mtime=%.0f edges_total=%s unresolved=%s "
                 "external=%s 间隔=%.0fs",
                 _gfile or "-", _mtime, _stats.get("total_calls", "?"),
                 _stats.get("unresolved_calls", "?"), _stats.get("external_calls", "?"), _iv)
    return {"status": "rebuilt", "graph_file": _gfile, "graph_mtime": _mtime,
            "interval_sec": _iv, "stats": _stats}


def register_graph_rebuild_tick(scheduler: "object | None" = None) -> str:
    """把图重建挂入 DailyScheduler 的 tick 钩子（60s 轮询上自节流）。返回钩子名或空串。"""
    try:
        _sched = scheduler
        if _sched is None:
            from nucleus.self_awareness.DailyScheduler import get_daily_scheduler
            _sched = get_daily_scheduler()
        if _sched is None:
            return ""
        if not hasattr(_sched, "add_tick_hook"):
            _logger.info("[324刀1] 调度器不支持 tick 钩子 ⇒ 图重建退回每日全量分析")
            return ""
        _name = _sched.add_tick_hook("call_graph_rebuild_324_tick",
                                     rebuild_graph_snapshot)
        _logger.info("[324刀1] 图重建 tick 钩子已注册 name=%s 间隔=%.0fs",
                     _name, _graph_rebuild_interval())
        return str(_name or "")
    except Exception as e:
        _logger.warning("[324刀1] 图重建钩子注册失败（不影响启动）: %s: %s",
                        type(e).__name__, e)
        return ""


#: 审查/统计时应排除的目录名（备份 / 临时 / 缓存）
_NON_SOURCE_SEGMENTS = ("tmp", "__pycache__", ".git", ".pytest_cache",
                        "node_modules", "venv", "logs", "data")


def _is_non_source_path(file_path: Any) -> bool:
    """判断路径是否属于「非源码」目录（备份 / 临时 / 缓存），用于过滤审查结果。

    ★主线第19批 T4 实测：CodeReviewEngine 的 ruff 全项目扫描会包含
    `.bak_batchN/` 备份目录，若不过滤会把它算进问题数（污染基线）。
    """
    _p = str(file_path or "").replace("\\", "/").lower()
    if not _p:
        return False
    for _seg in _p.split("/"):
        if not _seg:
            continue
        if _seg.startswith(".bak") or _seg in _NON_SOURCE_SEGMENTS:
            return True
    return False


def _dig(data: Any, keys: list, default: Any = 0) -> Any:
    """安全取嵌套字典值（任一层缺失或类型不符都返回 default）。"""
    _cur = data
    for _k in keys:
        if not isinstance(_cur, dict):
            return default
        _cur = _cur.get(_k)
        if _cur is None:
            return default
    return _cur


def _now_iso() -> str:
    """当前本地时间 ISO 串（秒精度）。"""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    except Exception as e:
        _logger.debug("时间格式化失败: %s: %s", type(e).__name__, e)
        return ""


@dataclass
class SelfAwarenessProfile:
    """自我认知画像（统一数据模型）。

    所有字段均有默认值，保证向后兼容：旧版本 JSON 缺字段时 `from_dict` 仍可解析。
    """

    timestamp: str = ""
    code_health: dict = field(default_factory=dict)
    runtime_health: dict = field(default_factory=dict)
    knowledge_health: dict = field(default_factory=dict)
    evolution_health: dict = field(default_factory=dict)
    production_consumption: dict = field(default_factory=dict)
    fake_loops: dict = field(default_factory=dict)
    #: ★主线第20批 T3：运行时事件统计（EventTap 旁路数据，动静结合）
    runtime_events: dict = field(default_factory=dict)
    #: ★主线第20批 T3：器官活跃度分析（基于 runtime_events.by_source）
    organ_activity: dict = field(default_factory=dict)
    #: ★主线第21批 T3：跨文件调用图健康度（孤立/热点/循环/深度/耦合）
    call_graph_health: dict = field(default_factory=dict)
    #: ★443刀2：第 7 维 —— 模块导入耗时的跨时间自比（退化预警）
    perf_baseline: dict = field(default_factory=dict)
    #: ★443刀2：第 8 维 —— 经验库/知识节点的一致性（污染/可疑/重复）
    data_consistency: dict = field(default_factory=dict)
    summary: str = ""
    #: 未归类分析器结果的落点（扩展位，保证任意分析器都不会丢结果）
    extra: dict = field(default_factory=dict)
    # ★主线第38批 T1（P2-213）：综合评分 / 健康等级 / 最严重问题
    #   · overall_score：各**可用**维度评分的加权平均（权重可配置，默认等权）；
    #     可用维度 < 2 个时为 None（不可用维度不参与，见 compute_overall_score）。
    #   · health_level：≥80 healthy / 60-79 moderate / 40-59 concerning /
    #     <40 critical（档位定义见 health_bands.level_v1）；overall_score 为 None 时 "unknown"。
    #   · top_issues：跨维度按归一化 severity 排序的前 N 条（默认 5）。
    # _m38_t1t2
    overall_score: float | None = None
    health_level: str = "unknown"
    top_issues: list = field(default_factory=list)
    # ★193刀1：LFI 五维原值影子拍（灰度四拍第一拍）—— 独立字段，零权重参与 overall_score。
    #   存 LFI 五维原始值（连通性/中心性/冗余度/健康度，活跃度暂不入）；
    #   diff 核验用，不影响综合评分（compute_overall_score 只遍历 _PROFILE_DICT_FIELDS）。
    lfi_raw: dict | None = None

    # ------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        """转可序列化字典。"""
        return {
            "timestamp": self.timestamp,
            "code_health": dict(self.code_health or {}),
            "runtime_health": dict(self.runtime_health or {}),
            "knowledge_health": dict(self.knowledge_health or {}),
            "evolution_health": dict(self.evolution_health or {}),
            "production_consumption": dict(self.production_consumption or {}),
            "fake_loops": dict(self.fake_loops or {}),
            "runtime_events": dict(self.runtime_events or {}),
            "organ_activity": dict(self.organ_activity or {}),
            "call_graph_health": dict(self.call_graph_health or {}),
            "perf_baseline": dict(self.perf_baseline or {}),
            "data_consistency": dict(self.data_consistency or {}),
            "summary": self.summary,
            "extra": dict(self.extra or {}),
            # ★主线第38批 T1（P2-213）：非字典型字段（标量 + 列表）
            "overall_score": self.overall_score,
            "health_level": self.health_level,
            "top_issues": [dict(x) for x in (self.top_issues or [])
                           if isinstance(x, dict)],
            # ★193刀1：LFI 五维原值影子拍字段（连通性/中心性/冗余度/健康度，活跃度暂不入）
            "lfi_raw": (dict(self.lfi_raw) if isinstance(self.lfi_raw, dict) else None),
            # ★197刀2：口径统一层③——断代标注（本画像为 v1 引擎口径快照；v2 记录见 quality_trend.jsonl）
            "caliber_version": "v1",
        }

    @classmethod
    def from_dict(cls, data: Any) -> SelfAwarenessProfile:
        """从字典构造（容错：非 dict 入参返回空画像，缺字段用默认值）。"""
        if not isinstance(data, dict):
            _logger.debug("SelfAwarenessProfile.from_dict 收到非字典入参: %r",
                          type(data).__name__)
            return cls()
        _p = cls()
        _p.timestamp = str(data.get("timestamp", "") or "")
        _p.summary = str(data.get("summary", "") or "")
        for _f in _PROFILE_DICT_FIELDS:
            _v = data.get(_f)
            setattr(_p, _f, dict(_v) if isinstance(_v, dict) else {})
        # ★主线第38批 T1（P2-213）：overall_score/health_level/top_issues 单独容错解析
        _os = data.get("overall_score")
        _p.overall_score = (float(_os) if isinstance(_os, (int, float))
                            and not isinstance(_os, bool) else None)
        _hl = str(data.get("health_level", "") or "").strip()
        _p.health_level = _hl if _hl else "unknown"
        _ti = data.get("top_issues")
        _p.top_issues = ([dict(x) for x in _ti if isinstance(x, dict)]
                         if isinstance(_ti, list) else [])
        # ★193刀1：LFI 五维原值影子拍字段（容错解析，非 dict 视为 None）
        _lfi = data.get("lfi_raw")
        _p.lfi_raw = dict(_lfi) if isinstance(_lfi, dict) else None
        return _p

    def merge(self, other: Any) -> SelfAwarenessProfile:
        """与另一份画像合并（other 覆盖同名字段；返回 self 便于链式调用）。

        · 字典字段：逐键覆盖（other 优先）
        · timestamp：取较新（字符串比较，ISO 格式天然可比）
        · summary：非空则拼接
        """
        if other is None:
            return self
        _o = other if isinstance(other, SelfAwarenessProfile) else \
            SelfAwarenessProfile.from_dict(other)
        for _f in _PROFILE_DICT_FIELDS:
            _cur = getattr(self, _f, None) or {}
            _new = getattr(_o, _f, None) or {}
            if _new:
                _merged = dict(_cur)
                _merged.update(_new)
                setattr(self, _f, _merged)
        if _o.timestamp and _o.timestamp > (self.timestamp or ""):
            self.timestamp = _o.timestamp
        if _o.summary:
            self.summary = (f"{self.summary} | {_o.summary}").strip(" |") \
                if self.summary else _o.summary
        # ★主线第38批 T1（P2-213）：标量/列表字段的合并语义（other 优先，空值不覆盖）
        if getattr(_o, "overall_score", None) is not None:
            self.overall_score = _o.overall_score
        if getattr(_o, "health_level", "") and _o.health_level != "unknown":
            self.health_level = _o.health_level
        if getattr(_o, "top_issues", None):
            self.top_issues = [dict(x) for x in _o.top_issues
                               if isinstance(x, dict)]
        return self


class SelfAwarenessEngine:
    """自我认知引擎（可多实例；生产建议用 get_self_awareness_engine() 单例）。"""

    def __init__(self, timeout_sec: float | None = None) -> None:
        self._lock = threading.RLock()
        self._analyzers: list[tuple[str, AnalyzerFunc, str]] = []
        self._profile = SelfAwarenessProfile(timestamp=_now_iso())
        self._last_run: dict[str, dict[str, Any]] = {}
        self._run_count = 0
        self._skipped_off = 0
        self._timeout_sec = timeout_sec
        # ★493.476 A198-WP5：generation / cancel event / live threads / 影子计数
        self._run_gen = 0
        self._cancel_evt = threading.Event()
        self._live_threads: dict = {}
        self._m49476_tls = threading.local()
        self._m49468_shadow = {
            "would_cancel": 0, "thread_end_delta_ms": 0.0,
            "cancelled_writes": 0, "cancelled_runs": 0,
        }
        # ★405刀1：异步化 —— 最近一次**成功**完成的画像 + 完成时刻。
        #   口径刻意分开存：`_profile` 是「最后一次跑的结果」（可能全超时），
        #   `_last_success_*` 才是 get_portrait() 该读的东西。两者混淆会让
        #   一次全超时的空画像顶掉上一份好画像，等于把好不容易跑出来的结果弄丢。
        self._last_success_ts: float | None = None
        self._last_success_profile: SelfAwarenessProfile | None = None
        self._inflight: Future | None = None
        # ★第311批 刀2：结构变化脉冲的消费者状态（订阅 + 重扫节流 + 计数）
        self._m311_consumer_cond = ""
        self._m311_last_rescan_ts = 0.0
        self._m311_rescan_count = 0
        # ★493.481：WP2b 结果复用（内存）/ WP4② 分段计时 / 测试注入的项目根
        self._m49481_project_root: str | None = None
        self._m49481_last_split: dict | None = None
        self._m49481_ttl_cache: dict = {}
        self._m311_ensure_structure_consumer()
        # ★第311批 刀2：传感端挂在**既有节拍**上（不新增定时器/不加 122s）——
        #   每轮自认知拍跑一次指纹差分（进程内 60s 合并窗口；稳态实测 48ms）。
        try:
            self.register_analyzer("structure_change",
                                   lambda _e: _e._m311_scan_structure(),
                                   "structure_change", replace=True)
        except Exception as _re:
            _logger.debug("[311刀2] 注册结构指纹分析器失败: %s: %s",
                          type(_re).__name__, _re)

    # ------------------------------------------------------------------
    # 分析器注册
    # ------------------------------------------------------------------
    def register_analyzer(self, name: str, analyzer_func: AnalyzerFunc,
                          target_field: str | None = None,
                          replace: bool = False) -> bool:
        """注册一个分析器。

        Args:
            name: 分析器唯一名（如 "production_consumption"）。
            analyzer_func: 签名 `(engine) -> dict`。
            target_field: 结果写入画像的哪个字段；None 时按 name 自动匹配
                （匹配不到则落入 `extra`）。
            replace: 同名分析器是否替换（默认 False 时忽略重复注册）。

        Returns:
            是否成功注册（重复且未 replace 时返回 False）。
        """
        if not callable(analyzer_func):
            raise TypeError("analyzer_func 必须是可调用对象")
        _name = str(name or "").strip()
        if not _name:
            raise ValueError("分析器 name 不能为空")
        _fld = target_field if target_field in _PROFILE_DICT_FIELDS else (
            _name if _name in _PROFILE_DICT_FIELDS else "")
        with self._lock:
            _exists = any(n == _name for n, _, _ in self._analyzers)
            if _exists and not replace:
                _logger.debug("分析器已存在，忽略重复注册: %s", _name)
                return False
            if _exists:
                self._analyzers = [x for x in self._analyzers if x[0] != _name]
            self._analyzers.append((_name, analyzer_func, _fld))
        return True

    def unregister_analyzer(self, name: str) -> bool:
        """移除某个分析器。"""
        with self._lock:
            _before = len(self._analyzers)
            self._analyzers = [x for x in self._analyzers if x[0] != name]
            return len(self._analyzers) != _before

    def list_analyzers(self) -> list[str]:
        """已注册分析器名（按注册顺序）。"""
        with self._lock:
            return [n for n, _, _ in self._analyzers]

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def _run_with_timeout(self, name: str, func: AnalyzerFunc,
                          timeout: float, gen: int | None = None,
                          token: Any = None) -> tuple[Any, str | None]:
        """在独立 daemon 线程中执行分析器；超时返回 (None, "timeout")。

        ★493.476 A198-WP5：`ENABLE_M49468_ENGINE_CANCEL=True` 时超时递增 generation、
        置 `_cancel_evt` 并协作取消（token.aborted），不 join 阻塞主链、不中断主链；
        关态逐字旧行为（仅记录 would_cancel / thread_end_delta_ms 影子计数）。
        """
        _cancel_on = _m49476_cancel_enabled()
        _gen = int(self._run_gen if gen is None else gen)
        _tok = token if token is not None else _AbortToken(self, _gen)
        _box: dict[str, Any] = {}
        _err: dict[str, Any] = {}
        _deadline: list = [0.0]
        try:
            from nucleus.self_awareness.CallGraphAnalyzer import _AnalyzerAborted
        except Exception as _e_imp:  # noqa: BLE001
            silent_exc(_e_imp, where="SelfAwarenessEngine._run_with_timeout.import",
                       level="debug")
            _AnalyzerAborted = Exception  # type: ignore

        def _target() -> None:
            self._m49476_tls.token = _tok
            try:
                if _cancel_on and _tok.aborted:
                    self._m49468_shadow["cancelled_writes"] = int(
                        self._m49468_shadow.get("cancelled_writes") or 0) + 1
                    return
                _val = func(self)
                if _cancel_on and _tok.aborted:
                    self._m49468_shadow["cancelled_writes"] = int(
                        self._m49468_shadow.get("cancelled_writes") or 0) + 1
                    return
                _box["value"] = _val
            except _AnalyzerAborted as _e_ab:
                silent_exc(_e_ab, where="SelfAwarenessEngine._run_with_timeout.aborted",
                           level="debug")
                self._m49468_shadow["cancelled_writes"] = int(
                    self._m49468_shadow.get("cancelled_writes") or 0) + 1
            except Exception as e:  # 单分析器失败不得影响整体
                _err["error"] = e
            finally:
                _dl = float(_deadline[0] or 0.0)
                if _dl > 0:
                    _delta = round((time.perf_counter() - _dl) * 1000.0, 2)
                    self._m49468_shadow["thread_end_delta_ms"] = _delta
                try:
                    self._live_threads.pop(id(threading.current_thread()), None)
                except Exception as _e_pop:  # noqa: BLE001
                    silent_exc(_e_pop, where="SelfAwarenessEngine._run.live_threads",
                               level="debug")

        _t = threading.Thread(target=_target, name=f"SelfAwareness-{name}",
                              daemon=True)
        try:
            self._live_threads[id(_t)] = _t
        except Exception as _e_reg:  # noqa: BLE001
            silent_exc(_e_reg, where="SelfAwarenessEngine._run.register", level="debug")
        _t.start()
        _t.join(max(0.001, float(timeout)))
        if _t.is_alive():
            _deadline[0] = time.perf_counter()
            if _cancel_on:
                with self._lock:
                    self._run_gen = int(self._run_gen) + 1
                    self._cancel_evt.set()
                    self._m49468_shadow["cancelled_runs"] = int(
                        self._m49468_shadow.get("cancelled_runs") or 0) + 1
                if hasattr(_tok, "cancel"):
                    _tok.cancel("timeout")
            self._m49468_shadow["would_cancel"] = int(
                self._m49468_shadow.get("would_cancel") or 0) + 1
            return None, "timeout"
        if "error" in _err:
            _e = _err["error"]
            return None, f"error: {type(_e).__name__}: {_e}"
        return _box.get("value"), None

    # ------------------------------------------------------------------
    # ★第311批 刀2：结构变化 → 图重扫（二级实体化 MVP · 消费端）
    # ------------------------------------------------------------------
    def _m311_scan_structure(self) -> dict:
        """传感端入口（自认知节拍调用）：指纹差分 → 一条聚合脉冲。失败绝不影响引擎。"""
        try:
            from nucleus.self_inspector import get_self_inspector
            _ins = get_self_inspector()
            if _ins is None or not hasattr(_ins, "detect_structure_changes"):
                return {"status": "no_inspector"}
            return _ins.detect_structure_changes(emit=True)
        except Exception as e:
            _logger.warning("[311刀2] 结构指纹扫描失败（不影响引擎）: %s: %s",
                            type(e).__name__, e)
            return {"status": "error", "error": str(e)[:200]}

    def _m311_ensure_structure_consumer(self) -> str:
        """订阅 `code.structure.changed`（幂等）；返回订阅 id，失败/无信息场返回空串。

        订阅本身零开销（开关在 handler 首行判），所以默认就订阅——
        这样 `ENABLE_STRUCTURE_RESCAN` 翻成 True 时**无需重启装配**即可生效。
        """
        if self._m311_consumer_cond:
            return self._m311_consumer_cond
        try:
            from nucleus.const import Event
            from nucleus.field.InfoField import get_info_field
            _fi = get_info_field()
            if _fi is None:
                return ""
            _cid = _fi.register_condition(
                organ_name="self_awareness_engine",
                event_types=[Event.CODE_STRUCTURE_CHANGED],
                min_priority=0,
                handler=self._on_structure_changed)
            self._m311_consumer_cond = _cid
            _logger.debug("[311刀2] 已订阅 %s（重扫开关=%s）",
                          Event.CODE_STRUCTURE_CHANGED, _structure_rescan_enabled())
            return _cid
        except Exception as e:
            _logger.debug("[311刀2] 订阅结构变化失败（不影响引擎）: %s: %s",
                          type(e).__name__, e)
            return ""

    def _on_structure_changed(self, pulse: Any = None) -> dict:
        """消费一条结构变化脉冲 ⇒ 重扫调用图并回写图身份（受开关与最小间隔双重节流）。

        口径纪律：重扫**不会**提高图入边覆盖率（覆盖率取决于 resolve 率），
        它改善的是**新鲜度** —— 让 `graph_file/graph_mtime` 与代码同步，
        避免「数字变了但说不出是哪份图带来的」。
        """
        if not _structure_rescan_enabled():
            return {"status": "disabled"}
        try:
            import os as _os
            _now = time.time()
            # ★364刀B2：单次重扫耗时留痕（重扫是重活，长卡顿要能一眼看出）
            _m364_t0 = time.perf_counter()
            _min_gap = _structure_rescan_interval()
            if self._m311_last_rescan_ts and (_now - self._m311_last_rescan_ts) < _min_gap:
                _logger.info("[311刀2] 图重扫被节流: 距上次 %.1fs < %.0fs",
                             _now - self._m311_last_rescan_ts, _min_gap)
                return {"status": "throttled",
                        "gap_sec": round(_now - self._m311_last_rescan_ts, 1),
                        "min_interval_sec": _min_gap}
            self._m311_last_rescan_ts = _now
            _pl = pulse if isinstance(pulse, dict) else {}
            _payload = _pl.get("payload") or {}
            # ★493.481 WP3：开关开 ⇒ 只原子写 .dirty（不直接建图）；关 ⇒ 逐字旧建图路径
            if _m49481_flag("M49480_STRUCT_CHANGE_DIRTY_ONLY"):
                _dres = _m49481_write_dirty_marker(self, _payload, _now)
                _dres["elapsed_ms"] = round((time.perf_counter() - _m364_t0) * 1000.0, 2)
                if _dres.get("status") == "dirty_marked":
                    _logger.info("[493.481][WP3] 结构变化只置 dirty（未建图）: count=%s",
                                 _dres.get("count"))
                return _dres
            _health = self.integrate_call_graph()
            if isinstance(_health, dict) and str(_health.get("status") or "") == "busy":
                _logger.info("[311刀2/493.481] 图重扫本轮 busy ⇒ 跳过（不记失败）")
                return {"status": "busy"}
            if not _health:
                _logger.info("[311刀2] 图重扫返回空（开关关闭或异常）")
                return {"status": "rescan_empty"}
            _dump = str(_health.get("graph_dump") or "")
            _mtime = 0.0
            if _dump and _os.path.isfile(_dump):
                try:
                    _mtime = float(_os.path.getmtime(_dump))
                except OSError as _e:
                    _logger.debug("[311刀2] 图 mtime 读取失败: %s", _e)
            _gfile = _os.path.basename(_dump) if _dump else ""
            try:
                from nucleus.self_inspector import update_review_graph_identity
                update_review_graph_identity(graph_file=_gfile, graph_mtime=_mtime,
                                             source="structure_rescan")
            except Exception as _ue:
                _logger.debug("[311刀2] 图身份回写失败: %s: %s", type(_ue).__name__, _ue)
            self._m311_rescan_count += 1
            # ★364刀B2：耗时留痕（起止 → elapsed_ms），并进返回结构供观测面读
            _m364_elapsed_ms = round((time.perf_counter() - _m364_t0) * 1000.0, 2)
            _m364_last = {"ts": _now, "elapsed_ms": _m364_elapsed_ms,
                          "graph_file": _gfile,
                          "changed": int(_payload.get("changed_count", 0) or 0),
                          "added": int(_payload.get("added_count", 0) or 0),
                          "removed": int(_payload.get("removed_count", 0) or 0)}
            self._m364_last_rescan = _m364_last
            _logger.info(
                "[311刀2] 结构变化触发的图重扫完成: 第%d次 graph=%s mtime=%.3f "
                "耗时=%.1fms 触发差集(改%d/增%d/删%d)",
                self._m311_rescan_count, _gfile or "-", _mtime, _m364_elapsed_ms,
                int(_payload.get("changed_count", 0) or 0),
                int(_payload.get("added_count", 0) or 0),
                int(_payload.get("removed_count", 0) or 0))
            return {"status": "rescanned", "graph_file": _gfile, "graph_mtime": _mtime,
                    "rescan_count": self._m311_rescan_count,
                    "elapsed_ms": _m364_elapsed_ms}
        except Exception as e:
            _logger.warning("[311刀2] 结构变化消费失败（不影响引擎）: %s: %s",
                            type(e).__name__, e)
            return {"status": "error", "error": str(e)[:200]}

    def run_all_analyses(self, scope: str = "all") -> SelfAwarenessProfile:
        """执行全部（或指定）分析器并汇总为新的画像。

        Args:
            scope: "all" 执行全部；否则只执行 name 或 target_field 命中的分析器。

        Returns:
            汇总后的 SelfAwarenessProfile（同时成为引擎当前画像）。
        """
        if not _engine_enabled():
            with self._lock:
                self._skipped_off += 1
            _logger.debug("自我认知引擎开关关闭，run_all_analyses 直接返回")
            return self.get_profile()

        with self._lock:
            _analyzers = list(self._analyzers)
        _profile = SelfAwarenessProfile(timestamp=_now_iso())
        _runs: dict[str, dict[str, Any]] = {}
        # ★405刀1：分片缓存按轮归零命中计数（跨轮累计看不出"这一轮命中多少"）。
        #   ★用 peek 不用 get：缓存文件实测 13.7 MB，加载约 1s。本轮若不含
        #   call_graph，白付这笔开销毫无意义 —— 真要用的人（integrate_call_graph）
        #   自己会 get_analyzer_cache() 建。这里只"看"已有实体，不"造"。
        _cache_on = _cache_enabled()
        _cache = peek_analyzer_cache() if _cache_on else None
        if _cache is not None:
            _cache.reset_stats()
        _run_t0 = time.perf_counter()

        for _name, _func, _fld in _analyzers:
            if scope != "all" and scope not in (_name, _fld):
                continue
            # ★405刀1：分级超时 —— call_graph 120s / knowledge_quality 60s / 其余 30s
            _timeout = _analyzer_timeout_sec(_name, self._timeout_sec)
            _hit_before = (_cache.stats()["hit"] if _cache is not None else 0)
            _t0 = time.perf_counter()
            _value, _err = self._run_with_timeout(_name, _func, _timeout)
            _elapsed = round((time.perf_counter() - _t0) * 1000.0, 2)
            _hit_after = (_cache.stats()["hit"] if _cache is not None else 0)
            _shards = 0
            if isinstance(_value, dict):
                _st = _value.get("graph_stats")
                _shards = int(((_st or {}).get("shards") if isinstance(_st, dict)
                               else 0) or _value.get("shards") or 0)
            _busy = (_err is None and isinstance(_value, dict)
                     and str(_value.get("status") or "") == "busy")
            _runs[_name] = {
                "status": "busy" if _busy else ("ok" if _err is None else _err),
                "elapsed_ms": _elapsed,
                "field": _fld or _name,
                "timeout_sec": round(float(_timeout), 1),
            }
            # ★405刀1：运行账本（任务书要求 {name, elapsed_ms, shards, cache_hit, ok}）
            _m49481_extra = {"field": _fld or _name,
                             "timeout_sec": round(float(_timeout), 1),
                             "status": ("busy" if _busy else
                                        ("ok" if _err is None else str(_err)[:120]))}
            # ★493.481 WP4②：仅开关开时把 dump_ms/health_ms 写进当日 call_graph 账本条目
            if (_name == "call_graph" and _err is None and isinstance(_value, dict)
                    and _m49481_flag("M49480_DUMP_HEALTH_SPLIT_OBSERVE")):
                _split = getattr(self, "_m49481_last_split", None)
                if isinstance(_split, dict):
                    for _k in ("dump_ms", "health_ms"):
                        _sv = _split.get(_k)
                        if (isinstance(_sv, (int, float))
                                and not isinstance(_sv, bool)):
                            _m49481_extra[_k] = round(float(_sv), 2)
            log_analyzer_run(
                _name, _elapsed, shards=_shards,
                cache_hit=bool(_hit_after > _hit_before), ok=(_err is None),
                extra=_m49481_extra)
            if _busy:
                _logger.info("[493.481] 分析器 %s 本轮 busy ⇒ 跳过（不记失败/不告警）",
                             _name)
            elif _err == "timeout":
                _logger.warning(
                    "分析器 %s 超时(>%.1fs)已跳过（结果丢弃，不阻塞调用方）",
                    _name, _timeout)
            elif _err is not None:
                _logger.warning("分析器 %s 执行失败: %s", _name, _err)
            if _err is None and isinstance(_value, dict) and not _busy:
                _key = _fld or _name
                if _key in _PROFILE_DICT_FIELDS:
                    setattr(_profile, _key, dict(_value))
                else:
                    _profile.extra[_key] = dict(_value)

        # ★193刀1：LFI 五维原值影子拍 —— 写独立字段 lfi_raw（零权重，不影响 overall_score）。
        try:
            from organs.body.PulseBloodVessel import get_blood_vessel as _get_blood_vessel
            from tools.export_lfi import compute_lfi as _compute_lfi
            # ★197刀3：补齐「消费」半步——取活体血管运行态 organ_activity（pulse 计数）传入 LFI；
            #   vessel.get_stats()["organ_activity"] 为 {器官:{sent,received}}，归并成
            #   {器官: 总交互数(int)} 以匹配 compute_lfi(runtime_activity=dict[str,int]) 契约
            #   （195刀2 参数 runtime_activity 就位✓，本次补齐传参这一半步）。
            _vessel = _get_blood_vessel()
            _oa_raw = (_vessel.get_stats().get("organ_activity")
                       if _vessel is not None else None) or {}
            _organ_activity = {
                _o: int((_v.get("sent", 0) if isinstance(_v, dict) else 0)
                        + (_v.get("received", 0) if isinstance(_v, dict) else 0))
                for _o, _v in _oa_raw.items()
            } if _oa_raw else None
            _lfi_payload = _compute_lfi(runtime_activity=_organ_activity) or {}
            _lfi_nodes = []
            for _nd in (_lfi_payload.get("nodes") or []):
                _d = dict(_nd.get("dims") or {})
                # ★197刀3：活跃度运行态已注入（vessel.organ_activity）→ 不再剔除 activity 维
                _lfi_nodes.append({
                    "class_name": _nd.get("class_name"),
                    "name": _nd.get("name"),
                    "category": _nd.get("category"),
                    "dims": _d,
                })
            _profile.lfi_raw = {
                "version": _lfi_payload.get("version", "v1"),
                "node_count": _lfi_payload.get("node_count", 0),
                "nodes": _lfi_nodes,
                "meta": _lfi_payload.get("meta", {}),
                "lfi_step": "shadow_snapshot_1",
                "weighted": False,
            }
        except Exception as _lfi_e:
            silent_exc(_lfi_e, where="nucleus.self_awareness.SelfAwarenessEngine::run_all_analyses LFI_raw_shadow L393", level="debug")

        # ★主线第38批 T1（P2-213）：汇总后计算综合评分 / 健康等级 / 最严重问题
        if _overall_enabled():
            try:
                _apply_overall(_profile)
            except Exception as e:      # 计算失败不得影响画像汇总
                _logger.warning("综合评分计算失败（保持缺省）: %s: %s",
                                type(e).__name__, e)
        _profile.summary = self._build_summary(_profile)
        # ★405刀1："成功"口径 —— 至少一个分析器 ok 且画像确实有内容。
        #   全超时的一轮不更新 _last_success_*，否则一次空跑会把上一份好画像顶掉。
        _ok_count = sum(1 for _r in _runs.values()
                        if _r.get("status") == "ok")
        _has_content = any(bool(getattr(_profile, _f, None))
                           for _f in _PROFILE_DICT_FIELDS if _f != "extra")
        with self._lock:
            self._profile = _profile
            self._last_run = _runs
            self._run_count += 1
            if _ok_count > 0 and _has_content:
                self._last_success_ts = time.time()
                self._last_success_profile = SelfAwarenessProfile.from_dict(
                    _profile.to_dict())
        _total_ms = round((time.perf_counter() - _run_t0) * 1000.0, 2)
        # ★493.100 刀8（L7）：**修正「缓存 关」的口径 bug**。
        #
        # 改前用的是 `:924` 的 `_cache` —— 那是**本轮开始前** `peek` 的快照，
        # 而缓存单例是**分析器在跑的过程中**才 `get_analyzer_cache()` 建出来的
        # （`:922` 注释明说「这里只"看"已有实体，不"造"」）。
        # ⇒ 首次/重启后的那一轮，`_cache` 必然是 None ⇒ 日志永远打「（缓存 关）」。
        #
        # 实测证据（2026-11-24 03:02:26）：
        #   `全量分析完成: 12 个分析器 / 12 成功 / 总耗时 92.99s（缓存 关）`
        # 但同一函数 `:1038` 紧接着 `peek_analyzer_cache()` 拿到了 `_fin` 并 `save()`
        # ⇒ **缓存其实在跑的过程中建好并落盘了**，只是这行日志看的是旧快照。
        #
        # 现在改成**结束时再 peek 一次**（与 `:1038` 同一时点），口径才与实际一致。
        # ⚠️ 这只是**日志修正**，不改变任何执行路径/耗时。
        _cache_end = peek_analyzer_cache() if _cache_on else None
        _cache_txt = ("关（未启用）" if not _cache_on
                      else ("未建（本轮无分析器用缓存）" if _cache_end is None
                            else str(_cache_end.stats())))
        _logger.info("[405刀1] 全量分析完成: %d 个分析器 / %d 成功 / 总耗时 %.2fs（缓存 %s）",
                     len(_runs), _ok_count, _total_ms / 1000.0, _cache_txt)
        # 缓存与账本维护：落盘失败只留痕，绝不影响本轮结果（红线见 AnalyzerCache）。
        # ★这里取的是本轮**结束时**的单例：call_graph 若在本轮跑过，缓存刚被
        # 它建好并写脏，此处负责统一落盘一次（而不是让每个分析器各写一遍）。
        _fin = peek_analyzer_cache() if _cache_on else None
        if _fin is not None:
            _fin.save()
        try:
            _pruned = prune_analyzer_runs()
            if _pruned:
                _logger.debug("[405刀1] 运行账本清理过期行: %d", _pruned)
        except Exception as _pe:
            silent_exc(_pe, where="SelfAwarenessEngine::run_all_analyses::prune",
                       level="debug")
        return _profile

    # ------------------------------------------------------------------
    # ★405刀1：异步提交 + 只读画像（任务书刀1「异步化」）
    # ------------------------------------------------------------------
    def submit_analysis(self, scope: str = "all") -> Future | None:
        """把一轮全量分析提交到独立线程池，**立即返回** Future。

        返回 None 表示未能提交（`ANALYZER_POOL_WORKERS=0` 关闭了异步，或有
        另一轮正在跑）。调用方据此决定要不要退回同步 `run_all_analyses()`。
        """
        _pool = get_analyzer_pool()
        if _pool is None:
            return None
        with self._lock:
            if self._inflight is not None and not self._inflight.done():
                _logger.debug("[405刀1] 已有一轮分析在跑，本次提交跳过")
                return None
            _fut = _pool.submit(self._run_guarded, scope)
            self._inflight = _fut
            return _fut

    def _run_guarded(self, scope: str = "all") -> SelfAwarenessProfile | None:
        """线程池里跑一轮分析；异常只记 WARNING（池里的异常没人接，必须自己吞）。"""
        try:
            return self.run_all_analyses(scope)
        except Exception as _e:
            _logger.warning("[405刀1] 后台分析轮次异常（不影响框架）: %s: %s",
                            type(_e).__name__, _e)
            return None

    def is_analysis_running(self) -> bool:
        """是否有一轮异步分析正在跑。"""
        with self._lock:
            return self._inflight is not None and not self._inflight.done()

    def get_portrait(self) -> dict[str, Any]:
        """只读**最近一次成功**的画像 + `stale_seconds`（★405刀1）。

        与 `get_profile()` 的分工：
          - `get_profile()` 返回 `SelfAwarenessProfile` 对象（可 merge/set），
            语义是「最后一次跑的画像」，可能来自一次全超时的空跑。
          - `get_portrait()` 返回 dict 只读快照，**只认最近一次成功的结果**，
            并附带 `stale_seconds` 说明它有多旧。

        **本方法绝不触发任何分析**（任务书 405 刀1：「不许在请求线程里现算」）。
        要刷新鲜度，调 `submit_analysis()` 异步跑。

        `stale_seconds` 语义（三种"没有"必须能分辨）：
          - 有成功结果 → 距该次成功的秒数（float，可能很大）
          - 从未成功过 → None（**不是 0**：0 会被读成"刚刚跑过"）
          - 时钟回拨     → 0（宁可说"刚跑过"也不给负数）
        """
        with self._lock:
            _prof = self._last_success_profile
            _ts = self._last_success_ts
            _runs = dict(self._last_run)
            _count = self._run_count
            _inflight = self._inflight is not None and not self._inflight.done()
        _age: float | None = None
        if _ts is not None:
            _age = max(0.0, round(time.time() - float(_ts), 3))
        _out: dict[str, Any] = {
            "profile": (_prof.to_dict() if _prof is not None else None),
            "stale_seconds": _age,
            "has_success": _prof is not None,
            "last_run_status": _runs,
            "run_count": _count,
            "analysis_running": _inflight,
            "source": "SelfAwarenessEngine.get_portrait",
        }
        # 便捷镜像：把三个关键维度提到顶层，调用方不用钻两层
        for _f in ("knowledge_health", "fake_loops", "call_graph_health"):
            _v = getattr(_prof, _f, None) if _prof is not None else None
            _out[_f] = dict(_v) if isinstance(_v, dict) else {}
        return _out

    def run_analyzer(self, name: str) -> dict[str, Any] | None:
        """单独执行一个分析器，返回其结果（不改变当前画像）。"""
        with self._lock:
            _hit = next((x for x in self._analyzers if x[0] == name), None)
        if _hit is None:
            return None
        # ★405刀1：与 run_all_analyses 同一套分级（单跑 large 分析器不再被 30s 卡死）
        _timeout = _analyzer_timeout_sec(_hit[0], self._timeout_sec)
        _value, _err = self._run_with_timeout(_hit[0], _hit[1], _timeout)
        if _err is not None:
            _logger.debug("单独执行分析器 %s 未成功: %s", name, _err)
            return None
        return _value if isinstance(_value, dict) else None

    @staticmethod
    def _build_summary(profile: SelfAwarenessProfile) -> str:
        """按各维度结果规模生成一句话总结。"""
        _parts = []
        for _f, _label in (("code_health", "代码"),
                           ("runtime_health", "运行时"),
                           ("knowledge_health", "知识"),
                           ("evolution_health", "进化"),
                           ("production_consumption", "产出消费"),
                           ("fake_loops", "虚假闭环"),
                           ("runtime_events", "运行时事件"),
                           ("organ_activity", "器官活跃度"),
                           ("call_graph_health", "代码结构")):
            _v = getattr(profile, _f, None) or {}
            if _v:
                _parts.append("%s %d 项" % (_label, len(_v)))
        if not _parts:
            return "暂无分析结果"
        return "自我认知画像：" + "，".join(_parts)

    # ------------------------------------------------------------------
    # 画像读取 / 报告 / 持久化
    # ------------------------------------------------------------------
    def get_profile(self) -> SelfAwarenessProfile:
        """当前画像（副本，调用方可安全修改）。"""
        with self._lock:
            return SelfAwarenessProfile.from_dict(self._profile.to_dict())

    def set_profile(self, profile: Any) -> None:
        """替换当前画像（合并语义：`merge`）。"""
        with self._lock:
            self._profile = SelfAwarenessProfile.from_dict(self._profile.to_dict())
            self._profile.merge(profile)

    # ------------------------------------------------------------------
    # ★主线第40批 T4（P2-261 / P2-216）：PHASE18 阶段二 · 只读接入接口
    #   设计依据：docs/设计文档/PHASE18_自我认知引擎_阶段二_结果接入设计_v1.0.md §3.1/§3.2
    #   红线：全部**只读** —— 绝不触发分析、绝不写盘、绝不修改决策。
    # _m40_t4_interfaces
    # ------------------------------------------------------------------
    def _m40_output_dir(self) -> str:
        """画像落盘目录（绝对路径；读 ``SELF_AWARENESS_OUTPUT_DIR``）。"""
        _rel = "data/self_awareness"
        try:
            import config
            _rel = str(getattr(config, "SELF_AWARENESS_OUTPUT_DIR", _rel) or _rel)
        except Exception as e:
            _logger.debug("读取自我认知输出目录失败，用默认值: %s: %s",
                          type(e).__name__, e)
        if os.path.isabs(_rel):
            return _rel
        return os.path.join(_project_root(), _rel.replace("/", os.sep))

    def _m40_latest_profile_file(self) -> str | None:
        """输出目录内**最新**的 ``profile_<ts>.json``（按 mtime）；无则 None。"""
        try:
            _d = self._m40_output_dir()
            if not os.path.isdir(_d):
                return None
            _best, _best_m = None, -1.0
            for _fn in os.listdir(_d):
                if not (_fn.startswith("profile_") and _fn.endswith(".json")):
                    continue
                _fp = os.path.join(_d, _fn)
                try:
                    _m = os.path.getmtime(_fp)
                except OSError as _m369_e:
                    silent_exc(_m369_e, where="nucleus/self_awareness/SelfAwarenessEngine.py:_m40_latest_profile_file", level="debug")
                    continue
                if _m > _best_m:
                    _best, _best_m = _fp, _m
            return _best
        except Exception as e:
            _logger.debug("查找最新画像文件失败: %s: %s", type(e).__name__, e)
            return None

    def _m40_memory_profile_usable(self) -> bool:
        """内存态画像是否"有内容"。

        ★判据必须是**维度数据非空** —— **不能**用 ``timestamp``：
        ``__init__`` 会预置 ``_now_iso()``，导致"从未跑过分析"的引擎也被判为
        有效（实测踩到，会让 ``get_latest_profile()`` 返回空画像而非 ``None``）。
        # _m40_t4_memfix
        """
        try:
            _p = self.get_profile()
        except Exception as e:
            _logger.debug("读取内存画像失败: %s: %s", type(e).__name__, e)
            return False
        if _p is None:
            return False
        return any(bool(getattr(_p, _f, None)) for _f in _PROFILE_DICT_FIELDS)

    def get_latest_profile(self) -> SelfAwarenessProfile | None:
        """返回**最新一次**分析产生的画像（只读，不触发分析、不写盘）。

        数据源优先级（设计文档 §3.1）：
            ① 内存中最近一次 ``run_all_analyses()`` 结果（当次有效）；
            ② 输出目录内最新的 ``profile_<ts>.json``（跨进程 / 冷启动可用）；
            ③ 都不可用 → ``None``（调用方必须容忍 None）。
        """
        if self._m40_memory_profile_usable():
            return self.get_profile()
        _fp = self._m40_latest_profile_file()
        if _fp:
            return self.load_profile(_fp)
        return None

    def get_top_issues(self, n: int = 5) -> list:
        """最严重的 N 个问题（**不返回 None**，便于调用方直接迭代）。

        返回项结构见设计文档 §3.1：``dimension`` / ``dimension_label`` /
        ``severity``（统一 5 级）/ ``original_severity`` / ``description`` /
        ``suggestion``。
        """
        try:
            _limit = int(n) if n is not None else 5
        except (TypeError, ValueError) as _e178:
            silent_exc(_e178, where="nucleus/self_awareness/SelfAwarenessEngine.py::get_top_issues.1272", level="debug")
            _limit = 5
        if _limit <= 0:
            return []
        _p = self.get_latest_profile()
        if _p is None:
            return []
        _ti = getattr(_p, "top_issues", None) or []
        return [dict(x) for x in _ti[:_limit] if isinstance(x, dict)]

    def get_health_level(self) -> str:
        """健康等级：``healthy``/``moderate``/``concerning``/``critical``/``unknown``。"""
        _p = self.get_latest_profile()
        if _p is None:
            return "unknown"
        _hl = str(getattr(_p, "health_level", "") or "").strip()
        return _hl if _hl else "unknown"

    def get_dimension_score(self, dimension: str) -> float | None:
        """指定维度的 0–100 评分；维度不可用 / 名称非法 → ``None``。"""
        if not dimension:
            return None
        _p = self.get_latest_profile()
        if _p is None:
            return None
        if not hasattr(_p, str(dimension)):
            return None
        return _score_of(getattr(_p, str(dimension), None))

    def is_fresh(self, max_age_sec: float = 86400.0) -> bool:
        """画像是否"足够新"（默认 24h 内）。场景 2/3 的使用前置条件。"""
        _p = self.get_latest_profile()
        if _p is None:
            return False
        _ts = str(getattr(_p, "timestamp", "") or "")
        if not _ts:
            return False
        try:
            _t = time.strptime(_ts[:19], "%Y-%m-%dT%H:%M:%S")
            return (time.time() - time.mktime(_t)) <= float(max_age_sec)
        except Exception as e:
            _logger.debug("画像时间解析失败: %s: %s", type(e).__name__, e)
            return False

    def get_public_summary(self) -> dict:
        """面向**用户可见**的摘要（不含文件名 / 行号 / 内部路径）。"""
        _p = self.get_latest_profile()
        if _p is None:
            return {"health_level": "unknown", "overall_score": None,
                    "best_dimension": None, "worst_dimension": None,
                    "headline_issue": ""}
        _scored = []
        for _dim, _label in _DIMENSION_LABELS.items():
            _s = _score_of(getattr(_p, _dim, None))
            if _s is not None:
                _scored.append((_s, _dim, _label))
        _best = _worst = None
        if _scored:
            _b = max(_scored, key=lambda x: x[0])
            _w = min(_scored, key=lambda x: x[0])
            _best = {"name": _b[2], "score": round(float(_b[0]), 2)}
            _worst = {"name": _w[2], "score": round(float(_w[0]), 2)}
        _head = ""
        for _it in (getattr(_p, "top_issues", None) or []):
            if isinstance(_it, dict) and _it.get("description"):
                _head = _sanitize_public_text(_it.get("description"))
                break
        _os = getattr(_p, "overall_score", None)
        return {
            "health_level": self.get_health_level(),
            "overall_score": (round(float(_os), 2)
                              if isinstance(_os, (int, float))
                              and not isinstance(_os, bool) else None),
            "best_dimension": _best,
            "worst_dimension": _worst,
            "headline_issue": _head,
        }

    def generate_report(self, output_path: str | None = None) -> str:
        """生成可读文本报告；给了 output_path 则同时落盘。

        Returns:
            报告全文。
        """
        _p = self.get_profile()
        _lines = [
            "=" * 64,
            "曈曈 PulseNet · 自我认知画像报告",
            "生成时间: %s" % (_p.timestamp or _now_iso()),
            "=" * 64,
            "",
            "【总结】%s" % (_p.summary or "暂无"),
            "",
        ]
        # ★主线第38批 T1（P2-213）：报告开头显示综合评分 / 健康等级 / 最严重问题
        _lines.extend(SelfAwarenessEngine._report_overall_section(_p))
        for _f, _label in (("code_health", "代码健康"),
                           ("runtime_health", "运行时健康"),
                           ("knowledge_health", "知识健康"),
                           ("evolution_health", "进化健康"),
                           ("production_consumption", "产出-消费配对"),
                           ("fake_loops", "虚假闭环检测"),
                           ("extra", "其他")):
            _v = getattr(_p, _f, None) or {}
            if not _v:
                continue
            _lines.append("【%s】(%d 项)" % (_label, len(_v)))
            for _k in sorted(_v.keys(), key=lambda x: str(x))[:50]:
                _vv = _v[_k]
                if isinstance(_vv, (dict, list)):
                    _lines.append(f"  · {_k}: {_brief(_vv)}")
                else:
                    _lines.append(f"  · {_k}: {_vv}")
            _lines.append("")
        # ★主线第20批 T3：动静结合 —— 运行时事件统计 + 器官活跃度分析
        _lines.extend(SelfAwarenessEngine._report_runtime_sections(_p))
        # ★主线第21批 T4：代码结构健康度（跨文件调用图）
        _lines.extend(SelfAwarenessEngine._report_call_graph_section(_p))
        # ★主线第23批 T5：知识质量健康度（第五维，P3-4）+ 五维总览
        _lines.extend(SelfAwarenessEngine._report_knowledge_quality_section(_p))
        _lines.extend(SelfAwarenessEngine._report_five_dimension_overview(_p))
        _lines.extend(SelfAwarenessEngine._report_reasoning_metrics_section(_p))
        _lines.append("—— 报告结束 ——")
        _text = "\n".join(_lines)
        if output_path:
            try:
                _dir = os.path.dirname(os.path.abspath(output_path))
                if _dir and not os.path.isdir(_dir):
                    os.makedirs(_dir, exist_ok=True)
                with open(output_path, "w", encoding="utf-8") as f:
                    f.write(_text)
            except Exception as e:  # 落盘失败不应中断报告生成
                _logger.warning("自我认知报告落盘失败 %s: %s: %s",
                                output_path, type(e).__name__, e)
        # ★主线第50批 T1（P0-1）：报告发布到 ReportBus。
        #   ★这是「生成了没人读」的头号修复点：此前本方法
        #   只返回字符串（默认不落盘），谁也不知道报告已生成。
        #   不影响原有落盘/返回行为；发布失败也不会中断。
        try:
            from nucleus.reporting.publishers import publish_self_cognition as _m50_pub
            _m50_pub(_text, summary=self._m50_report_summary(_p),
                     generator="SelfAwarenessEngine.generate_report")
        except Exception as _m50_e:
            # ★第50批修正：记**异常消息**（原只记类型 → 实际故障难以定位）
            _logger.debug("[M50-T1] 自认知报告发布失败（已忽略）: %s: %s",
                          type(_m50_e).__name__, _m50_e)
        return _text

    def _m50_report_summary(self, profile: Any) -> dict:
        """★第50批 T1：从画像提取**可消费**的摘要（供 ReportBus 信封）。

        ★修正记录（第50批自检发现）：原实现用
        ``json.loads(json.dumps(profile, default=str))``。而 ``profile`` 是
        **dataclass**（``SelfAwarenessProfile``）不可直接 JSON 序列化 →
        ``default=str`` 会把**整个对象**变成 repr 字符串 → ``json.loads``
        得到 ``str`` → ``.get()`` 抛 ``AttributeError`` →
        **报告发布恒失败**（且被 except 吞成 DEBUG 日志）。
        现优先用画像自带 ``to_dict()``，其次 ``dataclasses.asdict``。
        """
        _d: dict = {}
        try:
            _fn = getattr(profile, "to_dict", None)
            if callable(_fn):
                _d = _fn() or {}
            elif isinstance(profile, dict):
                _d = profile
            else:
                import dataclasses as _dc
                _d = _dc.asdict(profile)
        except Exception as _m50_pe:
            _logger.debug("[M50-T1] 画像摘要提取失败（降级为空）: %s: %s",
                          type(_m50_pe).__name__, _m50_pe)
            _d = {}
        if not isinstance(_d, dict):
            _d = {}
        _os_ = _d.get("overall_score")
        return {
            "health_level": _d.get("health_level"),
            "overall_score": _os_ if isinstance(_os_, (int, float)) else None,
            "best_dimension": _d.get("best_dimension"),
            "worst_dimension": _d.get("worst_dimension"),
            "headline_issue": _d.get("headline_issue"),
            "summary": str(_d.get("summary") or "")[:300],
        }

    def save_profile(self, path: str) -> bool:
        """画像持久化为 JSON。"""
        try:
            _dir = os.path.dirname(os.path.abspath(path))
            if _dir and not os.path.isdir(_dir):
                os.makedirs(_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.get_profile().to_dict(), f,
                          ensure_ascii=False, indent=2, default=str)
            return True
        except Exception as e:
            _logger.warning("画像保存失败 %s: %s: %s", path, type(e).__name__, e)
            return False

    def load_profile(self, path: str) -> SelfAwarenessProfile | None:
        """从 JSON 载入画像（不覆盖当前画像）。

        ★主线第19批 T1：本方法由**虚假闭环检测器自我发现**（缺非空/类型校验，
        score 80）。现按四步防御实现，**任何失败路径都返回 None 且绝不抛出**：

            ① 路径为空或文件不存在            → DEBUG + None
            ② JSON 解析失败（损坏/权限/编码） → WARNING + None
            ③ 顶层不是 dict                   → WARNING + None
            ④ 缺字段                          → `from_dict` 用默认值填充（不抛）

        Returns:
            载入的画像；任一失败路径返回 None。
        """
        # ① 文件存在性检查
        try:
            if not path or not os.path.isfile(path):
                _logger.debug("画像文件不存在，跳过载入: %r", path)
                return None
        except Exception as e:  # 存在性检查本身失败也不抛出
            _logger.debug("画像文件存在性检查失败 %r: %s: %s",
                          path, type(e).__name__, e)
            return None
        # ② JSON 解析（损坏/权限/编码 → WARNING，不抛）
        try:
            with open(path, encoding="utf-8") as f:
                _data = json.load(f)
        except Exception as e:  # 含 JSONDecodeError / OSError
            _logger.warning("画像解析失败（返回 None）%s: %s: %s",
                            path, type(e).__name__, e)
            return None
        # ③ 顶层类型校验
        if not isinstance(_data, dict):
            _logger.warning("画像格式异常（顶层非 dict，返回 None）%s: 实际 %s",
                            path, type(_data).__name__)
            return None
        # ④ 构造（缺字段用默认值；异常兜底）
        try:
            return SelfAwarenessProfile.from_dict(_data)
        except Exception as e:
            _logger.warning("画像构造失败（返回 None）%s: %s: %s",
                            path, type(e).__name__, e)
            return None

    #: 趋势对比的指标定义： (展示名, 取值路径, 是否"越小越好")
    #:   · True  —— 指标下降 = 改善
    #:   · None  —— 中性指标（只报变化，不判好坏）
    _COMPARE_METRICS: tuple = (
        ("虚假闭环候选数", ("fake_loops", "summary", "candidates"), True),
        ("虚假闭环严重数", ("fake_loops", "summary", "critical"), True),
        ("数据文件数", ("production_consumption", "summary", "data_files"), None),
        ("疑似无消费数", ("production_consumption", "summary", "no_consumer"), True),
        ("动态路径调用数", ("production_consumption", "summary", "dynamic_calls"), True),
        ("运行时错误数", ("runtime_health", "errors"), True),
        ("运行时严重数", ("runtime_health", "criticals"), True),
        ("代码问题总数", ("code_health", "total_issues"), True),
        ("代码 P0 问题数", ("code_health", "by_severity", "P0"), True),
    )

    @classmethod
    def compare_profiles(cls, baseline: Any, current: Any) -> dict[str, Any]:
        """对比两份画像的关键指标，输出变化量与「改善 / 退化」判定。

        ★主线第19批 T5：为设计文档阶段三的「进化趋势分析」建立能力。
        ★**不修改** SelfAwarenessProfile 数据模型，只读取字段。

        Args:
            baseline: 基线画像（SelfAwarenessProfile 或等价的 dict）。
            current:  当前画像（同上）。

        Returns:
            {
                "metrics": {名称: {baseline, current, delta, delta_rate, verdict}},
                "improved": [...], "degraded": [...], "unchanged": [...],
                "summary": "一句话结论",
            }
            基线或当前缺失（None / 空）时返回 **空 dict** 并打 INFO。
        """
        _b = baseline if isinstance(baseline, SelfAwarenessProfile) else \
            (SelfAwarenessProfile.from_dict(baseline) if baseline else None)
        _c = current if isinstance(current, SelfAwarenessProfile) else \
            (SelfAwarenessProfile.from_dict(current) if current else None)
        if _b is None or _c is None:
            _logger.info("趋势对比跳过：基线或当前画像缺失")
            return {}

        _metrics: dict[str, dict[str, Any]] = {}
        _improved: list[str] = []
        _degraded: list[str] = []
        _unchanged: list[str] = []
        for _label, _path, _lower_better in cls._COMPARE_METRICS:
            _bv = _dig(getattr(_b, _path[0], None), list(_path[1:]), 0)
            _cv = _dig(getattr(_c, _path[0], None), list(_path[1:]), 0)
            try:
                _bn, _cn = int(_bv), int(_cv)
            except (TypeError, ValueError) as _m369_e:
                silent_exc(_m369_e, where="nucleus/self_awareness/SelfAwarenessEngine.py:compare_profiles", level="debug")
                continue
            _delta = _cn - _bn
            _rate = None if _bn == 0 else round(_delta / float(_bn), 4)
            if _delta == 0:
                _verdict = "unchanged"
            elif _lower_better is None:
                _verdict = "neutral"
            elif _lower_better:
                _verdict = "improved" if _delta < 0 else "degraded"
            else:
                _verdict = "improved" if _delta > 0 else "degraded"
            _metrics[_label] = {
                "baseline": _bn, "current": _cn, "delta": _delta,
                "delta_rate": _rate, "verdict": _verdict,
            }
            if _verdict == "improved":
                _improved.append(_label)
            elif _verdict == "degraded":
                _degraded.append(_label)
            elif _verdict == "unchanged":
                _unchanged.append(_label)

        _summary = ("趋势对比：改善 %d 项（%s）；退化 %d 项（%s）；持平 %d 项"
                    % (len(_improved), "、".join(_improved) or "-",
                       len(_degraded), "、".join(_degraded) or "-",
                       len(_unchanged)))
        return {
            "metrics": _metrics,
            "improved": _improved,
            "degraded": _degraded,
            "unchanged": _unchanged,
            "summary": _summary,
        }

    def get_stats(self) -> dict[str, Any]:
        """引擎运行统计（供自省/诊断消费）。"""
        with self._lock:
            return {
                "enabled": _engine_enabled(),
                "timeout_sec": self._timeout_sec if self._timeout_sec is not None
                else _timeout_sec(),
                "analyzers": [n for n, _, _ in self._analyzers],
                "analyzer_count": len(self._analyzers),
                "run_count": self._run_count,
                "skipped_off": self._skipped_off,
                "last_run": {k: dict(v) for k, v in self._last_run.items()},
                "profile_timestamp": self._profile.timestamp,
                "would_cancel": int(self._m49468_shadow.get("would_cancel") or 0),
                "thread_end_delta_ms": float(
                    self._m49468_shadow.get("thread_end_delta_ms") or 0.0),
                "cancelled_writes": int(
                    self._m49468_shadow.get("cancelled_writes") or 0),
                "cancelled_runs": int(
                    self._m49468_shadow.get("cancelled_runs") or 0),
                "live_threads": len(self._live_threads),
                "engine_cancel_enabled": _m49476_cancel_enabled(),
            }

    # ------------------------------------------------------------------
    # 与现有模块整合（阶段一：留接口，后续批次填充）
    # ------------------------------------------------------------------
    def integrate_log_analyzer(self, log_file: str | None = None,
                               project_root: str | None = None) -> dict:
        """接入 `nucleus/evolution/LogAnalyzer.py` → `runtime_health` 维度。

        ★主线第19批 T3：填充阶段一的留空接口（"整合而非替代"）。
        LogAnalyzer 扫描运行日志（默认 `logs/pulse.log`）提取
        Traceback / ERROR / CRITICAL 的动态归因定位清单。

        开关 `ENABLE_LOG_ANALYZER_INTEGRATION`（默认 True）关闭 → 空 dict。
        **任何异常都返回空 dict 并打 WARNING**（整合失败绝不影响引擎）。

        Args（可选，便于测试隔离）:
            log_file: 指定日志文件；None 时用 LogAnalyzer 默认（logs/pulse.log）。
            project_root: 指定项目根；None 时用本文件位置推导的项目根。
        """
        if not _integration_enabled("ENABLE_LOG_ANALYZER_INTEGRATION"):
            _logger.debug("LogAnalyzer 整合开关关闭，跳过")
            return {}
        try:
            from nucleus.evolution.LogAnalyzer import LogAnalyzer
            _analyzer = LogAnalyzer(project_root or _project_root())
            _r = _analyzer.analyze(log_file=log_file)
            _summary = _r.get("summary", {}) or {}
            _issues = list(_r.get("issues", []) or [])
            _by_type: dict[str, int] = {}
            _latest = ""
            for _it in _issues:
                _et = str(_it.get("error_type", "") or "unknown")
                _by_type[_et] = _by_type.get(_et, 0) + 1
                _ls = str(_it.get("last_seen", "") or "")
                _latest = max(_latest, _ls)
            return {
                "total_lines": int(_r.get("total_lines", 0) or 0),
                "tracebacks": int(_summary.get("tracebacks", 0) or 0),
                "errors": int(_summary.get("errors", 0) or 0),
                "criticals": int(_summary.get("criticals", 0) or 0),
                "unique_locations": int(_summary.get("unique_locations", 0) or 0),
                "top_issue": _summary.get("top_issue"),
                "error_type_distribution": _by_type,
                "latest_error_time": _latest,
                "issues_preview": [
                    {
                        "organ": str(_it.get("organ", "") or ""),
                        "error_type": str(_it.get("error_type", "") or ""),
                        "file": os.path.basename(str(_it.get("file_path") or "")),
                        "line": _it.get("line"),
                        "count": _it.get("count"),
                        "message": str(_it.get("message", "") or "")[:120],
                    }
                    for _it in _issues[:10]
                ],
            }
        except Exception as e:  # 整合失败不影响引擎
            _logger.warning("LogAnalyzer 整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    def integrate_code_review(self, file_path: str | None = None,
                              project_root: str | None = None) -> dict:
        """接入 `nucleus/review/CodeReviewEngine.py` → `code_health` 维度。

        ★主线第19批 T4：填充阶段一的留空接口。
        ★两个**必须**的调用参数（否则语义/性能都不对）：
            · `incremental=False` —— 默认 True 只审「最近 1 小时改动」的文件，
              首份基线需要**全量**；
            · `use_pyright=False` —— pyright 全项目极慢，极易撞 30s 超时保护，
              ruff 已能覆盖 F/E 类问题。

        开关 `ENABLE_CODE_REVIEW_INTEGRATION`（默认 True）关闭 → 空 dict。
        与虚假闭环检测器**互补不重复**（前者通用代码质量，后者 save/load 闭环）。

        Args（可选，便于测试隔离）:
            file_path: 只审指定文件；None 表示全项目。
            project_root: 指定项目根；None 时用本文件位置推导的项目根。
        """
        if not _integration_enabled("ENABLE_CODE_REVIEW_INTEGRATION"):
            _logger.debug("CodeReviewEngine 整合开关关闭，跳过")
            return {}
        try:
            from nucleus.review.CodeReviewEngine import CodeReviewEngine
            _engine = CodeReviewEngine(project_root or _project_root())
            _res = _engine.review(file_path=file_path, use_ruff=True,
                                  use_pyright=False, incremental=False)
            _by_rule: dict[str, int] = {}
            _by_file: dict[str, int] = {}
            _by_sev: dict[str, int] = {}
            _filtered = 0
            for _it in list(getattr(_res, "issues", []) or []):
                _fp = str(getattr(_it, "file_path", "") or "")
                # ★过滤备份/临时/缓存目录（否则 .bak_batchN/ 会污染统计）
                if _is_non_source_path(_fp):
                    _filtered += 1
                    continue
                _rule = str(getattr(_it, "rule", "") or "unknown")
                _by_rule[_rule] = _by_rule.get(_rule, 0) + 1
                # ★severity 同样按"过滤后"口径重算（原样透传会与总数不一致）
                _sev = str(getattr(_it, "severity", "") or "unknown")
                _by_sev[_sev] = _by_sev.get(_sev, 0) + 1
                if _fp:
                    _by_file[_fp] = _by_file.get(_fp, 0) + 1
            _top_files = sorted(_by_file.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
            _raw_total = getattr(_res, "total_files", 0)
            return {
                "total_files": (_raw_total if isinstance(_raw_total, int)
                                else len(_by_file)),
                "scanned_source_files": len(_by_file),
                "filtered_non_source_issues": _filtered,
                "total_issues": sum(_by_rule.values()),
                "by_severity": dict(sorted(_by_sev.items())),
                "by_rule": dict(sorted(_by_rule.items(),
                                       key=lambda kv: (-kv[1], kv[0]))[:20]),
                "top_files": [{"file": _k, "issues": _v} for _k, _v in _top_files],
                "tools_used": list(getattr(_res, "tools_used", []) or []),
                "review_time_sec": round(
                    float(getattr(_res, "review_time", 0.0) or 0.0), 2),
                # ★主线第30批 T3：显式标注**统计口径**，避免「同一个数字不同人算出不同值」。
                "scan_scope": "project_root_recursive (含 tests/)",
                "ruleset": "项目 ruff.toml（select/ignore/exclude 见该文件）",
                "reproduce_cmd": "ruff check --output-format json .",
                "ruleset_note": (
                    "口径说明：本数字为「项目根递归扫描（含 tests/）」的 ruff 问题总数。"
                    "若需与「核心模块口径」对比，其范围是 nucleus+organs+functions+tools（不含 tests/）"
                    "——2026-09-12 实测两者分别约 836 / 578 条。"
                    "复现：ruff check --output-format json .（或指定目录）。"),
            }
        except Exception as e:  # 整合失败不影响引擎
            _logger.warning("CodeReviewEngine 整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # ★主线第38批 T2（P2-214）：evolution_health 维度整合
    # ------------------------------------------------------------------
    def integrate_evolution_health(self, executor: Any = None) -> dict:
        """接入 `nucleus/reasoning/SafeEvolutionExecutor.py` → `evolution_health`。

        ★主线第38批 T2（P2-214）：设计 6 维中该维**此前无任何分析器 → 端到端恒空**。

        ★只读红线：仅读取执行器的内存态（``_patch_log`` / 崩溃统计）与**补丁历史
        文件**（``_patch_manager.load_json``）——**绝不**调用 verify/rollback/apply
        等会改动状态的接口（``verify_applied_patches`` 会自动回滚，故不使用）。

        开关 `ENABLE_EVOLUTION_HEALTH_INTEGRATION`（默认 True）关闭 → 空 dict。
        不可用 / 无记录 → ``status="unavailable"`` 且 ``score=None``（不参与综合评分）。

        Args:
            executor: 注入的执行器实例（测试用）；None 时取
                ``get_safe_evolution_executor()`` 单例。
        """
        if not _integration_enabled("ENABLE_EVOLUTION_HEALTH_INTEGRATION"):
            _logger.debug("evolution_health 整合开关关闭，跳过")
            return {}
        try:
            if executor is None:
                from nucleus.reasoning.SafeEvolutionExecutor import get_safe_evolution_executor
                executor = get_safe_evolution_executor()
            if executor is None:
                return {}
            # ★主线第39批 T3（P2-242）：优先走**公共统计接口**；不可用则回退私有访问
            _raw = _evolution_stats_via_public(executor)
            if _raw is None:
                _logger.warning(
                    "SafeEvolutionExecutor 公共接口 get_evolution_stats() 不可用，"
                    "回退到私有属性访问（P2-242 兼容路径）")
                _raw = _evolution_raw_stats(executor)
            _result = _score_evolution_health(_raw)
            # ★第114批 T-114b③b：补丁状态机健康快照（供候选4/5 观测读方消费）。
            #   反映 pending 队列状态分布与棘轮锁死状态，使状态机收口后可被观测。
            try:
                _result["patch_state_machine"] = _m114b_patch_state_snapshot(executor)
            except Exception as _e:
                _logger.debug("补丁状态机快照失败（已忽略）: %s: %s",
                              type(_e).__name__, _e)
            return _result
        except Exception as e:      # 整合失败不影响引擎
            _logger.warning("evolution_health 整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # ★443刀2：PHASE18 第 7 维 —— 性能基线与退化预警
    # ------------------------------------------------------------------
    def integrate_perf_baseline(self, project_root: str | None = None,
                                baseline_path: str | None = None) -> dict:
        """接入 `nucleus/evolution/perf_delta_probe.py` → `perf_baseline` 维度。

        为什么复用 `measure_import_ms`：它是 412 批为 effect_verify 第三维写的
        **沙箱导入计时器**（子进程 importlib + 多次取最小值），已解决"在活体进程里
        reload 模块"的副作用问题；本维度只要"同一模块跨时间的导入耗时"，复用它
        既安全又不用另造一套计时。

        判据是**跨时间自比**（不与别的机器/别的模块比）：
          · 某模块首次观测 ⇒ 只记基线，不给分（``baseline_created``）；
          · 有基线后 ``ratio = now / baseline``；``ratio > M443_PERF_REGRESSION_RATIO``
            ⇒ 记一条 regression；
          · 基线取**历史最小值**（best-known）：变快才更新基线，变慢保持旧基线
            —— 否则"持续变慢"会被自己的新读数洗白，退化永远报不出来。

        安全：全程只读源码文件；基线写盘失败只留痕，不影响维度产出。
        **测试模式（PULSE_TEST_MODE=1）且未显式传 baseline_path 时不写盘**，
        避免单测污染生产基线文件。

        Args:
            project_root: 项目根（测试注入）；None 时取 `_project_root()`。
            baseline_path: 基线文件路径（测试注入）。

        Returns:
            ``{"status", "score", "modules", "regressions", "threshold_ratio", ...}``
            无可比基线 ⇒ ``score=None``（不参与综合评分，不填 0）。
        """
        if not _integration_enabled("ENABLE_M443_PERF_BASELINE_DIM"):
            _logger.debug("perf_baseline 维度开关关闭，跳过")
            return {}
        try:
            _root = os.path.abspath(project_root or _project_root())
            _mods = _m443_perf_modules()
            if not _mods:
                return {"status": "unavailable", "score": None, "no_data": True,
                        "reason": "M443_PERF_MODULES 为空"}
            from nucleus.evolution.perf_delta_probe import measure_import_ms

            _bp = _m443_baseline_path(baseline_path)
            _base = _m443_load_baseline(_bp)
            _line = _m443_perf_ratio()
            _now = time.time()
            _out: dict[str, Any] = {}
            _regs: list[dict] = []
            _measured = 0
            for _rel in _mods:
                _abs = os.path.join(_root, _rel.replace("/", os.sep))
                _m = measure_import_ms(_abs, project_root=_root,
                                       repeats=_m443_perf_repeats(),
                                       timeout_sec=_m443_perf_timeout())
                if not isinstance(_m, dict) or _m.get("state") != "ok":
                    _out[_rel] = {"ms": None,
                                  "reason": (_m or {}).get("reason") or "no_sample"}
                    continue
                _measured += 1
                _ms = float(_m["ms"])
                _rec = _base.get(_rel)
                _old = _rec.get("ms") if isinstance(_rec, dict) else None
                _old = (float(_old) if isinstance(_old, (int, float))
                        and not isinstance(_old, bool) else None)
                if _old is None or _old <= 0:
                    _base[_rel] = {"ms": _ms, "at": _now}
                    _out[_rel] = {"ms": round(_ms, 3), "baseline_ms": None,
                                  "ratio": None, "state": "baseline_created"}
                    continue
                _ratio = _ms / _old
                _state = "regressed" if _ratio > _line else "ok"
                _out[_rel] = {"ms": round(_ms, 3), "baseline_ms": round(_old, 3),
                              "ratio": round(_ratio, 3), "state": _state}
                if _state == "regressed":
                    _regs.append({"module": _rel, "ms": round(_ms, 3),
                                  "baseline_ms": round(_old, 3),
                                  "ratio": round(_ratio, 3)})
                elif _ms < _old:
                    # 只有变快才更新基线：见 docstring 的 best-known 说明
                    _base[_rel] = {"ms": _ms, "at": _now}

            _allow_write = (baseline_path is not None
                            or os.environ.get("PULSE_TEST_MODE") != "1")
            _tok_pb = getattr(self._m49476_tls, "token", None)
            if (_m49476_cancel_enabled() and _tok_pb is not None
                    and getattr(_tok_pb, "aborted", False)):
                self._m49468_shadow["cancelled_writes"] = int(
                    self._m49468_shadow.get("cancelled_writes") or 0) + 1
                _written = False
            else:
                _written = _m443_save_baseline(_bp, _base,
                                               allow_write=bool(_measured) and _allow_write)

            _cmp = [k for k, v in _out.items() if v.get("ratio") is not None]
            if not _cmp:
                return {"status": "baseline_created", "score": None, "no_data": True,
                        "modules": _out, "regressions": [],
                        "measured": _measured, "threshold_ratio": _line,
                        "baseline_path": _bp, "baseline_written": _written,
                        "note": "首次观测：已记基线，本次不评分（下次起可比）"}
            return {"status": "ok", "score": round(max(0.0, 100.0 - 30.0 * len(_regs)), 2),
                    "modules": _out, "regressions": _regs, "compared": len(_cmp),
                    "measured": _measured, "threshold_ratio": _line,
                    "baseline_path": _bp, "baseline_written": _written,
                    "note": ("无退化" if not _regs
                             else f"{len(_regs)} 个模块超过基线 {_line:.2f}×")}
        except Exception as e:      # 整合失败不影响引擎
            _logger.warning("perf_baseline 维度整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # ★443刀2：PHASE18 第 8 维 —— 数据一致性校验
    # ------------------------------------------------------------------
    def integrate_data_consistency(self, sample_limit: int | None = None) -> dict:
        """接入 `nucleus/knowledge/DataQualityGuard.py` → `data_consistency` 维度。

        为什么复用 `DataQualityGuard`：它已经有「经验库污染 + 知识节点污染 +
        重复分组」三套判据（11 批建成），本维度只做**适配器**，不另立判据。

        ★只读红线：全程 ``mark=False``。`scan_all()` / `scan_nodes(mark=True)`
        会把 `quality_flag` **写回节点/文件** ⇒ 那属于治理动作，不是观测，
        本维度**绝不**调用（否则一个分析器就能改知识库）。

        判据：``score = 100 × (1 - 坏项 / 总项)``，坏项 = 污染 + 可疑；
        重复分组额外扣分（每组 2 分，最多扣 20），因为重复不一定是污染但一定
        是不一致。总量为 0 ⇒ ``status="unavailable"``、``score=None``（不填 0）。

        Args:
            sample_limit: 知识节点抽样上限（测试注入）；None 取
                `M443_DATA_SAMPLE_LIMIT`（默认 200）。

        Returns:
            ``{"status", "score", "experience", "nodes", "duplicates", ...}``
        """
        if not _integration_enabled("ENABLE_M443_DATA_CONSISTENCY_DIM"):
            _logger.debug("data_consistency 维度开关关闭，跳过")
            return {}
        try:
            from nucleus.knowledge.DataQualityGuard import get_data_quality_guard
            _g = get_data_quality_guard()

            # ① 经验库（只读扫描：mark=False）
            _rows: list[dict] = []
            _tot = _pol = _sus = 0
            for _r in (_g.scan_experience_files(mark=False) or []):
                if not isinstance(_r, dict) or not _r.get("exists"):
                    continue
                _tot += int(_r.get("total") or 0)
                _pol += int(_r.get("polluted") or 0)
                _sus += int(_r.get("suspect") or 0)
                _rows.append({"path": _r.get("path"), "total": _r.get("total"),
                              "polluted": _r.get("polluted"),
                              "suspect": _r.get("suspect"),
                              "pollution_rate": _r.get("pollution_rate")})

            # ② 知识节点抽样（KAL 未注入 node_pool 时返回空 ⇒ 如实报 0，不伪造）
            _nodes_n = _pol_n = _sus_n = 0
            _dup_groups = 0
            _node_err = ""
            try:
                from nucleus.knowledge_access_layer import get_kal
                _lim = int(sample_limit if sample_limit is not None
                           else _m443_data_sample_limit())
                _nodes = get_kal().query_nodes(limit=max(1, _lim)) or []
                if _nodes:
                    _ns = _g.scan_nodes(_nodes, mark=False)   # ★只读
                    if isinstance(_ns, dict):
                        _nodes_n = int(_ns.get("total") or 0)
                        _pol_n = int(_ns.get("polluted") or 0)
                        _sus_n = int(_ns.get("suspect") or 0)
                    _dup_groups = len(_g.find_duplicates(_nodes) or [])
            except Exception as _e:
                _node_err = f"{type(_e).__name__}: {_e}"
                _logger.debug("data_consistency 节点抽样失败（不影响经验库部分）: %s",
                              _node_err)

            _den = _tot + _nodes_n
            if _den <= 0:
                return {"status": "unavailable", "score": None, "no_data": True,
                        "experience": _rows, "nodes_sampled": 0,
                        "reason": "经验库与知识节点均无可校验样本",
                        "node_error": _node_err}
            _bad = _pol + _sus + _pol_n + _sus_n
            _base = 100.0 * (1.0 - float(_bad) / float(_den))
            _score = max(0.0, _base - min(20.0, 2.0 * _dup_groups))
            return {"status": "ok", "score": round(_score, 2),
                    "experience": _rows,
                    "experience_total": _tot,
                    "experience_polluted": _pol,
                    "experience_suspect": _sus,
                    "nodes_sampled": _nodes_n,
                    "nodes_polluted": _pol_n,
                    "nodes_suspect": _sus_n,
                    "duplicate_groups": _dup_groups,
                    "sampled_total": _den,
                    "bad_total": _bad,
                    "node_error": _node_err,
                    "note": "只读扫描（mark=False），不写任何 quality_flag"}
        except Exception as e:      # 整合失败不影响引擎
            _logger.warning("data_consistency 维度整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # ★主线第20批 T1（PHASE18 阶段二）：EventTap 运行时事件统计整合
    # ------------------------------------------------------------------
    def integrate_event_tap(self, tap: Any = None) -> dict:
        """接入 `nucleus/events/EventTap.py` → `runtime_events` 维度。

        把第17批建成的**旁路事件统计**并入画像，使评估从「纯静态代码分析」
        升级为「动静结合」。

        ★红线（任务书 §三.T1）：
            · **只读** —— 绝不调用 `reset_stats()`，绝不修改 EventTap 任何状态；
            · `get_stats()` 内部为加锁深拷贝、耗时极短，直接调用即可，
              **不得**为它另开线程/加锁（避免阻塞事件总线）。

        开关 `ENABLE_EVENT_TAP_INTEGRATION`（默认 True）关闭 → `{"disabled": True}`。
        EventTap 不可用/导入失败/取数异常 → 空 dict + WARNING（绝不影响引擎）。

        Args:
            tap: 注入的 EventTap 实例（测试用）；None 时取 `get_event_tap()` 单例。
        """
        if not _integration_enabled("ENABLE_EVENT_TAP_INTEGRATION"):
            _logger.debug("EventTap 整合开关关闭，跳过")
            return {"disabled": True}
        try:
            if tap is None:
                from nucleus.events.EventTap import get_event_tap
                tap = get_event_tap()
            if tap is None:
                _logger.warning("EventTap 整合失败：未取到实例（未启动或导入失败）")
                return {}
            _st = tap.get_stats()
            if not isinstance(_st, dict):
                _logger.warning("EventTap 整合失败：get_stats() 返回非字典 %s",
                                type(_st).__name__)
                return {}
            _by_name = dict(_st.get("by_name") or {})
            _by_source = dict(_st.get("by_source") or {})
            _interval = dict(_st.get("interval") or {})
            return {
                "total_events": int(_st.get("total", 0) or 0),
                "distinct_event_names": int(_st.get("distinct_names", 0) or 0),
                "active_sources": len(_by_source),
                "top_event_names": [
                    {"name": _k, "count": int(_v)}
                    for _k, _v in sorted(_by_name.items(),
                                         key=lambda kv: (-kv[1], kv[0]))[:10]
                ],
                "top_sources": [
                    {"source": _k, "count": int(_v)}
                    for _k, _v in sorted(_by_source.items(),
                                         key=lambda kv: (-kv[1], kv[0]))[:10]
                ],
                # 原始字典（供 analyze_organ_activity 与报告使用）
                "by_name": _by_name,
                "by_source": _by_source,
                "by_priority": dict(_st.get("by_priority") or {}),
                "interval": {
                    "min": _interval.get("min"),
                    "max": float(_interval.get("max", 0.0) or 0.0),
                    "avg": float(_interval.get("avg", 0.0) or 0.0),
                    "samples": int(_interval.get("samples", 0) or 0),
                },
                "tap_enabled": bool(_st.get("enabled", False)),
                "tap_started": bool(_st.get("started", False)),
                # 提示：EventTap 统计是进程级累积，非时间窗口
                "note": "统计自框架启动以来累积",
            }
        except Exception as e:  # 整合失败不影响引擎
            _logger.warning("EventTap 整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # ★主线第20批 T2：器官活跃度排名与异常识别
    # ------------------------------------------------------------------
    def analyze_organ_activity(self, event_stats: Any = None,
                               silent_threshold: float = 0.01,
                               overactive_threshold: float = 0.20) -> dict:
        """基于事件来源分布，计算器官活跃度排名与异常（沉默/过热/集中度）。

        Args:
            event_stats: 事件统计。**优先读 `by_source`**（EventTap 原始口径）；
                若只给了 `top_sources`（T1 的转换输出）也兼容（仅覆盖已列出的
                Top 项，百分比会以可见项为分母，故生产链路应传原始 stats）。
            silent_threshold: 低于该占比视为「沉默器官」（默认 1%）。
            overactive_threshold: 高于该占比视为「过热器官」（默认 20%）。

        Returns:
            dict；无数据时 `{"no_data": True}`。
        """
        _src: dict[str, int] = {}
        if isinstance(event_stats, dict):
            _raw = event_stats.get("by_source")
            if isinstance(_raw, dict):
                _src = {str(k): int(v) for k, v in _raw.items()}
            else:
                for _row in (event_stats.get("top_sources") or []):
                    if isinstance(_row, dict) and _row.get("source") is not None:
                        _src[str(_row["source"])] = int(_row.get("count", 0) or 0)
        if not _src:
            _logger.debug("器官活跃度分析：无 by_source 数据，跳过")
            return {"no_data": True}
        _total = sum(_src.values())
        if _total <= 0:
            _logger.debug("器官活跃度分析：事件总数为 0，跳过")
            return {"no_data": True}
        _ranked = sorted(_src.items(), key=lambda kv: (-kv[1], kv[0]))
        _ranking = [
            {"organ": _k, "count": _v,
             "percentage": round(_v * 100.0 / _total, 2)}
            for _k, _v in _ranked
        ]
        _silent = [{"organ": _k, "count": _v}
                   for _k, _v in _ranked if _v / _total < silent_threshold]
        _over = [{"organ": _k, "count": _v,
                  "percentage": round(_v * 100.0 / _total, 2)}
                 for _k, _v in _ranked if _v / _total > overactive_threshold]
        _concentration = round(_ranked[0][1] / _total, 4)
        return {
            "ranking": _ranking,
            "silent_organs": _silent,
            "overactive_organs": _over,
            "total_organs": len(_src),
            "total_events": _total,
            "concentration_ratio": _concentration,
            "silent_threshold": silent_threshold,
            "overactive_threshold": overactive_threshold,
            "note": "统计自框架启动以来累积",
        }

    # ------------------------------------------------------------------
    # ★主线第21批 T3：跨文件调用图整合（P3-3）
    # ------------------------------------------------------------------
    def integrate_call_graph(self, project_root: str | None = None,
                             scan_dirs: list | None = None,
                             abort: Any = None) -> dict:
        """接入 `CallGraphAnalyzer` → `call_graph_health` 维度（代码结构健康度）。

        纯静态 AST 分析（不执行任何代码），产出孤立/热点/循环/深度/耦合五维
        指标与 0-100 综合评分。

        开关 `ENABLE_CALL_GRAPH_ANALYSIS`（默认 True）关闭 → 空 dict。
        **任何异常都返回空 dict 并打 WARNING**（整合失败绝不影响引擎）。

        Args:
            project_root: 指定项目根（测试隔离用）；None 时自动推导。
            scan_dirs: 指定扫描范围；None 时读 config.CALL_GRAPH_SCAN_DIRS。
        """
        if not _integration_enabled("ENABLE_CALL_GRAPH_ANALYSIS"):
            _logger.debug("调用图分析开关关闭，跳过")
            return {}
        _cancel_on = _m49476_cancel_enabled()
        # ★493.481 WP2：单飞判据解耦（新开关可单独开单飞）；abort 仍只受旧开关控制
        _single_on = _cancel_on or _m49481_flag("M49480_CALL_GRAPH_SINGLE_FLIGHT")
        _ttl_sec = 0.0
        try:
            _ttl_sec = float(_m49481_cfg("M49480_CALL_GRAPH_RESULT_TTL_SEC", 0) or 0)
        except (TypeError, ValueError) as _e_ttl0:  # noqa: BLE001
            silent_exc(_e_ttl0,
                       where="SelfAwarenessEngine.integrate_call_graph.ttl_cfg",
                       level="debug")
            _ttl_sec = 0.0
        if _ttl_sec < 0:
            _ttl_sec = 0.0
        _observe_split = _m49481_flag("M49480_DUMP_HEALTH_SPLIT_OBSERVE")
        self._m49481_last_split = None
        _tok = abort if abort is not None else getattr(
            self._m49476_tls, "token", None)
        if _cancel_on and _tok is not None and getattr(_tok, "aborted", False):
            return {"status": "cancelled"}
        # ★493.481 WP2b：仅 TTL>0 时窗口内复用上一份已完成 graph_health（不新增文件）
        _ttl_key = ""
        if _ttl_sec > 0:
            try:
                _ttl_root = (os.path.abspath(str(project_root))
                             if project_root else _project_root())
                _ttl_scan = (",".join(sorted(str(x) for x in scan_dirs))
                             if scan_dirs else "")
                _ttl_key = "%s|%s" % (_ttl_root, _ttl_scan)
                _tm = getattr(self, "_m49481_ttl_cache", None)
                if not isinstance(_tm, dict):
                    _tm = {}
                    self._m49481_ttl_cache = _tm
                _ent = _tm.get(_ttl_key)
                if isinstance(_ent, dict):
                    _ts = float(_ent.get("ts") or 0.0)
                    _age = time.time() - _ts
                    if (0 <= _age <= _ttl_sec
                            and isinstance(_ent.get("health"), dict)):
                        _hit = copy.deepcopy(_ent["health"])
                        _sp = _ent.get("split")
                        if isinstance(_sp, dict):
                            self._m49481_last_split = dict(_sp)
                        _logger.debug(
                            "[493.481][WP2b] call_graph 窗口内复用 age=%.2fs", _age)
                        return _hit
                    _tm.pop(_ttl_key, None)
            except Exception as _e_ttl:  # noqa: BLE001
                silent_exc(_e_ttl,
                           where="SelfAwarenessEngine.integrate_call_graph.ttl_lookup",
                           level="debug")
        _m49476_locked = False
        if _single_on:
            if not _M49468_INTEGRATE_LOCK.acquire(blocking=False):
                _logger.info("[493.476][A198-WP5] integrate_call_graph 单飞占用中 ⇒ busy")
                return {"status": "busy"}
            _m49476_locked = True
        try:
            from nucleus.self_awareness.CallGraphAnalyzer import CallGraphAnalyzer
            _cg = CallGraphAnalyzer(project_root=project_root, scan_dirs=scan_dirs)
            _cg._m49476_abort = _tok if _cancel_on else None
            # ★405刀1：走分片+缓存路径（默认开）。判据见 CallGraphAnalyzer.analyze_sharded：
            #   输出与 analyze() **完全同构等值**，热缓存实测 20.7s → 11.6s（-44%）。
            #   关闭开关即退回原来的单次全量 analyze()，零行为差异。
            _graph = None
            if _cache_enabled():
                try:
                    import config as _cfg405
                    _graph = _cg.analyze_sharded(
                        shard_size=int(getattr(_cfg405, "ANALYZER_SHARD_SIZE", 120)),
                        parallel=int(getattr(_cfg405, "ANALYZER_SHARD_PARALLEL", 2)),
                        cache=get_analyzer_cache(),
                        abort=_tok if _cancel_on else None)
                except Exception as _se:
                    # 分片路径的任何异常都退回全量路径 —— 分析结果不能因为
                    # 优化路径出错而丢掉（两者输出等值，退回是免费的）。
                    _logger.warning("[405刀1] 分片建图失败，退回全量 analyze(): %s: %s",
                                    type(_se).__name__, _se)
                    _graph = None
            if _cancel_on and _tok is not None and getattr(_tok, "aborted", False):
                return {"status": "cancelled"}
            if _graph is None:
                _graph = _cg.analyze(abort=_tok if _cancel_on else None)
            if _cancel_on and _tok is not None and getattr(_tok, "aborted", False):
                return {"status": "cancelled"}
            # ★493.481 WP4②：health 阶段计时（仅观测；不写进 graph_*.json/health 返回）
            _t_health = time.perf_counter()
            _health = _cg.analyze_health(_graph)
            _health_ms = round((time.perf_counter() - _t_health) * 1000.0, 2)
            # ★第304批 刀1：图**本体**落盘。此前 integrate 只回传 health + stats 摘要，
            #   nodes/edges 用完即弃 ⇒ 下游（dead_code 判据、派单牵连查询）无图可查。
            #   落盘失败只留痕，绝不影响健康度维度产出。
            # ★493.102 刀1（M1-0）：dump_ms 序列化落盘在调用方计时并回写 stats。
            #   仅当 stats 已含分片分段字段（analyze_sharded 路径）才回写，analyze() 短路路径保持原样。
            _t_dump = time.perf_counter()
            if not (_cancel_on and _tok is not None and getattr(_tok, "aborted", False)):
                try:
                    _health["graph_dump"] = _cg.dump_graph_snapshot(_graph)
                except Exception as _de:
                    _logger.debug("调用图落盘异常已忽略: %s: %s", type(_de).__name__, _de)
            else:
                _health["graph_dump"] = ""
            _dump_ms = round((time.perf_counter() - _t_dump) * 1000.0, 2)
            _gstats = _graph.get("stats") or {}
            if isinstance(_gstats, dict) and "pass1_ms" in _gstats:
                _gstats["dump_ms"] = _dump_ms
            _health["graph_stats"] = dict(_gstats)
            # ★493.481 WP4②：分段耗时存引擎实例，由 run_all_analyses 写进 analyzer_runs
            if _observe_split:
                self._m49481_last_split = {"dump_ms": float(_dump_ms),
                                           "health_ms": float(_health_ms)}
            # ★493.481 WP2b：成功结果才进窗口缓存（busy/失败/取消已提前返回）
            if _ttl_sec > 0 and _ttl_key:
                try:
                    _tm = getattr(self, "_m49481_ttl_cache", None)
                    if not isinstance(_tm, dict):
                        _tm = {}
                        self._m49481_ttl_cache = _tm
                    _tm[_ttl_key] = {
                        "ts": time.time(),
                        "health": copy.deepcopy(_health),
                        "split": (dict(self._m49481_last_split)
                                  if isinstance(self._m49481_last_split, dict)
                                  else None),
                    }
                except Exception as _e_ts:  # noqa: BLE001
                    silent_exc(
                        _e_ts,
                        where="SelfAwarenessEngine.integrate_call_graph.ttl_store",
                        level="debug")
            return _health
        except Exception as e:  # 整合失败不影响引擎
            _logger.warning("调用图分析整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}
        finally:
            if _m49476_locked:
                try:
                    _M49468_INTEGRATE_LOCK.release()
                except RuntimeError as _e_rel:
                    silent_exc(_e_rel, where="SelfAwarenessEngine.integrate_call_graph.release",
                               level="debug")

    def integrate_global_awareness(self, organs: Any = None,
                                   info_field: Any = None) -> dict:
        """★第307批 刀2：分层脉冲**一级深化**的刷新器（全局认知快照）。

        本体不是「再算一套数」，而是把三个器官**已经有的**对外 getter 聚合成
        一份带 ``as_of`` / ``source`` 的快照，写进 InfoField 的唯一缓存：
          - 内在世界当前主题：``get_active_learning_goal()``
          - 潜意识活跃线索：``get_active_exploration_clues(limit=3)``
          - 叙事自我当下叙事弧：``get_narrative_clues(limit=2)``

        ★层次纪律（烛微 307 批指出的倒挂风险）：**刷新器负责跨器官取数，
        `InfoField.get_global_awareness()` 只读缓存**——调用方（任何器官、
        报告、对话）永远不会经由这个入口触发别的器官干活。

        Args:
            organs: 器官表（中文名/属性名/类名任一键均可）；None 时用
                模块级注册表（``set_awareness_organs``）。
            info_field: 目标 InfoField；None 时取 ``get_info_field()`` 单例。

        三种「取不到」都如实落 ``gaps``，不猜测、不填默认值：
        未注入器官 ⇒ ``status="no_organs"``；某源缺失 ⇒ ``gaps=["subconscious:missing"]``。
        """
        try:
            if organs is None:
                organs = _AWARENESS_ORGANS
            if not organs:
                _logger.debug("全局认知刷新跳过：未注入器官表（set_awareness_organs）")
                return {"status": "no_organs"}
            if info_field is None:
                from nucleus.field.InfoField import get_info_field
                info_field = get_info_field()
            if info_field is None or not hasattr(info_field, "set_global_awareness"):
                return {"status": "no_info_field"}
            _gaps: list = []
            _inner = _pick_organ(organs, "内在世界", "inner_world", "PulseInnerWorld")
            _sub = _pick_organ(organs, "潜意识", "subconscious", "PulseSubconscious")
            _narr = _pick_organ(organs, "叙事自我", "narrative", "PulseNarrativeSelf")
            _goal = _call_getter(_inner, "get_active_learning_goal", _gaps,
                                 "inner_world")
            _clues = _call_getter(_sub, "get_active_exploration_clues", _gaps,
                                  "subconscious", kwargs={"limit": 3}) or []
            _narrative = _call_getter(_narr, "get_narrative_clues", _gaps,
                                      "narrative", kwargs={"limit": 2}) or []
            _payload = {
                "as_of": time.time(),
                "source": "self_awareness.integrate_global_awareness",
                "learning_goal": _goal if isinstance(_goal, dict) else None,
                "exploration_clues": [x for x in _clues if isinstance(x, dict)],
                "narrative_clues": [str(x) for x in _narrative],
                "gaps": _gaps,
            }
            _ok = bool(info_field.set_global_awareness(
                _payload, source=_payload["source"]))
            _payload["written"] = _ok
            _payload["status"] = "ok" if _ok else "write_failed"
            return _payload
        except Exception as e:  # 刷新失败绝不影响引擎
            _logger.warning("全局认知刷新失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    def integrate_knowledge_quality(self, nodes: list | None = None,
                                    project_root: str | None = None) -> dict:
        """接入 `KnowledgeQualityAnalyzer` → `knowledge_health` 维度（知识质量，P3-4）。

        全库知识质量体检：一致性（矛盾/冲突）+ 覆盖率（盲区/孤岛）+ 老化（过时/休眠）
        + 知识深度（L2/L3 占比）+ 知识广度（领域数）→ 0-100 综合评分与改进建议。

        数据源：`data/knowledge/parquet/evol_level=L*` 分区优先（实测 10496 节点约 3.7s），
        回退 L1 快照；**绝不整体加载 406MB 主快照**。

        开关 `ENABLE_KNOWLEDGE_QUALITY_ANALYSIS`（默认 True）关闭 → 空 dict。
        **任何异常都返回空 dict 并打 WARNING**（整合失败绝不影响引擎）。

        Args:
            nodes: 指定节点集（测试隔离用）；None 时由分析器自动加载。
            project_root: 指定项目根（测试隔离用）；None 时自动推导。
        """
        if not _integration_enabled("ENABLE_KNOWLEDGE_QUALITY_ANALYSIS"):
            _logger.debug("知识质量分析开关关闭，跳过")
            return {}
        try:
            from nucleus.self_awareness.KnowledgeQualityAnalyzer import (
                KnowledgeQualityAnalyzer,
            )
            _kq = KnowledgeQualityAnalyzer(project_root=project_root)
            # ★405刀1：知识质量的"分片"落在**数据源级**而非文件级 —— 它的输入
            #   不是 .py 而是 3 个 parquet 分区 + 1 份 L1 快照（实测 load 3.9s +
            #   report 5.1s ≈ 9s）。数据源一个字节没变就没必要重算这 9 秒，
            #   这与任务书「未变更文件直接复用缓存」同义，只是"文件"指数据源。
            #   ★注入 nodes 的调用（测试路径）不走缓存：那批输入的签名无法表达。
            _cache405 = get_analyzer_cache() if _cache_enabled() else None
            _sig405 = (tree_sig([_kq.parquet_dir, _kq.l1_snapshot])
                       if (_cache405 is not None and nodes is None) else None)
            if _sig405 is not None:
                _hit405 = _cache405.get("knowledge_quality:report", _sig405)
                if isinstance(_hit405, dict) and _hit405:
                    _logger.debug("[405刀1] 知识质量命中数据源缓存，跳过 9s 重算")
                    return dict(_hit405)
            _rep405 = _kq.generate_report(nodes)
            if _sig405 is not None and isinstance(_rep405, dict) and _rep405:
                _cache405.put("knowledge_quality:report", _sig405, _rep405)
            return _rep405
        except Exception as e:  # 整合失败不影响引擎
            _logger.warning("知识质量分析整合失败（返回空 dict）: %s: %s",
                            type(e).__name__, e)
            return {}

    # ------------------------------------------------------------------
    # 报告专用段落（运行时事件 / 器官活跃度 / 代码结构 / 知识质量）
    # ------------------------------------------------------------------
    @staticmethod
    def _report_runtime_sections(profile: Any) -> list:
        """生成「运行时事件统计」「器官活跃度分析」两段文本。"""
        _rt = getattr(profile, "runtime_events", None) or {}
        _oa = getattr(profile, "organ_activity", None) or {}
        _out: list = ["【运行时事件统计】"]
        # --- 运行时事件 ---
        if not _rt or _rt.get("disabled"):
            _out.append("  · 运行时数据不可用（EventTap未启用或统计为空）")
        elif not _rt.get("total_events"):
            _out.append("  · 运行时数据不可用（EventTap 统计为空）")
        else:
            _out.append("  · 总事件数: {}（种类 {} / 活跃来源 {}）".format(_rt.get("total_events"),
                           _rt.get("distinct_event_names"),
                           _rt.get("active_sources")))
            _tops = (_rt.get("top_event_names") or [])[:5]
            if _tops:
                _out.append("  · Top5 事件名: {}".format(", ".join("{}={}".format(x.get("name"), x.get("count"))
                                        for x in _tops)))
            _topsrc = (_rt.get("top_sources") or [])[:5]
            _tot = int(_rt.get("total_events", 0) or 0)
            if _topsrc:
                _out.append("  · Top5 来源器官: {}".format(", ".join(
                                "{}={} ({}%)".format(x.get("source"), x.get("count"),
                                                  round(int(x.get("count", 0)) * 100.0
                                                        / _tot, 1) if _tot else 0)
                                for x in _topsrc)))
            _iv = _rt.get("interval") or {}
            _out.append("  · 到达间隔: min={} / max={}s / avg={}s（样本 {}）".format(_iv.get("min"), _iv.get("max"), _iv.get("avg"),
                           _iv.get("samples")))
            if _rt.get("by_priority"):
                _out.append("  · 优先级分布: {}".format(_rt.get("by_priority")))
            _out.append("  · 说明: %s" % (_rt.get("note") or "累积统计"))
        _out.append("")
        # --- 器官活跃度 ---
        _out.append("【器官活跃度分析】")
        if not _oa or _oa.get("no_data"):
            _out.append("  · 运行时数据不可用（EventTap未启用或统计为空）")
        else:
            _out.append("  · 参与器官: {} 个（事件合计 {}）".format(_oa.get("total_organs"), _oa.get("total_events")))
            _sil = _oa.get("silent_organs") or []
            _out.append("  · 沉默器官（<{}%）: {}".format(round(float(_oa.get("silent_threshold", 0.01)) * 100, 1),
                           ", ".join("{}={}".format(x.get("organ"), x.get("count"))
                                     for x in _sil[:10]) if _sil else "无"))
            _ovr = _oa.get("overactive_organs") or []
            _out.append("  · 过热器官（>{}%）: {}".format(round(float(_oa.get("overactive_threshold", 0.2)) * 100, 1),
                           ", ".join("{}={} ({}%)".format(x.get("organ"), x.get("count"),
                                        x.get("percentage"))
                                     for x in _ovr[:10]) if _ovr else "无"))
            _c = float(_oa.get("concentration_ratio", 0.0) or 0.0)
            _verdict = "正常" if _c < 0.5 else ("偏高" if _c < 0.8 else "过高")
            _out.append(f"  · 集中度（Top1 占比）: {_c:.4f}（{_verdict}）")
        _out.append("")
        return _out

    @staticmethod
    def _report_call_graph_section(profile: Any) -> list:
        """生成「代码结构健康度」段落文本（PHASE18 阶段二 T4）。"""
        _cg = getattr(profile, "call_graph_health", None) or {}
        _out: list = ["【代码结构健康度】"]
        if not _cg or _cg.get("no_data"):
            _out.append("  · 调用图数据不可用（分析未执行或项目为空）")
            _out.append("")
            return _out
        _out.append("  · 综合评分: {} / 100（{}）".format(_cg.get("score"), _cg.get("grade")))
        _iso = _cg.get("isolated") or {}
        _out.append("  · 孤立函数: {} 个（占比 {:.2f}%，内部孤立 {} 个）——{}".format(_iso.get("count", 0),
                       float(_iso.get("ratio", 0.0) or 0.0) * 100,
                       _iso.get("internal_count", "-"), _iso.get("level", "-")))
        _top_iso = (_iso.get("top20") or [])[:5]
        for _x in _top_iso:
            _out.append("      - {}  ({}:{})".format(_x.get("name"), _x.get("file"), _x.get("line")))
        _hot = _cg.get("hot") or {}
        _top_hot = (_hot.get("top20") or [])[:5]
        if _top_hot:
            _out.append("  · 热点函数 Top5: {}".format(", ".join("{}={}".format(x.get("name"), x.get("calls"))
                                    for x in _top_hot)))
        _out.append("  · 超级函数（>100 次）: {} 个".format(len(_hot.get("super_functions") or [])))
        _cyc = _cg.get("cyclic") or {}
        _chains = _cyc.get("chains") or []
        if _chains:
            _shortest = min(_chains, key=lambda c: c.get("length", 99))
            _out.append("  · 循环调用: {} 组（{}）；最短链（{}）: {}".format(_cyc.get("count", 0), _cyc.get("level", "-"),
                           _shortest.get("kind"),
                           " -> ".join(str(x).split(":")[-1]
                                       for x in (_shortest.get("nodes") or [])[:6])))
        else:
            _out.append("  · 循环调用: 0 组（正常）")
        _dep = _cg.get("depth") or {}
        _out.append("  · 调用深度: 最深 {} 层 / 平均 {}".format(_dep.get("deepest"), _dep.get("average")))
        _cpl = _cg.get("coupling") or {}
        _out.append("  · 跨文件调用占比: %.2f%%"
                    % (float(_cpl.get("cross_file_ratio", 0.0) or 0.0) * 100))
        _recs = (_cg.get("recommendations") or [])[:3]
        for _i, _r in enumerate(_recs, 1):
            _out.append("  · 建议%d: %s" % (_i, _r))
        _out.append("")
        return _out

    @staticmethod
    def _report_knowledge_quality_section(profile: Any) -> list:
        """生成「知识质量健康度」段落文本（主线第23批 T5 / 债务 P3-4）。"""
        _kq = getattr(profile, "knowledge_health", None) or {}
        _out: list = ["【知识质量健康度】"]
        if not _kq or _kq.get("no_data") or "score" not in _kq:
            _out.append("  · 知识质量数据不可用（分析未执行或开关关闭）")
            _out.append("")
            return _out
        _dim = _kq.get("dimensions") or {}
        _out.append("  · 综合评分: {} / 100（{}）".format(_kq.get("score"), _kq.get("level")))
        _out.append("  · 五维分解: 一致性 {}｜覆盖率 {}｜老化 {}｜知识深度 {}｜知识广度 {}".format(_dim.get("consistency"), _dim.get("coverage"),
                       _dim.get("aging"), _dim.get("depth"), _dim.get("breadth")))
        _st = _kq.get("stats") or {}
        _conf = _st.get("conflicts") or {}
        _out.append("  · 冲突 {} 处（高危 {} / 待人工确认 {}）｜盲区领域 {} 个"
                    "｜孤岛节点 {} 个｜老化节点 {} 个".format(_conf.get("total", 0),
                       (_conf.get("severity") or {}).get("high", 0),
                       _conf.get("needs_review", 0),
                       _st.get("blind_spots", 0), _st.get("islands", 0),
                       _st.get("aged", 0)))
        _ld = _st.get("level_dist") or {}
        if _ld:
            _out.append("  · 知识层级分布: {}".format(", ".join(f"{k}={v}" for k, v in sorted(_ld.items()))))
        _tops = (_kq.get("top_issues") or [])[:5]
        for _x in _tops:
            _out.append("      - [{}/{}] {}".format(_x.get("kind"), _x.get("severity"), _x.get("detail")))
        _recs = (_kq.get("suggestions") or [])[:4]
        for _i, _r in enumerate(_recs, 1):
            _out.append("  · 建议%d: %s" % (_i, _r))
        _out.append("")
        return _out

    @staticmethod
    def _report_overall_section(profile: Any) -> list:
        """★主线第38批 T1（P2-213）：报告开头的「综合评分 / 健康等级 / 最严重问题」。"""
        _sc = getattr(profile, "overall_score", None)
        _lv = str(getattr(profile, "health_level", "unknown") or "unknown")
        _lv_zh = {"healthy": "健康", "moderate": "中等", "concerning": "堪忧",
                  "critical": "危急", "unknown": "未知"}.get(_lv, _lv)
        _out: list = ["【综合评分】{} / 100 （{}）".format((f"{_sc:.2f}") if isinstance(_sc, (int, float)) else "不可用",
                         _lv_zh)]
        if not isinstance(_sc, (int, float)):
            _out.append("  · 说明：可用维度不足 2 个，无法给出综合评分")
        _ti = getattr(profile, "top_issues", None) or []
        if _ti:
            _out.append("【最严重问题】(Top %d)" % len(_ti))
            for _i, _x in enumerate(_ti, 1):
                if not isinstance(_x, dict):
                    continue
                _out.append("  %d. [%s/%s] %s"
                            % (_i,
                               _x.get("dimension_label", _x.get("dimension", "?")),
                               _x.get("severity", "?"),
                               _x.get("description", "")))
                if _x.get("suggestion"):
                    _out.append("     建议: {}".format(_x["suggestion"]))
        else:
            _out.append("【最严重问题】无")
        _out.append("")
        return _out

    @staticmethod
    def _report_reasoning_metrics_section(profile: Any) -> list:
        """★第164批 刀A2：推理能力指标段——本地拦截率 / 补救率 / 补救沉淀率三联动
         + 分场景 LLM 依赖度北极星。

        数据源自 nucleus.LLMDependencyMetrics.get_dependency_snapshot()；
        get_dependency_snapshot 自身失败返回 {}，本方法以 .get() 兜底，无 try/except。
        """
        from nucleus.LLMDependencyMetrics import get_dependency_snapshot
        _snap = get_dependency_snapshot() or {}
        _d = _snap.get("derived", {}) or {}
        _c = _snap.get("counters", {}) or {}
        _rem = _c.get("remediation", {}) or {}
        _out: list = ["【推理能力指标 · 三联动与分场景北极星】"]
        _out.append("  · 本地拦截率(local_intercept_rate): {:.4f}".format(float(_d.get("local_intercept_rate", 0) or 0)))
        _out.append("  · 补救率(remediation_rate, 复用 verification_learning_hub 唯一口径): {:.4f}".format(float(_d.get("remediation_rate", 0) or 0)))
        _out.append("  · 补救沉淀率(remediation_distill_rate): {:.4f}".format(float(_d.get("remediation_distill_rate", 0) or 0)))
        _out.append("  · 补救三态原始计数(attempt/success/distilled): {} / {} / {}".format(int(_rem.get("attempt", 0) or 0), int(_rem.get("success", 0) or 0),
                       int(_rem.get("distilled", 0) or 0)))
        _scenes = _d.get("scene_llm_dependency_ratio", {}) or {}
        if _scenes:
            _out.append("  · 分场景 LLM 依赖度北极星(scene_llm_dependency_ratio):")
            for _s, _r in _scenes.items():
                _out.append(f"      - {_s}: {float(_r or 0):.4f}")
        else:
            _out.append("  · 分场景 LLM 依赖度北极星: 暂无样本")
        _out.append("")
        return _out

    @staticmethod
    def _report_five_dimension_overview(profile: Any) -> list:
        """生成「五维健康度总览」段落（主线第23批 T5）。

        五维：代码静态 / 数据文件 / 运行时动态 / 代码结构 / 知识质量。
        各维度评分缺失时显示「不可用」，综合分取**可用维度**的均值（不虚构缺失项）。
        """
        _rows = (
            ("① 代码静态健康度", _score_of(getattr(profile, "code_health", None))),
            ("② 数据文件健康度",
             _score_of(getattr(profile, "production_consumption", None))),
            ("③ 运行时动态健康度", _score_of(getattr(profile, "runtime_health", None))),
            ("④ 代码结构健康度", _score_of(getattr(profile, "call_graph_health", None))),
            ("⑤ 知识质量健康度", _score_of(getattr(profile, "knowledge_health", None))),
        )
        _out: list = ["【五维健康度总览】"]
        _vals = []
        for _name, _v in _rows:
            if isinstance(_v, (int, float)):
                _vals.append(float(_v))
                _out.append(f"  · {_name}: {float(_v):.2f} / 100")
            else:
                _out.append(f"  · {_name}: 不可用（该维度未执行或无数据）")
        if _vals:
            _out.append(f"  · 五维综合（可用维度均值）: {sum(_vals) / len(_vals):.2f} / 100（{_grade(sum(_vals) / len(_vals))}）")
        _out.append("")
        return _out


#: ★主线第38批 T1（P2-213）：维度名 → 报告/问题列表中的显示名
_DIMENSION_LABELS = {
    "code_health": "代码静态",
    "runtime_health": "运行时动态",
    "knowledge_health": "知识质量",
    "evolution_health": "进化健康",
    "production_consumption": "数据文件",
    "fake_loops": "虚假闭环",
    "runtime_events": "运行时事件",
    "organ_activity": "器官活跃度",
    "call_graph_health": "代码结构",
}

#: ★主线第40批 T4（P2-261）：用户可见摘要中的**内部信息**模式（文件名/行号/路径）
#   —— ``get_public_summary()`` 必须过滤，只给用户可读的健康摘要。
_INTERNAL_REF_RE = None


def _sanitize_public_text(text: Any) -> str:
    """把含内部实现细节（文件名 / 行号 / 路径）的文本替换为中性描述。

    例：``"xxx.py:123 存在 3 处问题"`` → ``"<内部文件> 存在 3 处问题"``。
    """
    global _INTERNAL_REF_RE
    try:
        import re
        if _INTERNAL_REF_RE is None:
            _INTERNAL_REF_RE = re.compile(
                r"[A-Za-z0-9_\-./\\]*[A-Za-z0-9_\-]\.(?:py|json|jsonl|md|txt"
                r"|log|yaml|yml|csv|tsv|parquet|db|sqlite|pkl|pickle|npz|npy)"
                r"(?::\d+)?")
        _s = text if isinstance(text, str) else str(text or "")
        return _INTERNAL_REF_RE.sub("<内部文件>", _s)
    except Exception as e:  # 清洗失败不得影响摘要生成
        _logger.debug("公开摘要文本清洗失败: %s: %s", type(e).__name__, e)
        return str(text or "")

#: ★主线第39批 T4（P2-241）：统一的 **5 级** severity（高 → 低）
#: critical（致命：系统不可用/数据丢失）> high（严重：核心功能受损/安全风险）
#: > medium（中等：功能受限/性能问题）> low（轻微：体验问题/小缺陷）> info（信息）
_SEV_LEVELS = ("critical", "high", "medium", "low", "info")

#: ★T4：各维度**原始口径** → 统一 5 级的映射表
#: 依据任务书 §T4.2：knowledge_health ``error``→``critical``；fake_loops ``severe``→``critical``；
#: evolution_health 保持 ``high``/``medium``/``low``/``info``；其余同义归并。
_SEV_MAP = {
    # critical
    "critical": "critical", "fatal": "critical", "severe": "critical",
    "error": "critical", "blocker": "critical", "p0": "critical",
    # high
    "high": "high", "major": "high", "p1": "high",
    # medium
    "medium": "medium", "moderate": "medium", "warning": "medium",
    "warn": "medium", "p2": "medium",
    # low
    "low": "low", "minor": "low", "trivial": "low", "p3": "low",
    # info
    "info": "info", "information": "info", "debug": "info", "notice": "info",
}


def _normalize_severity(severity: Any) -> str:
    """★主线第39批 T4（P2-241）：把各维度 severity 口径归一化为统一 5 级字符串。

    无法识别的取值一律归为 ``"info"``（**最保守**：不夸大严重度）。
    """
    _s = str(severity or "").strip().lower()
    if not _s:
        return "info"
    return _SEV_MAP.get(_s, "info")


def _severity_rank(severity: Any) -> int:
    """统一 5 级的排序权重：``0=critical`` / 1=high / 2=medium / 3=low / 4=info。

    ★主线第38批 T1 引入（原为 3 档 high/medium/low）；**主线第39批 T4（P2-241）**
    细化为任务书要求的 **5 级**（新增 ``critical`` 与独立 ``info``），
    并新增 ``original_severity`` 字段保留各维度原始口径（不丢信息）。
    """
    _lv = _normalize_severity(severity)
    try:
        return _SEV_LEVELS.index(_lv)
    except ValueError as _e178:      # pragma: no cover - _SEV_LEVELS 恒含全部取值
        silent_exc(_e178, where="nucleus/self_awareness/SelfAwarenessEngine.py::_severity_rank.2601", level="debug")
        return len(_SEV_LEVELS) - 1


def _health_level(score: Any) -> str:
    """★主线第38批 T1（P2-213）：综合评分 → 健康等级（任务书 §T1.3）。
    ★199刀2：层②分级带单一真源——委托 health_bands.level_v1（零行为，保留 v1 词面与阈值）。"""
    return level_v1(score)


def _overall_enabled() -> bool:
    """T1 综合评分开关（默认 True）。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_SELF_AWARENESS_OVERALL_SCORE", True))
    except Exception as e:
        _logger.debug("读取综合评分开关失败，按开启处理: %s: %s", type(e).__name__, e)
        return True


def _dimension_weights() -> dict:
    """T1 维度权重表（默认空 dict = 等权）。"""
    try:
        import config
        _v = getattr(config, "SELF_AWARENESS_DIMENSION_WEIGHTS", None)
        return dict(_v) if isinstance(_v, dict) else {}
    except Exception as e:
        _logger.debug("读取维度权重失败，按等权处理: %s: %s", type(e).__name__, e)
        return {}


def _top_issues_limit() -> int:
    """T1 top_issues 条数上限（默认 5）。"""
    try:
        import config
        return max(1, int(getattr(config, "SELF_AWARENESS_TOP_ISSUES_LIMIT", 5) or 5))
    except Exception as e:
        silent_exc(e, where="nucleus.self_awareness.SelfAwarenessEngine::_top_issues_limit L1596", level="debug")
        return 5


def _dimension_issues(field: str, data: Any) -> list[dict]:
    """从单个维度结果中抽取 issues，统一为
    ``{dimension, dimension_label, severity, description, suggestion}``。

    ★主线第38批 T1（P2-213）：各维度 issues 形态不一（knowledge_health 用
    ``top_issues``、fake_loops 用 ``critical``、code_health 用 ``by_severity`` 汇总、
    evolution_health 用 ``issues``），此处做**适配层**而非要求上游统一改造。
    """
    if not isinstance(data, dict) or not data:
        return []
    _label = _DIMENSION_LABELS.get(field, field)
    _out: list[dict] = []

    def _add(_sev: Any, _desc: Any, _sug: str = "") -> None:
        _d = str(_desc or "").strip()
        if not _d:
            return
        _orig = str(_sev or "unknown").strip().lower() or "unknown"
        _out.append({
            "dimension": field, "dimension_label": _label,
            # ★T4（P2-241）：severity = 统一 5 级；original_severity = 该维度原始口径
            "severity": _normalize_severity(_orig),
            "original_severity": _orig,
            "description": _d[:300], "suggestion": str(_sug or "")[:300],
        })

    for _it in (data.get("issues") or []):          # ① 标准 issues 列表
        if isinstance(_it, dict):
            _add(_it.get("severity"),
                 _it.get("description") or _it.get("detail"),
                 _it.get("suggestion"))
    for _it in (data.get("top_issues") or []):      # ② knowledge_health
        if isinstance(_it, dict):
            _add(_it.get("severity"), _it.get("detail") or _it.get("kind"),
                 _it.get("suggestion"))
    for _it in (data.get("critical") or []):        # ③ fake_loops
        if isinstance(_it, dict):
            _sc = _it.get("score")
            _sev = "high" if (isinstance(_sc, (int, float)) and _sc <= 30) else "medium"
            _add(_sev, "{}.{} 闭环健康度 {} 分".format(_it.get("module", "?"), _it.get("class", "?"), _sc),
                 "检查 save/load 闭环实现（空操作/路径不一致/异常静默）")
    _bysev = data.get("by_severity")                # ④ code_health（汇总口径）
    if isinstance(_bysev, dict):
        for _k, _v in _bysev.items():
            # ★T4：5 级下「warning 及以上」= rank ≤ 2（critical/high/medium）
            if _severity_rank(_k) <= 2 and isinstance(_v, (int, float)) and _v > 0:
                _add(_k, f"代码质量问题 {int(_v)} 条（ruff {_k}）[汇总型]")
    _sum = data.get("summary")                      # ⑤ production_consumption
    if isinstance(_sum, dict):
        _wp = _sum.get("no_consumer_with_producer")
        if isinstance(_wp, (int, float)) and _wp > 0:
            _add("medium", "写了没人读（源码有产出方、无消费方）%d 个" % int(_wp),
                 "确认是否废弃 → 删除 / 归档 / 补消费方")
        _npd = _sum.get("no_producer")
        if isinstance(_npd, (int, float)) and _npd > 0:
            _add("low", "疑似无产出（读了没人写）%d 个" % int(_npd),
                 "确认来源（外部输入 / 遗留读取）")
    return _out


def _collect_top_issues(profile: Any, limit: int = 5) -> list[dict]:
    """★主线第38批 T1（P2-213）：跨维度收集 issues，按归一化 severity 排序取前 N。"""
    _all: list[dict] = []
    for _f in _PROFILE_DICT_FIELDS:
        _all.extend(_dimension_issues(_f, getattr(profile, _f, None)))
    _all.sort(key=lambda x: (_severity_rank(x.get("severity")),
                             str(x.get("dimension", "")),
                             str(x.get("description", ""))))
    return _all[:max(1, int(limit or 5))]


def compute_overall_score(profile: Any) -> dict:
    # ★197刀2：口径统一层①——本函数已降级为「维度级诊断」（仅保留逐维明细供诊断回填）；
    #   v2 evaluate_v2 为综合分唯一主标准，不再作为对外主综合分（兼容：from_dict float 解析路径不动）。
    """★主线第38批 T1（P2-213）：各**可用**维度评分的加权平均。

    可用维度 = `_score_of()` 取到数值 **且** 未显式标 ``status == "unavailable"``
    或 ``no_data is True``。可用维度 < 2 个 → ``overall_score`` 为 None（任务书 §T1.1）。

    Returns:
        ``{"overall_score": float|None, "available_dimensions": [...],
           "weighted": bool, "reason": str}``
    """
    _weights = _dimension_weights()
    _pairs: list[tuple[str, float]] = []
    for _f in _PROFILE_DICT_FIELDS:
        _d = getattr(profile, _f, None)
        if not isinstance(_d, dict) or not _d:
            continue
        if str(_d.get("status", "") or "").strip().lower() == "unavailable":
            continue
        if _d.get("no_data") is True:
            continue
        _sc = _score_of(_d)
        if _sc is None:
            continue
        _pairs.append((_f, float(_sc)))
    if len(_pairs) < 2:
        return {"overall_score": None,
                "available_dimensions": [p[0] for p in _pairs],
                "weighted": False, "reason": "可用维度不足 2 个"}
    _tw = 0.0
    _acc = 0.0
    _custom = 0
    for _f, _sc in _pairs:
        _w = _weights.get(_f)
        if isinstance(_w, (int, float)) and not isinstance(_w, bool) and _w > 0:
            _custom += 1
        else:
            _w = 1.0
        _tw += _w
        _acc += _sc * _w
    return {"overall_score": (round(_acc / _tw, 2) if _tw > 0 else None),
            "available_dimensions": [p[0] for p in _pairs],
            "weighted": _custom > 0, "reason": ""}


def _apply_overall(profile: Any) -> None:
    """★主线第38批 T1（P2-213）：把综合评分/等级/最严重问题写回画像。"""
    _r = compute_overall_score(profile)
    profile.overall_score = _r["overall_score"]
    profile.health_level = _health_level(_r["overall_score"])
    profile.top_issues = _collect_top_issues(profile, _top_issues_limit())


def _evolution_raw_stats(executor: Any) -> dict:
    """★主线第38批 T2（P2-214）：**只读**采集 SafeEvolutionExecutor 的执行统计。

    ★只读红线：仅调用 ``get_stats`` / ``get_crash_stats`` /
    ``get_strategy_learning_stats``（纯读取）与 ``_patch_manager.load_json``
    （读补丁历史文件）——**绝不**调用 ``verify_applied_patches``（会自动回滚）
    或任何 apply/rollback 接口。所有子读取独立 try，失败的项保留默认值。

    ★主线第41批 T4（P2-268）：补丁历史统计**只有一套实现**
    （``stats_from_patch_history``）；本函数是"执行器无 ``get_evolution_stats()``
    公共接口"时的**回退入口**，不再包含第二套算法。
    # _m38_t2_helpers
    """
    _raw = {"total_patches_generated": 0, "history_total": 0, "applied": 0,
            "verified": 0, "failed": 0, "rolled_back": 0, "pending_verify": 0,
            "avg_effectiveness": 0.0, "crash_total": 0, "strategies": 0}
    try:
        _gs = executor.get_stats()
        if isinstance(_gs, dict):
            _raw["total_patches_generated"] = int(
                _gs.get("total_patches_generated", 0) or 0)
    except Exception as e:
        _logger.debug("读取 evolution get_stats 失败: %s: %s", type(e).__name__, e)
    try:
        _cs = executor.get_crash_stats()
        if isinstance(_cs, dict):
            _raw["crash_total"] = int(_cs.get("total", 0) or 0)
    except Exception as e:
        _logger.debug("读取 evolution get_crash_stats 失败: %s: %s",
                      type(e).__name__, e)
    try:
        _pm = getattr(executor, "_patch_manager", None)
        _hist = _pm.load_json(_pm.get_history_file(), []) if _pm is not None else []
        if isinstance(_hist, list):
            # ★主线第41批 T4（P2-268）：**删除灰度回退分支** —— 统一口径成为唯一路径
            #   （与 SafeEvolutionExecutor.get_evolution_stats() 共用单一真相源
            #   nucleus.evolution.evolution_stats.stats_from_patch_history）。
            #   删除理由：第40批已用真实语料验证两路径结果完全一致；
            #   保留双份实现反而有再次漂移的风险（P2-247 的教训）。
            # _m41_t4
            from nucleus.evolution.evolution_stats import stats_from_patch_history
            _st = stats_from_patch_history(_hist)
            _raw["history_total"] = _st["total"]
            _raw["applied"] = _st["applied"]
            _raw["verified"] = _st["successful"]
            _raw["failed"] = _st["failed"]
            _raw["rolled_back"] = _st["rolled_back"]
            _raw["pending_verify"] = _st["pending_verify"]
            _raw["avg_effectiveness"] = _st["avg_effectiveness"]
    except Exception as e:
        _logger.debug("读取补丁历史失败: %s: %s", type(e).__name__, e)
    try:
        _sl = executor.get_strategy_learning_stats()
        if isinstance(_sl, dict):
            _raw["strategies"] = len(_sl.get("strategies", {}) or {})
    except Exception as e:
        _logger.debug("读取策略学习统计失败: %s: %s", type(e).__name__, e)
    return _raw


def _evolution_stats_via_public(executor: Any) -> dict | None:
    """★主线第39批 T3（P2-242）：经**公共接口**取进化统计并转为内部 raw 结构。

    ★只读：仅调用 ``get_evolution_stats()``（其本身保证无副作用）。

    Returns:
        内部 raw dict；公共接口不存在 / 返回非 dict / 抛异常时返回 **None**
        （调用方据此回退到私有访问路径，保持向后兼容）。
    """
    _fn = getattr(executor, "get_evolution_stats", None)
    if not callable(_fn):
        return None
    try:
        _pub = _fn()
    except Exception as e:
        _logger.warning("调用 get_evolution_stats() 失败: %s: %s",
                        type(e).__name__, e)
        return None
    if not isinstance(_pub, dict):
        _logger.warning("get_evolution_stats() 返回非 dict（%s），视为不可用",
                        type(_pub).__name__)
        return None
    try:
        return {
            "total_patches_generated": int(_pub.get("total_generated", 0) or 0),
            "history_total": int(_pub.get("total_patches", 0) or 0),
            "applied": int(_pub.get("applied_patches", 0) or 0),
            "verified": int(_pub.get("successful_patches", 0) or 0),
            "rolled_back": int(_pub.get("rolled_back_patches", 0) or 0),
            "pending_verify": int(_pub.get("pending_verify_patches", 0) or 0),
            "avg_effectiveness": float(_pub.get("avg_effectiveness", 0.0) or 0.0),
            "crash_total": int(_pub.get("crash_count", 0) or 0),
            "strategies": int(_pub.get("strategies", 0) or 0),
            # 透传公共接口原值，便于报告与诊断
            "public_stats": dict(_pub),
        }
    except Exception as e:
        _logger.warning("公共统计结构转换失败: %s: %s", type(e).__name__, e)
        return None


def _score_evolution_health(raw: Any) -> dict:
    """★主线第38批 T2（P2-214）：由原始统计算 evolution_health 分数与 issues。

    评分（任务书 §T2.3，权重可配置 `EVOLUTION_HEALTH_WEIGHTS`）：
        成功率 40% + 回滚率 30% + 执行稳定性 30%

    issues（任务书 §T2.4）：
        · 成功率 < `EVOLUTION_HEALTH_SUCCESS_MIN`(80%) → high
        · 回滚率 > `EVOLUTION_HEALTH_ROLLBACK_MAX`(20%)  → high
        · 无执行记录                                     → info
        另补：子进程崩溃 → medium/low（稳定性维度的可诊断信号）
    """
    _H = {"success": 0.4, "rollback": 0.3, "stability": 0.3}
    _smin, _rmax = 80.0, 20.0
    try:
        import config
        _w = getattr(config, "EVOLUTION_HEALTH_WEIGHTS", None)
        if isinstance(_w, dict) and _w:
            _H = _w
        _smin = float(getattr(config, "EVOLUTION_HEALTH_SUCCESS_MIN", 80.0))
        _rmax = float(getattr(config, "EVOLUTION_HEALTH_ROLLBACK_MAX", 20.0))
    except Exception as e:
        _logger.debug("读取进化健康权重失败，用默认: %s: %s", type(e).__name__, e)
    _raw = raw if isinstance(raw, dict) else {}
    _applied = int(_raw.get("applied", 0) or 0)
    _verified = int(_raw.get("verified", 0) or 0)
    _rolled = int(_raw.get("rolled_back", 0) or 0)
    _crash = int(_raw.get("crash_total", 0) or 0)
    _issues: list = []

    if _applied <= 0:
        _issues.append({"severity": "info", "type": "no_record",
                        "description": "暂无进化执行记录",
                        "suggestion": "等待自主进化循环产出补丁后自动统计"})
        return {"status": "unavailable", "score": None, "issues": _issues,
                "stats": dict(_raw), "note": "无已应用补丁记录"}

    _denom = max(1, _applied)
    _success_rate = round(100.0 * _verified / _denom, 2)
    _rollback_rate = round(100.0 * _rolled / _denom, 2)
    _crash_rate = 100.0 * _crash / _denom
    _stability = max(0.0, 100.0 - min(100.0, _crash_rate * 10.0))

    def _w_of(k: str) -> float:
        _v = _H.get(k, 0.0)
        return float(_v) if isinstance(_v, (int, float))             and not isinstance(_v, bool) else 0.0

    _tw = _w_of("success") + _w_of("rollback") + _w_of("stability")
    if _tw <= 0:
        _tw = 1.0
    _score = (_success_rate * _w_of("success")
              + (100.0 - _rollback_rate) * _w_of("rollback")
              + _stability * _w_of("stability")) / _tw
    _score = round(max(0.0, min(100.0, _score)), 2)

    if _success_rate < _smin:
        _issues.append({"severity": "high", "type": "low_success_rate",
                        "description": f"进化补丁成功率 {_success_rate:.1f}%（< {_smin:.0f}%）",
                        "suggestion": "检查失败补丁的根因/回滚原因，收紧自动应用阈值"})
    if _rollback_rate > _rmax:
        _issues.append({"severity": "high", "type": "high_rollback_rate",
                        "description": f"进化补丁回滚率 {_rollback_rate:.1f}%（> {_rmax:.0f}%）",
                        "suggestion": "提高补丁验证门槛；复核被回滚补丁的类型分布"})
    if _crash > 0:
        _issues.append({"severity": ("medium" if _crash_rate >= 10.0 else "low"),
                        "type": "evolution_crash",
                        "description": "进化子进程崩溃 %d 次" % _crash,
                        "suggestion": "查看 get_crash_stats 的原因分布，修复高频崩溃点"})
    if not _issues:
        _issues.append({"severity": "info", "type": "healthy",
                        "description": f"进化执行健康（成功率 {_success_rate:.1f}% / 回滚率 {_rollback_rate:.1f}%）"})

    return {
        "status": "ok", "score": _score, "issues": _issues,
        "success_rate": _success_rate, "rollback_rate": _rollback_rate,
        "stability": round(_stability, 2),
        "avg_effectiveness": _raw.get("avg_effectiveness", 0.0),
        "stats": dict(_raw),
        "dimensions": {"success": _success_rate,
                       "rollback": round(100.0 - _rollback_rate, 2),
                       "stability": round(_stability, 2)},
    }



def _m114b_patch_state_snapshot(executor: Any) -> dict:
    """★第114批 T-114b③b：补丁状态机健康快照（只读）。

    供 evolution_health 观测读方（候选4/5）消费，反映 pending 队列状态分布与
    棘轮锁死状态。字段契约（读方据此取数）：
        pending                  —— pending 队列总条数
        by_status                —— {status: count}
        needs_reverify           —— 延迟复验态条数（T-114b① 新态）
        needs_reverify_overdue   —— 已到点(>=reverify_after)待重采基线条数
        runtime_failed           —— 运行验证失败条数
        needs_repair             —— 仍待修复条数
        ratchet_locked           —— 棘轮是否处于冷却锁死（自动应用被阻断）
    """
    _snap = {"pending": 0, "by_status": {}, "needs_reverify": 0,
             "needs_reverify_overdue": 0, "runtime_failed": 0,
             "needs_repair": 0, "ratchet_locked": False}
    _pm = getattr(executor, "_patch_manager", None)
    if _pm is None:
        return _snap
    try:
        _pending = _pm.load_json(_pm.get_pending_file(), [])
    except Exception as e:
        silent_exc(e, where="nucleus.self_awareness.SelfAwarenessEngine::_m114b_patch_state_snapshot L1936", level="debug")
        _pending = []
    if not isinstance(_pending, list):
        _pending = []
    _now = time.time()
    _snap["pending"] = len(_pending)
    for _p in _pending:
        if not isinstance(_p, dict):
            continue
        _st = str(_p.get("status") or "unknown")
        _snap["by_status"][_st] = _snap["by_status"].get(_st, 0) + 1
        if _st == "needs_reverify":
            _snap["needs_reverify"] += 1
            _ra = _p.get("reverify_after") or 0
            if _ra and _now >= _ra:
                _snap["needs_reverify_overdue"] += 1
        elif _st == "runtime_failed":
            _snap["runtime_failed"] += 1
        if _p.get("needs_repair"):
            _snap["needs_repair"] += 1
    # 棘轮锁死状态
    try:
        _counter = _pm._load_restart_counter()
        if _counter > _pm._max_restart_count:
            _blocked_at = _pm._load_restart_blocked_at()
            _cd = _pm._m113e_restart_cooldown_hours() * 3600.0
            _elapsed = (_now - _blocked_at) if _blocked_at > 0 else float("inf")
            _snap["ratchet_locked"] = not (_blocked_at > 0 and _elapsed >= _cd)
    except Exception as e:
        silent_exc(e, where="nucleus.self_awareness.SelfAwarenessEngine::_m114b_patch_state_snapshot L1964", level="debug")
    return _snap


def _score_of(data: Any) -> float | None:
    """从维度 dict 中提取 0-100 评分（兼容 score / total_score / health_score）。"""
    if not isinstance(data, dict):
        return None
    for _k in ("score", "total_score", "health_score"):
        _v = data.get(_k)
        if isinstance(_v, (int, float)):
            return float(_v)
    return None


def _grade(score: float) -> str:
    """等级划分（与 KnowledgeQualityAnalyzer 保持一致口径）。"""
    if score >= 85:
        return "优秀"
    if score >= 70:
        return "良好"
    if score >= 50:
        return "一般"
    if score >= 30:
        return "较差"
    return "危险"


def _brief(value: Any, limit: int = 3) -> str:
    """把 dict/list 摘要成一行短文本，避免报告过长。"""
    try:
        if isinstance(value, dict):
            _keys = list(value.keys())[:limit]
            _more = "" if len(value) <= limit else ", …"
            return "{{{}{}}}".format(", ".join(str(k) for k in _keys), _more)
        if isinstance(value, list):
            _more = "" if len(value) <= limit else ", …"
            return "[{}{}]".format(", ".join(str(x) for x in value[:limit]), _more)
        return str(value)
    except Exception as e:
        _logger.debug("报告摘要失败: %s: %s", type(e).__name__, e)
        return "?"


# ======================================================================
# 单例
# ======================================================================
_engine: SelfAwarenessEngine | None = None
_engine_lock = threading.Lock()


def get_self_awareness_engine() -> SelfAwarenessEngine:
    """返回全局自我认知引擎单例。"""
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is None:
            _engine = SelfAwarenessEngine()
    return _engine


def reset_self_awareness_engine() -> None:
    """销毁单例（测试隔离用）。"""
    global _engine
    with _engine_lock:
        _engine = None
# _m50_t1_sa_done
