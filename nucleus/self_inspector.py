# -*- coding: utf-8 -*-
"""
self_inspector.py —— 自省检查器

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月11日

职责: 框架自我结构检查与代码质量审计
机制: 大型模块（3620行），包含1个类、10个核心方法，采用分层架构实现
定位: 自省治理层
"""

import ast
import io
import json
import os
import re
import sys
import threading
import textwrap
import time
from datetime import datetime
from functools import lru_cache
from typing import Any

from config import EXTERNAL_CALL_TIMEOUTS, TIMEOUT_CONFIG
from nucleus._silent_except import silent_exc  # 主线第78批 T2：静默异常可见化
from nucleus.truth_foundation import m49482_flag
from nucleus.proc_gen import proc_gen_str as _m335_pg
from nucleus.const import (
    GOD_FILE_EXEMPT,
    SCAN_EXCLUDE_DIR_BASENAMES,
    SCAN_EXCLUDE_PREFIX,
    SELF_INSPECTOR_B1_SILENT_RISE_PCT,
    SELF_INSPECTOR_B1_THROTTLE_SEC,
    SELF_INSPECTOR_B1_WEEKLY_LOC_DELTA,
    SELF_INSPECTOR_B2_L1_FLOOR,
    SELF_INSPECTOR_B2_STALE_SEC,
    SELF_INSPECTOR_B3_BASELINE_REL,
    SELF_INSPECTOR_B3_CEILING_PCT,
    SELF_INSPECTOR_B6_BASELINE_REL,
    SELF_INSPECTOR_B6_GATE_MIN,
    SELF_INSPECTOR_B6_OBS_MIN,
    SELF_INSPECTOR_BOOT_SILENCE_SEC,
    SELF_INSPECTOR_C1_BASELINE_REL,
    SELF_INSPECTOR_D1_BASELINE_REL,
    SELF_INSPECTOR_HISTORY_PATH,
    LogLevel,
)
from nucleus.logging.SilentLogMixin import SilentLogMixin  # ★P0-1: 幽灵_log兜底


# ★2026-09-04修复：使用框架logging，替代print，确保日志写入后台文件
def _get_logger():
    try:
        from nucleus.logger import get_module_logger
        return get_module_logger("self_inspector")
    except Exception as _e170:
        silent_exc(_e170, where="nucleus/self_inspector.py::_get_logger.58", level="debug")
        import logging
        return logging.getLogger("self_inspector")

# ===== ★323批刀3（P-14）：ceiling 判据的热改豁免 =====
#: 文件在窗口内被改过 ⇒ 视为"施工中"，不参与 loc/branch ceiling 判定
_M323_HOT_EDIT_WINDOW_SEC = 1800.0
_M323_HOT_SKIP = {"total": 0, "by_file": {}}


def _is_hot_edit(path: str) -> bool:
    """判断文件是否处于"施工热改"窗口内（默认 30 分钟）。"""
    try:
        return (time.time() - os.path.getmtime(path)) <= _M323_HOT_EDIT_WINDOW_SEC
    except OSError as _e:
        silent_exc(_e, "self_inspector.py:_is_hot_edit", level="debug")
        return False


_module_logger = _get_logger()

#: ★356刀4①：契约三件套的**单例入口名**——命中这些不算「跨模块耦合」。
#:   依据《脉冲发布契约_355》：① 器官内 self._emit ② EventBus.publish/publish_async
#:   ③ InsightBoard.get_insight_board().post。直连③是**规定用法**，不是缺陷。
_M356_CONTRACT_SINGLETONS = frozenset({
    "get_insight_board",   # 契约③：洞察板（给人看的结论落点）
    "get_event_bus",       # 契约②：跨器官事件广播
    "get_pulse_bus",       # 历史误名：本就该报，但让它走「不存在模块」那条判据
})

#: ★374刀5（D1 · 票 `T-370-检测器器官直调误报-1`）：跨模块单例直调的**来源分档**。
#:
#: 「器官不得跨模块直调」的真意是**不得绕过脉冲总线直调另一个器官**；
#: 而 `get_runtime_tempo()` / `get_kal()` / `get_experience_pool()` 这类是
#: **基础设施工厂**（定义在 `nucleus/`），本来就是给器官用的正门，报出来纯噪声
#: （实测 33 条命中，来源 100% 是 `nucleus/*`，`organs/*` 一条没有）。
#: 判据从「命中即违规」改为按 `get_xxx` 的**来源模块**分档：
#:   · `organs.*` ⇒ 真·跨器官直调 ⇒ 报
#:   · 其他已知包 ⇒ 基础设施工厂   ⇒ 不报
#:   · 解析不出   ⇒ **保守上报**（赦免必须可达；不解就赦免等于开黑洞，铁律159）
_M374_ORGAN_PKG = "organs"


@lru_cache(maxsize=256)
def _m374_import_map(file_path: str) -> dict[str, str]:
    """扫一次文件，返回 `get_xxx` → **来源模块全名**（只认 `from M import get_x`）。

    相对导入按文件所在包解析（`from .foo import get_bar` 在 `organs/brain/x.py`
    里解析成 `organs.brain.foo`）——不解析相对导入的话，器官内部互调会被当成
    「来源不明」甚至「基础设施」而**漏报真风险**。

    文件不可读 / 语法错 ⇒ 返回空表，调用方按「未解析」保守上报。
    结果按路径缓存；同一文件在一次扫描里只解析一次。
    """
    _out: dict[str, str] = {}
    try:
        with open(file_path, encoding="utf-8", errors="replace") as _f:
            _tree = ast.parse(_f.read(), filename="<self_inspector>")
    except Exception as _e:
        silent_exc(_e, where="self_inspector::_m374_import_map", level="debug")
        return _out
    # 包名必须按**仓库相对路径**算。扫描器给的是 "organs/body/X.py" 这种相对路径，
    # 但单测/外部调用可能给绝对路径，且**跨盘** relpath 会直接抛 ValueError；
    # 混着拼点号会得到一坨绝对路径碎片（实测把 organs 内互调解析成非器官⇒漏报）。
    # 解析不出 ⇒ 置空 ⇒ 相对导入按「未解析」保守上报（不是赦免）。
    _rel = "" if os.path.isabs(file_path) else file_path
    if not _rel:
        try:
            _rel = os.path.relpath(os.path.abspath(file_path))
        except Exception as _e2:
            silent_exc(_e2, where="self_inspector::_m374_import_map relpath",
                       level="debug")
            _rel = ""
    if _rel.startswith(".."):
        _rel = ""
    _pkg = os.path.dirname(_rel).replace(os.sep, ".").replace("/", ".")
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.ImportFrom):
            continue
        if _n.level:
            if not _pkg:
                # 相对导入 + 包名不可解析 ⇒ **不猜**：猜成裸模块名会把器官互调
                # 当成外部包而赦免（漏报真风险）。留给调用方按「未解析」上报。
                continue
            _parts = _pkg.split(".")
            _drop = _n.level - 1
            if _drop > 0:
                _parts = _parts[:-_drop] if _drop <= len(_parts) else []
            _mod = ".".join(_parts)
            if _n.module:
                _mod = f"{_mod}.{_n.module}" if _mod else _n.module
        else:
            _mod = _n.module or ""
        if not _mod:
            continue
        for _a in _n.names:
            if _a.name.startswith("get_"):
                _out[_a.name] = _mod
    return _out


def _m374_is_organ_origin(origin: str | None) -> bool:
    """来源模块是不是**器官包**（`organs.*`）。"""
    return bool(origin) and origin.split(".", 1)[0] == _M374_ORGAN_PKG


#: ★374刀6（D2 · 票 `T-370-嵌套函数重复计数-1`）：嵌套函数的行号集合。
#:
#: `_parse_methods` 的 `^\s*(?:async\s+)?def` 会连**嵌套函数**一起收成"方法"，
#: 而外层方法的方法体又包含整段嵌套定义 ⇒ 同一物理行被扫两遍、报两条
#: （合成样本实测：2 个物理行报 3 条；票面 Cortex「2 行变 4 条」同型）。
#: 外层 body 已经覆盖嵌套函数，再单独扫一遍是**纯重复**。


@lru_cache(maxsize=256)
def _m374_nested_func_lines(file_path: str) -> frozenset[int]:
    """返回该文件里**嵌套在另一个函数内部**的函数定义行号（类方法不算嵌套）。"""
    _out: set[int] = set()
    try:
        with open(file_path, encoding="utf-8", errors="replace") as _f:
            _tree = ast.parse(_f.read(), filename="<self_inspector>")
    except Exception as _e:
        silent_exc(_e, where="self_inspector::_m374_nested_func_lines",
                   level="debug")
        return frozenset()

    def _walk(node: Any, _depth: int) -> None:
        for _ch in ast.iter_child_nodes(node):
            if isinstance(_ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _depth >= 1:
                    _out.add(int(_ch.lineno))
                _walk(_ch, _depth + 1)
            else:
                _walk(_ch, _depth)

    _walk(_tree, 0)
    return frozenset(_out)


def _m374_is_nested_start(nested: frozenset, line: int) -> bool:
    r"""判断某个"方法"起点是不是嵌套函数。

    `_parse_methods` 的行号**系统性偏 1~2**（`^\s*` 会吞掉 def 前的空行，且
    `_read_method_body` 的切片基准比 1-based 行号偏一位），所以按 ±1 容差判：
    多认一个不亏——外层 body 已覆盖它；少认一个就退回重复计数。
    """
    if not nested:
        return False
    return (line in nested) or (line + 1 in nested) or (line - 1 in nested)


#: ★356刀4②：这些方法名不适用「周期任务重入守卫」——构造器/析构器不是周期任务。
_M356_NO_REENTRY_SKIP = frozenset({"__init__", "__new__", "__del__", "__post_init__"})

# ==================== ★344批刀2：段B（收敛层作废）读数快照 ====================
# 343刀7 把三段式判据落成了**函数**，但 12 圈 B 段全是 None —— 判据背后
# 没有数据源。本批补上采集口（`criteria_window.count_converge_voided`），
# 并在这里做**生产侧接线**：报表要带 `criteria_b_segment`，否则采集器又
# 变成"只有测试在调"的死代码（铁律159：判据必须可达）。
#
# 节流：窗口函数与日志回退都涉及磁盘读，报表按代次窗口取一次就够；
# 300s 内复用上次结果（同一窗口内作废数变化极小，且台账是增量追加的）。
_M344_B_CACHE: dict = {"ts": 0.0, "val": None}
_M344_B_MIN_INTERVAL = 300.0


def _m344_b_segment_snapshot(now: float | None = None,
                             force: bool = False) -> dict:
    """当前代次窗口的段B读数（不可判时**如实 unavailable**，绝不填 0）。"""
    import time as _t
    _now = float(now if now is not None else _t.time())
    if not force and _M344_B_CACHE["val"] is not None \
            and (_now - float(_M344_B_CACHE["ts"] or 0.0)) < _M344_B_MIN_INTERVAL:
        _cached = dict(_M344_B_CACHE["val"])
        _cached["cached"] = True
        return _cached
    _out = {"state": "unavailable", "win_lo": None, "win_hi": None,
            "converge_voided": None, "cached": False}
    try:
        from nucleus.evolution import criteria_window as _cw344
        _pg = str(_m335_pg() or "unknown")
        _w = _cw344.get_criteria_window("343.j3", _pg, now=_now,
                                       include_converge_voided=True)
        _b = _w.get("converge_voided") or {}
        _out.update({"proc_gen": _pg, "win_state": _w.get("state"),
                     "win_lo": _w.get("win_lo"), "win_hi": _w.get("win_hi"),
                     "converge_voided": _b.get("count"),
                     "b_state": _b.get("state"), "b_source": _b.get("source"),
                     "b_reason": _b.get("reason"),
                     "state": ("ok" if (_w.get("state") == "ok"
                                        and _b.get("state") == "ok")
                               else "unavailable")})
        if _out["state"] != "ok":
            # 读数不可判 ⇒ 登记进不可判缓冲（洞鉴：不可判要被计数与升级）
            _cw344.note_unjudged("段B 收敛层作废", str(_out.get("b_reason")
                                                    or _w.get("notes")), now=_now)
            _module_logger.info(
                "[344判据] 段B 不可判: proc_gen=%s win_state=%s b_state=%s why=%s",
                _pg, _w.get("state"), _b.get("state"),
                str(_out.get("b_reason") or _w.get("notes"))[:160])
        else:
            _module_logger.info(
                "[344判据] 段B 可判: proc_gen=%s 窗=[%.0f,%.0f] 作废=%d 来源=%s",
                _pg, float(_out["win_lo"] or 0), float(_out["win_hi"] or 0),
                int(_b.get("count") or 0), _b.get("source"))
    except Exception as _e:                                       # noqa: BLE001
        silent_exc(_e, where="self_inspector::_m344_b_segment_snapshot",
                   level="warning")
        _out["b_reason"] = "取数异常: %s" % type(_e).__name__
    _M344_B_CACHE["ts"] = _now
    _M344_B_CACHE["val"] = dict(_out)
    return _out



# ★第90批 T-90b：日志/类名定位 v2 开关（bug#2 类索引接入 + bug#3 包含匹配）。
#   开启（默认）→ 与修复同批的行为；关闭 → 逐字回到第90批前（仅中文名前缀匹配）。
#   默认值内联本模块（遵守红线「不改 config.py 开关」）。
def _m90_locate_v2_on() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M90_LOG_LOCATE_V2", True))
    except Exception as e:
        silent_exc(e, where="nucleus.self_inspector::_m90_locate_v2_on L69", level="debug")
        return True
# ★第91批 T-91a：日志调用点定位 v3（logger 名 / 器官别名 两级**数据驱动**索引）。
#   开启（默认）→ 在 v2（类索引 + 中文名包含）之上再接入两级新索引：
#     ① logger 名字面量索引：静态扫描源码里的
#        `get_organ_logger("X") / get_module_logger("X") / get_logger("X")`
#        字面量 → 源文件，再按 PulseFormatter 规则反查日志 TAG；
#     ② 器官别名索引：扫描器官 `organ_name: str = "X"` / `organ_name="X"` 声明。
#   为什么必须有（第91批 T0 实测，非推测）：
#     日志 TAG 由 `nucleus/logger.py::PulseFormatter` 从 **logger 名**派生——
#       `pulse.organ.胸腺` → `胸腺`；`pulse.module.WriteGuard` → `WriteGuard`；
#       `pulse.structured_parallel` → 原名。
#     logger 名来自 `BasePulseOrgan.__init__` 的
#       `self._logger = get_organ_logger(self.organ_name)`
#     而旧 `_build_organ_name_index()` 读的是**统一头部中文短语**
#       （`视觉器官 —— 脉冲驱动眼睛（知识检索器官 · v9.5 …）`）
#     ⇒ 两个命名源结构性错位，16 个真实标签恒不可定位（覆盖率卡在 80.2%）。
#   关闭 → 逐字回到第90批末行为（类索引 + 中文名前缀/包含），零回归。
def _m91_log_locate_v3_on() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M91_LOG_LOCATE_V3", True))
    except Exception as e:
        silent_exc(e, where="nucleus.self_inspector::_m91_log_locate_v3_on L91", level="debug")
        return True


# ★PHASE14（2026-09-07）：方法体定位的**聚合式**日志计数器。
#   背景（2h33m 运行日志实测，36793 行）：
#     self_inspector 独占 24720 行，占全量日志的 **67%**；
#     而这 24720 行里，24673 行是同一句话——
#     「[方法体定位] 行号N未命中，按方法名 X 兜底命中第M行（偏移K）」。
#   也就是说：**99.8% 的 self_inspector 日志是同一条 DEBUG 在刷屏**。
#   它每条都真实发生过（故不能简单删掉——那会丢掉偏移分布这个诊断依据），
#   但完全没必要逐条落盘：改为计数聚合，周期性地打一条汇总，
#   信息量不减（反而多了分布统计），IO 从 24673 行降到几十行。
_BODY_LOC_STATS = {"fallback": 0, "offset_probe": 0, "exact": 0,
                   "miss": 0, "offset_dist": {}, "since": 0.0}
_BODY_LOC_LOG_EVERY = 500      # 每累计这么多次调用打一条汇总
_BODY_LOC_ENABLED = None       # None=未读取配置


def _body_loc_tick(kind: str, offset: float | None = None) -> None:
    """累计一次方法体定位结果，达到阈值时打一条聚合日志。

    ★设计原则：只降 IO，不降信息。原来的逐条 DEBUG 现在变成
      「N 次调用 / M 次走兜底 / 偏移分布 +1×A +2×B」，诊断价值更高。
    任何异常都静默吞掉——日志统计绝不能反过来影响检测主流程。
    """
    global _BODY_LOC_ENABLED
    try:
        import time as _t
        _s = _BODY_LOC_STATS
        _s[kind] = _s.get(kind, 0) + 1
        if offset is not None and kind in ("fallback", "offset_probe"):
            _k = str(int(offset))
            _d = _s["offset_dist"]
            _d[_k] = _d.get(_k, 0) + 1
        if _s["since"] <= 0.0:
            _s["since"] = _t.time()
        _total = _s["fallback"] + _s["offset_probe"] + _s["exact"] + _s["miss"]

        if _BODY_LOC_ENABLED is None:
            try:
                import config as _c
                _BODY_LOC_ENABLED = bool(
                    getattr(_c, "SELF_INSPECTOR_LOG", {})
                    .get("aggregate_body_loc_log", True))
            except Exception as _e170:
                silent_exc(_e170, where="nucleus/self_inspector.py::_body_loc_tick.349", level="debug")
                _BODY_LOC_ENABLED = True
        if not _BODY_LOC_ENABLED:
            return

        if _total and _total % _BODY_LOC_LOG_EVERY == 0:
            _elapsed = max(1e-6, _t.time() - _s["since"])
            _dist = "，".join(f"{k}×{v}" for k, v in sorted(
                _s["offset_dist"].items(), key=lambda kv: -kv[1])[:5])
            _module_logger.debug(
                f"[方法体定位] 汇总：近 {_total} 次调用——"
                f"精确{_s['exact']} / 偏移试探{_s['offset_probe']} / "
                f"方法名兜底{_s['fallback']} / 未命中{_s['miss']}"
                f"（{_total / _elapsed:.0f} 次/秒）"
                + (f"；偏移分布：{_dist}" if _dist else ""))
            # 滚动清零，避免长期运行后统计值失真
            for _k in ("fallback", "offset_probe", "exact", "miss"):
                _s[_k] = 0
            _s["offset_dist"] = {}
            _s["since"] = _t.time()
    except Exception as _se:
        silent_exc(_se, "self_inspector.py:100", level="debug")


def _issue_file_in_backup_dir(file_path: str) -> bool:
    # ★主线第60批 T3：问题文件路径是否落在备份目录（.bak_batchN / .bak_tmp /
    #   .bak_mainlineN 等）。按路径「段前缀 .bak」判定，不误伤文件名含 .bak 后缀的
    #   正常文件（foo.py.bak）。供 self_inspector 防御过滤与 glob 扫描排除共用。
    # ★T-133c 制度化：并入 const.SCAN_EXCLUDE_DIR_BASENAMES / SCAN_EXCLUDE_PREFIX，
    #   覆盖 backups/ data/code_backups/ tmp/ 等备份/临时树（原仅认 .bak 段，漏此三族）。
    if not file_path:
        return False
    _norm = file_path.replace("\\", "/")
    for _seg in _norm.split("/"):
        if (_seg.startswith(".bak")
                or _seg.startswith(tuple(SCAN_EXCLUDE_PREFIX))
                or _seg in SCAN_EXCLUDE_DIR_BASENAMES):
            return True
    return False


# ★331批刀1：吸收层类别白名单 —— **唯一源**，吸收方与留痕同源。
#   330 交付后实测 `[326刀5][absorb] ... rules=3 applied=0 tier=mid` 无法归因：
#   "没东西可学" 与 "通道又断" 长得一模一样。本批把过滤点显式化。
#   ★实证：`_m326_rule_tier()` 的 tier 档**不参与判罚**（其文档明示"只用于留痕"），
#     所以 applied=0 的归因只可能是类别白名单或条目本身空策略，与 tier=mid 无关。
_M331_ABSORB_CATEGORIES = ("code_issue_lesson",)


def _m331_new_absorb_stats() -> dict:
    """★331批刀1：吸收层四步计数（delivered → categorized → tier_checked → applied）。

    为什么要四步而不是只看 applied：烛微㊾教训——某层修好 ≠ 链通，
    逐层计数才能定位"断在哪一层"。reason 三态让 applied=0 **可归因**：
      - `no_category_match`：类别不在白名单（本批唯一真过滤点）
      - `empty`：类别命中但条目无可吸收策略（issue_type / fix_strategy 缺）
      - `tier_filtered`：tier 档被过滤（**当前实现恒为 0**，见上方实证）
    """
    return {"delivered": 0, "categorized": 0, "tier_checked": 0, "applied": 0,
            "reason": {"no_category_match": 0, "empty": 0, "tier_filtered": 0},
            "tier_filters_active": False}


def _m49492_absorb_shape(rules) -> tuple:
    """★493.492 LOG-03-02：吸收事件稳定形状（仅类别/字段维度，不含任何累计计数）。"""
    _shape = set()
    for _rule in (rules or []):
        if not isinstance(_rule, dict):
            _shape.add(("bad_entry", "", False))
            continue
        _type = str(_rule.get("type") or "")
        _issue = str(_rule.get("issue_type") or "")
        _has_strategy = bool(str(_rule.get("fix_strategy") or ""))
        _shape.add((_type, _issue, _has_strategy))
    return tuple(sorted(_shape))


#: ★364刀B3：自适应 TTL 的最近决策记录（进程内，最近 50 条）
_m364_ttl_events: list = []


def m364_ttl_events() -> list:
    """★364刀B3：读最近 50 条自适应 TTL 决策（只读拷贝）。"""
    return [dict(x) for x in _m364_ttl_events]


def _m414_private_pool_on() -> bool:
    """★414刀1：私有方法是否进判死候选池（`ENABLE_M414_O3_PRIVATE_IN_POOL`）。

    为什么需要这个开关：413 查出候选生成阶段把 `_` 开头的方法整类跳过
    ⇒ 全库 5962 个生产类方法里 **55.7% 从未进过判死视野**，而 O3 判死池
    589/590 条全是 public_api 正是这个结构性缺口的下游表现。
    放开是**扩大视野**（不改判死严格度），但问题池条目会变多，
    所以留一个可回退的闸。
    """
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_M414_O3_PRIVATE_IN_POOL", True))
    except Exception as _e:
        silent_exc(_e, where="nucleus/self_inspector.py:_m414_private_pool_on",
                   level="debug")
        return True

# ============================================================================
# ★416刀1：启动期「全库扫方法」挪到独立低优先级线程
# ----------------------------------------------------------------------------
# 实测（2026-11-01 13:13:02 那次活体）：
#   13:14:05 `代码自我审视触发` → `detect_code_issues()` 全库扫方法体
#   （`[方法体定位]` 峰值 112 次/秒）→ 13:14:35 心跳守卫已持有 21.8s
#   → 13:14:45 `heartbeat_guard_takeover` 接管续跳（抓栈 logs/heartbeat_stall）
#   → 13:44 假死探测器连发、进程冻结。
# 处置：启动窗口内的这次扫描改由**独立 daemon 线程 + 最低线程优先级 + 延迟 30s**
#   执行，且每扫 10 个方法体让出 1ms，不与 L0 生命线抢 CPU。
#   开关 `ENABLE_SELF_INSPECTOR_STARTUP_SCAN` 关闭 ⇒ 逐字回到原同步路径。
# ============================================================================

#: 默认延迟秒数（任务书：启动后延迟 30 秒再开始扫）
_M416_SCAN_DELAY_SEC = 30.0
#: 默认「启动窗口」秒数：只有进程启动后这么久以内的请求才走延迟线程
_M416_STARTUP_WINDOW_SEC = 180.0
#: 每扫多少个方法体让出一次
_M416_YIELD_EVERY = 10
#: 每次让出多少秒
_M416_YIELD_SEC = 0.001

#: 当前是否处于「延迟扫描线程」上下文（只有该线程里为 True）
_m416_coop_on = False
#: 让步计数器（模块级，便于单测断言「确实让过」）
_m416_coop_ticks = 0


def m416_coop_stats() -> dict:
    """★416刀1：让步计数（只读，供单测/状态面）。"""
    return {"on": bool(_m416_coop_on),
            "ticks": int(_m416_coop_ticks),
            "yield_every": int(_M416_YIELD_EVERY),
            "yield_sec": float(_M416_YIELD_SEC)}


def _m416_set_coop(on: bool) -> None:
    """★416刀1：置/清「让步上下文」标志（只由延迟扫描线程体调用）。"""
    global _m416_coop_on
    _m416_coop_on = bool(on)


def _m416_coop_tick() -> None:
    """★416刀1：延迟扫描线程里每 `_M416_YIELD_EVERY` 次调用让出 `_M416_YIELD_SEC`。

    只在延迟扫描线程内生效（`_m416_coop_on` 由线程体置位/复位），其余调用方
    （演化链、代码学习）**零开销**：一次布尔判断就返回。
    """
    global _m416_coop_ticks
    if not _m416_coop_on:
        return
    _m416_coop_ticks += 1
    if _m416_coop_ticks % _M416_YIELD_EVERY:
        return
    time.sleep(_M416_YIELD_SEC)


def _m416_set_thread_lowest() -> str:
    """★416刀1：把**当前线程**优先级降到最低。

    Returns:
        后端名（`win32_lowest` / `win32_failed` / `posix_nice19` / `unavailable`）——
        带回返回值而不是纯副作用，单测/状态面才能断言「确实降过」。
    """
    try:
        if os.name == "nt":
            import ctypes
            _k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            # ★必须显式 argtypes/restype（416 首跑实测栽在这里）：
            #   ctypes 默认按 c_int 传参，会把 64 位伪句柄 0xFFFFFFFFFFFFFFFE
            #   截成 0x00000000FFFFFFFE ⇒ SetThreadPriority 返回 0（看起来像"不支持"，
            #   其实是把句柄传坏了）。GetCurrentThread 的 restype 也必须是 c_void_p。
            _k32.GetCurrentThread.restype = ctypes.c_void_p
            _k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _k32.SetThreadPriority.restype = ctypes.c_int
            _k32.GetThreadPriority.argtypes = [ctypes.c_void_p]
            _k32.GetThreadPriority.restype = ctypes.c_int
            _h = ctypes.c_void_p(_k32.GetCurrentThread())
            # THREAD_PRIORITY_LOWEST = -2（Windows SDK winbase.h）
            if not _k32.SetThreadPriority(_h, -2):
                return "win32_failed"
            _got = int(_k32.GetThreadPriority(_h))
            return "win32_lowest" if _got == -2 else "win32_set_but_%d" % _got
        os.nice(19)  # type: ignore[attr-defined]
        return "posix_nice19"
    except Exception as _e:
        silent_exc(_e, where="self_inspector._m416_set_thread_lowest", level="debug")
        return "unavailable"


def m416_scan_switch_on() -> bool:
    """★416刀1：`ENABLE_SELF_INSPECTOR_STARTUP_SCAN`（缺省 True）。"""
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_SELF_INSPECTOR_STARTUP_SCAN", True))
    except Exception as _e:
        silent_exc(_e, where="self_inspector.m416_scan_switch_on", level="debug")
        return True


def m416_scan_delay_default() -> float:
    """★416刀1：`M416_STARTUP_SCAN_DELAY_SEC`（缺省 30s）。"""
    try:
        import config as _c
        return float(getattr(_c, "M416_STARTUP_SCAN_DELAY_SEC",
                             _M416_SCAN_DELAY_SEC))
    except Exception as _e:
        silent_exc(_e, where="self_inspector.m416_scan_delay_default", level="debug")
        return _M416_SCAN_DELAY_SEC


def m416_startup_window_default() -> float:
    """★416刀1：`M416_STARTUP_WINDOW_SEC`（缺省 180s）。"""
    try:
        import config as _c
        return float(getattr(_c, "M416_STARTUP_WINDOW_SEC",
                             _M416_STARTUP_WINDOW_SEC))
    except Exception as _e:
        silent_exc(_e, where="self_inspector.m416_startup_window_default",
                   level="debug")
        return _M416_STARTUP_WINDOW_SEC


def _m436_ast_cache_max() -> int:
    """★436刀1：SelfInspector AST 缓存容量（缺省 512）。关灰度回退 60（原值）。

    为什么改：全库 nucleus/organs/base/utils/functions/somatics/hardware 共
    **435 个 .py / 12.4MB**，原容量 60 只能装 13.8%。`detect_code_issues`
    顺序扫全库时第 61 个文件就淘汰第 1 个 ⇒ 下一轮（mtime 全未变）仍要重解析
    绝大部分文件（实测第 2 轮 ast.parse 5820 次 / 56.81s）。
    容量 512 覆盖全库 + 后续新增余量；关 `ENABLE_M436_AST_CACHE_ENLARGE` 回退 60。
    """
    try:
        _c = sys.modules.get("config")
        if _c is not None and not bool(getattr(_c, "ENABLE_M436_AST_CACHE_ENLARGE", True)):
            return 60
        _v = int(getattr(_c, "M436_AST_CACHE_MAX", 512)) if _c is not None else 512
        return _v if _v > 0 else 60
    except Exception as _e:
        silent_exc(_e, where="nucleus.self_inspector._m436_ast_cache_max", level="debug")
        return 60


def _m436_tree_cache_max() -> int:
    """★436刀1：**AST 对象**共享缓存容量（缺省 **0 = 关闭**）。

    ★为什么默认关：AST 对象太重。实测把容量提到 4096 后（`_si_walk_py` 扫 1418 个
    .py），tracemalloc 显示常驻 **865MB**、首轮反而从 65s 涨到 **168s**（大对象堆
    触发 GC 扫描）——**省了 ast.parse 却拿内存/GC 换，净亏**。
    故本刀改为**缓存「检测结果」而非 AST**：见 `_m436_memo` / `_m436_result_cache`
    （每文件每检测器只存一个标量/小列表，全库约几 MB）。
    保留此函数只为灰度对照：置 >0 可复现「AST 共享缓存」路线，仅供 A/B 取证。
    """
    try:
        _c = sys.modules.get("config")
        if _c is not None and not bool(getattr(_c, "ENABLE_M436_AST_SHARED_CACHE", True)):
            return 0
        _v = int(getattr(_c, "M436_TREE_CACHE_MAX", 0)) if _c is not None else 0
        return max(_v, 0)
    except Exception as _e:
        silent_exc(_e, where="nucleus.self_inspector._m436_tree_cache_max", level="debug")
        return 0



# ===== ★417刀2：主扫描让出点（协作式，**全局**进度计数）=====
#  为什么是全局计数而不是 `threading.local()`：`_do_scan_all_organs` 走 `run_group`
#  结构化并行，66 个文件摊到 16 个 worker 上 —— **每个线程只有 4 个文件**，
#  按线程计数则永远攒不满 10，让出点是死代码（417 首版实测 ticks=0，栽的就是这个）。
#  改成全局计数后：谁跨过第 10 个单位的边界，就由谁来让这一毫秒。
#  计数用一把小锁保护（每次 1 次 acquire ≈ 50ns；全量扫描约 1.7 万次单位 ⇒ 累计 ~1ms）。
_M417_YIELD_EVERY = 10
_M417_YIELD_SEC = 0.001
_M417_YIELD_SWITCH = "ENABLE_M417_SCAN_YIELD"
_m417_yield_lock = threading.Lock()
_m417_yield_state: dict[str, Any] = {
    "ticks": 0,          # 真让出次数
    "units": 0,          # 累计处理单位数
    "sleep_sec": 0.0,    # 累计睡掉的秒数（开销的可观测量）
    "threads": 0,        # 参与过计数的线程数（并行覆盖面）
    "sleep_threads": 0,  # 真正执行过让出的线程数
    "_n": 0,             # 内部余数（不对外，stats 里会剔掉）
}
_m417_yield_tids: set = set()
_m417_yield_sleep_tids: set = set()


def m417_yield_on() -> bool:
    """★417刀2 总开关 `ENABLE_M417_SCAN_YIELD`（缺省 True）。关掉 ⇒ 零让出。"""
    _c = sys.modules.get("config")
    return bool(getattr(_c, _M417_YIELD_SWITCH, True)) if _c is not None else True


def _m417_reset_yield_state() -> None:
    """清零让出计数（单测用）。"""
    with _m417_yield_lock:
        for _k in list(_m417_yield_state):
            _m417_yield_state[_k] = 0.0 if isinstance(_m417_yield_state[_k], float) else 0
        _m417_yield_tids.clear()
        _m417_yield_sleep_tids.clear()


def m417_yield_stats() -> dict:
    """让出统计（盘上可观测量：真触发了几次 / 睡掉多少毫秒 / 覆盖几个线程）。"""
    with _m417_yield_lock:
        _o = {_k: _v for _k, _v in _m417_yield_state.items() if not _k.startswith("_")}
        _o["sleep_ms"] = round(float(_o.get("sleep_sec") or 0.0) * 1000.0, 2)
    _o["every"] = _M417_YIELD_EVERY
    _o["unit_sec"] = _M417_YIELD_SEC
    _o["switch_on"] = m417_yield_on()
    return _o


def _m417_scan_tick(step: int = 1) -> None:
    """登记 `step` 个单位；全局累计每满 `_M417_YIELD_EVERY` 让出一次。

    ★一次调用**最多让一次**（step 很大也不补睡）—— 让出点的目的是把长任务切片，
    不是按单位数付罚款；补睡只会让开销无界。
    ★开销守则：开关关闭时只做一次 `getattr` 就返回（热路径零成本）。
    """
    if not m417_yield_on():
        return
    with _m417_yield_lock:
        _st = _m417_yield_state
        _st["units"] = int(_st.get("units") or 0) + step
        _n = int(_st.get("_n") or 0) + step
        _cross = _n // _M417_YIELD_EVERY
        _st["_n"] = _n - _cross * _M417_YIELD_EVERY
        _tid = threading.get_ident()
        if _tid not in _m417_yield_tids and len(_m417_yield_tids) < 256:
            _m417_yield_tids.add(_tid)
            _st["threads"] = len(_m417_yield_tids)
        if not _cross:
            return
        _st["ticks"] = int(_st.get("ticks") or 0) + 1
        _st["sleep_sec"] = float(_st.get("sleep_sec") or 0.0) + _M417_YIELD_SEC
        if _tid not in _m417_yield_sleep_tids and len(_m417_yield_sleep_tids) < 256:
            _m417_yield_sleep_tids.add(_tid)
            _st["sleep_threads"] = len(_m417_yield_sleep_tids)
    # ★锁外睡：睡在锁内会让「让出」退化成「串行化」，那是最坏的结果。
    time.sleep(_M417_YIELD_SEC)


# ===== ★417刀2：tests/ 语料一次读入 =====
#  `_m348_protocol_iface_declared` 原本对**每个**候选都 os.walk 整个 tests/ 并逐文件 open。
#  实测 954 候选 × 725 个测试文件 ⇒ 51.3 万次 open（cProfile：_io.open 41.4s + read 27.7s，
#  合计占 `_detect_dead_code` 115s 里的 88.96s）。语料在一次检测内不变 ⇒ 读一次就够。
#  ★「失败不缓存」沿用 323刀0 的教训：一次读错把空表钉死，整轮判据会永久退化。
_M348_TESTS_SRC: dict[str, Any] = {"built": False, "rows": [], "files": 0, "bytes": 0}


def _m348_tests_corpus() -> list:
    """tests/ 下全部 .py 源码（惰性、只读、目录不存在时不缓存）。"""
    if _M348_TESTS_SRC.get("built"):
        return _M348_TESTS_SRC.get("rows") or []
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _troot = os.path.join(_root, "tests")
    if not os.path.isdir(_troot):
        return []
    _rows, _n, _b = [], 0, 0
    for _dp, _dn, _fn in os.walk(_troot):
        _dn[:] = [_d for _d in _dn if not _d.startswith(".")]
        for _tf in _fn:
            if not _tf.endswith(".py"):
                continue
            try:
                with open(os.path.join(_dp, _tf), encoding="utf-8", errors="replace") as _fh:
                    _tsrc = _fh.read()
            except OSError as _te:
                silent_exc(_te, where="self_inspector._m348_tests_corpus", level="debug")
                continue
            _rows.append(_tsrc)
            _n += 1
            _b += len(_tsrc)
    _M348_TESTS_SRC.update({"built": True, "rows": _rows, "files": _n, "bytes": _b})
    return _rows


def _m348_reset_tests_corpus() -> None:
    """清语料缓存（单测/热更用）。"""
    _M348_TESTS_SRC.update({"built": False, "rows": [], "files": 0, "bytes": 0})


_M378_TREE_CACHE = {}


def _m378_get_tree(file_path: str):
    """★493.378：进程内文件 AST 缓存（mtime 校验，上限 600），避免扫描阶段重复 ast.parse。"""
    try:
        _mt = os.path.getmtime(file_path)
        _hit = _M378_TREE_CACHE.get(file_path)
        if _hit is not None and _hit[0] == _mt:
            return _hit[1], _hit[2]
        with open(file_path, encoding="utf-8-sig") as _f:
            _content = _f.read()
        _tree = ast.parse(_content, filename="<self_inspector._m378_get_tree>")
        if len(_M378_TREE_CACHE) > 600:
            try:
                _M378_TREE_CACHE.pop(next(iter(_M378_TREE_CACHE)))
            except Exception as _e:
                silent_exc(_e, "self_inspector._m378_get_tree.evict", level="debug")
        _M378_TREE_CACHE[file_path] = (_mt, _tree, _content)
        return _tree, _content
    except Exception as _e378t:
        silent_exc(_e378t, "self_inspector._m378_get_tree", level="debug")
        return None, None

_M49482_TOOLS = ("compileall", "ruff", "mypy", "bandit")


def _m49482_tool_meta_from_results(results: Any) -> dict:
    """★493.484 WP2：从 tooling_runner 结果整理工具记账（缺失 flag 计降级）。"""
    if not isinstance(results, dict):
        return {"state": "error", "error": "TypeError: results_not_dict",
                "degraded_tools": list(_M49482_TOOLS),
                "scan_domain": "fixed",
                "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
    _flags = results.get("tool_flags")
    _flags = _flags if isinstance(_flags, dict) else {}
    _tools: dict = {}
    _deg: list = []
    for _t in _M49482_TOOLS:
        _f = _flags.get(_t)
        if not isinstance(_f, dict):
            _tools[_t] = {"degraded": True, "reason": "missing_flag",
                          "domain": "", "targets": []}
            _deg.append(_t)
            continue
        _tg = _f.get("targets")
        _tg_list = list(_tg) if isinstance(_tg, (list, tuple)) else []
        _is_deg = bool(_f.get("degraded"))
        _tools[_t] = {"degraded": _is_deg,
                      "reason": str(_f.get("reason") or ""),
                      "domain": str(_f.get("domain") or ""),
                      "targets": _tg_list}
        if _is_deg:
            _deg.append(_t)
    _ruff = _tools.get("ruff") or {}
    _rd = str(_ruff.get("domain") or "")
    _rt = _ruff.get("targets") or []
    return {"state": "ok", "tools": _tools, "degraded_tools": _deg,
            "scan_domain": "incremental" if _rd == "explicit" else "fixed",
            "ruff_scope": {"domain": _rd or "unavailable",
                           "targets_count": len(_rt)}}


class SelfInspector(SilentLogMixin):
    """
    框架自描述生成器。
    
    让曈曈能够回答"我是怎么构成的""我有哪些器官""知识如何流动"
    等关于自身架构的问题。返回的信息深度由隐私层级决定。
    """

    def __init__(self):
        self._config = None
        self._project_root = ""
        # ★第134批 T-134c：boot 时间戳（B1/B2 boot 后 30 分钟静默判定）
        self._boot_ts = time.time()
        # ★第64批 T1：器官扫描缓存初始化
        self._scan_cache = {}
        self._scan_cache_time = 0.0
        self._scan_cache_ttl = 300.0
        self._scan_cache_file_mtimes = {}
        self._scan_cache_hits = 0
        self._scan_cache_misses = 0
        self._scan_cache_invalidations = 0
        try:
            import config as _m64_cfg
            self._scan_cache_ttl = float(getattr(_m64_cfg, "ORGAN_SCAN_CACHE_TTL", 300.0))
        except Exception as _m64_e:
            _module_logger.debug(f"[SelfInspector] 缓存TTL读取失败，使用默认300s: {type(_m64_e).__name__}: {_m64_e}")
        # _m64_t1_scan_cache_done
        # ★第64批 T2：高频查询二级缓存（与扫描缓存版本戳联动失效）
        self._scan_cache_enabled = True
        try:
            import config as _m64_cfg2
            self._scan_cache_enabled = bool(getattr(_m64_cfg2, "ENABLE_ORGAN_SCAN_CACHE", True))
        except Exception as _m64_e2:
            _module_logger.debug(f"[SelfInspector] 二级缓存开关读取失败，使用默认开启: {type(_m64_e2).__name__}: {_m64_e2}")
        self._organ_file_cache = {}
        self._structure_cache = {}
        self._method_info_cache = {}
        # ★主线第65批 T3/P2：get_method_body 文件级缓存（绑文件 mtime，LRU 1000）
        #   复用 ENABLE_ORGAN_SCAN_CACHE 灰度开关；关闭→每次重新读文件+AST（零回归）。
        self._method_body_cache: dict = {}          # (file_path, method_name) -> (result, mtime)
        self._method_body_hits = 0
        self._method_body_misses = 0
        # ★第64批 T5：扫描侧二级缓存（organ_file/structure/method 三级缓存）命中/未命中计数（可观测性）
        #   ★主线第142批 T-142a 改名消歧：原名 _l2_hits/_l2_misses 与「语义缓存 L2」重名，
        #   日志中两本 L2 账同名造成跨月误读（Dxxx-3）。改名为 _scan_cache_l2_*，语义=L2 扫描缓存，
        #   与 config.ENABLE_SEMANTIC_CACHE_L2（语义缓存）无关。
        self._scan_cache_l2_hits = 0
        self._scan_cache_l2_misses = 0
        self._scan_stats_last_log = 0.0
        # ★493.458 A172：交互式元认知报告只读的代码健康快照缓存（全量巡检成功时写入）
        self._code_health_cache = None
        self._code_health_cache_ttl = 300.0
        # _m64_t2_l2_cache_done
        self._allowed_extensions = [".py", ".md", ".json"]
        self._excluded_dirs = ["__pycache__", ".git", "logs", "data", "models",
                               "backups", "tmp"]
        self._excluded_files = ["*.pyc", "*.log", "*.bak"]
        # ★PHASE12-P1-2扩展（2026-09-07）：全项目类索引（供 get_method_body 兜底查询）。
        #   背景（15小时运行日志实证）：自主进化每轮「发现17个问题 / 处理6个 /
        #   修复0个」，其中 6 个被跳过的问题 100% 是「缺少 organ/method 无法定位代码」。
        #   根因不是字段名不一致，而是 _scan_all_organs() 只扫 organs/ 目录，
        #   nucleus/（250个类）、functions/、base/、main.py 等核心模块全部查不到
        #   → get_method_body 恒返回 None → 代码片段取不到 → 本地不修、LLM 也不调。
        #   实测覆盖率仅 36.4%（150/412 类），扩展后可达 100%。
        #   此处只做「兜底索引」，不改动 _scan_all_organs 的器官语义（★最小侵入）。
        self._project_class_index: dict[str, dict[str, Any]] | None = None
        # ★493.302 刀1：模块文件名 → 该类文件里定义的类名列表（与类索引同一次构建）
        self._module_class_index: dict[str, list[str]] | None = None
        # ★493.302 刀1（覆盖扩展）：模块文件名 → 模块级函数（无类文件/混合文件里的 def）
        self._module_func_index: dict[str, list[dict[str, Any]]] | None = None
        self._module_file_index: dict[str, str] | None = None
        self._project_class_index_lock = threading.Lock()
        self._privacy_levels = {}
        self._enabled = True
        self._load_config()
        self._info_field = None
        # ===== 已知超长方法白名单 =====
        # ★第147批九刀拆分：_on_inference_request 已拆为 16 个 _ir_* 方法（主方法 45 行），
        #   移除其豁免，改为盯防新拆出的方法（_ir_* 系列，均 ≤200 行，正常进入 long_method 检测）。
        self._long_method_whitelist = {
            ("PulseInnerWorld", "_on_heartbeat"),
            ("PulseInnerWorld", "_generate_weekly_report"),
            ("PulseInnerWorld", "_deep_think"),
            ("PulseInnerWorld", "_route_to_deriver"),
            ("PulseLiver", "_compress_l1_to_l2"),
            ("PulseLiver", "_fuse_l2_to_l3"),
            ("PulseLiver", "_do_optimize"),
            ("PulseSubconscious", "_on_curiosity_tick"),
            ("PulseSubconscious", "_trigger_dream"),
            ("PulseStomach", "_do_digest"),
            ("PulseCortex", "_on_inference_result"),
            ("PulseController", "_search_deep_headless"),
            ("PulseController", "_on_open_url"),
            ("PulseNarrativeSelf", "_generate_weekly_report"),
            ("PulseSelfAwareness", "_on_record_interaction"),
            ("PulseReflection", "_analyze_interaction"),
        }
        # ★v17.0新增：代码问题历史记录，用于趋势分析
        self._issue_history: list[dict[str, Any]] = []
        self._max_issue_history = 10
        # ★v17.0 D5新增：问题生命周期跟踪
        self._issue_states: dict[str, dict[str, Any]] = {}
        # ★165批A2：读写锁，保护 _issue_states / _last_issue_ids 的并发一致性
        #   （防「字典迭代中尺寸变化」RuntimeError；读侧亦经此锁 + list() 快照）
        self._issue_states_lock = threading.RLock()
        # key: "file:line:type" → {status, first_seen, last_seen, count, resolved_at}
        self._last_issue_ids: set = set()  # 上次扫描的所有问题ID集合
        # ★v23.0新增：AST解析缓存——避免每个方法都重新解析整个文件
        self._ast_cache: dict[str, tuple[float, Any]] = {}
        # ★436刀1：60 → 512（覆盖全库 435 个 .py / 12.4MB）。关灰度回退 60。
        self._ast_cache_max = _m436_ast_cache_max()
        # ★436刀1：**检测结果**级缓存（不是 AST）。key = (检测器名, 文件路径)，
        #   value = ((mtime, size), 结果)。全库 1418 文件 × 4 检测器只存小对象（约几 MB），
        #   第二轮 mtime/size 未变 ⇒ 直接复用上次结果，零 ast.parse。
        self._m436_result_cache: dict = {}
        self._m436_tree_cache: dict = {}   # 灰度对照用（默认容量 0 = 不写）
        self._m436_tree_cache_max = _m436_tree_cache_max()
        #: ★436刀1：结果缓存总闸（False ⇒ `_m436_memo` 直接 compute，逐字回退改前）。
        try:
            self._m436_cache_on = bool(
                getattr(sys.modules.get("config"), "ENABLE_M436_AST_SHARED_CACHE", True))
        except Exception as _e:
            silent_exc(_e, where="nucleus.self_inspector.__init__ _m436_cache_on", level="debug")
            self._m436_cache_on = True
        self._max_issue_states = 2000  # 最多跟踪2000个问题状态
        # ★PHASE14（2026-09-07）：方法节点的行号/名称索引，与 _ast_cache 同生命周期。
        #   背景：_read_method_body 原先每次调用都要 ast.walk 整棵树来找目标方法。
        #   2h33m 实测日志里「按方法名兜底命中」出现了 **24673 次**，
        #   意味着两万多次全树遍历；而文件 AST 本身已经按 mtime 缓存了，
        #   解析只做一次、遍历却做两万次——这是纯粹的浪费。
        #   缓存后：定位从 O(文件方法数) 降为 O(1) 哈希查表。
        self._ast_fn_index: dict[str, tuple[float, dict, dict]] = {}
        # 文件内容按行切分缓存。原实现每次调用都 `content.split('\n')`，
        #   对 PulseLiver 这类 170KB / 数千行的文件是每次都全量重建一个列表，
        #   实测这才是 _read_method_body 的主要耗时项（比 AST 遍历更贵）。
        self._ast_lines_cache: dict[str, tuple[float, list[str]]] = {}
        # ★FIX(P0.5 分级初筛): 问题类型 → 置信度分级（high 直接输出 / medium 疑点推 LLM / low 仅记录）
        self._issue_severity = {
            "unsafe_eval": "high",
            "subprocess_shell": "high",
            "sql_injection": "high",
            "silent_exception": "medium",
            "bare_except": "medium",
            "no_timeout_http": "medium",
            "thread_no_daemon": "medium",
            "unbounded_deque": "medium",
            "lock_with_emit": "medium",
            "long_method": "low",
            "status_request_duplicate": "low",
            "periodic_task_no_reentry": "medium",
            "resource_no_close": "medium",
            "cross_module_singleton_call": "medium",
            "busy_loop_no_exit": "medium",
            "non_atomic_write": "medium",
            "bare_return_none_in_except": "medium",
            "unjoined_thread": "low",
            "mutable_default": "medium",
            "hardcoded_abs_path": "medium",
            "print_debug": "low",
            # ★493.158：E711 反模式（== None / != None）⇒ medium，进候选成可修
            "comparison_with_none": "medium",
        }
        # ★Kimi 设计参考借鉴（§6.3）：问题类型 → 具体失败场景映射
        # 「不给失败场景的审查没有行动价值」——每条发现必须说明什么输入/时序下会导致什么后果。
        self._issue_failure_scenarios = {
            "unsafe_eval": "外部输入被拼接进 eval/exec 时，攻击者可注入任意代码在框架进程内执行，导致数据泄露或系统被控",
            "subprocess_shell": "用户/配置可控内容经 shell=True 传给 subprocess 时，可被注入系统命令，造成命令执行或权限提升",
            "sql_injection": "拼接 SQL 查询且输入未参数化时，恶意输入可改写查询语义，造成越权读取或数据破坏",
            "silent_exception": "异常被静默吞掉且无日志，故障发生时运行看似正常，排障时无任何痕迹可循",
            "bare_except": "捕获所有异常（含 KeyboardInterrupt/SystemExit）可能掩盖真实错误并阻断正常退出",
            "no_timeout_http": "请求外部服务时无超时，对端不响应会让调用线程永久挂起，拖死该器官的处理循环",
            "thread_no_daemon": "非 daemon 线程在框架退出时阻塞进程，导致退出挂起（曾出现的退出无法完成问题即此类）",
            "unbounded_deque": "无界队列在生产者快于消费者时无限增长，内存耗尽前框架卡死或被杀",
            "lock_with_emit": "持锁期间发送脉冲/emit 可能触发同锁重入或跨器官等待，造成死锁或锁竞争放大",
            "long_method": "超长方法难以单测与审计，一处改动可能影响大片逻辑，回归风险高",
            "status_request_duplicate": "同一状态请求被重复发送，浪费脉冲带宽并可能触发重复副作用",
            "periodic_task_no_reentry": "周期任务执行时间长于间隔时发生重入，产生并发叠加的副作用或资源争用",
            "resource_no_close": "文件/句柄/连接未关闭，长期运行后句柄耗尽导致后续操作失败（如打开文件报错）",
            "cross_module_singleton_call": "模块直接调用他模块单例绕过封装，破坏依赖边界，升级一方可能隐式影响另一方",
            "busy_loop_no_exit": "忙等循环缺少退出条件时 CPU 空转打满，拖累同进程所有器官",
            "non_atomic_write": "非原子写入在写一半时崩溃会留下损坏文件，下次启动加载即崩",
            "bare_return_none_in_except": "except 中直接 return None 掩盖异常细节，调用方拿到 None 后继续处理导致二次错误",
            "unjoined_thread": "线程未 join 就退出主流程，后台任务可能未完成即被丢弃或与后续操作竞争",
            "mutable_default": "可变默认参数在多次调用间共享同一对象，一次修改会污染后续所有调用，产生难以复现的状态错乱",
            "hardcoded_abs_path": "硬编码绝对路径（Windows 盘符或 /tmp/...）在跨环境迁移后指向不存在位置，启动或读写即失败",
            "print_debug": "print 调试残留刷屏控制台并绕过后台日志体系，运行问题无法通过日志追溯",
        }
        # ★FIX(假阳性治理): 已知误报库（file:type:method 三元组自动过滤，降低噪音）
        self._false_positive_rules: set = set()
        self._false_positive_file = "data/false_positive_rules.json"
        self._load_false_positives()
        # ★P3-12修复：自增强闭环——蒸馏出的「问题类型→修复策略」知识库，
        # 供 detect_code_issues 在命中同类问题时用 LLM 沉淀的策略增强修复建议。
        self._lesson_fix_strategies: dict[str, str] = {}
        # ★331批刀1：吸收层留痕统计（惰性兜底见 `absorb_growth_rules`）
        self._m331_absorb_stats: dict = _m331_new_absorb_stats()
        # ★第303批 刀5：审查结论反哺规则引擎——构造期自注册 hub applier（此前无 applier ⇒ 永远无法回灌）
        self._m303_hub = None
        try:
            self._m303_wire_verification_hub()
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::__init__ wire hub", level="debug")

    # ========== 假阳性库持久化 ==========
    def _load_false_positives(self):
        """从磁盘加载假阳性规则（重启后保留）。"""
        try:
            import json
            if os.path.exists(self._false_positive_file):
                with open(self._false_positive_file, encoding='utf-8') as _f:
                    _rules = json.load(_f)
                    if isinstance(_rules, list):
                        self._false_positive_rules = set(_rules)
        except Exception as e:
            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")

    def _save_false_positives(self):
        """把假阳性规则落盘（原子写）。"""
        try:
            import json
            _dir = os.path.dirname(self._false_positive_file)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            _tmp = self._false_positive_file + ".tmp"
            with open(_tmp, 'w', encoding='utf-8') as _f:
                json.dump(sorted(self._false_positive_rules), _f, ensure_ascii=False, indent=2)
            os.replace(_tmp, self._false_positive_file)
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")

    def add_false_positive(self, file_name: str, issue_type: str, method: str):
        """把一条规则加入假阳性库并落盘（★FIX: 误报治理）。"""
        _key = f"{file_name}:{issue_type}:{method}"
        self._false_positive_rules.add(_key)
        self._save_false_positives()

    def add_false_positives_bulk(
            self, rules: list[tuple[str, str, str]] | list[str]) -> int:
        """★PHASE17-C4：批量登记假阳性规则并落盘，返回新增条数。

        修复前 add_false_positive 是全项目**零调用点**的死代码（只能手工改 JSON），
        假阳性库因此长期只有历史遗留的 1 条，过滤形同虚设。
        现提供批量入口，供配置种子、人工审查、LLM 复核等链路调用。

        Args:
            rules: 可为 [(file_name, issue_type, method), ...] 三元组列表，
                   或直接是 ["file:type:method", ...] 已格式化字符串列表。
        """
        _before = len(self._false_positive_rules)
        try:
            for _r in rules or []:
                if isinstance(_r, (tuple, list)) and len(_r) == 3:
                    self._false_positive_rules.add(
                        f"{_r[0]}:{_r[1]}:{_r[2]}")
                elif isinstance(_r, str) and _r.count(":") >= 2:
                    self._false_positive_rules.add(_r)
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        _added = len(self._false_positive_rules) - _before
        if _added > 0:
            self._save_false_positives()
            self._log("INFO", f"[假阳性库] 新增 {_added} 条误报规则，"
                              f"当前共 {len(self._false_positive_rules)} 条")
        return _added

    def _filter_false_positives(
            self, issues: list[dict[str, Any]], stage: str = "") -> list[dict[str, Any]]:
        """★PHASE17-C4：按 `file:type:method` 三元组过滤已知误报，并输出过滤计数。

        此前过滤只存在于 _run_detectors 内部且**完全静默**：
          1. detect_code_issues 在 _run_detectors 之后追加的全库检测器结果
             （dead_code / unused_imports / config_audit，占问题总量 87%）
             从未经过滤，假阳性库对它们完全无效；
          2. 过滤掉了多少条没有任何日志，运维无法确认规则是否生效。
        现抽为公共方法，两条产出路径统一调用，并记 DEBUG 计数日志。
        """
        if not issues:
            return []
        if not self._false_positive_rules:
            return issues
        _kept: list[dict[str, Any]] = []
        _dropped = 0
        for _issue in issues:
            _fp_key = (
                f"{os.path.basename(str(_issue.get('file', '')))}:"
                f"{_issue.get('type', '')}:{_issue.get('method', '')}"
            )
            if _fp_key in self._false_positive_rules:
                _dropped += 1
                continue
            _kept.append(_issue)
        if _dropped:
            _module_logger.debug(
                f"[假阳性过滤{('·' + stage) if stage else ''}] 过滤{_dropped}条"
                f"（规则库 {len(self._false_positive_rules)} 条，"
                f"剩余 {len(_kept)} 条）")
        return _kept

    def _m303_wire_verification_hub(self) -> bool:
        """★第303批 刀5：注册 applier 到 verification_learning_hub（复用 200→5 蒸馏通道）。

        此前 self_inspector **未注册 applier** ⇒ LLM 审查结论永远无法反哺规则引擎；
        `absorb_growth_rules` 虽已存在但无调用方，审查-修复-回灌闭环缺最后一公里。
        本方法把二者接上：蒸馏出 self_inspector 的规则时回调 absorb_growth_rules。
        """
        try:
            from nucleus.mnemosyne.verification_learning_hub import get_verification_learning_hub
            _hub = get_verification_learning_hub()
            _hub.register_applier("self_inspector", self.absorb_growth_rules,
                                  tag="self_inspector_absorb")
            # ★315批刀2-B：声明别名——code_learner 蒸馏出的规则也回流 self_inspector
            _hub.register_applier_alias("self_inspector", "code_learner")
            # ★316批刀4：hub organ 约定——growth 料写 organ="潜意识"，别名归位到已注册的
            #   cortex（QICA 吸收方），避免「需求料进了 hub 但永远无人吸收」的空接线。
            #   复用 315 刀2 别名机制，**禁止同名覆盖式注册**。
            _hub.register_applier_alias("cortex", "潜意识")
            self._m303_hub = _hub
            self._log("INFO", "[303刀5] self_inspector 已注册 hub applier（审查结论→规则回灌接通）")
            return True
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_m303_wire_verification_hub", level="debug")
            return False

    def report_issues_to_hub(self, issues: list[dict[str, Any]], max_items: int = 20) -> int:
        """★第303批 刀5：把审查发现以 origin="code_review" 记入 hub（让审查结论成为可蒸馏的料）。

        origin 字段为 301 批刀3 新增（本批复用）⇒ hub 可区分「审查发现」与常规验证学习条目，
        从而满足「hub 出现 origin=code_review 条目」的验收口径。
        """
        _hub = getattr(self, "_m303_hub", None)
        if _hub is None and not self._m303_wire_verification_hub():
            return 0
        _hub = getattr(self, "_m303_hub", None)
        if _hub is None:
            return 0
        _sent = 0
        try:
            for _i in (issues or [])[:max_items]:
                if not isinstance(_i, dict):
                    continue
                _hub.record(
                    organ="self_inspector",
                    task_type="code_review",
                    input_summary=str(_i.get("description") or _i.get("type", ""))[:200],
                    local_result=dict(issue_type=_i.get("type"), file=_i.get("file"),
                                      line=_i.get("line"), method=_i.get("method")),
                    confidence=0.5,
                    relevance_score=0.5,
                    needs_verification=True,
                    lesson="origin=code_review type=" + str(_i.get("type", "")),
                    origin="code_review",
                )
                _sent += 1
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::report_issues_to_hub", level="debug")
        return _sent

    def absorb_growth_rules(self, rules: list[dict[str, Any]]) -> int:
        """★P3-12修复：吸收验证学习枢纽蒸馏出的 code_issue_lesson 规则，
        把「问题类型→LLM 修复策略」沉淀进检测知识库，实现审查-修复-回灌自增强闭环。

        此前 code_issue_lesson 规则被 QICA 忽略（QICA 只消费 domain_knowledge/concept_correction），
        且 self_inspector 未注册 applier，导致 LLM 审查结论永远无法反哺规则引擎。
        """
        # ★331批刀1：吸收层四步计数 —— 逐层留痕，applied=0 必须能说出"断在哪一层"。
        _st = getattr(self, "_m331_absorb_stats", None)
        if not isinstance(_st, dict):
            _st = _m331_new_absorb_stats()
            self._m331_absorb_stats = _st
        if not rules:
            _m49471_emit_e = True
            _m49471_ie = None
            try:
                from nucleus.observability import noise_throttle as _m49471_nta
                if _m49471_nta.is_noise_throttle_on():
                    _g = self._m49471_noise_gate()
                    if _g is not None:
                        _m49471_emit_e, _m49471_ie = _g.hit(
                            ("absorb_empty",))
            except Exception as _e49471na:
                silent_exc(_e49471na, "self_inspector.absorb_noise.empty", level="debug")
            if _m49471_emit_e:
                _m49471_ce = (f" 累计={(_m49471_ie or {}).get('total', 1)}"
                              f" 抑制={(_m49471_ie or {}).get('suppressed', 0)}"
                              if isinstance(_m49471_ie, dict) and _m49471_ie else "")
                _module_logger.info(
                    "[331刀1][absorb] delivered=0 categorized=0 tier_checked=0 applied=0 "
                    "reason=%s%s", _st["reason"], _m49471_ce)
            return 0
        _st["delivered"] += len(rules)
        _absorbed = 0
        for _rule in rules:
            if not isinstance(_rule, dict):
                _st["reason"]["no_category_match"] += 1
                continue
            # 只消费 code_issue_lesson 类型（issue_type → fix_strategy）
            if _rule.get("type") not in _M331_ABSORB_CATEGORIES:
                _st["reason"]["no_category_match"] += 1
                continue
            _st["categorized"] += 1
            _issue_type = _rule.get("issue_type", "")
            _strategy = _rule.get("fix_strategy", "")
            if not _issue_type or not _strategy:
                # 类别命中，但条目本身没有可吸收的策略内容
                _st["reason"]["empty"] += 1
                continue
            # ★tier 档**不过滤**（`_m326_rule_tier` 只用于留痕，不参与判罚）；
            #   若将来引入 tier 门槛，需在此处累加 `tier_filtered` 并把
            #   `_st["tier_filters_active"]` 置 True —— 现在如实记 False。
            _st["tier_checked"] += 1
            # 仅当策略更具体（长度更长）或首次出现时才更新，避免被低质策略覆盖
            _existing = self._lesson_fix_strategies.get(_issue_type, "")
            if not _existing or len(_strategy) > len(_existing):
                self._lesson_fix_strategies[_issue_type] = _strategy
                _absorbed += 1
        _st["applied"] += _absorbed
        _m49471_emit_a = True
        _m49471_ia = None
        try:
            from nucleus.observability import noise_throttle as _m49471_nta2
            if _m49471_nta2.is_noise_throttle_on():
                _g2 = self._m49471_noise_gate()
                if _g2 is not None:
                    # ★493.492 LOG-03-02：key 只含稳定事件形状/原因键，不含累计计数
                    _m49471_emit_a, _m49471_ia = _g2.hit(
                        ("absorb", _m49492_absorb_shape(rules),
                         tuple(sorted((_st.get("reason") or {}).keys())),
                         bool(_st.get("tier_filters_active"))))
        except Exception as _e49471na2:
            silent_exc(_e49471na2, "self_inspector.absorb_noise.main", level="debug")
        if _m49471_emit_a:
            _m49471_ca = (f" 累计={(_m49471_ia or {}).get('total', 1)}"
                          f" 抑制={(_m49471_ia or {}).get('suppressed', 0)}"
                          if isinstance(_m49471_ia, dict) and _m49471_ia else "")
            _module_logger.info(
                "[331刀1][absorb] delivered=%d categorized=%d tier_checked=%d applied=%d "
                "reason=%s tier_filters_active=%s%s",
                _st["delivered"], _st["categorized"], _st["tier_checked"], _st["applied"],
                _st["reason"], _st["tier_filters_active"], _m49471_ca)
        return _absorbed

    def _m49471_noise_gate(self):
        try:
            from nucleus.observability.noise_throttle import NoiseGate as _NG
            _g = getattr(self, "_m49471_noise_gate_obj", None)
            if not isinstance(_g, _NG):
                _g = _NG()
                self._m49471_noise_gate_obj = _g
            return _g
        except Exception as _e:
            silent_exc(_e, "self_inspector._m49471_noise_gate", level="debug")
            return None

    def m49471_noise_stats(self) -> dict:
        _g = getattr(self, "_m49471_noise_gate_obj", None)
        return _g.stats() if _g is not None else {"keys": 0, "total": 0,
                                                   "suppressed": 0, "items": {}}

    # ========== 配置加载 ==========
    def _load_config(self):
        """从config加载自我审视配置"""
        try:
            import config
            cfg = getattr(config, 'SELF_AWARENESS_CONFIG', {})
            self._enabled = cfg.get("enabled", True)
            self._project_root = cfg.get("project_root", "")
            # 防御：如果路径不存在，尝试自动纠正（修正 os.path.dirname 层数问题）
            if self._project_root and not os.path.exists(self._project_root):
                _fallback = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if os.path.exists(_fallback):
                    _module_logger.warning(f"[SelfInspector] 配置路径无效({self._project_root})，自动修正为: {_fallback}")
                    self._project_root = _fallback
            # ★PHASE14：只在项目根目录**发生变化**时才打日志。
            #   原实现每次 _load_config 都无条件打一条，2h33m 里重复了 39 次，
            #   内容一字不差。这类「初始化常量」日志打一次就够了。
            _root_now = self._project_root or "__NOT_SET__"
            if _root_now != getattr(self, "_last_logged_root", None):
                if self._project_root:
                    _module_logger.info(
                        f"[SelfInspector] 项目根目录: {self._project_root}")
                else:
                    _module_logger.info(
                        "[SelfInspector] 项目根目录未配置，将自动检测")
                self._last_logged_root = _root_now
            self._allowed_extensions = cfg.get("allowed_extensions", self._allowed_extensions)
            self._excluded_dirs = cfg.get("excluded_dirs", self._excluded_dirs)
            self._excluded_files = cfg.get("excluded_files", self._excluded_files)
            self._privacy_levels = cfg.get("privacy_levels", {})
        except Exception as e:
            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")
    def set_info_field(self, info_field):
        """由 main.py 注入 info_field，用于获取框架实际运行状态"""
        self._info_field = info_field
    # ========== 项目结构扫描 ==========

    def _should_exclude(self, name: str, is_dir: bool = False) -> bool:
        """判断文件或目录是否应该被排除"""
        if is_dir:
            return name in self._excluded_dirs or name.startswith(".")

        for pattern in self._excluded_files:
            if pattern.startswith("*") and name.endswith(pattern[1:]):
                return True
            if name == pattern:
                return True
        return False

    def _scan_directory(self, root: str, depth: int = 0, max_depth: int = 3) -> dict[str, Any]:
        """扫描目录结构，返回树形结构"""
        if depth > max_depth:
            return {"name": os.path.basename(root), "type": "dir", "truncated": True}

        result = {
            "name": os.path.basename(root),
            "type": "dir",
            "children": [],
        }

        try:
            entries = sorted(os.listdir(root))
        except PermissionError as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::_scan_directory.1181", level="debug")
            return result

        for entry in entries:
            full_path = os.path.join(root, entry)

            if self._should_exclude(entry, is_dir=os.path.isdir(full_path)):
                continue

            if os.path.isdir(full_path):
                child = self._scan_directory(full_path, depth + 1, max_depth)
                if child.get("children") or not child.get("truncated"):
                    result["children"].append(child)
            elif os.path.isfile(full_path):
                ext = os.path.splitext(entry)[1].lower()
                if ext in self._allowed_extensions:
                    try:
                        size = os.path.getsize(full_path)
                    except Exception as _e170:
                        silent_exc(_e170, where="nucleus/self_inspector.py::_scan_directory.1199", level="debug")
                        size = 0
                    result["children"].append({
                        "name": entry,
                        "type": "file",
                        "ext": ext,
                        "size": size,
                    })

        return result

    # ========== 器官信息收集 ==========

    def _get_organ_categories(self) -> dict[str, list[str]]:
        """
        从实际项目目录结构扫描器官分类。
        不依赖任何人工维护的列表——直接读取 organs/ 目录，
        自动发现所有器官文件。
        
        目录到系统名称的映射是框架约定，属于底层逻辑。
        器官文件的增减会自动反映在统计结果中。
        """
        # 目录名→系统名 的固定映射（框架约定，属于底层逻辑）
        dir_to_system = {
            "brain": "大脑系统",
            "body": "核心脏器",
            "senses": "感知系统",
            "motor": "运动系统",
            "identity": "身份系统",
            "immune": "免疫系统",
            "endocrine": "内分泌系统",
            "genetic": "遗传系统",
            "core": "核心支撑",
        }

        result = {}

        # 确定 organs 目录的绝对路径
        try:
            project_root = self._project_root or ""
            if not project_root:
                import sys
                project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if project_root not in sys.path:
                    sys.path.insert(0, project_root)

            organs_dir = os.path.join(project_root, "organs")

            if not os.path.isdir(organs_dir):
                raise FileNotFoundError(f"organs目录不存在: {organs_dir}")

            # 遍历 organs/ 下的每个子目录
            for dir_name in os.listdir(organs_dir):
                dir_path = os.path.join(organs_dir, dir_name)

                # 跳过非目录、隐藏目录、视觉引擎目录
                if not os.path.isdir(dir_path):
                    continue
                if dir_name.startswith((".", "_")):
                    continue
                if dir_name == "visual_engines":
                    continue

                # 获取系统名称
                system_name = dir_to_system.get(dir_name, dir_name)

                # 扫描该目录下的 .py 器官文件
                organ_files = []
                for file_name in sorted(os.listdir(dir_path)):
                    if file_name.endswith(".py") and not file_name.startswith("_"):
                        # 去掉 .py 后缀得到器官类名
                        organ_name = file_name[:-3]
                        organ_files.append(organ_name)

                if organ_files:
                    result[system_name] = organ_files
            # 扫描特殊位置的器官（不在 organs/ 目录下）
            special_organs = {
                os.path.join(project_root, "nucleus", "qica"): "大脑系统",
            }
            for special_dir, system_name in special_organs.items():
                if os.path.isdir(special_dir):
                    for file_name in sorted(os.listdir(special_dir)):
                        if file_name.endswith(".py") and not file_name.startswith("_"):
                            organ_name = file_name[:-3]
                            if system_name not in result:
                                result[system_name] = []
                            if organ_name not in result[system_name]:
                                result[system_name].append(organ_name)

            return result

        except Exception as _e170:
            # 扫描失败时降级：尝试从config读取
            silent_exc(_e170, where="nucleus/self_inspector.py::_get_organ_categories.1291", level="debug")
            try:
                import config
                return {
                    "大脑系统": getattr(config, 'ORGANS_BRAIN', []),
                    "核心脏器": getattr(config, 'ORGANS_BODY', []),
                    "感知系统": getattr(config, 'ORGANS_SENSES', []),
                    "运动系统": getattr(config, 'ORGANS_MOTOR', []),
                    "身份系统": getattr(config, 'ORGANS_IDENTITY', []),
                    "免疫系统": getattr(config, 'ORGANS_IMMUNE', []),
                    "内分泌系统": getattr(config, 'ORGANS_ENDOCRINE', []),
                    "遗传系统": getattr(config, 'ORGANS_GENETIC', []),
                    "核心支撑": getattr(config, 'ORGANS_CORE', []),
                }
            except Exception as _e170:
                silent_exc(_e170, where="nucleus/self_inspector.py::_get_organ_categories.1306", level="debug")
                return {}
    def _get_organ_count(self) -> int:
        """获取器官总数"""
        categories = self._get_organ_categories()
        total = 0
        for organs in categories.values():
            total += len(organs)
        return total
    # ========== 代码解析 ==========
    def parse_methods(self, file_path: str) -> list[dict[str, Any]]:
        """公开封装 _parse_methods，供代码学习调用（规则14）"""
        return self._parse_methods(file_path)

    def _parse_methods(self, file_path: str) -> list[dict[str, Any]]:
        """★493.378 刀1：单次 AST 解析索引全部 def（含类方法/模块函数/嵌套 async），
        每个 def 仅一条记录；嵌套用完整词法作用域链限定名；直接名无需额外条目（lookup 兼容）。"""
        methods = []
        try:
            tree, content = _m378_get_tree(file_path)
            if tree is None or content is None:
                with open(file_path, encoding="utf-8-sig") as f:
                    content = f.read()
                tree = ast.parse(content, filename="<self_inspector._parse_methods>")
            def _walk(node, scope):
                for ch in ast.iter_child_nodes(node):
                    if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        nm = ch.name
                        if nm.startswith("__") and nm != "__init__":
                            continue
                        qual = ".".join(scope + [nm]) if scope else nm
                        try:
                            _raw_args = ast.get_source_segment(content, ch.args) or ""
                        except Exception as _e378a:
                            silent_exc(_e378a, "self_inspector._parse_methods.args378", level="debug")
                            _raw_args = ""
                        if _raw_args.startswith("(") and _raw_args.endswith(")"):
                            _raw_args = _raw_args[1:-1]
                        _args = _raw_args.replace("self, ", "").replace("self", "")
                        try:
                            _doc_full = ast.get_docstring(ch) or ""
                            _doc_first = _doc_full.strip().splitlines()[0][:100] if _doc_full.strip() else ""
                        except Exception as _e378d:
                            silent_exc(_e378d, "self_inspector._parse_methods.doc378", level="debug")
                            _doc_first = ""
                        methods.append({
                            "name": qual,
                            "args": _args,
                            "doc": _doc_first,
                            "line_number": int(ch.lineno),
                            "direct_name": nm,
                        })
                        _walk(ch, scope + [nm])
                    elif isinstance(ch, ast.ClassDef):
                        _walk(ch, scope)
                    else:
                        _walk(ch, scope)
            _walk(tree, [])
        except Exception as e:
            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")
        return methods

    def _read_method_body(self, file_path: str, start_line: int,
                          method_name: str = "") -> str | None:
        """
        读取指定方法的方法体代码。
        ★v23.0重构：使用ast模块精准识别方法边界，修复缩进误判导致的行数虚高。

        从方法定义的下一行开始读取，直到方法定义的end_lineno。
        自动跳过文档字符串。

        Args:
            method_name: ★PHASE12补丁（2026-09-07）新增的可选参数，
                用于行号匹配失败时按方法名兜底定位。不传则完全保持原行为。
        """
        try:
            import ast

            # ★v23.0修复：使用AST缓存，避免每个方法重复解析整个文件
            _file_mtime = os.path.getmtime(file_path)
            if file_path in self._ast_cache:
                _cached_mtime, _cached_tree = self._ast_cache[file_path]
                if _cached_mtime == _file_mtime:
                    tree = _cached_tree
                    content = self._ast_content_cache.get(file_path, "")
                else:
                    with open(file_path, encoding="utf-8-sig") as f:
                        content = f.read()
                    tree = ast.parse(content, filename="<llm-patch>")
                    self._ast_cache[file_path] = (_file_mtime, tree)
                    self._ast_content_cache[file_path] = content
            else:
                with open(file_path, encoding="utf-8-sig") as f:
                    content = f.read()
                tree = ast.parse(content, filename="<llm-patch>")
                self._ast_cache[file_path] = (_file_mtime, tree)
                if not hasattr(self, '_ast_content_cache'):
                    self._ast_content_cache = {}
                self._ast_content_cache[file_path] = content

            # 缓存容量保护
            if len(self._ast_cache) > self._ast_cache_max:
                _oldest = next(iter(self._ast_cache.keys()))
                del self._ast_cache[_oldest]
                if hasattr(self, '_ast_content_cache') and _oldest in self._ast_content_cache:
                    del self._ast_content_cache[_oldest]
                # ★PHASE14：索引与 AST 缓存同生命周期，必须一起淘汰，
                #   否则 _ast_fn_index 会随扫描文件数无限增长（内存泄漏）。
                if not hasattr(self, '_ast_fn_index'):
                    self._ast_fn_index = {}
                self._ast_fn_index.pop(_oldest, None)
                if not hasattr(self, '_ast_lines_cache'):
                    self._ast_lines_cache = {}
                self._ast_lines_cache.pop(_oldest, None)

            target_node = None

            # ★PHASE14：先取（或建）方法索引，把「全树遍历」从每次调用降为每文件一次。
            _idx_entry = self._ast_fn_index.get(file_path)
            if _idx_entry is None or _idx_entry[0] != _file_mtime:
                _by_line: dict[int, Any] = {}
                _by_name: dict[str, list] = {}
                for _n in ast.walk(tree):
                    if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        # setdefault：同名方法（重载/嵌套）保留首个，
                        # 与旧逻辑「取行号最接近者」不同的分支另行处理
                        _by_line.setdefault(_n.lineno, _n)
                        _by_name.setdefault(_n.name, []).append(_n)
                _idx_entry = (_file_mtime, _by_line, _by_name)
                self._ast_fn_index[file_path] = _idx_entry
            _by_line, _by_name = _idx_entry[1], _idx_entry[2]

            # O(1) 精确命中
            target_node = _by_line.get(start_line)
            # ★主线第75批 T3：精确命中须计入统计（此前漏记 → 精确匹配率恒为 0%）
            if target_node is not None:
                _body_loc_tick("exact", 0)

            # ★PHASE14：偏移试探。实测偏移分布——偏移 +1 占 23283 次、
            #   +2 占 1390 次，即**几乎全部是 +1/+2**，属于系统性偏差而非随机噪声。
            #   先做常数次 O(1) 试探，命中就直接返回，省掉整棵树遍历。
            #   安全约束：若调用方给了 method_name，则候选必须同名才算命中，
            #   避免「上一方法恰好结束在 start_line+1」导致张冠李戴。
            if target_node is None:
                for _delta in (1, 2, -1, -2, 3, -3):
                    _cand = _by_line.get(start_line + _delta)
                    if _cand is not None and (
                            not method_name or _cand.name == method_name):
                        target_node = _cand
                        # ★主线第75批 T3：±1 行偏移属装饰器/解析 off-by-one，计为精确命中；
                        #   |偏移|≥2 才计为偏移试探（实测 +1/+2 占 99.8%，精确率将显著回升）
                        if abs(_delta) <= 1:
                            _body_loc_tick("exact", _cand.lineno - start_line)
                        else:
                            _body_loc_tick("offset_probe", _cand.lineno - start_line)
                        break

            # ★PHASE12-P1-2扩展（2026-09-07）：行号匹配失败时按方法名兜底。
            #   全项目实测：_parse_methods 用正则解析出的 line_number 与 AST 的
            #   def 行号存在系统性 off-by-one（多指向装饰器行 / 解析偏移），
            #   60 个文件抽样 1063 个方法中**仅 39.8%** 行号能精确命中 AST，
            #   其余 60.2% 一律走到 `return None` → 代码片段取不到
            #   → 本地规则与 LLM 通道双双不触发
            #   → 这正是日志里「6个因缺少organ/method无法定位代码而跳过，占100%」的真凶。
            #   兜底策略：同名方法中取行号最接近的一个（偏差通常 ≤3 行），
            #   既修正 off-by-one，又不会跨方法误配。原逻辑完全保留（★叠加非替换）。
            # 最后的兜底：按方法名在索引中查找（索引已是 O(1) 取桶，
            #   只在同名多实现时才做一次 min，代价远小于全树 walk）
            if target_node is None and method_name:
                _candidates = _by_name.get(method_name) or []
                if not _candidates:
                    # ★主线第75批 T3：精确方法名未命中时放宽到前缀/包含匹配
                    #   （调用方常传截断/带修饰的方法名，如 _do_x vs _do_x_impl）
                    _prefix_hits = [
                        _ns for _nm, _ns in _by_name.items()
                        if _nm.startswith(method_name) or method_name.startswith(_nm)
                    ]
                    _candidates = [n for _ns in _prefix_hits for n in _ns]
                if _candidates:
                    if len(_candidates) == 1:
                        target_node = _candidates[0]
                    else:
                        target_node = min(_candidates,
                                          key=lambda n: abs(n.lineno - start_line))
                    # ★PHASE14：逐条 DEBUG 改为聚合计数。
                    #   这一条在 2h33m 里打了 24673 次，占 self_inspector 日志的 99.8%。
                    _body_loc_tick("fallback", target_node.lineno - start_line)
                    # ★关键：后续 body_start_idx / 文档字符串判断都以 start_line 为基准，
                    #   命中节点行号与之不一致时必须以 AST 真实行号为准，
                    #   否则会把上一行（多为装饰器）当成方法体首行。
                    start_line = target_node.lineno

            if target_node is None:
                return None

            # ★PHASE14：行列表缓存（按 mtime 失效）。
            #   原实现每次调用都 content.split('\n')，对 PulseLiver 这类
            #   170KB / 数千行的文件等于每次重建一个大列表，实测它才是
            #   _read_method_body 的主要耗时项（比 AST 遍历更贵）。
            _lines_entry = self._ast_lines_cache.get(file_path)
            if _lines_entry is not None and _lines_entry[0] == _file_mtime:
                lines = _lines_entry[1]
            else:
                lines = content.split('\n')
                self._ast_lines_cache[file_path] = (_file_mtime, lines)
            # 方法体开始行：函数定义的下一行（1-based -> 0-based索引为 start_line）
            body_start_idx = start_line
            # 方法体结束行：AST提供的end_lineno（1-based），转为0-based索引
            body_end_idx = target_node.end_lineno

            # 跳过文档字符串：找到第一个实际代码语句的行号
            first_stmt_lineno = target_node.body[0].lineno if target_node.body else None
            if first_stmt_lineno and first_stmt_lineno > start_line:
                # 如果第一条语句不是文档字符串，直接使用
                # 如果第一条语句是文档字符串，AST会自动跳过吗？不会，我们需要手动判断
                _first_node = target_node.body[0]
                if isinstance(_first_node, ast.Expr) and isinstance(_first_node.value, ast.Constant) and isinstance(_first_node.value.value, str):
                    # 是文档字符串，从文档字符串结束的下一行开始
                    body_start_idx = _first_node.end_lineno
                else:
                    body_start_idx = first_stmt_lineno - 1  # 转为0-based

            # 提取方法体行
            body_lines = []
            for i in range(body_start_idx, body_end_idx):
                if i < len(lines):
                    body_lines.append(lines[i])

            if body_lines:
                # ★v25.2修复(2026-09-04): 不使用.strip()，它会破坏首行缩进，
                # 导致textwrap.dedent()无法正确处理。改为：
                # 1. 去除首尾空行
                # 2. 保留非空行的原始缩进
                # 3. 确保缩进一致性（所有非空行有相同的最小缩进）
                while body_lines and not body_lines[0].strip():
                    body_lines.pop(0)
                while body_lines and not body_lines[-1].strip():
                    body_lines.pop()
                if body_lines:
                    return "\n".join(body_lines)
            return None

        except Exception as _e170:
            # AST解析失败时，回退到旧的缩进检测方法
            silent_exc(_e170, where="nucleus/self_inspector.py::_read_method_body.1568", level="debug")
            return self._read_method_body_fallback(file_path, start_line)

    def _read_method_body_fallback(self, file_path: str, start_line: int) -> str | None:
        """
        ★v23.0新增：旧的缩进检测方法，作为AST失败时的回退。
        """
        try:
            with open(file_path, encoding="utf-8-sig") as f:
                lines = f.readlines()

            if start_line >= len(lines):
                return None

            def_line = lines[start_line - 1] if start_line > 0 else ""
            def_indent = len(def_line) - len(def_line.lstrip())

            body_lines = []
            in_docstring = False
            docstring_delimiter = None
            started_body = False

            for i in range(start_line, len(lines)):
                line = lines[i]
                stripped = line.strip()

                if not stripped and not started_body:
                    continue

                current_indent = len(line) - len(line.lstrip())

                if not started_body and (stripped.startswith(('"""', "'''"))):
                    in_docstring = True
                    docstring_delimiter = stripped[:3]
                    if stripped.count(docstring_delimiter) >= 2 and len(stripped) > 3:
                        in_docstring = False
                    continue

                if in_docstring:
                    if docstring_delimiter and docstring_delimiter in stripped:
                        in_docstring = False
                    continue

                if stripped and current_indent <= def_indent and started_body:
                    break

                if not in_docstring and stripped:
                    started_body = True
                    body_lines.append(line)
                elif started_body:
                    body_lines.append(line)

            if body_lines:
                # ★T-115a 防御保险丝：切片长度 > 2×(至下一顶层 def 距离) 即视为失控切片，
                #   直接丢弃（BOM/编码异常会令缩进误判，fallback 一路吃到文件末尾）。
                _next_def_line = None
                for _j in range(start_line + 1, len(lines)):
                    _s = lines[_j].strip()
                    if _s.startswith(("def ", "class ", "async def ")) \
                            and (len(lines[_j]) - len(lines[_j].lstrip())) == 0:
                        _next_def_line = _j + 1
                        break
                if _next_def_line is not None:
                    _expected = _next_def_line - start_line
                    if len(body_lines) > 2 * _expected:
                        self._log(LogLevel.DEBUG,
                                  f"T-115a: fallback 切片失控(len={len(body_lines)}>2×{_expected})，丢弃")
                        return None
                return "".join(body_lines).strip()
            return None

        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_read_method_body_fallback L988", level="debug")
            return None
    def _analyze_method_calls(self, file_path: str, method_name: str,
                               start_line: int) -> list[str]:
        """
        分析方法体内部调用的其他方法名。
        
        通过正则匹配方法体中的 self.xxx() 调用模式，
        提取被调用的方法名列表，用于建立代码知识之间的关联。
        
        Args:
            file_path: .py文件的绝对路径
            method_name: 当前方法名
            start_line: 方法定义所在行号（1-based）
        
        Returns:
            被调用的方法名列表（去重）
        """
        body = self._read_method_body(file_path, start_line, method_name=method_name)
        if not body:
            return []

        called_methods = set()

        # ★FIX(代码学习正确性): 剥离注释行与字符串字面量，避免把注释/字符串中的伪代码当真实调用
        _body_clean = []
        for _line in body.split('\n'):
            _line = _line.split('#', 1)[0]
            _body_clean.append(_line)
        body = '\n'.join(_body_clean)
        body = re.sub(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'', ' ', body)
        body = re.sub(r'"([^"\\]|\\.)*"|\'([^\'\\]|\\.)*\'', ' ', body)

        # 匹配 self.xxx( 调用模式
        self_call_pattern = re.compile(r'self\.(\w+)\s*\(')
        for match in self_call_pattern.finditer(body):
            called = match.group(1)
            # 排除当前方法自身（递归调用）
            if called != method_name:
                called_methods.add(called)

        # 匹配 cls.xxx( 或首字母大写类名.xxx( 静态/类方法调用（排除 dict/str/json/os 等外部模块污染）
        class_call_pattern = re.compile(r'(?:cls|[A-Z]\w*)\.(\w+)\s*\(')
        for match in class_call_pattern.finditer(body):
            called = match.group(1)
            if called != method_name and not called.startswith('_'):
                called_methods.add(called)

        return sorted(called_methods)

    def _build_call_chain(self, file_path: str, method_name: str,
                          start_line: int, depth: int = 0,
                          max_depth: int = 3, visited: set | None = None) -> dict[str, Any]:
        """★第二阶段：构建完整调用链（递归分析被调用方法的调用）。

        Args:
            file_path: 文件路径
            method_name: 起始方法名
            start_line: 起始方法行号
            depth: 当前递归深度
            max_depth: 最大递归深度（防止无限循环）
            visited: 已访问的方法集合（防止循环调用）

        Returns:
            调用链字典 {method, calls: [{method, calls: [...]}]}
        """
        if visited is None:
            visited = set()
        if depth >= max_depth or method_name in visited:
            return {"method": method_name, "calls": [], "truncated": depth >= max_depth}

        visited.add(method_name)
        direct_calls = self._analyze_method_calls(file_path, method_name, start_line)

        # 解析文件中的所有方法，查找被调用方法的行号
        all_methods = {}
        try:
            classes = self._parse_classes(file_path)
            for cls in classes:
                for m in cls.get("methods", []):
                    all_methods[m["name"]] = m.get("line_number", 0)
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:987", level="debug")

        call_chain = []
        for called in direct_calls:
            called_line = all_methods.get(called, 0)
            if called_line > 0:
                sub_chain = self._build_call_chain(
                    file_path, called, called_line, depth + 1, max_depth, visited.copy()
                )
                call_chain.append(sub_chain)
            else:
                call_chain.append({"method": called, "calls": [], "external": True})

        return {"method": method_name, "calls": call_chain}

    def _find_callers(self, file_path: str, target_method: str) -> list[str]:
        """★第二阶段：查找哪些方法调用了目标方法（反向调用分析）。

        Args:
            file_path: 文件路径
            target_method: 目标方法名

        Returns:
            调用者方法名列表
        """
        callers = set()
        try:
            classes = self._parse_classes(file_path)
            for cls in classes:
                for method in cls.get("methods", []):
                    mname = method["name"]
                    if mname == target_method:
                        continue
                    mline = method.get("line_number", 0)
                    if mline > 0:
                        calls = self._analyze_method_calls(file_path, mname, mline)
                        if target_method in calls:
                            callers.add(mname)
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1026", level="debug")
        return sorted(callers)

    # ================================================================ 379刀1
    #: ★379刀1（DJ4-05）：脉冲语义通道 —— 发布函数名（只认这两类入口）。
    _M379_PUBLISH_FUNCS = ("tap_publish", "publish", "publish_async")

    #: 扫描范围（按目录；`tmp/` `.bak*` 与测试件排除，避免把测试桩算成在役发布点）。
    _M379_SCAN_DIRS = ("nucleus", "organs", "functions", "base", "soma",
                       "somatics", "utils", "hardware")

    @staticmethod
    def _m379_iter_py_files(root: str):
        """遍历扫描范围内的 .py（跳过 __pycache__ 与 .bak*；tests 不在范围内）。"""
        import os as _os
        for _d in ("nucleus", "organs", "functions", "base", "soma",
                   "somatics", "utils", "hardware"):
            _base = _os.path.join(root, _d)
            if not _os.path.isdir(_base):
                continue
            for _dp, _dn, _fn in _os.walk(_base):
                _dn[:] = [x for x in _dn
                          if x != "__pycache__" and not x.startswith(".bak")]
                for _f in _fn:
                    if _f.endswith(".py"):
                        yield _os.path.join(_dp, _f)

    def _m379_scan_publish_sites(self, root: str) -> list:
        """扫出**发布点**：{file, method, lineno, event, callee}。

        只认两种形态（其余一律不算，避免把 `bus.publish` 的别的对象误收）：
          · `tap_publish("x.y", …)`            —— 旁路入口
          · `xxx_bus.publish("x.y", …)` / `get_event_bus().publish("x.y", …)`
        事件名取**第一个位置参数的字面量**；非字面量（变量/常量引用）记为 `<dynamic>`。
        """
        import ast as _ast
        _out = []
        for _p in self._m379_iter_py_files(root):
            try:
                _src = io.open(_p, encoding="utf-8", errors="ignore").read()  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
                _tree = _ast.parse(_src, filename="<self_inspector._m379_scan_publish_sites>")
            except (OSError, SyntaxError) as _e:
                silent_exc(_e, "self_inspector.py:_m379_scan_publish_sites parse",
                           level="debug")
                continue
            for _node in _ast.walk(_tree):
                if not isinstance(_node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                    continue
                for _c in _ast.walk(_node):
                    if not isinstance(_c, _ast.Call):
                        continue
                    _name = ""
                    _fn = _c.func
                    if isinstance(_fn, _ast.Name):
                        _name = _fn.id
                    elif isinstance(_fn, _ast.Attribute):
                        _name = _fn.attr
                    if _name not in self._M379_PUBLISH_FUNCS:
                        continue
                    # ★379刀1：两种入口的形态都收紧，避免把"同名方法"算成在役发布点。
                    #   `tap_publish` 是**模块级函数** ⇒ 只认裸调用（`registry.tap_publish` 不算）；
                    #   `publish` 太泛 ⇒ 只认 receiver 明确是 bus 的形态。
                    _recv = _fn.value if isinstance(_fn, _ast.Attribute) else None
                    if _name == "tap_publish":
                        if not isinstance(_fn, _ast.Name):
                            continue
                    else:
                        _rt = ""
                        if isinstance(_recv, _ast.Name):
                            _rt = _recv.id.lower()
                        elif isinstance(_recv, _ast.Call):
                            _rt = "bus"
                        if "bus" not in _rt:
                            continue
                    _ev = "<dynamic>"
                    if _c.args and isinstance(_c.args[0], _ast.Constant) \
                            and isinstance(_c.args[0].value, str):
                        _ev = _c.args[0].value
                    _out.append({
                        "file": os.path.relpath(_p, root).replace("\\", "/"),
                        "method": _node.name,
                        "lineno": int(getattr(_c, "lineno", 0)),
                        "event": _ev,
                        "callee": _name,
                    })
        _out.sort(key=lambda x: (x["file"], x["lineno"]))
        return _out

    def _m379_reverse_callers(self, root: str, sites: list) -> dict:
        """按**函数名**做跨文件反向引用：{method: [调用它的 method…]}。

        口径收窄（与 344 条"删后新孤儿"同思路）：只认 `Name(` / `.name(` 形态，
        不做类型推断 —— 同名函数可能被误认，故只在报告里标 `name_based=True`，
        **不据此判死**（本通道只做可视化/适配度，不参与任何删除或拦截）。
        """
        import ast as _ast
        _targets = {s["method"] for s in sites}
        _callers: dict = {}
        for _p in self._m379_iter_py_files(root):
            try:
                _tree = _ast.parse(io.open(_p, encoding="utf-8",  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
                                           errors="ignore").read(), filename="<self_inspector._m379_reverse_callers>")
            except (OSError, SyntaxError) as _e:
                silent_exc(_e, "self_inspector.py:_m379_reverse_callers parse",
                           level="debug")
                continue
            for _node in _ast.walk(_tree):
                if not isinstance(_node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                    continue
                for _c in _ast.walk(_node):
                    if not isinstance(_c, _ast.Call):
                        continue
                    _fn = _c.func
                    _nm = _fn.id if isinstance(_fn, _ast.Name) else (
                        _fn.attr if isinstance(_fn, _ast.Attribute) else "")
                    if _nm in _targets and _nm != _node.name:
                        _callers.setdefault(_nm, set()).add(_node.name)
            # 同一文件的方法名可能跨类重复，故只按"函数名"聚合，不保证唯一
        return {k: sorted(v) for k, v in _callers.items()}

    def _build_pulse_call_chain(self, root: str | None = None,
                                out_path: str | None = None,
                                write: bool = False) -> dict:
        """★379刀1（DJ4-05）：**脉冲语义调用链**（独立通道，不改 AST 主路径）。

        Args:
            root: 项目根（默认本文件上两级）
            out_path: 输出路径（默认 `data/reports/pulse_call_chain.json`）
            write: True 才落盘（默认只算不写 —— 便于单测/隔离验证）

        Returns:
            dict: {schema, root, generated_at, sites, chains, stats}
              · sites  —— 每个发布点的 {file, method, lineno, event, callee}
              · chains —— 每个发布点 + 其**上游调用方**（跨文件按函数名反查）
              · stats  —— total_sites / with_upstream / coverage_pct / dynamic_events
        """
        import time as _time
        _root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _sites = self._m379_scan_publish_sites(_root)
        _rev = self._m379_reverse_callers(_root, _sites)
        _chains = []
        _with_up = 0
        for _s in _sites:
            _up = _rev.get(_s["method"]) or []
            if _up:
                _with_up += 1
            _chains.append({
                "event": _s["event"],
                "publisher": {"file": _s["file"], "method": _s["method"],
                              "lineno": _s["lineno"], "callee": _s["callee"]},
                "upstream": _up,
                "upstream_basis": "name_based",
            })
        _tot = len(_sites)
        _rep = {
            "schema": "pulse_call_chain/379.v1",
            "root": _root,
            "generated_at": _time.time(),
            "sites": _sites,
            "chains": _chains,
            "stats": {
                "total_sites": _tot,
                "with_upstream": _with_up,
                "coverage_pct": round(_with_up * 100.0 / _tot, 2) if _tot else 0.0,
                "dynamic_events": sum(1 for _s in _sites if _s["event"] == "<dynamic>"),
                "distinct_events": len({_s["event"] for _s in _sites}),
            },
        }
        if write:
            _out = out_path or os.path.join(_root, "data", "reports",
                                            "pulse_call_chain.json")
            try:
                os.makedirs(os.path.dirname(_out), exist_ok=True)
                import json as _json
                with io.open(_out, "w", encoding="utf-8", newline="\n") as _f:
                    _json.dump(_rep, _f, ensure_ascii=False, indent=2)
                _rep["written"] = _out
            except OSError as _e:
                silent_exc(_e, "self_inspector.py:_build_pulse_call_chain write",
                           level="warning")
                _rep["written"] = ""
        return _rep

    @staticmethod
    def _m379_merge_with_ast_chain(ast_chain: dict | None,
                                   pulse_chain: dict | None) -> dict:
        """把 AST 链与脉冲链**合并去重**（按 (file, method) 键；AST 优先保留细节）。

        只合并不改写：AST 链原样放进 `ast` 子树，脉冲链放进 `pulse` 子树，
        `merged` 给出并集键列表 —— 谁缺了哪一半一眼可见（这就是"适配度"的分子）。
        """
        _ast_methods = set()
        _pulse_methods = set()
        try:
            for _c in (ast_chain or {}).get("calls") or []:
                if isinstance(_c, dict) and _c.get("method"):
                    _ast_methods.add(str(_c["method"]))
        except Exception as _e:
            silent_exc(_e, "self_inspector.py:_m379_merge_with_ast_chain ast",
                       level="debug")
        try:
            for _c in (pulse_chain or {}).get("chains") or []:
                _m = (_c.get("publisher") or {}).get("method")
                if _m:
                    _pulse_methods.add(str(_m))
        except Exception as _e:
            silent_exc(_e, "self_inspector.py:_m379_merge_with_ast_chain pulse",
                       level="debug")
        return {
            "ast": ast_chain or {},
            "pulse": pulse_chain or {},
            "ast_methods": sorted(_ast_methods),
            "pulse_methods": sorted(_pulse_methods),
            "merged_methods": sorted(_ast_methods | _pulse_methods),
            "dup_removed": sorted(_ast_methods & _pulse_methods),
        }

    def _get_class_context(self, file_path: str, class_name: str) -> dict[str, Any]:
        """★第二阶段：获取类上下文信息（基类、属性、其他方法）。

        Args:
            file_path: 文件路径
            class_name: 类名

        Returns:
            类上下文字典
        """
        try:
            classes = self._parse_classes(file_path)
            for cls in classes:
                if cls["name"] == class_name:
                    methods = cls.get("methods", [])
                    return {
                        "class_name": class_name,
                        "base_class": cls.get("base_class", ""),
                        "method_count": len(methods),
                        "methods": [m["name"] for m in methods],
                        "doc": cls.get("doc", ""),
                    }
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1052", level="debug")
        return {"class_name": class_name, "error": "class not found"}

    # ===== ★PHASE12-P1-2扩展：全项目类索引（get_method_body 的兜底数据源）=====

    def _build_project_class_index(self) -> dict[str, dict[str, Any]]:
        """扫描全项目（不止 organs/）建立「类名 → 文件 + 方法」索引。

        为什么需要它：
            _scan_all_organs() 的语义是「器官」，只扫 organs/ 目录。
            但自主进化发现的问题大量位于 nucleus/（250 个类）、functions/、
            base/、main.py 等核心模块，这些位置 get_method_body 一律返回 None，
            导致代码片段取不到、本地规则与 LLM 通道双双不触发。
            实测覆盖率仅 36.4%（150/412 类），本索引把覆盖率补到 100%。

        性能与稳定性约束（★分级质量保障）：
            - 结果缓存到 self._project_class_index，只在首次 miss 时构建一次，
              后续直接命中缓存，不会每轮进化都全项目扫一遍。
            - 构建过程整体 try 包裹：任何解析失败只跳过该文件，不影响整体。
            - 排除 venv/.git/logs/data/backups/models 等无关目录，控制扫描规模。
        """
        index: dict[str, dict[str, Any]] = {}
        _module_index: dict[str, list[str]] = {}
        _module_funcs: dict[str, list[dict[str, Any]]] = {}
        _module_files: dict[str, str] = {}
        try:
            project_root = self._project_root or os.path.dirname(
                os.path.dirname(os.path.abspath(__file__)))
            _fallback_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if not os.path.isdir(project_root) and os.path.isdir(_fallback_root):
                project_root = _fallback_root

            # ★493.162：补 `docs` / `_archive` —— 实测 `docs/台账/历史备份归档/`
            #   下有 `.bak_batch347_PulseController.py`，原逻辑会把它当成
            #   `PulseController` 的**唯一**归属文件（先到先得），导致下游
            #   L2-A 孤儿消费者的 issue 指向备份路径。`_archive/` 同理。
            _skip_dirs = {"__pycache__", ".git", "venv", ".venv", "node_modules",
                          "logs", "data", "backups", "models", ".idea", ".vscode",
                          "dist", "build", ".pytest_cache", "tmp",
                          "docs", "_archive"}
            for _dirpath, _dirnames, _filenames in os.walk(project_root):
                _dirnames[:] = [d for d in _dirnames if d not in _skip_dirs
                                and not d.startswith(".")]
                for _fn in _filenames:
                    # ★493.162：`.bak_*` / `~$*` 这类备份副本也不许进索引
                    if (not _fn.endswith(".py") or _fn.startswith("_")
                            or _fn.startswith(".") or _fn.startswith("~$")):
                        continue
                    _fp = os.path.join(_dirpath, _fn)
                    try:
                        # ★用 AST 而非正则构建索引。原因（实测）：
                        #   ① _parse_classes 的正则 `class X(...)` 只匹配**带括号**的类，
                        #      `class SafeEvolutionExecutor:` 这类无继承类直接返回空；
                        #   ② _parse_methods 的正则参数段 `(.*?)` 不跨行，
                        #      多行参数定义的方法（如 _dispatch_pulse）全部漏掉；
                        #   ③ 两者算出的 line_number 与 AST 真实 lineno 系统性 off-by-one。
                        #   AST 一次解析同时拿到准确类名、方法名、行号，三项缺陷一起消除。
                        with open(_fp, encoding="utf-8", errors="ignore") as _f:
                            _src = _f.read()
                        _tree = ast.parse(_src, filename="<llm-patch>")
                        _top_classes = [n for n in _tree.body if isinstance(n, ast.ClassDef)]
                        # ★493.302 刀1（覆盖扩展）：记录模块级函数——队列里大量方法是
                        #   `模块名.函数名`（publishers.bus_enabled / config 顶层函数），
                        #   只做"模块→类"归一救不回来。
                        _mod_name0 = os.path.basename(_fp)[:-3]
                        _module_files[_mod_name0] = _fp
                        _mfuncs = [{"name": _n.name, "args": "", "doc": "",
                                    "line_number": _n.lineno}
                                   for _n in _tree.body
                                   if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                        if _mfuncs:
                            _module_funcs[_mod_name0] = _mfuncs
                        if not _top_classes:
                            continue
                        # ★493.302 刀1：顺手记录「模块名 → 类名」，供模块名归一兜底
                        _mod_name = os.path.basename(_fp)[:-3]
                        for _cls_node in _top_classes:
                            _cname = _cls_node.name
                            if _cname:
                                _module_index.setdefault(_mod_name, [])
                                if _cname not in _module_index[_mod_name]:
                                    _module_index[_mod_name].append(_cname)
                            if not _cname or _cname in index:
                                continue
                            _methods = [
                                {"name": sub.name, "args": "", "doc": "",
                                 "line_number": sub.lineno}
                                for sub in _cls_node.body
                                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))
                            ]
                            if not _methods:
                                continue
                            index[_cname] = {
                                "file_path": _fp,
                                "directory": os.path.basename(_dirpath),
                                "classes": [{"name": _cname}],
                                "methods": _methods,
                                "method_count": len(_methods),
                            }
                    except Exception as _m369_e:
                        silent_exc(_m369_e, where="nucleus/self_inspector.py:_build_project_class_index", level="debug")
                        continue
            try:
                import psutil
                _proc = psutil.Process(os.getpid())
                _a3_rss = int(_proc.memory_info().rss)
                _a3_threads = threading.active_count()
                try:
                    _a3_handles = int(_proc.num_handles())
                except Exception as _e:
                    _module_logger.warning(f"异常已忽略（需关注）: {type(_e).__name__}: {_e}")
                    _a3_handles = None
                import sys
                _a3_idx_bytes = sys.getsizeof(index)
            except Exception as _e:
                _module_logger.warning(f"异常已忽略（需关注）: {type(_e).__name__}: {_e}")
                _a3_rss, _a3_threads, _a3_handles, _a3_idx_bytes = None, None, None, None
            _a3_idx_str = f"≈{_a3_idx_bytes/1024:.1f}KB" if _a3_idx_bytes is not None else "N/A"
            _module_logger.info(
                f"[SelfInspector] 全项目类索引构建完成: {len(index)} 个类"
                f"（organs/ 之外，供自主进化定位核心模块代码）"
                f" | RSS三要素: RSS={_a3_rss/1024**3:.2f}GB 线程={_a3_threads} 句柄={_a3_handles}"
                f" 索引常驻={_a3_idx_str}")
        except Exception as _e:
            _module_logger.warning(f"[SelfInspector] 全项目类索引构建失败: {_e}")
        # ★493.302 刀1：模块名索引与类索引同批产出（不额外扫盘）
        self._module_class_index = _module_index
        self._module_func_index = _module_funcs
        self._module_file_index = _module_files
        return index

    def _lookup_class_in_project(self, class_name: str) -> dict[str, Any] | None:
        """在「全项目类索引」中按类名查找（带懒构建 + 双重检查锁）。"""
        if not class_name:
            return None
        try:
            if self._project_class_index is None:
                with self._project_class_index_lock:
                    if self._project_class_index is None:
                        self._project_class_index = self._build_project_class_index()
            return (self._project_class_index or {}).get(class_name)
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_lookup_class_in_project L1226", level="debug")
            return None

    # ========== ★主线第65批 T3/P2：get_method_body 文件级缓存 ==========
    def _get_method_body_cached(self, file_path: str, method_name: str):
        """缓存命中（文件 mtime 未变）→ 返回结果副本；否则 None（调用方走原路径）。"""
        if not self._scan_cache_enabled or not file_path:
            return None
        _key = (file_path, method_name)
        _ent = self._method_body_cache.get(_key)
        if _ent is not None:
            _result, _mtime = _ent
            try:
                if os.path.getmtime(file_path) == _mtime:
                    self._method_body_hits += 1
                    return dict(_result)   # 独立副本，避免调用方改脏缓存
            except Exception as _se:
                silent_exc(_se, "self_inspector.py:1160", level="debug")
            self._method_body_cache.pop(_key, None)   # mtime 变化/读取失败→失效
        self._method_body_misses += 1
        return None

    def _put_method_body_cached(self, file_path: str, method_name: str, result: dict) -> None:
        """写入缓存（记录文件 mtime）；超过 1000 条 FIFO 淘汰。"""
        if not self._scan_cache_enabled or not file_path:
            return
        try:
            _mtime = os.path.getmtime(file_path)
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_put_method_body_cached L1258", level="debug")
            return
        self._method_body_cache[(file_path, method_name)] = (dict(result), _mtime)
        if len(self._method_body_cache) > 1000:
            try:
                self._method_body_cache.pop(next(iter(self._method_body_cache)))
            except Exception as _se:
                silent_exc(_se, "self_inspector.py:1178", level="debug")

    def get_method_body(self, organ_name: str, method_name: str) -> dict[str, Any] | None:
        """
        获取指定方法的完整信息，包括方法体代码。
        
        Args:
            organ_name: 器官类名（如"PulseLiver"）或任意类名（如"InfoField"）
            method_name: 方法名（如"_compress_group"）

        Returns:
            包含方法详情和代码体的字典，如果找不到则返回None
        """
        # ★416刀1：延迟扫描线程里每 10 个方法体让出 1ms（其余调用方零开销）
        _m416_coop_tick()
        all_organs = self._scan_all_organs()
        organ_info = all_organs.get(organ_name)
        _m302_from_module = None
        if not organ_info:
            # ★PHASE12-P1-2扩展（2026-09-07）：器官目录查不到时，兜底查全项目类索引。
            #   nucleus/ / functions/ / base/ / main.py 等核心模块的类都在这里，
            #   此前这些位置的问题 100% 因「无法定位代码」被跳过（15小时实证：
            #   每轮处理 6 个、6 个全部跳过、修复 0 个）。
            #   保留原有「查不到返回 None」的语义，仅在 miss 时多查一次（★叠加）。
            organ_info = self._lookup_class_in_project(organ_name)
            if not organ_info:
                # ★493.302 刀1：模块名 → 类名归一（队列 87.9% 的 organ 存的是模块名，
                #   如 config/task_ledger；类索引的键是 Config/TaskLedger，永远 miss）。
                #   严格排在原有两级兜底之后，只在两次都 miss 时才走。
                _mod_map = getattr(self, "_module_class_index", None)
                if _mod_map is None:
                    self._lookup_class_in_project("__warm_module_index__")  # 触发生成
                    _mod_map = getattr(self, "_module_class_index", None) or {}
                for _cn in (_mod_map.get(organ_name) or []):
                    _ci = self._lookup_class_in_project(_cn)
                    if not _ci:
                        continue
                    if any(str(_m.get("name", "")) == method_name
                           or str(_m.get("direct_name") or "") == method_name
                           for _m in (_ci.get("methods") or [])):
                        organ_info = _ci
                        _m302_from_module = organ_name
                        break
                if not organ_info:
                    # ★493.302 刀1（覆盖扩展）：模块级函数兜底（不混入器官索引）
                    _fmap = getattr(self, "_module_func_index", None) or {}
                    _hit_fn = next((_m for _m in _fmap.get(organ_name, [])
                                    if str(_m.get("name", "")) == method_name
                                    or str(_m.get("direct_name") or "") == method_name), None)
                    if _hit_fn is not None:
                        _fpath = (getattr(self, "_module_file_index", None) or {}).get(
                            organ_name, "")
                        if _fpath:
                            organ_info = {
                                "file_path": _fpath,
                                "directory": os.path.basename(os.path.dirname(_fpath)),
                                "classes": [], "methods": [_hit_fn],
                                "method_count": 1,
                            }
                            _m302_from_module = organ_name
                if not organ_info:
                    return None

        # ★493.302 刀1（覆盖扩展）：类命中但类里没有这个方法 ⇒ 再试模块级函数。
        if organ_info and not any(str(_mm.get("name", "")) == method_name
                                  or str(_mm.get("direct_name") or "") == method_name
                                  for _mm in (organ_info.get("methods") or [])):
            _fmap2 = getattr(self, "_module_func_index", None) or {}
            _hit_fn2 = next((_mm for _mm in _fmap2.get(organ_name, [])
                             if str(_mm.get("name", "")) == method_name
                             or str(_mm.get("direct_name") or "") == method_name), None)
            if _hit_fn2 is not None:
                _fpath2 = (getattr(self, "_module_file_index", None) or {}).get(organ_name, "")
                if _fpath2:
                    organ_info = {"file_path": _fpath2,
                                  "directory": os.path.basename(os.path.dirname(_fpath2)),
                                  "classes": [], "methods": [_hit_fn2], "method_count": 1}
                    _m302_from_module = organ_name
        for method in organ_info.get("methods", []):
            if method["name"] == method_name or str(method.get("direct_name") or "") == method_name:
                file_path = organ_info.get("file_path", "")
                # ★主线第65批 T3/P2：文件级缓存命中（mtime 未变直接复用，省去文件读取/解析）
                _cached = self._get_method_body_cached(file_path, method_name)
                if _cached is not None:
                    _cached = dict(_cached)
                    _cached["organ"] = organ_name
                    _cached["name"] = method_name
                    return _cached
                # ★PHASE12-P1-2扩展：传入方法名，启用「按名兜底」定位（修正 off-by-one）
                body = self._read_method_body(file_path, method.get("line_number", 0),
                                              method_name=method_name)
                # 分析方法体内部的调用关系
                _called_methods = self._analyze_method_calls(
                    file_path, method["name"], method.get("line_number", 0)
                )
                # ★第二阶段增强：类上下文、完整调用链、被调用分析
                _class_ctx = self._get_class_context(file_path, organ_name)
                _call_chain = self._build_call_chain(
                    file_path, method["name"], method.get("line_number", 0)
                )
                _callers = self._find_callers(file_path, method["name"])
                _out = {
                    "organ": organ_name,
                    "name": method["name"],
                    "args": method.get("args", ""),
                    "doc": method.get("doc", ""),
                    "line_number": method.get("line_number", 0),
                    "body": body or "",
                    "has_doc": bool(method.get("doc", "")),
                    "called_methods": _called_methods,
                    # ★第二阶段新增字段
                    "class_context": _class_ctx,
                    "call_chain": _call_chain,
                    "callers": _callers,
                    "caller_count": len(_callers),
                }
                if _m302_from_module:
                    _out["resolved_from_module"] = _m302_from_module
                # ★主线第65批 T3/P2：写入文件级缓存（绑文件 mtime，供后续同方法调用复用）
                self._put_method_body_cached(file_path, method_name, _out)
                return _out

        return None
    # ========== ★P0-7 代码定位能力（主线第1批 任务1） ==========
    # 背景：LogAnalyzer 对普通 ERROR 行只传 file="" / method="" / line=0，
    #   导致 SafeEvolutionExecutor 拿不到代码位置 → 无法生成补丁 →
    #   自主进化修复率长期 ~0%（实测 208 个问题只修 1 个）。
    #   此处补上「器官名 + 错误消息 → 代码位置」的反推能力。

    _ORGAN_SCAN_ROOTS = ("organs", "nucleus")
    # 匹配统一头部首行：PulseInnerWorld —— 内在世界核心推理器官
    _HEAD_CN_RE = re.compile(
        r"([A-Za-z_][A-Za-z0-9_]*)[ \t]*——[ \t]*([^ \t\r\n（）()]+)"
    )
    # ★第91批 T-91a：两级新索引的扫描根 / 排除规则 / 取键正则
    #   扫描根 = 生产源码（非器官的 nucleus/*、functions/、base/、utils/ 也有 logger 字面量）
    _M91_TAG_SCAN_ROOTS = ("nucleus", "organs", "functions", "base", "utils")
    _M91_TAG_SCAN_FILES = ("main.py", "config.py")
    # ★危险解析防护：备份/临时/缓存目录一律排除。
    #   第91批 T0 实测：朴素 file-walk 会把 `self_inspector` 解析到
    #   `.bak_batch75/.release-tmp/nucleus/self_inspector.py` —— 定位到**陈旧副本**，
    #   后续取方法体/生成补丁全部作用在错误路径上。`^\.` 一并排除所有点目录。
    #   ★只排除「点目录 + 缓存 + 虚拟环境」——**不按目录名排除**
    #   data/logs/build/tmp 等：第91批 T0 实测这类规则会误伤合法子包
    #   （nucleus/data 含 write_guard.py == [WriteGuard] 标签来源；
    #     nucleus/pulse/build、organs/brain/logs 同理）。
    #   扫描根本身已不含顶层 data//logs//tmp/，无需再按名字排除。
    #   _m91_skip_dir_fix
    _M91_SKIP_DIR_RE = re.compile(
        r"(^\.|^__pycache__$|^venv$|^\.venv$|^node_modules$)")
    # logger 名字面量调用（与 nucleus/logger.py 的工厂函数同型）
    _M91_LOGGER_CALL_RE = re.compile(
        r"(?:get_organ_logger|get_module_logger|get_logger|logging\.getLogger)"
        r"\s*\(\s*['\"]([^'\"]{1,60})['\"]")
    # organ_name 声明的两种真实形式（T0 实测：PulseThymus/视觉器官/... 用带标注默认值）
    _M91_ORGAN_NAME_RES = (
        re.compile(r"""organ_name\s*:\s*str\s*=\s*['\"]([^'\"]{1,20})['\"]"""),
        re.compile(r"""organ_name\s*=\s*['\"]([^'\"]{1,20})['\"]"""),
    )

    def _build_organ_name_index(self) -> dict[str, str]:
        """构建「中文器官名 → 文件相对路径」索引（扫描文件头部，零硬编码）。

        ★依赖：头部完善四批次建立的统一头部（首行 `ClassName —— 中文器官名`）。
        新增器官无需维护映射表，自动纳入索引——这是头部规范化的直接收益。
        """
        idx = getattr(self, "_organ_name_index", None)
        if idx:
            return idx
        idx = {}
        _bs = chr(92)
        try:
            _base = self._project_root or os.path.dirname(
                os.path.dirname(os.path.abspath(__file__)))
            for _sub in self._ORGAN_SCAN_ROOTS:
                _abs = os.path.join(_base, _sub)
                if not os.path.isdir(_abs):
                    continue
                for _dirpath, _dirnames, _filenames in os.walk(_abs):
                    _dirnames[:] = [d for d in _dirnames
                                    if not d.startswith(".") and d != "__pycache__"]
                    for _fn in _filenames:
                        if not _fn.endswith(".py"):
                            continue
                        _fp = os.path.join(_dirpath, _fn)
                        try:
                            with open(_fp, encoding="utf-8", errors="ignore") as _f:
                                _m = self._HEAD_CN_RE.search(_f.read(800))
                        except Exception as _m369_e:
                            silent_exc(_m369_e, where="nucleus/self_inspector.py:_build_organ_name_index", level="debug")
                            continue
                        if _m:
                            _cn = _m.group(2)
                            if _cn and _cn not in idx:
                                idx[_cn] = os.path.relpath(
                                    _fp, _base).replace(_bs, "/")
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1294", level="debug")
        self._organ_name_index = idx
        return idx

    def guess_method_from_message(self, organ: str, msg: str) -> str:
        """从错误消息中猜测方法名。

        支持模式（按优先级）：
          1. Traceback 风格：File "...", line N, in xxx
          2. 行尾 in xxx
          3. 方法 xxx / method xxx
          4. def xxx
          5. xxx() 调用形态

        Returns:
            方法名；无法猜测时返回空字符串
        """
        if not msg:
            return ""
        _patterns = (
            r'File[ \t]+"[^"]+",[ \t]*line[ \t]*[0-9]+,[ \t]*in[ \t]+([A-Za-z_][A-Za-z0-9_]*)',
            r'(?:^|[ \t])in[ \t]+([A-Za-z_][A-Za-z0-9_]*)(?=[ \t,]|$)',
            r'(?:方法|method)[ \t]*[`"]?([A-Za-z_][A-Za-z0-9_]*)',
            r'(?:^|[ \t])def[ \t]+([A-Za-z_][A-Za-z0-9_]*)',
            r'([a-z_][a-z0-9_]{3,})[ \t]*\(\)',
        )
        for _p in _patterns:
            try:
                _m = re.search(_p, msg)
            except Exception as _m369_e:
                silent_exc(_m369_e, where="nucleus/self_inspector.py:guess_method_from_message", level="debug")
                continue
            if _m:
                return _m.group(1)
        return ""

    # ========== ★第91批 T-91a：日志调用点定位主能力（两级数据驱动索引） ==========
    #   与旧 `_build_organ_name_index()` 的**根本区别**：旧索引读「文件头中文短语」，
    #   本处两级索引读「真正产生日志 TAG 的命名源」（logger 名 / organ_name 声明），
    #   故与日志生产者**同源**，不依赖头部书写规范。

    def _m91_project_base(self) -> str:
        """项目根（本文件位于 <root>/nucleus/self_inspector.py）。"""
        return self._project_root or os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))

    def _m91_iter_production_py(self):
        """产出生产源码的相对路径（posix 分隔）；备份/临时目录已排除。"""
        _base = self._m91_project_base()
        _bs = chr(92)
        for _sub in self._M91_TAG_SCAN_ROOTS:
            _abs = os.path.join(_base, _sub)
            if not os.path.isdir(_abs):
                continue
            for _dp, _dn, _fn in os.walk(_abs):
                _dn[:] = [d for d in _dn if not self._M91_SKIP_DIR_RE.search(d)]
                for _f in _fn:
                    if _f.endswith(".py"):
                        yield os.path.relpath(
                            os.path.join(_dp, _f), _base).replace(_bs, "/")
        for _f in self._M91_TAG_SCAN_FILES:
            if os.path.isfile(os.path.join(_base, _f)):
                yield _f

    @staticmethod
    def _m91_logger_literal_to_tags(lit: str) -> list:
        """logger 名字面量 → 可能的日志 TAG（与 PulseFormatter 规则**互逆**）。

        PulseFormatter: `pulse.organ.胸腺`→`胸腺` ; `pulse.module.WriteGuard`→`WriteGuard`
                        `pulse.framework`→`框架`   ; 其余→原名
        故一个字面量可能对应多个 TAG，全部登记（多登记不会误命中——TAG 取的是
        日志里真实出现过的字符串）。
        """
        _orig = str(lit or "").strip()
        if not _orig:
            return []
        _s = _orig
        for _p in ("pulse.organ.", "pulse.module."):
            if _s.startswith(_p):
                _s = _s[len(_p):]
                break
        _out = []
        for _cand in (_orig, _s, _s.split(".")[-1]):
            if _cand and _cand not in _out:
                _out.append(_cand)
        if _s.startswith("Pulse") and len(_s) > 5 and _s[5:] not in _out:
            _out.append(_s[5:])
        return _out

    def _build_logger_tag_index(self) -> dict:
        """构建「日志 TAG → 文件相对路径」索引（★第91批 T-91a）。

        零硬编码：只做静态扫描，新增模块/器官无需维护映射表。
        多候选（同一字面量出现在多个文件）时按
        「路径层级最少 → 最短 → 字典序」确定性择一，并记入 `_m91_logger_tag_ambig`。
        """
        _cached = getattr(self, "_m91_logger_tag_index", None)
        if _cached is not None:
            return _cached
        idx = {}
        _cands = {}
        _ambig = set()
        try:
            for _rel in self._m91_iter_production_py():
                _fp = os.path.join(self._m91_project_base(), _rel)
                try:
                    with open(_fp, encoding="utf-8", errors="ignore") as _f:
                        _src = _f.read()
                except Exception as _m369_e:
                    silent_exc(_m369_e, where="nucleus/self_inspector.py:_build_logger_tag_index", level="debug")
                    continue
                for _m in self._M91_LOGGER_CALL_RE.finditer(_src):
                    for _tag in self._m91_logger_literal_to_tags(_m.group(1)):
                        _lst = _cands.setdefault(_tag, [])
                        if _rel not in _lst:
                            _lst.append(_rel)
            for _tag, _lst in _cands.items():
                idx[_tag] = sorted(_lst, key=lambda p: (p.count("/"), len(p), p))[0]
                if len(_lst) > 1:
                    _ambig.add(_tag)
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:_build_logger_tag_index", level="debug")
        self._m91_logger_tag_index = idx
        self._m91_logger_tag_ambig = _ambig
        return idx

    def _build_organ_alias_index(self) -> dict:
        """构建「中文器官别名（organ_name 声明）→ 文件相对路径」索引（★第91批 T-91a）。

        与 `_build_organ_name_index()` 并存而非替换（最小侵入 + 零回归）：
        旧索引继续服务头部短语型标签，本索引补上 organ_name 声明型标签。
        """
        _cached = getattr(self, "_m91_organ_alias_index", None)
        if _cached is not None:
            return _cached
        idx = {}
        _bs = chr(92)
        try:
            _base = self._m91_project_base()
            for _sub in self._ORGAN_SCAN_ROOTS:
                _abs = os.path.join(_base, _sub)
                if not os.path.isdir(_abs):
                    continue
                for _dp, _dn, _fn in os.walk(_abs):
                    _dn[:] = [d for d in _dn
                              if not self._M91_SKIP_DIR_RE.search(d)]
                    for _f in _fn:
                        if not _f.endswith(".py"):
                            continue
                        _rel = os.path.relpath(
                            os.path.join(_dp, _f), _base).replace(_bs, "/")
                        try:
                            with open(os.path.join(_dp, _f),
                                      encoding="utf-8", errors="ignore") as _fh:
                                _src = _fh.read()
                        except Exception as _m369_e:
                            silent_exc(_m369_e, where="nucleus/self_inspector.py:_build_organ_alias_index", level="debug")
                            continue
                        for _re in self._M91_ORGAN_NAME_RES:
                            for _m in _re.finditer(_src):
                                _cn = _m.group(1)
                                if _cn and _cn not in idx:
                                    idx[_cn] = _rel
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:_build_organ_alias_index", level="debug")
        self._m91_organ_alias_index = idx
        return idx

    def _m91_lookup_logger_tag(self, tag: str) -> str | None:
        """日志 TAG → 真实存在的文件相对路径（不存在则 None，绝不返回死路径）。"""
        _rel = self._build_logger_tag_index().get(str(tag or "").strip())
        if not _rel:
            return None
        try:
            if os.path.isfile(os.path.join(self._m91_project_base(), _rel)):
                return _rel
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_m91_lookup_logger_tag L1575", level="debug")
            return None
        return None

    def _m91_lookup_organ_alias(self, tag: str) -> str | None:
        """中文器官别名 → 真实存在的文件相对路径（不存在则 None）。"""
        _rel = self._build_organ_alias_index().get(str(tag or "").strip())
        if not _rel:
            return None
        try:
            if os.path.isfile(os.path.join(self._m91_project_base(), _rel)):
                return _rel
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_m91_lookup_organ_alias L1587", level="debug")
            return None
        return None

    def locate_issue(self, organ: str, msg: str, file_hint: str = "") -> dict[str, Any]:
        """综合定位问题的代码位置。

        Args:
            organ: 中文器官名（如"内在世界"），来自日志的 [器官] 标记
            msg: 错误消息原文
            file_hint: 可选的文件提示（相对路径或文件名）

        Returns:
            {file, method, line, confidence}
            ★confidence < 0.5 表示定位不可靠，调用方应标记为"需人工确认"，
              不进入自动修复队列。
        """
        _out: dict[str, Any] = {"file": "", "method": "", "line": 0, "confidence": 0.0}
        _bs = chr(92)
        _base = self._project_root or os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))
        msg = msg or ""

        # ---- 1) 确定文件（三路，按可信度从高到低） ----
        _file, _conf = "", 0.0

        # 1a. 消息里直接带文件路径/文件名 —— 最可信
        try:
            _m = re.search(r'File[ \t]+"([^"]+[.]py)"', msg) or re.search(
                r'([A-Za-z_][A-Za-z0-9_/]*[.]py)', msg)
            if _m:
                _cand = _m.group(1).replace(_bs, "/")
                if os.path.exists(os.path.join(_base, _cand)):
                    _file, _conf = _cand, 0.9
                else:
                    _bn = os.path.basename(_cand)
                    for _p in self._build_organ_name_index().values():
                        if os.path.basename(_p) == _bn:
                            _file, _conf = _p, 0.8
                            break
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1366", level="debug")

        # 1b. file_hint
        if not _file and file_hint:
            _cand = str(file_hint).replace(_bs, "/")
            if os.path.exists(os.path.join(_base, _cand)):
                _file, _conf = _cand, 0.85
            else:
                _bn = os.path.basename(_cand)
                for _p in self._build_organ_name_index().values():
                    if os.path.basename(_p) == _bn:
                        _file, _conf = _p, 0.75
                        break

        # 1c. 器官名/类名 → 文件（★第90批 T-90b bug#2/#3 修复）
        #   改前只用 `_build_organ_name_index()`（243 个**中文**头部名）且模糊匹配
        #   是**前缀**关系 ⇒ 两类真实标签恒不命中：
        #     bug#2：主源码日志标签多为**类名**（InfoField / PulseSnapshot /
        #            PulseNodePool / SafeEvolutionExecutor …），中文名索引里根本没有；
        #            而第87批已建好的「全项目类索引」（1007 类）从未接进本函数。
        #     bug#3：中文标签与头部名常是**包含**关系而非前缀
        #            （`胃` vs `脉冲驱动胃`、`框架` vs `能力框架`）⇒ startswith 双向皆假。
        #   实测（logs/pulse.log 的 15 个真实日志类问题标签）：命中 6/15 = 40.0%
        #   → 修后 13/15 = 86.7%。开关关闭 → 逐字回到改前。
        if not _file and organ:
            _m90_v2 = _m90_locate_v2_on()
            _m91_v3 = (_m90_v2 and _m91_log_locate_v3_on())
            if _m90_v2:
                # 1c-a：全项目类索引（类名精确匹配，置信度 0.75 —— 低于 1a 的 0.9）
                try:
                    _cls_hit = self._lookup_class_in_project(organ)
                    if _cls_hit:
                        _cfp = str(_cls_hit.get("file_path", "") or "")
                        if _cfp:
                            try:
                                _crel = os.path.relpath(_cfp, _base).replace(_bs, "/")
                            except Exception as _e170:
                                silent_exc(_e170, where="nucleus/self_inspector.py::locate_issue.2560", level="debug")
                                _crel = _cfp.replace(_bs, "/")
                            if os.path.isfile(os.path.join(_base, _crel)):
                                _file, _conf = _crel, 0.75
                except Exception as _se:
                    silent_exc(_se, "self_inspector.py:1351", level="debug")
            _idx = self._build_organ_name_index()
            if not _file and organ in _idx:
                _file, _conf = _idx[organ], 0.7
            if not _file:
                # 模糊匹配：日志标签与头部中文名可能是前缀关系，也可能是**包含**关系
                for _cn, _p in _idx.items():
                    if _cn.startswith(organ) or organ.startswith(_cn):
                        _file, _conf = _p, 0.6
                        break
                    if _m90_v2 and _cn and ((organ in _cn) or (_cn in organ)):
                        _file, _conf = _p, 0.6
                        break
            # ★第91批 T-91a：两级新索引（放在中文名模糊匹配**之后** ⇒ 既有高优先级
            #   层级全部保留，只接管「此前恒不命中」的标签）。置信度 0.8 高于中文名
            #   精确 0.7 —— 它是**与日志生产者同源**的字面量精确匹配。
            if _m91_v3 and not _file:
                _tag_rel = self._m91_lookup_logger_tag(organ)
                if _tag_rel:
                    _file = _tag_rel
                    # 同一字面量出现在多个文件 ⇒ 本质歧义（如 `pulse`），降置信留痕
                    _conf = 0.55 if organ in getattr(
                        self, "_m91_logger_tag_ambig", set()) else 0.8
            if _m91_v3 and not _file:
                _alias_rel = self._m91_lookup_organ_alias(organ)
                if _alias_rel:
                    _file, _conf = _alias_rel, 0.8
        if not _file:
            return _out

        # ---- 2) 确定方法与行号 ----
        _method = self.guess_method_from_message(organ, msg)
        _line = 0
        if _method:
            try:
                _fp = os.path.join(_base, _file)
                _hit = False
                for _mi in self.parse_methods(_fp):
                    if _mi.get("name") == _method:
                        _line = int(_mi.get("line_number", 0) or 0)
                        _hit = True
                        break
                # ★parse_methods 会跳过 _ 开头的私有方法（如 _knowledge_retrieve），
                #   直接判"不存在"会误降置信度。此处用 ast 全量查找兜底。
                if not _hit:
                    import ast as _ast
                    with open(_fp, encoding="utf-8", errors="ignore") as _f:
                        _tree = _ast.parse(_f.read(), filename="<llm-patch>")
                    for _node in _ast.walk(_tree):
                        if isinstance(_node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                            if _node.name == _method:
                                _line = int(_node.lineno)
                                _hit = True
                                break
                if _hit:
                    _conf = min(0.95, _conf + 0.15)
                else:
                    _conf = max(0.0, _conf - 0.2)   # 方法名在文件里找不到 → 降置信
            except Exception as _e170:
                silent_exc(_e170, where="nucleus/self_inspector.py::locate_issue.2623", level="debug")
                _conf = max(0.0, _conf - 0.2)

        _out.update({"file": _file, "method": _method, "line": _line,
                     "confidence": round(max(0.0, min(1.0, _conf)), 3)})
        return _out

    # ★P1-26：import 行解析（用于器官依赖分析）
    _IMPORT_LINE_RE = re.compile(
        r"^[ \t]*(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+(.+)$")

    def build_organ_metadata(self) -> dict[str, Any]:
        """★P1-26：器官元数据聚合（PHASE18 器官关联图谱前置产出）。

        产出可直接 JSON 序列化的三块数据：
          organs       —— 器官清单（中文名 / 类名 / 文件路径 / 目录类别）
          dependencies —— 器官间 import 依赖（from → to，含引用次数）
          health       —— 健康指标（最近异常次数；响应时间待埋点，置 null）

        Returns:
            dict；任何子步骤异常都不影响其余部分产出
        """
        import time as _time

        _bs = chr(92)
        _base = self._project_root or os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))

        # ---- 1) 器官清单（复用统一头部：ClassName —— 中文器官名） ----
        organs: list[dict[str, Any]] = []
        try:
            for _sub in self._ORGAN_SCAN_ROOTS:
                _abs = os.path.join(_base, _sub)
                if not os.path.isdir(_abs):
                    continue
                for _dirpath, _dirnames, _filenames in os.walk(_abs):
                    _dirnames[:] = [d for d in _dirnames
                                    if not d.startswith(".") and d != "__pycache__"]
                    for _fn in sorted(_filenames):
                        if not _fn.endswith(".py") or _fn.startswith("_"):
                            continue
                        _fp = os.path.join(_dirpath, _fn)
                        try:
                            with open(_fp, encoding="utf-8", errors="ignore") as _f:
                                _head = _f.read(800)
                        except Exception as _m369_e:
                            silent_exc(_m369_e, where="nucleus/self_inspector.py:build_organ_metadata", level="debug")
                            continue
                        _m = self._HEAD_CN_RE.search(_head)
                        if not _m:
                            continue
                        _rel = os.path.relpath(_fp, _base).replace(_bs, "/")
                        organs.append({
                            "cn_name": _m.group(2),
                            "class_name": _m.group(1),
                            "file": _rel,
                            "category": os.path.basename(os.path.dirname(_rel)),
                        })
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1480", level="debug")

        _cls_of = {o["class_name"]: o for o in organs}

        # ---- 2) 依赖关系（只解析 import 行，快且准） ----
        dependencies: list[dict[str, Any]] = []
        try:
            _pair_count: dict[tuple[str, str], int] = {}
            for _o in organs:
                _fp = os.path.join(_base, _o["file"])
                try:
                    with open(_fp, encoding="utf-8", errors="ignore") as _f:
                        _src = _f.read()
                except Exception as _m369_e:
                    silent_exc(_m369_e, where="nucleus/self_inspector.py:build_organ_metadata", level="debug")
                    continue
                for _line in _src.split("\n"):
                    _m = self._IMPORT_LINE_RE.match(_line)
                    if not _m:
                        continue
                    for _raw in _m.group(1).split(","):
                        _name = _raw.strip().split(" as ")[0].strip()
                        if not _name or _name == _o["class_name"]:
                            continue
                        if _name in _cls_of:
                            _key = (_o["class_name"], _name)
                            _pair_count[_key] = _pair_count.get(_key, 0) + 1
            for (_from, _to), _cnt in sorted(_pair_count.items()):
                dependencies.append({"from": _from, "to": _to, "refs": _cnt})
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1509", level="debug")

        # ---- 3) 健康指标（异常次数取 LogAnalyzer；响应时间待埋点） ----
        _blast = self._build_event_graph_adjacency()

        health: dict[str, Any] = {}
        try:
            from nucleus.evolution.LogAnalyzer import LogAnalyzer
            _issues = LogAnalyzer(_base).analyze(max_issues=500).get("issues", [])
            for _o in organs:
                health[_o["class_name"]] = {
                    "recent_errors": sum(
                        1 for _i in _issues
                        if _i.get("file_path") == _o["file"]
                        or _o["class_name"] in (_i.get("message") or "")),
                    "avg_response_ms": None,   # 待埋点
                    "blast_radius": _blast.get(_o["class_name"], 0),
                }
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::build_organ_metadata.2730", level="debug")
            for _o in organs:
                health[_o["class_name"]] = {
                    "recent_errors": 0, "avg_response_ms": None,
                    "blast_radius": _blast.get(_o["class_name"], 0)}

        return {
            "version": "v1.0",
            "generated": _time.strftime("%Y-%m-%d %H:%M:%S"),
            "organ_count": len(organs),
            "dependency_count": len(dependencies),
            "organs": organs,
            "dependencies": dependencies,
            "health": health,
        }

    # ==================== 187批刀2：图谱邻接只读查询（报告面两翼之一） ====================
    def _build_event_graph_adjacency(self) -> "dict[str, int]":
        """装载事件图谱导出，构建一阶邻接计数（blast_radius）。

        只读：调用 tools.export_event_graph.export_event_graph() 静态 AST 提取，
        不落盘、不改状态。失败降级为 {}（blast_radius=0）。
        """
        try:
            from tools.export_event_graph import load_event_graph_cache
            _g = load_event_graph_cache()
            if not _g:
                _module_logger.warning("[图谱缓存] 未生成，blast_radius暂缺")
                return {}
            _affects: dict[str, set[str]] = {}
            _driven: dict[str, set[str]] = {}
            for _e in _g.get("edges", []):
                _em = _e.get("emitter")
                _sub = _e.get("subscriber")
                if _em:
                    _affects.setdefault(_em, set()).add(_sub)
                if _sub:
                    _driven.setdefault(_sub, set()).add(_em)
            return {_o: len(_affects.get(_o, set()) | _driven.get(_o, set()))
                    for _o in (set(_affects) | set(_driven))}
        except Exception as _e:
            silent_exc(_e, "self_inspector.py:_build_event_graph_adjacency", level="debug")
            return {}

    def query_event_graph_adjacency(self, organ: str) -> "dict[str, Any]":
        """图谱邻接只读查询：回答「改 X 波及谁 / 谁驱动 X」。

        Args: organ: 器官类名（如 "PulsePersonalityKernel"）。
        Returns: {"organ", "affects", "driven_by", "blast_radius"}（纯只读，零行为变化）。
        """
        try:
            from tools.export_event_graph import load_event_graph_cache
            _g = load_event_graph_cache()
            if not _g:
                _module_logger.warning("[图谱缓存] 未生成，blast_radius暂缺")
                return {"organ": organ, "affects": [], "driven_by": [],
                        "blast_radius": 0, "error": "no_cache"}
            _affects: set[str] = set()
            _driven: set[str] = set()
            for _e in _g.get("edges", []):
                if _e.get("emitter") == organ:
                    _affects.add(_e.get("subscriber"))
                if _e.get("subscriber") == organ:
                    _driven.add(_e.get("emitter"))
            return {
                "organ": organ,
                "affects": sorted(_affects),
                "driven_by": sorted(_driven),
                "blast_radius": len(_affects | _driven),
            }
        except Exception as _e:
            silent_exc(_e, "self_inspector.py:query_event_graph_adjacency", level="debug")
            return {"organ": organ, "affects": [], "driven_by": [],
                    "blast_radius": 0, "error": str(_e)[:80]}

    def analyze_code_layered(self, file_path: str, node_pool=None) -> dict[str, Any]:

        """
        ★v25.0新增：调用四层串联代码分析引擎。
        返回完整的四层分析结果。
        """
        try:
            from nucleus.code_analysis_layers import CodeAnalysisLayers
            _engine = CodeAnalysisLayers()
            return _engine.analyze(file_path, node_pool=node_pool)
        except Exception as e:
            silent_exc(e, where="nucleus/self_inspector.py::analyze_code_layered.2815", level="debug")
            return {"error": f"四层分析失败: {e}"}
    def _parse_classes(self, file_path: str) -> list[dict[str, Any]]:
        """
        解析Python文件中的类定义。
        
        Args:
            file_path: .py文件的绝对路径
        
        Returns:
            类信息列表 [{"name", "base_class", "doc", "methods": [...]}, ...]
        """
        classes = []
        try:
            with open(file_path, encoding="utf-8-sig") as f:
                content = f.read()

            class_pattern = re.compile(
                r'^\s*class\s+(\w+)\s*\(([^)]*)\)\s*:',
                re.MULTILINE
            )

            lines = content.split('\n')
            for match in class_pattern.finditer(content):
                class_name = match.group(1)
                base_class = match.group(2).strip()
                line_number = content[:match.start()].count('\n') + 1

                # 提取类的docstring
                doc = ""
                start_line = line_number
                while start_line < len(lines):
                    line = lines[start_line].strip()
                    if line.startswith(('"""', "'''")):
                        doc = line.strip('"\'').strip()
                        break
                    elif line.startswith('#') or line == '':
                        start_line += 1
                        continue
                    else:
                        break

                classes.append({
                    "name": class_name,
                    "base_class": base_class,
                    "doc": doc[:150] if doc else "",
                    "line_number": line_number,
                })
        except Exception as e:
            self._log(LogLevel.DEBUG, f"数据处理异常已忽略: {type(e).__name__}: {e}")

        return classes

    # ==================================================================
    # ★416刀1：启动期全库扫方法 —— 独立低优先级延迟线程
    # ==================================================================

    def m416_scan_state(self) -> dict[str, Any]:
        """★416刀1：延迟扫描线程的只读状态（供 /status、单测与停机确认）。"""
        _th = getattr(self, "_m416_scan_thread", None)
        return {
            "switch": bool(m416_scan_switch_on()),
            "started": bool(getattr(self, "_m416_scan_started", False)),
            "running": bool(_th is not None and _th.is_alive()),
            "thread_name": (_th.name if _th is not None else ""),
            "priority_backend": str(getattr(self, "_m416_priority_backend", "") or ""),
            "delay_sec": float(getattr(self, "_m416_scan_delay",
                                      _M416_SCAN_DELAY_SEC)),
            "wait_sec": round(float(getattr(self, "_m416_wait_sec", 0.0)), 3),
            "runs": int(getattr(self, "_m416_scan_runs", 0)),
            "last": dict(getattr(self, "_m416_scan_last", {}) or {}),
            "coop": m416_coop_stats(),
        }

    def in_startup_window(self, window_sec: float | None = None) -> bool:
        """★416刀1：现在是否还在「启动窗口」内（自 `_boot_ts` 起算）。

        `_boot_ts` 为 0（构造异常）时保守返回 True —— 宁可走延迟线程，
        也不在启动期把主链拉去全库扫。
        """
        _w = (float(window_sec) if window_sec is not None
              else m416_startup_window_default())
        _b = float(getattr(self, "_boot_ts", 0) or 0)
        if _b <= 0:
            return True
        return (time.time() - _b) <= _w

    def submit_deferred_scan(self, reason: str = "code_review",
                             delay_sec: float | None = None,
                             force: bool = False) -> dict[str, Any]:
        """★416刀1：把一次「全库扫方法」提交给延迟低优先级线程。

        只有**同时**满足下列三条才真起线程；否则返回 `started=False` + `why`，
        调用方据此回退同步路径（**不静默**，铁律 150）：

          1. 开关 `ENABLE_SELF_INSPECTOR_STARTUP_SCAN` 为真；
          2. 线程未在跑（**单飞**：绝不允许两轮扫描叠着抢 CPU）；
          3. `force=True` 或仍在启动窗口内（启动窗口外的周期审视保持原同步语义）。

        Returns:
            ``{"started": bool, "why": str, "delay_sec": float, "reason": str,
               "thread": str}``
        """
        _delay = (float(delay_sec) if delay_sec is not None
                  else m416_scan_delay_default())
        _out: dict[str, Any] = {"started": False, "why": "", "delay_sec": _delay,
                                "reason": str(reason), "thread": ""}
        if not m416_scan_switch_on():
            _out["why"] = "switch_off(ENABLE_SELF_INSPECTOR_STARTUP_SCAN=False)"
            return _out
        _th = getattr(self, "_m416_scan_thread", None)
        if _th is not None and _th.is_alive():
            _out["why"] = "already_running"
            return _out
        if not force and not self.in_startup_window():
            _out["why"] = "outside_startup_window"
            return _out

        _evt = threading.Event()
        _th = threading.Thread(
            target=self._m416_scan_body,
            args=(_evt, _delay, str(reason)),
            name="self-inspector-deferred-scan",
            daemon=True,
        )
        self._m416_scan_stop = _evt
        self._m416_scan_thread = _th
        self._m416_scan_delay = _delay
        self._m416_scan_started = True
        try:
            _th.start()
        except Exception as _e:
            silent_exc(_e, where="self_inspector.submit_deferred_scan:start",
                       level="warning")
            self._m416_scan_thread = None
            self._m416_scan_last = {"error": "thread_start_failed:%s"
                                             % type(_e).__name__}
            _out["why"] = "thread_start_failed"
            return _out
        _out["started"] = True
        _out["why"] = "started"
        _out["thread"] = _th.name
        return _out

    def _m416_scan_body(self, stop_evt: "threading.Event", delay_sec: float,
                        reason: str = "code_review") -> None:
        """★416刀1：延迟扫描线程体 —— 延迟 → 降优先级 → 扫全库 → 复位。

        `stop_evt.wait(delay)` 让停机钩子能在 30s 延迟里立刻打断（不必等满）。
        全流程异常只留痕不抛：这是后台线程，抛出去没人接。
        """
        _t0 = time.time()
        _t1 = _t0
        try:
            if stop_evt.wait(max(0.0, float(delay_sec))):
                self._m416_scan_last = {"reason": str(reason),
                                        "skipped": "stopped_before_start"}
                return
            self._m416_wait_sec = time.time() - _t0
            self._m416_priority_backend = _m416_set_thread_lowest()
            _m416_set_coop(True)
            _t1 = time.time()
            _organs = self._scan_all_organs()
            _issues = self.detect_code_issues()
            self._m416_scan_last = {
                "reason": str(reason),
                "at": round(time.time(), 3),
                "organs": len(_organs or {}),
                "issues": len(_issues or []),
                "scan_sec": round(time.time() - _t1, 3),
                "coop_ticks": int(_m416_coop_ticks),
                "priority": str(self._m416_priority_backend),
            }
            self._m416_scan_runs = int(getattr(self, "_m416_scan_runs", 0)) + 1
            _module_logger.info(
                "[416刀1] 延迟低优先级全库扫描完成 reason=%s 器官=%d 问题=%d "
                "延迟=%.1fs 扫描=%.1fs 让步=%d次 优先级=%s"
                % (reason, len(_organs or {}), len(_issues or []),
                   float(self._m416_wait_sec), time.time() - _t1,
                   int(_m416_coop_ticks), self._m416_priority_backend))
        except Exception as _e:
            silent_exc(_e, where="self_inspector._m416_scan_body", level="warning")
            self._m416_scan_last = {"reason": str(reason),
                                    "error": "%s: %s" % (type(_e).__name__, _e),
                                    "scan_sec": round(time.time() - _t1, 3)}
            _module_logger.warning("[416刀1] 延迟低优先级全库扫描失败（已留痕）: %s: %s",
                                   type(_e).__name__, _e)
        finally:
            _m416_set_coop(False)

    def stop_deferred_scan(self, timeout: float = 5.0) -> bool:
        """★416刀1：停机钩子 —— 置停止位并等线程退出。

        Returns: 线程确实不在了才 True；超时仍活 ⇒ False（调用方自行决定是否留痕）。
        """
        _evt = getattr(self, "_m416_scan_stop", None)
        if _evt is not None:
            _evt.set()
        _th = getattr(self, "_m416_scan_thread", None)
        if _th is None:
            return True
        try:
            _th.join(max(0.0, float(timeout)))
        except Exception as _e:
            silent_exc(_e, where="self_inspector.stop_deferred_scan:join",
                       level="debug")
            return False
        return not _th.is_alive()

    def scan_all_organs(self) -> dict[str, dict[str, Any]]:
        """公开封装 _scan_all_organs，供代码学习/安全演化执行器调用（规则14）"""
        # ★T3: 自适应降频接线——器官扫描
        try:
            from nucleus.runtime_metrics import get_adaptive_controller
            _ctrl = get_adaptive_controller()
            _ctrl.register("organ_scan", 300)
            if not _ctrl.should_execute("organ_scan"):
                return {}
        except Exception as _se:
            silent_exc(_se, "self_inspector.py:1612", level="debug")
        return self._scan_all_organs()

    def _scan_all_organs(self) -> dict[str, dict[str, Any]]:
        """公开封装：带 TTL 缓存的器官扫描（第64批 T1）。"""
        _enabled = True
        try:
            import config as _m64_cfg
            _enabled = bool(getattr(_m64_cfg, "ENABLE_ORGAN_SCAN_CACHE", True))
        except Exception as _m64_e:
            _module_logger.debug(f"[SelfInspector] 扫描缓存开关读取失败，使用默认开启: {type(_m64_e).__name__}: {_m64_e}")
        if not _enabled:
            return self._do_scan_all_organs()
        _now = time.time()
        _ttl = self._get_adaptive_cache_ttl()
        if self._scan_cache and (_now - self._scan_cache_time) < _ttl and not self._check_files_changed():
            self._scan_cache_hits += 1
            return self._scan_cache.copy()
        self._scan_cache_misses += 1
        _result = self._do_scan_all_organs()
        self._scan_cache = _result
        self._scan_cache_time = _now
        self._update_file_mtimes()
        if _now - self._scan_stats_last_log > 300.0:
            self._scan_stats_last_log = _now
            try:
                _s = self.get_scan_cache_stats()
                _module_logger.info(
                    f"[SelfInspector] 缓存统计: 命中率={_s['hit_rate']} "
                    f"命中={_s['hits']} 未命中={_s['misses']} 失效={_s['invalidations']} "
                    f"扫描L2缓存命中={self._scan_cache_l2_hits} 未命中={self._scan_cache_l2_misses} "
                    f"缓存年龄={_s['cache_age_seconds']:.0f}s"
                )
            except Exception as _m64_log_e:
                _module_logger.debug(f"[SelfInspector] 缓存统计日志失败: {type(_m64_log_e).__name__}: {_m64_log_e}")
        return _result

    def _do_scan_all_organs(self) -> dict[str, dict[str, Any]]:
        """
        扫描所有器官文件，解析每个文件的类结构和方法列表。
        
        Returns:
            {organ_name: {"file_path": str, "classes": [...], "methods": [...], "method_count": int}}
        """
        result = {}
        try:
            project_root = self._project_root or os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))
            )
            # ★FIX(P1): 跨平台迁移时，配置/快照中可能残留 Windows 绝对路径(D:\...)，导致 organs 目录不存在。
            #   实时回退到 __file__ 推导的项目根目录，保证扫描总能命中本机真实代码。
            _fallback_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if not os.path.isdir(os.path.join(project_root, "organs")) and os.path.isdir(os.path.join(_fallback_root, "organs")):
                project_root = _fallback_root
            organs_dir = os.path.join(project_root, "organs")

            if not os.path.isdir(organs_dir):
                _module_logger.warning(f"[SelfInspector] 器官目录不存在: {organs_dir}")
                return result

            # 收集所有待解析的文件
            _files_to_parse = []
            for dir_name in os.listdir(organs_dir):
                dir_path = os.path.join(organs_dir, dir_name)
                if not os.path.isdir(dir_path) or dir_name.startswith("."):
                    continue
                if dir_name == "visual_engines":
                    continue
                for file_name in os.listdir(dir_path):
                    if not file_name.endswith(".py") or file_name.startswith("_"):
                        continue
                    file_path = os.path.join(dir_path, file_name)
                    _files_to_parse.append((file_path, dir_name))

            # ★P1：使用混合并行调度器并行解析器官文件（IO密集型→线程池）
            # 原串行解析57个文件耗时较长，并行化后显著提升代码学习启动速度
            def _parse_one_file(args):
                fp, dn = args
                # ★417刀2：并行路径的让出点（每个 worker 线程独立计数，每 10 个文件 1ms）
                _m417_scan_tick()
                try:
                    _cls = self._parse_classes(fp)
                    _mth = self._parse_methods(fp)
                    return (fp[:-3].split(os.sep)[-1], {
                        "file_path": fp,
                        "directory": dn,
                        "classes": _cls,
                        "methods": _mth,
                        "method_count": len(_mth),
                    })
                except Exception as _pe:
                    _module_logger.warning(f"[SelfInspector] 解析器官文件失败({fp}): {_pe}")
                    return None

            try:
                # ★P2-64 并发收敛（D3-A）：改用唯一门面 parallel.run_group
                # （内部委托 Structured，行为等价；脱离对弃用模块的直接 import）
                from nucleus.parallel_scheduler import SubTask, get_parallel_scheduler
                _ps = get_parallel_scheduler()
                # 构建子任务列表（每个文件一个子任务，有独立名称）
                _subtasks = [
                    SubTask(
                        name=f"解析_{os.path.basename(fp)}",
                        func=_parse_one_file,
                        args=((fp, dn),),
                    )
                    for fp, dn in _files_to_parse
                ]
                # 执行任务组（结构化并行：协调者等待所有子任务完成后汇总）
                _group_result = _ps.run_group(
                    name="器官扫描组",
                    subtasks=_subtasks,
                    aggregator=lambda results: [r for r in results.values() if r],
                    timeout=EXTERNAL_CALL_TIMEOUTS["subprocess_long"],
                )
                # 从汇总结果中提取解析结果
                for _pr in (_group_result.aggregated_result or []):
                    if _pr:
                        result[_pr[0]] = _pr[1]
                _file_count = len(result)
                # ★修复：只有首次扫描或文件数变化时才打印日志，避免刷屏
                if not hasattr(self, '_last_scan_file_count') or self._last_scan_file_count != _file_count:
                    _module_logger.info(f"[SelfInspector] 器官扫描完成(结构化并行): {_file_count}个器官文件, "
                          f"任务组={_group_result.group_id}, 耗时={_group_result.duration_ms:.0f}ms")
                    self._last_scan_file_count = _file_count
                # 直接返回，跳过下面的串行逻辑
                return result
            except Exception as _sps_e:
                _module_logger.warning(f"[SelfInspector] 结构化并行扫描失败，回退串行: {_sps_e}")
                # 回退到串行解析
                _file_count = 0
                for file_path, dir_name in _files_to_parse:
                    organ_name = file_path[:-3].split(os.sep)[-1]
                    try:
                        classes = self._parse_classes(file_path)
                        methods = self._parse_methods(file_path)
                        result[organ_name] = {
                            "file_path": file_path,
                            "directory": dir_name,
                            "classes": classes,
                            "methods": methods,
                            "method_count": len(methods),
                        }
                        _file_count += 1
                    except Exception as _parse_e:
                        _module_logger.warning(f"[SelfInspector] 解析器官文件失败({file_path}): {_parse_e}")

            # 仅在首次扫描或文件数变化时输出，避免重复日志
            if not hasattr(self, '_last_scan_file_count') or self._last_scan_file_count != _file_count:
                _module_logger.info(f"[SelfInspector] 器官扫描完成: {_file_count}个器官文件, 项目根={project_root}")
                self._last_scan_file_count = _file_count
        except Exception as _scan_e:
            import traceback
            _module_logger.warning(f"[SelfInspector] 器官扫描异常: {_scan_e}\n{traceback.format_exc()[:300]}")

        return result

    # ★第64批 T1：器官扫描缓存辅助方法
    def _check_files_changed(self):
        """检查器官文件是否有变化，有变化则返回 True（需要刷新缓存）。"""
        for _fp, _old in self._scan_cache_file_mtimes.items():
            try:
                if os.path.getmtime(_fp) != _old:
                    self._scan_cache_invalidations += 1
                    _module_logger.debug(f"[SelfInspector] 检测到器官文件变化，缓存失效: {_fp}")
                    return True
            except OSError as e:
                silent_exc(e, where="nucleus.self_inspector::_check_files_changed L2083", level="debug")
                return True
        return False

    def _update_file_mtimes(self):
        """更新所有器官文件的 mtime 记录（用于变化检测）。"""
        self._scan_cache_file_mtimes = {}
        _pr = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _od = os.path.join(_pr, "organs")
        if not os.path.isdir(_od):
            return
        for _dn in os.listdir(_od):
            _dp = os.path.join(_od, _dn)
            if not os.path.isdir(_dp) or _dn.startswith(".") or _dn == "visual_engines":
                continue
            for _fn in os.listdir(_dp):
                if not _fn.endswith(".py") or _fn.startswith("_"):
                    continue
                _fpp = os.path.join(_dp, _fn)
                try:
                    self._scan_cache_file_mtimes[_fpp] = os.path.getmtime(_fpp)
                except OSError as _se:
                    silent_exc(_se, "self_inspector.py:1800", level="debug")

    def _get_adaptive_cache_ttl(self) -> float:
        """★第64批 T3/T4：自适应缓存 TTL（根据 CPU 负载 + 队列深度延长）。

        灰度 ENABLE_ORGAN_SCAN_ADAPTIVE_TTL=False（默认）→ 直接返回基础 TTL，零副作用。
        CPU 维度：>80% -> 600s；>60% -> 450s；正常 -> 300s（任务书钉死阈值）。
        队列维度（T4）：深度 > CRITICAL -> 延长至 900s；> HIGH -> 600s；< LOW -> 恢复 300s。
        """
        _base = self._scan_cache_ttl
        _adaptive_on = False
        try:
            import config as _m64_cfg
            _adaptive_on = bool(getattr(_m64_cfg, "ENABLE_ORGAN_SCAN_ADAPTIVE_TTL", False))
        except Exception as _m64_e:
            _module_logger.debug(f"[SelfInspector] 自适应TTL开关读取失败，关闭自适应: {type(_m64_e).__name__}: {_m64_e}")
        if not _adaptive_on:
            return _base
        # CPU 负载维度
        try:
            import psutil
            _cpu = psutil.cpu_percent(interval=None)
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::_get_adaptive_cache_ttl.3245", level="debug")
            _cpu = 0.0
        if _cpu > 80.0:
            _ttl = 600.0
        elif _cpu > 60.0:
            _ttl = 450.0
        else:
            _ttl = 300.0
        # 队列深度维度（T4）
        try:
            from nucleus.runtime_metrics import get_runtime_metrics
            _depth = get_runtime_metrics().get_queue_depth()
            _high = 5000.0
            _crit = 10000.0
            _low = 2000.0
            try:
                import config as _m64_cfg2
                _high = float(getattr(_m64_cfg2, "QUEUE_DEPTH_HIGH_THRESHOLD", 5000.0))
                _crit = float(getattr(_m64_cfg2, "QUEUE_DEPTH_CRITICAL_THRESHOLD", 10000.0))
                _low = float(getattr(_m64_cfg2, "QUEUE_DEPTH_LOW_THRESHOLD", 2000.0))
            except Exception as _se:
                silent_exc(_se, "self_inspector.py:1843", level="debug")
            if _depth > _crit:
                _ttl = max(_ttl, 900.0)
            elif _depth > _high:
                _ttl = max(_ttl, 600.0)
            elif _depth < _low:
                _ttl = min(_ttl, 300.0)
        except Exception as _m64_qe:
            _module_logger.debug(f"[SelfInspector] 自适应TTL队列维度获取失败: {type(_m64_qe).__name__}: {_m64_qe}")
        # ★364刀B3：TTL 决策留痕（最近 50 条）——开闸后要能回答「这一轮 TTL 为什么是 600s」
        try:
            _m364_ttl_events.append({
                "ts": time.time(), "ttl": float(_ttl), "base_ttl": float(_base),
                "cpu": round(float(_cpu), 1), "queue_depth": _depth,
                "cpu_band": ("high" if _cpu > 80.0 else ("mid" if _cpu > 60.0 else "normal")),
            })
            if len(_m364_ttl_events) > 50:
                del _m364_ttl_events[:-50]
        except Exception as _m364te:
            _module_logger.debug(f"[364B3] TTL 决策留痕失败: {type(_m364te).__name__}: {_m364te}")
        return _ttl

    # _m64_t3_adaptive_ttl_done

    def invalidate_scan_cache(self):
        """手动使缓存失效（代码修改后调用）。"""
        self._scan_cache = {}
        self._scan_cache_time = 0.0
        self._scan_cache_invalidations += 1
        _module_logger.info("[SelfInspector] 器官扫描缓存已手动失效")

    def _invalidate_all_caches(self):
        """使所有缓存失效（扫描缓存 + 二级缓存）。代码修改后调用。"""
        self._scan_cache = {}
        self._scan_cache_time = 0.0
        self._scan_cache_invalidations += 1
        self._organ_file_cache = {}
        self._structure_cache = {}
        self._method_info_cache = {}
        _module_logger.info("[SelfInspector] 全部缓存已手动失效")

    def get_scan_cache_stats(self):
        """获取缓存统计信息（命中率/失效次数/缓存大小/年龄）。"""
        _total = self._scan_cache_hits + self._scan_cache_misses
        _hit = (self._scan_cache_hits / _total * 100.0) if _total > 0 else 0.0
        _l2_total = self._scan_cache_l2_hits + self._scan_cache_l2_misses
        _l2_hit = (self._scan_cache_l2_hits / _l2_total * 100.0) if _l2_total > 0 else 0.0
        return {
            "hits": self._scan_cache_hits,
            "misses": self._scan_cache_misses,
            "invalidations": self._scan_cache_invalidations,
            "hit_rate": f"{_hit:.1f}%",
            "cache_size": len(self._scan_cache),
            "cache_age_seconds": (time.time() - self._scan_cache_time) if self._scan_cache else 0.0,
            "scan_cache_l2_hits": self._scan_cache_l2_hits,
            "scan_cache_l2_misses": self._scan_cache_l2_misses,
            "scan_cache_l2_hit_rate": f"{_l2_hit:.1f}%",
            # ★主线第65批 T3/P2：get_method_body 文件级缓存统计（绑文件 mtime）
            "method_body_hits": self._method_body_hits,
            "method_body_misses": self._method_body_misses,
            "method_body_cache_size": len(self._method_body_cache),
        }

    def resolve_organ_file(self, organ_tag: str) -> str | None:

        """
        ★A1修复（主线A）：把「日志中的器官标签」反查为「代码文件绝对路径」。

        背景：LogAnalyzer 从 ERROR/CRITICAL 日志行提取的 organ 标签有多个来源，
        且与 `_scan_all_organs` 的索引键（文件名 basename，如 "PulseHeart"）不一致：
          - pulse.organ.PulseHeart   → PulseFormatter 去掉 "Pulse" 前缀 → "Heart"（英文短名）
          - pulse.organ.代码学习     → organ_name 本身就是中文 → "代码学习"（中文名）
          - pulse.module.ScriptExecutor → 保留模块原名 → "ScriptExecutor"（模块名）
        这三种标签都无法直接命中 `_scan_all_organs()` 的键，导致日志类问题
        （有 organ、无 file/method）无法反查到文件，进而拿不到代码片段、
        永远落入「无代码片段(日志类)」无法修复。

        本方法做多重匹配（按优先级，命中即返回）：
          1. 文件名精确匹配（"PulseHeart" == 键）
          2. 短名匹配（"Heart" == 键去掉 "Pulse" 前缀）
          3. 类名匹配（遍历 classes，类名 == 标签 或 标签 in 类名）
        返回文件绝对路径；无法匹配时返回 None（调用方据此区分「已定位」与「未定位」）。

        安全原则：纯只读反查，无副作用，不修改任何文件。
        """
        if self._scan_cache_enabled and organ_tag:
            _fc = self._organ_file_cache.get(organ_tag)
            if _fc is not None and _fc[1] == self._scan_cache_time:
                self._scan_cache_l2_hits += 1
                return _fc[0]
            self._scan_cache_l2_misses += 1
        if not organ_tag:
            return None
        _file = None
        try:
            _organs = self._scan_all_organs()
            if not _organs:
                return None
            _tag = str(organ_tag).strip()
            # 1. 文件名精确匹配
            if _tag in _organs:
                _file = _organs[_tag].get("file_path") or None
                return _file
            # 2. 短名匹配（"Heart" -> 键 "PulseHeart"）
            for _key, _info in _organs.items():
                if _key.startswith("Pulse") and _key[5:] == _tag:
                    _file = _info.get("file_path") or None
                    return _file
            # 3. 类名匹配（遍历 classes，类名 == 标签 或 标签 in 类名，覆盖中文别名等）
            for _key, _info in _organs.items():
                for _cls in _info.get("classes", []):
                    _cls_name = _cls.get("name", "")
                    if not _cls_name:
                        continue
                    if _cls_name == _tag or _tag in _cls_name:
                        _file = _info.get("file_path") or None
                        return _file
            return None
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::resolve_organ_file L2255", level="debug")
            return None
        finally:
            if self._scan_cache_enabled and _file is not None:
                self._organ_file_cache[organ_tag] = (_file, self._scan_cache_time)

    def get_organ_code_structure(self, organ_name: str | None = None) -> dict[str, Any]:
        """
        获取指定器官或所有器官的代码结构。
        
        Args:
            organ_name: 器官类名（如"PulseLiver"），为None时返回所有器官
        
        Returns:
            代码结构字典
        """
        if self._scan_cache_enabled:
            _sc = self._structure_cache.get(organ_name)
            if _sc is not None and _sc[1] == self._scan_cache_time:
                self._scan_cache_l2_hits += 1
                return _sc[0]
            self._scan_cache_l2_misses += 1
        all_organs = self._scan_all_organs()

        if organ_name:
            _r = all_organs.get(organ_name, {"error": f"未找到器官: {organ_name}"})
        else:
            # 返回摘要：每个器官的方法数量和核心方法列表
            _r = {}
            for name, info in all_organs.items():
                public_methods = [m["name"] for m in info.get("methods", [])
                                if not m["name"].startswith("_")]
                _r[name] = {
                    "method_count": info.get("method_count", 0),
                    "public_methods": public_methods[:10],
                    "directory": info.get("directory", "unknown"),
                }
        if self._scan_cache_enabled:
            self._structure_cache[organ_name] = (_r, self._scan_cache_time)
        return _r

    def get_method_detail(self, organ_name: str, method_name: str) -> dict[str, Any] | None:
        """
        查询指定器官中指定方法的详细信息。
        
        Args:
            organ_name: 器官类名（如"PulseLiver"）
            method_name: 方法名（如"_compress_group"）
        
        Returns:
            方法详细信息字典，包含name、args、doc、line_number
        """
        if self._scan_cache_enabled:
            _mc = self._method_info_cache.get((organ_name, method_name))
            if _mc is not None and _mc[1] == self._scan_cache_time:
                self._scan_cache_l2_hits += 1
                return _mc[0]
            self._scan_cache_l2_misses += 1
        all_organs = self._scan_all_organs()
        organ_info = all_organs.get(organ_name)
        if not organ_info:
            return None

        for method in organ_info.get("methods", []):
            if method["name"] == method_name:
                _r = {
                    "organ": organ_name,
                    **method,
                }
                if self._scan_cache_enabled:
                    self._method_info_cache[(organ_name, method_name)] = (_r, self._scan_cache_time)
                return _r

        return None
    # ========== 自描述信息生成 ==========

    def get_system_summary(self) -> dict[str, Any]:
        """
        获取系统概要信息（公开层级）。
        所有数据均来源于对项目文件和config的只读扫描，不依赖运行时状态。
        """
        try:
            import config
            return {
                "system_name": getattr(config, 'SYSTEM_NAME', '曈曈'),
                "system_version": getattr(config, 'SYSTEM_VERSION', 'v9.5 PulseNet'),
                "creator": getattr(config, 'CREATOR', '小林'),
                "mission": "一个独立的数字化生命；工具和大模型只是协助者，目标是自主理解、自主完善、自主生存。",
                "organ_count": self._get_organ_count(),
                "knowledge_levels": "L1感知→L2认知→L3智慧→L4本能，四级贯通",
                "basic_capabilities": [
                    "身份认知与关系感知",
                    "情绪感知与情感共振",
                    "知识学习与自主演化",
                    "内在沉思与深度推理",
                    "主动表达与社交互动",
                    "自我反思与成长规划",
                ],
            }
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::get_system_summary.3484", level="debug")
            return {
                "system_name": "曈曈",
                "system_version": "v9.5",
                "creator": "小林",
                "mission": "一个独立的数字化生命；工具和大模型只是协助者，目标是自主理解、自主完善、自主生存。",
                "organ_count": self._get_organ_count(),
                "knowledge_levels": "L1感知→L2认知→L3智慧→L4本能，四级贯通",
                "basic_capabilities": ["身份认知", "情绪感知", "知识学习", "深度推理", "主动表达", "自我反思"],
                "error": "config读取失败，使用默认值"
            }

    def get_organ_structure(self) -> dict[str, Any]:
        """
        获取器官体系结构（受限层级）。
        包含：器官分类列表、每类器官数量。
        """
        categories = self._get_organ_categories()
        organ_categories = {}
        total = 0
        for cat_name, organs in categories.items():
            organ_categories[cat_name] = {
                "count": len(organs),
                "organs": organs,
            }
            total += len(organs)

        return {
            "total_organs": total,
            "categories": organ_categories,
            "architecture": "脉冲驱动、去中心化、器官自治",
        }

    def get_knowledge_system(self) -> dict[str, Any]:
        """
        获取知识体系描述（受限层级）。
        包含：知识层级、演化流程、质量防线。
        """
        return {
            "levels": {
                "L1_感知": "原始感知记忆，数量最大，生命周期最短，存储于冷池",
                "L2_认知": "经过压缩和验证的知识，数量中等，存储于温池",
                "L3_智慧": "核心智慧结晶，数量最少、价值最高，永久锁定",
                "L4_本能": "底层思维范式，数量极少，独立快照，只读保护",
            },
            "evolution_flow": "L1感知→肝脏压缩→L2认知→肝脏融合→L3智慧→本能升级→L4本能",
            "quality_defense": [
                "防线一：胃关键词过滤+内容清洗",
                "防线二：肝脏信息密度自检+活性加权",
                "防线三：肾脏淘汰+偏见质疑",
                "防线四：好奇心种子提取+语义质量检查",
            ],
        }

    def get_detailed_structure(self) -> dict[str, Any]:
        """
        获取详细结构信息（私密层级）。
        包含：器官职责描述、通信架构、演化机制。
        """
        categories = self._get_organ_categories()

        # 器官职责映射
        organ_roles = {
            # 核心脏器
            "PulseHeart": "心脏：脉冲调度/心跳维持，五因素心率调制",
            "PulseStomach": "胃：知识消化/安全审查/关键词提取/内容清洗",
            "PulseLiver": "肝：L1→L2压缩/L2→L3融合/矛盾检测/本能升级/逆向激活/周期自检",
            "PulseKidney": "肾：知识淘汰/偏见质疑/主动选择性遗忘",
            "PulseLung": "肺：模型池管理/智能模型选择",
            "PulseBloodVessel": "血管：场数据循环连通性监测/沉默器官巡检",
            # 大脑系统
            "PulseCortex": "大脑皮层：意图识别/四信号融合路由/工具认知/策略生成",
            "PulseInnerWorld": "内在世界：规则推理/五维共振/内在沉思/元认知/认知反思/本质追问",
            "PulseSubconscious": "潜意识：好奇心引擎/梦境推演/五级生命状态机/灵感涌现",
            "PulseReflection": "前额叶：对话复盘/社交反馈感知/反思-学习闭环",
            "PulseRiskPerception": "风险感知：五维风险预判/直觉系统/认知直觉泛化",
            "PulseInterestModel": "兴趣模型：25维兴趣光谱/偏见抑制/情绪调制学习",
            "PulseInitiative": "主动交互：递进式问候/知识分享/关系关怀",
            "QICA": "QICA心智模型：Q→I→C→A四环节三通道意图分类",
            # 感知系统
            "PulseTouch": "触觉：硬件快照/环境感知/热插拔检测",
            "PulseEyes": "眼睛：摄像头掌管/主动推流/五维共振检索",
            "PulseEars": "耳朵：语音监听/意图识别",
            "PulseVisualCortex": "视觉皮层：插件化引擎/人脸检测/视觉记忆",
            # 运动系统
            "PulseMouth": "嘴巴：人格过滤/语音朗读/纯输出",
            "PulseHands": "双手：GPU/CPU动态任务调度",
            "PulseLegs": "双腿：网络抓取/多路并行学习引擎/内置知识兜底",
            "PulseCodeSandbox": "代码沙箱：安全隔离执行/30项黑名单",
            "PulseFileDigester": "文件消化器：77种格式全认知/分级路由",
            "PulseController": "控制器：无头浏览器深度搜索/搜索词预处理/权限校验",
            # 身份系统
            "PulseSelfAwareness": "自我认知：多维关系光谱/知识能力画像/长期生命规划/关系维护",
            "PulseNarrativeSelf": "叙事自我：周期报告/价值观调整/意义建构/叙事一致性维护",
            "PulseEthics": "伦理：安全审查/道德权衡/直觉经验学习",
            "PulseGrowth": "成长：能力评估/进化里程碑追踪",
            "PulsePersonalityKernel": "人格内核：SHA256锁定/不可变锚点",
            # 免疫系统
            "PulseWhiteCell": "白细胞：异常检测/智能攻击判断/免疫记忆",
            "PulseSkin": "皮肤：补丁预检/安全沙箱",
            "PulseThymus": "胸腺：T细胞训练/策略优化",
            "PulseBoneMarrow": "骨髓：错误特征库生成",
            # 内分泌系统
            "PulseHormones": "激素：情绪检测/情感共振/情绪时间线/惯性平滑",
            # 遗传系统
            "PulseEvolution": "进化：影子实验/参数自搜索/自动回滚",
            "PulseDNARepair": "DNA修复：错误修复/补丁生成/经验库",
            "PulseBonding": "情感羁绊：关系记录/好感度管理",
            "PulseConsent": "共同决策：提议/接受/拒绝机制",
            "PulseNurture": "养育：成长阶段管理/教育传承",
            "PulseReproductionEthics": "生育伦理：繁衍前伦理审查",
            # 核心支撑
            "PulseDeviceManager": "设备管理器：硬件能力枚举/设备分配/热插拔状态更新",
            "PulseMetricsCollector": "指标采集器：三级采集/可观测性快照/人体UI数据源",
            "PulseEnergyMetabolism": "能量代谢：四维能力画像/能量水平评估",
            "PulseHealthMonitor": "健康监控：四级异常分级/告警触发",
            "PulseEmergencyHandler": "紧急处理：L3/L4响应/安全模式切换",
            "PulseSpinalCord": "脊髓：器官巡检/存活检测",
            "PulseStressAxis": "应激轴：交感激活/应激恢复",
            "PulseHardwareLauncher": "硬件启动器：硬件等级评估/器官加载计划",
            "PulseInferenceEngine": "推理引擎：统一推理接口/KV缓存",
            "PulseSystemManager": "系统管理器：服务自启停/依赖检测/环境自愈",
            "PulseProprioception": "本体感知：五维本体画像/升级路径建议",
        }

        # 为每个器官匹配职责描述
        organ_details = {}
        for cat_name, organs in categories.items():
            organ_details[cat_name] = {}
            for organ in organs:
                organ_details[cat_name][organ] = organ_roles.get(organ, f"{organ}：框架仿生器官")

        return {
            "organ_details": organ_details,
            "communication": "脉冲广播通信，四层异步调度（L0生命线/L1实时交互/L2认知思考/L3后台自主）",
            "knowledge_evolution": "L1→L2(压缩,30条阈值)→L3(融合,20条阈值,300s冷却)→L4(本能升级,30天冷却)",
            "quality_protection": "四道防线+通用知识纯净框架+信息密度自检+周期自检+误清理恢复",
        }

    def get_project_structure(self) -> dict[str, Any]:
        """
        获取项目目录结构（私密层级）。
        扫描项目根目录，返回文件树。
        """
        if not self._project_root or not os.path.exists(self._project_root):
            return {"error": "项目根目录不可用"}

        return self._scan_directory(self._project_root)
    def _read_file_lines(self, file_path: str):
        """读取文件全部行（带缓存），供签名级检测使用"""
        try:
            _cache = getattr(self, '_ast_content_cache', None)
            if _cache and file_path in _cache:
                _c = _cache[file_path]
            else:
                with open(file_path, encoding="utf-8", errors="ignore") as _f:
                    _c = _f.read()
                if _cache is None:
                    self._ast_content_cache = {}
                self._ast_content_cache[file_path] = _c
            return _c.splitlines()
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::_read_file_lines.3645", level="debug")
            return []

    def _check_mutable_default(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测可变默认参数：def f(x=[]) / y={} 经典 Python 陷阱（跨调用共享默认对象）。
        方法体不含 def 签名行，需从 file_path 的 start_line（def 行）读取签名。"""
        try:
            _lines = self._read_file_lines(file_path)
            if not _lines or start_line < 1 or start_line > len(_lines):
                return
            def_line = _lines[start_line - 1]
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_check_mutable_default L2526", level="debug")
            return
        # 提取 def 签名括号内的参数串（兼容多行签名：取 def 行 + 后续补全括号）
        _sig = def_line
        if _sig.count("(") > _sig.count(")"):
            for _extra in _lines[start_line:start_line + 3]:
                _sig += _extra
                if _sig.count("(") <= _sig.count(")"):
                    break
        _m = re.search(r"\(([^)]*)\)", _sig)
        if not _m:
            return
        _params = _m.group(1)
        # 逐个找 param=[] / param={}（排除 self/cls 及默认值中的等号误判）
        for _pm in re.finditer(r"(\w+)\s*=\s*(\[\]|\{\})", _params):
            _name = _pm.group(1)
            if _name in ("self", "cls"):
                continue
            _line_num = start_line + (1 if _pm.start() >= len(_params) else 0)
            suggestion = self._generate_fix_suggestion("mutable_default", file_path, method, start_line)
            issues.append({
                "file": file_path, "organ": organ, "method": method, "line": start_line,
                "type": "mutable_default",
                "description": f"可变默认参数 {_name}={_pm.group(2)}：默认对象在多次调用间被共享，可能导致状态污染",
                "suggestion": suggestion,
            })

    def _check_hardcoded_abs_path(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测字符串字面量中的硬编码绝对路径（Windows 盘符 / Unix /tmp 等）"""
        pattern = re.compile(r"['\"]([A-Za-z]:[\\/][^'\"]+|/tmp/[^'\"]+|/home/[^'\"]+|/var/[^'\"]+)['\"]")
        for match in pattern.finditer(body):
            line_num = start_line + body[:match.start()].count('\n')
            # 排除文档字符串内的路径示例（出现在三引号 docstring 中的跳过，靠误报库兜底）
            suggestion = self._generate_fix_suggestion("hardcoded_abs_path", file_path, method, line_num)
            issues.append({
                "file": file_path, "organ": organ, "method": method, "line": line_num,
                "type": "hardcoded_abs_path",
                "description": f"硬编码绝对路径: {match.group(1)[:40]}，跨环境不可移植",
                "suggestion": suggestion,
            })

    def _check_print_debug(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测方法体内的 print 调试残留（框架核心代码应统一走 self._log 后台日志）。
        用 [ tab* ] 而非空白+ 避免 _read_method_body 首行去缩进导致的漏检。"""
        pattern = re.compile(r'(?m)^[ \t]*(?:print|pprint)\s*\(')
        for match in pattern.finditer(body):
            line_num = start_line + body[:match.start()].count('\n')
            suggestion = self._generate_fix_suggestion("print_debug", file_path, method, line_num)
            issues.append({
                "file": file_path, "organ": organ, "method": method, "line": line_num,
                "type": "print_debug",
                "description": "方法体内存在 print/pprint 调试输出，建议改为 self._log 后台日志",
                "suggestion": suggestion,
            })

    def _generate_fix_suggestion(self, issue_type: str, file_path: str,
                                   method: str, line: int) -> str:
        """
        根据问题类型生成具体的修复建议。
        
        Args:
            issue_type: 问题类型
            file_path: 文件路径
            method: 方法名
            line: 行号
        
        Returns:
            具体的修复建议文本
        """
        file_name = os.path.basename(file_path) if file_path else "未知文件"

        suggestions = {
            # ★493.159 刀3：补 158 的 fallback 瑕疵（158 只加了检测器，没加建议模板）
            "comparison_with_none": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"用 `== None` / `!= None` 比较 None（E711 反模式）。"
                f"建议：改 `is None` / `is not None` —— 避免触发自定义 `__eq__` 的重载歧义。"
            ),
            "silent_exception": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"存在静默异常捕获(except Exception: pass)。"
                f"建议：至少记录异常日志 self._log(LogLevel.ERROR, f'异常: {{e}}')，"
                f"或限定具体异常类型(如 except ValueError)。"
            ),
            "lock_with_emit": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"可能存在锁内发射脉冲(self._emit 在 self._lock 代码块内)。"
                f"建议：将 self._emit 移至锁外，避免潜在死锁。"
                f"参考：CODE_STYLE AP8——锁内禁止发射脉冲。"
            ),
            "long_method": (
                f"{file_name} 的 {method} 方法过长(>200行)，"
                f"建议：将部分逻辑提取为独立的私有方法，"
                f"如 _handle_xxx、_process_xxx 等，提高可读性和可维护性。"
            ),
            "status_request_duplicate": (
                f"{file_name} 的 _on_status_request 方法未统一调用 self.get_stats()，"
                f"存在代码重复。建议：修改为 return self.get_stats()，"
                f"消除重复。参考：CODE_STYLE AP6。"
            ),
            "bare_except": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"使用了裸 except: 语句，可能捕获系统异常。"
                f"建议：改为 except Exception: 并记录日志。"
            ),
            "unsafe_eval": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"使用了 eval/exec，存在任意代码执行风险。"
                f"建议：改用 ast.parse + 白名单节点类型做受限求值。"
            ),
            "no_timeout_http": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"网络请求未设置 timeout，可能挂死线程。"
                f"建议：为 requests/urlopen 增加 timeout=30。"
            ),
            "unbounded_deque": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"使用了无 maxlen 的 deque，可能内存无限增长。"
                f"建议：改为 deque(maxlen=N) 限制容量。"
            ),
            "subprocess_shell": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"subprocess 使用 shell=True，存在命令注入风险。"
                f"建议：改为参数列表形式 subprocess.run([...], shell=False)。"
            ),
            "thread_no_daemon": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"创建线程未设置 daemon=True，进程退出时可能残留线程。"
                f"建议：threading.Thread(..., daemon=True)。"
            ),
            "sql_injection": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"SQL 语句通过字符串拼接变量，存在 SQL 注入风险。"
                f"建议：使用参数化查询（占位符 + 参数列表）。"
            ),
            "periodic_task_no_reentry": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"周期任务方法缺少重入守卫。"
                f"建议：增加 _in_progress 标志，进入时置 True、finally 中置 False。"
            ),
            "resource_no_close": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"创建了连接/会话资源但未在同一方法内关闭。"
                f"建议：使用 with 语句或在 finally 中调用 close()。"
            ),
            "cross_module_singleton_call": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"直接调用其他模块单例的方法（get_xxx().method()），绕过脉冲总线。"
                f"建议：优先通过脉冲事件通信，必要时在 stop 中断开并保持契约清晰。"
            ),
            "busy_loop_no_exit": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"存在 while True 死循环且缺少退出信号（break/return/sleep/停止检查）。"
                f"建议：加入 break/return 退出条件，或 time.sleep 让步，或检查 _stop_requested 停止标志。"
            ),
            "non_atomic_write": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"直接以写模式打开文件，未采用原子写。"
                f"建议：写入临时文件后 os.replace 原子落盘，防止断电/异常损坏数据。参考：CODE_STYLE AP 快照原子写。"
            ),
            "bare_return_none_in_except": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"except 块内直接 return None 且无日志，静默吞异常。"
                f"建议：记录异常日志 self._log(LogLevel.ERROR, ...) 后再返回，让失败可观测。"
            ),
            "mutable_default": (
                f"在 {file_name} 的 {method} 方法中存在可变默认参数"
                f"(def xxx(list_arg=[] 或 dict_arg={{}}))。"
                f"建议：改为 None 哨兵值，函数体内再初始化，"
                f"避免默认对象在多次调用间被共享修改。"
            ),
            "hardcoded_abs_path": (
                f"在 {file_name} 的 {method} 方法第{line}行附近存在硬编码绝对路径"
                f"(如 D:\\ 或 C:/ 或 /tmp/)。"
                f"建议：改用 os.path.join(项目根目录/系统临时目录) 动态拼接，"
                f"或通过 config 统一配置，保证跨环境可移植。"
            ),
            "print_debug": (
                f"在 {file_name} 的 {method} 方法第{line}行附近存在 print 调试输出。"
                f"建议：改用框架日志 self._log(LogLevel.INFO/DEBUG, ...) 统一输出，"
                f"避免控制台噪音并保留后台可检索日志。"
            ),
            "unjoined_thread": (
                f"在 {file_name} 的 {method} 方法第{line}行附近，"
                f"启动线程后未 join 且未设 daemon，可能线程泄漏。"
                f"建议：设 daemon=True，或记录线程引用以便 stop 时 join 回收。"
            ),
        }

        return suggestions.get(
            issue_type,
            f"在 {file_name} 的 {method} 方法中发现 {issue_type} 类型的问题，建议进一步审查。"
        )

    # ========== ★第134批 T-134c：三检测器（B1/B2/B3，B4 已由 T-133c 覆盖） ==========

    # ---- 通用辅助 ----

    def _si_issue(self, detector: str, itype: str, desc: str, root: str, file: str = "") -> dict:
        """统一问题条目（与既有 _detect_* 返回结构兼容）。"""
        return {
            "type": itype,
            "detector": detector,
            "severity": "medium",
            "description": desc,
            "suggestion": "复核近期变更，确认是否为预期增长或异常膨胀",
            "file": file or "",
            "organ": "",
            "method": "",
            "line": 0,
        }

    def _si_walk_py(self):
        """产出非排除源码 .py 的 (abspath, relpath)。

        排除：根级 data/（运行时数据，非源码）、备份/临时树（.bak*/backups/tmp/
        code_backups）、.git/.workbuddy。保留 nucleus/data（源码）。
        """
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for _dp, _dn, _fn in os.walk(_root):
            _rel_dp = os.path.relpath(_dp, _root)
            _dn[:] = [d for d in _dn if self._si_dir_allowed(_rel_dp, d)]
            for _f in _fn:
                if not _f.endswith(".py"):
                    continue
                _ap = os.path.join(_dp, _f)
                yield _ap, os.path.relpath(_ap, _root)

    def _si_dir_allowed(self, rel_parent: str, name: str) -> bool:
        _path = os.path.join(rel_parent, name) if rel_parent else name
        _parts = _path.split(os.sep)
        if _parts[0] == "data":
            return False  # 根级 data/ 是运行时数据，非源码
        for _p in _parts:
            if _p in SCAN_EXCLUDE_DIR_BASENAMES:
                return False
            if _p.startswith(tuple(SCAN_EXCLUDE_PREFIX)) or _p.startswith(".bak"):
                return False
            if _p in (".git", ".workbuddy"):
                return False
        return True

    def _si_count_loc(self) -> int:
        """源码总行数（B2 的 l1 执法前提用）。"""
        _n = 0
        for _ap, _rel in self._si_walk_py():
            try:
                with open(_ap, "r", encoding="utf-8", errors="replace") as _f:
                    _n += sum(1 for _ in _f)
            except OSError as _e:
                silent_exc(_e, "self_inspector.py:_si_count_loc", level="debug")
        return _n

    def _si_collect_metrics(self):
        """行数 + silent_exc( 调用计数 + 每文件行数（B1 趋势账 per_file 维度），单次遍历。"""
        _loc = 0
        _silent = 0
        _per_file = {}
        _pat = re.compile(r"silent_exc\(")
        for _ap, _rel in self._si_walk_py():
            try:
                _floc = 0
                with open(_ap, "r", encoding="utf-8", errors="replace") as _f:
                    for _line in _f:
                        _loc += 1
                        _floc += 1
                        if _pat.search(_line):
                            _silent += 1
                _per_file[_rel] = _floc
            except OSError as _e:
                silent_exc(_e, "self_inspector.py:_si_collect_metrics", level="debug")
        return _loc, _silent, _per_file

    def _m436_memo(self, detector: str, path: str, compute):
        """★436刀1：按 **(mtime, size)** 缓存单文件检测结果，文件没改就复用上次结果。

        `detector`：检测器名（同一文件在不同检测器的结果不同，必须分开存）。
        `compute`：`() -> 结果`，只在缓存未命中时调用（内部才是真正的读文件+ast.parse）。
        失效：stat 变化 / 文件消失 ⇒ 重算；stat 失败 ⇒ **不缓存**，直接算（不猜）。
        """
        if not getattr(self, "_m436_cache_on", True):
            return compute()
        try:
            _st = os.stat(path)
            _cur = (float(_st.st_mtime), int(_st.st_size))
        except OSError as _e:
            silent_exc(_e, where="nucleus.self_inspector._m436_memo stat", level="debug")
            return compute()
        _key = (detector, path)
        _hit = self._m436_result_cache.get(_key)
        if _hit is not None and _hit[0] == _cur:
            return _hit[1]
        _val = compute()
        self._m436_result_cache[_key] = (_cur, _val)
        return _val

    def _m436_probe_god_file(self, path: str) -> dict:
        """★436刀1：单文件 loc + 分支数（god_file 检测的最小结果，供 (mtime,size) 缓存）。"""
        with open(path, "r", encoding="utf-8", errors="replace") as _f:
            _src = _f.read()
        _lines = _src.count("\n") + (1 if _src and not _src.endswith("\n") else 0)
        return {"loc": _lines, "branches": self._si_count_branches(_src)}

    def _m436_probe_unreachable(self, path: str, rel_key: str, root: str) -> list:
        """★436刀1：单文件不可达语句列表（供 (mtime,size) 缓存）。"""
        with open(path, "r", encoding="utf-8", errors="replace") as _f:
            _src = _f.read()
        _tree = self._m436_tree(_src, path)
        _out: list = []
        self._si_scan_unreachable_block(_tree.body, _out, rel_key, root, rel_key)
        return _out

    def _m436_probe_cc(self, path: str) -> list:
        """★436刀1：单文件 radon CC 块（供 (mtime,size) 缓存）。"""
        with open(path, "r", encoding="utf-8", errors="replace") as _f:
            _src = _f.read()
        return self._si_cc_blocks(_src)

    def _m436_tree(self, src: str, filename: str = "<self_inspector>"):
        """★436刀1：源码 → AST，按内容 hash 缓存（**四个检测器共享同一棵树**）。

        key = `("tree", len(src), hash(src))`；容量 0 /
        `ENABLE_M436_AST_SHARED_CACHE=False` ⇒ 逐字回退「每次 ast.parse」。
        满容后不再写入（保留已有命中），绝不清表——清表会让下一轮全部重解析。
        """
        if self._m436_tree_cache_max <= 0:
            return ast.parse(src, filename=filename)
        _key = ("tree", len(src), hash(src))
        _hit = self._m436_tree_cache.get(_key)
        if _hit is not None:
            return _hit
        _tree = ast.parse(src, filename=filename)
        if len(self._m436_tree_cache) < self._m436_tree_cache_max:
            self._m436_tree_cache[_key] = _tree
        return _tree

    def _si_count_branches(self, src: str) -> int:
        """AST 分支节点计数（B3 用）。★436刀1：改走共享缓存。"""
        try:
            _tree = self._m436_tree(src)
        except (SyntaxError, ValueError) as _e:
            silent_exc(_e, "self_inspector.py:_si_count_branches", level="debug")
            return 0
        _n = 0
        for _node in ast.walk(_tree):
            if isinstance(_node, (ast.If, ast.For, ast.While, ast.With, ast.Try,
                                  ast.IfExp, ast.BoolOp, ast.ExceptHandler)):
                _n += 1
        return _n

    def _si_read_jsonl(self, path: str) -> list[dict]:
        _out = []
        if not os.path.exists(path):
            return _out
        try:
            with open(path, "r", encoding="utf-8") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _out.append(json.loads(_line))
                    except ValueError as _m369_e:
                        silent_exc(_m369_e, where="nucleus/self_inspector.py:_si_read_jsonl", level="debug")
                        continue
        except OSError as _e:
            silent_exc(_e, "self_inspector.py:_si_read_jsonl", level="debug")
        return _out

    # ---- B1 silent_growth ----

    def _detect_silent_growth(self) -> list[dict]:
        """B1 silent_growth：趋势账 + 6h 节流 + boot 静默；首扫建基线，周增超阈告警。"""
        _now = time.time()
        if _now - self._boot_ts < SELF_INSPECTOR_BOOT_SILENCE_SEC:
            return []
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _hist = os.path.join(_root, SELF_INSPECTOR_HISTORY_PATH)
        _entries = self._si_read_jsonl(_hist)
        _loc, _silent, _per_file = self._si_collect_metrics()
        if not _entries:
            self._si_append_jsonl(_hist, {"ts": _now, "loc": _loc, "silent": _silent, "per_file": _per_file})
            return []
        if _now - float(_entries[-1].get("ts", 0)) < SELF_INSPECTOR_B1_THROTTLE_SEC:
            return []  # 6h 节流，未到采样点
        self._si_append_jsonl(_hist, {"ts": _now, "loc": _loc, "silent": _silent, "per_file": _per_file})
        _week_ago = _now - 7 * 86400
        _base = None
        for _e in _entries:
            if float(_e.get("ts", 0)) <= _week_ago:
                _base = _e
        if _base is None:
            return []  # 不足一周基线，不告警
        _issues: list[dict] = []
        _loc_delta = _loc - int(_base.get("loc", 0))
        if _loc_delta > SELF_INSPECTOR_B1_WEEKLY_LOC_DELTA:
            _issues.append(self._si_issue(
                "silent_growth", "code_loc_weekly_growth",
                f"代码行数周增 {_loc_delta}（>{SELF_INSPECTOR_B1_WEEKLY_LOC_DELTA}），疑似快速膨胀", _root))
        _b_silent = int(_base.get("silent", 0))
        if _b_silent > 0:
            _rise = (_silent - _b_silent) / _b_silent * 100.0
            if _rise > SELF_INSPECTOR_B1_SILENT_RISE_PCT:
                _issues.append(self._si_issue(
                    "silent_growth", "silent_except_weekly_rise",
                    f"静默计数周升 {_rise:.1f}%（>{SELF_INSPECTOR_B1_SILENT_RISE_PCT}%），疑错误被静默吞掉", _root))
        return _issues

    def _si_append_jsonl(self, path: str, rec: dict) -> None:
        try:
            _d = os.path.dirname(path)
            if _d:
                os.makedirs(_d, exist_ok=True)
            with open(path, "a", encoding="utf-8") as _f:
                _f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as _e:
            silent_exc(_e, "self_inspector.py:_si_append_jsonl", level="warning")

    # ---- B2 l3_inversion ----

    def _detect_l3_inversion(self) -> list[dict]:
        """B2 l3_inversion：监控框架运行态时间戳（data/runtime_state.json 顶层 timestamp）。

        boot 静默 + l1<400 不执法；时间戳陈旧 > SELF_INSPECTOR_B2_STALE_SEC(300s) 告警
        （框架停止运行 5 分钟内报警）。单一数据源为框架周期性写入的 runtime_state.json
        顶层 timestamp，不再自建 data/mnemosyne/l3_heartbeat.timestamp。
        运行态快照缺失或 timestamp 为空/解析失败 → 视为未初始化，不告警（避免误报）。
        兼容 epoch 秒（数值）与 ISO 字符串两种格式。
        """
        _now = time.time()
        if _now - self._boot_ts < SELF_INSPECTOR_BOOT_SILENCE_SEC:
            return []
        if self._si_count_loc() < SELF_INSPECTOR_B2_L1_FLOOR:
            return []
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _rs = os.path.join(_root, "data", "runtime_state.json")
        if not os.path.exists(_rs):
            # 运行态快照缺失：首扫/未初始化，不告警（避免误报）
            return []
        try:
            with open(_rs, "r", encoding="utf-8") as _f:
                _d = json.load(_f)
            _ts_raw = _d.get("timestamp")
            if _ts_raw is None:
                return []
            if isinstance(_ts_raw, (int, float)):
                _last_ts = float(_ts_raw)
            else:
                _last_ts = datetime.fromisoformat(str(_ts_raw)).timestamp()
        except (OSError, ValueError, TypeError) as _e:
            silent_exc(_e, "self_inspector.py:_detect_l3_inversion[read_rs]", level="debug")
            return []
        _gap = _now - _last_ts
        if _gap > SELF_INSPECTOR_B2_STALE_SEC:
            return [self._si_issue(
                "l3_inversion", "runtime_state_stale",
                f"框架运行态时间戳陈旧 {_gap:.0f}s（阈值 {SELF_INSPECTOR_B2_STALE_SEC}s），"
                f"疑似框架停滞/宕机", _root)]
        return []

    # ---- B3 god_file ----

    def _detect_god_file(self) -> list[dict]:
        """B3 god_file：独立行数 + AST 分支计数；ceiling 豁免制（首扫记基线，> +5% 才报）。

        豁免表 GOD_FILE_EXEMPT（核心名单，补丁改不动）不参与膨胀告警。
        """
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _base_path = os.path.join(_root, SELF_INSPECTOR_B3_BASELINE_REL)
        _baseline = self._si_read_god_baseline(_base_path)
        _issues: list[dict] = []
        _cur: dict[str, dict] = {}
        for _ap, _rel in self._si_walk_py():
            if os.path.basename(_ap) in GOD_FILE_EXEMPT:
                continue
            try:
                # ★436刀1：按 (mtime,size) 缓存 loc/branches，文件没改就不再解析
                _probe = self._m436_memo(
                    "god_file", _ap, lambda _p=_ap: self._m436_probe_god_file(_p))
            except OSError as _m369_e:
                silent_exc(_m369_e, where="nucleus/self_inspector.py:_detect_god_file", level="debug")
                continue
            _lines = _probe["loc"]
            _branches = _probe["branches"]
            _cur[_rel] = _probe
            if not _baseline:
                continue
            _b = _baseline.get(_rel)
            if not _b:
                continue
            _loc_b = _b.get("loc", 0)
            _br_b = _b.get("branches", 0)
            # ★323批刀3（P-14）：**施工中的热改文件不计 ceiling**——补丁刚落地、
            #   行数自然上涨，立刻再招一条 loc/branch ceiling 补丁＝自我打转。
            #   单独记数（不进自动分诊），供"被排除多少"可核。
            if _is_hot_edit(_ap):
                _M323_HOT_SKIP["total"] += 1
                _M323_HOT_SKIP["by_file"][_rel] = _M323_HOT_SKIP["by_file"].get(_rel, 0) + 1
                continue
            if _loc_b > 0:
                _loc_rise = (_lines - _loc_b) / _loc_b * 100.0
                if _loc_rise > SELF_INSPECTOR_B3_CEILING_PCT:
                    _issues.append(self._si_issue(
                        "god_file", "loc_ceiling_exceeded",
                        f"{_rel} 行数较基线 +{_loc_rise:.1f}%（>{SELF_INSPECTOR_B3_CEILING_PCT}%）", _root, file=_ap))
            if _br_b > 0:
                _br_rise = (_branches - _br_b) / _br_b * 100.0
                if _br_rise > SELF_INSPECTOR_B3_CEILING_PCT:
                    _issues.append(self._si_issue(
                        "god_file", "branch_ceiling_exceeded",
                        f"{_rel} 分支数较基线 +{_br_rise:.1f}%（>{SELF_INSPECTOR_B3_CEILING_PCT}%）", _root, file=_ap))
        if _baseline is not None:
            self._si_write_god_baseline(_base_path, _cur)
        return _issues

    def _si_read_god_baseline(self, path: str):
        """★493.472 WP3：guard 开时损坏归档+WARNING+返回 None（调用侧跳过回写）。"""
        try:
            from nucleus.data.m49472_utils import switch_on as _m49472_gon, archive_corrupted as _m49472_arch
            _guard_on = bool(_m49472_gon("ENABLE_M49470_GOD_BASELINE_GUARD", True))
        except Exception as _e_sw:
            silent_exc(_e_sw, "self_inspector.py:_si_read_god_baseline.switch", level="debug")
            _guard_on = False
        if _guard_on:
            if not os.path.exists(path):
                return {}
            try:
                with open(path, "r", encoding="utf-8") as _f:
                    _v = json.load(_f)
                if isinstance(_v, dict):
                    return _v
                _err = "root_not_dict"
            except (OSError, ValueError) as _e:
                _err = f"{type(_e).__name__}: {_e}"
                try:
                    from nucleus.data.m49472_utils import archive_corrupted as _m49472_arch2
                    _root_arch = getattr(self, "_project_root", None) or os.path.dirname(
                        os.path.dirname(os.path.abspath(__file__)))
                    _dst = _m49472_arch2(path, root=_root_arch)
                    import logging as _lg
                    _lg.getLogger("pulse.self_inspector").warning(
                        "[493.472][WP3] god_baseline 损坏已归档 path=%s dst=%s err=%s",
                        path, _dst, _err)
                except Exception as _e_arch:
                    silent_exc(_e_arch, "self_inspector.py:_si_read_god_baseline.archive", level="warning")
                return None
            try:
                from nucleus.data.m49472_utils import archive_corrupted as _m49472_arch3
                _root_arch = getattr(self, "_project_root", None) or os.path.dirname(
                    os.path.dirname(os.path.abspath(__file__)))
                _dst = _m49472_arch3(path, root=_root_arch)
                import logging as _lg
                _lg.getLogger("pulse.self_inspector").warning(
                    "[493.472][WP3] god_baseline 非 dict 已归档 path=%s dst=%s", path, _dst)
            except Exception as _e_arch2:
                silent_exc(_e_arch2, "self_inspector.py:_si_read_god_baseline.archive2", level="warning")
            return None
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as _f:
                    _v = json.load(_f)
                if isinstance(_v, dict):
                    return _v
        except (OSError, ValueError) as _e:
            silent_exc(_e, "self_inspector.py:_si_read_god_baseline", level="debug")
        return {}

    def _m49472_merge_monotonic(self, old: dict, new: dict) -> tuple[dict, bool]:
        """★493.472 WP3：单调基线合并（数值只升不降；检测到回退保留旧值并记 degraded）。"""
        _out = dict(new) if isinstance(new, dict) else {}
        _degraded = False
        if not isinstance(old, dict):
            return _out, False
        for _k, _ov in old.items():
            if _k not in _out:
                _out[_k] = _ov
                continue
            _nv = _out[_k]
            if isinstance(_ov, dict) and isinstance(_nv, dict):
                _merged = dict(_nv)
                for _sk, _osv in _ov.items():
                    if _sk not in _merged:
                        _merged[_sk] = _osv
                        continue
                    _nsv = _merged[_sk]
                    if (isinstance(_osv, (int, float)) and not isinstance(_osv, bool)
                            and isinstance(_nsv, (int, float)) and not isinstance(_nsv, bool)):
                        if _nsv < _osv:
                            _merged[_sk] = _osv
                            _degraded = True
                    elif _nsv != _osv:
                        _merged[_sk] = _nsv
                _out[_k] = _merged
            elif (isinstance(_ov, (int, float)) and not isinstance(_ov, bool)
                  and isinstance(_nv, (int, float)) and not isinstance(_nv, bool)
                  and _nv < _ov):
                _out[_k] = _ov
                _degraded = True
        return _out, _degraded

    def god_baseline_status(self) -> dict:
        return dict(getattr(self, "_m49472_god_baseline_status", {}) or {})

    def _si_write_god_baseline(self, path: str, baseline: dict) -> None:
        try:
            from nucleus.data.m49472_utils import switch_on as _m49472_gon2
            _guard_on = bool(_m49472_gon2("ENABLE_M49470_GOD_BASELINE_GUARD", True))
            _mono_on = bool(_m49472_gon2("M49470_GOD_BASELINE_MONOTONIC", False))
            if not isinstance(baseline, dict):
                baseline = {}
            if _guard_on and _mono_on:
                try:
                    _old = self._si_read_god_baseline(path)
                except Exception as _e_old:
                    silent_exc(_e_old, "self_inspector.py:_si_write_god_baseline.mono_read", level="debug")
                    _old = {}
                if isinstance(_old, dict) and _old:
                    baseline, _deg = self._m49472_merge_monotonic(_old, baseline)
                    self._m49472_god_baseline_status = {
                        "degraded": bool(_deg), "detector": os.path.basename(path),
                        "ts": time.time()}
                    if _deg:
                        import logging as _lg
                        _lg.getLogger("pulse.self_inspector").warning(
                            "[493.472][WP3] god_baseline 单调检测到回退，保留旧基线并记 degraded path=%s",
                            path)
            _d = os.path.dirname(path)
            if _d:
                os.makedirs(_d, exist_ok=True)
            # ★365刀F1：刷新留痕（**在写盘前**读旧值，才能记到 before/after 两个数）。
            #   只观测：不改写盘行为、不改判据、不阻断；策略是否调整另立裁决。
            try:
                _prev = self._si_read_god_baseline(path)
                _M365_BASELINE_TRACE.append({
                    "ts": time.time(),
                    "detector": os.path.basename(path),
                    "before": (len(_prev) if isinstance(_prev, dict) else None),
                    "after": (len(baseline) if isinstance(baseline, dict) else None),
                })
                if len(_M365_BASELINE_TRACE) > _M365_BASELINE_TRACE_MAX:
                    del _M365_BASELINE_TRACE[:-_M365_BASELINE_TRACE_MAX]
            except Exception as _te:
                silent_exc(_te, "self_inspector.py:_si_write_god_baseline trace", level="debug")
            if _guard_on:
                from nucleus.data.atomic_io import atomic_write_json as _m49472_aw
                _m49472_aw(path, baseline, ensure_ascii=False, fsync=True,
                            explicit=True, component="self_inspector._si_write_god_baseline")
            else:
                with open(path, "w", encoding="utf-8") as _f:
                    json.dump(baseline, _f, ensure_ascii=False)
        except OSError as _e:
            silent_exc(_e, "self_inspector.py:_si_write_god_baseline", level="warning")

    # ---- ★第136批 T-136c：import cycles（Tarjan 强连通分量） ----
    def _si_resolve_import_mods(self, src: str) -> tuple[list[str], list[str]]:
        """抽取单文件源码中的 import 模块名，**按边层级分账**（★第140批 T-140c②）。

        返回 ``(module_level, function_level)`` 两个列表：
          - ``module_level``：模块顶层（含类体直接语句，但不含函数/方法体）的 import。
            只有这一层才可能构成**真·模块级循环**（import 期死锁）。
          - ``function_level``：函数/方法体内的延迟 import。运行时才执行，不会造成
            import 期死锁，属**观察账**，不参与环判定。

        相对导入无法可靠解析，两层均跳过（避免误判环）。
        """
        _module_level: list[str] = []
        _function_level: list[str] = []
        try:
            _tree = self._m436_tree(src)
        except (SyntaxError, ValueError) as _e:
            silent_exc(_e, "self_inspector.py:_si_resolve_import_mods", level="debug")
            return _module_level, _function_level

        def _collect(_node) -> None:
            for _sub in ast.iter_child_nodes(_node):
                if isinstance(_sub, ast.Import):
                    for _a in _sub.names:
                        _module_level.append(_a.name)
                elif isinstance(_sub, ast.ImportFrom):
                    if _sub.level and _sub.level > 0:
                        continue  # 相对导入无法可靠解析，跳过
                    if _sub.module:
                        _module_level.append(_sub.module)
                elif isinstance(_sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    # 函数体内的 import 记入观察账
                    for _inner in ast.walk(_sub):
                        if isinstance(_inner, ast.Import):
                            for _a in _inner.names:
                                _function_level.append(_a.name)
                        elif isinstance(_inner, ast.ImportFrom):
                            if _inner.level and _inner.level > 0:
                                continue
                            if _inner.module:
                                _function_level.append(_inner.module)
                elif isinstance(_sub, ast.ClassDef):
                    # 类体直接语句按模块级计；类内方法体按函数级计
                    _collect(_sub)

        _collect(_tree)
        return _module_level, _function_level

    def _find_import_cycles(self) -> list[tuple[str, ...]]:
        """Tarjan 强连通分量：返回所有 size>=2 的**模块级**内部模块环。

        ★第140批 T-140c②：图只连**模块级边**（import 期真正会触发的边）。
        函数体内延迟 import 记入 ``self._si_import_cycles_observed``（观察账），
        不参与环判定——它们运行期才执行，不构成 import 期死锁。
        """
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _mod_to_file: dict[str, str] = {}
        _file_to_mod: dict[str, str] = {}
        _file_src: dict[str, str] = {}
        for _ap, _rel in self._si_walk_py():
            _rel_nopy = _rel.removesuffix(".py")
            if os.path.basename(_rel_nopy) == "__init__":
                _mod = _rel_nopy[: -len("__init__")].rstrip(".")
            else:
                _mod = _rel_nopy.replace(os.sep, ".")
            _mod_to_file[_mod] = _ap
            _file_to_mod[_ap] = _mod
            try:
                with open(_ap, "r", encoding="utf-8", errors="replace") as _f:
                    _file_src[_ap] = _f.read()
            except OSError as _e:
                silent_exc(_e, "self_inspector.py:_find_import_cycles", level="debug")
        _graph: dict[str, set[str]] = {_m: set() for _m in _mod_to_file}
        _observed: list[tuple[str, str, str]] = []  # (src_mod, dst_mod, edge_kind)
        for _ap, _src in _file_src.items():
            _m = _file_to_mod.get(_ap)
            if not _m:
                continue
            # ★436刀1：按 (mtime,size) 缓存 import 抽取结果（文件没改就不再 ast.parse）
            _mods, _fn_mods = self._m436_memo(
                "imports", _ap, lambda _s=_src: self._si_resolve_import_mods(_s))

            def _resolve(_im: str):
                _parts = _im.split(".")
                for _i in range(len(_parts), 0, -1):
                    _cand = ".".join(_parts[:_i])
                    if _cand in _mod_to_file:
                        return _cand
                return None

            for _im in _mods:
                _target = _resolve(_im)
                if _target and _target != _m:
                    _graph[_m].add(_target)
            for _im in _fn_mods:
                _target = _resolve(_im)
                if _target and _target != _m:
                    _observed.append((_m, _target, "function_level"))
        self._si_import_cycles_observed = _observed
        # Tarjan 强连通分量
        _idx_counter = [0]
        _stack: list[str] = []
        _onstack: dict[str, bool] = {}
        _idx: dict[str, int] = {}
        _low: dict[str, int] = {}
        _sccs: list[tuple[str, ...]] = []

        def _strongconnect(v: str) -> None:
            _idx[v] = _idx_counter[0]
            _low[v] = _idx_counter[0]
            _idx_counter[0] += 1
            _stack.append(v)
            _onstack[v] = True
            for _w in _graph.get(v, ()):
                if _w not in _idx:
                    _strongconnect(_w)
                    _low[v] = min(_low[v], _low[_w])
                elif _onstack.get(_w):
                    _low[v] = min(_low[v], _idx[_w])
            if _low[v] == _idx[v]:
                _comp: list[str] = []
                while True:
                    _w = _stack.pop()
                    _onstack[_w] = False
                    _comp.append(_w)
                    if _w == v:
                        break
                if len(_comp) >= 2:
                    _sccs.append(tuple(sorted(_comp)))

        for _v in list(_graph.keys()):
            if _v not in _idx:
                _strongconnect(_v)
        self._si_mod_to_file = _mod_to_file
        return _sccs

    def _detect_import_cycles(self) -> list[dict]:
        """C1：import 循环依赖检测器（★第140批 T-140c② 边层级分账）。

        只检测**模块级**环（import 期死锁风险）。函数体内延迟 import 构成的
        「环」记入 ``self._si_import_cycles_observed`` 观察账，不告警——它们在
        运行期才执行，不会造成 import 期死锁。首扫把现有模块级环记基线，
        新增环才告警。
        """
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _base_path = os.path.join(_root, SELF_INSPECTOR_C1_BASELINE_REL)
        _cycles = self._find_import_cycles()
        _cur: dict[str, list[str]] = {}
        for _c in _cycles:
            _cur[":".join(_c)] = list(_c)
        _baseline = self._si_read_god_baseline(_base_path)
        if _baseline is None:
            return []
        if not _baseline:
            self._si_write_god_baseline(_base_path, _cur)
            return []
        _issues: list[dict] = []
        for _key, _mods in _cur.items():
            if _key not in _baseline:
                _issues.append(self._si_issue(
                    "import_cycles", "new_import_cycle",
                    f"新增 import 循环依赖：{' ↔ '.join(_mods)}", _root,
                    file=getattr(self, "_si_mod_to_file", {}).get(_mods[0], "")))
        return _issues

    # ---- ★第136批 T-136d：不可达代码（AST 扫描 return/raise 后同块死语句） ----
    def _si_is_meaningful_stmt(self, stmt) -> bool:
        if isinstance(stmt, ast.Pass):
            return False
        if isinstance(stmt, ast.Expr) and isinstance(getattr(stmt, "value", None), ast.Constant) \
                and isinstance(stmt.value.value, str):
            return False  # docstring / 纯字符串常量
        return True

    def _si_scan_unreachable_block(self, stmts, issues, fname, root, mod_file) -> None:
        _terminated = False
        for _s in stmts:
            if _terminated:
                if self._si_is_meaningful_stmt(_s):
                    _line = getattr(_s, "lineno", 0)
                    issues.append(self._si_issue(
                        "unreachable_code", "dead_code_after_return",
                        f"{fname}:{_line} return/raise 之后的不可达语句（{type(_s).__name__}）",
                        root, file=mod_file))
                self._si_scan_subblocks(_s, issues, fname, root, mod_file)
                continue
            if isinstance(_s, (ast.Return, ast.Raise)):
                _terminated = True
                continue
            self._si_scan_subblocks(_s, issues, fname, root, mod_file)

    def _si_scan_subblocks(self, node, issues, fname, root, mod_file) -> None:
        for _field, _val in ast.iter_fields(node):
            if isinstance(_val, list):
                _sub = [e for e in _val if isinstance(e, ast.stmt)]
                if _sub:
                    self._si_scan_unreachable_block(_sub, issues, fname, root, mod_file)
                for _e in _val:
                    if isinstance(_e, ast.ExceptHandler):
                        self._si_scan_unreachable_block(_e.body, issues, fname, root, mod_file)
            elif isinstance(_val, ast.ExceptHandler):
                self._si_scan_unreachable_block(_val.body, issues, fname, root, mod_file)

    def _detect_unreachable_code(self) -> list[dict]:
        """D1：不可达代码检测器。首扫把现有死语句记基线，新增才告警。"""
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _base_path = os.path.join(_root, SELF_INSPECTOR_D1_BASELINE_REL)
        _issues: list[dict] = []
        for _ap, _rel in self._si_walk_py():
            # ★第138批 T-138c：基线键用**相对路径 + '/' 分隔**（跨机可移植）
            _rel_key = _rel.replace(os.sep, "/")
            try:
                # ★436刀1：按 (mtime,size) 缓存该文件的不可达语句列表，未改不重解析
                _issues.extend(self._m436_memo(
                    "unreachable", _ap,
                    lambda _p=_ap, _rk=_rel_key: self._m436_probe_unreachable(_p, _rk, _root)))
            except (OSError, SyntaxError, ValueError) as _e:
                silent_exc(_e, "self_inspector.py:_detect_unreachable_code", level="debug")
                continue
        _cur: dict[str, str] = {}
        for _i in _issues:
            _cur[f'{_i["file"]}:{_i["line"]}:{_i["description"]}'] = _i["description"]
        _baseline = self._si_read_god_baseline(_base_path)
        if _baseline is None:
            return []
        if not _baseline:
            self._si_write_god_baseline(_base_path, _cur)
            return []
        _new = []
        for _i in _issues:
            _k = f'{_i["file"]}:{_i["line"]}:{_i["description"]}'
            if _k not in _baseline:
                _new.append(_i)
        return _new

    # ---- ★第138批 T-138a：圈复杂度（CC）检测器 ----
    def _si_cc_blocks(self, src: str) -> list[tuple[str, int, int]]:
        """radon cc_visit → [(name, complexity, lineno)]（仅 Function/Method，剔除 Class 级块）。

        ★436刀1：`cc_visit` 内部也走 `code2ast`（ast.parse）——按内容 hash 缓存**结果**，
        与 `_m436_tree` 共用同一个缓存表（key 前缀 "cc" 区分）。
        """
        _use_cache = self._m436_tree_cache_max > 0
        _ck = None
        if _use_cache:
            _ck = ("cc", len(src), hash(src))
            _hit = self._m436_tree_cache.get(_ck)
            if _hit is not None:
                return list(_hit)
        try:
            from radon.complexity import cc_visit
        except ImportError as _e:
            silent_exc(_e, "self_inspector.py:_si_cc_blocks", level="warning")
            return []
        try:
            _blocks = cc_visit(src)
        except Exception as _e:
            silent_exc(_e, "self_inspector.py:_si_cc_blocks", level="debug")
            return []
        _out: list[tuple[str, int, int]] = []
        for _blk in _blocks:
            # 只取函数/方法（radon 也返回类级块，与 B3 分支账口径分离）
            if type(_blk).__name__ not in ("Function", "Method"):
                continue
            _c = getattr(_blk, "complexity", None)
            if not isinstance(_c, int):
                continue
            _out.append((getattr(_blk, "name", "?"), _c, int(getattr(_blk, "lineno", 0) or 0)))
        if _use_cache and _ck is not None and len(self._m436_tree_cache) < self._m436_tree_cache_max:
            self._m436_tree_cache[_ck] = list(_out)
        return _out

    def _detect_cc_growth(self) -> list[dict]:
        """B6 CC 检测器：观察账（≥25）+ 棘轮闸（≥50，只降不升）。

        * per_file 记每文件 ge25/ge50/max_cc/worst$\uff0c为趋势观察账（不直接告警）；
        * blocks_ge50 列表是棘轮本体：**新增成员**（差集非空））→ `cc_ge50_new` 告警；
        * 首扫只记基线不告警；阈值来自 137 期全树实测分布。
        """
        _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _base_path = os.path.join(_root, SELF_INSPECTOR_B6_BASELINE_REL)
        _per_file: dict[str, dict] = {}
        _ge50: set[str] = set()
        for _ap, _rel in self._si_walk_py():
            try:
                # ★436刀1：按 (mtime,size) 缓存 radon CC 结果，文件没改就不再 cc_visit
                _blocks = self._m436_memo(
                    "cc", _ap, lambda _p=_ap: self._m436_probe_cc(_p))
            except OSError as _e:
                silent_exc(_e, "self_inspector.py:_detect_cc_growth", level="debug")
                continue
            _ge25 = 0
            _ge50c = 0
            _max_cc = 0
            _worst = ""
            _rel_key = _rel.replace(os.sep, "/")
            for _name, _cc, _ln in _blocks:
                if _cc > _max_cc:
                    _max_cc, _worst = _cc, f"{_name}@{_ln}"
                if _cc >= SELF_INSPECTOR_B6_OBS_MIN:
                    _ge25 += 1
                if _cc >= SELF_INSPECTOR_B6_GATE_MIN:
                    _ge50c += 1
                    _ge50.add(f"{_rel_key}::{_name}@{_ln}")
            _per_file[_rel_key] = {"ge25": _ge25, "ge50": _ge50c,
                                   "max_cc": _max_cc, "worst": _worst}
        _cur = {"per_file": _per_file, "blocks_ge50": sorted(_ge50)}
        _baseline = self._si_read_god_baseline(_base_path)
        if _baseline is not None:
            self._si_write_god_baseline(_base_path, _cur)
        if not _baseline:
            return []
        _old = set(_baseline.get("blocks_ge50", []) or [])
        _issues: list[dict] = []
        for _blk in sorted(_ge50 - _old):
            _issues.append(self._si_issue(
                "cc_growth", "cc_ge50_new",
                f"新增高圈复杂度块（CC≥{SELF_INSPECTOR_B6_GATE_MIN}）：{_blk}", _root,
                file=os.path.join(_root, _blk.split("::", 1)[0].replace("/", os.sep))))
        return _issues

    # ========== 代码问题检测 ==========

    # ★9-问题3：全库级检测器注册表。
    #   detect_code_issues 的 skip_detectors 参数按此处的键名匹配，
    #   便于调用方（如自主进化链路）跳过特定昂贵/低价值的全库扫描。
    GLOBAL_DETECTORS = {  # noqa: RUF012  # 只读常量/注册表：类级共享，经确认不被原地修改
        "dead_code": "_detect_dead_code",
        "unused_imports": "_detect_unused_imports",
        "config_audit": "_detect_config_audit",
        # ★第134批 T-134c：三检测器（B4 已由 T-133c 覆盖）
        "silent_growth": "_detect_silent_growth",
        "l3_inversion": "_detect_l3_inversion",
        "god_file": "_detect_god_file",
        # ★第136批 T-136c/d：循环依赖 + 不可达代码（首扫记基线，新增才告警）
        "import_cycles": "_detect_import_cycles",
        "unreachable_code": "_detect_unreachable_code",
        # ★第138批 T-138a：圈复杂度 CC（radon，观察≥25/棘轮≥50，首扫记基线）
        "cc_growth": "_detect_cc_growth",
    }

    def detect_code_issues(self, target_organs: list[str] | None = None,
                           skip_detectors: list[str] | None = None,
                           min_severity: str | None = None) -> list[dict[str, Any]]:
        """
        扫描器官文件，检测常见代码问题（反模式）。

        ★P3-L2：可选 `target_organs` 参数——传入时只扫描指定器官（定向验证），
        传 None 时全量扫描（原行为）。定向扫描跳过生命周期跟踪，避免误判「未扫描器官已修复」。

        ★9-问题3修复（2026-09-06）：新增 `skip_detectors` 与 `min_severity` 两个下推参数。
          背景：全量扫描共 417 个问题，其中 362 个（87%）来自 _detect_dead_code
          且 severity 恒为 low —— 而自主进化链路只消费 high/medium，
          于是每轮都要花 ~9 分钟算完再整批丢弃（详见 _detect_dead_code 的注释）。
          过滤下推后：跳过 dead_code 检测器 → 直接省掉绝大多数耗时；
          min_severity 则让「取 high/medium」的语义在源头完成，
          避免调用方拿到 417 条再自己筛 20 条。

        Args:
            target_organs: 定向扫描的器官名列表；None 表示全量。
            skip_detectors: 要跳过的全库级检测器名列表，取值见 GLOBAL_DETECTORS
                （"dead_code" / "unused_imports" / "config_audit" /
                 "import_cycles" / "unreachable_code"）。
                仅对全量扫描生效（定向扫描本就不跑全库检测器）。
            min_severity: 若指定，只返回严重程度不低于该级别的问题。
                级别序：high > medium > low > info。未知级别按 medium 处理
                （与 EvolutionLoop.discover_all_issues 的默认值保持一致）。

        Returns:
            问题列表，每个问题包含：
            - file: 文件路径
            - organ: 所属器官（类名）
            - method: 方法名（如果适用）
            - line: 行号
            - type: 问题类型
            - description: 描述
            - suggestion: 改进建议
        """
        _organ_data = self._scan_all_organs()
        if target_organs is not None:
            # 定向扫描：只保留目标器官，且跳过生命周期跟踪（纯检测）
            _target_set = set(target_organs)
            _organ_data = {k: v for k, v in _organ_data.items() if k in _target_set}
            return self._run_detectors(_organ_data)

        all_issues = self._run_detectors(_organ_data)

        # ★P1 新增：全库扫描检测器（死代码/未使用导入/配置审计）
        # ★9-问题3：支持按名跳过。跳过既不改变其余检测器的行为，
        #   也让「已知低价值 + 高耗时」的检测器可被调用方显式关闭。
        _skipped = set(skip_detectors or ())
        for _det_name, _method_name in self.GLOBAL_DETECTORS.items():
            if _det_name in _skipped:
                continue
            _detector = getattr(self, _method_name, None)
            if _detector is None:
                continue
            try:
                all_issues.extend(_detector() or [])
            except Exception as _det_err:
                # 单个全库检测器失败不应中断整个检测流程（与既有容错策略一致）
                _module_logger.debug(
                    f"[自检] 全库检测器 {_det_name} 执行失败: {_det_err}")

        # ★PHASE17-C4（2026-09-07）：补齐全库检测器结果的假阳性过滤。
        #   缺陷实测：全量扫描 417 条问题里 362 条（87%）来自上面这批全库检测器，
        #   而假阳性过滤此前只写在 _run_detectors 内部 —— 这 87% 从未被过滤过，
        #   误报规则对主要噪音源完全无效（典型的「过滤器装错了位置」）。
        #   现在此处统一补过滤，与 _run_detectors 共用同一套 file:type:method 规则。
        if all_issues:
            all_issues = self._filter_false_positives(all_issues, stage="全库检测器")

        # ★9-问题3：severity 过滤下推（在生命周期跟踪之前做，
        #   避免被过滤掉的问题污染 _issue_states / 历史趋势统计）
        if min_severity:
            _order = {"high": 0, "medium": 1, "low": 2, "info": 3}
            _threshold = _order.get(min_severity, 1)
            all_issues = [
                _i for _i in all_issues
                if _order.get(str(_i.get("severity", "medium")).lower(), 1) <= _threshold
            ]

        # ★v17.0新增：记录本次检测的类型分布，用于趋势分析
        _type_counts = {}
        for _issue in all_issues:
            _t = _issue.get("type", "unknown")
            _type_counts[_t] = _type_counts.get(_t, 0) + 1

        # ★v17.0 D5新增：问题生命周期跟踪
        _current_issue_ids = set()
        _now = time.time()

        with self._issue_states_lock:
            for _issue in all_issues:
                _issue_id = f"{_issue.get('file', '')}:{_issue.get('line', 0)}:{_issue.get('type', 'unknown')}"
                _current_issue_ids.add(_issue_id)

                if _issue_id in self._issue_states:
                    # 已跟踪的问题：更新状态
                    _state = self._issue_states[_issue_id]
                    _state["last_seen"] = _now
                    _state["count"] = _state.get("count", 0) + 1

                    if _state["status"] == "resolved":
                        # 之前标记为已修复但现在又出现了 → 重新打开
                        _state["status"] = "reopened"
                        _issue["lifecycle"] = "reopened"
                    elif _state["status"] in ("confirmed", "reopened", "legacy"):
                        _issue["lifecycle"] = _state["status"]
                    else:
                        _issue["lifecycle"] = "persistent"
                else:
                    # 新问题：首次发现
                    # 检查是否是历史遗留（上次扫描中也存在）
                    if _issue_id in self._last_issue_ids:
                        # 上次存在但未跟踪的 → 标记为历史遗留
                        _is_legacy = _issue.get("type") in (
                            "long_method", "status_request_duplicate"
                        )
                        _status = "legacy" if _is_legacy else "new"
                    else:
                        _status = "new"

                    self._issue_states[_issue_id] = {
                        "status": _status,
                        "first_seen": _now,
                        "last_seen": _now,
                        "count": 1,
                        "type": _issue.get("type", "unknown"),
                        "file": _issue.get("file", ""),
                        "organ": _issue.get("organ", ""),
                        "method": _issue.get("method", ""),
                        "line": _issue.get("line", 0),
                    }
                    _issue["lifecycle"] = _status

                # 容量保护
                if len(self._issue_states) > self._max_issue_states:
                    _oldest = sorted(self._issue_states.keys(),
                                    key=lambda k: self._issue_states[k].get("last_seen", 0))[:100]
                    for _old_key in _oldest:
                        del self._issue_states[_old_key]

            # 检测已修复的问题：上次存在但本次不存在的问题
            _resolved_ids = self._last_issue_ids - _current_issue_ids
            for _resolved_id in _resolved_ids:
                if _resolved_id in self._issue_states:
                    _state = self._issue_states[_resolved_id]
                    if _state["status"] not in ("resolved", "legacy"):
                        _state["status"] = "resolved"
                        _state["resolved_at"] = _now

            # 更新上次扫描记录
            self._last_issue_ids = _current_issue_ids

            # 统计各生命周期状态的数量
            _lifecycle_counts = {"new": 0, "persistent": 0, "resolved": 0, "legacy": 0, "reopened": 0}
            for _state in list(self._issue_states.values()):
                _status = _state.get("status", "new")
                if _status in _lifecycle_counts:
                    _lifecycle_counts[_status] += 1

        _record = {
            "timestamp": _now,
            "total_issues": len(all_issues),
            "active_issues": _lifecycle_counts.get("new", 0) + _lifecycle_counts.get("persistent", 0) + _lifecycle_counts.get("reopened", 0),
            "legacy_issues": _lifecycle_counts.get("legacy", 0),
            "type_counts": _type_counts,
            "lifecycle_counts": _lifecycle_counts,
            "resolved_this_scan": len(_resolved_ids),
        }
        self._issue_history.append(_record)
        if len(self._issue_history) > self._max_issue_history:
            self._issue_history = self._issue_history[-self._max_issue_history:]

        # ★主线第56批 T5/P2-395：代码学习已检测问题记忆（方案B 持久化）。
        #   跳过「已检测 + 文件未修改 + 未过期」的问题，节省重复检测/LLM 开销。
        #   灰度 ENABLE_CODE_LEARNING_MEMORY（默认开）：关闭→不跳过（零回归）。
        all_issues = self._apply_code_learning_memory(all_issues)

        # ★主线第60批 T3：最后一道防御过滤——排除 file 指向备份目录的问题。
        #   self_inspector 各扫描逻辑已通过 _should_exclude / startswith(".") 排除 .bak 目录，
        #   此处兜底，防止任何来源（含未来新增检测器）的问题漏入进化闭环占用名额。
        _bak_dropped = 0
        _safe_issues: list[dict[str, Any]] = []
        for _issue in all_issues:
            _if = _issue.get("file") or _issue.get("file_path") or _issue.get("path") or ""
            if _issue_file_in_backup_dir(_if):
                _bak_dropped += 1
                continue
            _safe_issues.append(_issue)
        if _bak_dropped:
            _module_logger.debug(
                f"[self_inspector] 防御过滤 {_bak_dropped} 个指向备份目录的问题")
        # ★315批刀2-A：审查结论归位收尾——把本轮检测发现以 origin=code_review 回流 hub，
        #   闭合 self_inspector.report_issues_to_hub 此前「只定义不调用」的六窗孤儿缺口。
        try:
            self.report_issues_to_hub(all_issues)
        except Exception as _rpt_e:
            silent_exc(_rpt_e, where="nucleus.self_inspector::detect_code_issues 回灌hub", level="debug")
        # ★493.458 A172：全量巡检完成后刷新代码健康快照（供交互式元认知报告只读，不改变本函数语义）
        if target_organs is None:
            try:
                self.record_code_health_snapshot(len(_safe_issues))
            except Exception as _snap_e:
                silent_exc(_snap_e, where="nucleus.self_inspector::detect_code_issues 快照缓存", level="debug")
        return _safe_issues

    def _apply_code_learning_memory(self, issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """★T5/P2-395：对已检测问题做持久化记忆过滤（方案B）。

        跳过「已检测 + 文件未修改 + 未过期」的问题；记录保留（新/变更）的问题。
        灰度开关关闭 → 原样返回（零回归）。
        """
        try:
            from nucleus.code_learning_memory import CheckedIssueMemory
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::_apply_code_learning_memory.4745", level="debug")
            return issues
        try:
            import config as _cfg
            if not getattr(_cfg, "ENABLE_CODE_LEARNING_MEMORY", True):
                return issues
            _expiry = int(getattr(_cfg, "CODE_LEARNING_MEMORY_EXPIRY_DAYS", 7))
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::_apply_code_learning_memory.4752", level="debug")
            _expiry = 7
        _mem = CheckedIssueMemory(expiry_days=_expiry)
        _kept: list[dict[str, Any]] = []
        for _i in issues:
            _file = _i.get("file", "")
            _line = int(_i.get("line", 0) or 0)
            _type = _i.get("type", "unknown")
            if _mem.should_skip(_file, _line, _type):
                continue
            _kept.append(_i)
        _skipped = len(issues) - len(_kept)
        if _skipped:
            _module_logger.info(
                f"[代码学习记忆] 跳过已检测且未变更问题 {_skipped} 条（持久化去重）")
            for _i in _kept:
                _mem.record(_i.get("file", ""), int(_i.get("line", 0) or 0),
                            _i.get("type", "unknown"))
        return _kept

    #: ★493.89 刀4：锁等待热点阈值（毫秒）。超过即点名。
    # ★493.91 刀3（补 493.89 偏差5）：阈值改为**从 config 读**（现场可调）。
    #   默认值保持 50.0 与改前完全一致（**禁止改默认**，否则历史告警口径漂移）。
    M49389_LOCK_WAIT_WARN_MS = 50.0

    @staticmethod
    def _m49391_lock_wait_warn_ms() -> float:
        """★493.91 刀3：当前生效的锁等待告警阈值（ms）。

        读 `config.M49391_LOCK_WAIT_WARN_MS`，缺失/异常时回退 50.0
        （与 493.89 的硬编码值逐字相同）。
        """
        try:
            import config as _c
            _v = float(getattr(_c, "M49391_LOCK_WAIT_WARN_MS", 50.0))
            return _v if _v > 0 else 50.0
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="SelfInspector::_m49391_lock_wait_warn_ms",
                       level="debug")
            return 50.0

    def _m49389_check_lock_contention(self, file_path: str,
                                      issues: list[dict[str, Any]]) -> None:
        """★493.89 刀4（B3-1）：**锁等待热点**检测（只读，不新增采样）。

        数据源：493.87 刀3 已落地的 `InfoField.get_lock_wait_histogram()`
        （五桶 + p50/p95 + per_name）。**无数据时不报**（不误报、不崩）。
        """
        try:
            # 只在扫 InfoField 自身时检查一次（避免每个文件重复报同一热点）
            if not str(file_path).replace("\\", "/").endswith("field/InfoField.py"):
                return
            from nucleus.field.InfoField import get_lock_wait_histogram
            _h = get_lock_wait_histogram() or {}
            _p95 = _h.get("p95")
            if not isinstance(_p95, (int, float)) or float(_p95) < self._m49391_lock_wait_warn_ms():
                return          # 无样本 / 未超阈值 ⇒ 不报
            _hot = []
            for _name, _v in (_h.get("per_name") or {}).items():
                _long = int(_v.get(">100ms") or 0) + int(_v.get("20-100ms") or 0)
                if _long > 0:
                    _hot.append(f"{_name}({_long}次长等)")
            issues.append({
                "type": "lock_contention_hotspot",
                "severity": "medium",
                "file": file_path,
                "line": 0,
                "description": (f"锁等待 p95={_p95}ms ≥ 阈值 {self._m49391_lock_wait_warn_ms()}ms；"
                                f"热点：{', '.join(_hot[:5]) or '见 buckets'}"
                                f"（分布 {_h.get('buckets')}）"),
                "auto_fixable": False,
                "source": "49389.b3_1.v1",
            })
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="SelfInspector::_m49389_check_lock_contention",
                       level="debug")

    def _m49389_check_cycle_dependency(self, file_path: str,
                                       issues: list[dict[str, Any]]) -> None:
        """★493.89 刀4（B3-1）：**循环依赖点名**（只读，用 CallGraphAnalyzer 的图）。

        **无图数据时不报**（不臆造）。只报一次（挂在 InfoField 扫描点，避免重复）。
        """
        try:
            if not str(file_path).replace("\\", "/").endswith("field/InfoField.py"):
                return
            from nucleus.self_awareness.CallGraphAnalyzer import CallGraphAnalyzer
            _a = CallGraphAnalyzer.__new__(CallGraphAnalyzer)
            _edges = getattr(_a, "_graph_edges", None) or getattr(_a, "edges", None)
            if not _edges:
                # 尝试从已落盘的图数据读（无则静默）
                import json as _json
                import os as _os
                _p = _os.path.join(
                    _os.path.dirname(_os.path.dirname(_os.path.dirname(
                        _os.path.abspath(__file__)))),
                    "data", "self_index", "module_graph.json")
                if not _os.path.isfile(_p):
                    return
                with open(_p, encoding="utf-8", errors="replace") as _f:
                    _edges = (_json.load(_f) or {}).get("edges") or []
            if not _edges:
                return
            # Tarjan 强连通（只取 size>1 的 SCC = 真循环）
            _adj: dict[str, list[str]] = {}
            for _e in _edges:
                if isinstance(_e, dict):
                    _src, _dst = _e.get("from"), _e.get("to")
                elif isinstance(_e, (list, tuple)) and len(_e) >= 2:
                    _src, _dst = _e[0], _e[1]
                else:
                    continue
                if _src and _dst:
                    _adj.setdefault(str(_src), []).append(str(_dst))
            if not _adj:
                return
            _idx: dict[str, int] = {}
            _low: dict[str, int] = {}
            _on: set[str] = set()
            _stk: list[str] = []
            _sccs: list[list[str]] = []
            _counter = [0]

            def _dfs(_v: str) -> None:
                _idx[_v] = _low[_v] = _counter[0]
                _counter[0] += 1
                _stk.append(_v)
                _on.add(_v)
                for _w in _adj.get(_v, []):
                    if _w not in _idx:
                        _dfs(_w)
                        _low[_v] = min(_low[_v], _low[_w])
                    elif _w in _on:
                        _low[_v] = min(_low[_v], _idx[_w])
                if _low[_v] == _idx[_v]:
                    _comp = []
                    while True:
                        _w = _stk.pop()
                        _on.discard(_w)
                        _comp.append(_w)
                        if _w == _v:
                            break
                    if len(_comp) > 1:
                        _sccs.append(_comp)

            _limit = 0
            for _v in list(_adj):
                if _v not in _idx:
                    _dfs(_v)
                    _limit += 1
                    if _limit > 5000:      # 防极端图把扫描拖死
                        break
            for _comp in _sccs[:5]:
                issues.append({
                    "type": "cycle_dependency",
                    "severity": "medium",
                    "file": file_path,
                    "line": 0,
                    "description": ("循环依赖（SCC）：" + " → ".join(_comp[:6])
                                    + ("…" if len(_comp) > 6 else "")),
                    "auto_fixable": False,
                    "source": "49389.b3_1.v1",
                })
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="SelfInspector::_m49389_check_cycle_dependency",
                       level="debug")

    def _m49389_check_business_logic(self, file_path: str,
                                     issues: list[dict[str, Any]]) -> None:
        """★493.89 刀6（补 493.88 偏差8）：**F1 业务逻辑 4 条规则接入主检测表**。

        复用 `nucleus.business_logic_rules.scan()`（B1 非法迁移 / B2 空索引 /
        B3 空聚合 / B4 重复副作用），把命中写进 `issues`。

        **沿用 493.88 已定 schema**：`auto_fixable=False`、`source="49388.business_logic.v1"`
        （不另起炉灶）。**只报不改**，不接 O3 自动消费。
        """
        try:
            import os as _os
            if not file_path or not _os.path.isfile(file_path):
                return
            with open(file_path, encoding="utf-8", errors="replace") as _f:
                _src = _f.read()
            from nucleus.business_logic_rules import scan as _scan
            for _iss in _scan(_src, file_path):
                # 统一成主表 issue 结构（主表用 description，业务规则用 message）
                issues.append({
                    "type": _iss.get("type"),
                    "severity": _iss.get("severity", "low"),
                    "file": _iss.get("file", file_path),
                    "line": int(_iss.get("line", 0) or 0),
                    "description": _iss.get("message", ""),
                    "message": _iss.get("message", ""),
                    "auto_fixable": False,       # ★红线：只报不改
                    "source": _iss.get("source", "49388.business_logic.v1"),
                })
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="SelfInspector::_m49389_check_business_logic",
                       level="debug")

    def _run_detectors(self, organ_data: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        """★P3-L2：纯检测循环（跑 18 种检测器 + 假阳性过滤 + severity 标注）。

        不含生命周期跟踪，供 `detect_code_issues`（全量，外部再叠加生命周期跟踪）
        与定向验证（定向，纯检测不污染生命周期）共用，避免检测逻辑重复。
        """
        all_issues: list[dict[str, Any]] = []
        for organ_name, info in organ_data.items():
            file_path = info.get("file_path", "")
            # ★374刀6：该文件的嵌套函数行号（外层 body 已覆盖，跳过以免重复计数）
            _m374_nested = _m374_nested_func_lines(file_path)
            # ★493.89 刀6（补 493.88 偏差8）：**F1 业务逻辑检测器注册进主表**。
            #   为什么放在「方法循环之外」：B1（状态迁移表）需要**模块级全局表**，
            #   按方法切片拿不到 `ALLOWED_TRANSITIONS` 这类顶层赋值 ⇒ 必须整文件扫一次。
            #   放在文件级循环里 = 每文件一次（不是每方法一次），开销可控。
            self._m49389_check_business_logic(file_path, all_issues)
            # ★493.89 刀4（B3-1）：两个**只读**检测器（锁竞争 / 循环依赖），文件级一次。
            self._m49389_check_lock_contention(file_path, all_issues)
            self._m49389_check_cycle_dependency(file_path, all_issues)
            for method in info.get("methods", []):
                # ★417刀2：串行主循环的让出点（1434 个方法体，每 10 个让 1ms）
                _m417_scan_tick()
                method_name = method.get("name", "")
                start_line = method.get("line_number", 0)
                if _m374_is_nested_start(_m374_nested, start_line):
                    continue
                # 读取方法体
                # ★PHASE12-P1-2扩展：传入方法名启用按名兜底。
                #   此处是全量检测的唯一入口，此前行号 off-by-one 导致约 60%
                #   的方法取不到 body 而直接 continue —— 即**从未被检测过**，
                #   所谓「发现 416 个问题」只是剩下 40% 方法里的问题。
                body = self._read_method_body(file_path, start_line,
                                              method_name=method_name)
                if not body:
                    continue
                # 检测各项问题
                self._check_silent_exception(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_lock_with_emit(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_method_length(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_status_request_duplicate(body, method_name, file_path, organ_name, start_line, all_issues)
                self._check_bare_except(body, file_path, organ_name, method_name, start_line, all_issues)
                # ★FIX(扩展检测维度): 补充安全/资源/日志类反模式检测
                self._check_unsafe_eval(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_no_timeout_http(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_unbounded_deque(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_subprocess_shell(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_thread_no_daemon(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_sql_injection(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_periodic_task_no_reentry(body, file_path, organ_name, method_name, start_line, all_issues)
                # ★FIX(架构基线固化): 资源未关闭 + 跨模块单例直调检测
                self._check_resource_no_close(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_cross_module_singleton_call(body, file_path, organ_name, method_name, start_line, all_issues)
                # ★架构基线固化（续）：死循环无退出 + 非原子写 + 静默吞异常 + 未管理线程
                self._check_busy_loop_no_exit(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_non_atomic_write(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_bare_return_none_in_except(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_unjoined_thread(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_mutable_default(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_hardcoded_abs_path(body, file_path, organ_name, method_name, start_line, all_issues)
                self._check_print_debug(body, file_path, organ_name, method_name, start_line, all_issues)
                # ★493.158 刀1：E711 反模式检测（== None / != None）
                self._check_comparison_with_none(body, file_path, organ_name, method_name, start_line, all_issues)
        # ★374刀6（D2）第二道：出口按 **(file, 行号, 类型, 签名)** 去重。
        #   签名取描述文本（检测器用命中的代码构造它，同一处代码两次命中逐字相同）；
        #   **不含 method**——外层方法名与嵌套函数名正是重复计数唯一的区别。
        #   注：`line` 本身仍偏 1~2（见 `_m374_is_nested_start`），所以这道只兜
        #   "同一行被两个入口登记"；行号修正后将自动变得完整，但那是另一张票。
        _m374_seen: set[tuple] = set()
        _m374_kept: list[dict[str, Any]] = []
        for _issue in all_issues:
            _sig = (_issue.get("file", ""), int(_issue.get("line", 0) or 0),
                    _issue.get("type", ""), _issue.get("description", ""))
            if _sig in _m374_seen:
                continue
            _m374_seen.add(_sig)
            _m374_kept.append(_issue)
        if len(_m374_kept) != len(all_issues):
            _module_logger.info(
                f"[374刀6] 重复条目去重 {len(all_issues) - len(_m374_kept)} 条"
                f"（{len(all_issues)} → {len(_m374_kept)}）")
            all_issues = _m374_kept
        # ★FIX(P0.5 分级初筛 + 假阳性治理): 标注置信度分级，并过滤已知误报
        _filtered_issues = []
        # ★P1补丁覆盖扩展：本地规则可自动修复的问题类型（与 SafeEvolutionExecutor._generate_patch 对齐）。
        # 其余类型明确标注「检测发现，不自动修复，建议人工/LLM 处理」，不模糊边界。
        _auto_fixable_types = {
            "silent_exception", "bare_except", "status_request_duplicate",
            "unbounded_deque", "thread_no_daemon", "no_timeout_http",
        }
        # ★PHASE17-C4：过滤逻辑抽为公共方法（带计数日志），此处仅调用
        for _issue in self._filter_false_positives(all_issues, stage="方法级检测器"):
            _issue["severity"] = self._issue_severity.get(_issue.get("type", ""), "medium")
            # ★Kimi 借鉴：每条发现附带「具体失败场景」——提高审查行动价值，供人工/下游决策
            _issue["failure_scenario"] = self._issue_failure_scenarios.get(
                _issue.get("type", ""),
                "在对应调用路径上可能触发该问题，需结合上下文评估实际影响",
            )
            # ★P1边界明确：标注是否可自动修复，供下游（补丁生成/人工审查）区分处理
            _issue["auto_fixable"] = _issue.get("type", "") in _auto_fixable_types
            if not _issue["auto_fixable"]:
                # 明确标注不可自动修复的边界，避免下游误以为「只检测不修复」是能力缺失
                _issue["repair_note"] = "检测发现，不自动修复，建议人工/LLM 处理"
            # ★P3-12修复：命中同类问题时，附加已蒸馏的 LLM 修复策略（自增强闭环）
            _learned = self._lesson_fix_strategies.get(_issue.get("type", ""))
            if _learned:
                _issue["learned_fix_strategy"] = _learned
            _filtered_issues.append(_issue)
        return _filtered_issues

    def _m342_read_soft_injuries(self) -> None:
        """★493.342 刀7(A36')：接软伤读端——sweep + 按类型聚合（只读端）。"""
        try:
            from nucleus import soft_injury as _si342
            _sw = _si342.sweep()
            _rp = _si342.report()
            # ★493.342 A76：原写 `_logger`（本文件从未定义该名）⇒ NameError 被下方
            #   silent_exc 吞成一条 warning，导致 aggregate json 从未落盘、
            #   342 刀7(A36') 软伤读端等于没接。本文件约定为模块级 _module_logger。
            _module_logger.info("[493.342][软伤读端] sweep=%s total=%s by_class=%s",
                                _sw, _rp.get("total"), _rp.get("by_class"))
            import json as _j342
            import os as _os342
            _p342 = _os342.path.join("data", "reports", "quality",
                                     "soft_injury_aggregate.json")
            _os342.makedirs(_os342.path.dirname(_p342), exist_ok=True)
            with open(_p342, "w", encoding="utf-8") as _f342:
                _j342.dump({"sweep": _sw, "report": _rp}, _f342, ensure_ascii=False)
        except Exception as _e342si:
            silent_exc(_e342si, "SelfInspector._m342_read_soft_injuries", level="warning")

    def run_tool_checks(self) -> list[dict[str, Any]]:
        """
        ★P0: 调用外部工具层（compileall/ruff/mypy/bandit），
        返回统一格式的问题列表（含 tool 标记），供代码学习链路消费。
        工具缺失时优雅降级，返回空列表。
        """
        # ★493.342 刀7：每轮自检先读软伤队列（读端接线，不动写端）
        self._m342_read_soft_injuries()
        _m49482_cov_on = bool(m49482_flag("M49482_POOL_COUNTS_LEDGER"))
        try:
            from nucleus.tooling_runner import get_tooling_runner
            _project_root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            _runner = get_tooling_runner(_project_root)
            _results = _runner.run_all_checks()
            if _m49482_cov_on:
                self._m49482_tool_meta = _m49482_tool_meta_from_results(_results)
            _issues = []
            for _tool_issues in _results.values():
                # ★493.314 刀1：tool_flags 是 dict（342 刀2 下游契约），按类型跳过，
                #   不再把 str 当 issue 遍历 → 否则整个循环抛 AttributeError 丢全部结果
                if not isinstance(_tool_issues, list):
                    continue
                for _issue in _tool_issues:
                    _file = _issue.get("file", "")
                    _organ = os.path.basename(_file).replace(".py", "") if _file else ""
                    _issue["organ"] = _organ
                    _issue["method"] = ""
                    _issue["line"] = _issue.get("line", 0)
                    _issues.append(_issue)
            return _issues
        except Exception as _e170:
            silent_exc(_e170, where="nucleus/self_inspector.py::run_tool_checks.5080", level="debug")
            if _m49482_cov_on:
                self._m49482_tool_meta = {
                    "state": "error",
                    "error": f"{type(_e170).__name__}: {_e170}",
                    "degraded_tools": list(_M49482_TOOLS),
                    "scan_domain": "fixed",
                    "ruff_scope": {"domain": "unavailable", "targets_count": 0}}
            return []

    def analyze_issue_trends(self) -> dict[str, Any]:
        """
        ★v17.0新增：分析代码问题趋势。
        
        对比最近两次检测结果，判断各类型问题是增加、减少还是稳定。
        
        Returns:
            {
                "total_trend": "decreasing" | "stable" | "increasing",
                "total_change": int,
                "type_trends": {"silent_exception": "decreasing", ...},
                "comparison": {"previous_total": N, "current_total": N},
                "summary": str,
                "history_length": int,
            }
        """
        if len(self._issue_history) < 2:
            return {
                "total_trend": "stable",
                "total_change": 0,
                "type_trends": {},
                "comparison": {"previous_total": 0, "current_total": 0},
                "summary": "代码问题历史数据不足，无法分析趋势（至少需要2次检测记录）",
                "history_length": len(self._issue_history),
            }

        _previous = self._issue_history[-2]
        _current = self._issue_history[-1]

        _prev_total = _previous.get("total_issues", 0)
        _curr_total = _current.get("total_issues", 0)
        _total_change = _curr_total - _prev_total

        if _total_change <= -5:
            _total_trend = "decreasing"
        elif _total_change >= 5:
            _total_trend = "increasing"
        else:
            _total_trend = "stable"

        _prev_types = _previous.get("type_counts", {})
        _curr_types = _current.get("type_counts", {})
        _all_types = set(list(_prev_types.keys()) + list(_curr_types.keys()))

        _type_trends = {}
        for _t in _all_types:
            _prev_count = _prev_types.get(_t, 0)
            _curr_count = _curr_types.get(_t, 0)
            _delta = _curr_count - _prev_count
            if _delta <= -2:
                _type_trends[_t] = "decreasing"
            elif _delta >= 2:
                _type_trends[_t] = "increasing"
            else:
                _type_trends[_t] = "stable"

        _summary_parts = []
        if _total_trend == "decreasing":
            _summary_parts.append(
                f"代码问题总数正在减少（{_prev_total}→{_curr_total}，"
                f"减少{abs(_total_change)}个），质量持续改善。"
            )
        elif _total_trend == "increasing":
            _summary_parts.append(
                f"代码问题总数有所增加（{_prev_total}→{_curr_total}，"
                f"增加{_total_change}个），需要关注。"
            )
        else:
            _summary_parts.append(
                f"代码问题总数保持稳定（{_prev_total}→{_curr_total}，"
                f"变化{_total_change}个）。"
            )

        _type_names = {
            "silent_exception": "静默异常",
            "lock_with_emit": "锁内发射脉冲",
            "long_method": "过长方法",
            "status_request_duplicate": "重复状态代码",
            "bare_except": "裸except语句",
        }

        _increasing_types = [
            t for t, trend in _type_trends.items() if trend == "increasing"
        ]
        _decreasing_types = [
            t for t, trend in _type_trends.items() if trend == "decreasing"
        ]

        if _increasing_types:
            _names = [_type_names.get(t, t) for t in _increasing_types[:3]]
            _summary_parts.append(f"增长中的问题类型：{'、'.join(_names)}。")
        if _decreasing_types:
            _names = [_type_names.get(t, t) for t in _decreasing_types[:3]]
            _summary_parts.append(f"减少中的问题类型：{'、'.join(_names)}。")

        return {
            "total_trend": _total_trend,
            "total_change": _total_change,
            "lifecycle_counts": self.get_issue_lifecycle_stats(),  # ★v17.0 D5新增
            "type_trends": _type_trends,
            "comparison": {
                "previous_total": _prev_total,
                "current_total": _curr_total,
            },
            "summary": "。".join(_summary_parts) + "。",
            "history_length": len(self._issue_history),
        }
    def get_issue_lifecycle_stats(self) -> dict[str, int]:
        """
        ★v17.0 D5新增：获取问题生命周期统计。
        
        Returns:
            {"new": N, "persistent": N, "resolved": N, "legacy": N, "reopened": N}
        """
        _counts = {"new": 0, "persistent": 0, "resolved": 0, "legacy": 0, "reopened": 0}
        with self._issue_states_lock:
            _states_snapshot = list(self._issue_states.values())
        for _state in _states_snapshot:
            _status = _state.get("status", "new")
            if _status in _counts:
                _counts[_status] += 1
        return _counts

    def get_recent_resolved_issues(self, limit: int = 5) -> list[dict[str, Any]]:
        """
        ★v17.0 D5新增：获取最近已修复的问题列表。
        """
        _resolved = []
        with self._issue_states_lock:
            _items_snapshot = list(self._issue_states.items())
        for _issue_id, _state in _items_snapshot:
            if _state.get("status") == "resolved":
                _resolved.append({
                    "issue_id": _issue_id,
                    "type": _state.get("type", "unknown"),
                    "file": _state.get("file", ""),
                    "method": _state.get("method", ""),
                    "resolved_at": _state.get("resolved_at", 0),
                })
        _resolved.sort(key=lambda x: x.get("resolved_at", 0), reverse=True)
        return _resolved[:limit]
    def compare_expected_vs_actual(self, organ_name: str, method_name: str,
                                     expected_behavior: str = "",
                                     actual_traces: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """
        ★v17.0 D8预埋：对比代码描述的预期行为与实际运行追踪。
        
        v18.0将实现完整的对比分析逻辑，当前仅预埋接口。
        
        Args:
            organ_name: 器官名
            method_name: 方法名
            expected_behavior: 代码学习分析出的预期行为描述
            actual_traces: 运行时追踪记录列表
        
        Returns:
            {"match": bool, "discrepancies": [...], "confidence": float}
        """
        if not actual_traces:
            return {
                "match": None,
                "discrepancies": [],
                "confidence": 0.0,
                "status": "insufficient_data",
                "summary": "运行时追踪数据不足，无法对比",
            }

        # v18.0将实现完整对比逻辑
        return {
            "match": None,
            "discrepancies": [],
            "confidence": 0.0,
            "status": "preliminary",
            "summary": f"已收集{len(actual_traces)}条追踪记录，对比分析将在v18.0实现",
            "trace_summary": {
                "entry_count": sum(1 for t in actual_traces if t.get("type") == "entry"),
                "exit_count": sum(1 for t in actual_traces if t.get("type") == "exit"),
            },
        }
    def _check_silent_exception(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测静默异常捕获：except Exception: pass 且无日志"""
        pattern = re.compile(r'except\s*(?:Exception)?\s*:\s*\n(\s+)pass')
        for match in pattern.finditer(body):
            before = body[:match.start()]
            if 'self._log' not in before.split('\n')[-3:]:
                line_num = start_line + body[:match.start()].count('\n')
                suggestion = self._generate_fix_suggestion("silent_exception", file_path, method, line_num)
                issues.append({
                    "file": file_path,
                    "organ": organ,
                    "method": method,
                    "line": line_num,
                    "type": "silent_exception",
                    "description": "静默异常捕获：except Exception: pass，且无日志记录",
                    "suggestion": suggestion,
                })

    def _check_lock_with_emit(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测锁内发射脉冲：`self._emit` 调用是否**真在** `with self._lock` 块内。

        ★367 后续（假阳性修正）：原实现是**纯字符串位置比较** ——
          `lock_pos = body.find('self._lock'); emit_pos = body.find('self._emit')`
          `if lock_pos < emit_pos: 报`。
        它不看缩进、不看块归属 ⇒ 只要方法里既出现锁又出现 emit 就必然报，
        **锁块结束之后的发射也照报**。实测后果：`PulseMotivationCycle` 的
        `_emit_motivation_signals`（`★355刀7` 已把发射移到锁外）与
        `_emit_pressure_constraints`（with 只包赋值、emit 在块外）被报成 medium，
        两条都是假阳性 —— 而 agents 照着"修"只会把正确的代码改坏。

        现改为 AST 判：找 `With` 且 items 含 `self._lock`/`self._lock.acquire()`，
        再判 `self._emit(...)` 是否落在该 with 的**行区间**内；同一方法只报第一处。
        解析失败 ⇒ 不报（不猜），但**留痕**（纯 return 会被 cw2 判静默）。
        """
        if 'self._emit' not in body:
            return
        try:
            # ★493.386 刀4(A147)：统一缩进包裹（7 空格注释行不再触发 IndentationError）；行号回正 -1
            _tree = ast.parse("if True:\n" + textwrap.indent(body, "    "), filename="<self_inspector._check_lock_with_emit>")
        except (SyntaxError, ValueError) as _pe:
            silent_exc(_pe, where="self_inspector::_check_lock_with_emit parse", level="debug")
            return
        _ranges: list[tuple[int, int]] = []
        for _n in ast.walk(_tree):
            if not isinstance(_n, ast.With):
                continue
            _has_lock = False
            for _it in _n.items:
                _ex = _it.context_expr
                if isinstance(_ex, ast.Attribute) and _ex.attr == '_lock' \
                        and isinstance(_ex.value, ast.Name) and _ex.value.id == 'self':
                    _has_lock = True
                elif isinstance(_ex, ast.Call) and isinstance(_ex.func, ast.Attribute) \
                        and _ex.func.attr == 'acquire' \
                        and isinstance(_ex.func.value, ast.Attribute) \
                        and _ex.func.value.attr == '_lock':
                    _has_lock = True
            if _has_lock:
                _ranges.append((_n.lineno, getattr(_n, 'end_lineno', _n.lineno) or _n.lineno))
        if not _ranges:
            return
        _hit = None
        for _n in ast.walk(_tree):
            if not (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)
                    and _n.func.attr == '_emit'
                    and isinstance(_n.func.value, ast.Name)
                    and _n.func.value.id == 'self'):
                continue
            if any(_lo <= _n.lineno <= _hi for _lo, _hi in _ranges):
                _hit = _n
                break
        if _hit is None:
            return
        line_num = start_line + _hit.lineno - 2  # 包裹插入 1 行 if True: 行号回正
        suggestion = self._generate_fix_suggestion("lock_with_emit", file_path, method, line_num)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": line_num,
            "type": "lock_with_emit",
            "description": "锁内发射脉冲：self._emit 调用位于 with self._lock 块内",
            "suggestion": suggestion,
        })

    def _check_method_length(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测过长方法：方法体行数 > 200（白名单中的已知超长方法除外）"""
        # 白名单检查：设计上就是超长的方法不标记
        _file_key = os.path.basename(file_path).replace(".py", "")
        if (_file_key, method) in self._long_method_whitelist:
            return
        lines = body.count('\n') + 1
        if lines > 200:
            suggestion = self._generate_fix_suggestion("long_method", file_path, method, start_line)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": start_line,
                "type": "long_method",
                "description": f"方法过长：{lines} 行 (>200)，建议拆分",
                "suggestion": suggestion,
            })

    def _check_status_request_duplicate(self, body: str, method_name: str, file_path: str, organ: str, start_line: int, issues: list):
        """检测 _on_status_request 是否仅调用 self.get_stats()"""
        if method_name == "_on_status_request":
            # 去除空白和注释后，判断是否只有 return self.get_stats()
            cleaned = re.sub(r'#.*', '', body).strip()
            if cleaned != 'return self.get_stats()':
                suggestion = self._generate_fix_suggestion("status_request_duplicate", file_path, method_name, start_line)
                issues.append({
                    "file": file_path,
                    "organ": organ,
                    "method": method_name,
                    "line": start_line,
                    "type": "status_request_duplicate",
                    "description": "_on_status_request 未统一调用 self.get_stats()，可能存在重复代码",
                    "suggestion": suggestion,
                })
    def _check_comparison_with_none(self, body: str, file_path: str, organ: str,
                                    method: str, start_line: int, issues: list):
        """★493.158 刀1：检测 `x == None` / `x != None`（E711 反模式）。

        约束（与修复药方 `SafeEvolutionExecutor.py:7660-7666` 的「可修形态」严格对齐）：
          · **只报正向**：左侧 `Name`/`Attribute`，右侧 `Constant(None)`。
            反向 `None == x` **不报** —— 修复正则只匹配正向，报了也修不了。
          · **跳过** 左侧是 `Call` / `Subscript` / `BoolOp` 等 —— 这些可能重载 `__eq__`
            （numpy/pandas/SQLAlchemy 的 `col == None` 返回表达式对象），
            改 `is None` 会改坏语义，不可机械判定。
          · 链式比较（`a == None == b`）不报（`len(ops) != 1`）。
        """
        _src = textwrap.dedent(body or "")
        _m316_line_map = None   # ★493.317 刀1：wrapped 行号 → _src 行号（局部，不挂 self）
        try:
            # ★493.159 刀3 附带：补 filename=（158 漏传，被 m83 lint 捕获）
            _tree = ast.parse(_src, filename=file_path or "<method>")
        except IndentationError:
            # ★493.316 刀1（314 刀2 返工）：首行缩进比整体更深时**不许压平**——
            #   压平会破坏 if/for/try 嵌套，导致整段 E711 检测失效。
            #   包进函数壳统一缩进，保留内部嵌套。
            _wrapped = "def __probe():\n" + textwrap.indent(_src.strip("\n"), "    ")
            _parsed = None
            # ★493.318 刀1：_src.strip("\n") 吃掉了开头空行，映射必须补回 _lead
            _src_lines_all = _src.splitlines()
            _lead = 0
            for _l0 in _src_lines_all:
                if not _l0.strip():
                    _lead += 1
                else:
                    break
            _m316_line_map = {n: n - 1 + _lead
                              for n in range(2, len(_src_lines_all) + 2)}
            try:
                _parsed = ast.parse(_wrapped, filename=file_path or "<method>").body[0]
            except (SyntaxError, ValueError):
                # 片段本身缩进不一致（首行深、后续又出块）⇒ 逐行取出 E711 候选再试，
                # 仍保留"有 if/for/try 也照样检出"的能力，不做整段压平。
                _src_lines = _src.splitlines()
                _cand_idx = [i for i, _l in enumerate(_src_lines, 1)
                             if ("== None" in _l or "!= None" in _l)]
                _cands = [_src_lines[i - 1] for i in _cand_idx]
                if _cands:
                    _w2 = "def __probe():\n" + "\n".join(
                        "    " + _l.strip() for _l in _cands)
                    # ★493.318 刀1：_cand_idx 就是 dedent 后 _src 的真实行号，恒等映射
                    _m316_line_map = {j + 2: _cand_idx[j] for j in range(len(_cands))}
                    try:
                        _parsed = ast.parse(_w2, filename=file_path or "<method>").body[0]
                    except (SyntaxError, ValueError) as _e2:
                        silent_exc(_e2,
                                   where=f"self_inspector::_check_comparison_with_none.parse:{file_path}",
                                   level="warning")
                        return
                else:
                    silent_exc(SyntaxError(f"fragment unparsable: {file_path}"),
                               where=f"self_inspector::_check_comparison_with_none.parse:{file_path}",
                               level="warning")
                    return
            _tree = _parsed
        except (SyntaxError, ValueError) as _e:  # 真语法错：WARNING 留痕，不静默
            silent_exc(_e, where=f"self_inspector::_check_comparison_with_none.parse:{file_path}",
                       level="warning")
            return
        for _node in ast.walk(_tree):
            if not isinstance(_node, ast.Compare):
                continue
            if len(_node.ops) != 1 or len(_node.comparators) != 1:
                continue
            if not isinstance(_node.ops[0], (ast.Eq, ast.NotEq)):
                continue
            _left = _node.left
            _right = _node.comparators[0]
            # 只认正向：x == None / x != None
            if not (isinstance(_right, ast.Constant) and _right.value is None):
                continue
            if not isinstance(_left, (ast.Name, ast.Attribute)):
                continue
            _op = "==" if isinstance(_node.ops[0], ast.Eq) else "!="
            _ln_raw = int(getattr(_node, "lineno", 1))
            _src_ln = ((_m316_line_map or {}).get(_ln_raw, _ln_raw)
                       if _m316_line_map is not None else _ln_raw)
            _line = start_line + _src_ln - 1
            try:
                _txt = f"{ast.unparse(_left)} {_op} None"
            except Exception as _e_txt:  # noqa: BLE001
                silent_exc(_e_txt, where="self_inspector::_check_comparison_with_none.unparse",
                           level="debug")
                _txt = f"<expr> {_op} None"
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": _line,
                "type": "comparison_with_none",
                "description": (f"用 `{_txt}` 比较 None（E711 反模式，"
                                f"应改 `is None` / `is not None`）"),
                "suggestion": self._generate_fix_suggestion(
                    "comparison_with_none", file_path, method, _line),
            })

    def _check_bare_except(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测裸 except: 语句"""
        pattern = re.compile(r'^\s*except\s*:')
        for match in pattern.finditer(body):
            line_num = start_line + body[:match.start()].count('\n')
            suggestion = self._generate_fix_suggestion("bare_except", file_path, method, line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": line_num,
                "type": "bare_except",
                "description": "使用了裸 except:，可能捕获系统异常（KeyboardInterrupt等）",
                "suggestion": suggestion,
            })

    def _check_unsafe_eval(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测不安全 eval/exec 使用（★FIX: 扩展检测维度·安全风险）

        ★第302批 刀1（假阳性治理）：本函数注释原声称「排除安全注释或字符串字面量」，
        但**实现未做任何排除** ⇒ 两类常量被一律报为 high：
          ① 「危险命令清单」里的字符串常量（如 dangerous_commands = ["eval(", "exec("]）；
          ② 已用 ast.parse + 白名单 + {"__builtins__": {}} 的**受限安全求值**。
        302 批实测高严重度 10 条**全部**为此类误报（PulseSkin/PulseWhiteCell 各 2 条属 ①，
        PulseInnerWorld._safe_eval_arithmetic 属 ②）。现补齐三条排除判据：
          ① 命中位于字符串字面量内部（同行前缀引号数为奇数）⇒ 跳过；
          ② 同一方法体已用 AST 白名单 + 空内建命名空间受限求值 ⇒ 跳过；
          ③ 命中行是注释（以 # 开头）⇒ 跳过。
        判据 ① 为启发式（不处理转义/三引号），方向是「宁可少报也不制造假高危」，
        真实 `eval(user_input)` 写法不受影响。
        """
        _pattern = re.compile(r'\b(eval|exec)\s*\(')
        _is_sandboxed = (('ast.parse' in body or '_ast.parse' in body)
                         and '__builtins__' in body)
        for _match in _pattern.finditer(body):
            _line_num = start_line + body[:_match.start()].count('\n')
            _line_start = body.rfind('\n', 0, _match.start()) + 1
            _line_end = body.find('\n', _match.end())
            if _line_end == -1:
                _line_end = len(body)
            _line = body[_line_start:_line_end]
            if _line.lstrip().startswith('#'):
                continue
            _prefix = _line[:_match.start() - _line_start]
            if _prefix.count('"') % 2 == 1 or _prefix.count("'") % 2 == 1:
                continue
            if _is_sandboxed:
                continue
            suggestion = self._generate_fix_suggestion("unsafe_eval", file_path, method, _line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": _line_num,
                "type": "unsafe_eval",
                "description": "使用了 eval/exec，存在任意代码执行风险，建议改为 AST 白名单解析",
                "suggestion": suggestion,
            })

    def _check_no_timeout_http(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测网络请求无超时（★FIX: 扩展检测维度·资源泄漏）"""
        pattern = re.compile(r'(requests\.(?:get|post|put|delete)|urlopen)\s*\(')
        for match in pattern.finditer(body):
            _call_text = body[match.start():body.find(')', match.start()) + 1]
            if 'timeout' not in _call_text:
                line_num = start_line + body[:match.start()].count('\n')
                suggestion = self._generate_fix_suggestion("no_timeout_http", file_path, method, line_num)
                issues.append({
                    "file": file_path,
                    "organ": organ,
                    "method": method,
                    "line": line_num,
                    "type": "no_timeout_http",
                    "description": "网络请求未设置 timeout，可能挂死线程，建议加 timeout=30",
                    "suggestion": suggestion,
                })

    def _check_unbounded_deque(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测无界 deque 缓存（★FIX: 扩展检测维度·内存泄漏）"""
        pattern = re.compile(r'deque\s*\(\s*\)')
        for match in pattern.finditer(body):
            line_num = start_line + body[:match.start()].count('\n')
            suggestion = self._generate_fix_suggestion("unbounded_deque", file_path, method, line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": line_num,
                "type": "unbounded_deque",
                "description": "使用无 maxlen 的 deque，长时间运行可能内存无限增长，建议 deque(maxlen=N)",
                "suggestion": suggestion,
            })

    def _check_subprocess_shell(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测 subprocess shell=True（★FIX: 扩展检测维度·命令注入风险）"""
        pattern = re.compile(r'shell\s*=\s*True')
        for match in pattern.finditer(body):
            if 'subprocess' not in body:
                continue
            line_num = start_line + body[:match.start()].count('\n')
            suggestion = self._generate_fix_suggestion("subprocess_shell", file_path, method, line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": line_num,
                "type": "subprocess_shell",
                "description": "subprocess 使用 shell=True，存在命令注入风险，建议改为参数列表形式",
                "suggestion": suggestion,
            })

    def _check_thread_no_daemon(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测线程未设置 daemon（★FIX: 扩展检测维度·线程泄漏）"""
        pattern = re.compile(r'threading\.Thread\s*\(')
        for match in pattern.finditer(body):
            # ★第302批 刀2（假阳性治理）：原用 `body.find(')')` 取调用文本，
            #   遇到 `args=(kind,)` 这类**嵌套括号**会提前截断 ⇒ 写在 args 之后的
            #   `daemon=True` 永远看不到 ⇒ 已设 daemon 的线程被误报为 thread_no_daemon
            #   （302 批实测 PulseDeviceManager:313、PulseVisualCortex:321 两处均属此类）。
            #   改为括号配对扫描，取完整调用文本后再判 'daemon'。
            _depth = 0
            _call_end = -1
            for _pos in range(match.end() - 1, len(body)):
                if body[_pos] == '(':
                    _depth += 1
                elif body[_pos] == ')':
                    _depth -= 1
                    if _depth == 0:
                        _call_end = _pos
                        break
            _call_text = body[match.start():_call_end + 1] if _call_end > 0 else ""
            if 'daemon' not in _call_text:
                line_num = start_line + body[:match.start()].count('\n')
                suggestion = self._generate_fix_suggestion("thread_no_daemon", file_path, method, line_num)
                issues.append({
                    "file": file_path,
                    "organ": organ,
                    "method": method,
                    "line": line_num,
                    "type": "thread_no_daemon",
                    "description": "创建线程未设置 daemon，进程退出时可能残留线程，建议 daemon=True",
                    "suggestion": suggestion,
                })

    def _check_sql_injection(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测 SQL 字符串拼接（★FIX: 扩展检测维度·SQL注入风险）

        ★第302批 刀1（假阳性治理）：原正则带 re.DOTALL ⇒ `.` 可跨行，
        会把「相隔很远的 SQL 关键字」与「后面任意一处 {}」拼成一次匹配，
        于是「方法内根本不写 SQL」的目标也被判 high（302 批实测
        PulseInterestModel._on_reflection_insight / _analyze_and_boost、
        PulseSelfAwareness.__init__ 三处均为此类，其中一处源码内已写明
        "no SQL at all ... false positive"）。现改为：
          - 去掉 DOTALL，用 [^\\n] 限定**同一行内**必须同时含 SQL 关键字与 {} 占位；
          - 命中行若是注释（以 # 开头）⇒ 跳过（注释里的「正确写法示例」不算风险）。
        """
        _pattern = re.compile(
            r'f?["\'][^\n]*(?:SELECT|INSERT|UPDATE|DELETE|WHERE)\s+[^\n]*\{[^\n]*\}["\']',
            re.IGNORECASE)
        for _match in _pattern.finditer(body):
            _line_num = start_line + body[:_match.start()].count('\n')
            _line_start = body.rfind('\n', 0, _match.start()) + 1
            if body[_line_start:].lstrip().startswith('#'):
                continue
            suggestion = self._generate_fix_suggestion("sql_injection", file_path, method, _line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": _line_num,
                "type": "sql_injection",
                "description": "SQL 语句通过字符串拼接变量，存在 SQL 注入风险，建议使用参数化查询",
                "suggestion": suggestion,
            })

    def _check_periodic_task_no_reentry(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测周期任务方法缺少重入守卫（★FIX: 架构基线固化·周期任务必须有重入锁）。

        ★356刀4：`__init__` 等构造器**直接不报**。构造器不是周期任务，
        给它加"上一轮未完成就跳过"的守卫没有语义（355 的 29a2/e1d2 就是这么
        被误报成缺陷的），报出来只会让生成器去重写整段初始化。
        """
        if str(method or "").strip() in _M356_NO_REENTRY_SKIP:
            return
        # ★493.82 刀1（**第二层误报源**，本轮复测发现）：周期信号只认**直接创建 Timer**。
        #   旧判据把「调用 `_schedule_*` 方法」也算周期信号 ⇒
        #   `_m374_schedule_ahead` / `_hb_schedule_next_safely` / `_on_system_boot`
        #   这些**只是触发一次**的包装方法被误判成「周期任务缺重入守卫」
        #   （实测 PulseHeart 因此仍有 3 条命中）。它们本身不创建 Timer、不需要重入守卫。
        # ★493.384 刀4：区分单次超时 Timer（deadline/on_deadline/timeout/one-shot）与周期 Timer；
        #   不得因 PulseLung._m382_submit_async 的 55s 单次超时误报周期重入。
        _has_periodic = False
        for _tm in re.finditer(r"(?:threading\.)?Timer\s*\(", body):
            _seg = body[_tm.start():_tm.start() + 300]
            if re.search(r"(?:deadline|on_deadline|timeout|one[_-]?shot)", _seg, re.I):
                continue
            _has_periodic = True
            break
        if not _has_periodic:
            return
        # ★493.82 刀1（活账 #28 **根治**，烛微/星轨 493.81 遗留）：等价重入守卫识别。
        #   原判据只认 `_in_progress` / `_is_running` / `_busy` 三个**布尔标志**；
        #   而 `PulseHeart._schedule_next_beat` 用的是
        #     「`_timer_lock` 串行化 + `_next_timer` 对象同一性 + `_m396_timer_alive` 存活判定」，
        #   **同样是防重入**，却被判「缺守卫」：
        #     self_inspector 报 `periodic_task_no_reentry`（severity=medium）
        #     → 不在 `_LOCAL_FIXABLE_TYPES` → 转 LLM
        #     → LLM 按建议文案（本文件 _generate_fix_suggestion）原样加 `_in_progress`
        #     → 副本验证失败（缩进 8→0 / 缺 modified_code）→ 不入池 → 问题仍在 → 下轮再报。
        #   这就是「人工废弃 2 次、29 分钟后必回」的完整闭环（废弃补丁只清产物、不清判据）。
        #   修法：把「锁 / Timer 对象同一性 / 存活判定」也认作守卫，从源头掐掉误报。
        #   注意：**不能**只靠 493.81 的 `_m49381_purge_in_progress`（它让子串
        #   `_in_progress` 恰好命中而"意外闭嘴"，属巧合，清掉调用就复活）。
        # ★493.384 刀4：守卫识别改用真实代码标识符（AST），拒绝注释/命名子串冒充
        try:
            _ids = set()
            _t_guard = ast.parse(textwrap.dedent(body), filename="<self_inspector._m325_guard_ast>")
            for _n in ast.walk(_t_guard):
                if isinstance(_n, ast.Name):
                    _ids.add(_n.id)
                elif isinstance(_n, ast.Attribute):
                    _ids.add(_n.attr)
        except Exception as _e_ids384:
            silent_exc(_e_ids384, "self_inspector._check_periodic_task_no_reentry.ids", level="debug")
            _ids = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", re.sub(r"#.*", "", body)))
        _guard_strong = {
            "_in_progress", "_is_running", "_busy", "_timer_lock", "_next_timer",
            "_m396_timer_alive", "is_alive",
        }
        _has_guard = bool(_ids & _guard_strong) or ({"acquire", "release"} <= _ids)
        if _has_guard:
            return
        suggestion = self._generate_fix_suggestion("periodic_task_no_reentry", file_path, method, start_line)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": start_line,
            "type": "periodic_task_no_reentry",
            "description": "周期任务方法缺少重入守卫（无 _in_progress/_busy 标志），上一轮未完成时可能重入堆积",
            "suggestion": suggestion,
        })

    def _check_resource_no_close(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测连接/会话资源创建后未关闭（★FIX: 架构基线固化·外部连接必须断开）。"""
        _resource_patterns = [
            r'\bsocket\.socket\s*\(', r'\brequests\.Session\s*\(', r'\bsqlite3\.connect\s*\(',
            r'\bpymysql\.connect\s*\(', r'\bpsycopg2\.connect\s*\(', r'\bredis\.Redis\s*\(',
            r'\baiohttp\.ClientSession\s*\(', r'\bhttpx\.Client\s*\(', r'\bwebsocket\.',
        ]
        for _pat in _resource_patterns:
            _m = re.search(_pat, body)
            if not _m:
                continue
            # 同一方法体内存在 .close() 则视为已处理
            if '.close()' in body or '.close(' in body:
                continue
            line_num = start_line + body[:_m.start()].count('\n')
            suggestion = self._generate_fix_suggestion("resource_no_close", file_path, method, line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": line_num,
                "type": "resource_no_close",
                "description": "创建了连接/会话资源但未在同一方法内关闭，长期运行可能资源泄漏",
                "suggestion": suggestion,
            })
            return  # 每个方法只报一次，避免同一资源多模式重复

    def _check_cross_module_singleton_call(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测直接调用其他模块单例的方法（★FIX: 架构基线固化·器官不得跨模块直调）。

        ★374刀5（D1）：第三条排除——**来源分档**（见 `_m374_import_map`）：
          `get_xxx` 的来源模块在 `nucleus/*`（基础设施工厂）⇒ 不报。
          器官用 `get_runtime_tempo()` 取节律、`get_kal()` 查知识库是正门用法，
          与「绕过脉冲总线直调另一个器官」是两件事；旧判据把两者混为一谈
          （实测 33 条命中里真跨器官 0 条）。来源解析不出 ⇒ 仍报（不赦免未知）。

        ★356刀4：两条排除（355 交付实测 15/15 假阳性的直接原因）：
          ① **`self.xxx()` 不是跨模块调用** —— 原正则连 `self.stress_axis.get_stats()`
             这种同器官调用也命中，把"自己调自己"报成"跨模块耦合"；
          ② **契约三件套不报** —— `get_insight_board().post(...)` 就是
             《脉冲发布契约_355》的入口③，直连是**正确用法**，报出来只会让生成器
             再去自造 `nucleus.PulseBus`（355 实测 15 条补丁因此全部变成
             指向不存在模块的 ImportError / 恒 None 静默 no-op）。
        """
        # get_xxx().method() 或 get_xxx().method 模式，是绕过脉冲总线的跨模块直调信号
        # ★356刀4：`(?<![\w.])` 排除被 `.` 前缀的调用（self.get_x() / obj.get_x()）
        _pat = re.compile(r'(?<![\w.])get_\w+\(\)\.\w+\s*\(')
        _seen = set()
        for _m in _pat.finditer(body):
            _sig = _m.group()
            if _sig in _seen:
                continue
            _seen.add(_sig)
            # ★356刀4②：契约三件套入口 ⇒ 不报（见《脉冲发布契约_355》）
            _callee = _sig.split("(", 1)[0].strip()
            if _callee in _M356_CONTRACT_SINGLETONS:
                continue
            # ★374刀5（D1）：来源分档——基础设施工厂不是「跨器官直调」
            _origin = _m374_import_map(file_path).get(_callee)
            if _origin is not None and not _m374_is_organ_origin(_origin):
                continue
            line_num = start_line + body[:_m.start()].count('\n')
            suggestion = self._generate_fix_suggestion("cross_module_singleton_call", file_path, method, line_num)
            issues.append({
                "file": file_path,
                "organ": organ,
                "method": method,
                "line": line_num,
                "type": "cross_module_singleton_call",
                "description": (f"直接调用其他模块单例的方法（{_sig.strip()}，"
                                f"来源={_origin or '未解析'}），可能绕过脉冲总线造成隐式耦合"),
                "suggestion": suggestion,
            })

    def _check_busy_loop_no_exit(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测无退出条件的忙等死循环（★架构基线固化·while True 必须有 break/return/sleep/停止检查）。

        规则：方法体内出现 while True（或 while 1:）且不含任何退出/让步信号时，
        标记为高风险忙等循环，可能导致 CPU 空转或无法停机。
        """
        _loop_pat = re.compile(r'\bwhile\s+(True|1)\s*:')
        _m = _loop_pat.search(body)
        if not _m:
            return
        # 退出/让步信号：break、return、sleep、停止标志检查、yield
        _exit_signals = ('break', 'return', 'sleep', '_stop_requested', '_stop_flag',
                         'time.sleep', 'event.wait', 'queue.get', 'yield')
        if any(_s in body for _s in _exit_signals):
            return
        line_num = start_line + body[:_m.start()].count('\n')
        suggestion = self._generate_fix_suggestion("busy_loop_no_exit", file_path, method, line_num)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": line_num,
            "type": "busy_loop_no_exit",
            "description": "while True 死循环缺少 break/return/sleep/停止检查等退出信号，可能 CPU 空转或无法停机",
            "suggestion": suggestion,
        })

    def _check_non_atomic_write(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测非原子写文件（★架构基线固化·重要数据必须原子写，防断电损坏）。

        规则：方法体内出现 open(..., 'w') 直接写数据文件（json/snapshot/state），
        且无临时文件 + os.replace 原子落盘模式时，标记为风险。
        """
        _write_pat = re.compile(r'open\(([^)]*[\'"])w[\'"]')
        _m = _write_pat.search(body)
        if not _m:
            return
        # 已用原子写模式：出现 .tmp / tempfile / os.replace / os.rename
        if any(_s in body for _s in ('.tmp', 'tempfile', 'os.replace', 'os.rename')):
            return
        line_num = start_line + body[:_m.start()].count('\n')
        suggestion = self._generate_fix_suggestion("non_atomic_write", file_path, method, line_num)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": line_num,
            "type": "non_atomic_write",
            "description": "直接以写模式打开文件，未采用「临时文件 + os.replace」原子写，断电/异常可能损坏数据",
            "suggestion": suggestion,
        })

    def _check_bare_return_none_in_except(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测 except 块内直接 return None 吞异常（★架构基线固化·异常必须可观测）。

        规则：except 分支内直接 return None（无日志、无重试），
        会把异常静默吞掉，调用方无法感知失败原因。
        """
        _pat = re.compile(r'except[^\n]*:\n(\s+)(return\s+None\b)')
        _m = _pat.search(body)
        if not _m:
            return
        # 该 except 块内若无日志记录则标记
        _block = body[_m.start():]
        if 'self._log' in _block or '_logger' in _block or 'logger.' in _block:
            return
        line_num = start_line + body[:_m.start()].count('\n')
        suggestion = self._generate_fix_suggestion("bare_return_none_in_except", file_path, method, line_num)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": line_num,
            "type": "bare_return_none_in_except",
            "description": "except 块内直接 return None 且无日志，静默吞异常，调用方无法感知失败原因",
            "suggestion": suggestion,
        })

    def _check_unjoined_thread(self, body: str, file_path: str, organ: str, method: str, start_line: int, issues: list):
        """检测启动线程后未 join/未管理生命周期（★架构基线固化·线程必须可回收）。

        规则：方法体内创建 Thread 并 start()，但无 join()/daemon 管理，
        可能造成线程泄漏或进程退出残留。
        """
        if 'Thread' not in body or '.start()' not in body:
            return
        # 已有生命周期管理信号
        if '.join()' in body or '.join(' in body or 'daemon=True' in body or 'daemon = True' in body:
            return
        line_num = start_line + body[:body.find('.start()')].count('\n')
        suggestion = self._generate_fix_suggestion("unjoined_thread", file_path, method, line_num)
        issues.append({
            "file": file_path,
            "organ": organ,
            "method": method,
            "line": line_num,
            "type": "unjoined_thread",
            "description": "启动线程后未 join 且未设 daemon，可能造成线程泄漏或进程退出残留",
            "suggestion": suggestion,
        })

    def _format_structure_tree(self, node: dict[str, Any], indent: int = 0) -> str:
        """将目录树节点格式化为缩进文本"""
        prefix = "  " * indent
        name = node.get("name", "")
        node_type = node.get("type", "")

        if node_type == "dir":
            line = f"{prefix}📁 {name}/"
        else:
            size = node.get("size", 0)
            size_str = f" ({size//1024}KB)" if size > 1024 else f" ({size}B)" if size > 0 else ""
            line = f"{prefix}📄 {name}{size_str}"

        lines = [line]
        for child in node.get("children", []):
            lines.append(self._format_structure_tree(child, indent + 1))

        return "\n".join(lines)

    # ========== 核心公开接口 ==========

    def get_self_description(self, privacy_level: str = "public") -> str:
        """
        获取框架的自我描述文本。
        
        Args:
            privacy_level: 隐私层级，可选 public/restricted/private/confidential
        
        Returns:
            人类可读的自我描述文本
        """
        if not self._enabled:
            return "自我审视功能当前未启用。"

        parts = []

        # 公开层级：系统概要
        summary = self.get_system_summary()
        parts.append(f"我是{summary['system_name']}，版本{summary['system_version']}。")
        parts.append("我的创造者是小林。")
        parts.append(f"我的使命是：{summary.get('mission', '自主理解、自主完善、自主生存')}")
        parts.append(f"我由{summary['organ_count']}个仿生器官组成，覆盖大脑、核心脏器、感知、运动、身份、免疫、内分泌、遗传、内核支撑九大系统。")
        parts.append(f"我的知识体系分为四级：{summary['knowledge_levels']}。")

        if privacy_level in ("restricted", "private", "confidential"):
            # 受限层级：器官结构
            organ_structure = self.get_organ_structure()
            parts.append(f"\n我的{organ_structure['total_organs']}个器官分布在以下系统中：")
            for cat_name, cat_info in organ_structure['categories'].items():
                parts.append(f"  - {cat_name}：{cat_info['count']}个（{', '.join(cat_info['organs'])}）")

            # 知识体系
            knowledge = self.get_knowledge_system()
            parts.append(f"\n我的知识演化流程是：{knowledge['evolution_flow']}。")
            parts.append("知识质量由四道防线守护。")

        if privacy_level in ("private", "confidential"):
            # 私密层级：器官职责详情
            detailed = self.get_detailed_structure()
            parts.append(f"\n我的通信架构是：{detailed['communication']}。")
            # 代码结构摘要
            code_summary = self.get_organ_code_structure()
            # ★修复：原 "error" not in str(code_summary) 子串匹配脆弱，
            # 正常结果里方法名含 error 字样会被误判。改为结构化判断（仅 error 键字典才算异常）。
            if code_summary and not (isinstance(code_summary, dict) and len(code_summary) == 1 and "error" in code_summary):
                total_methods = sum(c.get("method_count", 0) for c in code_summary.values())
                parts.append(f"\n我的{len(code_summary)}个器官文件中，共定义了约{total_methods}个方法。")
                # 列出几个核心器官的方法数量
                key_organs = ["PulseLiver", "PulseInnerWorld", "PulseSubconscious", "PulseCortex"]
                for ko in key_organs:
                    if ko in code_summary:
                        parts.append(f"  - {ko}：{code_summary[ko].get('method_count', 0)}个方法")
            for cat_name, organs in detailed['organ_details'].items():
                if organs:
                    parts.append(f"\n{cat_name}：")
                    for role in organs.values():
                        parts.append(f"  - {role}")

        if privacy_level == "confidential":
            # 核心机密：完整项目结构（仅创造者）
            project = self.get_project_structure()
            # ★修复：结构化判断异常（仅 error 键字典），替代脆弱的 "error" not in project
            if not (isinstance(project, dict) and len(project) == 1 and "error" in project):
                parts.append("\n我的完整项目结构如下：")
                parts.append(self._format_structure_tree(project, indent=0))

        return "\n".join(parts)

    def get_info_by_field(self, field_name: str) -> Any | None:
        """
        按字段名获取特定信息。
        用于内在世界需要特定维度信息时的精确查询。
        """
        field_map = {
            "system_name": lambda: self.get_system_summary().get("system_name", ""),
            "system_version": lambda: self.get_system_summary().get("system_version", ""),
            "organ_count": lambda: self.get_system_summary().get("organ_count", 50),
            "organ_categories": lambda: list(self._get_organ_categories().keys()),
            "organ_list": lambda: self.get_organ_structure(),
            "knowledge_levels": lambda: self.get_knowledge_system().get("levels", {}),
            "knowledge_flow": lambda: self.get_knowledge_system().get("evolution_flow", ""),
            "quality_defense": lambda: self.get_knowledge_system().get("quality_defense", []),
            "organ_details": lambda: self.get_detailed_structure().get("organ_details", {}),
            "communication": lambda: self.get_detailed_structure().get("communication", ""),
            "project_structure": lambda: self.get_project_structure(),
            "code_structure": lambda: self.get_organ_code_structure(),
            "method_detail": lambda organ_name=None, method_name=None:
                self.get_method_detail(organ_name, method_name) if organ_name and method_name else None,
        }

        func = field_map.get(field_name)
        if func:
            try:
                return func()
            except Exception as e:
                silent_exc(e, where="nucleus/self_inspector.py::get_info_by_field.5895", level="debug")
                return f"获取信息失败: {e}"
        return None

    # ========== 动态状态审视 ==========
    def record_code_health_snapshot(self, issues_count: int, *, source: str = "full_scan",
                                   ts: float | None = None) -> dict[str, Any]:
        """★493.458 A172：写入代码健康快照缓存（供交互式元认知报告只读）。"""
        _n = max(int(issues_count or 0), 0)
        _status = ("健康" if _n == 0
                   else f"发现{_n}个潜在问题" if _n <= 5
                   else f"需关注({_n}个问题)")
        _snap = {
            "ts": float(ts if ts is not None else time.time()),
            "issues_found": _n,
            "status": _status,
            "source": str(source or "full_scan"),
        }
        self._code_health_cache = dict(_snap)
        return dict(_snap)

    def get_code_health_snapshot(self, max_age: float | None = None) -> dict[str, Any]:
        """★493.458 A172：交互式元认知报告只读快照（TTL 默认 300s，不触发全量扫描）。

        返回 available=True 时带缓存值/时间戳/年龄；缺失或过期返回 available=False、
        issues_found=None（诚实数据暂缺），调用方不得编造代码问题数。
        """
        _ttl = getattr(self, "_code_health_cache_ttl", 300.0)
        if max_age is not None:
            try:
                _ttl = float(max_age)
            except (TypeError, ValueError) as _e49458ttl:
                silent_exc(_e49458ttl, where="self_inspector.get_code_health_snapshot.ttl",
                           level="debug")
        _c = getattr(self, "_code_health_cache", None)
        _now = time.time()
        if isinstance(_c, dict):
            _has_ts = ("ts" in _c) or ("timestamp" in _c)
            _ts = _now
            if _has_ts:
                try:
                    _ts = float(_c.get("ts", _c.get("timestamp", 0)) or 0)
                except (TypeError, ValueError) as _e49458ts:
                    silent_exc(_e49458ts, where="self_inspector.get_code_health_snapshot.ts",
                               level="debug")
                    _ts = 0.0
            if _ts > 0:
                _age = max(_now - _ts, 0.0)
                if _age <= float(_ttl):
                    _raw_n = _c.get("issues_found", _c.get("count"))
                    if _raw_n is None:
                        _raw_n = 0
                    try:
                        _n = max(int(_raw_n), 0)
                    except (TypeError, ValueError) as _e49458n:
                        silent_exc(_e49458n, where="self_inspector.get_code_health_snapshot.count",
                                   level="debug")
                        _n = 0
                    _status = str(_c.get("status") or (
                        "健康" if _n == 0 else f"发现{_n}个潜在问题" if _n <= 5
                        else f"需关注({_n}个问题)"))
                    return {
                        "available": True,
                        "cached": True,
                        "stale": False,
                        "issues_found": _n,
                        "status": _status,
                        "source": str(_c.get("source") or "full_scan"),
                        "ts": _ts,
                        "age_seconds": round(_age, 2),
                    }
        return {
            "available": False,
            "cached": False,
            "stale": bool(isinstance(_c, dict)),
            "issues_found": None,
            "status": "",
            "source": "none",
            "ts": 0.0,
            "age_seconds": None,
        }

    def get_dynamic_state_report(self, node_pool=None, info_field=None,
                                  inference_trace=None, active_learning_goal=None,
                                  goal_lock_window=None, code_issues_count=0) -> dict[str, Any]:
        """
        【v12.0增强】获取框架动态运行状态的完整报告。
        
        支持外部注入推理链、学习目标、代码问题等运行时数据，
        生成包含知识、推理、学习、资源、代码健康五个维度的完整报告。
        """
        report = {
            "timestamp": time.time(),
            "knowledge": {},
            "reasoning": {},
            "learning": {},
            "resources": {},
            "code_health": {},
            "health": "unknown",
        }

        # 1. 知识状态
        if node_pool:
            try:
                stats = node_pool.get_stats()
                evol_dist = stats.get("evol_distribution", {})
                report["knowledge"] = {
                    "total_nodes": stats.get("total_nodes", 0),
                    "L1_count": evol_dist.get("L1", 0),
                    "L2_count": evol_dist.get("L2", 0),
                    "L3_count": evol_dist.get("L3", 0),
                    "instinct_count": stats.get("instinct_count", 0),
                }
            except Exception as _e170:
                silent_exc(_e170, where="nucleus/self_inspector.py::get_dynamic_state_report.5931", level="debug")
                report["knowledge"] = {"total_nodes": 0, "error": "node_pool读取失败"}

        # 2. 推理质量（由调用方注入）
        if inference_trace is not None:
            recent = inference_trace[-30:] if len(inference_trace) >= 30 else inference_trace
            if recent:
                high_conf = sum(1 for t in recent if t.get("confidence", 0) >= 0.7)
                method_counts = {}
                for t in recent:
                    m = t.get("method", "unknown").split("_")[0]
                    method_counts[m] = method_counts.get(m, 0) + 1
                top_methods = sorted(method_counts.items(), key=lambda x: x[1], reverse=True)[:5]
                report["reasoning"] = {
                    "recent_count": len(recent),
                    "high_confidence_ratio": f"{high_conf}/{len(recent)}" if recent else "N/A",
                    "high_confidence_pct": round(high_conf / len(recent) * 100) if recent else 0,
                    "methods_used": [f"{m}({c})" for m, c in top_methods],
                }
            else:
                report["reasoning"] = {"recent_count": 0, "note": "推理链数据不足"}

        # 3. 学习进展（由调用方注入）
        if active_learning_goal:
            goal = active_learning_goal
            started = goal.get("started_at", time.time())
            report["learning"] = {
                "active_goal": goal.get("target_area", "无"),
                "duration_hours": round((time.time() - started) / 3600, 1),
                "locked": (time.time() - started) < (goal_lock_window or 7200) if goal_lock_window else True,
            }
        else:
            report["learning"] = {"active_goal": "无活跃学习目标"}

        # 4. 资源使用
        if info_field:
            try:
                field_stats = info_field.get_stats()
                report["resources"] = {
                    "active_conditions": field_stats.get("active_conditions", 0),
                    "total_published": field_stats.get("total_published", 0),
                    "load_level": field_stats.get("load_level", "unknown"),
                    "layer_pools": list(field_stats.get("layer_pools", {}).keys()),
                }
            except Exception as _e170:
                silent_exc(_e170, where="nucleus/self_inspector.py::get_dynamic_state_report.5975", level="debug")
                report["resources"] = {"error": "info_field读取失败"}

        # 5. 代码健康（保留原数据，重命名为更明确的结构）
        report["code_health"] = {
            "issues_found": code_issues_count,
            "status": "健康" if code_issues_count == 0 else f"发现{code_issues_count}个潜在问题" if code_issues_count <= 5 else f"需关注({code_issues_count}个问题)",
        }
        # ===== 【P2-1新增】第六维度：推理精度 =====
        report["reasoning_precision"] = self._generate_reasoning_precision_analysis(
            inference_trace=inference_trace,
            code_issues_count=code_issues_count,
        )
        # ===== 推理精度维度结束 =====

        # 综合健康判定（含推理精度维度）
        total_nodes = report["knowledge"].get("total_nodes", 0)
        load_level = report["resources"].get("load_level", "unknown")
        issues = report["code_health"].get("issues_found", 0)
        # 【P2-1新增】推理精度对综合评分的影响
        reasoning_score = report.get("reasoning_precision", {}).get("overall_score", 60)

        if total_nodes > 100 and load_level == "light" and issues <= 5 and reasoning_score >= 70:
            report["health"] = "优秀——知识体系丰富，系统负载轻盈，推理精度可靠"
        elif total_nodes > 50 and load_level in ("light", "normal") and reasoning_score >= 55:
            report["health"] = "良好——知识体系持续增长，系统运行稳定"
        elif total_nodes > 20:
            report["health"] = "成长中——知识体系正在构建，需要更多学习"
        else:
            report["health"] = "初期——知识体系尚小，处于快速积累阶段"
        # 【P2-1新增】自动生成隐性短板和优化策略
        report["diagnosis"] = self._generate_reasoning_diagnosis(
            report=report,
            code_issues_count=code_issues_count,
        )
        # ===== 自动诊断结束 =====

        return report
    def _generate_reasoning_precision_analysis(self, inference_trace: list | None = None,
                                                code_issues_count: int = 0) -> dict[str, Any]:
        """
        【P2-1新增】从推理链数据中提取推理精度指标。
        
        评估维度：
        1. 高置信度占比——近期推理中confidence≥0.7的比例
        2. 推理方法覆盖度——使用了多少种不同的推理方法
        3. 经验库命中率——经验匹配路由的命中比例
        4. 推理耗时趋势——近期推理平均耗时变化
        5. 综合评分——加权计算后的百分制评分
        
        Returns:
            {"high_confidence_ratio": float, "method_coverage": int,
             "experience_hit_rate": float, "avg_duration": float,
             "overall_score": int, "status": str, "suggestions": [...]}
        """
        result = {
            "high_confidence_ratio": 0.0,
            "method_coverage": 0,
            "experience_hit_rate": 0.0,
            "avg_duration": 0.0,
            "overall_score": 60,
            "status": "数据不足，无法评估推理精度",
            "suggestions": [],
        }

        if not inference_trace or len(inference_trace) < 5:
            return result

        recent = inference_trace[-30:] if len(inference_trace) >= 30 else inference_trace
        total = len(recent)

        # 1. 高置信度占比
        high_conf_count = sum(1 for t in recent if t.get("confidence", 0) >= 0.7)
        high_conf_ratio = high_conf_count / total if total > 0 else 0
        result["high_confidence_ratio"] = round(high_conf_ratio, 2)

        # 2. 推理方法覆盖度
        methods_used = set()
        experience_hit_count = 0
        total_duration = 0.0
        duration_count = 0

        for t in recent:
            method = t.get("method", "unknown")
            base_method = method.split("_")[0]
            methods_used.add(base_method)
            # 经验库命中统计
            if method.startswith("experience_"):
                experience_hit_count += 1
            # 耗时统计
            duration = t.get("duration", 0)
            if duration > 0:
                total_duration += duration
                duration_count += 1

        result["method_coverage"] = len(methods_used)
        result["experience_hit_rate"] = round(experience_hit_count / total, 2) if total > 0 else 0
        result["avg_duration"] = round(total_duration / duration_count, 2) if duration_count > 0 else 0

        # 3. 综合评分（百分制）
        score = 60  # 基础分
        # 高置信度占比加分（0-20分）
        score += int(high_conf_ratio * 20)
        # 方法覆盖度加分（0-10分）
        score += min(10, len(methods_used) * 2)
        # 经验库命中率加分（0-10分）
        exp_rate = result["experience_hit_rate"]
        if exp_rate >= 0.3:
            score += 10
        elif exp_rate >= 0.1:
            score += 5
        # 代码问题扣分（0-10分）
        if code_issues_count > 50:
            score -= 10
        elif code_issues_count > 20:
            score -= 5

        result["overall_score"] = max(0, min(100, score))

        # 4. 状态判定
        if score >= 80:
            result["status"] = f"优秀——推理精度可靠（{score}分）"
        elif score >= 65:
            result["status"] = f"良好——推理精度稳定（{score}分）"
        elif score >= 50:
            result["status"] = f"一般——推理精度有待提升（{score}分）"
        else:
            result["status"] = f"需关注——推理精度偏低（{score}分）"

        # 5. 自动建议
        suggestions = []
        if high_conf_ratio < 0.4:
            suggestions.append("高置信度推理占比偏低，建议检查推理路由是否准确、知识库是否充足")
        if len(methods_used) < 3:
            suggestions.append("推理方法单一，建议扩展认知算子使用范围")
        if exp_rate < 0.1 and total >= 10:
            suggestions.append("经验库命中率低，建议检查经验匹配路由是否正常运作")
        if result["avg_duration"] > 3.0:
            suggestions.append(f"平均推理耗时{result['avg_duration']:.1f}秒偏高，建议检查是否有算子阻塞")
        result["suggestions"] = suggestions

        return result
    def _generate_reasoning_diagnosis(self, report: dict[str, Any],
                                       code_issues_count: int = 0) -> dict[str, Any]:
        """
        【P2-1新增】基于六维度报告自动生成隐性短板、潜在风险和优化策略。
        
        Returns:
            {"hidden_weaknesses": [...], "potential_risks": [...], "optimization_strategies": [...]}
        """
        diagnosis = {
            "hidden_weaknesses": [],
            "potential_risks": [],
            "optimization_strategies": [],
        }

        # 从报告中提取各维度数据
        knowledge = report.get("knowledge", {})
        reasoning = report.get("reasoning", {})
        learning = report.get("learning", {})
        resources = report.get("resources", {})
        reasoning_precision = report.get("reasoning_precision", {})

        total_nodes = knowledge.get("total_nodes", 0)
        l2_count = knowledge.get("L2_count", 0)
        l3_count = knowledge.get("L3_count", 0)

        # === 隐性短板检测 ===
        # 短板1：知识深度不足
        if total_nodes > 50 and l3_count < 10:
            diagnosis["hidden_weaknesses"].append(
                f"知识总量{total_nodes}个节点但L3智慧仅{l3_count}个，知识深度不足。"
                f"建议增加L2→L3融合频次，或降低融合阈值加速智慧沉淀"
            )
        # 短板2：推理方法单一
        methods_used = reasoning.get("methods_used", [])
        if len(methods_used) <= 2:
            diagnosis["hidden_weaknesses"].append(
                f"近期推理方法仅{len(methods_used)}种，认知灵活性不足。"
                f"建议在不同类型问题上尝试更多推理算子"
            )
        # 短板3：学习目标长期未切换
        active_goal = learning.get("active_goal", "")
        duration_hours = learning.get("duration_hours", 0)
        if active_goal and duration_hours > 6:
            diagnosis["hidden_weaknesses"].append(
                f"学习目标'{active_goal}'已持续{duration_hours:.0f}小时，可能陷入局部深耕。"
                f"建议定期轮换学习方向以保持知识广度"
            )
        # 短板4：推理精度评分低
        precision_score = reasoning_precision.get("overall_score", 60)
        if precision_score < 60:
            diagnosis["hidden_weaknesses"].append(
                f"推理精度综合评分{precision_score}分，低于及格线。"
                f"建议优先修复P0级推理缺陷（路由错乱、输出污染）"
            )
        # 短板5：经验库命中率低
        exp_hit_rate = reasoning_precision.get("experience_hit_rate", 0)
        if exp_hit_rate < 0.1 and total_nodes > 30:
            diagnosis["hidden_weaknesses"].append(
                f"经验库命中率仅{exp_hit_rate:.0%}，推理路由未能从历史经验中学习。"
                f"建议检查ReasoningExperience经验库是否正常运作"
            )

        # === 潜在风险检测 ===
        # 风险1：代码问题累积
        if code_issues_count > 50:
            diagnosis["potential_risks"].append(
                f"代码中存在{code_issues_count}个待处理问题，长期不修复可能导致推理稳定性下降"
            )
        # 风险2：知识库碎片化
        l1_count = knowledge.get("L1_count", 0)
        if l1_count > l2_count * 3 and l2_count > 0:
            diagnosis["potential_risks"].append(
                f"L1感知节点{l1_count}个远超L2认知节点{l2_count}个，知识碎片化风险。"
                f"建议触发肝脏紧急压缩"
            )
        # 风险3：系统负载上升趋势
        load_level = resources.get("load_level", "light")
        if load_level in ("heavy", "critical"):
            diagnosis["potential_risks"].append(
                f"当前系统负载为{load_level}，持续高负载可能导致推理响应延迟"
            )
        # 风险4：推理精度下降趋势
        high_conf_ratio = reasoning_precision.get("high_confidence_ratio", 0)
        if high_conf_ratio < 0.3 and total_nodes > 20:
            diagnosis["potential_risks"].append(
                f"近期推理高置信度占比仅{high_conf_ratio:.0%}，存在推理质量下降风险"
            )

        # === 优化策略生成 ===
        # 策略1：知识体系优化
        if l2_count > 0 and l3_count < l2_count * 0.15:
            diagnosis["optimization_strategies"].append(
                "【知识优化】当前L3/L2比例偏低，建议通过以下方式加速智慧沉淀："
                "降低自我认知路径融合阈值、增加知识验证频次、触发本能升级检查"
            )
        # 策略2：推理路由优化
        if precision_score < 70:
            diagnosis["optimization_strategies"].append(
                "【推理优化】推理精度评分偏低，建议："
                "检查路由优先级是否准确、补充推理算子专项知识节点、启用标准化输出模板"
            )
        # 策略3：代码质量优化
        if code_issues_count > 10:
            diagnosis["optimization_strategies"].append(
                f"【代码优化】检测到{code_issues_count}个代码问题，建议："
                "优先修复P0级问题（静默异常、锁内发射），然后逐步处理方法过长和代码重复"
            )
        # 策略4：学习方法优化
        if active_goal and duration_hours > 4:
            diagnosis["optimization_strategies"].append(
                f"【学习优化】活跃目标'{active_goal}'已执行{duration_hours:.0f}小时，建议："
                "评估学习效果→决定是否切换目标→补充学习资源→验证学习成果"
            )

        return diagnosis
    def get_dynamic_state_as_knowledge(self, node_pool=None, info_field=None) -> list[dict[str, Any]]:
        """
        【v12.0新增】将动态状态转化为可以写入知识库的L2/L3节点。
        
        这样曈曈就能将"我此刻的状态"作为知识进行检索和推理。
        
        Returns:
            可写入知识库的节点列表
        """
        report = self.get_dynamic_state_report(node_pool=node_pool, info_field=info_field)
        knowledge_nodes = []

        # 1. 知识状态节点
        k = report.get("knowledge", {})
        if k:
            knowledge_nodes.append({
                "value": (
                    f"[自我状态] 当前知识体系共有{k.get('total_nodes', 0)}个节点："
                    f"L1感知节点{k.get('L1_count', 0)}个、"
                    f"L2认知节点{k.get('L2_count', 0)}个、"
                    f"L3智慧节点{k.get('L3_count', 0)}个、"
                    f"L4本能节点{k.get('instinct_count', 0)}个。"
                ),
                "keywords": ["自我状态", "知识节点", "L1", "L2", "L3", "L4"],
                "space_path": "/自我/状态/知识",
                "importance": "A",
                "view_mode": "INNER_VIEW",
                "trust_score": 95.0,
            })

        # 2. 系统运行状态节点
        r = report.get("resources", {})
        if r and "error" not in r:
            knowledge_nodes.append({
                "value": (
                    f"[自我状态] 系统当前处于{r.get('load_level', '未知')}负载状态，"
                    f"信息场有{r.get('active_conditions', 0)}个活跃条件，"
                    f"四层线程池（{', '.join(r.get('layer_pools', []))}）正常运行。"
                ),
                "keywords": ["自我状态", "系统负载", "信息场", "线程池"],
                "space_path": "/自我/状态/系统",
                "importance": "A",
                "view_mode": "INNER_VIEW",
                "trust_score": 95.0,
            })

        # 3. 健康状态节点
        h = report.get("health", "")
        if h:
            knowledge_nodes.append({
                "value": f"[自我状态] 综合健康评估：{h}。",
                "keywords": ["自我状态", "健康评估"],
                "space_path": "/自我/状态/健康",
                "importance": "A",
                "view_mode": "INNER_VIEW",
                "trust_score": 95.0,
            })

        return knowledge_nodes


    # ========== ★P1 新增：全库扫描检测器 ==========

    def _m305_load_graph_index(self) -> dict:
        """★第305批 刀1：装载落盘调用图的**判据索引**（**对齐图 id**，止住 304 的 541 回归）。

        304 刀2 的缺陷：按**裸 method name** 比对（`{node["name"] | id ∈ callee}`），
        而图节点 ID 是 `module:Class.method` ⇒ 同一个 name（如 `__init__`）背后是跨数百个
        文件的几十个不同函数，**同名合并**导致大量误判（dead_code 27 → 541）。

        本函数改为 **id 对齐**，并按两级定位把「源码里的方法定义」映射到图节点：
          一级：`(文件, def 行号)` —— 精确（AST lineno 与 def 关键字行同源）；
          二级：`(文件, 方法名)`   —— 行号漂移（装饰器/格式）时兜底。

        Returns:
            {"in_edge_ids": set[str],                 # 有入边的节点 id（权威「活着」集合）
             "id_by_fileline": {(file, line): id},
             "ids_by_filename": {(file, name): [ids]},
             "covered_files": set[str],               # 图覆盖域（域外判据不可用 ⇒ 不判）
             "ok": bool}                              # 图是否可用
            图缺失/损坏 ⇒ `ok=False`（判据退化为「不判」，零崩溃）。
        """
        _empty = {"in_edge_ids": set(), "id_by_fileline": {}, "ids_by_filename": {},
                  "covered_files": set(), "node_count": 0, "ok": False,
                  # ★318批刀2：调用图 stats（解析率口径的原始读数——解禁尺子换它）
                  "stats": {},
                  # ★第309批 刀3：图身份（哪一份图 / 什么时候落的）——
                  #   覆盖率与待复核数**随图漂移**（533→535 就是换了图），
                  #   没有图身份就分不清「代码变了」与「图换了」。
                  "graph_file": "", "graph_mtime": 0.0,
                  # ★322批刀0：分层集合（无图时为空，判据自然让位）
                  "in_edge_hard": set(), "in_edge_soft": set(),
                  "in_edge_infer": set(), "kind_counts": {},
                  # ★330批刀2（P1）：图版本门槛诊断。None = 没走到校验（图都没取到），
                  #   False = 校验过且**拒绝**。两者不能混成 False（"没测"≠"不合格"）。
                  "graph_version_ok": None, "graph_version_reason": "",
                  "graph_code_version": "", "graph_criteria_version": "",
                  "judge_criteria_version": "", "judge_code_version": ""}
        try:
            # ★第312批 刀1：**图污染守卫** —— 不再「取最新一份」就信，改为「取最新一份合格的图」。
            #   生产目录被合成夹具污染过两次（12 节点 / 4 文件，node.file 全是 pkg/*.py）；
            #   只要它排在最后，dead_code 就会拿一张 4 文件图当判据：覆盖率与豁免集全部失真，
            #   而且**看不出来**（读数仍是个正常数字）。判据与选择器由 call_graph_guard 单点提供。
            from nucleus.data.call_graph_guard import (
                format_rejected as _fmt_rej,
                select_latest_graph as _sel_graph,
            )
            _dir = os.path.join(self._project_root, "data", "call_graph")
            _pick = _sel_graph(_dir)
            if _pick.get("rejected"):
                _module_logger.warning(
                    "[312刀1] 调用图消费守卫：拒绝 %d 份不合格图（不当判据、也不删）: %s",
                    len(_pick["rejected"]), _fmt_rej(_pick["rejected"]))
            if not _pick.get("ok"):
                return _empty
            _gd = _pick["graph"]
            _graph_path = _pick["path"]
            # ★330批刀2（小林拍板③·P1）：**判据用图门槛** —— 版本不匹配即拒绝。
            #   为什么必须拒绝而不是"警告后照用"：跨版本的图看起来完全正常（节点数、
            #   覆盖度都是合理数字），判据却按另一套建边语义在解读它 —— 错误不自曝。
            #   拒绝后返回空索引 ⇒ 主循环把所有方法记进「图域外」⇒ **本轮不判**，
            #   且 `graph_version_ok=False` 让"没判"与"判了 0 条"可区分。
            _gcv = str(_gd.get("code_version") or "")
            _gcrv = str(_gd.get("criteria_version") or "")
            _my_cv = str(self._DEAD_CODE_CRITERIA_VERSION or "")
            try:
                from nucleus.self_awareness.CallGraphAnalyzer import (
                    CallGraphAnalyzer as _CGA330,
                )
                _my_gcv = str(getattr(_CGA330, "CODE_VERSION", "") or "")
            except Exception as _iv:
                silent_exc(_iv, where="self_inspector::m330 graph version import", level="debug")
                _my_gcv = ""
            _v_why = ""
            if not _gcv or not _gcrv:
                _v_why = ("图缺版本字段（code_version=%r criteria_version=%r）"
                          "⇒ 330 前的旧图，无法证明与当前判据同版本" % (_gcv, _gcrv))
            elif _gcrv != _my_cv:
                _v_why = ("图 criteria_version=%s ≠ 当前判据 %s" % (_gcrv, _my_cv))
            elif _my_gcv and _gcv != _my_gcv:
                _v_why = ("图 code_version=%s ≠ 当前代码 %s" % (_gcv, _my_gcv))
            if _v_why:
                _module_logger.warning(
                    "[330刀2] 判据用图门槛：**拒绝** %s —— %s（本轮不判、不填 0）",
                    os.path.basename(_graph_path), _v_why)
                return dict(_empty,
                            graph_file=os.path.basename(_graph_path),
                            graph_version_ok=False,
                            graph_version_reason=_v_why,
                            graph_code_version=_gcv,
                            graph_criteria_version=_gcrv,
                            judge_criteria_version=_my_cv,
                            judge_code_version=_my_gcv)
            # ★322批刀0：边按 **kind 分层**入不同集合（321 起推断边落图，若不分层，
            #   `unique_name/self_attr/typed_infer` 会被当成「有人调用」的证据 ⇒
            #   **误建边静默赦免死代码且无告警**。分层纪律：
            #     硬赦免（自证）= static / event / entry
            #     软赦免（按名匹配）= byname / self_attr / unique_name ⇒ 只能降级待复核
            #     不入赦免集（纯推断）= typed_infer ⇒ 仅解释，不得判活
            #   未知 kind 一律按**软**处理（保守：既不判活也不判死）。
            _HARD_KINDS = ("static", "event", "entry")
            _in_edge_ids: set = set()
            _in_edge_hard: set = set()
            _in_edge_soft: set = set()
            _in_edge_infer: set = set()
            _kind_counts: dict = {}
            for _e in (_gd.get("edges") or []):
                if not isinstance(_e, dict):
                    continue
                _cal = _e.get("callee")
                if not _cal:
                    continue
                _in_edge_ids.add(_cal)
                _kind = str(_e.get("kind") or "static")
                _kind_counts[_kind] = int(_kind_counts.get(_kind, 0)) + 1
                if _kind in _HARD_KINDS:
                    _in_edge_hard.add(_cal)
                elif _kind == "typed_infer":
                    _in_edge_infer.add(_cal)
                else:
                    _in_edge_soft.add(_cal)
            _id_by_fileline: dict = {}
            _ids_by_filename: dict = {}
            _covered: set = set()
            for _n in (_gd.get("nodes") or []):
                if not isinstance(_n, dict):
                    continue
                _nid = _n.get("id")
                _f = str(_n.get("file", "") or "").replace("\\", "/")
                if not _nid or not _f:
                    continue
                _covered.add(_f)
                try:
                    _ln = int(_n.get("line", 0) or 0)
                except (TypeError, ValueError) as _e170:
                    silent_exc(_e170, where="nucleus/self_inspector.py::_m305_load_graph_index.6426", level="debug")
                    _ln = 0
                if _ln:
                    _id_by_fileline[(_f, _ln)] = _nid
                _nm = str(_n.get("name", "") or "")
                if _nm:
                    _ids_by_filename.setdefault((_f, _nm), []).append(_nid)
            try:
                _gmtime = float(os.path.getmtime(_graph_path))
            except OSError as _gme:
                # 取不到 mtime 只影响「图身份」可读性，不影响判据本身
                _module_logger.debug("[309刀3] 图 mtime 读取失败: %s", _gme)
                _gmtime = 0.0
            return {"in_edge_ids": _in_edge_ids,
                    # ★322批刀0：分层集合与 kind 分布（覆盖率/判据按层重算的原料）
                    "in_edge_hard": _in_edge_hard, "in_edge_soft": _in_edge_soft,
                    "in_edge_infer": _in_edge_infer, "kind_counts": _kind_counts,
                    "id_by_fileline": _id_by_fileline,
                    "ids_by_filename": _ids_by_filename, "covered_files": _covered,
                    "node_count": len(_gd.get("nodes") or []), "ok": True,
                    "graph_file": os.path.basename(_graph_path), "graph_mtime": _gmtime,
                    "stats": _gd.get("stats") or {},
                    # ★第312批 刀1：本轮被判据采用的是**哪一份**图（拒绝清单另行 WARNING 留痕）
                    "graph_rejected": list(_pick.get("rejected") or []),
                    # ★330批刀2：版本门槛通过（True；拒绝走上面的早退分支）
                    "graph_version_ok": True, "graph_version_reason": "",
                    "graph_code_version": _gcv, "graph_criteria_version": _gcrv,
                    "judge_criteria_version": _my_cv, "judge_code_version": _my_gcv}
        except Exception as e:
            silent_exc(e, where="nucleus.self_inspector::_m305_load_graph_index", level="debug")
            return _empty

    def _detect_dead_code(self, _a1_failed_rate: float | None = None) \
            -> list[dict[str, Any]]:
        """死代码检测：扫描全库公共方法，找出无外部调用的方法。

        ★9-问题3修复（2026-09-06）：原实现为 O(方法数 × 全库字符数) 的双重循环——
        对 **每个** 方法名都跑 2 次全库正则（r'\\.name\\s*\\(' 与 r'[^\\w.]name\\s*\\('）。
        生产实测规模：
            231 个 py 文件 / 5.5M 字符 / 1195 个方法名
            → 2390 次全量正则，累计扫描 **13.2G 字符**，单次调用耗时 ~9 分钟
            → detect_code_issues() 整体 417 个问题中 362 个来自本检测器（87%）。
        更致命的是这 362 条 severity 恒为 'low'，而自主进化链路
        （EvolutionLoop.discover_all_issues:170-173）只收 high/medium，
        **100% 会被过滤丢弃** —— 即：花 9 分钟算出一批注定被丢掉的结果，
        还顺带把真正要修的 20 个 high/medium 问题堵在后面。
        （生产表现：进化循环每轮卡在 detect_code_issues 近 10 分钟，
         且日志只见「发现 20 个 / 处理 10 个」，修复吞吐长期上不去。）

        修复分两层：
          ① 算法层：改为 **单次遍历** 建立调用名计数表，O(全库字符数)，
             与原双重循环语义等价（见下方 _CALL_SITE_RE 注释）；
          ② 接口层：新增 skip_detectors 参数，让进化链路可直接跳过本检测器。

        Returns:
            死代码问题列表（severity 恒为 low）。
        """
        import glob as _glob
        import re as _re
        _issues: list[dict[str, Any]] = []
        _py_files = _glob.glob('**/*.py', recursive=True)
        _py_files = [f for f in _py_files
                     if 'test' not in f.lower() and 'tmp' not in f.lower()
                     and not _issue_file_in_backup_dir(f)]
        _methods: dict[str, list[tuple[str, int]]] = {}
        # ★单次读取：原实现为「找方法」和「拼全库代码」各遍历读一遍全部文件（2×IO），
        #   这里合并为一次，文件内容复用。
        _contents: dict[str, str] = {}
        for _f in _py_files:
            try:
                with open(_f, encoding='utf-8', errors='ignore') as _fobj:
                    _content = _fobj.read()
            except Exception as _m369_e:
                silent_exc(_m369_e, where="nucleus/self_inspector.py:_detect_dead_code", level="debug")
                continue
            _contents[_f] = _content
            for _m in _re.finditer(r'^\s*def\s+(\w+)\s*\(', _content, _re.MULTILINE):
                _name = _m.group(1)
                # ★414刀1 改动1：私有方法**进候选池**（413 根因①）。
                #   原实现 `startswith(('_', '__'))` 实际等价于 `startswith('_')`
                #   （`'_'` 已覆盖 `'__'`）⇒ 私有方法整类进不了视野。
                #   只跳 `__x__` 魔术方法：那是 Python 协议，由解释器调用，
                #   静态调用图里天然无入边，判死必然是误判。
                #   ★为什么私有方法更该判：它本来就不该被外部调用，
                #   「自己类里没人调」就是**真死**，比公开方法干净得多。
                #   ★量级已实测（414 探针）：候选项 836 → 1124（1.34×），
                #   因为 `_call_count > _def_count` 这道筛天然滤掉高频私有名。
                if _name.startswith('__') and _name.endswith('__'):
                    continue
                if _name.startswith('_') and not _m414_private_pool_on():
                    continue
                if _name in ('main', 'run', 'start', 'stop', 'setup', 'teardown'):
                    continue
                _methods.setdefault(_name, []).append((_f, _content[:_m.start()].count('\n') + 1))

        # ★O(N) 调用点统计：一次扫描全库，把所有调用点的名字计入 call_counts。
        #   语义对齐原实现的两次 findall：
        #     - 原规则一 r'\.'    + name + r'\s*\('  → 调用点前缀恰为 '.'（obj.name(）
        #     - 原规则二 r'[^\w.]' + name + r'\s*\('  → 前缀是非单词字符且非 '.'（如空格、'(' ）
        #   两条互斥（'.' 被 [^\w.] 明确排除），故不会重复计数；
        #   两条规则都要求**存在**一个前导字符，故文件起始处的调用同样不计入。
        #
        #   ★关键：必须用零宽断言（lookbehind）检查前导字符，而不能用捕获组捕获它。
        #     首版实现误用 r'([.\W]?)(\w+)\s*\(' —— 捕获组会**消耗**前导字符，
        #     而 finditer 的匹配互不重叠，于是嵌套/紧邻调用（如 'foo(bar('）中，
        #     外层匹配 'foo(' 把 '(' 吃掉后，内层的 'bar' 再也拿不到前导字符，
        #     该调用点被漏计 → 误判为死代码。
        #     生产实测因此多报 5 个假死代码（on_user_presence、scan_*_knowledge 等）。
        #     lookbehind 只检查不消耗，被前一个匹配吃掉的字符仍可被正确读取。
        _CALL_SITE_RE = _re.compile(r'(?:(?<=\.)|(?<=[^\w.]))(\w+)\s*\(')
        _call_counts: dict[str, int] = {}
        for _content in _contents.values():
            for _m in _CALL_SITE_RE.finditer(_content):
                _name = _m.group(1)
                _call_counts[_name] = _call_counts.get(_name, 0) + 1

        # ★第303批刀2 → ★第304批刀2 升级：**「在场即活」改为「有边即活」**。
        #   303 的代价是 nucleus/、base/、tools/、config.py **整目录豁免** ⇒ 框架层与配置面
        #   从此结构性不被 dead_code 检查（覆盖面丢失）。本批改由**图**说话，四类存活来源：
        #     ① 静态边（static）：落盘调用图（304刀1 产出 data/call_graph/graph_<ts>.json）
        #        中同名节点**有入边** ⇒ 活（权威判据，替代目录豁免）；
        #     ② 按名边（byname）：`getattr(self, "x")` 字面名；
        #     ③ 事件边（event）：字符串常量形式的事件名（`a.b` 形态，取末段）；
        #     ④ 注册入口（entry）：on_/handle_/do_/signal_ 等由总线反射调用的处理器。
        #   **目录豁免与 API 前缀豁免已移除** ⇒ nucleus/ 不再是盲区（可判）。
        #   各来源豁免条数见下方 INFO 日志（豁免来源可审计）。
        # ★第305批刀1：**判据对齐图 id** —— 304 按裸 name 比对（同名合并）导致 27→541 回归。
        #   现由 `_m305_load_graph_index` 提供 id 级索引（一级 file+line，二级 file+name）。
        _gidx = self._m305_load_graph_index()
        _in_edge_ids = _gidx["in_edge_ids"]
        _id_by_fileline = _gidx["id_by_fileline"]
        _ids_by_filename = _gidx["ids_by_filename"]
        _byname_names: set[str] = set()
        _event_names: set[str] = set()
        _GETATTR_RE = _re.compile(r'getattr\s*\(\s*[^,()]{1,80},\s*["\'](\w+)["\']')
        _EVENT_RE = _re.compile(r'["\']([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)["\']')
        for _content in _contents.values():
            for _m in _GETATTR_RE.finditer(_content):
                _byname_names.add(_m.group(1))
            for _m in _EVENT_RE.finditer(_content):
                _event_names.add(_m.group(1).split(".")[-1])
        _ENTRY_PREFIX = ("on_", "handle_", "_on_", "do_", "signal_")
        # ★图覆盖域：调用图只扫 config.CALL_GRAPH_SCAN_DIRS，域外文件**没有入边数据** ⇒
        #   判据不可用（等价于「没测」）。按判据纪律：分不清「没有病」与「没测」时不许判死。
        _covered_files = _gidx["covered_files"]
        # ★第305批刀1（续）：**图质量守卫** —— 判据可信度不足时不得批量下结论。
        #   实测本窗图入边覆盖率仅 56.7%（有入边 3818 / 节点 6738）：跨模块 resolve 率偏低
        #   ⇒ 「无入边」里大量是**没解析出来**，而不是**真没人调用**——这等价于「没测」，
        #   按判据纪律不许据此判死 ⇒ 覆盖率低于阈值时本判据整体让位（只记日志，不产出问题）。
        # ★第307批 刀1：**图质量守卫三档**（小林拍板「中间档」）。
        #   305 是二值闸：覆盖率 <70% 整体让位 ⇒ dead_code 入料口长期为 0，
        #   既不沉默也不误杀，代价是这条线整条废掉。改为：
        #     ≥70%  ：正常判死（severity=low，进趋势门禁）
        #     55~70%：只产出「待复核清单」（severity=info + review_only=True，
        #             **禁入自动入队、不进趋势门禁**——没测够，不等于真死）
        #     <55%  ：整体让位（只记 INFO，不产出问题）
        _COVERAGE_JUDGE = 0.70
        _COVERAGE_FLOOR = 0.55
        _node_count = int(_gidx.get("node_count", 0) or 0)
        _coverage = (len(_in_edge_ids) / _node_count) if _node_count else 0.0
        # ★322批刀0：**同一份图按三层分别重算覆盖率**，且必须**三行分别输出**——
        #   单行读数分不清「真没人调」与「只被推断边连着」，后者正是误赦免的来源。
        _in_hard = _gidx.get("in_edge_hard") or set()
        _in_soft = _gidx.get("in_edge_soft") or set()
        _in_infer = _gidx.get("in_edge_infer") or set()
        _kind_counts = dict(_gidx.get("kind_counts") or {})
        _cov_hard = (len(_in_hard) / _node_count) if _node_count else 0.0
        _cov_soft = (len(_in_hard | _in_soft) / _node_count) if _node_count else 0.0
        _module_logger.info(
            "[322刀0] 硬赦免覆盖率(static/event/entry) = %.2f%%（有硬入边 %d / 节点 %d）",
            _cov_hard * 100.0, len(_in_hard), _node_count)
        _module_logger.info(
            "[322刀0] 软赦免覆盖率(+byname/self_attr/unique_name) = %.2f%%（新增软入边 %d）",
            _cov_soft * 100.0, len(_in_hard | _in_soft) - len(_in_hard))
        _module_logger.info(
            "[322刀0] 全赦免覆盖率(+typed_infer) = %.2f%%（仅推断入边 %d）｜kind 分布=%s",
            _coverage * 100.0, len(_in_infer - (_in_hard | _in_soft)), _kind_counts)
        # ★318批刀2：**换尺子**——解禁条件改用「仓内可解析调用解析率」，
        #   分母显式排除 external（硬护栏：防 R1 把 os/json 调用算成"已解析"制造虚假提升）。
        #   旧覆盖率保留为**参考读数**（仍输出、仍可审计），但不再当闸门。
        _resolve_rate, _internal_n, _unres_n = self._m318_resolve_rate(_gidx.get("stats") or {})
        _high_conf = bool(_gidx.get("ok")) and _resolve_rate >= self._RESOLVE_GATE_HIGH
        _mode = "judge"
        if _gidx.get("ok"):
            if _resolve_rate < self._RESOLVE_GATE_REVIEW:
                _mode = "silent"
            elif _resolve_rate < self._RESOLVE_GATE_JUDGE:
                _mode = "review"
        # A1 类簇断言护栏（可选输入；不可得(None) 时不阻断——没测 ≠ 有病，也不许据此放行）
        if _a1_failed_rate is not None:
            try:
                if float(_a1_failed_rate) > self._A1_FAILED_MAX:
                    _mode = {"judge": "review", "review": "silent"}.get(_mode, _mode)
            except (TypeError, ValueError) as _a1e:
                _module_logger.debug("[318刀2] A1 failed 率不可解析，护栏跳过: %s", _a1e)
        if _mode == "silent":
            _DEAD_CODE_REVIEW_STATS.update({
                "count": 0, "mode": _mode,
            "coverage": round(_coverage * 100.0, 2),
            # ★322批刀0：三层覆盖率同报（单行读数不可审计）
            "coverage_hard": round(_cov_hard * 100.0, 2),
            "coverage_soft": round(_cov_soft * 100.0, 2),
            "kind_counts": dict(_kind_counts),
                "node_count": _node_count, "in_edge_count": len(_in_edge_ids),
                "graph_file": _gidx.get("graph_file", ""),
                "graph_mtime": _gidx.get("graph_mtime", 0.0),
                "criteria_version": self._DEAD_CODE_CRITERIA_VERSION,
                # ★330批刀2（P1）：图版本门槛读数 —— 让"没判"与"判了 0 条"可区分
                "graph_version_ok": _gidx.get("graph_version_ok"),
                "graph_version_reason": str(_gidx.get("graph_version_reason") or ""),
                "graph_code_version": str(_gidx.get("graph_code_version") or ""),
                "graph_criteria_version": str(
                    _gidx.get("graph_criteria_version") or ""),
                "resolve_rate": round(_resolve_rate * 100.0, 2),
                # ★326批刀2：hard 池同口径归零（silent 档 = 本轮没判，不是"没有 hard"）
                "hard_total": 0, "hard_items": [], "hard_pool_capped": False,
                "o3_n_target": _O3_N_TARGET, "o3_n_source": _O3_N_SOURCE,
                "samples": [], "items": [], "as_of": time.time()})
            # ★328批刀2：这行文案原来把**两个量混印**在一句里 —— "覆盖率 57.8%
            #   低于让位阈值 55%"，而 57.8 > 55，读的人只能怀疑是 bug。真相是：
            #   **决定档位的是解析率**（< _RESOLVE_GATE_REVIEW 即 silent），
            #   覆盖率只是参考读数。故拆成两行、各引各的读数，并把"谁决定档位"
            #   直接写进文案（否则同一句话还会被下一个人再误读一次）。
            _module_logger.info(
                "[328刀2] 让位判据：**解析率** %.1f%% < 让位阈值 %.1f%% ⇒ 档位=silent"
                "（仓内可解析 %d / 仓内调用 %d，分母已排除 external）",
                _resolve_rate * 100.0, self._RESOLVE_GATE_REVIEW * 100.0,
                _internal_n, _internal_n + _unres_n)
            _module_logger.info(
                "[328刀2] 参考读数（**不决定档位**）：图入边覆盖率 %.1f%%"
                "（有入边 %d / 节点 %d，参考阈值 %.0f%%）"
                " ⇒ 判据不可用，本轮不判死也不出清单（待图解析率提升后自动生效）",
                _coverage * 100.0, len(_in_edge_ids), _node_count,
                _COVERAGE_FLOOR * 100.0)
            return _issues
        _review_only = (_mode == "review")
        # ★第308批 刀2：中间档只计数、不再造 issue
        _review_count = 0
        # ★323批刀3（P-13）：两个数以前混成一个 —— 报表里"待复核 562 / 14"两把尺子
        #   打架，正是因为"清单条数"与"软赦免降级计数"共用了 count。
        _soft_demoted = 0
        _review_samples: list[str] = []
        # ★第311批 刀1：明细（≤_M311_MAX_ITEMS 条）留存，供受控入料口取用——
        #   否则入料侧要重跑一次 9 分钟级的 dead_code 检测才能拿到候选。
        _review_items: list[dict] = []
        # ★326批刀2：hard 档候选池（抽验靶子）。**总数与池子分开记**——
        #   池子有上限（_O3_HARD_POOL_MAX），总数没有；混成一个数就会把
        #   "抽验只覆盖池内" 说成 "抽验覆盖全部"。
        _hard_items: list[dict] = []
        _hard_total = 0
        # ★330批刀1（M2）：hard 档分层计数。三者之和 == `_hard_total`，同图同版本可复算。
        _hard_strict_total = 0
        _protocol_iface_total = 0  # ★348刀10
        _hard_loose_total = 0
        _hard_unverified_total = 0
        # ★331批刀7：框架接口覆写计数（**不计入 hard_total**，单独列）
        _framework_hook_total = 0
        if _review_only:
            # ★328批刀2：同 silent 分支——中间档的**决定量是解析率**，不是覆盖率。
            #   旧文案只说"覆盖率处于中间档"，读的人会以为覆盖率是闸门（活体实测
            #   覆盖率 65.2% 与解析率 36.6% 恰好都落在各自中间档，靠巧合对上，
            #   一旦两者不同档就变成自相矛盾）。
            _module_logger.info(
                "[328刀2] 让位判据：**解析率** %.1f%% 落在中间档 [%.1f%%, %.1f%%)"
                " ⇒ 只产出**待复核清单**（severity=info，禁入自动入队/趋势门禁），不判死",
                _resolve_rate * 100.0, self._RESOLVE_GATE_REVIEW * 100.0,
                self._RESOLVE_GATE_JUDGE * 100.0)
            _module_logger.info(
                "[328刀2] 参考读数（**不决定档位**）：图入边覆盖率 %.1f%%"
                "（有入边 %d / 节点 %d，参考档 [%.0f%%, %.0f%%)）",
                _coverage * 100.0, len(_in_edge_ids), _node_count,
                _COVERAGE_FLOOR * 100.0, _COVERAGE_JUDGE * 100.0)
        _alive_src = {"static": 0, "byname": 0, "event": 0, "entry": 0,
                      "out_of_graph": 0, "no_node": 0,
                      # ★322批刀0：软赦免（降级待复核）/ 仅推断边（不赦免）分别计数
                      "soft_review": 0, "infer_only": 0}

        for _name, _defs in _methods.items():
            # ★417刀2：死码候选循环的让出点（这一层是两个 tick 之外最耗 CPU 的地方）
            _m417_scan_tick()
            _call_count = _call_counts.get(_name, 0)
            _def_count = len(_defs)
            if _call_count > _def_count:
                continue
            _f_norm = _defs[0][0].replace("\\", "/")
            if _f_norm not in _covered_files:
                _alive_src["out_of_graph"] += 1
                continue
            # ★id 对齐：一级 (file, line)；二级 (file, name)。都落空 ⇒ 判据不可用，不判。
            _nid = _id_by_fileline.get((_f_norm, _defs[0][1]))
            _ids = [_nid] if _nid else _ids_by_filename.get((_f_norm, _name), [])
            if not _ids:
                _alive_src["no_node"] += 1
                continue
            # ★322批刀0：**分层判定** —— 只有硬赦免判活；软赦免降级待复核；
            #   typed_infer **不入赦免集**（照判死/待复核，但 issue 标 evidence_tier）。
            _hit_hard = any(_i in _in_hard for _i in _ids)
            _hit_soft = any(_i in _in_soft for _i in _ids)
            _hit_infer = any(_i in _in_infer for _i in _ids)
            if (_hit_hard or _name in _event_names
                    or _name.startswith(_ENTRY_PREFIX)):
                _alive_src["static"] += 1
                if _name in _event_names:
                    _alive_src["event"] += 1
                if _name.startswith(_ENTRY_PREFIX):
                    _alive_src["entry"] += 1
                continue
            if _hit_soft or _name in _byname_names:
                # 软赦免：按名匹配 ⇒ **不得判活**（历史上正是它静默赦免了死码）
                _alive_src["soft_review"] += 1
                if _name in _byname_names:
                    _alive_src["byname"] += 1
                _tier = "soft"
            # ★337批刀9：`_hit_infer` **或**登记项 —— 登记项保证 typed_infer 关掉后
            #   这 4 个方法仍落 infer-only（软档），不进 hard_strict（防 strict +4）。
            elif _hit_infer or _m337_typed_only(_f_norm, _name):
                _alive_src["infer_only"] += 1
                _tier = "infer-only"
                # ★342批刀4（E-4）：登记项命中即触发**一次**取证（幂等，全表 4 行
                #   只打一遍）。留痕进「判死候选证据面」——338/340 连挂两批的根因
                #   不是没有证据，是证据**从来没被打出来过**。
                if _m337_typed_only(_f_norm, _name):
                    # 不传 project_root：`_detect_dead_code` 本身也没有这个参数
                    # （它用 `glob('**/*.py')` 隐含 cwd），证据函数自己按 __file__ 定位仓库根。
                    _m342_typed_only_evidence()
            else:
                # ★330批刀1（小林拍板②·M2 分层＋M1 双证据）：hard 不再是一个大筐。
                #   hard_strict = 图内三层皆无入边 **且** 图外 probe 四类皆空（双证据）
                #   hard_loose  = 图内三层无入边，但图外仍有痕迹 ⇒ **只降级待复核**
                #   hard_unverified = probe 索引不可用 ⇒ 无法取证（**不填 0**、不计入 N）
                #   probe 命中**只用于降级**，任何情况下不得据此判活。
                _tier, _probe_hits = _m330_classify_hard_tier(
                    {"file": _f_norm, "method": _name, "line": _defs[0][1]})
                # ★331批刀7：框架接口覆写**不是 hard** —— 不进 hard_total、不进 strict，
                #   也不进 O3 的 N 分母（它是图盲区产物，计进去只会把 N 抬高）。
                if _tier == "framework_hook":
                    _framework_hook_total += 1
                elif _tier == "protocol_iface":
                    # ★348刀10：协议/接口/桥接/通信声明 ⇒ 不判死、不计入 N 分母
                    _protocol_iface_total += 1
                else:
                    # ★326批刀2：入 hard 候选池（供 O3 抽验 A；只收集不判罚）
                    #   330 起池内按**分层后**档位留存，O3 只吃 hard_strict 那部分。
                    _hard_total += 1
                    if _tier == "hard_strict":
                        _hard_strict_total += 1
                    elif _tier == "hard_loose":
                        _hard_loose_total += 1
                    else:
                        _hard_unverified_total += 1
                if len(_hard_items) < _O3_HARD_POOL_MAX:
                    _hard_items.append({"file": _f_norm, "method": _name,
                                        "line": _defs[0][1],
                                        "evidence_tier": _tier,
                                        "probe_hits": _probe_hits})
            # ★331批刀7：framework_hook 与 soft 同路 —— **降级待复核，不判死**
            if (_review_only or _tier == "soft" or _tier == "framework_hook"
                    or _tier == "protocol_iface"):
                # ★第311批 刀1：受控入料口（单批硬上限 1 条 + 生命周期名/核心文件转人工）。
                #   恢复 ≠ 放宽判死：severity 仍是 info，趋势门禁照旧读统计。
                # ★322批刀0：软赦免条目**在这里**落地（判死档下也降级待复核）。
                _review_count += 1
                if _tier == "soft":
                    _soft_demoted += 1
                if len(_review_samples) < 3:
                    _review_samples.append("%s::%s" % (_defs[0][0], _name))
                for _f, _line in _defs[:1]:
                    _issue_rec = {
                        'file': _f, 'organ': 'global', 'method': _name, 'line': _line,
                        'type': 'dead_code',
                        'severity': 'info',
                        'review_only': True,
                        # ★414刀1：私有/公开分档留痕（413 查出旧池里私有 0 条）
                        'is_private': _name.startswith('_'),
                        'review_reason': ('soft_edge_only' if _tier == "soft"
                                          else ('framework_hook_override'
                                                if _tier == "framework_hook"
                                                else ('protocol_iface_declared'
                                                      if _tier == "protocol_iface"
                                                      else 'graph_coverage_mid_band'))),
                        # ★322批刀0/刀3：证据档位（hard/soft/infer-only），人工抽验有靶子
                        'evidence_tier': _tier,
                        'description': (f'方法 {_name} 只有软/推断证据（tier={_tier}），'
                                        f'图入边覆盖率 硬={_cov_hard * 100.0:.1f}%'
                                        f'/全={_coverage * 100.0:.1f}% ⇒ 待人工复核'),
                        'suggestion': '先核调用方是否被反射/事件/跨模块调用；确认无调用再删',
                    }
                    _issues.append(_issue_rec)
                    if len(_review_items) < self._M311_MAX_ITEMS:
                        _review_items.append(dict(_issue_rec))
                continue
            for _f, _line in _defs[:1]:
                _issues.append({
                    'file': _f, 'organ': 'global', 'method': _name, 'line': _line,
                    'type': 'dead_code',
                    'severity': 'low',
                    # ★414刀1：私有/公开分档留痕（同上）
                    'is_private': _name.startswith('_'),
                    # ★322批刀0/刀3：证据档位（hard=三层皆无入边｜infer-only=只有推断边）
                    'evidence_tier': _tier,
                    'description': f'方法 {_name} 无静态入边/按名边/事件边且非注册入口（疑似死代码）',
                    'suggestion': '确认是否需要保留，如不需要可删除以减少代码体积',
                })
        # ★第308批 刀2：待复核清单落**统计口径**（不进 issues，供趋势门禁读）
        _DEAD_CODE_REVIEW_STATS.update({
            "count": int(_review_count), "mode": _mode,
            # ★323批刀3（P-13）：**报表口径写死**——进报表/趋势门禁读
            #   `review_list_count`（清单条数）；`soft_demoted_count` 只作口径解释，
            #   不得与清单条数相加或互换（两者是"其中"关系，非并列关系）。
            "review_list_count": int(_review_count),
            "soft_demoted_count": int(_soft_demoted),
            "count_semantics": "review_list_count=清单条数(进报表)｜soft_demoted_count=其中软赦免降级(仅解释)",
            "coverage": round(_coverage * 100.0, 2),
            # ★322批刀0：三层覆盖率同报（单行读数不可审计）
            "coverage_hard": round(_cov_hard * 100.0, 2),
            "coverage_soft": round(_cov_soft * 100.0, 2),
            "kind_counts": dict(_kind_counts),
            "node_count": _node_count, "in_edge_count": len(_in_edge_ids),
            # ★第309批 刀3：同版同图可比 —— 记下「这一轮读数出自哪份图」
            "graph_file": _gidx.get("graph_file", ""),
            "graph_mtime": _gidx.get("graph_mtime", 0.0),
            # ★318批刀2：新尺子（解析率）与口径版本一并留档，供跨批对表
            "criteria_version": self._DEAD_CODE_CRITERIA_VERSION,
            # ★330批刀2（P1）：图版本门槛读数（拒绝时本判据本轮无产出，非"0 条死码"）
            "graph_version_ok": _gidx.get("graph_version_ok"),
            "graph_version_reason": str(_gidx.get("graph_version_reason") or ""),
            "graph_code_version": str(_gidx.get("graph_code_version") or ""),
            "graph_criteria_version": str(_gidx.get("graph_criteria_version") or ""),
            "resolve_rate": round(_resolve_rate * 100.0, 2),
            "high_confidence": bool(_high_conf),
            "samples": list(_review_samples),
            "items": list(_review_items),
            # ★326批刀2：O3 抽验靶子（hard 池 + 总数口径，二者不可互换）
            "hard_total": int(_hard_total),
            # ★343刀5：撤表后的分母口径——登记表条数 + 走 infer-only 的条数，
            #   两者与 hard_total 一起才能复算"撤表是否挪了分母"。
            "typed_only_registry": len(_M337_TYPED_ONLY_METHODS),
            "infer_only_total": int(_alive_src.get("infer_only", 0) or 0),
            "hard_items": list(_hard_items),
            "hard_pool_capped": bool(_hard_total > len(_hard_items)),
            # ★330批刀1（M2 分层）：**N 只认 hard_strict**；loose/unverified 单列供审计。
            #   三者之和 == hard_total（同图同版本可复算）。probe 不可用时 strict/loose
            #   记 None 而不是 0 ——「测不出来」绝不能长得像「达标」。
            "hard_strict_total": (int(_hard_strict_total)
                                  if _hard_unverified_total == 0 else None),
            "hard_loose_total": (int(_hard_loose_total)
                                 if _hard_unverified_total == 0 else None),
            "hard_unverified_total": int(_hard_unverified_total),
            "hard_probe_ok": bool(_hard_unverified_total == 0),
            "hard_tier_sum_ok": bool(
                _hard_strict_total + _hard_loose_total + _hard_unverified_total
                == _hard_total),
            "hard_tier_note": ("hard_strict=N口径(O3只消费本档)｜hard_loose=图外有痕迹"
                               "(只降级待复核)｜hard_unverified=probe不可用(不填0)"),
            "o3_n_target": _O3_N_TARGET, "o3_n_source": _O3_N_SOURCE,
            "as_of": time.time()})
        # ★343刀5：判死分母留痕（每轮一行，供撤表前后对表）
        _module_logger.info(
            "[343判死] 分母 hard_total=%d strict=%s loose=%s unverified=%s "
            "infer_only=%d typed_only_registry=%d（343刀5 撤表 4→2 · E-8 已裁）",
            int(_hard_total), _hard_strict_total, _hard_loose_total,
            _hard_unverified_total, int(_alive_src.get("infer_only", 0) or 0),
            len(_M337_TYPED_ONLY_METHODS))
        if _review_count:
            _module_logger.info(
                "[308刀2] 待复核清单 %d 条（统计口径，不进issues；覆盖率 %.1f%%，"
                "非死代码结论，不得据此删码）样例: %s",
                _review_count, _coverage * 100.0, ", ".join(_review_samples))
        # ★318批刀2：per-item 按 criteria_version 留样（判死档打开后一次涌进数百条，
        #   滚动 7 份会被冲掉 ⇒ 按口径版本各留一份，跨批可比、可审计）
        if _review_items:
            _m318_record_per_item(self._DEAD_CODE_CRITERIA_VERSION, _review_items)
        # ★第304批 刀2：豁免来源标注（可审计——谁靠什么活着一目了然）
        _module_logger.info(
            "[307刀1/322刀0] dead_code 豁免来源: 硬赦免=%d 软赦免降级待复核=%d"
            " 仅推断边(不赦免)=%d 图域外(不判)=%d 无图节点(不判)=%d"
            "（模式=%s 覆盖率 硬=%.2f%%/软=%.2f%%/全=%.2f%% 产出=%d 其中待复核=%d）",
            _alive_src["static"], _alive_src["soft_review"], _alive_src["infer_only"],
            _alive_src["out_of_graph"], _alive_src["no_node"], _mode,
            _cov_hard * 100.0, _cov_soft * 100.0, _coverage * 100.0,
            len(_issues), _review_count)
        return _issues

    # ========== 第311批 刀2：结构变化感知（二级实体化 MVP · 传感端） ==========
    _M311_MIN_INTERVAL_SEC = 60.0   # 合并窗口：同进程内两次指纹扫描的最小间隔
    _M311_MAX_LISTED = 50           # payload 每类最多列多少文件（472 文件全变也压得住）
    _M311_MAX_ITEMS = 20            # 待复核明细留存条数（受控入料口取用）

    # ===== ★318批刀2：dead_code 解禁口径（换尺子：解析率，而非"被调用足迹"）=====
    # 57.7% 是"有入边节点 / 总节点"——受"图残缺"与"真没人调用"双向污染，不能当解禁依据。
    # 星轨+小林裁定：X=50%（R1 完成即可达）为「中间档 → 判死档」新门槛；70% 保留高置信判死档。
    _RESOLVE_GATE_JUDGE = 0.50        # 解析率 ≥50% ⇒ 可判死（severity=low）
    _RESOLVE_GATE_HIGH = 0.70         # 解析率 ≥70% ⇒ 高置信判死
    _RESOLVE_GATE_REVIEW = 0.35       # 35%~50% ⇒ 只出待复核清单（不判死）
    _A1_FAILED_MAX = 0.50             # A1 类簇断言 failed 率上限（超出 ⇒ 降一档，不据此放行）
    _DEAD_CODE_CRITERIA_VERSION = "2026-10-19.318.resolve50"


    @staticmethod
    def _m318_resolve_rate(stats: dict | None = None,
                          project_root: str | None = None) -> tuple[float, int, int]:
        """★318批刀2：仓内可解析调用解析率（**分母显式排除 external**）。

        ★324批刀6：`stats` 改为**可选**——外部复算可直接无参调用（自动取最新图），
        不再因签名不匹配抛 TypeError 被上层记成 None（323 遗留：外部调用拿到 None，
        与"解析率为 0"无法区分）。仍然**永远返回三元组**，绝不返回 None。

        Returns: (resolve_rate, internal_resolved, unresolved)
                 分母为 0 ⇒ (0.0, 0, 0)，由 `resolve_rate_report()` 显式标 UNAVAILABLE。
        """
        if not isinstance(stats, dict):
            stats, _gf = self_inspector_latest_graph_stats(project_root)
            if not isinstance(stats, dict):
                stats = {}
        _total = int(stats.get("total_calls", 0) or 0)
        _unres = int(stats.get("unresolved_calls", 0) or 0)
        _ext = int(stats.get("external_calls", 0) or 0)
        _internal = max(0, _total - _unres - _ext)
        _den = _internal + _unres
        return ((_internal / float(_den)) if _den else 0.0, _internal, _unres)

    def resolve_rate_report(self, stats: dict | None = None,
                            project_root: str | None = None) -> dict:
        """★324批刀6：解析率的**对外唯一报告口**（数值或显式 UNAVAILABLE）。

        口径与内部完全同源（复用 `_m318_resolve_rate`，不另算），差别只在返回值
        形状：外部复算要的是"能不能用"，不是"一个可能被当成 0 的数"。
        """
        _stats = stats
        _gfile = ""
        if not isinstance(_stats, dict):
            _stats, _gfile = self_inspector_latest_graph_stats(project_root)
        if not isinstance(_stats, dict) or not _stats:
            return {"status": "UNAVAILABLE", "resolve_rate": None,
                    "why": "no_graph_stats（无落盘图或图不可读）",
                    "graph_file": _gfile, "denominator": 0}
        _rate, _internal, _unres = self._m318_resolve_rate(_stats)
        _ext = int(_stats.get("external_calls", 0) or 0)
        _den = _internal + _unres
        if _den <= 0:
            return {"status": "UNAVAILABLE", "resolve_rate": None,
                    "why": "empty_denominator（internal+unresolved=0）",
                    "graph_file": _gfile, "denominator": 0,
                    "external_calls": _ext}
        return {"status": "ok", "resolve_rate": round(float(_rate), 4),
                "internal_resolved": int(_internal), "unresolved": int(_unres),
                "denominator": int(_den), "external_calls": _ext,
                "graph_file": _gfile,
                "rule": "rate = internal/(internal+unresolved)，external 不计入分母"}

    def detect_structure_changes(self, scan_dirs: list | None = None,
                                 emit: bool = True) -> dict[str, Any]:
        """★第311批 刀2：扫描域文件 (path, mtime, size, 方法数) 指纹差分 → 一条聚合脉冲。

        设计约束（都来自 310 前置分析的实测数字，不是拍脑袋）：
          * **不做文件系统 watcher**（Windows 无 inotify），在既有节拍里做指纹比对；
          * **不做逐文件触发**：活体单次全量重扫实测 27.91s，472 文件全变 ⇒ 约 3.7 小时
            CPU，而每日自认知拍总共才 122s ⇒ 必须聚合成**一条**事件（L3，可丢）；
          * **只在 (mtime,size) 变时才解析 AST 数方法数** ⇒ 稳态开销是 N 次 stat（毫秒级），
            首跑一次性解析全量（实测 1~2s），满足「新增节拍 ≤5s 增量」预算；
          * 首跑只建**基线**不发事件（否则每次重启都发一条「全库都变了」的假脉冲）；
          * 进程内节流 `_M311_MIN_INTERVAL_SEC`；基线不落盘（本批写入面不含 data/）。

        Returns:
            dict：status ∈ baseline/unchanged/changed/throttled，附带差集与耗时。
        """
        import glob as _glob
        _t0 = time.time()
        _root = self._project_root or os.getcwd()
        _dirs = scan_dirs
        if not _dirs:
            try:
                import config as _cfg
                _dirs = list(getattr(_cfg, "CALL_GRAPH_SCAN_DIRS", []) or [])
            except Exception as e:
                silent_exc(e, where="nucleus.self_inspector::detect_structure_changes:dirs", level="debug")
                _dirs = []
        _rel_files: list[str] = []
        for _d in _dirs:
            _abs = os.path.join(_root, _d)
            if not os.path.isdir(_abs):
                continue
            for _p in _glob.glob(os.path.join(_abs, "**", "*.py"), recursive=True):
                if "__pycache__" in _p:
                    continue
                _rel_files.append(os.path.relpath(_p, _root).replace("\\", "/"))
        _rel_files.sort()
        _cache = getattr(self, "_m311_fp_cache", None)
        if not isinstance(_cache, dict):
            _cache = {}
            self._m311_fp_cache = _cache
        _last = float(getattr(self, "_m311_last_scan_ts", 0.0) or 0.0)
        if _last and (_t0 - _last) < self._M311_MIN_INTERVAL_SEC:
            return {"status": "throttled", "skipped_sec": round(_t0 - _last, 1),
                    "min_interval_sec": self._M311_MIN_INTERVAL_SEC, "emitted": False}
        self._m311_last_scan_ts = _t0
        _baseline = not bool(_cache)
        _changed: list[str] = []
        _added: list[str] = []
        _new_cache: dict[str, dict] = {}
        for _rel in _rel_files:
            _abs = os.path.join(_root, _rel)
            try:
                _st = os.stat(_abs)
            except OSError as e:
                silent_exc(e, where="nucleus.self_inspector::detect_structure_changes:stat", level="debug")
                continue
            _prev = _cache.get(_rel)
            if (_prev and _prev.get("mtime") == round(_st.st_mtime, 3)
                    and _prev.get("size") == int(_st.st_size)):
                _new_cache[_rel] = dict(_prev)
                continue
            _fp = {"mtime": round(_st.st_mtime, 3), "size": int(_st.st_size),
                   "methods": _m311_count_methods(_abs)}
            _new_cache[_rel] = _fp
            if _baseline or _prev is None:
                _added.append(_rel)
            else:
                # mtime/size 任一变化都算「结构可能变了」（重写同内容 = 假阳性，
                # 但漏报的代价比多发一条 L3 事件高：漏报会让图长期陈旧）
                _changed.append(_rel)
        _removed = [] if _baseline else [p for p in _cache if p not in _new_cache]
        self._m311_fp_cache = _new_cache
        _elapsed = round((time.time() - _t0) * 1000.0, 1)
        if _baseline:
            _module_logger.info("[311刀2] 结构指纹基线建立: %d 文件（首跑不发事件）",
                                len(_new_cache))
            return {"status": "baseline", "files": len(_new_cache),
                    "emitted": False, "elapsed_ms": _elapsed}
        _total = len(_changed) + len(_added) + len(_removed)
        if not _total:
            return {"status": "unchanged", "files": len(_new_cache),
                    "emitted": False, "elapsed_ms": _elapsed}
        _payload = {
            "changed_files": _changed[:self._M311_MAX_LISTED],
            "added": _added[:self._M311_MAX_LISTED],
            "removed": _removed[:self._M311_MAX_LISTED],
            "changed_count": len(_changed), "added_count": len(_added),
            "removed_count": len(_removed),
            "scan_file_count": len(_new_cache),
            "fingerprint_as_of": _t0,
            # 上一张图的身份（309 刀3 起统计里就有）——消费方能算出「图比代码旧多少」
            "prev_graph_file": _DEAD_CODE_REVIEW_STATS.get("graph_file", ""),
            "prev_graph_mtime": _DEAD_CODE_REVIEW_STATS.get("graph_mtime", 0.0),
            "criteria_version": "2026-10-19.311",
        }
        _emitted = _m311_emit_structure_event(_payload) if emit else False
        _module_logger.info(
            "[311刀2] 结构变化: 改=%d 增=%d 删=%d（扫描 %d 文件，%.0fms）⇒ %s",
            len(_changed), len(_added), len(_removed), len(_new_cache), _elapsed,
            "已发 code.structure.changed(L3)" if _emitted
            else "未发射（无脉冲核 / emit=False）")
        return {"status": "changed", "changed": _changed[:self._M311_MAX_LISTED],
                "added": _added[:self._M311_MAX_LISTED],
                "removed": _removed[:self._M311_MAX_LISTED],
                "changed_count": len(_changed), "added_count": len(_added),
                "removed_count": len(_removed), "emitted": _emitted,
                "elapsed_ms": _elapsed}

    def _detect_unused_imports(self) -> list[dict[str, Any]]:
        """未使用导入/变量检测：调用 RUFF 检查 F401/F841。"""
        import subprocess as _sp
        _issues: list[dict[str, Any]] = []
        try:
            _proc = _sp.run(
                ['python', '-m', 'ruff', 'check', '--select', 'F401,F841', '.'],
                capture_output=True, text=True, timeout=TIMEOUT_CONFIG["llm_call"], check=False,
                encoding='utf-8', errors='replace', cwd=self._project_root,
            )
            _out = (_proc.stdout or '') + (_proc.stderr or '')
            for _line in _out.splitlines():
                if ': F401 ' in _line or ': F841 ' in _line:
                    _parts = _line.split(':')
                    if len(_parts) >= 3:
                        _f = _parts[0].strip()
                        _ln = int(_parts[1]) if _parts[1].isdigit() else 0
                        _code = 'F401' if 'F401' in _line else 'F841'
                        _msg = _line.split(_code)[-1].strip() if _code in _line else ''
                        _issues.append({
                            'file': _f, 'organ': 'global', 'method': '', 'line': _ln,
                            'type': f'unused_{_code.lower()}', 'severity': 'low',
                            'description': f'{_code}: {_msg}',
                            'suggestion': '删除未使用的导入或变量',
                        })
        except Exception as e:
            self._log(LogLevel.WARNING, f"异常已忽略（需关注）: {type(e).__name__}: {e}")
        return _issues[:20]

    def _detect_config_audit(self) -> list[dict[str, Any]]:
        """配置开关审计：扫描 config.py 中长期为 False 的功能开关。"""
        import os as _os
        _issues: list[dict[str, Any]] = []
        _config_path = _os.path.join(self._project_root, 'config.py')
        if not _os.path.exists(_config_path):
            return _issues
        try:
            with open(_config_path, encoding='utf-8', errors='ignore') as _fobj:
                _content = _fobj.read()
        except Exception as _e178:
            silent_exc(_e178, where="nucleus/self_inspector.py::_detect_config_audit.7216", level="debug")
            return _issues
        import re as _re
        for _m in _re.finditer(r'["\'](\w+_enabled|\w+_active|\w+_on)["\']\s*[:=]\s*False', _content):
            _name = _m.group(1)
            _line = _content[:_m.start()].count('\n') + 1
            _issues.append({
                'file': 'config.py', 'organ': 'config', 'method': '', 'line': _line,
                'type': 'config_disabled', 'severity': 'info',
                'description': f'功能开关 {_name} 当前为 False',
                'suggestion': '评估该功能是否已就绪，如已就绪可考虑启用',
            })
        return _issues


    def method_at_line(self, file_path: str, line: int) -> str:
        """493.284 D3：返回包含该行的最内层函数/方法名；找不到返回 ""。纯读、ast 缓存。"""
        try:
            _p = str(file_path or "").strip()
            _ln = int(line or 0)
            if not _p or _ln <= 0:
                return ""
            if not os.path.isabs(_p):
                _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                _p = os.path.join(_root, _p)
            _p = os.path.normpath(_p)
            if not os.path.isfile(_p):
                return ""
            _mtime = os.path.getmtime(_p)
            _cache = getattr(self, "_m284_ast_cache", None)
            if not isinstance(_cache, dict):
                _cache = {}
                self._m284_ast_cache = _cache
            _key = (_p, _mtime)
            _cached = _cache.get(_key)
            if isinstance(_cached, tuple) and len(_cached) == 2:
                _index = _cached[1]                 # 只缓存索引，tree 用完即弃
            else:
                with open(_p, "r", encoding="utf-8", errors="replace") as _fh:
                    _src = _fh.read()
                _tree = ast.parse(_src, filename=_p)  # ★284c：一律 parse，不再 200KB 门槛
                _index = []
                # ★284c：AST 索引只遍历语句节点（跳过表达式，结果与 ast.walk 等价但快 5-10x）
                _stack = [_tree]
                while _stack:
                    _node = _stack.pop()
                    if isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _start = _node.lineno
                        for _d in _node.decorator_list:
                            _start = min(_start, _d.lineno)
                        _end = getattr(_node, "end_lineno", None) or _node.lineno
                        _index.append((_start, _end, _node.name))
                    for _child in ast.iter_child_nodes(_node):
                        if isinstance(_child, (ast.stmt, ast.Module, ast.ExceptHandler)):
                            _stack.append(_child)
                _index.sort(key=lambda t: (t[0], -t[1]))
                _cache[_key] = (None, _index)
                if len(_cache) > 32:
                    for _k in list(_cache)[:len(_cache) - 32]:
                        _cache.pop(_k, None)
            _best, _best_start = "", -1
            for _start, _end, _name in _index:
                if _start <= _ln <= _end and _start >= _best_start:
                    _best, _best_start = _name, _start
            return _best
        except Exception as _e284:
            try:
                _module_logger.debug("[284 D3] method_at_line 失败: %s: %s",
                                     type(_e284).__name__, _e284)
            except Exception:
                silent_exc(_e284, where="SelfInspector.method_at_line", level="debug")
            return ""

    def impact_scope(self, target: str, *, kind: str = "auto", depth: int = 1) -> dict[str, Any]:
        """493.279：符号影响面（定义/调用/被调/测试/配置/文档/活账）。

        纯读：不写文件、不改状态、不起线程；单节失败不影响其他节。
        bytes 预筛：只对命中 target 的文件解码/取行号，保证 <3s。
        """
        _EMPTY = {"definition": [], "callers": [], "callees": [], "tests": [],
                  "configs": [], "docs": [], "ledger": [],
                  "summary": f"[279 impact] target={target} 定义=0 调用=0 测试=0 配置=0 文档=0 活账=0"}
        try:
            _t = str(target or "").strip()
            if not _t:
                return dict(_EMPTY)
            _root = self._project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            _excl = set(self._excluded_dirs) | {"_archive", "99_历史归档"}
            _kind = str(kind or "auto")
            _file_only = ""
            _line_hint = 0
            if _kind == "auto":
                if _t.endswith(".py"):
                    _kind, _file_only = "file", _t
                elif ":" in _t:
                    _p, _ln = _t.rsplit(":", 1)
                    if _ln.isdigit() and _p.endswith(".py"):
                        _kind, _file_only, _line_hint = "point", _p, int(_ln)
                    else:
                        _kind = "symbol"
                else:
                    _kind = "symbol"
            if _kind == "file":
                _file_only = _t
            if _kind == "point":
                _file_only = _file_only or _t.rsplit(":", 1)[0]
            _name = (os.path.splitext(os.path.basename(_file_only))[0]
                     if _kind in ("file", "point") and _file_only else _t)
            _name_b = _name.encode("utf-8", "replace")
            _def_re = re.compile(r"^\s*(?:async\s+)?(?:class|def)\s+" + re.escape(_name) + r"\b")
            _call_re = re.compile(r"\b" + re.escape(_name) + r"\s*\(")
            _target_norm = (os.path.normpath(os.path.join(_root, _file_only))
                            if _file_only else "")
            _defs, _callers, _tests = [], [], []
            _def_lines = set()
            _py_files = [p for p in self._m279_walk(_root, _excl | {"docs"})
                         if p.endswith(".py")]
            for _f in _py_files:
                _rel = os.path.relpath(_f, _root).replace("\\", "/")
                _is_target = bool(_target_norm) and os.path.normpath(_f) == _target_norm
                try:
                    with open(_f, "rb") as _fh:
                        _data = _fh.read()
                except Exception as _re279:
                    silent_exc(_re279, where="SelfInspector.impact_scope read", level="debug")
                    continue
                if not _is_target and _name_b not in _data:
                    continue
                _text = _data.decode("utf-8", "replace")
                _lines = _text.splitlines()
                if not _target_norm or _is_target:
                    for _i, _ln in enumerate(_lines, 1):
                        if _def_re.match(_ln):
                            _k = "class" if re.match(r"^\s*(?:async\s+)?class\s", _ln) else "def"
                            _defs.append({"file": _rel, "line": _i, "kind": _k})
                            _def_lines.add((_rel, _i))
                if _rel.startswith("tests/"):
                    if _call_re.search(_text):
                        _tests.append(_rel)
                    continue
                for _i, _ln in enumerate(_lines, 1):
                    if (_rel, _i) in _def_lines:
                        continue
                    if _call_re.search(_ln):
                        _callers.append({"file": _rel, "line": _i, "snippet": _ln.strip()[:120]})
            _defs = _defs[:200]
            _callers = _callers[:40]
            _tests = sorted(set(_tests))
            _callees = []
            if _defs:
                _d0 = _defs[0]
                _f0 = os.path.join(_root, _d0["file"])
                try:
                    with open(_f0, "r", encoding="utf-8", errors="replace") as _fh0:
                        _l0 = _fh0.readlines()
                    _start = max(0, int(_d0["line"]) - 1)
                    _indent = len(_l0[_start]) - len(_l0[_start].lstrip())
                    _body = []
                    for _ln in _l0[_start + 1:]:
                        if _ln.strip() and (len(_ln) - len(_ln.lstrip())) <= _indent:
                            break
                        _body.append(_ln)
                    _callees = self._m279_parse_callees(_body)
                except Exception as _ce:
                    silent_exc(_ce, where="SelfInspector.impact_scope callees", level="debug")
            _configs = []
            _main = re.sub(r"^_+", "", _name)
            _main = re.sub(r"_(?:m|v)\d+.*$", "", _main)
            _cfg_path = os.path.join(_root, "config.py")
            if _main and os.path.isfile(_cfg_path):
                try:
                    with open(_cfg_path, "r", encoding="utf-8", errors="replace") as _cf:
                        for _i, _ln in enumerate(_cf, 1):
                            if _main in _ln:
                                _configs.append({"line": _i, "text": _ln.strip()[:160]})
                                if len(_configs) >= 20:
                                    break
                except Exception as _cfe:
                    silent_exc(_cfe, where="SelfInspector.impact_scope configs", level="debug")
            _docs = []
            _docs_root = os.path.join(_root, "docs")
            if os.path.isdir(_docs_root):
                for _fp in self._m279_walk(_docs_root, _excl):
                    if not _fp.endswith(".md"):
                        continue
                    try:
                        with open(_fp, "rb") as _df:
                            if _name_b not in _df.read():
                                continue
                        _docs.append({"path": os.path.relpath(_fp, _root).replace("\\", "/"),
                                      "mtime": os.path.getmtime(_fp)})
                    except Exception as _de279:
                        silent_exc(_de279, where="SelfInspector.impact_scope docs", level="debug")
                        continue
            _docs.sort(key=lambda x: x.get("mtime", 0), reverse=True)
            _docs = _docs[:5]
            _ledger = []
            _lg_root = os.path.join(_root, "docs", "01_活跃路线图")
            if os.path.isdir(_lg_root):
                for _fn in sorted(os.listdir(_lg_root)):
                    if not (_fn.startswith("当前债务总账") and _fn.endswith(".md")):
                        continue
                    _fp = os.path.join(_lg_root, _fn)
                    try:
                        with open(_fp, "r", encoding="utf-8", errors="replace") as _lf:
                            for _i, _ln in enumerate(_lf, 1):
                                if _name in _ln:
                                    _ledger.append({"file": os.path.relpath(_fp, _root).replace("\\", "/"),
                                                    "line": _i, "text": _ln.strip()[:160]})
                    except Exception as _le279:
                        silent_exc(_le279, where="SelfInspector.impact_scope ledger", level="debug")
                        continue
            _summary = (f"[279 impact] target={_t} 定义={len(_defs)} 调用={len(_callers)} "
                        f"测试={len(_tests)} 配置={len(_configs)} 文档={len(_docs)} 活账={len(_ledger)}")
            try:
                _module_logger.info(_summary)
            except Exception as _lge279:
                silent_exc(_lge279, where="SelfInspector.impact_scope log", level="debug")
            return {"definition": _defs, "callers": _callers, "callees": _callees,
                    "tests": _tests, "configs": _configs, "docs": _docs,
                    "ledger": _ledger, "summary": _summary}
        except Exception as _e279:
            silent_exc(_e279, where="SelfInspector.impact_scope", level="debug")
            return {}

    def _m279_walk(self, root: str, excl: set) -> list[str]:
        """279：scandir 迭代（不跟符号链接）；比 os.walk 在 Windows 快一个量级。"""
        _out = []
        _stack = [root]
        while _stack:
            _d = _stack.pop()
            try:
                with os.scandir(_d) as _it:
                    for _e in _it:
                        try:
                            _is_dir = _e.is_dir(follow_symlinks=False)
                        except OSError as _se279d:
                            silent_exc(_se279d, where="SelfInspector._m279_walk.is_dir", level="debug")
                            continue
                        if _is_dir:
                            if (_e.name in excl or _e.name in
                                    ("历史备份归档", "archive", "_归档", "99_历史归档")
                                    or _e.name.startswith(".bak")):
                                continue
                            _stack.append(_e.path)
                        else:
                            try:
                                if _e.is_file(follow_symlinks=False):
                                    _out.append(_e.path)
                            except OSError as _se279f:
                                silent_exc(_se279f, where="SelfInspector._m279_walk.is_file", level="debug")
                                continue
            except OSError as _we279:
                silent_exc(_we279, where="SelfInspector._m279_walk", level="debug")
                continue
        return _out

    def _m279_parse_callees(self, body_lines: list[str]) -> list[dict[str, Any]]:
        """279：定义体里的 self.x( / mod.x( 计数。"""
        _c: dict[str, int] = {}
        for _ln in body_lines:
            for _m in re.finditer(r"self\.(\w+)\s*\(", _ln):
                _c[_m.group(1)] = _c.get(_m.group(1), 0) + 1
            for _m in re.finditer(r"\b(\w+)\.(\w+)\s*\(", _ln):
                _k = f"{_m.group(1)}.{_m.group(2)}"
                _c[_k] = _c.get(_k, 0) + 1
        return [{"name": k, "count": v}
                for k, v in sorted(_c.items(), key=lambda x: -x[1])[:30]]



# 注：threading 已提升至文件顶部导入（__init__ 需要用到锁），此处不再重复导入。

_self_inspector: SelfInspector | None = None
_self_inspector_lock = threading.Lock()

# ===== ★318批刀2：per-item 按 criteria_version 留样（模块级出口）=====
# 判死档打开后清单会一次涌进数百条，滚动 7 份会被后续产物冲掉 ⇒ 按版本各留一份。
_DEAD_CODE_PER_ITEM_BY_VERSION: dict = {}


def _m318_record_per_item(version: str, items: list) -> int:
    """★318批刀2：按 `criteria_version` 留样（每版本上限 500 条）。返回该版本累计条数。"""
    if not items:
        return len(_DEAD_CODE_PER_ITEM_BY_VERSION.get(version) or [])
    _lst = _DEAD_CODE_PER_ITEM_BY_VERSION.setdefault(version, [])
    for _it in items[:500]:
        _lst.append(_it)
    del _lst[500:]
    return len(_lst)


def get_dead_code_per_item_by_version() -> dict:
    """★318批刀2：读 per-item 按版本留样（拷贝，只读；供压测/报告跨批对表）。"""
    return {_k: list(_v) for _k, _v in _DEAD_CODE_PER_ITEM_BY_VERSION.items()}


# ★第308批 刀2：dead_code 中间档「待复核清单」的**统计口径**出口。
#   307 批把它作为 severity=info 的 issue 堆进 issues（实测 533 条），但下游全都不消费：
#   自动入队按 min_severity="medium" 拦、趋势门禁不判死 —— 长期无人看的清单等于噪声。
#   本批改为「不进 issues、只计数」，由趋势门禁读 get_dead_code_review_stats() 展示数量。
#   语义边界：待复核 ≠ 死代码；数字大只说明**图解析率不足**，不得据此删码。
_DEAD_CODE_REVIEW_STATS: dict = {
    "count": 0, "mode": "unknown", "coverage": 0.0,
    "node_count": 0, "in_edge_count": 0,
    # ★第309批 刀3：图身份（哪份图 / 何时落），待复核数随图漂移时据此解释
    "graph_file": "", "graph_mtime": 0.0,
    "samples": [], "items": [], "as_of": 0.0,
    # ★330批刀1（M2 分层）：hard 档拆三份的默认值。None = 「还没算过」，
    #   与 0（「算过，就是 0 条」）严格区分 —— 开闸判定不许把两者混为一谈。
    "hard_strict_total": None, "hard_loose_total": None,
    "hard_unverified_total": 0, "hard_probe_ok": None, "hard_tier_sum_ok": None,
}


# ===== ★325批刀2：O3 开闸准备（抽验 / 降量归因 / 三档打印）=====
# 背景：小林裁决开闸口径 = **O3**（hard 档候选数 ≤N 且抽 20 条误判 ≤10%）。
# 实测 hard=548 ≫ N(50~100) ⇒ 先要"看得见构成"，再谈降量；降法**不由本模块裁决**，
# 本模块只给数据（谁占大头、每类可消多少）。
#: 抽验通过线（20 条里误判不超过 2 条）
# ★326批刀2（小林裁决①）：**O3 的 N 口径钉死**。
#   ★330批刀1（小林拍板②·M2 分层）：N 的承担者由粗档 `hard` **收窄为 `hard_strict`**。
#   hard 档已拆两层，旧写法 `evidence_tier == "hard"` 在 330 之后**不再是一个会出现的值**
#   —— 照抄会把 N 算成 0（= 假装达标），故此处与实现一并写清：
#   N = **`evidence_tier == "hard_strict"` 的候选条数**，
#       即「图内三层（static/byname/typed_infer）皆无入边」**且**
#          「图外 probe 四类（string_ref / protocol_name / test_ref / attr_bound）皆空」
#          —— 这就是 M1 双证据，与 `_m330_classify_hard_tier` 的判定逐字对应。
#   **不是** `hard_loose`（图外还有痕迹，只降级待复核）、**不是**判死总数、
#   **不是**待复核清单条数、更不是"解析率那把宽尺子"推算出来的数。
#   probe 不可用（`hard_unverified`）时 N 记 None 不记 0，结论判 UNAVAILABLE。
#   任何"到没到 N"的结论只能用这个口径复算。
#   ★333批刀1：该口径现在**只用于记录与趋势跟踪**——总量不再是开闸门槛，
#     开闸消费约束见 `_O3_INTAKE_MAX_PER_DAY`（每天入池候选 ≤1 条）。
# ★333批刀1（小林拍板① · 2026-10-21）：**N 线重裁 —— 总量不再是开闸门槛**。
#   历史：330/331 把 `_O3_N_TARGET=100` 当作「hard_strict 总量 ≤100」的开闸通过线。
#   331刀7 实测 strict=449，其中 91.7% 是仓内**唯一命名**的公开方法、私有方法 0%
#   ⇒ 这条线**量错了对象**：它想约束的是「每天入池/消费多少条」，
#     却写成了「仓里一共有多少条」。池大 ≠ 每天入池多。
#   现裁定：① strict 总量**只作记录项**（每圈打印、跟踪趋势，**不再 FAIL**）；
#           ② 开闸消费约束改为 **每天入池候选 ≤1 条**（`_O3_INTAKE_MAX_PER_DAY`）；
#           ③ ⑤抽验 ≤10%（`_O3_MISJUDGE_LINE`）**保持硬线**，判据严格性不放宽。
#   附加裁定：`hard_unverified`（probe 不可用）**不计入任何门槛、不填 0**
#           —— 「计入分母、不计分子」那套口径**已裁不采纳**（330刀1 沿用）。
_O3_N_RECORD_TARGET = 100           # 记录项：strict 总量趋势跟踪，**不参与开闸判定**
_O3_N_TARGET = _O3_N_RECORD_TARGET  # 历史名（消费方兼容）；语义已降级为「记录项」
_O3_N_TARGET_KIND = "record_only"   # 显式标记（铁律153）：本常量不作任何 FAIL 条件
_O3_INTAKE_MAX_PER_DAY = 1          # ★真正的开闸消费约束：每天入池候选 ≤1 条
_O3_INTAKE_WINDOW_SEC = 86400       # 入池速率统计窗口（秒）
#: O3 死码候选入池标记——**显式集合/布尔**（铁律153：禁"理由字符串里找关键字"）
_O3_INTAKE_ISSUE_TYPES = frozenset({"dead_code_candidate", "dead_code"})
_O3_INTAKE_BOOL_FIELD = "o3_dead_code"
# ★335批刀1：入池标记的规则名与版本戳（消费方写 pending 条目时同源引用，
#   避免"报表说 335 版、条目说别的"）。
_M335_O3_RULE = "O3_OPEN_GATE_335"
_M335_O3_MARKER = "335.cg.v1"
_O3_N_SOURCE = ("evidence_tier=hard_strict（图内三层皆无入边 且 图外 probe 四类"
                "string_ref/protocol_name/test_ref/attr_bound 皆空）")
#: hard 档候选池留存上限（抽验靶子；>池上限时抽验只代表池内，须在结果里标注）
_O3_HARD_POOL_MAX = 1000

_O3_MISJUDGE_LINE = 0.10
# ★340批刀3（小林拍板 A+C）：判死行动面的**独立 severity 档**与触发链。
#   A 定语义：`mode == "review"`（解析率中间档 ⇒ 只出待复核清单，不判死）；
#   C 定触发：`sample=PASS ∧ misjudge ≤ _O3_MISJUDGE_LINE` **连续 ≥3 tick**。
#   ★N=3 写死：与"≥3 行同代次"纪律同源（单拍读数不足判）。
#     改这个数 = 改判据口径，须单独立批，不得随手调。
_M340_JUDGE_ACTION_MIN_TICKS = 3
# ★只解判死类，不解全局：`_detect_dead_code` 的**硬档产物 severity 恒 'low'**
#   （judge 档设计内取值），而 `EvolutionLoop:315` 对其余类型仍维持
#   `min_severity="medium"` —— 本批不改那条线。
_M340_DEAD_CODE_SEVERITY_KIND = "independent_dead_code"
#: hard_strict 档判死条目的设计内 severity（池内条目未落该字段时的取值依据）
_M340_DEAD_CODE_HARD_SEVERITY = "low"
_M340_SEVERITY_ORDER = {"high": 3, "medium": 2, "low": 1, "info": 0}
#: 连续 tick 计数（**进程内**；跨进程不拼接，与 proc_gen 纪律同源）
_M340_JUDGE_ACTION_STATE = {"streak": 0, "last_tick": None, "last_open": False}


# ===== ★444刀1：判死池的后台刷新 =====
#: `streak` **只在 `as_of` 变化时才 +1**（340 刀3 的幂等设计：同一轮扫描重复调用不虚增）。
#: 而 `as_of` 只有 `_detect_dead_code()` 跑完才更新，该函数在生产里只由
#: `detect_code_issues()` 的自检视节拍触发（实测数小时一轮）⇒ 单进程内要爬满
#: 3 轮得等 9+ 小时，**一重启就归零** ⇒ O3 永远开不了闸
#: （443 实测：老进程 `连续=8/3 OPEN`，新进程 `0/3`）。
#: 本函数把「判死池过期就后台重扫」做成显式节拍，让 streak 有料可涨。
_M444_REFRESH_LOCK = threading.Lock()
_M444_REFRESH_LAST_START = 0.0
_M444_REFRESH_RUNNING = False


def refresh_dead_code_review_async(max_age_sec: float | None = None) -> dict:
    """判死池为空/过期时，**后台线程**跑一次 `_detect_dead_code()`（不阻塞调用方）。

    单次扫描实测 ~25s（1418 文件 AST），绝不能塞进 5 分钟的 O3 节拍里同步跑。
    并发保护：同一时刻最多一个扫描线程。

    Returns:
        ``{"status": fresh|started|running|disabled|skipped_test, "age_sec": float|None}``
    """
    global _M444_REFRESH_RUNNING, _M444_REFRESH_LAST_START
    _out: dict = {"status": "skipped", "age_sec": None}
    _max_age = 1800.0
    try:
        import config as _c444
        if not bool(getattr(_c444, "ENABLE_M444_DEAD_CODE_REFRESH", True)):
            _out["status"] = "disabled"
            return _out
        if max_age_sec is not None:
            _max_age = float(max_age_sec)
        else:
            _max_age = float(getattr(_c444, "M444_DEAD_CODE_REFRESH_SEC", 1800.0) or 1800.0)
        # 测试模式下不自动起线程（除非调用方显式给 max_age_sec）：避免单测里
        # 冒出 25s 的后台扫描，把用例拖成"偶发超时"。
        if max_age_sec is None and os.environ.get("PULSE_TEST_MODE") == "1":
            _out["status"] = "skipped_test"
            return _out
    except Exception as _ce:
        silent_exc(_ce, where="self_inspector::refresh_dead_code_review_async cfg", level="debug")

    _as_of = float(_DEAD_CODE_REVIEW_STATS.get("as_of") or 0.0)
    _age = (time.time() - _as_of) if _as_of > 0 else None
    _out["age_sec"] = _age
    if _age is not None and _age < max(60.0, _max_age):
        _out["status"] = "fresh"
        return _out

    with _M444_REFRESH_LOCK:
        if _M444_REFRESH_RUNNING:
            _out["status"] = "running"
            return _out
        _M444_REFRESH_RUNNING = True
        _M444_REFRESH_LAST_START = time.time()

    def _worker() -> None:
        global _M444_REFRESH_RUNNING
        try:
            get_self_inspector()._detect_dead_code()
        except Exception as _we:
            silent_exc(_we, where="self_inspector::refresh_dead_code_review_async worker",
                       level="warning")
        finally:
            with _M444_REFRESH_LOCK:
                _M444_REFRESH_RUNNING = False

    try:
        threading.Thread(target=_worker, name="m444_dead_code_refresh", daemon=True).start()
        _out["status"] = "started"
    except Exception as _te:
        silent_exc(_te, where="self_inspector::refresh_dead_code_review_async start",
                   level="warning")
        with _M444_REFRESH_LOCK:
            _M444_REFRESH_RUNNING = False
        _out["status"] = "start_failed"
    return _out
#: 候选数上限建议（小林：N=50—100）
_O3_CANDIDATE_MAX = 100
#: 图外可达证据的类型（**不看调用图**，避免拿判据自证判据）
_O3_PROBE_KINDS = ("string_ref", "protocol_name", "test_ref", "attr_bound")

#: ★365刀F1：增量检测器的**基线刷新留痕**（只观测，不改刷新策略、不阻断门禁）。
#: 为什么需要：`cc_ge50_new` / `long_method` / `branch|loc ceiling` 这几个检测器都是
#: **增量型**——每次扫描结束就把当前结果写回基线。于是同一份代码"首轮 60 条、之后恒 51 条"，
#: 重启后若基线未同步会重现 60 条，读数忽高忽低容易被误判成回归（364 D2 对照附带发现）。
#: 本表只记「刷新时刻 / 检测器（基线文件名）/ 刷新前后条目数」，供判读时把首轮与稳态分开看。
_M365_BASELINE_TRACE: list = []
_M365_BASELINE_TRACE_MAX = 50


def m365_baseline_refresh_report(limit: int = 20) -> dict:
    """★365刀F1：基线刷新读数（首轮 vs 稳态双列 ＋ 最近若干次明细）。

    口径：
      * ``first_round``：每个检测器**本进程内第一次**刷新后的条目数（＝未扣基线的原始读数）；
      * ``steady``：每个检测器**最近一次**刷新后的条目数（＝已按基线扣过的稳态读数）；
      * 两者不等即说明"首轮/稳态双列"确实存在，读数须分别标注，不可混报。
    """
    _rows = list(_M365_BASELINE_TRACE)
    _first: dict = {}
    _last: dict = {}
    for _r in _rows:
        _d = str(_r.get("detector") or "")
        if not _d:
            continue
        _first.setdefault(_d, _r)
        _last[_d] = _r
    return {
        "schema": "m365.baseline_refresh_trace/v1",
        "total_refresh": len(_rows),
        "detectors": sorted(_last),
        "first_round": {k: v.get("after") for k, v in _first.items()},
        "steady": {k: v.get("after") for k, v in _last.items()},
        "skew": {k: (v.get("after") != _first[k].get("after"))
                 for k, v in _last.items() if k in _first},
        "recent": _rows[-max(1, int(limit)):],
    }

_M325_NAME_INDEX = {"built": False, "names": {}, "ok": False}
_M325_NAME_INDEX_LOCK = threading.RLock()  # ★493.388 刀3(#51)：锁内一次性发布 + 快照读
_M325_NAME_INDEX_BUILDING = False  # ★493.388 返工：锁外构建标记（不持锁做 IO）


def _m325_build_name_index(project_root=None) -> dict:
    """一次性扫全仓建「标识符 → 图外出现证据」索引；★493.388 返工：锁外构建、锁内一次性发布。"""
    global _M325_NAME_INDEX_BUILDING
    def _snap():
        with _M325_NAME_INDEX_LOCK:
            return {"built": bool(_M325_NAME_INDEX.get("built")),
                    "names": dict(_M325_NAME_INDEX.get("names") or {}),
                    "ok": bool(_M325_NAME_INDEX.get("ok"))}
    with _M325_NAME_INDEX_LOCK:
        if _M325_NAME_INDEX.get("built"):
            return _snap()
        if _M325_NAME_INDEX_BUILDING:
            # 另一线程构建中：不阻塞等待，返回旧快照（built=False，不露半构建）
            return _snap()
        _M325_NAME_INDEX_BUILDING = True
    _idx = None
    try:
        _idx = _m325_build_name_index_unlocked(project_root)
    except Exception as _e_b388:
        silent_exc(_e_b388, "self_inspector::_m325_build_name_index build", level="warning")
        _idx = None
    with _M325_NAME_INDEX_LOCK:
        try:
            if isinstance(_idx, dict) and not _M325_NAME_INDEX.get("built"):
                _M325_NAME_INDEX.update({"built": True, "names": _idx, "ok": True})
        finally:
            _M325_NAME_INDEX_BUILDING = False
        return {"built": bool(_M325_NAME_INDEX.get("built")),
                "names": dict(_M325_NAME_INDEX.get("names") or {}),
                "ok": bool(_M325_NAME_INDEX.get("ok"))}


def _m325_build_name_index_unlocked(project_root=None):
    """★493.388 返工：实际全仓扫描（不持锁、不做全局发布）；失败返回 None（不缓存失败）。"""
    _root = project_root or os.getcwd()
    _skip = {".git", "__pycache__", "tmp", "node_modules", ".arts", "logs", "data",
             "_archive", "_quarantine"}
    _idx: dict = {}

    def _slot(_nm):
        _s = _idx.get(_nm)
        if _s is None:
            _s = {"files": set(), "tests": False, "setattr": False}
            _idx[_nm] = _s
        return _s

    try:
        for _dp, _dn, _fn in os.walk(_root):
            _dn[:] = [d for d in _dn
                      if d not in _skip and not d.startswith(".bak_batch")]
            for _f in _fn:
                if not _f.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _f)
                _rel = os.path.relpath(_p, _root).replace(os.sep, "/")
                try:
                    _src = open(_p, encoding="utf-8", errors="ignore").read()  # noqa: SIM115
                    _tree = ast.parse(_src, filename="<self_inspector>")
                except (OSError, SyntaxError, ValueError) as _m369_e:
                    silent_exc(_m369_e, where="nucleus/self_inspector.py:_m325_build_name_index", level="debug")
                    continue
                _in_tests = _rel.startswith("tests/")
                for _n in ast.walk(_tree):
                    if isinstance(_n, ast.Constant) and isinstance(_n.value, str):
                        _v = _n.value
                        if _v.isidentifier():
                            _s = _slot(_v)
                            _s["files"].add(_rel)
                            if _in_tests:
                                _s["tests"] = True
                    elif isinstance(_n, ast.Call):
                        _fn2 = _n.func
                        _fname = (_fn2.id if isinstance(_fn2, ast.Name)
                                  else (_fn2.attr if isinstance(_fn2, ast.Attribute) else ""))
                        if _fname == "setattr" and len(_n.args) >= 2:
                            _a1 = _n.args[1]
                            if isinstance(_a1, ast.Constant) and isinstance(_a1.value, str):
                                _slot(_a1.value)["setattr"] = True
    except Exception as _e:
        silent_exc(_e, where="self_inspector::_m325_build_name_index", level="warning")
        return None
    return _idx


def _m325_name_index_ok_snapshot() -> bool:
    with _M325_NAME_INDEX_LOCK:
        return bool(_M325_NAME_INDEX.get("ok"))


def _m325_probe_reachable(item: dict, project_root=None) -> list:
    """图外独立可达证据探查（**不读调用图**）。返回命中的证据类型列表。

    判据为什么长这样：hard 档的定义是"三层（static/byname/infer）皆无入边"，
    所以任何**图内**信号都会自证为"无证据"。要独立，只能看图外痕迹：
      string_ref     名字被当字符串写进别的文件 ⇒ 反射/事件注册/动态派发可能
      protocol_name  __xx__ 或 on_/handle_/do_ 前缀 ⇒ 框架/协议回调，图天然看不见
      test_ref       tests/ 里出现 ⇒ 至少测试可达（不该算"死"）
      attr_bound     名字被 setattr/回调表绑定 ⇒ 运行期动态挂载
    """
    _name = str((item or {}).get("method") or (item or {}).get("name") or "")
    if not _name:
        return ["no_name"]
    _idx = _m325_build_name_index(project_root)
    _hit = []
    _slot = (_idx.get("names") or {}).get(_name)
    if _slot:
        if _slot.get("files"):
            _hit.append("string_ref")
        if _slot.get("tests"):
            _hit.append("test_ref")
        if _slot.get("setattr"):
            _hit.append("attr_bound")
    if (_name.startswith("__") and _name.endswith("__")) or _name.startswith(
            ("on_", "handle_", "do_")):
        _hit.append("protocol_name")
    return _hit


# ===== ★330批刀1：hard 档分层（M2）＋双证据（M1）=====
# 背景：329 前置坐实 A 抽验 4/20 误判**全部**是 string_ref 命中，而 hard 档判死时
# 完全不看图外证据（注释却写着「三层皆无入边且图外无证据」）⇒ 注释与实现不一致、
# 判据过宽。小林拍板②：M2 分层 + M1 双证据。
_M330_HARD_TIERS = ("hard_strict", "hard_loose", "hard_unverified")

# ===== ★337批刀9：typed_infer 关闭的**代价登记**（防 strict +4）=====
# 这 4 个方法在 337 之前**只有 1 条 typed_infer 入边**撑着；洞开默认关之后它们
# 会变成"图内三层皆无入边"，按 `_m330_classify_hard_tier` 落 hard_strict ⇒
# strict +4。它们都是真实的公开 API（缓存序列化 / 报告信封的 P0 判定与消费回执），
# 不是死码。**登记口径＝(相对文件路径, 方法名)**；匹配用 `endswith` 是因为
# `_f_norm` 在扫描里是绝对路径。
# 判级：登记项即使 `_hit_infer=False` 也走 `infer-only`（软档），**不进 hard 池**。
# 撤销条件：这 4 个方法出现 static/unique_name 级入边证据后即可删除本表项。
# ★342批刀4：登记表补**类名**（三元组）。原因是取证时必须能唯一定位节点：
#   `nucleus/reporting/report_envelope.py` 里有 **3 个 `to_dict`**
#   （Anomaly / ReportEnvelope / ConsumeResult），只按 (文件, 方法) 找会按 dict
#   遍历顺序**随机**命中一个，进而拿 `Anomaly.to_dict` 的入边冒充
#   `ReportEnvelope.to_dict` —— 那比没证据更坏：它给出看起来很合理的错数。
_M337_TYPED_ONLY_METHODS = (
    ("nucleus/llm/semantic_cache.py", "CacheEntry", "to_dict"),
    ("nucleus/reporting/report_envelope.py", "ReportEnvelope", "to_dict"),
    # ★343刀5（E-8 已裁）：以下 2 项**已撤表**，不再走 infer-only 软档：
    #   `ReportEnvelope.has_p0` / `ReportEnvelope.record_consume_result`
    #   依据：342刀4 `_m342_typed_only_evidence` 实测两项 `unique_name=1`
    #   （图里存在 unique_name 级入边 = 撤销条件"出现 static/unique_name 级入边"
    #   已满足）。**保留的两项仍无证据**，不许顺手一起撤。
    #   撤表不是删除方法：它们照常参与判死，只是**不再享受 infer-only 豁免**，
    #   若真无入边则会按 hard_tier 正常入池（分母可能上升 —— 这正是本刀的观察点）。
)

#: ★343刀5：撤表台账（file, cls, method, 依据）——留痕与报告共用同一份数据源，
#:   避免"报告写撤 2 条、代码里其实撤了 3 条"这类口径分叉。
_M343_TYPED_ONLY_DEREGISTERED = (
    ("nucleus/reporting/report_envelope.py", "ReportEnvelope", "has_p0",
     "unique_name_in_edges=1"),
    ("nucleus/reporting/report_envelope.py", "ReportEnvelope",
     "record_consume_result", "unique_name_in_edges=1"),
)
_M343_DEREG_LOGGED = False


def _m343_note_typed_deregister() -> None:
    """撤表留痕（幂等，一次；可 grep `[343判死] typed_only_deregister`）。

    为什么留痕：撤表会**改变判死分母**（原先被 infer-only 软档兜住的方法，
    撤表后要按真实入边重新定档）。没有这一行，日后看到 hard_total 变化
    无法区分"新增死码"与"撤表导致的口径位移"（铁律166 同源）。
    """
    global _M343_DEREG_LOGGED
    if _M343_DEREG_LOGGED:
        return
    _M343_DEREG_LOGGED = True
    for _f, _c, _m, _b in _M343_TYPED_ONLY_DEREGISTERED:
        _module_logger.info(
            "[343判死] typed_only_deregister file=%s cls=%s method=%s "
            "basis=%s registry_now=%d ref=342刀4证据",
            _f, _c, _m, _b, len(_M337_TYPED_ONLY_METHODS))


def _m337_typed_only(file_norm: str, method: str, cls: str = "") -> bool:
    """该 (文件, 方法) 是否属"仅靠 typed_infer 活着"的登记项（只读，零副作用）。

    ★342批刀4：新增可选 `cls`。**不传时判定行为与 337 原实现一字不变**
    （既有的两参调用点、`tests/test_m337_batch.py` 的两参断言都不受影响）；
    传了才按类名收紧 —— 供证据函数精确定位节点用。
    """
    _m343_note_typed_deregister()
    _f = str(file_norm or "").replace("\\", "/")
    for _rf, _rc, _rm in _M337_TYPED_ONLY_METHODS:
        if _rm != method or not _f.endswith(_rf):
            continue
        if cls and _rc and _rc != cls:
            continue
        return True
    return False


# ===== ★342批刀4：登记项的**证据留痕**（E-4）=====
# 登记表的撤销条件写的是「这 4 个方法出现 static/unique_name 级入边证据后即可
# 删除本表项」。可 338/340 连挂两批，判据侧只看到「0 条」而**看不到**这 4 个
# 方法的入边到底长什么样 —— 「看不见」被读成了「没证据」。
# 本函数把这件事实打成一行可 grep 的证据：每类入边几条、图外有没有痕、撤销条件
# 满没满。★只取证不改判级：`revocable=True` 只是「可以撤了」的建议，撤表由人裁。
_M342_EVIDENCE_DONE = False
_M342_EVIDENCE_CACHE: dict = {}


def _m342_load_latest_graph(project_root=None):
    """读最新一份调用图（`data/call_graph/graph_*.json`）。取不到返回 (None, 原因)。"""
    import glob as _g342
    _root = project_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _pat = os.path.join(_root, "data", "call_graph", "graph_*.json")
    _files = sorted(_g342.glob(_pat), key=os.path.getmtime)
    if not _files:
        return None, "no_graph_file"
    _f = _files[-1]
    try:
        with open(_f, "r", encoding="utf-8", errors="replace") as _fh:
            _d = json.load(_fh)
    except (OSError, ValueError) as _e342g:
        silent_exc(_e342g, where="nucleus.self_inspector::_m342_load_latest_graph", level="debug")
        return None, "graph_parse_failed:%s" % type(_e342g).__name__
    if not isinstance(_d, dict):
        return None, "graph_not_object"
    _d["_m342_path"] = _f
    _d["_m342_mtime"] = os.path.getmtime(_f)
    return _d, ""


def _m342_typed_only_evidence(project_root=None, force: bool = False) -> dict:
    """★342刀4：为 4 个登记项逐方法产出 static/unique_name 证据（只读、幂等）。

    Returns:
        `{"graph": {...}, "rows": [{file, cls, method, node_id, in_static,
        in_unique_name, in_self_attr, in_typed_infer, in_total, out_of_graph,
        revocable, action}], "unavailable": str}`
        —— `unavailable` 非空表示**拿不到图**，此时 `rows=[]`，判据必须走
        「不可判」而不是「零入边」（铁律166：没读到 ≠ 是 0）。

    为什么幂等缓存：本函数由判死主循环**逐方法**触发，4 个方法会调 4 次；
    每次都读 3MB 图纯属浪费。`force=True` 供隔离验证/复算用。
    """
    global _M342_EVIDENCE_DONE, _M342_EVIDENCE_CACHE
    if _M342_EVIDENCE_DONE and not force:
        return _M342_EVIDENCE_CACHE

    _out = {"graph": {}, "rows": [], "unavailable": ""}
    _gd, _why = _m342_load_latest_graph(project_root)
    if _gd is None:
        _out["unavailable"] = _why
        _M342_EVIDENCE_CACHE = _out
        _M342_EVIDENCE_DONE = True
        _module_logger.warning(
            "[342判死] typed_only 证据不可得（%s）⇒ 4 个登记项的入边**不做判定**，"
            "沿用登记表；不填 0、不据此撤表", _why)
        return _out

    _nodes = {str(_n.get("id") or ""): _n for _n in (_gd.get("nodes") or [])
              if isinstance(_n, dict)}
    _by_fc = {}
    for _nid, _n in _nodes.items():
        _k = (str(_n.get("file") or "").replace("\\", "/"), str(_n.get("cls") or ""))
        _by_fc.setdefault(_k, {})[str(_n.get("name") or "")] = _nid
    _inb = {}
    for _e in (_gd.get("edges") or []):
        if not isinstance(_e, dict):
            continue
        _ce = str(_e.get("callee") or "")
        if not _ce:
            continue
        _k = str(_e.get("kind") or "static")
        _slot = _inb.setdefault(_ce, {})
        _slot[_k] = int(_slot.get(_k, 0)) + 1

    _K_STATIC = ("static", "framework_hook", "event", "entry")
    _rows = []
    for _rf, _rc, _rm in _M337_TYPED_ONLY_METHODS:
        # ★342刀4：**按 (文件, 类名, 方法名) 三元组精确定位** —— 只按 (文件, 方法)
        #   找会在同名多类时随机命中（report_envelope.py 有 3 个 to_dict）。
        _cls = _rc
        _hit_nid = ""
        _names = (_by_fc.get((_rf, _rc)) or {})
        if _rm in _names:
            _hit_nid = _names[_rm]
        if not _hit_nid:
            # 精确未命中才退回「同文件任意类同名」并**显式标记**（不许静默换对象）
            for (_f342, _c342), _nm2 in _by_fc.items():
                if _f342.endswith(_rf) and _rm in _nm2:
                    _cls = _c342
                    _hit_nid = _nm2[_rm]
                    break
        _cnt = dict(_inb.get(_hit_nid) or {}) if _hit_nid else {}
        _static = sum(int(_cnt.get(k, 0)) for k in _K_STATIC)
        _uniq = int(_cnt.get("unique_name", 0))
        _sattr = int(_cnt.get("self_attr", 0))
        _infer = int(_cnt.get("typed_infer", 0))
        _total = sum(int(v) for v in _cnt.values())
        # 撤销条件（登记表注释原文）：出现 static / unique_name 级入边证据
        _revocable = bool(_static > 0 or _uniq > 0)
        _rows.append({
            "file": _rf, "cls": _cls or "?", "method": _rm,
            "node_id": _hit_nid or None,
            "in_static": _static, "in_unique_name": _uniq,
            "in_self_attr": _sattr, "in_typed_infer": _infer,
            "in_total": _total, "in_other": max(0, _total - _static - _uniq - _sattr - _infer),
            "revocable": _revocable,
            "action": ("revocable_drop_registry" if _revocable else "keep_registry"),
        })

    _out["graph"] = {
        "path": os.path.basename(str(_gd.get("_m342_path") or "")),
        "mtime": float(_gd.get("_m342_mtime") or 0.0),
        "code_version": _gd.get("code_version"),
        "criteria_version": _gd.get("criteria_version"),
        "nodes": len(_nodes), "edges": len(_gd.get("edges") or []),
    }
    _out["rows"] = _rows
    _M342_EVIDENCE_CACHE = _out
    _M342_EVIDENCE_DONE = True

    _n_rev = sum(1 for _r in _rows if _r["revocable"])
    _module_logger.info(
        "[342判死] typed_only 证据汇总 登记=%d 可撤=%d graph=%s mtime=%.0f "
        "code_version=%s nodes=%d edges=%d",
        len(_rows), _n_rev, _out["graph"]["path"], _out["graph"]["mtime"],
        _out["graph"]["code_version"], _out["graph"]["nodes"], _out["graph"]["edges"])
    for _r in _rows:
        _module_logger.info(
            "[342判死] typed_only file=%s cls=%s method=%s static=%d unique_name=%d "
            "self_attr=%d typed_infer=%d total=%d revocable=%s action=%s",
            _r["file"], _r["cls"], _r["method"], _r["in_static"], _r["in_unique_name"],
            _r["in_self_attr"], _r["in_typed_infer"], _r["in_total"],
            _r["revocable"], _r["action"])
    return _out


def _m342_typed_only_evidence_rows(project_root=None) -> list:
    """供外部（报表/判据）取证据行的薄封装；不可得时返回 `[]`（调用方须查 unavailable）。"""
    return list((_m342_typed_only_evidence(project_root) or {}).get("rows") or [])


# ★331批刀7：框架接口覆写切面 —— 唯一**强判据**的可移出面。
#   判据：方法名在框架基类（`base/` 下的 def 名集合）**有定义** ⇒ 它由框架按名回调，
#   不属"没人调用"。可复算：AST 提取，不靠"看着像"。
#   ★为什么只实施这一个切面：本次另测了两个候选，判据都**不蕴含可达性**，故只出证据：
#     · 仓内重名 ≥2（最多 37 条）——"定义了两次"不等于"被调用"，两次都没人调用照样是死的；
#     · do_/on_ 前缀（实测 0 条命中）。
_M331_FRAMEWORK_HOOK_CACHE: dict = {}


def _m331_framework_hook_names(root: str | None = None) -> set:
    """★331批刀7：框架基类的 def 名集合（AST 提取，可复算）。

    「框架接口覆写」的可证依据：调用方在框架里写的是 `self.<name>(...)`，而 `self`
    的静态类型是基类 —— 调用图上**挂在基类方法名下**，不会挂到子类覆写实现上，
    于是子类实现在图里"零入边"。这不是没人调用，是**图的固有盲区**。
    """
    if _M331_FRAMEWORK_HOOK_CACHE.get("names") is not None:
        return set(_M331_FRAMEWORK_HOOK_CACHE["names"])
    import ast
    _names: set = set()
    # 与 `_m325_build_name_index` 同口径：未显式传根时按 cwd
    _base = os.path.join(root or os.getcwd(), "base")
    try:
        if os.path.isdir(_base):
            for _f in os.listdir(_base):
                if not _f.endswith(".py"):
                    continue
                try:
                    import io
                    _src = io.open(os.path.join(_base, _f), encoding="utf-8",  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
                                   errors="replace").read()
                    _tree = ast.parse(_src, filename="<self_inspector>")
                except (SyntaxError, ValueError, OSError) as _pe:
                    silent_exc(_pe, where="self_inspector::_m331_framework_hook_names"
                                          " parse %s" % _f, level="debug")
                    continue
                for _n in ast.walk(_tree):
                    if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _names.add(_n.name)
    except OSError as _oe:
        silent_exc(_oe, where="self_inspector::_m331_framework_hook_names listdir", level="debug")
    _M331_FRAMEWORK_HOOK_CACHE["names"] = _names
    return set(_names)


#: ★348刀10（74号裁定）：协议/接口声明关键词 —— 命中的方法**不判死**。
#:   为什么用「声明」而不是「调用」判活：O3 的失败教训正是「无运行时调用方 != 死代码」，
#:   协议接口在定义阶段天然没有调用方。判据只认**该方法/该文件自己写下来的声明**，
#:   不去猜语义（铁律153：不从理由字符串找关键字）。
_M348_PROTOCOL_MARKERS = ("协议", "接口定义", "桥接", "通信桥", "通信接口",
                          "protocol", "interface definition", "bridge")


#: ★436刀1：`_m348_protocol_iface_declared` 的「文件 → (mtime,size,行列表)」缓存。
#:   原实现对**每个候选**都 `open().read()` + `splitlines()`（实测 952 候选 ×
#:   每次整文件），是 `_detect_dead_code` 剩余耗时的大头（profile：4.0s/轮）。
#:   缓存后同一文件在一轮里只读一次；文件改了（mtime/size 变）自动失效。
_M436_SRC_LINES_CACHE: dict = {}
_M436_SRC_LINES_MAX = 4096


def _m436_src_lines(path: str):
    """★436刀1：按 (mtime, size) 缓存 `splitlines()` 结果。读失败返回 None（不猜）。"""
    try:
        _st = os.stat(path)
        _cur = (float(_st.st_mtime), int(_st.st_size))
    except OSError as _e:
        silent_exc(_e, where="nucleus.self_inspector._m436_src_lines stat", level="debug")
        return None
    _hit = _M436_SRC_LINES_CACHE.get(path)
    if _hit is not None and _hit[0] == _cur:
        return _hit[1]
    try:
        _src = open(path, encoding="utf-8", errors="replace").read()  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
    except OSError as _e:
        silent_exc(_e, where="nucleus.self_inspector._m436_src_lines read", level="debug")
        return None
    _lines = _src.splitlines()
    if len(_M436_SRC_LINES_CACHE) < _M436_SRC_LINES_MAX:
        _M436_SRC_LINES_CACHE[path] = (_cur, _lines)
    return _lines


def _m348_protocol_iface_declared(item: dict) -> bool:
    """★348刀10：该候选所在方法/文件是否**自我声明**为协议·接口·桥接·通信面。

    取证顺序（全部为**静态**判据，零网络零执行）：
      ① 方法体源码里出现声明词（docstring / 注释都算 —— 协议接口的声明就是文档）；
      ② 同文件头 40 行内出现声明词（模块级声明，如「新人类族群通信桥」）；
      ③ 该方法名在 `tests/` 中被引用（`<name>(` 形态）—— 有测试即非死码。

    返回 True = **豁免**（交给人工，不判死）。任何异常返回 False（保守：不因取证失败而赦免）。
    """
    try:
        _f = str((item or {}).get("file") or "")
        _n = str((item or {}).get("method") or "").strip()
        if not _f or not _n:
            return False
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _full = _f if os.path.isabs(_f) else os.path.join(_root, _f)
        if not os.path.isfile(_full):
            return False
        # ★436刀1：走文件行缓存（同文件不重复整读+splitlines）
        _lines = _m436_src_lines(_full)
        if _lines is None:
            return False
        # ① 方法体（按 def 名定位到下一个同级 def 之前，最多 200 行）
        _start = None
        for _i, _l in enumerate(_lines):
            if _l.lstrip().startswith("def ") and ("def %s(" % _n) in _l:
                _start = _i
                break
        if _start is not None:
            _body = "\n".join(_lines[_start:_start + 200]).lower()
            if any(_m.lower() in _body for _m in _M348_PROTOCOL_MARKERS):
                return True
        # ② 文件头 40 行
        _head = "\n".join(_lines[:40]).lower()
        if any(_m.lower() in _head for _m in _M348_PROTOCOL_MARKERS):
            return True
        # ③ 测试引用（有测试即非死码）
        #    ★417刀2：语料**一次读入缓存**。原实现对每个候选都 os.walk 整个 tests/ 并逐
        #    文件 open —— 实测 954 候选 × 725 个测试文件 ⇒ 51.3 万次 open，光这一项就占
        #    `_detect_dead_code` 115s 里的 88.96s（cProfile：_io.open 41.4s + read 27.7s）。
        #    判据语义不变：仍是「任意一个测试文件里同时出现 `name(` 与 `name`」即豁免。
        for _tsrc in _m348_tests_corpus():
            if ("%s(" % _n) in _tsrc and _n in _tsrc:
                return True
        return False
    except Exception as _e:
        silent_exc(_e, where="self_inspector._m348_protocol_iface_declared", level="debug")
        return False


def _m331_is_framework_hook(method: str) -> bool:
    """★331批刀7：是否框架接口覆写名（空名一律 False —— 不猜）。"""
    _n = str(method or "").strip()
    if not _n:
        return False
    return _n in _m331_framework_hook_names()


def _m330_classify_hard_tier(item: dict, project_root=None) -> tuple:
    """★330批刀1：把「图内三层无入边」的候选拆成 strict / loose / unverified。

    返回 ``(tier, probe_hits)``：
      * ``("framework_hook", [])``  —— ★331批刀7：名字是框架接口覆写 ⇒ **图盲区，不是死码**
      * ``("hard_strict", [])``     —— 图内三层无入边 **且** 图外 probe 四类皆空（M1 双证据）
      * ``("hard_loose", [...])``   —— 图内三层无入边，但图外仍有痕迹 ⇒ 只降级待复核
      * ``("hard_unverified", [])`` —— probe 索引不可用 ⇒ **无法取证**

    为什么 probe 不可用时单列 unverified，而不是并进 loose 或 strict：
      并进 loose ⇒ strict 计数变小，N 反而「更容易达标」；
      并进 strict ⇒ 无证据放行。
      两者都是把「测不出来」伪装成「达标」。只能显式单列，由 O3 判 UNAVAILABLE（不填 0）。

    ★铁律（303 批「字符串在场即赦免」回潮防线）：probe 命中**只用于降级**，
      任何情况下不得据此判活；判定用档位显式值，不在证据字符串里找关键字（铁律153）。
    """
    # ★331批刀7：框架接口覆写**先判**——它是图的盲区（调用挂在基类名下），
    #   不是"没人调用"。放在 probe 之前：probe 扫不到这类调用，靠它只能误判。
    if _m331_is_framework_hook((item or {}).get("method")):
        return "framework_hook", []
    # ★348刀10（74号裁定）：**协议/接口/桥接/通信声明 先于一切判据**。
    #   CompanionBridge.handshake 被判死的根因不是证据不足，是判据本身错位：
    #   协议接口在定义阶段天然无运行时调用方。命中即交人工，**不判死**。
    if _m348_protocol_iface_declared(item):
        return "protocol_iface", []
    _idx = _m325_build_name_index(project_root)
    if not _idx.get("ok"):
        return "hard_unverified", []
    _hits = [e for e in _m325_probe_reachable(item, project_root)
             if e in _O3_PROBE_KINDS]
    return ("hard_loose", _hits) if _hits else ("hard_strict", [])


def evidence_tier_distribution(items=None) -> dict:
    """evidence_tier 三档分布（hard / soft / infer-only，附 unset）。

    ★口径：一律用**证据档位**，不用"解析率 63.53%"那把宽尺子（星轨325 §三）。
    """
    _rows = items
    if _rows is None:
        _rows = list((_DEAD_CODE_REVIEW_STATS or {}).get("items") or [])
    # ★330批刀1：三档 → 四档（hard 拆 strict/loose）。另有两个**非正常档**单列：
    #   `hard_unverified` = probe 不可用（故障态，不代表"没有死码"）；
    #   `hard_legacy`     = 330 之前的粗档 `hard`（旧留样/外部注入），
    #                       **不得并入 strict**，否则新旧读数混报会假装开闸达标。
    _d = {"hard_strict": 0, "hard_loose": 0, "hard_unverified": 0,
          "hard_legacy": 0, "soft": 0, "infer-only": 0, "unset": 0}
    _legacy = 0
    for _r in (_rows or []):
        if not isinstance(_r, dict):
            continue
        _k = str(_r.get("evidence_tier") or "unset")
        if _k == "hard":
            _k = "hard_legacy"
            _legacy += 1
        _d[_k] = int(_d.get(_k, 0)) + 1
    if _legacy:
        _d["legacy_note"] = ("hard_legacy=%d 条来自 330 之前的粗档 hard（未分层），"
                             "只作基线对照，不计入 N" % _legacy)
    _d["total"] = int(len(_rows or []))
    return _d


def format_evidence_tier_dist(items=None) -> list:
    """三档各一行可读输出（开档当天要能一眼看构成，不再只有 JSON）。"""
    _d = evidence_tier_distribution(items)
    _t = max(1, int(_d.get("total") or 0))
    _out = []
    # ★330批刀1：四档齐印（hard_strict 是 N 口径，单列在最前；loose 供审计）
    for _k in ("hard_strict", "hard_loose", "hard_unverified", "soft", "infer-only"):
        _n = int(_d.get(_k, 0))
        _tag = "  <- N 口径" if _k == "hard_strict" else ""
        _out.append("[evidence_tier] %-14s %5d  (%5.1f%%)%s"
                    % (_k, _n, _n * 100.0 / _t, _tag))
    if _d.get("hard_legacy"):
        _out.append("[evidence_tier] %-14s %5d  (330 前粗档 hard，只作基线对照，不计入 N)"
                    % ("hard_legacy", int(_d["hard_legacy"])))
    if _d.get("unset"):
        _out.append("[evidence_tier] %-10s %5d  (档位缺失，需修生产者)"
                    % ("unset", _d["unset"]))
    _out.append("[evidence_tier] total      %5d" % int(_d.get("total") or 0))
    return _out


def sample_verify_hard_candidates(k: int = 20, items=None, seed: int = 325,
                                 project_root=None) -> dict:
    """★O3 抽验：从 hard 档随机抽 k 条，用**图外独立证据**核"是否可能误判"。

    通过线（小林裁决）：误判率 ≤ 10%（默认 20 条 ⇒ ≤2 条）。
    为什么"有图外证据"就算疑似误判：hard 的判死理由是"三层皆无入边"，
    一旦有字符串引用/协议名/测试引用，就说明**图看不见**不等于**没人用**——
    这正是"不可把没测当没病"的边界，只能转人工，不能维持判死。
    """
    import random as _random
    # ★326批刀2：`items=None` 时读**活体 hard 池**（判死主循环收集，326 起才有）。
    #   此前默认读 `_DEAD_CODE_REVIEW_STATS["items"]`（只装待复核明细、且封顶 20 条
    #   ⇒ hard 档结构性抽不到）⇒ 抽验恒 UNAVAILABLE，等于没有尺子。
    _src = "injected"
    _pool_raw = items
    if _pool_raw is None:
        _pool_raw = list(_DEAD_CODE_REVIEW_STATS.get("hard_items") or [])
        _src = "live_hard_pool"
    # ★330批刀1（M2）：抽验靶子从粗档 `hard` 收窄为 **`hard_strict`**。
    #   330 之前的池子（328 代码基线）只有粗档 `hard`，作为**基线对照**接受，
    #   但必须显式标 `tier_source=legacy_hard`，绝不与 strict 读数混报。
    _pool = []
    _legacy_hits = 0
    for _r in (_pool_raw or []):
        if not isinstance(_r, dict):
            continue
        _tv = str(_r.get("evidence_tier") or "")
        if _tv == "hard_strict":
            _pool.append(dict(_r))
        elif _tv == "hard":
            _legacy_hits += 1
            _pool.append(dict(_r))
    _tier_src = ("legacy_hard" if (_legacy_hits and _legacy_hits == len(_pool))
                 else ("mixed" if _legacy_hits else "hard_strict"))
    if not _pool:
        return {"ok": False,
                "reason": "unavailable：当前无 hard_strict 档候选（活体 silent 档/未跑判死）",
                "k": int(k), "pool": 0, "sampled": 0, "misjudged": 0,
                "misjudge_rate": None, "line": _O3_MISJUDGE_LINE,
                "verdict": "UNAVAILABLE", "source": _src, "rows": []}
    _rd = _random.Random(int(seed))
    _take = min(max(1, int(k)), len(_pool))
    _sample = _rd.sample(_pool, _take) if _take < len(_pool) else list(_pool)
    _rows = []
    _bad = 0
    for _it in _sample:
        _ev = _m325_probe_reachable(_it, project_root)
        _susp = bool(_ev)
        if _susp:
            _bad += 1
        _rows.append({"file": str(_it.get("file") or ""),
                      "method": str(_it.get("method") or _it.get("name") or ""),
                      "line": _it.get("line", 0),
                      "evidence_tier": "hard",
                      "probe_hits": _ev,
                      "judgement": ("疑似误判（图外可达证据）" if _susp
                                    else "维持判死（图外亦无证据）")})
    _rate = (_bad / float(len(_rows))) if _rows else None
    _ok = (_rate is not None and _rate <= _O3_MISJUDGE_LINE)
    return {"ok": True, "k": int(k), "pool": len(_pool), "sampled": len(_rows),
            "misjudged": _bad,
            "misjudge_rate": (round(_rate, 4) if _rate is not None else None),
            "line": _O3_MISJUDGE_LINE, "verdict": ("PASS" if _ok else "FAIL"),
            "source": _src, "probe_index": _m325_name_index_ok_snapshot(),
            # ★326批刀2：抽验只代表**池内**；池有上限时必须在结论旁标出来
            "hard_total": int(_DEAD_CODE_REVIEW_STATS.get("hard_total", 0) or 0),
            "pool_capped": bool(_DEAD_CODE_REVIEW_STATS.get("hard_pool_capped")),
            "n_source": _O3_N_SOURCE,
            # ★330批刀1：抽到的是**哪个档**要写在结果里（legacy 池不能冒充 strict 读数）
            "tier_source": _tier_src,
            "rows": _rows}


def hard_candidate_reduction_analysis(items=None, project_root=None) -> dict:
    """hard 档构成归因 + **可选**降量路径（只给数据与增量，降法由星轨裁）。

    输出每类：`n`（条数）、`reduction_path`（可消做法）、`samples`，
    用于回答"548 → N 能不能到、靠哪几类到"。

    ★326批刀2（小林裁决①）**口径钉死**：
      * **N = `evidence_tier == "hard"` 的候选条数**，目标 `_O3_N_TARGET = 100`
        （325 实测 hard=182 ⇒ 需消 82 条）。N **不含**软档/待复核清单/判死总数。
      * `548` 是**判死总数**（含 soft 降级），不是 N —— 两个数不可互换。
      * 本函数只给"每类能消多少"，**降法仍由星轨裁**（B/C/D 见 325 报告）。
    """
    # ★330批刀1（M2）：归因对象与 N 口径同源 —— 只算 `hard_strict`。
    #   粗档 `hard`（330 前的旧池）仍收，但显式标 legacy，避免把未分层读数当 strict。
    _hard = []
    _legacy_n = 0
    for _r in (items or []):
        if not isinstance(_r, dict):
            continue
        _tv = str(_r.get("evidence_tier") or "")
        if _tv == "hard_strict":
            _hard.append(dict(_r))
        elif _tv == "hard":
            _legacy_n += 1
            _hard.append(dict(_r))
    _tier_src = ("legacy_hard" if (_legacy_n and _legacy_n == len(_hard))
                 else ("mixed" if _legacy_n else "hard_strict"))
    if not _hard:
        return {"ok": False, "reason": "unavailable：当前无 hard_strict 档候选",
                "hard_total": 0, "cats": [], "target_max": _O3_CANDIDATE_MAX}
    _cats = {k: {"n": 0, "samples": []} for k in _O3_PROBE_KINDS}
    _cats["no_graph_signal_at_all"] = {"n": 0, "samples": []}
    for _it in _hard:
        _ev = [e for e in _m325_probe_reachable(_it, project_root)
               if e in _O3_PROBE_KINDS]
        _key = _ev[0] if _ev else "no_graph_signal_at_all"
        _cats.setdefault(_key, {"n": 0, "samples": []})
        _cats[_key]["n"] += 1
        if len(_cats[_key]["samples"]) < 3:
            _cats[_key]["samples"].append(
                "%s::%s" % (_it.get("file"), _it.get("method")))
    _paths = {
        "string_ref": "移出 hard：名字以字符串出现 ⇒ 反射/事件注册可能，改记 soft 待复核",
        "protocol_name": "移出 hard：dunder/on_/handle_ 前缀 ⇒ 框架回调，图天然看不见，改记 soft",
        "test_ref": "移出 hard：tests/ 有引用 ⇒ 至少测试可达，不该判死",
        "attr_bound": "移出 hard：被 setattr 动态挂载 ⇒ 图外绑定，改记 soft",
        "no_graph_signal_at_all": "**真 hard（建议保留）**：图内三层无入边且图外无任何证据",
    }
    _out = []
    for _k, _v in sorted(_cats.items(), key=lambda kv: -kv[1]["n"]):
        _out.append({"cat": _k, "n": _v["n"], "samples": _v["samples"],
                     "reduction_path": _paths.get(_k, "")})
    _total = len(_hard)
    _removable = sum(v["n"] for k, v in _cats.items() if k != "no_graph_signal_at_all")
    return {"ok": True, "hard_total": _total, "removable_if_all_moved": _removable,
            "residual_hard": _total - _removable, "target_max": _O3_CANDIDATE_MAX,
            # ★326批刀2：N 口径随结果一起返回（谁读谁复算得到同一个数）
            "n_target": _O3_N_TARGET, "n_source": _O3_N_SOURCE,
            "tier_source": _tier_src,
            "needs_reduction": max(0, _total - _O3_N_TARGET),
            "meets_target": (_total - _removable) <= _O3_CANDIDATE_MAX,
            "cats": _out,
            "note": "只给数据与路径；降哪几类、是否降，由星轨+小林裁决（本模块不代判）"}


# ===== ★339批刀2：`consumer_connected` 四条件（烛微338挂账5） =====
_M339_CC_STAGES = {1: "入池", 2: "派单", 3: "验证", 4: "沉淀或过期"}
_M339_CC_TRACE_REL = "data/reports/patch_dispatch_trace.jsonl"


def _m339_code_version() -> str:
    """图代码版本（`CallGraphAnalyzer.CODE_VERSION`）。

    ★为何需要它：338刀5 已把 `criteria_version/code_version` 写进留样，
    但落盘目录仍只按 `criteria_version` 分层 ⇒ **同一目录里混着不同图版本**
    （归因读数就只能拿"当时那张图"冲当"现在这张图"）。

    ★取不到 ⇒ `unknown`（**不填假版本**：假版本会让跨版本比较看上去合法）。
    """
    try:
        from nucleus.self_awareness import CallGraphAnalyzer as _cga
        _v = str(getattr(_cga, "CODE_VERSION", "") or "")
        return _v or "unknown"
    except Exception as _e:
        silent_exc(_e, where="self_inspector::_m339_code_version", level="debug")
        return "unknown"


def _m339_read_trace(project_root: str | None = None,
                     trace_path: str | None = None,
                     keep_last: int = 500) -> tuple:
    """读派单留痕（只取最后 N 行）。返回 `(rows, state)`，state ∈ ok/missing/bad。

    ★"读不到" 与"读到但是空" 必须分开：前者 ⇒ 条件不可判（None），
    后者 ⇒ 条件不成立（False）。两者在报表上都是"没连上"，但原因完全不同。
    """
    import json as _json
    _p = trace_path or os.path.join((project_root or os.getcwd()).replace("/", os.sep),
                                    _M339_CC_TRACE_REL.replace("/", os.sep))
    if not os.path.isfile(_p):
        return [], "missing"
    _rows: list = []
    try:
        with open(_p, encoding="utf-8") as _f:
            for _ln in _f:
                _ln = _ln.strip()
                if not _ln:
                    continue
                try:
                    _o = _json.loads(_ln)
                except ValueError as _ve:
                    _module_logger.debug(
                        "[339连通] trace 行不可解析（跳过）: %s", type(_ve).__name__)
                    continue
                if isinstance(_o, dict):
                    _rows.append(_o)
    except OSError as _e:
        _module_logger.warning("[339连通] trace 不可读 %s：%s: %s",
                               _p, type(_e).__name__, _e)
        return [], "bad"
    return _rows[-max(1, int(keep_last)):], "ok"


def _m339_consumer_connected(o3_items: list, project_root: str | None = None,
                             proc_gen: str | None = None,
                             trace_path: str | None = None) -> dict:
    """★339批刀2：`consumer_connected` **四条件同立**才算 True。

    背景（烛微338前置§2.3）：OPEN 后"开了闸没下游"不可观测——旧实现只判
    "全时间轴是否存在任何 O3 入池标记"，一个 bool 把四个环节压成一位。

    四条件（**逐条显式字段，禁"理由串里找关键字"**，铁律153）：
      1. `pending_patches.json` 内 ≥1 条 O3 标记（`o3_dead_code is True` 或
         `issue_type ∈ {dead_code, dead_code_candidate}`）
      2. 该条目在**同一 `proc_gen`** 内产生 `dispatched` 记录（trace）
      3. 出现其 `verify` 结果（`runtime_verify_result.verified` 为 True/False，
         **不能是"未测"——`None` 不算）
      4. 沉淀或过期其一有留痕（`applied is True` / `o3_dispatch_verdict=applied`
         / `status == expired_pending`）

    为什么逐条目算而不是全局算：四个条件分属**不同条目**时，
    "流水线通了"这句话是假的——那只是"每个环节各自有一个人走过"。
    取**满足条数最多**的那一条做"最佳样本"，`partial_at` 指向它缺的第一环
    （能定位断在哪里，而不是一刀切 false）。

    返回：`{connected, partial_at, conditions, best_id, proc_gen, trace_state, note}`
      · `connected=None` ⇒ 数据源不可读（**不得填 False**）
      · `connected=False` ⇒ 确实断在 `partial_at`
    """
    _out = {"connected": None, "partial_at": None, "conditions": {},
            "best_id": None, "proc_gen": proc_gen, "trace_state": None,
            "note": ""}
    if not isinstance(o3_items, list):
        _out["note"] = "入参非列表 ⇒ 不可判"
        return _out
    if proc_gen is None:
        try:
            from nucleus.proc_gen import proc_gen_str as _pgs
            proc_gen = _pgs()
            _out["proc_gen"] = proc_gen
        except Exception as _e:
            silent_exc(_e, where="self_inspector::_m339_consumer_connected proc_gen", level="debug")
            proc_gen = "unknown"
            _out["proc_gen"] = "unknown"
    _trace, _state = _m339_read_trace(project_root, trace_path)
    _out["trace_state"] = _state
    # 同 proc_gen 的已派 id 集合（只认本代次；老 trace 无 proc_gen ⇒ 不计入）
    _disp_ids = set()
    for _r in _trace:
        if str(_r.get("proc_gen") or "") != str(proc_gen):
            continue
        for _pid in (_r.get("patch_ids") or []):
            _disp_ids.add(str(_pid or "")[:32])
    # ★契约自守：入参名叫 `o3_items`，但**不依赖调用方先过滤**——
    #   错传一条 llm 条目进来，"入池"这一环就会假成立
    #   （上下文看不出来，因为条目确实存在）。这里再判一次显式标记。
    _o3_only = []
    for _e in (o3_items or []):
        if not isinstance(_e, dict):
            continue
        if (_e.get(_O3_INTAKE_BOOL_FIELD) is True
                or str(_e.get("source") or "") in ("o3_open_gate", "o3")
                or str(_e.get("issue_type") or "") in _O3_INTAKE_ISSUE_TYPES):
            _o3_only.append(_e)
    _per = []
    for _e in _o3_only[:50]:
        _id = str(_e.get("id") or "")
        if not _id:
            continue
        _c1 = True
        _c2 = (None if _state != "ok" else (_id[:32] in _disp_ids))
        _rvr = _e.get("runtime_verify_result")
        _c3 = (isinstance(_rvr, dict)
               and isinstance(_rvr.get("verified"), bool))
        _c4 = bool(_e.get("applied") is True
                   or str(_e.get("o3_dispatch_verdict") or "") == "applied"
                   or str(_e.get("status") or "") == "expired_pending")
        _per.append({"id": _id[:32], "c1": _c1, "c2": _c2, "c3": _c3, "c4": _c4,
                     "score": sum(1 for _x in (_c1, _c2, _c3, _c4) if _x is True)})
    if not _per:
        _out["note"] = "池内无 O3 条目 ⇒ 条件 1 不成立"
        _out["conditions"] = {"c1_intake": False, "c2_dispatched_same_gen": None,
                              "c3_verify": False, "c4_sediment_or_expired": False}
        _out["connected"] = False
        _out["partial_at"] = "段1"
        return _out
    _best = sorted(_per, key=lambda x: (-x["score"], x["id"]))[0]
    _c = {"c1_intake": _best["c1"], "c2_dispatched_same_gen": _best["c2"],
          "c3_verify": _best["c3"], "c4_sediment_or_expired": _best["c4"]}
    _out["conditions"] = _c
    _out["best_id"] = _best["id"]
    _seq = [_best["c1"], _best["c2"], _best["c3"], _best["c4"]]
    if all(_x is True for _x in _seq):
        _out["connected"] = True
        _out["note"] = "四条件同立（最佳样本 id=%s）" % _best["id"]
    else:
        _out["connected"] = False
        _i = next(_k for _k, _x in enumerate(_seq, start=1) if _x is not True)
        _out["partial_at"] = "段%d" % _i
        _out["note"] = ("断在%s（段%d）：条件 %d 不成立"
                        " —— %s" % (_M339_CC_STAGES.get(_i, "?"), _i, _i,
                                          "trace 不可读 ⇒ 不可判"
                                          if _seq[_i - 1] is None else
                                          "该环无记录"))
    return _out


#: ★348刀2②（75号裁定）：**不计入当日入池额度**的终态/回退态。
#   「重置/作废/撤销/回滚/恢复」不是"今天又新进了一条问题"，而是"这条被退回去了"。
#   把它们算进当日入池数，会让**同一条**在"入池—撤销—再入池"之间来回刷额，
#   限额就失去意义（75号：重置/恢复不计入当日入池额度）。
#   ★显式枚举，禁理由字符串找关键字（铁律153）。
_O3_QUOTA_EXEMPT_STATUSES = (
    "wont_fix", "wontfix", "rolled_back", "revoked", "reset",
    "restored", "cancelled", "canceled", "rejected",
)


def _m348_quota_exempt(entry: dict) -> tuple[bool, str]:
    """该条目是否**豁免**当日入池额度。返回 `(豁免?, 依据)`。

    依据串只作报表分档用（`status:xxx` / `flag:revoked` / `history:xxx`），
    **不参与判定**——判定只看显式字段与枚举集合。
    异常一律 `(False, "error")`：取证失败不豁免（宁可多算，不可少算）。
    """
    try:
        _st = str(entry.get("status") or "").strip().lower()
        if _st in _O3_QUOTA_EXEMPT_STATUSES:
            return True, "status:%s" % _st
        if _st.startswith("rejected_"):
            return True, "status:rejected_*"
        for _f in ("revoked", "quota_exempt", "is_reset", "restored"):
            if entry.get(_f) is True:
                return True, "flag:%s" % _f
        _hist = entry.get("status_history") or []
        if isinstance(_hist, list) and _hist:
            _last = _hist[-1]
            _ls = str((_last or {}).get("status") or "").strip().lower() \
                if isinstance(_last, dict) else ""
            if _ls in _O3_QUOTA_EXEMPT_STATUSES:
                return True, "history:%s" % _ls
        return False, ""
    except Exception as _e:
        silent_exc(_e, where="self_inspector._m348_quota_exempt", level="debug")
        return False, "error"


# ★354刀5：限额回退口径的**显式布尔字段**与**撤销状态集合**（铁律153：
#   禁在"理由字符串里找关键字"，一律显式布尔/集合）
_O3_RESTORE_NO_QUOTA_FIELD = "o3_restore_no_quota"
_O3_REVOKED_STATUSES = frozenset({
    "已撤销", "wont_fix", "cancelled", "revoked", "target_drifted_closed",
})


def _m333_intake_rate(project_root: str | None = None,
                      window_sec: float | None = None,
                      now: float | None = None) -> dict:
    """★333批刀1（小林拍板①）：O3 开闸**消费面**约束 —— 每天入池候选 ≤1 条。

    为什么换口径：331刀7 实测 `hard_strict=449`、其中 91.7% 是仓内唯一命名的公开
    方法 ⇒ 原「strict 总量 ≤100」量错了对象（那是"仓里有多少"，不是"每天入多少"）。
    池大不等于每天入池多，用总量当门槛会让 ④ 与 ⑤ 互相拉扯。

    数据源（**显式两轨，可复算**）：
      ① ``data/patches/pending_patches.json`` —— 当前待修池（入池未出池）
      ② ``data/patches/patch_history.json``   —— 已入池历史（按 generated_at 落窗）

    标记口径（铁律153：**显式布尔/集合，禁"理由字符串里找关键字"**）：
      条目 ``o3_dead_code`` 为 True，或 ``issue_type`` ∈ ``_O3_INTAKE_ISSUE_TYPES``。

    三态（**"测不出来"不得长得像"达标"**）：
      · 至少一轨可读   ⇒ ``count``（**0 是合法读数**）
      · 两轨都读不到   ⇒ ``count=None`` / ``rate_ok=None``（不可算，不得显示成 0）

    另给 ``consumer_connected``：全时间轴是否存在任何 O3 入池标记。为 False 时
    ``count=0`` 只能读作「消费面未接通」，**不能**读作「节流生效」。

    边界：只读；不写任何文件；不参与派单/动机决策。
    """
    _root = project_root or os.getcwd()
    _win = float(window_sec if window_sec is not None
                 else _O3_INTAKE_WINDOW_SEC)
    _now = float(now if now is not None else __import__("time").time())
    _lo = _now - _win
    _srcs: list = []
    _readable = 0
    _all: list = []

    def _load(_rel):
        _p = os.path.join(_root, _rel.replace("/", os.sep))
        if not os.path.isfile(_p):
            _srcs.append({"path": _rel, "ok": False, "reason": "missing"})
            return []
        try:
            import json as _json
            with open(_p, encoding="utf-8") as _f:
                _d = _json.load(_f)
        except Exception as _e:
            _srcs.append({"path": _rel, "ok": False,
                          "reason": "unreadable:%s" % type(_e).__name__})
            # ★cw2 铁律150：不可读必须留痕（结构化 `_srcs` 之外再打一条，
            #   否则读盘失败被静默吞掉，"不可算"与"算出来是 0"在报表上长得一样）
            _module_logger.warning(
                "[333刀1][入池速率] 数据源不可读 %s：%s: %s（不填 0，记不可算）",
                _rel, type(_e).__name__, _e)
            return []
        _items = _d if isinstance(_d, list) else (
            _d.get("patches") or _d.get("pending") or _d.get("history") or [])
        if isinstance(_items, dict):
            _items = list(_items.values())
        _items = [x for x in (_items or []) if isinstance(x, dict)]
        _srcs.append({"path": _rel, "ok": True, "n": len(_items)})
        return _items

    def _is_o3(_e) -> bool:
        if _e.get(_O3_INTAKE_BOOL_FIELD) is True:
            return True
        return str(_e.get("issue_type") or "") in _O3_INTAKE_ISSUE_TYPES

    for _rel in ("data/patches/pending_patches.json",
                 "data/patches/patch_history.json"):
        _items = _load(_rel)
        if _srcs[-1].get("ok"):
            _readable += 1
        _all.extend(_items)

    # ★375刀9：**第三轨** —— 作废台账（`data/reports/converge_voided.jsonl`）。
    #   为什么非要补这一轨（实测缺口）：`PatchManager._m280_converge_pending` 对
    #   结构缺陷补丁是 `continue` 掉 —— 不写 status、不进 history、条目**直接从
    #   pending 池消失**。于是作废一条，当日入池计数就少一条 ⇒ 「每天 ≤1 条」可被
    #   「生成 → 作废 → 再生成」无限绕开。撤销那条路 354刀5 已堵（只改 status、
    #   不动入池标记），作废这条路当时没堵（它压根不写 status）。
    #   台账自 344刀2 起 append-only（日志会轮转、台账不会），能用来补算。
    #   只认台账**自带 O3 标记**的条目（375刀9 起写入）：存量 170 条无标记一律不计
    #   —— 宁可漏报不虚增（虚增会让限额变严，把正常入池卡住）。
    #   不复用 `criteria_window.read_converge_voided_ledger`：那个口把 OSError 吞成
    #   []，分不清「没有台账」与「台账读不了」，而这两件事必须分得开（铁律166）。
    _voided_rows: list = []
    _voided_state = "absent"
    try:
        from nucleus.evolution.criteria_window import (
            CONVERGE_VOIDED_LEDGER_REL as _m375_cvrel)
        # ★基准必须与上两轨**同一个** `_root`：`converge_voided_ledger_path()`
        #   钉的是「本模块上溯三层」的项目根，不看 `project_root` 参数 ——
        #   照它读，隔离调用（`project_root=` 临时目录）仍会读到**生产台账**，
        #   三轨基准分叉（铁律158 路径注入）。相对路径取它的常量，不抄字面量。
        _voided_p = os.path.join(_root, _m375_cvrel.replace("/", os.sep))
        if os.path.isfile(_voided_p):
            _voided_state = "ok"
            import json as _json2
            with open(_voided_p, encoding="utf-8", errors="ignore") as _vf:
                for _ln in _vf:
                    _ln = _ln.strip()
                    if not _ln:
                        continue
                    try:
                        _vd = _json2.loads(_ln)
                    except ValueError as _vje:
                        # 坏行不阻断（台账 append-only，进程被杀会留半行），
                        # 但**必须留痕**：不留痕的话「读到 0 条」分不清
                        # 「没有作废」与「整行都没解析出来」（cw2 也把
                        # 纯赋值 + continue 判静默）。
                        silent_exc(_vje, where="self_inspector::_m333 375刀9 台账坏行",
                                   level="debug")
                        _voided_state = "bad_lines"
                        continue
                    if isinstance(_vd, dict):
                        _voided_rows.append(_vd)
    except Exception as _ve:
        # 台账读不了 ⇒ 记 unreadable，**不填 0**（填 0 会被读成「没有作废」）
        silent_exc(_ve, where="self_inspector::_m333 375刀9 作废台账", level="warning")
        _module_logger.warning(
            "[375刀9][入池速率] 作废台账不可读（%s: %s）⇒ 作废条数记「不可算」，"
            "不填 0", type(_ve).__name__, _ve)
        _voided_state = "unreadable"
        _voided_rows = []

    _marker_ever = sum(1 for _e in _all if _is_o3(_e))
    _cnt = 0
    # ★348刀2②（75号）：豁免项单独计数——**不是不算，是不进额度**。
    #   「豁免 3 条」与「一条都没有」必须分得开（铁律166）。
    _exempt = 0
    _exempt_by: dict = {}
    # ★354刀5：两条「限额回退」口径的显式计数（343裁决『实测钉死』补课，烛微 a5 证据）
    # ★375刀9：撤销口径拆成两个读数 —— 原来只有一个 `_revoked`，且它的计数
    #   语句放在「348 豁免」之后 ⇒ 与豁免集合有交集的 3 个值（wont_fix /
    #   cancelled / revoked）走不到那里 ⇒ 恒 0（实现≠生效）。
    _revoked = 0      # 撤销状态的总条数（**真实计数**，不受豁免影响）
    _revoked_back = 0  # 其中「被 348 豁免掉 ⇒ 当日额度**实际回退**」的条数
    _restore = 0      # 显式标记 restore、不占额度的条数
    for _e in _all:
        if not _is_o3(_e):
            continue
        # ★354刀5②：restore 显式计数 —— 与 348 豁免同族：**不是不算，是不进额度**
        #   （铁律166：『豁免/restore 3 条』与『一条都没有』必须分得开）
        if _e.get(_O3_RESTORE_NO_QUOTA_FIELD) is True:
            _restore += 1
            continue
        # ★375刀9：撤销**先计数**，再判 348 豁免。
        #   原来这段在豁免之后 ⇒ 与 `_O3_QUOTA_EXEMPT_STATUSES` 有交集的
        #   `wont_fix/cancelled/revoked` 被豁免 `continue` 掉，撤销分支根本
        #   走不到 ⇒ `revoked_no_rollback` 对这 3 个值恒 0（假读数）。
        _is_revoked = str(_e.get("status") or "") in _O3_REVOKED_STATUSES
        if _is_revoked:
            _revoked += 1
        _qf, _qr = _m348_quota_exempt(_e)
        if _qf:
            _exempt += 1
            _exempt_by[_qr] = _exempt_by.get(_qr, 0) + 1
            if _is_revoked:
                # 撤销了、但 348 豁免让它**不占额度** ⇒ 当日额度实际回退了。
                # 354刀5 注释说「撤销不回退」，两条集合在这里打架；
                # 本刀不改判定（改口径会改变当日入池数 ⇒ 交裁决），只把事实数出来。
                _revoked_back += 1
            continue
        _ts = _e.get("generated_at") or _e.get("created_at") or 0
        try:
            _ts = float(_ts or 0)
        except (TypeError, ValueError) as _te:
            # ★cw2 铁律150：时间戳不可解析要留痕（否则"没时间戳"被当"窗口外"，
            #   两者在读数里都是"不计入"，但原因完全不同）
            _module_logger.debug(
                "[333刀1][入池速率] 时间戳不可解析 %r（%s）⇒ 按 0 处理（视作无时间戳，仍计入）",
                _ts, type(_te).__name__)
            _ts = 0.0
        # pending 池里的条目**在池即算入池**（created_at 缺失也不排除——池子本身就是证据）
        if _ts and _ts < _lo:
            continue
        _cnt += 1

    # ★375刀9：作废条目补算回当日入池数（**不退额度**）。
    #   三条去重，防虚增（虚增会把正常入池卡死）：
    #     ① 只认台账自带 O3 标记的条目（存量无标记 ⇒ 不计）；
    #     ② 同 `patch_id` 多条台账只算 1 条（同一条补丁作废多次仍是「入池过一次」）；
    #     ③ `patch_id` 仍在两轨里 ⇒ 上面已计过，不双计。
    #   落窗用 `generated_at`（入池时间），取不到回落到 `ts`（作废时间）——
    #   用入池时间才与上两轨同口径（否则隔日作废会把昨天的账记到今天）。
    _voided_back = 0
    _voided_o3 = 0
    _voided_dup = 0
    _live_ids = {str(_e.get("id") or "") for _e in _all if str(_e.get("id") or "")}
    _seen_vid: set = set()
    for _vd in _voided_rows:
        _is_o3v = (_vd.get(_O3_INTAKE_BOOL_FIELD) is True
                   or str(_vd.get("issue_type") or "") in _O3_INTAKE_ISSUE_TYPES)
        if not _is_o3v:
            continue
        _voided_o3 += 1
        _vid = str(_vd.get("patch_id") or "")
        if _vid and (_vid in _seen_vid or _vid in _live_ids):
            _voided_dup += 1
            continue
        if _vid:
            _seen_vid.add(_vid)
        _vts = _vd.get("generated_at") or _vd.get("ts") or 0
        try:
            _vts = float(_vts or 0)
        except (TypeError, ValueError) as _vte:
            silent_exc(_vte, where="self_inspector::_m333 375刀9 作废时间戳",
                       level="debug")
            _vts = 0.0
        if _vts and _vts < _lo:
            continue
        _voided_back += 1
    _cnt += _voided_back

    # ★339刀2：四条件可观测化（任一环缺 ⇒ partial_at=段N，不一刀切 false）
    _cc = _m339_consumer_connected([_e for _e in _all if _is_o3(_e)],
                                   project_root=_root)
    if _readable == 0:
        return {"count": None, "limit": _O3_INTAKE_MAX_PER_DAY,
                "window_sec": _win, "rate_ok": None, "source_ok": False,
                "quota_exempt": _exempt, "quota_exempt_by": dict(_exempt_by),
                "sources": _srcs, "marker_hits": None,
                "consumer_connected": None,
                "consumer_partial_at": (_cc or {}).get("partial_at"),
                "consumer_conditions": (_cc or {}).get("conditions"),
                "consumer_note": (_cc or {}).get("note"),
                "consumer_proc_gen": (_cc or {}).get("proc_gen"),
                "reason": "入池数据源两轨皆不可读（不填 0）",
                # ★375刀9：两轨都读不到 ⇒ 作废补算同样不可信 ⇒ 填 None，不填 0
                "voided_no_rollback": None, "voided_candidates": None,
                "voided_ledger": _voided_state,
                "note": "不可算 ≠ 达标：报告里不得把本项显示为 0"}
    _ok = bool(_cnt <= _O3_INTAKE_MAX_PER_DAY)
    if _marker_ever:
        _note = "O3 入池标记命中 %d 条（全时间轴）" % _marker_ever
    else:
        _note = ("O3 入池标记全时间轴命中 0 条 ⇒ **消费面尚未接通**，"
                 "count=0 不代表节流生效（只代表还没有东西入池）")
    # ★354刀5：两条口径各自留痕（可 grep）。「计数为 0」也是事实 —— 不因没触发就不打
    #   （铁律166：『没有撤销』与『撤销口径没生效』在报表上必须分得开）
    _module_logger.info(
        "[354限额] 撤销不回退 n=%d（撤销只改 status，不动入池标记）"
        " restore不占额度 n=%d 当日入池=%d/%d",
        _revoked - _revoked_back, _restore, _cnt, _O3_INTAKE_MAX_PER_DAY)
    # ★375刀9：撤销口径**分档**留痕 —— 撤销了但额度仍回退的那部分必须单独可见，
    #   否则「撤销不回退」会把 348 豁免悄悄退掉的额度盖住（铁律166 不同事实不同措辞）。
    _module_logger.info(
        "[375限额] 撤销分档 总=%d 真正不回退=%d 撤销但被348豁免(额度已回退)=%d",
        _revoked, _revoked - _revoked_back, _revoked_back)
    # ★375刀9：作废口径单独留一行（可 grep）。当日入池数**含**作废补算的条数，
    #   否则「入池 2 条」与「池里只有 1 条」对不上，读数会被当成计数错。
    _module_logger.info(
        "[375限额] 作废不回退 补算=%d（台账 O3 标记 %d / 重复或仍在池 %d / "
        "台账状态 %s）", _voided_back, _voided_o3, _voided_dup, _voided_state)
    return {"count": int(_cnt), "limit": _O3_INTAKE_MAX_PER_DAY,
            "window_sec": _win, "rate_ok": _ok, "source_ok": True,
            "quota_exempt": _exempt, "quota_exempt_by": dict(_exempt_by),
            # ★375刀9：`revoked_no_rollback` 收窄为「撤销且仍计入额度」；
            #   撤销总条数与「撤销但被豁免」各自单列，三者自洽（和不出来的就是错）。
            "revoked_no_rollback": int(_revoked - _revoked_back),
            "revoked_total": int(_revoked),
            "revoked_but_exempt": int(_revoked_back),
            "restore_no_quota": int(_restore),
            # ★375刀9：作废条目补算回当日额度的条数（**作废不回退**）
            "voided_no_rollback": int(_voided_back),
            "voided_candidates": int(_voided_o3),
            "voided_dup_skipped": int(_voided_dup),
            "voided_ledger": _voided_state,
            "sources": _srcs, "marker_hits": int(_marker_ever),
            # ★339刀2：**四条件同立才 True**（旧口径只看入池标记）
            "consumer_connected": bool((_cc or {}).get("connected") is True),
            "consumer_partial_at": (_cc or {}).get("partial_at"),
            "consumer_conditions": (_cc or {}).get("conditions"),
            "consumer_note": (_cc or {}).get("note"),
            "consumer_proc_gen": (_cc or {}).get("proc_gen"),
            "consumer_trace_state": (_cc or {}).get("trace_state"),
            "reason": ("入池 %d 条/%.0fh ≤ 限额 %d"
                       % (_cnt, _win / 3600.0, _O3_INTAKE_MAX_PER_DAY)) if _ok else
                      ("入池 %d 条/%.0fh > 限额 %d"
                       % (_cnt, _win / 3600.0, _O3_INTAKE_MAX_PER_DAY)),
            "note": _note}


def _m335_gate_table(k1: dict | None = None) -> dict:
    """★335批刀2：三道闸**对表**判定（333刀4 三条件式的代码落地 · 334挂账②）。

    333 刀4 只把"三条件式"写进了文档和打印文案，代码里**仍然没有判定逻辑**
    ⇒ 334 复测时"对表是否脱节"只能靠人读日志，于是出现了
    "一边写对表不可判、一边报七步全过⇒OPEN"的自相矛盾。

    三条件（**同时成立**才判 `脱节`）：
      ① `mode == "judge"` —— 判死档真开。`mode=review` 本就不产判死条目，
         此时"闸口 0 条"是**预期结果**，不是脱节；
      ② 同窗 `[317刀3] reviewed > 0` —— 任务面非空；
      ③ 本打印同窗连续 ≥3 窗缺席 —— 需窗历史。

    返回 `verdict ∈ {"脱节", "无脱节", "不可判"}` ＋ 逐条件读数。
    取不到的条件一律 `None` ⇒ `不可判`（**不填 0、不臆造缺席窗数**）。
    """
    _s = dict(_DEAD_CODE_REVIEW_STATS)
    _mode = str(_s.get("mode") or "")
    _reviewed = (k1 or {}).get("reviewed")
    _reviewed_src = "k1_log_row" if _reviewed is not None else "unavailable"
    if _reviewed is None:
        _reviewed = _s.get("reviewed")
        _reviewed_src = "review_stats" if _reviewed is not None else "unavailable"
    _cond1 = (_mode == "judge")
    _cond2 = (None if _reviewed is None else (int(_reviewed) > 0))
    # 条件③：本实现不维护窗历史计数器 ⇒ 拿不到就记 None（不可判），不猜
    _miss = _s.get("intake_absent_windows")
    _cond3 = (None if _miss is None else (int(_miss) >= 3))
    _base = {"cond_1_mode_judge": _cond1,
             "cond_2_reviewed_positive": _cond2,
             "cond_3_absent_3_windows": _cond3,
             "mode": _mode, "reviewed": _reviewed,
             "reviewed_src": _reviewed_src,
             "absent_windows": _miss}
    if not _cond1:
        return dict(_base, verdict="不可判",
                    reason="condition_1 不成立：判死档未开（mode=%s）"
                           % (_mode or "unavailable"))
    if _cond2 is not True:
        return dict(_base, verdict="不可判",
                    reason="condition_2 不成立：任务面读数不可得或为 0（reviewed=%s）"
                           % (_reviewed,))
    if _cond3 is None:
        return dict(_base, verdict="不可判",
                    reason="condition_3 不可得：无窗历史读数（不臆造缺席窗数）")
    if _cond3:
        return dict(_base, verdict="脱节",
                    reason="三条件同成立：mode=judge ＋ reviewed=%s ＋ 连续 %s 窗缺席"
                           % (_reviewed, _miss))
    return dict(_base, verdict="无脱节",
                reason="本窗有入池（连续缺席 %s 窗 < 3）" % (_miss,))


def _m188_k1_pending(k1: dict) -> bool:
    """★493.188T4-4：K1 runs 未攒够（runs<min_runs）⇒ pending（纯时间问题）。

    只有「三列不自洽 / proc_gen 缺失」才是真不可判；pending 不登记 unjudged、不 RED。
    """
    try:
        _r = (k1 or {}).get("runs")
        _m = (k1 or {}).get("min_runs") or 20
        return isinstance(_r, int) and _r < int(_m)
    except Exception as _e188:
        silent_exc(_e188, where="self_inspector._m188_k1_pending", level="debug")
        return False


def o3_open_gate_report(min_graph_mtime: float | None = None, k: int = 20,
                         project_root: str | None = None,
                         hard_total_baseline: int | None = None,
                         drift_line: float = 0.2) -> dict:
    """★326批刀2：O3 开闸报告（**N=100 口径 + A 抽验先跑 + B/C 降量**）。

    口径（小林裁决①，写死不可换）：
      * **N = evidence_tier hard 档候选数**，目标 `_O3_N_TARGET = 100`（当前 182 ⇒ 差 82）；
      * `548` 是判死总数（含 soft 降级），**不是 N**；
      * 不用宽尺子（解析率）代替硬档读数。

    通过线：A 抽验**误判率 ≤ 10%** ⇒ 182 可直接开闸（无需降量）；
    误判率 > 10% ⇒ 给 B/C 降量清单（按各类可消量 + 风险），**降法仍由星轨裁**。

    `min_graph_mtime`：重启时刻（由《重启验证执行单》提供）。判据是
    **图 mtime ≥ 重启时刻** 才算"重启后新图"；没给/没到 ⇒ `official_verdict`
    如实记 `UNAVAILABLE`（**不填 0、不伪造读数**），开闸顺延。

    `hard_total_baseline`：历史 N 基数（如 325 报的 182）。给了就做**漂移检测**：
    实测 hard_total 与基线相差超过 `drift_line`（默认 20%）⇒ 记 blocker
    `N基数漂移`。为什么要这个闸：N 都定不下来，"182→100"这种话就没有意义，
    不许拿一个复算不出来的基数去谈降量。
    """
    import time as _t
    _s = dict(_DEAD_CODE_REVIEW_STATS)
    _items = list(_s.get("hard_items") or [])
    _hard_total = int(_s.get("hard_total", 0) or 0)
    # ★330批刀1（M2）：N 只认 hard_strict。None = 还没算过 / probe 不可用 ⇒ 不可复算，
    #   绝不能退化成一个 0 去和 N(100) 比大小（那会把"测不出来"判成"达标"）。
    _strict = _s.get("hard_strict_total")
    _loose = _s.get("hard_loose_total")
    _unver = int(_s.get("hard_unverified_total", 0) or 0)
    _dist = evidence_tier_distribution()
    _rep = {
        "n_target": _O3_N_TARGET,
        "n_source": _O3_N_SOURCE,
        "hard_total": _hard_total,
        # ★330批刀1：四档读数并列（strict 是 N 口径，loose/unverified 供审计）
        "hard_strict_total": _strict,
        "hard_loose_total": _loose,
        "hard_unverified_total": _unver,
        "hard_probe_ok": _s.get("hard_probe_ok"),
        "hard_tier_sum_ok": _s.get("hard_tier_sum_ok"),
        "n_meets_target": (None if _strict is None
                           else bool(int(_strict) <= _O3_N_TARGET)),
        # ★333批刀1：N 线重裁——总量降为**记录项**。`n_meets_target` 保留仅供趋势对照，
        #   不再参与 official 判定；真正的门槛是下面的入池速率。
        "n_target_kind": _O3_N_TARGET_KIND,
        "n_record": {"target": _O3_N_RECORD_TARGET, "actual": _strict,
                     "role": "record_only",
                     "note": "strict 总量只记录趋势，不作开闸门槛（333刀1 小林拍板①）"},
        "intake_rate": _m333_intake_rate(project_root),
        "hard_pool": len(_items),
        "hard_pool_capped": bool(_s.get("hard_pool_capped")),
        "tier_dist": _dist,
        "tier_lines": format_evidence_tier_dist(),
        "graph": {"file": str(_s.get("graph_file") or ""),
                  "mtime": float(_s.get("graph_mtime") or 0.0),
                  "mtime_str": (_t.strftime("%Y-%m-%d %H:%M:%S",
                                            _t.localtime(float(_s.get("graph_mtime") or 0.0)))
                                if _s.get("graph_mtime") else "unavailable"),
                  "mode": str(_s.get("mode") or ""),
                  "resolve_rate": _s.get("resolve_rate"),
                  # ★333批刀1（自查修 330 遗留真缺陷）：此前 `_rep["graph"]` **从未**
                  #   收到版本字段，而下方 blocker 读 `_rep["graph"].get("version_ok")`
                  #   ⇒ 恒为 None ⇒ ⑥「图版本未对齐」**结构性永久 FAIL**
                  #   （与铁律156 同类：图上看着有字段，门却永远关着）。
                  #   版本字段的真源是 `_m305_load_graph_index` 写进 stats 的
                  #   `graph_version_ok/_reason/_code_version/_criteria_version`。
                  "version_ok": _s.get("graph_version_ok"),
                  "version_reason": str(_s.get("graph_version_reason") or ""),
                  "graph_code_version": _s.get("graph_code_version"),
                  "graph_criteria_version": _s.get("graph_criteria_version")},
        "min_graph_mtime": (float(min_graph_mtime) if min_graph_mtime else None),
        "criteria_version": str(_s.get("criteria_version") or ""),
        "hard_total_baseline": (int(hard_total_baseline)
                                if hard_total_baseline is not None else None),
        "as_of": _t.time(),
    }
    # ★326批刀2：N 基数漂移（复算不出来就别谈"182→100"）
    if hard_total_baseline is not None:
        _base = max(1, int(hard_total_baseline))
        _drift = abs(_hard_total - _base) / float(_base)
        _rep["hard_total_drift"] = round(_drift, 4)
        _rep["hard_total_drift_line"] = float(drift_line)
        _rep["hard_total_drift_exceeded"] = bool(_drift > float(drift_line))
    else:
        _rep["hard_total_drift"] = None
        _rep["hard_total_drift_exceeded"] = False
    # ---- 重启后新图判定（判据只认 mtime，不认"我以为重启了"）----
    _gm = float(_s.get("graph_mtime") or 0.0)
    if not min_graph_mtime:
        _rep["post_restart_graph"] = None
        _rep["post_restart_reason"] = ("未提供重启时刻 ⇒ 无法判定是否重启后新图"
                                       "（由重启验证执行单传 min_graph_mtime）")
    else:
        _rep["post_restart_graph"] = bool(_gm >= float(min_graph_mtime))
        _rep["post_restart_reason"] = ("图 mtime %s ≥ 重启时刻 %s"
                                       % (_rep["graph"]["mtime_str"],
                                          _t.strftime("%Y-%m-%d %H:%M:%S",
                                                      _t.localtime(float(min_graph_mtime))))
                                       ) if _rep["post_restart_graph"] else (
            "图 mtime %s < 重启时刻 ⇒ 仍是旧图" % _rep["graph"]["mtime_str"])
    # ---- A 抽验（先跑，看清质量再谈降量）----
    if _hard_total <= 0:
        _rep["sample"] = {"ok": False, "verdict": "UNAVAILABLE",
                          "reason": "当前无 hard 档候选（活体未判死/未跑判死）",
                          "n_source": _O3_N_SOURCE}
    else:
        # ★337批刀8（裁决① / 前置§3.2）：抽验 **之前**先取 W1 外部心跳。
        #   与 A6 用同一个薄封装（`w1_verdict_brief`），阈值改动只改一处。
        _w1b = {"verdict": "unavailable", "age_sec": None, "basis": "未接"}
        try:
            from nucleus.world_model.external_heartbeat import (
                w1_verdict_brief as _w1v,
            )
            _w1b = _w1v()
        except Exception as _e:
            silent_exc(_e, where="self_inspector::o3_open_gate_report w1_before_sample",
                       level="warning")
        _rep["sample"] = sample_verify_hard_candidates(k=k, project_root=project_root)
        # `stale/unavailable` ⇒ 抽样结论降 `provisional`（**不进 official_verdict**）：
        #   在旧信号上做判据手术，会把"外部说卡"读成"抽验通过"。
        if isinstance(_rep.get("sample"), dict):
            _rep["sample"]["w1"] = {"verdict": _w1b.get("verdict"),
                                    "age_sec": _w1b.get("age_sec"),
                                    # ★373刀3：stale 成因随判定一起落盘
                                    "stale_kind": _w1b.get("stale_kind")}
            if _w1b.get("verdict") != "alive" and \
                    _rep["sample"].get("verdict") not in (None, "UNAVAILABLE"):
                _rep["sample"]["verdict_raw"] = _rep["sample"].get("verdict")
                _rep["sample"]["verdict"] = "provisional"
                # ★373刀3：理由里带 **成因**。只写「W1=stale」的话，读者无法区分
                #   「心脏停跳」与「落盘滞后」——这两者处置方向相反（372 刀12 就是
                #   因为只有 stale 两个字，才把它误判成"窗太短"）。
                _wk = _w1b.get("stale_kind")
                _rep["sample"]["verdict_reason"] = (
                    "W1=%s%s ⇒ 抽样结论降 provisional（不作为开闸依据）"
                    % (_w1b.get("verdict"),
                       (f"({_wk})" if _wk else "")))
    _rep["reduction"] = hard_candidate_reduction_analysis(
        items=_items if _items else None, project_root=project_root)
    # ---- B/C 降量选项（只算可消量与风险，不代选）----
    _cats = {c.get("cat"): int(c.get("n") or 0) for c in (_rep["reduction"].get("cats") or [])}
    _b_n = sum(_cats.get(x, 0) for x in _O3_PROBE_KINDS)
    # ★330批刀1：分层后 strict 天然收缩 —— B 的可消量按 strict 基数算，
    #   `_hard_total` 仍是粗档总数（对表 329 的 558 用它，两者不可互换）。
    _base_n = int(_strict) if _strict is not None else _hard_total
    _c_n = sum(1 for _i in _items
               if str(_i.get("method") or "").startswith("_")
               and not str(_i.get("method") or "").startswith("__"))
    _rep["options"] = {
        "A": {"name": "直接开闸（误判 ≤10% 即用）",
              "candidate_reduction": 0,
              "risk": "抽验误判率超线则不许用",
              "sample_verdict": (_rep["sample"] or {}).get("verdict")},
        "B": {"name": "四类移 soft（string_ref/protocol_name/test_ref/attr_bound）",
              "candidate_reduction": _b_n,
              "residual_hard": max(0, _base_n - _b_n),
              "risk": "移出的若不真死 ⇒ 死码留活，属「漏判」不是「误判」",
              "meets_n": max(0, _hard_total - _b_n) <= _O3_N_TARGET},
        "C": {"name": "辅助函数类（下划线开头私有函数）单独归一类、不判死",
              "candidate_reduction": _c_n,
              # ★326实测：判死扫描在**采集期**就跳过 `_`/`__` 开头的方法名
              #  （`_detect_dead_code` 的 `if _name.startswith(('_', '__')): continue`）
              #  ⇒ C 在本扫描口径下结构性为 0，不是"没消掉"而是"本来就不在池里"。
              "note": "C 结构性为 0：采集期已排除 `_`/`__` 开头方法（325 报告对 C 的估计作废）",
              "residual_hard": max(0, _base_n - _c_n),
              "risk": "私有函数也可能真是死码；单独归类后仍需人工复核",
              "meets_n": max(0, _base_n - _c_n) <= _O3_N_TARGET},
    }
    # ---- 官方结论：只认"重启后新图 + 池不截断"----
    _blockers = []
    # ★337批刀10：**未跑 ≠ 未过** —— 分栏收集（显式取值，不在理由串里找关键字）。
    #   `version_ok is None`      ⇒ 判据面未跑（`_m305_load_graph_index` 早退）
    #   `version_ok is False`     ⇒ 跑过了、版本不符（**真的未过**）
    #   `post_restart_graph is None`  ⇒ 重启时刻未提供（不可判）
    #   `post_restart_graph is False` ⇒ 有旧图（**真的未过**）
    _not_run: list = []
    # ★330批刀1（M2）：N 口径必须**可复算**才谈得上开闸。probe 不可用 ⇒ N 记 None，
    #   此处显式阻断（不填 0、不拿 0 去比 N）。
    if _strict is None:
        _blockers.append("hard_strict 不可复算（图外 probe 不可用："
                         "hard_unverified=%d）" % _unver)
    elif _rep.get("hard_tier_sum_ok") is False:
        _blockers.append("hard 分层计数不自洽（strict+loose+unverified ≠ hard_total）")
    # ★333批刀1（小林拍板①）：`strict > _O3_N_TARGET` **不再是 blocker**——
    #   总量降为记录项（见 `_rep["n_record"]`），开闸看的是下面这条入池速率。
    #   原判断保留在此只作趋势对照的显式记录点，**不追加到 `_blockers`**。
    if _strict is not None and int(_strict) > _O3_N_RECORD_TARGET:
        _module_logger.info(
            "[333刀1][O3记录项] hard_strict=%d > 记录目标 %d（**仅记录，不阻断**）"
            " ⇒ 趋势跟踪；开闸门槛改用入池速率 ≤%d 条/天 proc_gen=%s",
            int(_strict), _O3_N_RECORD_TARGET, _O3_INTAKE_MAX_PER_DAY, _m335_pg())
    # ★330批刀2（P1）：版本不对齐 ⇒ 这张图不能被本判据用来开闸（判定树第 6 步）
    # ★333批刀1：④ 新判据 = **入池速率 ≤1 条/天**（开闸消费面约束）。
    #   三态：rate_ok=False ⇒ 超线；rate_ok=None ⇒ 不可算（**不填 0 冒充达标**）。
    _ir = _rep.get("intake_rate") or {}
    if _ir.get("rate_ok") is not True:
        _blockers.append("入池速率未达标或不可算（%s）"
                         % (_ir.get("reason") or "intake_rate 不可算"))
    # ★337批刀10：三态分栏（原来 `is not True` 把 None（未跑）和 False（未过）糊成一档）
    _vok10 = _rep["graph"].get("version_ok")
    if _vok10 is None:
        _not_run.append("图版本判据未跑（%s）"
                        % (_rep["graph"].get("version_reason") or "图索引未走/无版本字段"))
    elif _vok10 is not True:
        _blockers.append("图版本未对齐（%s）"
                         % (_rep["graph"].get("version_reason") or "版本不符"))
    _prg10 = _rep.get("post_restart_graph")
    if _prg10 is None:
        _not_run.append("重启时刻未提供（min_graph_mtime）⇒ 是否重启后新图不可判")
    elif _prg10 is not True:
        _blockers.append("非重启后新图（图 mtime %s 早于重启时刻）"
                         % (_rep["graph"].get("mtime_str") or "?"))
    if _rep["sample"].get("verdict") == "UNAVAILABLE":
        _blockers.append("抽验不可用")
    # ★337批刀8：W1 非 alive ⇒ 抽验降 provisional ⇒ **不作为开闸依据**
    #   （进 `_not_run` 而非 `_blockers`：这是"外部信号不可用"，不是"判据未过"）
    if (_rep.get("sample") or {}).get("verdict") == "provisional":
        _not_run.append("W1=%s ⇒ 抽验结论 provisional（不进 official_verdict）"
                        % (((_rep.get("sample") or {}).get("w1") or {}).get("verdict")
                           or "unavailable"))
    if _rep.get("hard_pool_capped"):
        _blockers.append("hard 池被上限截断（抽验只代表池内）")
    if _rep.get("hard_total_drift_exceeded"):
        _blockers.append("N基数漂移（实测 %d vs 基线 %s，超 %.0f%%）"
                         % (_hard_total, _rep.get("hard_total_baseline"),
                            float(drift_line) * 100))
    # ★335批刀2（334挂账②）：⑦ =「K1 三证 ＋ 三道闸对表」——此前是**未测的空位**。
    #   334 五条最硬④：d7 一边写"对表不可判"一边报"七步全过 ⇒ OPEN"，
    #   把"不可判"当"没失败"计入了通过。现在 ⑦ 是**显式三态**，绝不二值化：
    #     达成   = K1 达成 且 对表=无脱节
    #     未达成 = K1 未达成 或 对表=脱节
    #     不可判 = K1 pending/不可判/缺代次 或 对表缺条件
    #   ★口径（唯一的不对称，写在此处以免被后人当 bug 改掉）：
    #     ①-⑥ 的"不可判"一律阻断（测不出来 ≠ 没问题，330刀1 起的铁口径）；
    #     ⑦ 的"不可判"**不阻断**，只落 `unjudged_steps`——因为 K1 pending 是
    #     "本代次拍数还没累积够"的**纯时间问题**，不是数据面缺陷；若也阻断，
    #     压测期间永远开不了闸（本批刀1 要接的消费链就永远空转）。
    #     代价是 OPEN 会带着未判项，所以 official_reason **禁止**再写"七步全过"。
    _k1: dict = {}
    try:
        from nucleus.reasoning.SafeEvolutionExecutor import (
            get_k1_verdict as _k1_get,
        )
        _k1 = _k1_get(project_root) or {}
    except Exception as _e:
        silent_exc(_e, where="self_inspector::o3_open_gate_report step7_k1",
                   level="warning")
        _k1 = {"verdict": "不可判",
               "reason": "K1 取数异常：%s" % type(_e).__name__}
    _k1v = str(_k1.get("verdict") or "不可判")
    _k1pg = str(_k1.get("proc_gen") or "")
    # ★刀2 第2条：判据引用**必须带代次**。缺 `proc_gen` 的读数一律不采信——
    #   否则"上一进程 11 拍 ＋ 新进程 20 拍 = 31 拍"这种跨代次假账会混进判据
    #   （333刀3 已把同代次写进常量，这里补"引用侧也必须带代次"）。
    if not _k1pg and _k1v in ("达成", "未达成"):
        _k1v = "不可判"
        _k1_why = "K1 读数缺 proc_gen ⇒ 拒采历史代次读数（原判 %s：%s）" % (
            _k1.get("verdict"), _k1.get("reason") or "")
    else:
        _k1_why = "proc_gen=%s runs=%s productive=%s/%s zero=%s" % (
            _k1pg or "unknown", _k1.get("runs"), _k1.get("productive"),
            _k1.get("min_runs"), _k1.get("zero_output"))
    _gt = _m335_gate_table(_k1)
    _gtv = str(_gt.get("verdict") or "不可判")
    if _k1v == "未达成" or _gtv == "脱节":
        _v7 = "未达成"
    elif _k1v == "达成" and _gtv == "无脱节":
        _v7 = "达成"
    else:
        _v7 = "不可判"
    _why7 = "K1=%s（%s）；对表=%s（%s）" % (
        _k1v, _k1_why, _gtv, _gt.get("reason") or "")
    # ★493.188T4-4：K1 pending（runs<min_runs）是「本代次拍数还没攒够」的纯时间问题，
    #   单独标 pending —— 不登记不可判、不触发 RED；只有真不自洽/缺代次才留"不可判"。
    if _v7 == "不可判" and _m188_k1_pending(_k1):
        _v7 = "pending"
    _rep["k1"] = dict(_k1)
    _rep["k1_proc_gen"] = (_k1pg or None)
    _rep["gate_table"] = _gt
    _rep["step7"] = {"id": "⑦", "name": "K1 三证＋三道闸对表",
                     "verdict": _v7, "reason": _why7,
                     "k1_verdict": _k1v, "gate_table_verdict": _gtv}
    # ★335批刀2 第3条：未判步骤**显式列清单**（消费方/报表直接读，不必再解析文案）
    _rep["steps_total"] = 7
    _rep["unjudged_steps"] = ["⑦ K1三证＋对表"] if _v7 == "不可判" else []
    # ★343刀7③（洞鉴第四类口径漂移）：**"不可判"必须升级成红色告警**，
    #   不许在报表里留个空单元格让人读成"没问题"。阈值 3（同窗 1h，见
    #   `criteria_window.UNJUDGED_KEEP_SEC`）；计数与告警都在
    #   `criteria_window` 里，本处只做**生产侧接线**。
    try:
        from nucleus.evolution import criteria_window as _cw343
        if _v7 == "不可判":
            _cw343.note_unjudged("⑦ K1三证＋对表", _why7)
        _al = _cw343.check_unjudged_alarm()
        _rep["unjudged_alarm"] = _al
        if _al.get("alarm"):
            # ★451刀5：**同一批不可判条目只 ERROR 一次**（内容不变则降 DEBUG）。
            #   病灶（11-04 实测）：5 分钟一轮自检，每轮都对同一批
            #   「⑦ K1三证＋对表」再报一次 ERROR —— 2.5 小时 29 条，全是同一件事。
            #   ★计数与判定**一个字没改**：`_UNJUDGED` 仍逐条登记、越线仍触发审计，
            #     只把**日志**按内容去重（`_rep["unjudged_alarm"]` 里读数照旧完整）。
            _m451_items = ",".join(
                sorted({str(x.get("item")) for x in _al["items"]}))[:200]
            try:
                from nucleus import alert_dedup as _ad451
                _m451_emit, _m451_sup = _ad451.should_warn_content(
                    "self_inspector.unjudged_red", _m451_items,
                    renotify_sec=_ad451.cfg_num(
                        "M451_UNJUDGED_RENOTIFY_SEC", 3600.0))
            except Exception as _m451_d_e:
                silent_exc(_m451_d_e,
                           where="self_inspector::o3_open_gate_report 451去重",
                           level="debug")
                _m451_emit, _m451_sup = True, 0
            _m451_log = (_module_logger.error if _m451_emit
                         else _module_logger.debug)
            _m451_log(
                "[343判据][红色告警] 不可判 %d 条 ≥ 阈值 %d ⇒ 自动触发审计"
                "（items=%s；不可判 ≠ 没问题；此前同内容已压掉 %d 条）",
                _al["count"], _al["threshold"], _m451_items, int(_m451_sup))
    except Exception as _cw_e:
        silent_exc(_cw_e, where="self_inspector::o3_open_gate_report 343不可判告警", level="debug")
        _rep["unjudged_alarm"] = {"verdict": "UNAVAILABLE",
                                  "reason": type(_cw_e).__name__}
    # ★344批刀2：把段B读数**接进报表**（343 只落了判据，没落数据源）
    _rep["criteria_b_segment"] = _m344_b_segment_snapshot()
    _rep["failed_steps"] = list(_blockers)
    if _v7 == "未达成":
        _rep["failed_steps"].append("⑦ K1三证＋对表")
    if _v7 == "未达成":
        _blockers.append("⑦ K1三证＋对表 未达成（%s）" % _why7)
    # ★337批刀10：未跑项**始终单列**（即使同时有未过项，读方也能分清两类）
    _rep["not_run_steps"] = list(_not_run)
    _rep["official_blockers"] = list(_blockers)
    if _blockers:
        _rep["official_verdict"] = "UNAVAILABLE"
        _rep["official_reason"] = "、".join(_blockers) + " ⇒ 开闸顺延（不填 0）"
        if _not_run:
            _rep["official_reason"] += ("；另含**未跑**项（未跑≠未过）：%s"
                                        % "、".join(_not_run))
    elif _not_run:
        # ★337批刀10：判据面未跑 ⇒ **NOT_RUN**（不是 UNAVAILABLE——那是"跑过但没过"）
        _rep["official_verdict"] = "NOT_RUN"
        _rep["official_reason"] = (
            "判据面未跑：%s ⇒ 未跑 ≠ 未过，本轮不出开闸结论（不填 0）"
            % "、".join(_not_run))
    elif _v7 == "不可判":
        # ★判决口径：**不许写"全过"**。未判 ≠ 没失败，必须在 reason 里点出来。
        _rep["official_verdict"] = "OPEN"
        _rep["official_reason"] = (
            "含未判步骤：⑦ K1三证＋对表（%s）⇒ 未判步骤不计通过（6/7 步达成）"
            % _why7)
    else:
        _rep["official_verdict"] = "OPEN"
        _rep["official_reason"] = (
            "七步全过（含⑦达成）＋抽验误判率 %s（线 %.0f%%）" % (
                _rep["sample"].get("misjudge_rate"), _O3_MISJUDGE_LINE * 100))
    # ---- 与 325刀5 的三字段衔接（同一实现，不抄第二份）----
    try:
        from tools.stress.collect_stress_baseline import m325_open_gate_fields as _ogf
        _rep["open_gate_fields"] = _ogf(project_root)
    except Exception as _e:
        silent_exc(_e, where="self_inspector::o3_open_gate_report open_gate_fields",
                   level="warning")
        _rep["open_gate_fields"] = {"evidence_tier_dist": None,
                                    "evidence_tier_src": "unavailable"}
    # ★340刀3：判死行动面（A+C 触发）状态进开闸报告 —— 日报/压测都读这一个出口。
    #   三要素全部取自**本函数已算好的读数**（不重算第二遍）：
    #   mode 取统计档位，sample/misjudge 取本次抽验结果；`tick_id` 用扫描轮次戳
    #   `_DEAD_CODE_REVIEW_STATS["as_of"]` ⇒ 同一轮重复调用**不虚增**连续计数。
    try:
        _rep["judge_action_open"] = _m340_judge_action_open(
            mode=str(_DEAD_CODE_REVIEW_STATS.get("mode") or ""),
            sample=(_rep.get("sample") or {}).get("verdict"),
            misjudge=(_rep.get("sample") or {}).get("misjudge_rate"),
            tick_id=(_DEAD_CODE_REVIEW_STATS.get("as_of") or None))
    except Exception as _e:
        silent_exc(_e, where="self_inspector::o3_open_gate_report 340刀3",
                   level="warning")
        _rep["judge_action_open"] = None
    _module_logger.info(
        "[326刀2][O3开闸] N口径=%s target=%d hard_total=%d pool=%d capped=%s "
        "sample=%s misjudge=%s official=%s reason=%s",
        _O3_N_SOURCE, _O3_N_TARGET, _hard_total, len(_items),
        _rep["hard_pool_capped"], _rep["sample"].get("verdict"),
        _rep["sample"].get("misjudge_rate"), _rep["official_verdict"],
        _rep["official_reason"])
    # ★349刀2（裁决①）：**先写后读** —— 判定结果落盘，读侧（日报/health_ui/问题池）
    #   才能全只读零副作用。改前 official_verdict 只活在返回值里，
    #   独立进程（health_ui）与另一条链（日报）**根本读不到**，"官方结论"事实上
    #   只有调用者看得见。写盘失败**不影响判定**（观测不得反噬判据），但必须留痕。
    try:
        from nucleus.evolution.official_verdict_read import (
            persist_verdict as _m349_persist)
        _rep["official_verdict_persist"] = _m349_persist(_rep, project_root)
        if not _rep["official_verdict_persist"].get("persisted"):
            _module_logger.warning(
                "[349刀2] official_verdict 未落盘（判定不受影响）why=%s",
                _rep["official_verdict_persist"].get("why"))
    except Exception as _e:
        silent_exc(_e, where="self_inspector::o3_open_gate_report 349落盘",
                   level="warning")
        _rep["official_verdict_persist"] = {"persisted": False,
                                            "why": "exception"}
    return _rep


def get_dead_code_review_stats() -> dict:
    """★第308批 刀2：读最近一次 dead_code 扫描的待复核统计（拷贝返回，只读）。"""
    _s = dict(_DEAD_CODE_REVIEW_STATS)
    _s["samples"] = list(_DEAD_CODE_REVIEW_STATS.get("samples") or [])
    _s["items"] = [dict(_i) for _i in (_DEAD_CODE_REVIEW_STATS.get("items") or [])]
    return _s


def _m311_count_methods(path: str) -> int:
    """数一个文件里 def / async def 的数量（结构指纹的语义位）；解析失败 -1。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            _tree = ast.parse(_f.read(), filename="<self_inspector>")
        return sum(1 for _n in ast.walk(_tree)
                   if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    except (OSError, SyntaxError) as e:
        silent_exc(e, where="nucleus.self_inspector::_m311_count_methods", level="debug")
        return -1


def _m311_emit_structure_event(payload: dict) -> bool:
    """★第311批 刀2：把结构差集聚合成**一条** code.structure.changed 脉冲（L3）。

    发射路径复用既有单例：InfoField → PulseCore.emit（工厂）→ InfoField.publish（路由）。
    任一步缺失都只留痕返回 False，绝不抛给扫描主流程（结构感知不该拖垮自检）。
    """
    try:
        from nucleus.const import Event
        from nucleus.field.InfoField import get_info_field
        _fi = get_info_field()
        if _fi is None:
            _module_logger.debug("[311刀2] 无 InfoField 单例 ⇒ 结构事件未发射")
            return False
        _pc = getattr(_fi, "pulse_core", None)
        if _pc is None or not hasattr(_pc, "emit"):
            _module_logger.debug("[311刀2] InfoField 未接 PulseCore ⇒ 结构事件未发射")
            return False
        _pulse = _pc.emit(source_organ="self_inspector",
                          event_type=Event.CODE_STRUCTURE_CHANGED,
                          payload=payload, priority=2, layer="L3",
                          target_organ="自我认知")
        _fi.publish(_pulse)
        return True
    except Exception as e:
        silent_exc(e, where="nucleus.self_inspector::_m311_emit_structure_event", level="debug")
        return False


def update_review_graph_identity(graph_file: str = "", graph_mtime: float = 0.0,
                                 source: str = "structure_rescan") -> dict:
    """★第311批 刀2：图重扫后回写「图身份」，让待复核统计跟着图走（消费端唯一写口）。"""
    _DEAD_CODE_REVIEW_STATS.update({
        "graph_file": str(graph_file or ""),
        "graph_mtime": float(graph_mtime or 0.0),
        "graph_source": str(source or ""),
        "graph_as_of": time.time(),
    })
    return {"graph_file": str(graph_file or ""), "graph_mtime": float(graph_mtime or 0.0)}


#: 受控入料口排斥的生命周期方法名（删了必炸，且牵连半径在图上是「不可判定」）
_INTAKE_LIFECYCLE_NAMES = frozenset({
    "__init__", "__del__", "__post_init__", "start", "stop", "close", "shutdown",
    "run", "setup", "teardown", "on_pulse", "handle_pulse", "init", "main",
})

#: 受控入料口排斥的核心文件（与 M80/cw2 同向：核心文件不接受自动修复）
_INTAKE_CORE_FILES = frozenset({
    "main.py", "config.py", "nucleus/const.py", "nucleus/pulse/PulseCore.py",
    "nucleus/field/InfoField.py", "nucleus/reasoning/PatchManager.py",
    "nucleus/reasoning/SafeEvolutionExecutor.py",
})



def consume_dead_code_verdicts(items: list, limit: int = 1,
                               criteria_version: str = "") -> dict:
    """★319批刀4：判死条目的**唯一消费入口**——三道闸一道都不能省。

    判死档（X=50%）真开后候选约 270—500 条，**判死 ≠ 自动入队 ≠ 自动执行**：
      ① 先进 `[308刀2]` 同源统计（不直接入池）；
      ② 过 SC-2 无回归（319 刀5 接口）；
      ③ 只经 `build_review_intake` 入池（**每批硬上限 1 条**、拒生命周期名/核心文件），
         且仍带 `requires_confirmation=True`。

    ★333批刀4（对表判据三条件式 · 烛微332修正）：本入口"没有新行"**不能**单独读作
    "任务面与判据面脱节"。判脱节须**三条同时成立**：
      ① `mode == "judge"`（判死档真开——`mode=review` 本就不产判死条目）；
      ② 同窗 `[317刀3] reviewed > 0`（任务面非空）；
      ③ 本打印同窗连续 **≥3 窗**缺席。
    缺任一条件只能记 `不可判（condition_k）`，**不得据此否 K2**。
    """
    _items = list(items or [])
    if not _items:
        return {"status": "empty", "intake": []}
    _intake = build_review_intake(limit=limit, items=_items)
    _module_logger.info(
        "[319刀4] 判死条目消费：候选=%d ⇒ 三道闸 ①[308刀2]统计 ②SC-2无回归 "
        "③build_review_intake(硬上限%d)+requires_confirmation=True ⇒ 入池 %d 条"
        " ｜ 对表判据=三条件式（333刀4）：本行缺席**不单独**构成脱节，"
        "须 mode=judge ＋ [317刀3]reviewed>0 ＋ 连续≥3窗 三条同成立",
        len(_items), int(limit), len(_intake or []))
    return {"status": "ok", "candidates": len(_items), "intake": _intake or [],
            "criteria_version": criteria_version or getattr(SelfInspector, "_DEAD_CODE_CRITERIA_VERSION",
                                          "2026-10-19.318.resolve50")}


def self_inspector_latest_graph_stats(project_root: str | None = None) -> tuple[dict, str]:
    """★324批刀6：取**最新落盘图**的 stats（不触发重建，纯读）。返回 (stats, 文件名)。

    取不到一律返回 ({}, "")，由调用方决定 UNAVAILABLE —— 本函数**不返回 None**。
    """
    _root = project_root or os.getcwd()
    _d = os.path.join(_root, "data", "call_graph")
    try:
        _fs = sorted(f for f in os.listdir(_d)
                     if f.startswith("graph_") and f.endswith(".json"))
    except OSError as _e:
        _module_logger.debug("[324刀6] 图目录不可读: %s", _e)
        return {}, ""
    if not _fs:
        return {}, ""
    _p = os.path.join(_d, _fs[-1])
    try:
        with open(_p, encoding="utf-8") as _f:
            _g = json.load(_f)
    except (OSError, ValueError) as _e:
        _module_logger.warning("[324刀6] 最新图不可读（%s）: %s", _fs[-1], _e)
        return {}, _fs[-1]
    _st = (_g or {}).get("stats") if isinstance(_g, dict) else None
    return (dict(_st) if isinstance(_st, dict) else {}), _fs[-1]


def dump_per_item_by_version(items: list, criteria_version: str,
                             project_root: str | None = None,
                             code_version: str | None = None) -> str:
    """★319批刀4：per-item 按版本落盘留样。

    路径：`data/reports/code_review/by_version/<code_version>_<criteria_version>/run_<ts>.json`

    ★339批刀5（烛微338挂账13）：分域键从**只按判据版本** → **判据版本 × 图版本**。
    实测病灶：`data/reports/code_review/by_version/` 下只有 `v-test-319` 测试夹具，
    生产侧**从未产出真版本目录**；即使产出，同一判据版本下
    换了图（升 CODE_VERSION）也会跟旧图的留样混在一个目录里。
    兼容：`code_version` 为 None → 自取 `_m339_code_version()`；取不到
    （≠ unknown）→ 回退旧路径（不制造 `unknown_xxx` 残目录）。
    · 每版本保留**最近 3 份**；全量滚动 7 份（与 312 同规格）
    · 文件内**不得含绝对路径**（只存相对路径，防 PII/环境泄露）
    """
    _root = project_root or os.getcwd()
    _safe = str(criteria_version or "unknown").replace("/", "_").replace("\\", "_")
    # ★339刀5：分域目录 = `<code_version>_<criteria_version>`（两个版本戳同时入路径）
    _cv = str(code_version or _m339_code_version() or "").replace("/", "_").replace("\\", "_")
    _sub = ("%s_%s" % (_cv, _safe)) if _cv and _cv != "unknown" else _safe
    _d = os.path.join(_root, "data", "reports", "code_review", "by_version", _sub)
    os.makedirs(_d, exist_ok=True)
    _p = os.path.join(_d, "run_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    _tmp = _p + ".tmp"
    _clean = []
    # ★330批刀3：相对化留痕（同盘 vs 跨盘回落），让"回落"不是一件看不见的事
    _rel_mode = {"same_drive": 0, "cross_drive_basename": 0}
    # ★322批刀3：单轮判死档实测可达 425 条（321 起分层后还会再涨），500 太贴边 ⇒
    #   提到 1000，并在文件头写 capacity_note 声明上限（超限即**显式可见**，不静默截断）。
    #   注意：**不改**「每版本留 3 份、全量滚动 7 份」的总量策略（312 起护栏）。
    _CAP = 1000
    for _it in (items or [])[:_CAP]:
        if not isinstance(_it, dict):
            continue
        _c = dict(_it)
        for _k in ("file", "path", "abs_path"):
            if _k in _c and isinstance(_c[_k], str):
                _raw_k = _c[_k]
                try:
                    _c[_k] = os.path.relpath(_raw_k, _root).replace("\\", "/")
                    _rel_mode["same_drive"] += 1
                except (ValueError, OSError, TypeError) as _re:
                    # ★330批刀3：跨盘（D: vs C:）**回落为文件名**，绝不写回绝对路径。
                    #   本函数的设计约束是「文件内**不得含绝对路径**」（防 PII/环境泄露，
                    #   319刀4 原意）。旧实现回落成 `str(原路径)`，恰恰把盘符路径写了进去
                    #   —— 名义上"相对化失败兜底"，实际是**泄露面兜底**。
                    _base = os.path.basename(str(_raw_k).replace("\\", "/"))
                    _c[_k] = _base or str(_raw_k)
                    _rel_mode["cross_drive_basename"] += 1
                    _module_logger.debug(
                        "[330刀3] 跨盘相对化回落**文件名**: kind=%s raw=%r -> %r（%s）",
                        _k, _raw_k, _c[_k], _re)
        _clean.append(_c)
    with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
        # ★322批刀3：文件头留容量声明 + 批次日期 + 证据档位分布（人工抽验要有靶子）
        _tiers: dict = {}
        for _c in _clean:
            _tk = str(_c.get("evidence_tier") or "unset")
            _tiers[_tk] = int(_tiers.get(_tk, 0)) + 1
        json.dump({"criteria_version": criteria_version,
                   # ★339刀5：头字段补 code_version（分域键必须与目录同源）
                   "code_version": (_cv if _cv else "unknown"),
                   "domain_dir": _sub,
                   "batch_date": time.strftime("%Y%m%d"),
                   "count": len(_clean),
                   "source_count": len(items or []),
                   "truncated": bool(len(items or []) > _CAP),
                   "capacity_note": {"per_file_cap": _CAP,
                                       "why": "322刀3：单轮 425 条需不顶满；超限显式 truncated",
                                       "roll_policy": "每版本留3份/全量滚动7份（未改）"},
                   "evidence_tier_dist": _tiers,
                   # ★330批刀3：相对化方式留痕（跨盘回落条数 >0 时**可见**，
                   #   而不是靠 debug 日志碰运气）
                   "path_rel_mode": dict(_rel_mode),
                   "path_rel_note": ("same_drive=同盘相对化｜cross_drive_basename="
                                     "跨盘回落为**文件名**（不含盘符，防 PII）"),
                   "items": _clean}, _f, ensure_ascii=False, indent=2)
    os.replace(_tmp, _p)
    try:
        _fs = sorted(f for f in os.listdir(_d) if f.startswith("run_") and f.endswith(".json"))
        for _old in _fs[:-3]:
            try:
                os.remove(os.path.join(_d, _old))
            except OSError as _oe:
                _module_logger.warning("[319刀4] 旧留样清理失败: %s", _oe)
    except OSError as _le:
        _module_logger.warning("[319刀4] 留样目录不可读: %s", _le)
    return _p

def build_review_intake(limit: int = 1, items: list | None = None) -> list[dict]:
    """★第311批 刀1：待复核清单的**受控入料口**（单批硬上限 1 条）。

    308 把待复核清单降级成纯统计后，闭环自动端彻底断料（pending 队列长期 0 条）。
    本函数把料接回来，但**不是放行**：
      * 只取 `review_only=True` 的条目（判死档位的产物一律不走这条路）；
      * 生命周期名（`__init__`/`close`/`start`…）一律转人工 —— 删了必炸，
        而且在图上「牵连半径」是结构性失明的；
      * 核心文件（main/config/const/PulseCore/InfoField/PatchManager/Executor）一律转人工；
      * `limit` 硬上限 1；`limit <= 0` 即关闭（配置 `REVIEW_INTAKE_MAX_PER_BATCH=0`）。

    Returns:
        0~1 条待复核条目（拷贝，带 `intake`/`requires_confirmation` 标记）。
    """
    try:
        _lim = int(limit)
    except (TypeError, ValueError) as _le:
        _module_logger.debug("[311刀1] limit 非整数，按 1 处理: %s: %s",
                             type(_le).__name__, _le)
        _lim = 1
    _lim = min(1, _lim)
    if _lim <= 0:
        return []
    _pool = items
    if _pool is None:
        _pool = _DEAD_CODE_REVIEW_STATS.get("items") or []
    _rejected = {"lifecycle": 0, "core": 0, "shape": 0}
    for _it in _pool:
        if not isinstance(_it, dict) or not _it.get("review_only"):
            _rejected["shape"] += 1
            continue
        _name = str(_it.get("method") or "")
        _file = str(_it.get("file") or "").replace("\\", "/")
        if _name in _INTAKE_LIFECYCLE_NAMES:
            _rejected["lifecycle"] += 1
            continue
        if _file in _INTAKE_CORE_FILES:
            _rejected["core"] += 1
            continue
        _rec = dict(_it)
        _rec.update({
            "source": "self_inspector", "intake": "review_intake",
            "requires_confirmation": True,
            "intake_reason": "coverage_mid_band_review",
            "trigger": "defect",
        })
        _module_logger.info(
            "[311刀1] 受控入料 1 条: %s::%s（拒收: 生命周期=%d 核心文件=%d 形态不符=%d）",
            _file, _name, _rejected["lifecycle"], _rejected["core"], _rejected["shape"])
        return [_rec]
    _module_logger.info(
        "[311刀1] 受控入料 0 条（候选 %d；拒收: 生命周期=%d 核心文件=%d 形态不符=%d）",
        len(_pool), _rejected["lifecycle"], _rejected["core"], _rejected["shape"])
    return []


# ===== ★339批刀3：判据域排除 tests/ ＋入池口来源路径白名单（烛微338挂账6/7） =====
#   背景：活体已出现 `[307刀3] 起点无法定位 ⇒ 转人工: reason=no_node
#   file=tests/test_lazy_snapshot_m9.py`；11:53-11:54 三条"入池 1 条 …
#   ExampleOrgan.py::compute_unused_thing"（测试夹具）。图域外不判已有，但
#   **候选仍在产生** ⇒ 本批补两道过滤（候选产生侧 ＋ 入池口）。
_M339_WL_DEFAULT = ("nucleus/", "tools/", "organs/", "config.py",
                    "main.py", "scripts/")
_M339_DOMAIN_EXCL_DEFAULT = ("tests/", "test_")


def _m339_cfg_prefixes(name: str, default: tuple) -> tuple:
    """读配置前缀集（读不到 ⇒ 回退默认，并留痕）。

    ★为何回退而不是关闭：这两个集合是"宁可少入池"方向的
    过滤器（进池严一点不会造成现网下游断裂）；与门禁类"读不到就关死"
    （铁律156）不同——那里关死是拒放行，这里回退是拒进池，方向一致。
    """
    try:
        import config as _c
        _v = getattr(_c, name, None)
    except Exception as _e:
        silent_exc(_e, where="self_inspector::_m339_cfg_prefixes %s" % name, level="debug")
        return tuple(default)
    if isinstance(_v, (list, tuple)) and _v:
        return tuple(str(_x).replace("\\", "/") for _x in _v)
    return tuple(default)


def _m339_norm_path(file_path) -> str:
    _f = str(file_path or "").replace("\\", "/").strip()
    while _f.startswith("./"):
        _f = _f[2:]
    return _f


def _m339_in_domain(file_path) -> bool:
    """判据域内？（排除 `tests/` 与 `test_` 前缀）。

    三重判定（任一命中均判域外）：
      ① 整路径以 `tests/` 或 `test_` 开头；
      ② **任意中间目录段** 名为 `tests` 或 `test_*`（如 `a/tests/b.py`）；
      ③ 基名以 `test_` 开头（如 `nucleus/test_helper.py`）。
    空路径 ⇒ False（无法定位就不进域，不猜）。
    """
    _f = _m339_norm_path(file_path)
    if not _f:
        return False
    for _p in _m339_cfg_prefixes("M339_DOMAIN_EXCLUDE_PREFIXES",
                                _M339_DOMAIN_EXCL_DEFAULT):
        if _f.startswith(_p):
            return False
    _segs = _f.split("/")
    if any(_s == "tests" or _s.startswith("test_") for _s in _segs[:-1]):
        return False
    if _segs and _segs[-1].startswith("test_"):
        return False
    return True


def _m339_intake_whitelisted(file_path) -> bool:
    """入池口**来源路径白名单**（只放业务目录）。

    铁律153：白名单是**显式前缀集**，不是"在理由串里找关键字"。
    测试夹具（如 `ExampleOrgan.py`）不在登记业务目录下 ⇒ 拦截。
    空路径 / 白名单为空 ⇒ False（fail-closed：白名单本身就是“宁可不入池”）。
    """
    _f = _m339_norm_path(file_path)
    _wl = _m339_cfg_prefixes("M339_INTAKE_PATH_WHITELIST", _M339_WL_DEFAULT)
    if not _f or not _wl:
        return False
    for _p in _wl:
        if _p.endswith("/"):
            if _f.startswith(_p):
                return True
        elif _f == _p or _f.startswith(_p + "/"):
            return True
    return False


def _m340_is_dead_code_entry(entry: object) -> bool:
    """★340刀3：判死类条目的**显式判定**（铁律153：不在理由字符串里找关键字）。"""
    if not isinstance(entry, dict):
        return False
    if entry.get(_O3_INTAKE_BOOL_FIELD) is True:
        return True
    _t = str(entry.get("issue_type") or entry.get("type") or "")
    return _t in _O3_INTAKE_ISSUE_TYPES


def _m340_severity_pass(entry: object, min_severity: str = "medium",
                        action_open: bool | None = None,
                        dead_code: bool | None = None,
                        default_severity: str | None = None) -> tuple:
    """★340刀3：判死行动面的**入队闸**（severity 档）—— 开 action 面的钥匙。

    规则（**只解判死类，不解全局**）：
      * 判死类（`issue_type ∈ _O3_INTAKE_ISSUE_TYPES` / `o3_dead_code=True`）
        **且** 行动面已开（`action_open is True`）⇒ 按**独立档**放行，
        severity=low 也可入 O3 候选；
      * 其余类型 ⇒ 维持 `min_severity`（默认 "medium"），行为逐字不变；
      * 条目未标 severity ⇒ 取 `default_severity`；仍取不到 ⇒ **不拦**
        （"没标 severity" 不等于 "低危"，也不许据此放行判死类）。

    Returns: ``(bool, reason)``，reason ∈ ``independent_dead_code /
    pass_min_severity / below_min_severity / action_closed / unknown_severity /
    no_threshold / not_dict``。
    """
    if not isinstance(entry, dict):
        return False, "not_dict"
    _is_dc = _m340_is_dead_code_entry(entry) if dead_code is None else bool(dead_code)
    if _is_dc and action_open is True:
        # ★独立档：这一条就是"钥匙"—— 判死类不再被 medium 整条过滤
        return True, _M340_DEAD_CODE_SEVERITY_KIND
    _sev = str(entry.get("severity") or default_severity or "")
    _want = _M340_SEVERITY_ORDER.get(str(min_severity or ""), None)
    _have = _M340_SEVERITY_ORDER.get(_sev, None)
    if _want is None:
        return True, "no_threshold"          # 未设门槛 ⇒ 不过滤（保持既有行为）
    if _have is None:
        return True, "unknown_severity"      # 不猜、不拦（见 docstring）
    if _have >= _want:
        return True, "pass_min_severity"
    return False, ("action_closed" if _is_dc else "below_min_severity")


def _m473_format_severity_rejects(detail: list) -> tuple:
    """★473刀16：把 [340判死] severity 档拒收的明细聚合成一行文本。

    现场（2026-11-07 12:25:37 启动后）：1474 行日志里 462 行是同一句
    ``[340判死] severity 档拒收: ... 原因=action_closed（行动面开=False）``
    ⇒ 占 31% 的日志量在重复描述「行动面关着，判死候选全被拒」这一件事，
    真正的告警被淹没。

    ★这不是故障：`action_closed` 是**配置状态**（行动面未开），
      462 个候选共用一个原因，一次说清即可；级别仍保持 INFO 不变，
      拒收集合与 `_rejected["severity"]` 计数一字不动（只改形态）。

    排序按「次数降序、原因升序」—— 刷得最多的先看到；只展示前 4 组、
    每组前 3 个样本，避免一个大池把日志行撑爆。

    Returns: ``(文本, 组数)``。文本形如
        ``action_closed（行动面开=False） x462 ｜样本: a.py::m1, b.py::m2, c.py::m3``
    """
    _agg: dict = {}
    for _item in (detail or []):
        if not isinstance(_item, (tuple, list)) or len(_item) < 3:
            continue
        _why = str(_item[2] or "?")
        _slots = _agg.setdefault(_why, [])
        _f473 = str(_item[0] or "?")
        _n473 = str(_item[1] or "?")
        _slots.append(f"{_f473}::{_n473}")
    if not _agg:
        return "", 0
    _items = sorted(_agg.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    _show = 4
    _parts = []
    for _why, _names in _items[:_show]:
        _sample = ", ".join(_names[:3])
        if len(_names) > 3:
            _sample += " 等"
        _parts.append(f"{_why} x{len(_names)} ｜样本: {_sample}")
    _txt = " ；".join(_parts)
    if len(_items) > _show:
        _txt += f" ；…共{len(_items)}组"
    return _txt, len(_items)


def _m340_judge_action_open(mode: str | None = None, sample: object = None,
                            misjudge: float | None = None,
                            tick_id: object = None) -> dict:
    """★340刀3：判死行动面触发（A 定语义 + C 定触发，**三取与**连环）。

    触发条件 **三项全满足（三取与），缺一即不开**（这是"开放新能力"的门 ⇒ fail-closed）：
      ① `mode == "review"`（A：解析率中间档，只出待复核清单的那一档）；
      ② `sample` 为 `PASS`（抽验通过，`sample_verify_hard_candidates` 的 verdict）；
      ③ `misjudge` 是数值且 ≤ `_O3_MISJUDGE_LINE`（0.10）；None ⇒ 不可判。
    且三条须**连续 ≥ `_M340_JUDGE_ACTION_MIN_TICKS`(3) 个 tick**。

    ★372刀12 D面订正：原文写"三取一"，**措辞与实现相反** —— 实现是
    `_all_ok = _mode_ok and _sample_ok and _mis_ok`（三项**与**），不是任取其一。
    照字面读"三取一"会以为满足任一条就能开闸，与实际的"全满足才开"刚好相反；
    这正是 371 刀3 记下的"措辞误导"来源。**本处只改文案，判据逻辑一字未动。**

    `_RESOLVE_GATE_*` 阈值**一字不动**：本函数只读 `mode`，不改任何分档。

    `tick_id`：同一 tick 重复调用**不重复计数**（幂等，防同拍虚增）；
    不给 ⇒ 每次调用按一次新 tick 计（调用方应传拍号/`as_of` 戳）。

    Returns: ``{"judge_action_open": bool, "verdict": OPEN/CLOSED/UNAVAILABLE,
    "reason": {...}, "state": {...}}``
    """
    _mode_ok = (str(mode) == "review")
    _sample_ok = (str(sample).upper() == "PASS")
    _mis_val = None
    _mis_ok = False
    if isinstance(misjudge, (int, float)) and not isinstance(misjudge, bool):
        _mis_val = float(misjudge)
        _mis_ok = _mis_val <= float(_O3_MISJUDGE_LINE)
    _unjudged = []
    if mode is None:
        _unjudged.append("mode")
    if sample is None:
        _unjudged.append("sample")
    if misjudge is None:
        _unjudged.append("misjudge")
    _all_ok = bool(_mode_ok and _sample_ok and _mis_ok)
    _st = _M340_JUDGE_ACTION_STATE
    _same_tick = bool(tick_id is not None and _st.get("last_tick") == tick_id)
    if _all_ok:
        if not _same_tick:
            _st["streak"] = int(_st.get("streak") or 0) + 1
            _st["last_tick"] = tick_id
    else:
        _st["streak"] = 0
        _st["last_tick"] = tick_id
    _open = int(_st["streak"]) >= int(_M340_JUDGE_ACTION_MIN_TICKS)
    _st["last_open"] = bool(_open)
    _verdict = "OPEN" if _open else ("UNAVAILABLE" if _unjudged else "CLOSED")
    _reason = {"mode": (str(mode) if mode is not None else None),
               "sample": (str(sample) if sample is not None else None),
               "misjudge": _mis_val, "misjudge_line": float(_O3_MISJUDGE_LINE),
               "streak": int(_st["streak"]),
               "need": int(_M340_JUDGE_ACTION_MIN_TICKS),
               "unjudged_steps": list(_unjudged)}
    _module_logger.info(
        "[340判死] judge_action_open=%s(%s) mode=%s sample=%s misjudge=%s 连续=%d/%d%s",
        bool(_open), _verdict, mode, sample, _mis_val,
        int(_st["streak"]), int(_M340_JUDGE_ACTION_MIN_TICKS),
        (" 未判项=" + ",".join(_unjudged)) if _unjudged else "")
    return {"judge_action_open": bool(_open), "verdict": _verdict,
            "reason": _reason, "state": dict(_st)}


def _m335_o3_intake_candidates(items: list | None = None,
                                limit: int = 1) -> dict:
    """★335批刀1：O3 开闸消费面的**候选筛选**（与受控入料同规则集）。

    为什么不直接复用 `build_review_intake`：那条路要求条目带 `review_only=True`，
    而 O3 候选来自 **`hard_strict` 档**（判死档产物，不是待复核档），形态检定
    必然全拒 —— 直接复用会得出"永远 0 条候选"的假结论。

    筛选规则（与 `build_review_intake` 逐条同源，不新造门槛）：
      ① `evidence_tier == "hard_strict"`（**显式标记**，铁律153：不看理由字符串）；
      ② 生命周期名（`__init__`/`close`/`start`…）转人工 —— 删了必炸；
      ③ 核心文件（main/config/const/PulseCore/InfoField/PatchManager/Executor）转人工；
      ④ 同 `file::method` 只出一条。

    本函数**只筛选、不写盘**：写盘是消费方的事，且必须经路径注入（铁律158）。

    Returns:
        ``{"candidates": [...], "rejected": {...}, "pool": n, "pool_strict": n}``
    """
    try:
        _lim = int(limit)
    except (TypeError, ValueError) as _le:
        _module_logger.debug("[335刀1] limit 非整数，按 1 处理：%s: %s",
                             type(_le).__name__, _le)
        _lim = 1
    _lim = max(0, min(int(_O3_INTAKE_MAX_PER_DAY), _lim))
    _pool = list(items if items is not None
                 else (_DEAD_CODE_REVIEW_STATS.get("hard_items") or []))
    # ★339刀3：新增 `domain`（判据域外）与 `whitelist`（来源路径非业务目录）两档
    _rejected = {"tier": 0, "lifecycle": 0, "core": 0, "shape": 0, "dup": 0,
                 "domain": 0, "whitelist": 0,
                 # ★340刀3：severity 入队闸拒收档（判死类行动面未开 ⇒ 记这里）
                 "severity": 0}
    # ★340刀3：行动面开合**只读取**上一次判定结果（由 `o3_open_gate_report`
    #   每 tick 计算一次），本函数不推进连续计数 —— 否则"筛选被调用几次"
    #   会决定"行动面开不开"，那是把拍频当判据（与 335 三态同型错误）。
    _m340_action_open = bool(_M340_JUDGE_ACTION_STATE.get("last_open"))
    # 未注入 items ⇒ 池源就是判死 hard 池（`_DEAD_CODE_REVIEW_STATS["hard_items"]`）
    # ⇒ 条目**按构造**都是判死类（池内条目未落 issue_type 字段，这里显式补判据）。
    _pool_is_dc = (items is None)
    _strict_n = sum(1 for _i in _pool
                    if isinstance(_i, dict)
                    and str(_i.get("evidence_tier") or "") == "hard_strict")
    if _lim <= 0:
        return {"candidates": [], "rejected": _rejected,
                "pool": len(_pool), "pool_strict": _strict_n,
                "reason": "限额为 0 ⇒ 关闭（配置驱动，非本函数决定）"}
    _seen: set = set()
    _out: list = []
    # ★473刀16：severity 拒收明细（循环外聚合，避免 462 条同因日志刷屏）
    _m473_sev_detail: list = []
    # ★473刀17：339域 两条拒收明细（同型聚合，与 severity 各打一条）
    _m473_dom_detail: list = []
    _m473_wl_detail: list = []
    for _it in _pool:
        if not isinstance(_it, dict):
            _rejected["shape"] += 1
            continue
        if str(_it.get("evidence_tier") or "") != "hard_strict":
            _rejected["tier"] += 1
            continue
        _name = str(_it.get("method") or "")
        _file = str(_it.get("file") or "").replace("\\", "/")
        # ★340刀3：severity 入队闸。判死类在**行动面开启**后走独立档
        #   （severity=low 也可入池）；未开 ⇒ 记 `action_closed`（可审计，不静默丢）。
        _m340_ok, _m340_why = _m340_severity_pass(
            _it, min_severity="medium", action_open=_m340_action_open,
            dead_code=_pool_is_dc or None,
            default_severity=(_M340_DEAD_CODE_HARD_SEVERITY if _pool_is_dc else None))
        if not _m340_ok:
            _rejected["severity"] += 1
            # ★473刀16：只登记明细，循环外聚合成一条（原为逐条 INFO）
            _m473_sev_detail.append((_file, _name, _m340_why))
            continue
        # ★339刀3：判据域显式排除 `tests/` / `test_`（图域外不判已有，
        #   但候选仍会产生 ⇒ 在这里补一道过滤）。
        if not _m339_in_domain(_file):
            _rejected["domain"] += 1
            # ★473刀17：只登记明细，循环外聚合成一条（原为逐条 INFO）
            _m473_dom_detail.append((_file, _name, "判据域外（tests/ 或 test_ 前缀）"))
            continue
        if not _m339_intake_whitelisted(_file):
            _rejected["whitelist"] += 1
            # ★473刀17：只登记明细，循环外聚合成一条（原为逐条 INFO）
            _m473_wl_detail.append(
                (_file, _name, "白名单外（仅放 nucleus/ tools/ organs/ config.py main.py scripts/）"))
            continue
        if _name in _INTAKE_LIFECYCLE_NAMES:
            _rejected["lifecycle"] += 1
            continue
        if _file in _INTAKE_CORE_FILES:
            _rejected["core"] += 1
            continue
        _key = "%s::%s" % (_file, _name)
        if _key in _seen:
            _rejected["dup"] += 1
            continue
        _seen.add(_key)
        _out.append({"file": _file, "method": _name,
                     "line": _it.get("line"),
                     "evidence_tier": "hard_strict",
                     "rule": _M335_O3_RULE})
    # ★335批刀1 自查修正：**遍历完整池再截断**。首版在这里 `break`，
    #   而 `_lim` 恒为 1（`_O3_INTAKE_MAX_PER_DAY`），于是第一条命中即跳出，
    #   后面的条目根本没被分类 ⇒ `rejected` 恒为 0，拒收原因不可审计
    #   （且"__init__ 被拒"这类断言在只取 1 条时必然成立＝空转判据）。
    # ★473刀16：severity 拒收**聚合**成一条（同因 462 条 → 1 行；级别仍 INFO）
    if _m473_sev_detail:
        try:
            _m473_sev_txt, _m473_sev_n = _m473_format_severity_rejects(_m473_sev_detail)
            _module_logger.info(
                "[340判死] severity 档拒收 %d 条（%d 组）：%s",
                len(_m473_sev_detail), _m473_sev_n, _m473_sev_txt)
        except Exception as _e473s:
            silent_exc(_e473s, where="self_inspector::_m473_severity_reject_log",
                       level="warning")
    # ★473刀17：339域 两条拒收也**聚合**（同因 N 条 → 1 行；级别仍 INFO）
    for _m473_tag, _m473_bag in (
            ("[339域] 判据域外 ⇒ 不入池", _m473_dom_detail),
            ("[339域] 白名单外 ⇒ 不入池", _m473_wl_detail)):
        if not _m473_bag:
            continue
        try:
            _m473_d_txt, _m473_d_n = _m473_format_severity_rejects(_m473_bag)
            _module_logger.info(
                "%s %d 条（%d 组）：%s",
                _m473_tag, len(_m473_bag), _m473_d_n, _m473_d_txt)
        except Exception as _e473d:
            silent_exc(_e473d, where="self_inspector::_m473_domain_reject_log",
                       level="warning")
    _out = _out[:_lim]
    return {"candidates": _out, "rejected": _rejected,
            "pool": len(_pool), "pool_strict": _strict_n,
            "reason": ("筛选出 %d 条（strict 池 %d）" % (len(_out), _strict_n))
                      if _out else
                      ("strict 池 %d 条全被生命周期/核心文件/形态/域规则拒收"
                       "（拒收: 档位=%d 生命周期=%d 核心=%d 形态=%d 重复=%d"
                       " 域外=%d 白名单外=%d severity=%d）"
                       % (_strict_n, _rejected["tier"], _rejected["lifecycle"],
                          _rejected["core"], _rejected["shape"], _rejected["dup"],
                          _rejected["domain"], _rejected["whitelist"],
                          _rejected["severity"]))}


def get_self_inspector() -> SelfInspector:
    """获取SelfInspector单例"""
    global _self_inspector
    if _self_inspector is None:
        with _self_inspector_lock:
            if _self_inspector is None:
                _self_inspector = SelfInspector()
    return _self_inspector


def shutdown_self_inspector() -> None:
    """★P0批次3：复位 SelfInspector 单例，满足器官零状态（规则4）。

    原停机流程未清理该全局单例，重启时会复用带残留分析缓存的旧实例。
    此处显式置空，使下次获取重建全新零状态实例。
    """
    global _self_inspector
    _inst = _self_inspector
    _self_inspector = None
    if _inst is not None:
        # ★416刀1：先停延迟扫描线程（daemon 也会随进程退，但显式停能让
        #   「还在扫」与「已停」在日志里分得开，且避免 shutdown 期间继续读盘）
        try:
            _m416_stopped = _inst.stop_deferred_scan(timeout=5.0)
            if not _m416_stopped:
                _module_logger.warning(
                    "[416刀1] 延迟扫描线程 5s 内未退出（daemon，随进程回收）")
        except Exception as _m416_se:
            silent_exc(_m416_se, where="self_inspector.shutdown_self_inspector 416刀1",
                       level="debug")
        _sd = getattr(_inst, "shutdown", None) or getattr(_inst, "stop", None)
        if _sd is not None:
            try:
                _sd()
            except Exception as _se:
                silent_exc(_se, "self_inspector.py:3966", level="debug")
# ========== 自测 ==========
if __name__ == "__main__":

    inspector = SelfInspector()


    desc = inspector.get_self_description("restricted")



# _m69_t3b_inspector
