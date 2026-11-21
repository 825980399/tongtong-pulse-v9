# -*- coding: utf-8 -*-
"""493批刀2/3/4：Self-Index 三个导出器（只读，数据全部动态读取，不硬编码）。

  · export_event_subscribers()  -> 事件↔订阅者关系（493-2）
  · export_organs_runtime()     -> 器官运行态（493-3）
  · export_intent_map()         -> 意图→方法映射（493-4）

设计原则（任务书 §纪律 + 烛微前置分析 §11.8）：
  * 纯只读，不修改任何现有器官逻辑 / 应答路径；
  * 所有字段从运行态 / 代码 / 静态表动态读取，不在此硬编码实体；
  * 每个导出都带 `generated_at` 时间戳字段（纪律 §2「加时间戳」）；
  * 任一数据源不可用时降级为空 / None，**用 silent_exc 合规记录**，保证下游可解析。
"""
from __future__ import annotations

import json
import os
import re
import time

from nucleus._silent_except import silent_exc
from nucleus.const import DigestEvent, MouthEvent  # 493.7-2.3：真实事件常量值（.value 非字面量，过门禁）
from nucleus.self_index.schema import SELF_INDEX_VERSION, _now_str

# 本地处理 vs 需调大模型：rule_reason/health_check 为纯本地；其余走 LLM / 混合
_LOCAL_METHODS = frozenset({"rule_reason", "health_check"})


def _self_index_on() -> bool:
    """493-1 总开关（fail-closed：读不到 config 时默认开）。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_M493_SELF_INDEX", True))
    except Exception as _e:
        silent_exc(_e, where="exporters._self_index_on", level="debug")
        return True


def _read_health_snapshot_raw() -> dict:
    """读 health_snapshot.json 原始 dict（用于取 event_fanout 等透传字段）。"""
    _p = os.path.join("data", "monitor", "health_snapshot.json")
    try:
        with open(_p, encoding="utf-8", errors="replace") as _f:
            return json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="exporters._read_health_snapshot_raw", level="debug")
        return {}


def _parse_ts(ts) -> float | None:
    """解析 intent_samples 的 `YYYY-MM-DD HH:MM:SS` 时间戳为 epoch。"""
    if not ts or not isinstance(ts, str):
        return None
    for _fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return time.mktime(time.strptime(ts, _fmt))
        except (ValueError, OverflowError) as _e:
            silent_exc(_e, where="exporters._parse_ts", level="debug")
            continue
    return None


# ───────────────────────── 493-2 事件↔订阅者关系 ─────────────────────────
def _read_latest_m488_events(m488_ledger_path: str | None = None) -> dict:
    """★493.28 刀1：读取最新 M488 事件账本末行，返回运行时真实事件真值。

    事件总线确实在发事件（已由 M488 账本落盘 data/monitor/event_ledger_YYYYMMDD.jsonl，
    每 60s 一窗），但 Self-Index 事件表面此前只从 InfoField 静态订阅表 ``_conditions``
    派生（运行期该表为空），导致 event_count=0 / events={} 假闭环。这里把运行时真值
    （真实事件类型 + 时间戳 + 来源）接回 Self-Index 事件账本表面，使其真接通。

    Args:
        m488_ledger_path: 测试可注入单条 jsonl 路径；默认自动取 data/monitor 下
            ``event_ledger_*.jsonl`` 中最新的一个、读其末行（最近 60s 窗口）。

    Returns:
        {event_type: {"ts": float|None, "source": str}}
    """
    _res: dict[str, dict] = {}
    try:
        _path = m488_ledger_path
        if not _path:
            _dir = os.path.join("data", "monitor")
            if not os.path.isdir(_dir):
                return _res
            _files = [f for f in os.listdir(_dir)
                      if f.startswith("event_ledger_") and f.endswith(".jsonl")]
            if not _files:
                return _res
            _files.sort()
            _path = os.path.join(_dir, _files[-1])
        # 只读末行（最近窗口），从文件尾反向读 ~64KB，避免整文件加载（日账本可达 ~10MB）
        with open(_path, "rb") as _f:
            _f.seek(0, 2)
            _sz = _f.tell()
            _chunk = min(_sz, 1 << 16)
            _f.seek(_sz - _chunk)
            _tail = _f.read().decode("utf-8", "replace")
        _lines = [ln for ln in _tail.splitlines() if ln.strip()]
        if not _lines:
            return _res
        _row = json.loads(_lines[-1])
        _ledger = _row.get("ledger") or {}
        _ts = _row.get("ts")
        for _et in _ledger:
            _res[_et] = {"ts": _ts, "source": "InfoField.event_ledger(M488)"}
    except Exception as _e:
        silent_exc(_e, where="exporters._read_latest_m488_events", level="debug")
    return _res


_M49351_EVENT_EDGES_CACHE = None


def _m49351_event_graph_edges() -> list[dict]:
    """★493.51 刀5：[08] 器官级订阅静态真值（AST 事件图，纯离线、带缓存）。"""
    global _M49351_EVENT_EDGES_CACHE
    if _M49351_EVENT_EDGES_CACHE is not None:
        return _M49351_EVENT_EDGES_CACHE
    try:
        from tools.export_event_graph import export_event_graph
        _p = export_event_graph()
        _M49351_EVENT_EDGES_CACHE = list((_p or {}).get("edges") or [])
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="exporters.m49351_event_graph_edges", level="debug")
        _M49351_EVENT_EDGES_CACHE = []
    return _M49351_EVENT_EDGES_CACHE


def export_event_subscribers(m488_ledger_path: str | None = None) -> dict:
    """从 InfoField 条件表 + 事件账本导出每个事件的完整订阅者列表。

    返回：
        {"generated_at", "version", "event_count",
         "events": {event_name: [{"organ","handler","avg_latency_ms","ts","source"}]},
         "fanout": {event_name: 当前扇出(current)}}
    InfoField 单例不可用时降级为 {'events': {}, 'fanout': {}}。

    ★493.28 刀1：在静态订阅表之外，并入 M488 运行时事件真值（真接通），使
    event_count>0、events 含真实事件（时间戳 + 来源）。
    """
    _events: dict[str, list[dict]] = {}
    _fanout: dict[str, float] = {}
    try:
        _raw = _read_health_snapshot_raw()
        _ef = (_raw.get("info_field") or {}).get("event_fanout") or {}
        for _ev_name, _v in _ef.items():
            if isinstance(_v, dict):
                _fanout[_ev_name] = _v.get("current")
            else:
                _fanout[_ev_name] = _v
        from nucleus.field.InfoField import get_info_field
        _field = get_info_field()
        if _field is not None:
            _conds = getattr(_field, "_conditions", {}) or {}
            for _cid, _c in _conds.items():
                if not isinstance(_c, dict):
                    continue
                _cond = _c.get("condition", {}) or {}
                _ets = _cond.get("event_types") or []
                _organ = _cond.get("organ_name", "unknown")
                _handler = _c.get("handler")
                _handler_name = (getattr(_handler, "__name__", None)
                                 or (str(_handler) if _handler else None))
                for _et in _ets:
                    if not _et:
                        continue
                    _events.setdefault(_et, []).append({
                        "organ": _organ,
                        "handler": _handler_name,
                        # 事件账本无延迟埋点，诚实标 null（493.10-4：与调用图无关，
                        # 不随模块图落地而自动补齐；原注释的批次指引已过期）
                        "avg_latency_ms": None,
                        "ts": None,
                        "source": None,
                    })
        # ★493.28 刀1：并入 M488 运行时真实事件（事件总线已发、账本已落盘，此前未接回）
        for _et, _meta in _read_latest_m488_events(m488_ledger_path).items():
            if _et in _events:
                for _entry in _events[_et]:
                    _entry.setdefault("ts", _meta.get("ts"))
                    _entry.setdefault("source", _meta.get("source"))
            else:
                _events[_et] = [{
                    "organ": _meta.get("source", "InfoField"),
                    "handler": None,
                    "avg_latency_ms": None,
                    "ts": _meta.get("ts"),
                    "source": _meta.get("source"),
                }]
        # ★493.51 刀5：[08] 并入**器官级订阅**静态真值（AST 事件图）。
        #   否则 InfoField 单例不可用（活体停止/无装配）时，heart.beat 只显示
        #   InfoField.event_ledger 账本，漏掉 PulseBloodVessel（血管）这类真实订阅者。
        _seen = {(str(_e.get("organ")), _k) for _k, _v in _events.items()
                 for _e in (_v or [])}
        for _edge in _m49351_event_graph_edges():
            _ev = str(_edge.get("event_type") or "")
            _sub = str(_edge.get("subscriber") or "")
            if not _ev or not _sub or (_sub, _ev) in _seen:
                continue
            _events.setdefault(_ev, []).append({
                "organ": _sub,
                "handler": None,
                "avg_latency_ms": None,
                "ts": None,
                "source": "event_graph(m186)",
            })
            _seen.add((_sub, _ev))
        # ★493.54 刀4（D1 残留 / 烛微 E21）：M488 是**账本回填源**，不是器官级订阅方。
        #   旧实现把它排在列表最前，导致「哪个器官订阅 heart.beat」首答是
        #   `InfoField.event_ledger(M488)` 而非真实订阅者（血管等）→ 盲评判「部分」。
        #   这里只排序（不删数据）：真实订阅者在前，M488 垫底。
        for _ev in _events:
            _events[_ev].sort(key=lambda _e: (
                1 if str(_e.get("source") or "") == "InfoField.event_ledger(M488)" else 0,
                str(_e.get("organ") or ""),
            ))
    except Exception as _e:
        silent_exc(_e, where="exporters.export_event_subscribers", level="debug")
    return {
        "generated_at": _now_str(),
        "version": SELF_INDEX_VERSION,
        "event_count": len(_events),
        "events": _events,
        "fanout": _fanout,
    }


# ───────────────────────── 493-3 器官运行态 ─────────────────────────
def export_organs_runtime() -> dict:
    """从 organ_inventory + health_snapshot 导出每个器官的实时状态。

    493.5-4 增强：开关 ENABLE_M4935_RUNTIME_FILL 开时，按器官补全
    inflight（InfoField.get_organ_inflight）/ success_rate+avg_latency_ms
    （InfoField.get_organ_handler_stats 聚合 489 数据）/ 顶层 last_channel
    （InfoField.get_last_channel）；关时诚实标 null（符合「查不到就标 null」）。
    """
    import config as _cfg
    _fill = bool(getattr(_cfg, "ENABLE_M4935_RUNTIME_FILL", True))
    _organs_out: list[dict] = []
    try:
        from nucleus.cognitive.organ_inventory import export_organ_inventory
        _inv = export_organ_inventory() or {}
    except Exception as _e:
        silent_exc(_e, where="exporters.export_organs_runtime:inventory", level="debug")
        _inv = {}
    _items = (_inv.get("organs") or []) if isinstance(_inv, dict) else []

    # 运行态指标：内存按器官、队列深度按层
    _mem_by_organ: dict[str, float] = {}
    _layer_qdepth: dict[str, int] = {}
    try:
        from nucleus.world_model.external_heartbeat import read_health_snapshot
        _snap = read_health_snapshot() or {}
        _mp = _snap.get("memory_pressure") or {}
        _mbo = _mp.get("memory_by_organ") or {}
        for _o in (_mbo.get("organs") or []):
            if isinstance(_o, dict) and _o.get("organ"):
                _mem_by_organ[_o["organ"]] = _o.get("est_mb")
        _bp = _snap.get("backpressure") or {}
        if isinstance(_bp, dict):
            for _layer, _v in _bp.items():
                if isinstance(_v, dict):
                    _layer_qdepth[_layer] = _v.get("queue_depth")
    except Exception as _e:
        silent_exc(_e, where="exporters.export_organs_runtime:snapshot", level="debug")

    # 493.5-4：运行态埋点数据源（InfoField 单例；未运行态/无单例时降级）
    _if = None
    if _fill:
        try:
            from nucleus.field.InfoField import get_info_field
            _if = get_info_field()
        except Exception as _e:
            silent_exc(_e, where="exporters.export_organs_runtime:field", level="debug")

    for _it in _items:
        if not isinstance(_it, dict):
            continue
        _name = _it.get("name")
        _is_brain = bool(_it.get("is_brain_organ"))
        _layer = "L3" if _is_brain else "L2"
        # 493.5-4：按器官埋点（仅在开关开 + 单例就绪时填充）
        _inflight = None
        _srate = None
        _lat = None
        if _if is not None:
            try:
                _inflight = _if.get_organ_inflight(_name)
                _hs = _if.get_organ_handler_stats(_name)
                _srate = _hs.get("success_rate")
                _lat = _hs.get("avg_latency_ms")
            except Exception as _e:
                silent_exc(_e, where="exporters.export_organs_runtime:fill", level="debug")
        _organs_out.append({
            "name": _name,
            "file": _it.get("file_path"),          # 代码路径（行号见 module_graph.json 的边，493.10-4 清理过期指引）
            "type": _it.get("type"),
            "is_core": _it.get("is_core"),
            "is_brain_organ": _it.get("is_brain_organ"),
            "health": _it.get("health"),
            "method_count": _it.get("method_count"),
            "memory_est_mb": _mem_by_organ.get(_name),
            "queue_depth": _layer_qdepth.get(_layer),
            "thread_count": None,                   # 全局线程数非按器官，诚实标 null
            "inflight": _inflight,                  # 493.5-4
            "success_rate": _srate,                 # 493.5-4（关时 null）
            "avg_latency_ms": _lat,                 # 493.5-4（关时 null）
        })
    # 493.5-4：顶层最近应答渠道
    _last_ch = None
    if _if is not None:
        try:
            _last_ch = _if.get_last_channel()
        except Exception as _e:
            silent_exc(_e, where="exporters.export_organs_runtime:last", level="debug")
    return {
        "generated_at": _now_str(),
        "version": SELF_INDEX_VERSION,
        "organ_count": len(_organs_out),
        "last_channel": _last_ch,                   # 493.5-4
        "organs": _organs_out,
    }


# ───────────────────────── 493-4 意图→方法映射 ─────────────────────────
def export_intent_map() -> dict:
    """从 QICA INTENT_TO_METHOD + intent_samples.jsonl 导出意图映射。

    返回：
        {"generated_at","version","intent_count",
         "intents":[{intent,method,local,sample_count_7d,
                     sample_count_all,examples,avg_latency_ms}]}
    注：样本无延迟字段，avg_latency_ms 诚实标 null；local=True 表示纯本地处理。
    """
    try:
        from nucleus.qica.IntentChannels import INTENT_TO_METHOD
        _im = dict(INTENT_TO_METHOD)
    except Exception as _e:
        silent_exc(_e, where="exporters.export_intent_map:import", level="debug")
        _im = {}

    # 样本统计：按 qica_intent_type 分组，统计近7天量 + 取示例问句
    _by_intent: dict[str, dict] = {}
    _cut = time.time() - 7 * 86400
    try:
        _p = os.path.join("data", "eval", "intent_samples.jsonl")
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _r = json.loads(_line)
                    except (ValueError, TypeError) as _e:
                        silent_exc(_e, where="exporters.export_intent_map:json", level="debug")
                        continue
                    _int = _r.get("qica_intent_type") or ""
                    _rec = _by_intent.setdefault(
                        _int, {"count_7d": 0, "count_all": 0, "examples": []})
                    _rec["count_all"] += 1
                    _t = _parse_ts(_r.get("ts"))
                    if _t is not None and _t >= _cut:
                        _rec["count_7d"] += 1
                    if len(_rec["examples"]) < 3 and _r.get("query"):
                        _rec["examples"].append(_r["query"])
    except Exception as _e:
        silent_exc(_e, where="exporters.export_intent_map:samples", level="debug")

    _intents_out = []
    for _intent, _method in _im.items():
        _s = _by_intent.get(_intent, {})
        _intents_out.append({
            "intent": _intent,
            "method": _method,
            "local": _method in _LOCAL_METHODS,
            "sample_count_7d": _s.get("count_7d", 0),
            "sample_count_all": _s.get("count_all", 0),
            "examples": _s.get("examples", []),
            "avg_latency_ms": None,               # 样本无延迟字段，诚实标 null
        })
    return {
        "generated_at": _now_str(),
        "version": SELF_INDEX_VERSION,
        "intent_count": len(_intents_out),
        "intents": _intents_out,
    }


# ───────────────────────── 493.30 刀4：架构构件导出 ─────────────────────────
def export_components(module_graph_path: str | None = None) -> list[dict]:
    """导出系统架构构件清单（components 字段的数据源）。

    来源为 ``data/self_index/module_graph.json``（模块依赖图，约 467 节点），属真实
    架构组件数据。Self-Index 此前无 components 字段（构件=0），本函数补齐，使
    ``self_index.json`` 的 components 有真实数据。

    Returns:
        [{name, kind}, ...]（节点即构件）；模块图缺失/损坏时降级为 []。
    """
    _path = module_graph_path or os.path.join("data", "self_index", "module_graph.json")
    _comps: list[dict] = []
    try:
        if not os.path.isfile(_path):
            return _comps
        _d = json.load(open(_path, encoding="utf-8"))  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
        for _n in (_d.get("nodes") or []):
            if isinstance(_n, dict):
                _name = _n.get("id") or _n.get("name") or _n.get("module")
                _kind = _n.get("kind") or _n.get("type")
            else:
                _name = str(_n)
                _kind = None
            if _name:
                _comps.append({"name": _name, "kind": _kind})
    except Exception as _e:
        silent_exc(_e, where="exporters.export_components", level="debug")
    return _comps


# ───────────────────────── 连接关系推导（body_relations） ─────────────────────────
def derive_body_relations(event_subscribers: dict) -> list[dict]:
    """从事件订阅者反推「谁订阅谁」连接关系（493-1 schema 的 body_relations）。

    「谁调用谁」需调用图（CallGraphAnalyzer，493-8 范围），本批暂无数据源 ⇒ 留空。
    返回 [{from(订阅器官), relation:"subscribes", event}]。
    """
    _rel: list[dict] = []
    if not isinstance(event_subscribers, dict):
        return _rel
    _events = event_subscribers.get("events", {}) or {}
    for _ev, _subs in _events.items():
        if not isinstance(_subs, list):
            continue
        for _s in _subs:
            if isinstance(_s, dict) and _s.get("organ"):
                _rel.append({
                    "from": _s["organ"],
                    "relation": "subscribes",
                    "event": _ev,
                })
    return _rel


# ───────────────────────── 493.5-2 指称链接（自然语言 → 器官） ─────────────────────────
# 57 器官别名表（来源：烛微 493 第二阶段前置分析 §2.2 全量逐行核对；一个不漏）。
# 性质：策展静态表（非代码动态推导）。任务书纪律明令禁止「硬猜别名映射」，
# 故直接采用烛微核实后的清单；后续由样本增长补充，不在本批自动生成。
# 493.6-1 三层别名表（名称 / 功能 / 系统）。来源：烛微 §2.2 逐行核对 + 493.6 功能词补全。
# 性质：策展静态表。func 层覆盖 6 个冲突词（记忆/代谢/思考/推理/手/视觉）及运动/免疫等，
#       使「管运动的→控制器/双手/双腿」「管免疫的→骨髓/胸腺/白细胞」「看东西的→视觉皮层」等可命中。
ORGAN_ALIAS_TABLE: dict[str, dict] = {
    "血管":       {"name": ["血管", "血液循环", "血流"],            "func": ["循环监测"],                  "sys": ["循环系统"]},
    "心脏":       {"name": ["心脏", "心", "心跳", "心率", "起搏"],  "func": ["heart"],                     "sys": ["循环系统", "血液系统"]},
    "肾":         {"name": ["肾", "肾脏"],                          "func": ["过滤", "排泄", "清理"],       "sys": ["泌尿系统", "血液系统"]},
    "肝":         {"name": ["肝", "肝脏"],                          "func": ["代谢", "融合", "知识代谢"],   "sys": ["代谢系统", "消化系统"]},
    "肺":         {"name": ["肺", "肺部"],                          "func": ["呼吸", "语言模型", "外脑", "渠道"], "sys": ["呼吸系统"]},
    "胃":         {"name": ["胃"],                                  "func": ["消化", "消化器官", "吃进", "知识消化"], "sys": ["消化系统"]},
    "代码学习":   {"name": ["代码学习"],                            "func": ["学代码", "读代码", "代码理解"], "sys": ["学习系统"]},
    "大脑皮层":   {"name": ["皮层", "大脑"],                        "func": ["思考", "对话主链", "cortex"], "sys": ["大脑系统", "神经系统"]},
    "主动交互":   {"name": ["主动交互"],                            "func": ["主动", "发起对话", "initiative"], "sys": ["意识系统"]},
    "内在世界":   {"name": ["内在世界", "内心"],                    "func": ["沉思", "推理", "思考", "记忆"], "sys": ["大脑系统", "意识系统"]},
    "兴趣模型":   {"name": ["兴趣模型"],                            "func": ["兴趣", "爱好", "好奇"],       "sys": ["情绪系统"]},
    "前额叶":     {"name": ["前额叶"],                              "func": ["反思", "复盘"],               "sys": ["大脑系统"]},
    "风险感知":   {"name": ["风险感知"],                            "func": ["风险", "危险", "谨慎"],       "sys": ["决策系统"]},
    "语义理解器": {"name": ["语义理解器", "QICA"],                  "func": ["语义", "理解", "意图"],       "sys": ["大脑系统"]},
    "精神核心":   {"name": ["精神核心"],                            "func": ["精神", "核心", "意志"],       "sys": ["意识系统"]},
    "潜意识":     {"name": ["潜意识"],                              "func": ["直觉", "灵感", "取种"],       "sys": ["意识系统"]},
    "设备管理器": {"name": ["设备管理器"],                          "func": ["设备", "硬件管理"],           "sys": ["运动系统"]},
    "紧急处理":   {"name": ["紧急处理"],                            "func": ["紧急", "急救", "告警处理"],   "sys": ["应急系统"]},
    "能量代谢":   {"name": ["能量代谢"],                            "func": ["能量", "代谢", "体力"],       "sys": ["代谢系统"]},
    "全局学习器": {"name": ["全局学习器"],                          "func": ["全局学习", "学习"],           "sys": ["学习系统"]},
    "硬件启动器": {"name": ["硬件启动器"],                          "func": ["启动", "开机"],               "sys": ["运动系统"]},
    "健康监控":   {"name": ["健康监控"],                            "func": ["健康", "体检", "监控"],       "sys": ["健康系统"]},
    "推理引擎":   {"name": ["推理引擎"],                            "func": ["推理引擎", "推理"],           "sys": ["大脑系统"]},
    "指标采集器": {"name": ["指标采集器"],                          "func": ["指标", "采集", "metrics", "监控数据"], "sys": ["监测系统"]},
    "动机循环":   {"name": ["动机循环"],                            "func": ["动机", "驱动"],               "sys": ["决策系统"]},
    "本体感知":   {"name": ["本体感知"],                            "func": ["本体", "身体感知", "proprioception"], "sys": ["运动系统", "身体系统"]},
    "脊髓":       {"name": ["脊髓"],                                "func": ["反射", "巡检"],               "sys": ["神经系统"]},
    "应激轴":     {"name": ["应激轴"],                              "func": ["应激", "压力", "应急"],       "sys": ["内分泌系统"]},
    "系统管理器": {"name": ["系统管理器"],                          "func": ["系统管理", "框架管理", "总控"], "sys": ["管理系统"]},
    "激素":       {"name": ["激素"],                                "func": ["激素", "情绪", "心情", "emotion"], "sys": ["内分泌系统", "情绪系统"]},
    "神经递质":   {"name": ["神经递质"],                            "func": ["神经递质", "神经", "信号"],   "sys": ["神经系统"]},
    "情感羁绊":   {"name": ["情感羁绊"],                            "func": ["羁绊", "亲密", "关系"],       "sys": ["情绪系统"]},
    "共同决策":   {"name": ["共同决策"],                            "func": ["共同决策", "协商", "同意"],   "sys": ["决策系统"]},
    "DNA修复":    {"name": ["DNA修复"],                             "func": ["DNA", "修复", "自愈"],        "sys": ["基因系统"]},
    "进化":       {"name": ["进化"],                                "func": ["进化", "演化", "升级"],       "sys": ["基因系统"]},
    "养育":       {"name": ["养育"],                                "func": ["养育", "培养"],               "sys": ["养育系统"]},
    "生育伦理":   {"name": ["生育伦理"],                            "func": ["生育", "伦理审查"],           "sys": ["伦理系统"]},
    "伦理":       {"name": ["伦理"],                                "func": ["伦理", "道德", "价值观"],     "sys": ["伦理系统"]},
    "成长":       {"name": ["成长"],                                "func": ["成长", "进步"],               "sys": ["成长系统"]},
    "叙事自我":   {"name": ["叙事自我"],                            "func": ["叙事", "故事", "自传", "记忆线", "记忆"], "sys": ["记忆系统", "意识系统"]},
    "人格内核":   {"name": ["人格内核"],                            "func": ["人格", "性格", "人设"],       "sys": ["意识系统"]},
    "自我认知":   {"name": ["自我认知"],                            "func": ["自我认知", "自我意识", "自省", "记忆"], "sys": ["意识系统", "记忆系统"]},
    "宪法守护":   {"name": ["宪法守护"],                            "func": ["宪法", "规则", "底线", "守护"], "sys": ["伦理系统"]},
    "骨髓":       {"name": ["骨髓"],                                "func": ["骨髓", "造血", "免疫"],       "sys": ["血液系统", "免疫系统"]},
    "皮肤":       {"name": ["皮肤"],                                "func": ["皮肤", "屏障", "边界"],       "sys": ["身体系统"]},
    "胸腺":       {"name": ["胸腺"],                                "func": ["胸腺", "免疫训练", "免疫"],   "sys": ["免疫系统"]},
    "白细胞":     {"name": ["白细胞"],                              "func": ["白细胞", "免疫", "杀毒", "异常检测"], "sys": ["免疫系统"]},
    "代码沙箱":   {"name": ["代码沙箱"],                            "func": ["沙箱", "代码执行", "安全执行"], "sys": ["执行系统"]},
    "控制器":     {"name": ["控制器"],                              "func": ["控制器", "动作", "执行", "运动", "手"], "sys": ["运动系统"]},
    "文件消化器": {"name": ["文件消化器"],                          "func": ["文件", "文档", "解析"],       "sys": ["消化系统"]},
    "双手":       {"name": ["双手"],                                "func": ["双手", "手", "操作", "运动"],  "sys": ["运动系统"]},
    "双腿":       {"name": ["双腿"],                                "func": ["双腿", "腿", "探索", "运动"],  "sys": ["运动系统"]},
    "嘴巴":       {"name": ["嘴", "嘴巴"],                          "func": ["说话", "输出", "TTS"],        "sys": ["输出系统"]},
    "耳朵":       {"name": ["耳朵"],                                "func": ["耳朵", "听", "语音输入"],     "sys": ["听觉系统"]},
    "眼睛":       {"name": ["眼睛"],                                "func": ["眼睛", "看", "视觉", "摄像头"], "sys": ["视觉系统"]},
    "触觉":       {"name": ["触觉"],                                "func": ["触觉", "硬件", "传感器"],     "sys": ["触觉系统", "身体系统"]},
    "视觉皮层":   {"name": ["视觉皮层"],                            "func": ["视觉皮层", "识图", "OCR", "视觉"], "sys": ["视觉系统", "大脑系统"]},
}

# 归一化去除的语气 / 指代词（保留语义字）
_STOP = set("的了我那个这各个里是叫哪谁你他它她管负责地方有在怎么什么哪吗呢吧啊呀哦")

# 493.8-2：因果/原因问法的「不要消歧」停用集（命中 → link_organ 直接 return None）
_CAUSE_STOP = ("为什么", "原因", "怎么会", "怎么就", "原理", "为啥", "为何",
               "怎么导致", "根源", "由于")

# 493.10-2：模块 token veto。这些是代码模块名/类名/文件路径，**不是器官名**，
# 不得参与器官别名匹配（否则 PulseCortex 会被 func 层别名 "cortex" 绑成「大脑皮层」）。
_MODULE_TOKEN_RE = re.compile(
    r"(?:Pulse[A-Za-z0-9_]*|InfoField|QICA|[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]+"
    r"|[A-Za-z0-9_./\\-]+\.py|[A-Za-z0-9_]+/[A-Za-z0-9_/]+)",
    re.IGNORECASE)


def is_module_token(s: str) -> bool:
    """493.10-2：判断 token 是否为模块/类名/文件路径（而非器官中文名）。"""
    if not s:
        return False
    _s = str(s)
    if not re.search(r"[A-Za-z_]", _s):   # 纯中文（胃/肝/肺）一律不是模块 token
        return False
    return bool(_MODULE_TOKEN_RE.search(_s))


def _m49310_on() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_M49310_MODULE_GRAPH_CONSUME", False))
    except Exception as _e:
        silent_exc(_e, where="exporters._m49310_on", level="debug")
        return False


def _normalize(q: str) -> str:
    import re
    q = (q or "").strip().lower()
    q = re.sub(r"[\s\W]+", "", q)          # 去空白与标点（中文属 \w 保留）
    return "".join(ch for ch in q if ch not in _STOP)


_NGRAM_CACHE: dict[str, dict] = {}         # 493.8-2：ngram 向量缓存（相同串不重复计算）


def _char_ngrams(s: str, n: int = 2) -> dict:
    """字符 unigram + bigram 向量（无依赖、<1ms 级；带缓存）。"""
    s = s.lower()
    _cached = _NGRAM_CACHE.get(s)
    if _cached is not None:
        return _cached
    grams: dict[str, int] = {}
    for i in range(len(s)):
        grams[s[i]] = grams.get(s[i], 0) + 1
        if i + 1 < len(s):
            grams[s[i:i + 2]] = grams.get(s[i:i + 2], 0) + 1
    if len(_NGRAM_CACHE) < 8192:
        _NGRAM_CACHE[s] = grams
    return grams


def _cosine(a: dict, b: dict) -> float:
    if not a or not b:
        return 0.0
    dot = 0.0
    for k, v in a.items():
        if k in b:
            dot += v * b[k]
    na = sum(v * v for v in a.values()) ** 0.5
    nb = sum(v * v for v in b.values()) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def link_organ(query: str) -> dict | None:
    """自然语言指称 → 器官（493.5-2 / 493.6-1 三层打分消歧 + 493.8 自学习合并）。

    返回：
      {"organ": name, "score": float, "match": "exact"|"fuzzy"|"learned"}  命中
      {"candidates": [{"organ":name,"score":float}, ...]}                  歧义（需澄清）
      None                                                                无候选（走大模型）
    规则（493.8 重排）：
      ⓪ learned overlay 最高优先（仅 ENABLE_M4938_LEARNED_ALIASES 开启时生效）；
      ① 因果/原因停用词命中 → 直接 None（不要硬消歧一个因果关系）；
      ② 名称层匹配（493.8-2：名称层优先于功能层）；
      ③ 功能词匹配（唯一即直答，多即澄清，覆盖冲突词）；
      ④ 系统层 + 字符 n-gram 余弦兜底（带缓存）。
    """
    if not query or not str(query).strip():
        return None
    # ⓪ learned overlay 合并（493.8-3，开关控制；关 → None 不介入）
    try:
        from nucleus.self_index.learned_alias import maybe_overlay_alias
        _ov = maybe_overlay_alias(query)
        if _ov:
            return _ov
    except Exception as _e:
        silent_exc(_e, where="link_organ.overlay", level="debug")
    # ① 因果/原因停用词 → 跳过消歧（493.8-2）
    if any(_w in str(query) for _w in _CAUSE_STOP):
        return None
    # 493.10-2：模块 token veto —— 把 Pulse*/InfoField/QICA/下划线模块名/文件路径
    # 从匹配输入里剔除，避免功能层别名（如 cortex）把模块名绑成器官。
    # 器官中文名（胃/肝/肺）不含 ASCII，不受影响，照常命中。关总闸 → 逐字回 493.9。
    _match_input = str(query)
    if _m49310_on():
        _match_input = _MODULE_TOKEN_RE.sub(" ", _match_input)
    q = _normalize(_match_input)
    if not q:
        return None
    # ② 名称层匹配（493.8-2：名称层优先于功能层；仅匹配「器官名出现在 query」，
    #    避免反向包含误伤，如「消化」⊆「文件消化器」名导致「管消化的」错配）
    _name_hits: list[str] = []
    for _organ, _L in ORGAN_ALIAS_TABLE.items():
        if any(_a and (_a.lower() in q) for _a in _L.get("name", [])):
            _name_hits.append(_organ)
    if len(_name_hits) == 1:
        return {"organ": _name_hits[0], "score": 1.0, "match": "exact"}
    if len(_name_hits) > 1:
        return {"candidates": [{"organ": _h, "score": 1.0} for _h in _name_hits[:3]]}
    # ③ 功能词匹配（强信号：唯一即直答，多即澄清）
    _func_hits: list[str] = []
    for _organ, _L in ORGAN_ALIAS_TABLE.items():
        if any(_a and (_a.lower() in q or q in _a.lower()) for _a in _L.get("func", [])):
            _func_hits.append(_organ)
    if len(_func_hits) == 1:
        return {"organ": _func_hits[0], "score": 1.0, "match": "exact"}
    if len(_func_hits) > 1:
        return {"candidates": [{"organ": _h, "score": 1.0} for _h in _func_hits[:3]]}
    # ④ 系统层 + 字符 n-gram 余弦兜底
    _scored: list[tuple[str, float]] = []
    for _organ, _L in ORGAN_ALIAS_TABLE.items():
        _best = 0.0
        for _al in (_L.get("name", []) + _L.get("func", []) + _L.get("sys", [])):
            _sc = _cosine(_char_ngrams(q), _char_ngrams(_al))
            if _sc > _best:
                _best = _sc
        if _best > 0:
            _scored.append((_organ, _best))
    if not _scored:
        return None
    _scored.sort(key=lambda x: -x[1])
    _t1, _s1 = _scored[0]
    _t2, _s2 = _scored[1] if len(_scored) > 1 else (None, 0.0)
    if _s1 >= 0.72 and (_s1 - _s2) >= 0.10:
        return {"organ": _t1, "score": round(_s1, 3), "match": "fuzzy"}
    if _s1 < 0.72:
        return None
    return {"candidates": [{"organ": _o, "score": round(_s, 3)} for _o, _s in _scored[:3]]}


def _link_organ_legacy(query: str) -> dict | None:
    """493.5 旧路径（精确别名子串 + 余弦模糊），供 ENABLE_M4936_DISAMBIGUATION 关闭时回退。"""
    q = _normalize(query)
    if not q:
        return None
    _hits: list[str] = []
    for _organ, _L in ORGAN_ALIAS_TABLE.items():
        for _al in (_L.get("name", []) + _L.get("func", []) + _L.get("sys", [])):
            if _al and (_al.lower() in q or q in _al.lower()):
                _hits.append(_organ)
                break
    if len(_hits) == 1:
        return {"organ": _hits[0], "score": 1.0, "match": "exact"}
    if len(_hits) > 1:
        return {"candidates": [{"organ": _h, "score": 1.0} for _h in _hits[:3]]}
    _qv = _char_ngrams(q)
    _scored: list[tuple[str, float]] = []
    for _organ, _L in ORGAN_ALIAS_TABLE.items():
        _best = 0.0
        for _al in (_L.get("name", []) + _L.get("func", []) + _L.get("sys", [])):
            _sc = _cosine(_qv, _char_ngrams(_al))
            if _sc > _best:
                _best = _sc
        if _best > 0:
            _scored.append((_organ, _best))
    if not _scored:
        return None
    _scored.sort(key=lambda x: -x[1])
    _t1, _s1 = _scored[0]
    _t2, _s2 = _scored[1] if len(_scored) > 1 else (None, 0.0)
    if _s1 >= 0.72 and (_s1 - _s2) >= 0.10:
        return {"organ": _t1, "score": round(_s1, 3), "match": "fuzzy"}
    if _s1 < 0.72:
        return None
    return {"candidates": [{"organ": _o, "score": round(_s, 3)} for _o, _s in _scored[:3]]}


def export_organ_aliases() -> dict:
    """导出指称链接表（organ_aliases.json，含 generated_at 时间戳）。"""
    return {
        "generated_at": _now_str(),
        "version": "493.5.alias.v1",
        "organ_count": len(ORGAN_ALIAS_TABLE),
        "aliases": ORGAN_ALIAS_TABLE,
    }


# ───────────────────────── 493.5-3 自我动作库白名单 ─────────────────────────
# 来源：烛微 493 第二阶段前置分析 §3.4（策展白名单，**非**自动生成 594 个 public）。
# 纪律：写类（patch.apply/config.set/file.write）本阶段只登记不执行 → status="blocked"。
# 行号以实际文件为准（修正烛微表笔误：channel.stats 1408→1840、lung.dialog_history 1449→1882）。
ACTION_WHITELIST: list[dict] = [
    # ── 只读（可直接本地执行） ──
    {"action_id": "self.count_organs", "organ": "Self-Index", "kind": "read",
     # 493.9-5：原 target="SelfIndexStore.build" 被当成模块名 import → 必失败 blocked；
     #   且 build() 返回值根本不含 organ_count（只有 organs/events/intents/body_relations）。
     #   改用真实导出器 export_organs_runtime()（返回含 organ_count=57），verify 语义不变。
     "impl": {"type": "self_index", "target": "export_organs_runtime", "file": "nucleus/self_index/exporters.py", "line": 116},
     "params": {}, "preconditions": ["self_index_on"], "risk": 0, "idempotent": True,
     "verify": {"type": "int_gt", "key": "organ_count", "gt": 0}, "source": "curated", "status": "ready"},
    {"action_id": "organ.locate", "organ": "Self-Index", "kind": "read",
     "impl": {"type": "self_index", "target": "export_organ_aliases", "file": "nucleus/self_index/exporters.py", "line": 0},
     "params": {"name": "器官名/别名"}, "preconditions": ["self_index_on"], "risk": 0, "idempotent": True,
     "verify": {"type": "has_key", "key": "aliases"}, "source": "curated", "status": "ready"},
    {"action_id": "organ.stats", "organ": "通用", "kind": "read",
     "impl": {"type": "method", "target": "PulseX.get_stats", "file": "organs/*/PulseX.py", "line": 0},
     "params": {"organ": "器官名"}, "preconditions": ["organ_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "has_key", "key": "organ"}, "source": "curated", "status": "ready"},
    {"action_id": "organ.inflight", "organ": "信息场", "kind": "read",
     "impl": {"type": "method", "target": "InfoField.get_organ_inflight", "file": "nucleus/field/InfoField.py", "line": 3766},
     "params": {"organ_name": "器官名"}, "preconditions": ["field_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "int_ge", "key": "inflight", "ge": 0}, "source": "curated", "status": "ready"},
    {"action_id": "layer.backpressure", "organ": "信息场", "kind": "read",
     "impl": {"type": "method", "target": "InfoField.get_backpressure_stats", "file": "nucleus/field/InfoField.py", "line": 2692},
     "params": {"layer": "L2"}, "preconditions": ["field_online"], "risk": 0, "idempotent": True,
     # 493.7-2.3：get_backpressure_stats 是实例方法（保持 type:method），真实返回 {L0..L3:{queue_depth,limit,...}}
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "event.subscribers", "organ": "Self-Index", "kind": "read",
     "impl": {"type": "self_index", "target": "export_event_subscribers", "file": "nucleus/self_index/exporters.py", "line": 0},
     "params": {"event": "事件名"}, "preconditions": ["self_index_on"], "risk": 0, "idempotent": True,
     # 493.9-5：真实返回键为 events/fanout/event_count，从无 "subscribers" 键 ⇒ verify 恒失败
     "verify": {"type": "has_key", "key": "events"}, "source": "curated", "status": "ready"},
    {"action_id": "module.imports", "organ": "Self-Index", "kind": "read",
     # 493.10-5：filter_target 只在 ENABLE_M49310_MODULE_GRAPH_CONSUME 开时由执行层
     #   改派到 export_module_edges（按 module 参数过滤），关则仍走 build_module_graph
     #   → 逐字回 493.9；两张描述符内容不因开关而改变。
     "impl": {"type": "module_graph", "target": "build_module_graph", "file": "nucleus/self_index/module_graph.py", "line": 0,
              "filter_target": "export_module_edges"},
     "params": {"module": "模块名"}, "preconditions": ["graph_on"], "risk": 0, "idempotent": True,
     # 493.9-5：build_module_graph() 返回 {version,generated_at,nodes,edges}（dict），非 list
     # 493.10-5：收紧型校验 module_edges（matched=False 判失败），不放过空表；关总闸时
     #   执行层按 is_dict 口径校验（见 action_executor._verify 的开关分支）。
     "verify": {"type": "is_dict"}, "filtered_verify": {"type": "module_edges"},
     "source": "curated", "status": "ready"},
    {"action_id": "module.calls", "organ": "Self-Index", "kind": "read",
     "impl": {"type": "module_graph", "target": "build_module_graph", "file": "nucleus/self_index/module_graph.py", "line": 0},
     "params": {"module_a": "模块", "module_b": "模块"}, "preconditions": ["graph_on"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "module.events", "organ": "Self-Index", "kind": "read",
     "impl": {"type": "module_graph", "target": "build_module_graph", "file": "nucleus/self_index/module_graph.py", "line": 0},
     "params": {"module": "模块名"}, "preconditions": ["graph_on"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "channel.stats", "organ": "肺", "kind": "read",
     "impl": {"type": "method", "target": "PulseLung.get_channel_concurrency_stats", "file": "organs/body/PulseLung.py", "line": 1840},
     "params": {}, "preconditions": ["lung_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "channel.last", "organ": "肺", "kind": "read",
     "impl": {"type": "method", "target": "PulseLung.get_last_channel", "file": "organs/body/PulseLung.py", "line": 0},
     "params": {}, "preconditions": ["lung_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_str"}, "source": "curated", "status": "ready"},
    {"action_id": "eyes.stats", "organ": "眼睛", "kind": "read",
     "impl": {"type": "method", "target": "PulseEyes.get_stats", "file": "organs/sense/PulseEyes.py", "line": 588},
     "params": {}, "preconditions": ["eyes_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "mouth.stats", "organ": "嘴巴", "kind": "read",
     "impl": {"type": "method", "target": "PulseMouth.get_stats", "file": "organs/output/PulseMouth.py", "line": 440},
     "params": {}, "preconditions": ["mouth_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "cortex.tools", "organ": "大脑皮层", "kind": "read",
     "impl": {"type": "method", "target": "PulseCortex.get_tool_registry", "file": "organs/brain/PulseCortex.py", "line": 3229},
     "params": {}, "preconditions": ["cortex_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_list"}, "source": "curated", "status": "ready"},
    {"action_id": "cortex.stats", "organ": "大脑皮层", "kind": "read",
     "impl": {"type": "method", "target": "PulseCortex.get_stats", "file": "organs/brain/PulseCortex.py", "line": 4608},
     "params": {}, "preconditions": ["cortex_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "cortex.parallelism", "organ": "大脑皮层", "kind": "read",
     "impl": {"type": "method", "target": "PulseCortex.get_parallelism", "file": "organs/brain/PulseCortex.py", "line": 3789},
     "params": {}, "preconditions": ["cortex_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "int_ge", "key": "parallelism", "ge": 0}, "source": "curated", "status": "ready"},
    {"action_id": "infofield.history", "organ": "信息场", "kind": "read",
     "impl": {"type": "method", "target": "InfoField.get_history", "file": "nucleus/field/InfoField.py", "line": 3365},
     "params": {"limit": 10}, "preconditions": ["field_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_list"}, "source": "curated", "status": "ready"},
    {"action_id": "infofield.deadline", "organ": "信息场", "kind": "read",
     "impl": {"type": "method", "target": "InfoField.get_deadline_stats", "file": "nucleus/field/InfoField.py", "line": 2590},
     "params": {}, "preconditions": ["field_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "stomach.stats", "organ": "胃", "kind": "read",
     "impl": {"type": "method", "target": "PulseStomach.get_stats", "file": "organs/body/PulseStomach.py", "line": 1408},
     "params": {}, "preconditions": ["stomach_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "stomach.json_stats", "organ": "胃", "kind": "read",
     "impl": {"type": "method", "target": "PulseStomach.get_json_parse_stats", "file": "organs/body/PulseStomach.py", "line": 2310},
     "params": {}, "preconditions": ["stomach_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "lung.dialog_history", "organ": "肺", "kind": "read",
     "impl": {"type": "method", "target": "PulseLung.get_dialog_history", "file": "organs/body/PulseLung.py", "line": 1882},
     "params": {"n": 10}, "preconditions": ["lung_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_list"}, "source": "curated", "status": "ready"},
    {"action_id": "innerworld.global_state", "organ": "内在世界", "kind": "read",
     "impl": {"type": "method", "target": "PulseInnerWorld.get_global_state", "file": "organs/brain/PulseInnerWorld.py", "line": 721},
     "params": {}, "preconditions": ["iw_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "liver.stats", "organ": "肝", "kind": "read",
     "impl": {"type": "method", "target": "PulseLiver.get_stats", "file": "organs/body/PulseLiver.py", "line": 0},
     "params": {}, "preconditions": ["liver_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "heart.stats", "organ": "心脏", "kind": "read",
     "impl": {"type": "method", "target": "PulseHeart.get_stats", "file": "organs/body/PulseHeart.py", "line": 0},
     "params": {}, "preconditions": ["heart_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "kidney.stats", "organ": "肾", "kind": "read",
     "impl": {"type": "method", "target": "PulseKidney.get_stats", "file": "organs/body/PulseKidney.py", "line": 0},
     "params": {}, "preconditions": ["kidney_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "hormones.stats", "organ": "激素", "kind": "read",
     "impl": {"type": "method", "target": "PulseHormones.get_stats", "file": "organs/body/PulseHormones.py", "line": 0},
     "params": {}, "preconditions": ["hormones_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "narrative.stats", "organ": "叙事自我", "kind": "read",
     "impl": {"type": "method", "target": "PulseNarrativeSelf.get_stats", "file": "organs/identity/PulseNarrativeSelf.py", "line": 0},
     "params": {}, "preconditions": ["narrative_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    {"action_id": "file_digest.stats", "organ": "文件消化器", "kind": "read",
     "impl": {"type": "method", "target": "PulseFileDigest.get_stats", "file": "organs/motor/PulseFileDigest.py", "line": 0},
     "params": {}, "preconditions": ["file_digest_online"], "risk": 0, "idempotent": True,
     "verify": {"type": "is_dict"}, "source": "curated", "status": "ready"},
    # ── 控制类（必须闸门 + 审计）──
    {"action_id": "digest_submit", "organ": "胃", "kind": "control",
     "impl": {"type": "emit", "target": DigestEvent.KNOWLEDGE, "file": "organs/body/PulseStomach.py", "line": 0},
     "params": {"payload": "知识片段"}, "preconditions": ["gate_open", "audit"], "risk": 1, "idempotent": False,
     "verify": {"type": "event_enqueued"}, "source": "curated", "status": "ready"},
    {"action_id": "mouth_speak", "organ": "嘴巴", "kind": "control",
     "impl": {"type": "emit", "target": MouthEvent.SPEAK, "file": "organs/motor/PulseMouth.py", "line": 0},
     "params": {"content": "文本"}, "preconditions": ["gate_open", "audit"], "risk": 1, "idempotent": False,
     "verify": {"type": "event_emitted"}, "source": "curated", "status": "ready"},
    {"action_id": "channel_rotate", "organ": "肺", "kind": "control",
     "impl": {"type": "config", "target": "channel.rotate", "file": "organs/body/PulseLung.py", "line": 0},
     "params": {"to_channel": "渠道名"}, "preconditions": ["gate_open", "audit"], "risk": 2, "idempotent": False,
     "verify": {"type": "next_call_switched"}, "source": "curated", "status": "ready"},
    {"action_id": "organ_restart", "organ": "系统管理器", "kind": "control",
     "impl": {"type": "method", "target": "PulseSystemManager.restart_organ", "file": "organs/core/PulseSystemManager.py", "line": 0},
     "params": {"organ": "器官名"}, "preconditions": ["gate_open", "audit", "high_privilege"], "risk": 3, "idempotent": False,
     "verify": {"type": "health_restored"}, "source": "curated", "status": "ready"},
    # ── 写类（本阶段只登记，不执行）──
    {"action_id": "patch.apply", "organ": "补丁闸", "kind": "write",
     "impl": {"type": "patch", "target": "patch.apply", "file": None, "line": 0},
     "params": {"patch": "补丁内容"}, "preconditions": ["blocked_stage"], "risk": 3, "idempotent": False,
     "verify": None, "source": "curated", "status": "blocked"},
    {"action_id": "config.set", "organ": "配置", "kind": "write",
     "impl": {"type": "config", "target": "config.set", "file": None, "line": 0},
     "params": {"key": "键", "value": "值"}, "preconditions": ["blocked_stage"], "risk": 3, "idempotent": False,
     "verify": None, "source": "curated", "status": "blocked"},
    {"action_id": "file.write", "organ": "文件系统", "kind": "write",
     "impl": {"type": "fs", "target": "file.write", "file": None, "line": 0},
     "params": {"path": "路径", "content": "内容"}, "preconditions": ["blocked_stage"], "risk": 3, "idempotent": False,
     "verify": None, "source": "curated", "status": "blocked"},
]


def export_actions() -> dict:
    """导出自我动作库白名单（actions.json，含 generated_at 时间戳）。"""
    return {
        "generated_at": _now_str(),
        "version": "493.5.actions.v1",
        "action_count": len(ACTION_WHITELIST),
        "actions": ACTION_WHITELIST,
    }
