# -*- coding: utf-8 -*-
"""★第277批：晨读 reader —— 让"有人读"这件事被记账。

背景（烛微276批前置分析）：跨夜日报 report_*.txt 已有 35 份但全仓读取者=0，
infofield_dead_events.json（262刀1产物）同样无人读。本模块补齐两类"消费方"：

* 刀1：把 report_bus 分型消费率追加进跨夜日报小节并打 INFO 日志；
* 刀3：读最新一份 report_*.txt，只解析【总结】＋【综合评分】两行成结构化 dict；
* 刀4：并读 data/monitor/infofield_dead_events.json，注入 dead_events / ghost_listeners；
* 刀5：每周一 03:00 清理 data/monitor/、data/reports/ 下超过 7 天的 .tmp。

零新依赖、零语义变更：纯只读观测 + 打日志，不改变任何现有分析/发布行为。
本批为运行期热改，明晨重启生效（挂在 DailyScheduler.run_once）。
"""

import io
import json
import os
import re
import time
from datetime import datetime
from typing import Any, Callable

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("DailyReader")

#: 日报解析限长（字符，约 2000，防超大文件拖慢晨读）
_REPORT_MAX_CHARS = 2000
#: 过期线（秒）：generated_at 距今超过即标 stale、不采
_STALE_SECONDS = 24 * 3600
#: .tmp 清理保留期（秒）：只删超过 7 天的，防误删正在写的
_TMP_RETENTION_SECONDS = 7 * 86400
#: 分型消费率报告类型（与 report_envelope 类型常量一致）
_CONSUMPTION_TYPES = ("health", "pollution", "evolution", "self_cognition", "runtime")


def _default_output_dir(project_root: str) -> str:
    return os.path.join(project_root, "data", "self_awareness")


def _fmt_rate(byc: dict, t: str) -> str:
    _r = (byc.get(t) or {}).get("rate")
    if isinstance(_r, (int, float)):
        return f"{_r * 100:.1f}%"
    return "N/A"


# ------------------------------------------------------------------------- 刀1

def append_consumption_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """刀1：调 report_bus.get_stats()，把分型消费率追加到跨夜日报文件并打 INFO 日志。

    返回分型消费率 dict（{type: {total, consumed, rate}}）；report_bus 读取失败时返回 {}。
    """
    _log = logger or _module_logger
    try:
        from nucleus.reporting import get_report_bus
        _stats = get_report_bus().get_stats()
    except Exception as e:
        silent_exc(e, "daily_reader.append_consumption_section:get_stats", level="warning")
        return {}
    _byc = _stats.get("by_type_consumption") or {}
    _legacy = _stats.get("legacy_without_consumed", 0)
    try:
        _lines = ["", "【分型消费率】"]
        for _t in _CONSUMPTION_TYPES:
            _c = _byc.get(_t) or {}
            _lines.append(
                f"  · {_t}: {_fmt_rate(_byc, _t)}"
                f"（消费 {_c.get('consumed', 0)}/{_c.get('total', 0)}）")
        _lines.append("")
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_consumption_section:写日报小节", level="warning")
    _log.info("[消费率] health=%s self_cognition=%s runtime=%s legacy=%s",
              _fmt_rate(_byc, "health"), _fmt_rate(_byc, "self_cognition"),
              _fmt_rate(_byc, "runtime"), _legacy)
    return _byc


# ----------------------------------------------------------------- 刀3 / 刀4

def _read_latest_report(output_dir: str, now_fn: Callable[[], datetime],
                        logger: Any) -> dict[str, Any] | None:
    """刀3：取 output_dir 下最新一份 report_*.txt，只解析【总结】＋【综合评分】两行。"""
    _now = now_fn()
    try:
        if not os.path.isdir(output_dir):
            return None
        _cands = []
        for _fn in os.listdir(output_dir):
            if _fn.startswith("report_") and _fn.endswith(".txt"):
                _p = os.path.join(output_dir, _fn)
                try:
                    _cands.append((os.path.getmtime(_p), _p))
                except OSError as e:
                    silent_exc(e, "daily_reader._read_latest_report:mtime", level="debug")
        if not _cands:
            return None
        _cands.sort(key=lambda _x: _x[0], reverse=True)
        _path = _cands[0][1]
        with io.open(_path, encoding="utf-8") as _f:
            _text = _f.read(_REPORT_MAX_CHARS)
    except Exception as e:
        silent_exc(e, "daily_reader._read_latest_report:读取", level="warning")
        return None
    _score = None
    _dims = None
    _generated_at = None
    for _line in _text.splitlines():
        _s = _line.strip()
        if _s.startswith("【总结】"):
            _dims = _s[len("【总结】"):].strip()
        elif _s.startswith("【综合评分】"):
            _score = _s[len("【综合评分】"):].strip()
        elif _s.startswith("生成时间:"):
            try:
                _generated_at = datetime.fromisoformat(_s[len("生成时间:"):].strip())
            except ValueError as e:
                silent_exc(e, "daily_reader._read_latest_report:生成时间解析", level="debug")
                _generated_at = None
    if _score is None and _dims is None:
        logger.warning("[晨读] 日报解析失败（【总结】与【综合评分】均缺失），不注入: %s", _path)
        return None
    _stale = bool(_generated_at is not None
                  and (_now - _generated_at).total_seconds() > _STALE_SECONDS)
    return {
        "score": _score,
        "dims": _dims,
        "generated_at": _generated_at.isoformat() if _generated_at else None,
        "path": _path,
        "stale": _stale,
    }


def _read_dead_events(project_root: str, logger: Any) -> dict[str, Any] | None:
    """刀4：读 data/monitor/infofield_dead_events.json，注入死事件审计数据。"""
    _p = os.path.join(project_root, "data", "monitor", "infofield_dead_events.json")
    try:
        if not os.path.isfile(_p):
            return None
        with io.open(_p, encoding="utf-8") as _f:
            _j = json.load(_f)
        _dead = _j.get("dead_events") or []
        _ghost = _j.get("ghost_listeners") or []
        _total = _j.get("total_conditions")
        logger.info("[晨读·死数据审计] dead_events=%d ghost_listeners=%d total_conditions=%s",
                    len(_dead), len(_ghost), _total)
        return {
            "dead_events": len(_dead),
            "ghost_listeners": len(_ghost),
            "total_conditions": _total,
        }
    except Exception as e:
        silent_exc(e, "daily_reader._read_dead_events", level="warning")
        return None


def read_daily_context(output_dir: str | None = None,
                       project_root: str | None = None,
                       now_fn: Callable[[], datetime] | None = None,
                       logger: Any = None) -> dict[str, Any]:
    """刀3+刀4：晨读 —— 读最新跨夜日报 + dead_events，注入当日上下文。

    返回 {"report": {...}|None, "report_stale": bool, "dead_events": {...}|None}。
    stale>24h 的报告不采（report=None）但保留 stale 标记；解析失败即 WARN 不注入。
    """
    _log = logger or _module_logger
    _root = project_root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    _now_fn = now_fn or datetime.now
    _out = output_dir or _default_output_dir(_root)
    _report = _read_latest_report(_out, _now_fn, _log)
    _dead = _read_dead_events(_root, _log)
    _stale = bool(_report is not None and _report.get("stale"))
    if _stale:
        _log.warning("[晨读] 日报已过期（>24h），不采: %s", _report.get("path"))
    return {
        "report": None if _stale else _report,
        "report_stale": _stale,
        "dead_events": _dead,
    }


# ---------------------------------------------------------------------- 刀5

def cleanup_stale_tmp(project_root: str,
                      now_fn: Callable[[], datetime] | None = None,
                      logger: Any = None) -> dict[str, Any] | None:
    """刀5：每周一 03:00 清理 data/monitor/、data/reports/ 下超过 7 天的 .tmp。

    非周一返回 None（不清理）；返回 {"deleted": N}（无 .tmp 也返回 deleted=0）。
    """
    _log = logger or _module_logger
    _now_fn = now_fn or datetime.now
    if _now_fn().weekday() != 0:  # 周一 = 0
        return None
    _deleted = 0
    _threshold = time.time() - _TMP_RETENTION_SECONDS
    _targets = (
        os.path.join(project_root, "data", "monitor"),
        os.path.join(project_root, "data", "reports"),
    )
    for _d in _targets:
        try:
            if not os.path.isdir(_d):
                continue
            for _fn in os.listdir(_d):
                if not _fn.endswith(".tmp"):
                    continue
                _p = os.path.join(_d, _fn)
                try:
                    if os.path.getmtime(_p) < _threshold:
                        os.remove(_p)
                        _deleted += 1
                except OSError as e:
                    silent_exc(e, "daily_reader.cleanup_stale_tmp:删除", level="debug")
        except Exception as e:
            silent_exc(e, "daily_reader.cleanup_stale_tmp:目录", level="debug")
    _log.info("[清理·临时文件] 删除%d个.tmp文件", _deleted)
    return {"deleted": _deleted}


# ----------------------------------------------------------------- 278批刀1

def _parse_score(s):
    """从【综合评分】文本（如 "86.65 / 100"）提取浮点分数。"""
    if not s:
        return None
    _m = re.search(r"(\d+(?:\.\d+)?)", s)
    return float(_m.group(1)) if _m else None


def _list_reports(output_dir):
    """按 mtime 降序返回 output_dir 下所有 report_*.txt 路径。"""
    _out = []
    try:
        if not os.path.isdir(output_dir):
            return []
        for _fn in os.listdir(output_dir):
            if _fn.startswith("report_") and _fn.endswith(".txt"):
                _p = os.path.join(output_dir, _fn)
                try:
                    _out.append((os.path.getmtime(_p), _p))
                except OSError as e:
                    silent_exc(e, "daily_reader._list_reports:mtime", level="debug")
    except Exception as e:
        silent_exc(e, "daily_reader._list_reports", level="debug")
        return []
    _out.sort(key=lambda _x: _x[0], reverse=True)
    return [_p for _, _p in _out]


def _read_report_score(path):
    """读单份日报的【综合评分】分数；失败返回 None。"""
    try:
        with io.open(path, encoding="utf-8") as _f:
            _text = _f.read(_REPORT_MAX_CHARS)
    except Exception as e:
        silent_exc(e, "daily_reader._read_report_score:读取", level="debug")
        return None
    for _line in _text.splitlines():
        _s = _line.strip()
        if _s.startswith("【综合评分】"):
            return _parse_score(_s[len("【综合评分】"):].strip())
    return None


def get_trend_signal(output_dir=None, project_root=None, now_fn=None, logger=None):
    """278批刀1：读最新两份跨夜日报【综合评分】score 变化，映射 trend_factor ∈ [0.85, 1.15]。

    选A（更保守）：score 降⇒trend_factor<1；score 升⇒trend_factor>1。
    stale（最新日报 generated_at 距今>24h）⇒ trend_factor=1（不修正）。
    返回 {"trend_factor", "score_delta", "stale", "report_id", "as_of"}。
    """
    _log = logger or _module_logger
    _root = project_root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    _now_fn = now_fn or datetime.now
    _out = output_dir or _default_output_dir(_root)
    _fallback = {"trend_factor": 1.0, "score_delta": None, "stale": False,
                 "report_id": None, "as_of": None}
    _latest = _read_latest_report(_out, _now_fn, _log)
    if _latest is None:
        return _fallback
    if _latest.get("stale"):
        return {**_fallback, "stale": True, "report_id": _latest.get("path"),
                "as_of": _latest.get("generated_at")}
    _latest_score = _parse_score(_latest.get("score"))
    if _latest_score is None:
        return _fallback
    _prev_score = None
    _reports = _list_reports(_out)
    if len(_reports) >= 2:
        _prev_score = _read_report_score(_reports[1])
    _delta = (_latest_score - _prev_score) if _prev_score is not None else 0.0
    _factor = max(0.85, min(1.15, 1.0 + _delta / 100.0))
    return {"trend_factor": round(_factor, 4), "score_delta": round(_delta, 2),
            "stale": False, "report_id": _latest.get("path"),
            "as_of": _latest.get("generated_at")}


# ----------------------------------------------------------------- 282批刀3

def read_phase18_signals(logger: Any = None) -> dict[str, Any]:
    """刀3：读 get_phase18_signals().snapshot() 四类结果（reasoning/strategy/knowledge/evolution）。

    不翻 ENABLE_PHASE18_SIGNALS 采集闸；即使采集器未开（snapshot 返回空结构）也安全返回。
    """
    _log = logger or _module_logger
    try:
        from nucleus.telemetry.phase18_signals import get_phase18_signals
        _snap = get_phase18_signals().snapshot()
    except Exception as e:
        silent_exc(e, "daily_reader.read_phase18_signals", level="warning")
        return {}
    return {
        "reasoning_mode": _snap.get("reasoning_mode") or {},
        "strategy_selection": _snap.get("strategy_selection") or [],
        "knowledge_quality": _snap.get("knowledge_quality") or [],
        "evolution": _snap.get("evolution") or [],
    }


def append_phase18_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """刀3：把【PHASE18信号】节（reasoning/strategy/knowledge 三类）追加到日报 + 打 INFO 日志。

    返回四类信号 dict；日报节只聚焦三类（与任务书 INFO 行口径一致）。
    """
    _log = logger or _module_logger
    _sig = read_phase18_signals(_log)
    _rm = _sig.get("reasoning_mode") or {}
    _st = _sig.get("strategy_selection") or []
    _kq = _sig.get("knowledge_quality") or []
    _log.info("[PHASE18信号] reasoning_mode=%s strategy=%d knowledge=%d",
              (",".join(sorted(_rm.keys())) or "-"), len(_st), len(_kq))
    try:
        _lines = ["", "【PHASE18信号】"]
        _lines.append("  · reasoning_mode: %s" % (",".join(sorted(_rm.keys())) or "（无）"))
        _lines.append("  · strategy_selection: %d 条" % len(_st))
        _lines.append("  · knowledge_quality: %d 条" % len(_kq))
        _lines.append("")
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_phase18_section:写日报小节", level="warning")
    return _sig


def append_mastery_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """第294批刀1：装掌握率分母，日报出「掌握率=understood/total」。

    背景（烛微291批）：已理解 6677 个方法，但仓内缺稳定 total_methods 出口，
    「掌握率 = 6677/?」无法计算。本函数补齐分母并落到日报：

      * 分母 total 优先取器官自报（``get_stats().total_methods``），取不到再退回
        全仓 AST 静态扫描（``get_organ_code_structure()`` 各器官 ``method_count`` 求和）；
      * 分子 understood 只有**真实来源**才写数，取不到即为 None。

    ★第314批 刀1（P0）修正（烛微314批前置分析）：真正的断点是
    **``code_learner.stats`` 没有生产者** —— 全库 2 个读取方、0 个发射方，
    且 ``InfoField.get_current()`` 实为 5s TTL 的脉冲历史查询、返回脉冲记录
    而非 stats 本体 ⇒ 原实现 ``understood`` 恒取不到，``source=unavailable``
    与"读数真的是 0"长得一模一样。现改走唯一取数口
    ``nucleus/code_learning_stats.py::get_code_learning_stats()``：
    ``get_current``（保留兼容）→ 直调 ``PulseCodeLearner.get_stats()`` →
    两路都没有则**标结构缺口**（不打印 0% 冒充读数）。

    纯只读观测 + 追加日报一节 + 打 INFO，零语义变更。
    """
    _log = logger or _module_logger
    # 分母兜底：全仓方法总数（AST 静态扫描各器官 method_count 求和，口径稳定）
    _structure_total = 0
    try:
        from nucleus.self_inspector import get_self_inspector
        _cs = get_self_inspector().get_organ_code_structure() or {}
        _structure_total = sum(int(_v.get("method_count", 0))
                               for _v in _cs.values() if isinstance(_v, dict))
    except Exception as e:
        silent_exc(e, "daily_reader.append_mastery_section:total", level="warning")
    # ★第314批 刀1：分子+分母改走**唯一取数口**
    #   get_current（兼容）→ 直调 PulseCodeLearner.get_stats() → 结构缺口。
    #   原实现只走 `InfoField.get_current("code_learner.stats")`，而该 key 全库
    #   **0 个发射方**，且 get_current 返回的是脉冲记录（不是 stats 本体）
    #   ⇒ `understood` 恒取不到、`source=unavailable`，与"读数真是 0"无法区分。
    #   语义见 `nucleus/field/InfoField.py::get_current` 的 docstring。
    _st: dict[str, Any] = {}
    try:
        from nucleus.code_learning_stats import get_code_learning_stats
        _st = get_code_learning_stats(fallback_total=_structure_total) or {}
    except Exception as e:
        silent_exc(e, "daily_reader.append_mastery_section:stats", level="warning")
    _understood = _st.get("understood")
    total = _st.get("total_methods") or _structure_total
    _src = str(_st.get("source") or "unavailable")
    _gap = _st.get("gap")
    _pct = _st.get("mastery_pct")
    # ★第300批刀2 的注解仍成立：PulseCodeLearner.get_stats 的 understood =
    #   max(快照恢复值, 知识库实时计数)，**只返回 max 后的值** ⇒ 分项不可辨；
    #   这里如实写 source（哪条路取到的），不硬拆、不编造。
    _numerator_source = _src if _understood is not None else "unavailable"
    _total_source = ("code_structure.method_count" if _structure_total > 0
                     else ("code_learner.get_stats" if total else "unavailable"))
    try:
        _lines = ["", "【掌握率】"]
        if _understood is None:
            # ★314：生产侧缺失 ⇒ **标结构缺口，不标 0%**
            #   （0% 会被读成"学了个寂寞"，实际是"根本没接通"）
            _lines.append("  · 已理解取不到（结构性缺口：%s）" % (_gap or "unknown"))
        else:
            _pct_txt = ("%.1f%%" % _pct) if isinstance(_pct, (int, float)) else "N/A"
            _lines.append("  · 已理解 %d/%d 个方法（掌握率 %s）"
                          % (_understood, total, _pct_txt))
        _lines.append("  · numerator_source=%s total_source=%s"
                      % (_numerator_source, _total_source))
        _lines.append("  · 本值为进程内计数，重启回跳（非累计总量）")
        _lines.append("")
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_mastery_section:写日报小节", level="warning")
    _log.info("[掌握率] understood=%s total=%s mastery=%s source=%s gap=%s",
              _understood, total,
              ("%.1f%%" % _pct) if isinstance(_pct, (int, float)) else "N/A", _src, _gap)
    return {"understood": _understood, "total_methods": total,
            "mastery_pct": _pct, "source": _src,
            "numerator_source": _numerator_source,
            "total_source": _total_source, "gap": _gap,
            "process_local_note": "本值为进程内计数，重启回跳"}


def _read_last_queue_stats(output_dir: str) -> dict[str, Any] | None:
    """第300批刀4：读上一份日报的【入队哨兵】四数作为跨重启累计基线（只读，不新落盘）。

    解析最近一份 ``report_*.txt`` 里「累计(含历史基线)」行的三个数；找不到 → None。
    """
    import glob
    import re as _re
    try:
        if not output_dir or not os.path.isdir(output_dir):
            return None
        _cands = sorted(glob.glob(os.path.join(output_dir, "report_*.txt")),
                        key=os.path.getmtime, reverse=True)
        for _p in _cands[:3]:
            try:
                _text = io.open(_p, encoding="utf-8", errors="ignore").read()  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
            except OSError as _e177:
                silent_exc(_e177, where="nucleus/self_awareness/daily_reader.py::_read_last_queue_stats.450", level="debug")
                continue
            for _ln in _text.splitlines():
                if "累计(含历史基线)" not in _ln:
                    continue
                _mm = _re.search(r"新补丁=(\d+)", _ln)
                _rm = _re.search(r"入队被拦=(\d+)", _ln)
                _km = _re.search(r"M92拒绝=(\d+)", _ln)
                if _mm and _rm and _km:
                    return {"new_patches": int(_mm.group(1)),
                            "shape_rejected": int(_rm.group(1)),
                            "m92_rejected": int(_km.group(1))}
    except Exception as e:
        silent_exc(e, "daily_reader._read_last_queue_stats", level="warning")
    return None


def append_queue_stats_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """第298批刀2 + 第300批刀4：日报固定输出入队哨兵四数（本周期 + 跨重启累计）。

    新补丁=NN｜入队被拦=MM｜M92拒绝=KK｜pending=PP（NN/MM/KK 读 PatchManager 类属性，
    PP 读 pending_patches.json 长度）。读法：MM/KK>0 且 PP=0 ⇒ 治好了；NN=0 ⇒ 停一停。
    ★刀4：累计 = 上一份日报四数（历史基线，只读） + 本周期增量 ⇒ 跨重启不归零。
    """
    _log = logger or _module_logger
    _nn = _mm = _kk = 0
    try:
        from nucleus.reasoning.PatchManager import PatchManager
        _nn = int(PatchManager._enqueue_count or 0)
        _mm = int(PatchManager._shape_rejected_count or 0)
        _kk = int(PatchManager._m92_rejected_count or 0)
    except Exception as e:
        silent_exc(e, "daily_reader.append_queue_stats_section:counters", level="warning")
    _pp = 0
    try:
        _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _pend = os.path.join(_root, "data", "patches", "pending_patches.json")
        if os.path.isfile(_pend):
            _pp = len(json.load(io.open(_pend, encoding="utf-8")))  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
    except Exception as e:
        silent_exc(e, "daily_reader.append_queue_stats_section:pending", level="warning")
    # ★刀4：历史基线（上一份日报）→ 跨重启累计
    _base = _read_last_queue_stats(os.path.dirname(os.path.abspath(report_path)))
    _cum = {
        "new_patches": _nn + int((_base or {}).get("new_patches", 0) or 0),
        "shape_rejected": _mm + int((_base or {}).get("shape_rejected", 0) or 0),
        "m92_rejected": _kk + int((_base or {}).get("m92_rejected", 0) or 0),
    }
    try:
        _lines = ["", "【入队哨兵】",
                  f"  · 本周期：新补丁={_nn}｜入队被拦={_mm}｜M92拒绝={_kk}｜pending={_pp}",
                  f"  · 累计(含历史基线)：新补丁={_cum['new_patches']}｜"
                  f"入队被拦={_cum['shape_rejected']}｜M92拒绝={_cum['m92_rejected']}", ""]
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_queue_stats_section:写日报小节", level="warning")
    _log.info("[入队哨兵] 本周期 新补丁=%d 被拦=%d M92=%d pending=%d | 累计 新补丁=%d 被拦=%d M92=%d",
              _nn, _mm, _kk, _pp, _cum["new_patches"], _cum["shape_rejected"],
              _cum["m92_rejected"])
    return {"new_patches": _nn, "shape_rejected": _mm, "m92_rejected": _kk,
            "pending": _pp, "cumulative": _cum, "baseline": _base}


def append_remediation_stats_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """第300批刀3：日报输出补救链上游三数（与298四数同构）。

    进入校验=N｜判定阻断=M｜attempt=K。读法：N=0⇒无输入(无对话)；
    N>0且M=0⇒没有病可补(健康，值得记功)；M>0且K<M⇒中间有闸(被拦)★唯一需修；
    K>0且success不涨⇒补救本身失败。
    """
    _log = logger or _module_logger
    _n = _m = _k = 0
    try:
        from nucleus.LLMDependencyMetrics import get_dependency_snapshot
        _snap = get_dependency_snapshot() or {}
        _rem = (_snap.get("counters", {}) or {}).get("remediation", {}) or {}
        _n = int(_rem.get("entered_verification", 0) or 0)
        _m = int(_rem.get("blocked", 0) or 0)
        _k = int(_rem.get("attempt", 0) or 0)
    except Exception as e:
        silent_exc(e, "daily_reader.append_remediation_stats_section:counters", level="warning")
    try:
        _lines = ["", "【补救链·三数】",
                  f"  · 进入校验={_n} | 判定阻断={_m} | attempt={_k}", ""]
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_remediation_stats_section:写日报小节", level="warning")
    _log.info("[补救链·三数] 进入校验=%d 判定阻断=%d attempt=%d", _n, _m, _k)
    return {"entered_verification": _n, "blocked": _m, "attempt": _k}

# ----------------------------------------------------------------- 313批刀1

def read_global_awareness(logger: Any = None) -> dict[str, Any]:
    """★第313批 刀1：读 InfoField 的**全局认知快照**（纯内存，绝不跨器官现调）。

    307 批的层次纪律：跨器官取数只发生在 `integrate_global_awareness()`；
    本函数只调 `get_global_awareness()`（读缓存 + 深拷贝），不触发任何器官干活。
    读不到（InfoField 不可用 / 未刷新）如实返回空 dict，不猜默认值。
    """
    try:
        from nucleus.field.InfoField import get_info_field
        _if = get_info_field()
        if _if is None or not hasattr(_if, "get_global_awareness"):
            return {}
        _snap = _if.get_global_awareness()
    except Exception as e:
        silent_exc(e, "daily_reader.read_global_awareness", level="warning")
        return {}
    return dict(_snap) if isinstance(_snap, dict) else {}


def _m313_fmt_gaps(gaps: Any) -> tuple[str, int]:
    """把 `gaps` 渲染成 `[]` / `['a', 'b']`，并返回条数（非 list 如实标 unavailable）。"""
    if not isinstance(gaps, list):
        return "unavailable", 0
    return "[" + ", ".join(repr(str(_g)) for _g in gaps) + "]", len(gaps)


def _m313_fmt_as_of(as_of: Any) -> str:
    """epoch 秒 → 可读 ISO；0 / 非数值 ⇒ `未刷新`（不伪造时间）。"""
    if isinstance(as_of, bool) or not isinstance(as_of, (int, float)) or as_of <= 0:
        return "未刷新"
    try:
        return datetime.fromtimestamp(float(as_of)).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError) as e:
        silent_exc(e, "daily_reader._m313_fmt_as_of", level="debug")
        return "非法时间戳(%s)" % as_of


def append_global_awareness_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """★第313批 刀1（P0）：日报输出 global_awareness 的**实际值**。

    背景（烛微 313 批前置分析）：308 批把分析器点亮进活体后，日报【其他】里只有一行
    `global_awareness: {as_of, source, learning_goal, …}` —— **只有键名摘要**，
    `status` 与 `gaps` 的实值一个都没打印 ⇒「status=fresh 且 gaps=[]」这条验收
    在产物层面**永远是哑的**（不是没跑，是读不出来）。

    本函数把三件事落到日报（纯只读，零语义变更）：
      * `status=` fresh / stale / not_refreshed / unavailable；
      * `gaps=` 的**实际清单**（`[]` 或具体缺口）＋条数；
      * 三源计数：learning_goal / exploration_clues / narrative_clues 各几条。

    任何异常都只 warning，绝不影响调度主流程。
    """
    _log = logger or _module_logger
    _snap = read_global_awareness(_log)
    _status = str(_snap.get("status") or "unavailable")
    _source = str(_snap.get("source") or "（无）")
    _as_of_txt = _m313_fmt_as_of(_snap.get("as_of"))
    _stale = _snap.get("stale_sec")
    _stale_txt = ("%.1fs" % float(_stale)) if isinstance(_stale, (int, float)) \
        and not isinstance(_stale, bool) else "None"
    _gaps_txt, _gaps_n = _m313_fmt_gaps(_snap.get("gaps"))
    _goal = _snap.get("learning_goal")
    _goal_n = 1 if isinstance(_goal, dict) and _goal else 0
    _clues = _snap.get("exploration_clues")
    _clues_n = len(_clues) if isinstance(_clues, list) else 0
    _narr = _snap.get("narrative_clues")
    _narr_n = len(_narr) if isinstance(_narr, list) else 0
    _goal_txt = "（无）"
    if _goal_n:
        try:
            _goal_txt = json.dumps(_goal, ensure_ascii=False)[:200]
        except (TypeError, ValueError) as e:
            silent_exc(e, "daily_reader.append_global_awareness_section:goal", level="debug")
            _goal_txt = str(_goal)[:200]
    try:
        _lines = ["", "【全局认知】",
                  "  · status=%s  source=%s" % (_status, _source),
                  "  · as_of=%s  stale_sec=%s" % (_as_of_txt, _stale_txt),
                  "  · gaps=%s（%d 条）" % (_gaps_txt, _gaps_n),
                  "  · 三源计数: learning_goal=%d 条 | exploration_clues=%d 条 | "
                  "narrative_clues=%d 条" % (_goal_n, _clues_n, _narr_n),
                  "  · learning_goal=%s" % _goal_txt,
                  ""]
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_global_awareness_section:写日报小节",
                   level="warning")
    _log.info("[全局认知] status=%s gaps=%s 三源(goal/clues/narrative)=%d/%d/%d source=%s",
              _status, _gaps_txt, _goal_n, _clues_n, _narr_n, _source)
    return {"status": _status, "gaps": _snap.get("gaps") if isinstance(
        _snap.get("gaps"), list) else [], "gaps_count": _gaps_n,
        "learning_goal_count": _goal_n, "exploration_clues_count": _clues_n,
        "narrative_clues_count": _narr_n, "source": _source,
        "as_of": _as_of_txt, "stale_sec": _stale}


def append_channel_reading_section(report_path: str,
                                   logger: Any = None) -> dict[str, Any]:
    """★375批刀11：日报输出**四维渠道判读**（paid / HHI / 燃烧率 / 429 健康度）。

    为什么必须有这一节：`read_daily_tokens_report()` 在 354 批就写好了，
    但**零生产调用点**（只有测试引用）⇒ 四维判读对活体完全不可见，
    而真正每天在跑的仍是 `record()` 里那个**全局** `DAILY_PAID_TOKEN_ALERT`
    —— 口径错的还在跑、口径对的没挂上。

    只读、只往日报追加一节；任何异常只 warning，绝不影响调度主流程。
    """
    _log = logger or _module_logger
    _rep: dict[str, Any] = {}
    try:
        from nucleus.llm.call_recorder import read_daily_tokens_report as _m375_rd
        _rep = _m375_rd() or {}
    except Exception as e:
        silent_exc(e, "daily_reader.append_channel_reading_section:取数", level="warning")
        return {}
    try:
        _alerts = _rep.get("alerts") if isinstance(_rep.get("alerts"), list) else []
        _health = (_rep.get("by_channel_health")
                   if isinstance(_rep.get("by_channel_health"), dict) else {})
        _h_txt = ",".join(
            f"{_k}=" + ("N/A" if (_v or {}).get("health") is None
                        else f"{100.0 * float((_v or {}).get('health')):.0f}%")
            for _k, _v in _health.items()) or "-"
        _a_txt = ";".join(f"{a.get('code')}@{a.get('channel')}={a.get('value')}"
                          for a in _alerts if isinstance(a, dict)) or "无"
        _usage_txt = (f"  · date={_rep.get('date') or '-'}"
                      f" calls={int(_rep.get('calls') or 0)}"
                      f" tokens={int(_rep.get('total_tokens') or 0)}"
                      f" paid={int(_rep.get('paid_tokens') or 0)}")
        _lines = ["", "【渠道四维判读】", _usage_txt,
                  f"  · HHI={float(_rep.get('hhi') or 0.0):.3f}（>0.6 即单渠道依赖）",
                  f"  · 健康度(第四维, error_dim={_rep.get('error_dim_state') or '-'})={_h_txt}",
                  f"  · 告警 {len(_alerts)} 条：{_a_txt}",
                  f"  · 口径说明：{_rep.get('threshold_deprecated') or '-'}",
                  ""]
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_channel_reading_section:写日报小节",
                   level="warning")
    _log.info("[375渠道] 日报节 date=%s HHI=%.3f 告警=%d error_dim=%s",
              _rep.get("date") or "-", float(_rep.get("hhi") or 0.0),
              len(_rep.get("alerts") or []), _rep.get("error_dim_state") or "-")
    return _rep


def append_paid_usage_section(report_path: str, logger: Any = None) -> dict[str, Any]:
    """★第360批 刀0-3：日报输出当日「付费 tokens / 免费 tokens / 付费占比」一行。

    背景（小林 2026-10-24 DeepSeek 平台亲查）：v4-pro 单日 1.09 亿 tokens，
    而框架侧此前**没有任何一行日报读数**能回答"今天花了多少付费 token"。
    356 刀7 的 `free_chain_usage()` 造了函数但**零调用点**（写了没挂）。

    本函数只做**只读取数 + 追加日报一节**，不动任何计费口径
    （`PAID_CHANNELS` / `DAILY_PAID_TOKEN_ALERT` 一律不动）。
    任何异常只 warning，绝不影响调度主流程。
    """
    _log = logger or _module_logger
    _rep: dict[str, Any] = {}
    try:
        from nucleus.llm.call_recorder import paid_usage_line as _m360_line
        _rep = _m360_line(log=False) or {}
    except Exception as e:
        silent_exc(e, "daily_reader.append_paid_usage_section:取数", level="warning")
        return {}
    _pct = lambda _x: ("%.2f%%" % (100.0 * _x)) if isinstance(_x, (int, float)) \
        and not isinstance(_x, bool) else "N/A"
    _top = _rep.get("top_paid_models") if isinstance(
        _rep.get("top_paid_models"), dict) else {}
    _top_txt = ",".join("%s=%d" % (k, int((v or {}).get("tokens") or 0))
                        for k, v in _top.items()) or "-"
    try:
        _lines = ["", "【付费/免费用量】",
                  "  · date=%s（source=%s）" % (_rep.get("date") or "-",
                                            _rep.get("source") or "-"),
                  "  · 付费token=%d  免费token=%d  合计=%d"
                  % (int(_rep.get("paid_tokens") or 0),
                     int(_rep.get("free_tokens") or 0),
                     int(_rep.get("total_tokens") or 0)),
                  "  · 付费占比=%s  免费占比=%s"
                  % (_pct(_rep.get("paid_share")), _pct(_rep.get("free_share"))),
                  "  · 付费模型 top=%s" % _top_txt,
                  ""]
        with open(report_path, "a", encoding="utf-8") as _f:
            _f.write("\n".join(_lines))
    except Exception as e:
        silent_exc(e, "daily_reader.append_paid_usage_section:写日报小节",
                   level="warning")
    _log.info("[360付费占比] 日报节 date=%s 付费=%d 免费=%d 付费占比=%s",
              _rep.get("date") or "-", int(_rep.get("paid_tokens") or 0),
              int(_rep.get("free_tokens") or 0), _pct(_rep.get("paid_share")))
    return _rep

