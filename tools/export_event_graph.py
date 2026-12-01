# -*- coding: utf-8 -*-
"""186批刀1：图谱 v0.5 事件路由边构建器（零停窗 · 纯静态 AST · tools 导出面）。

定位：
  - 在 184刀3 图谱 v0 构建器（export_organ_graph / scan_organ_classes）基础上，
    新增事件路由边提取 derive_event_edges —— 静态 AST 提取
    「器官 X 订阅类型 T / 器官 Y 发射类型 T」→ 事件路由边（Y→T→X）。
  - 复用 184刀3 organ_inventory.py 模式：权威器官清单来自 scan_organ_classes，
    全部为确定性 AST 静态扫描，零运行时依赖（不调 LLM、不读运行态、不落盘）。

★事件类型口径（实测 nucleus/const.py）：
  - 事件类型定义在 nucleus/const.py 的各 *Event 枚举类中，成员值为字符串，
    例如 HeartEvent.BEAT 的成员值为点分事件名字符串（小写，如 heartbeat 事件）。
  - emit 端：器官经 self.pulse_core.emit(source_organ=..., event_type=..., ...) 发射，
    event_type 取枚举成员（如 HeartEvent.BEAT）或字符串字面量。
  - 订阅端：器官经两种方式声明订阅的事件类型：
    1) get_resonance_conditions() 返回的 event_types 列表（可为 ["*"] 通配，或枚举成员列表）；
    2) on_pulse(self, pulse) 体内 event_type = pulse.get("event_type", "") 后
       以 if event_type == XxxEvent.YYY: 分支订阅。

★不做（任务书明确）：
  - 不接消费接线（self_inspector 画像输出 / 图谱邻接查询推 187）；
  - 不接 Cortex 主链；
  - 不翻 PHASE18_SIGNALS 开关。

导出字段（edges）：emitter / event_type / subscriber（Y→T→X）。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import time
from typing import Any

import os as _os181
import sys as _sys181
_p = _os181.path.dirname(_os181.path.abspath(__file__))
while _p and not _os181.path.isfile(_os181.path.join(_p, "nucleus", "_silent_except.py")):
    _np = _os181.path.dirname(_p)
    if _np == _p:
        break
    _p = _np
if _p and _p not in _sys181.path:
    _sys181.path.insert(0, _p)
from nucleus._silent_except import silent_exc
from nucleus.cognitive.organ_inventory import scan_organ_classes
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("EventGraphExport")


def _proj_root() -> str:
    """项目根：tools/export_event_graph.py → dirname^1=tools → dirname^2=项目根。"""
    _here = os.path.abspath(__file__)
    return os.path.dirname(os.path.dirname(_here))


# =============================================================================
# 事件类型 taxonomy：从 nucleus/const.py 确定性 AST 提取 *Event 枚举
# -----------------------------------------------------------------------------
def load_event_taxonomy() -> dict[str, Any]:
    """解析 const.py 中所有 *Event 类，返回：

    {
      "member_full": { "HeartEvent.BEAT": "<事件值字符串>", ... },
      "value_to_member": { "<事件值字符串>": "HeartEvent.BEAT", ... },
      "all_values": set(...),
    }
    """
    _const = os.path.join(_proj_root(), "nucleus", "const.py")
    _out: dict[str, Any] = {"member_full": {}, "value_to_member": {}, "all_values": set()}
    if not os.path.isfile(_const):
        _module_logger.debug("[186刀1] const.py 不存在: %s", _const)
        return _out
    try:
        _src = open(_const, encoding="utf-8", errors="replace").read()
        _tree = ast.parse(_src)
    except SyntaxError as _e:
        _module_logger.debug("[186刀1] const.py 解析失败: %s", _e)
        return _out
    for _node in _tree.body:
        if not (isinstance(_node, ast.ClassDef)
                and (_node.name.endswith("Event") or _node.name == "Event")):
            continue
        for _a in _node.body:
            if not isinstance(_a, ast.Assign):
                continue
            if not (len(_a.targets) == 1 and isinstance(_a.targets[0], ast.Name)):
                continue
            if not isinstance(_a.value, ast.Constant) or not isinstance(_a.value.value, str):
                continue
            _member = _a.targets[0].id
            _value = _a.value.value
            _full = f"{_node.name}.{_member}"
            _out["member_full"][_full] = _value
            _out["value_to_member"][_value] = _full
            _out["all_values"].add(_value)
    return _out


_TAXONOMY: dict[str, Any] | None = None


def _taxonomy() -> dict[str, Any]:
    global _TAXONOMY
    if _TAXONOMY is None:
        _TAXONOMY = load_event_taxonomy()
    return _TAXONOMY


def _resolve_event_type(node: Any) -> tuple[str | None, str]:
    """将 AST 节点解析为规范化事件类型字符串。

    Returns: (canonical_string, kind)
      - kind in {"literal", "enum", "enum_unresolved", "unresolved"}
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, "literal"
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        _full = f"{node.value.id}.{node.attr}"
        _tax = _taxonomy()
        if _full in _tax["member_full"]:
            return _tax["member_full"][_full], "enum"
        return _full, "enum_unresolved"
    return None, "unresolved"


# =============================================================================
# emit / subscribe 静态提取
# -----------------------------------------------------------------------------
def _is_pulse_core_emit(call: ast.Call) -> bool:
    """判定 Call 是否为 self.pulse_core.emit / pulse_core.emit。"""
    _f = call.func
    if not isinstance(_f, ast.Attribute) or _f.attr != "emit":
        return False
    _recv = _f.value
    if isinstance(_recv, ast.Attribute) and _recv.attr == "pulse_core":
        return True
    if isinstance(_recv, ast.Name) and _recv.id == "pulse_core":
        return True
    return False


def _emit_types_of(src: str) -> tuple[set[str], int]:
    """提取模块内经 pulse_core.emit 发射的事件类型（规范化字符串集合）。

    Returns: (resolved_types:set, unresolved_count:int)
    """
    _types: set[str] = set()
    _unresolved = 0
    try:
        _tree = ast.parse(src)
    except SyntaxError as _e:
        silent_exc(_e, where="_emit_types_of", level="debug")
        return _types, _unresolved
    for _node in ast.walk(_tree):
        if not (isinstance(_node, ast.Call) and _is_pulse_core_emit(_node)):
            continue
        _et = None
        for _kw in _node.keywords:
            if _kw.arg == "event_type":
                _et = _kw.value
                break
        if _et is None and len(_node.args) >= 2:
            _et = _node.args[1]
        if _et is None:
            continue
        _canon, _kind = _resolve_event_type(_et)
        if _canon is not None:
            _types.add(_canon)
        else:
            _unresolved += 1
    return _types, _unresolved


def _subscribe_types_of(src: str) -> tuple[set[str], bool, int]:
    """提取模块内订阅的事件类型。

    来源 1：get_resonance_conditions() 返回的 event_types 列表
           （"*" => wildcard=True；枚举成员 / 字符串字面量 => 具体类型）。
    来源 2：on_pulse 体内 event_type = pulse.get("event_type"[, ""]) / pulse["event_type"]
           后 if event_type == XxxEvent.YYY: / event_type in (...) 订阅。

    Returns: (subscribed_types:set, wildcard:bool, unresolved_count:int)
    """
    _subs: set[str] = set()
    _wild = False
    _unresolved = 0
    try:
        _tree = ast.parse(src)
    except SyntaxError as _e:
        silent_exc(_e, where="_subscribe_types_of", level="debug")
        return _subs, _wild, _unresolved

    for _fn in ast.walk(_tree):
        if not isinstance(_fn, ast.FunctionDef):
            continue

        # ---- 来源 1：get_resonance_conditions ----
        if _fn.name == "get_resonance_conditions":
            for _d in ast.walk(_fn):
                if not isinstance(_d, ast.Dict):
                    continue
                for _kk, _vv in zip(_d.keys, _d.values):
                    if isinstance(_kk, ast.Constant) and _kk.value == "event_types":
                        for _elt in getattr(_vv, "elts", []):
                            if isinstance(_elt, ast.Constant) and isinstance(_elt.value, str):
                                if _elt.value == "*":
                                    _wild = True
                                else:
                                    _subs.add(_elt.value)
                            elif isinstance(_elt, ast.Attribute) and isinstance(_elt.value, ast.Name):
                                _canon, _kind = _resolve_event_type(_elt)
                                if _canon is not None:
                                    _subs.add(_canon)
                                else:
                                    _unresolved += 1

        # ---- 来源 2：on_pulse ----
        if _fn.name == "on_pulse":
            _ev_var = "event_type"
            for _a in ast.walk(_fn):
                if isinstance(_a, ast.Assign) and len(_a.targets) == 1 and isinstance(_a.targets[0], ast.Name):
                    _val = _a.value
                    if (isinstance(_val, ast.Call) and isinstance(_val.func, ast.Attribute)
                            and _val.func.attr == "get" and _val.args
                            and isinstance(_val.args[0], ast.Constant)
                            and _val.args[0].value == "event_type") or (isinstance(_val, ast.Subscript)
                          and isinstance(getattr(_val, "slice", None), ast.Constant)
                          and getattr(_val.slice, "value", None) == "event_type"):
                        _ev_var = _a.targets[0].id
            for _cmp in ast.walk(_fn):
                if (isinstance(_cmp, ast.Compare) and isinstance(_cmp.left, ast.Name)
                        and _cmp.left.id == _ev_var):
                    for _op, _c in zip(_cmp.ops, _cmp.comparators):
                        if isinstance(_op, (ast.Eq, ast.In, ast.Is)):
                            _canon, _kind = _resolve_event_type(_c)
                            if _canon is not None:
                                _subs.add(_canon)
                            else:
                                _unresolved += 1
    return _subs, _wild, _unresolved


# =============================================================================
# derive_event_edges：Y→T→X
# -----------------------------------------------------------------------------
def derive_event_edges(organs: Any = None) -> dict[str, Any]:
    """推导事件路由边（Y→T→X）。

    对每个器官模块做静态 AST 扫描：
      - 发射集 emits[Y] = {T}（self.pulse_core.emit 的 event_type）
      - 订阅集 subs[X] = {T}（get_resonance_conditions / on_pulse 判定），
        wild[X] = True 表示订阅通配 "*"（即订阅全部已发射类型）

    边规则：对每个 (Y, T) ∈ emits 且每个 X（X ≠ Y）满足 T ∈ subs[X] 或 wild[X]，
    产出边 {emitter:Y, event_type:T, subscriber:X}。

    Returns:
        {
          "edges": [ {emitter, event_type, subscriber}, ... ],  # 已排序、已去重
          "emits": {class_name: [types...]},
          "subscribes": {class_name: [types...]},
          "wildcards": [class_name...],
          "stats": {...},
        }
    """
    if organs is None:
        organs = scan_organ_classes()

    _emits: dict[str, set[str]] = {}
    _subs: dict[str, set[str]] = {}
    _wild: dict[str, bool] = {}
    _stats = {"emit_unresolved": 0, "sub_unresolved": 0, "files_scanned": 0}

    for _o in organs:
        _cls = _o["class_name"]
        _fp = os.path.join(_proj_root(), _o["file_path"])
        if not os.path.isfile(_fp):
            continue
        _stats["files_scanned"] += 1
        try:
            _src = open(_fp, encoding="utf-8", errors="replace").read()
        except OSError as _e179:
            silent_exc(_e179, where="tools/export_event_graph.py::derive_event_edges.276", level="debug")
            continue
        _et, _eu = _emit_types_of(_src)
        _st, _w, _su = _subscribe_types_of(_src)
        if _et:
            _emits[_cls] = _et
        if _st or _w:
            _subs[_cls] = _st
        _wild[_cls] = _w
        _stats["emit_unresolved"] += _eu
        _stats["sub_unresolved"] += _su

    _known_types: set[str] = set()
    for _s in _emits.values():
        _known_types |= _s
    for _s in _subs.values():
        _known_types |= _s

    _edges: dict[tuple, dict] = {}
    # ★227批注记：wildcards 列出订阅通配 "*" 的器官（例：PulseBloodVessel 订阅 ["*"]）。
    #   此为"系统总线观察者（活跃追踪）"设计，非噪音——217 批投影剔除 wildcard 边进入 E_proj 是对的，
    #   但"剔除出边集"≠"接收面异常"；不得为降噪移除该通配订阅（详见 烛微227批前置分析 §2）。
    _wildcards = [c for c, w in _wild.items() if w]
    for _emitter, _ts in _emits.items():
        for _t in _ts:
            for _subscriber, _st in _subs.items():
                if _subscriber == _emitter:
                    continue  # 事件路由为跨器官 Y→T→X，排除自环
                if _t in _st or _wild.get(_subscriber, False):
                    _k = (_emitter, _t, _subscriber)
                    _edges[_k] = {"emitter": _emitter, "event_type": _t, "subscriber": _subscriber}

    _edge_list = sorted(_edges.values(), key=lambda e: (e["emitter"], e["event_type"], e["subscriber"]))
    return {
        "edges": _edge_list,
        "emits": {c: sorted(s) for c, s in sorted(_emits.items())},
        "subscribes": {c: sorted(s) for c, s in sorted(_subs.items())},
        "wildcards": sorted(_wildcards),
        "stats": _stats,
    }


def _wire_event_traffic(edges: list[dict], publish_count: dict[str, int] | None) -> list[dict]:
    """将运行态事件流量发布计数接入事件图谱边（第二根接线刀）。

    Args:
        edges: derive_event_edges 产出的边表。
        publish_count: InfoField._event_publish_count（event_type->发布次数）；
            None 表示未接入（纯静态现状，零行为变化）。
    Returns:
        边表（接入后每个 edge 增加 publish_count 字段；未接入时原样返回）。
    """
    if not publish_count:
        return edges
    _out = []
    for _e in edges:
        _ne = dict(_e)
        _ne["publish_count"] = publish_count.get(_e.get("event_type"))
        _out.append(_ne)
    return _out


def derive_import_edges() -> "list[dict[str, Any]]":
    """★第300批刀10：类间图粗粒度（事件图 ∪ import）——提取**文件级**跨模块 import 边。

    ★放弃方法级跨类推断：方法级推断会产生「看起来精确其实错」的边（同名方法、
    动态分发、继承重写、字符串反射均会误判），故类间图只取**文件级 import**
    这一粗粒度证据，与事件路由边（organ 级 emitter/subscriber）并集构成类间图。

    ★零行为变更：本函数只**新增** ``import_edges`` 字段，**不并入既有 edges**，
    故 ``edge_count`` / ``struct_hash`` 语义不变（既有 92/145 基线不受影响）。

    纯只读：AST 解析 organs/ 下源码，不落盘、不改状态。
    """
    import ast as _ast
    try:
        import io as _io
    except Exception as _e179:  # pragma: no cover
        silent_exc(_e179, where="tools/export_event_graph.py::derive_import_edges.353", level="debug")
        _io = None
    _edges: "list[dict[str, Any]]" = []
    _seen: "set[tuple[str, str]]" = set()
    _organs_dir = os.path.join(_proj_root(), "organs")
    if not os.path.isdir(_organs_dir) or _io is None:
        return _edges
    _ROOTS = ("organs", "nucleus", "functions", "base", "utils")
    for _dp, _dns, _fns in os.walk(_organs_dir):
        if "__pycache__" in _dp or ".bak" in _dp:
            continue
        for _fn in _fns:
            if not _fn.endswith(".py"):
                continue
            _fp = os.path.join(_dp, _fn)
            try:
                _tree = _ast.parse(_io.open(_fp, encoding="utf-8", errors="ignore").read())
            except Exception as e:
                silent_exc(e, where="tools.export_event_graph::derive_import_edges parse", level="debug")
                continue
            _cls = _fn[:-3]
            for _n in _ast.walk(_tree):
                _mods: "list[str]" = []
                if isinstance(_n, _ast.ImportFrom) and _n.module:
                    _mods.append(_n.module)
                elif isinstance(_n, _ast.Import):
                    _mods.extend(_a.name for _a in _n.names if _a.name)
                for _m in _mods:
                    _root = _m.split(".")[0]
                    if _root in _ROOTS:
                        _key = (_cls, _root)
                        if _key not in _seen:
                            _seen.add(_key)
                            _edges.append({"emitter": _cls, "imports": _m,
                                           "edge_source": "import", "via": _fn})
    return _edges


def export_event_graph(organs: Any = None, as_json: bool = False, runtime_event_publish_count: dict[str, int] | None = None) -> Any:
    """导出事件路由图谱 v0.5（事件路由边表）。

    ★第300批刀10：返回值新增 ``import_edges`` / ``import_edge_count`` 两个字段
    （类间图粗粒度 = 事件图 ∪ import），**不并入既有 edges**，零行为变更。

    Args:
        organs: 可选运行时实例映射（v0.5 以 AST 清单为准，预留扩展）。
        as_json: True 返回 JSON 字符串。

    Returns:
        dict：{version, description, organ_count, event_type_count, edge_count,
              edges, import_edges, import_edge_count, emits, subscribes,
              wildcards, stats}
    不落盘、不改状态。
    """
    _rows = scan_organ_classes() if organs is None else organs
    _res = derive_event_edges(_rows)
    # ★第300批刀10：类间图粗粒度（事件图 ∪ import）——新字段，不并入 edges（零行为变更）
    try:
        _import_edges = derive_import_edges()
    except Exception as _ie300:
        silent_exc(_ie300, where="tools.export_event_graph::export_event_graph import_edges", level="debug")
        _import_edges = []
    _payload = {
        "version": "v0.5",
        "description": "事件路由边 Y→T→X：器官 Y 发射事件类型 T，器官 X 订阅类型 T（纯静态 AST 提取）",
        "organ_count": len(_rows),
        "event_type_count": len({t for s in _res["emits"].values() for t in s}
                                | {t for s in _res["subscribes"].values() for t in s}),
        "edge_count": len(_res["edges"]),
        "edges": _wire_event_traffic(_res["edges"], runtime_event_publish_count),
        "import_edges": _import_edges,
        "import_edge_count": len(_import_edges),
        "emits": _res["emits"],
        "subscribes": _res["subscribes"],
        "wildcards": _res["wildcards"],
        "stats": {**_res["stats"], "event_traffic_wired": bool(runtime_event_publish_count)},
    }
    if as_json:
        return json.dumps(_payload, ensure_ascii=False, indent=2)
    return _payload


# =============================================================================
# ★282批刀1：落盘缓存 + 只读缓存（图谱四步第一步）
# -----------------------------------------------------------------------------
GRAPH_CACHE_DIR_NAME = "data/graphs"
_GRAPH_CACHE_RETENTION = 7  # 滚动保留 7 份 dated 文件（遵 276 教训，防新档案堆积）


def _graph_cache_dir(project_root: str | None = None) -> str:
    return os.path.join(project_root or _proj_root(), GRAPH_CACHE_DIR_NAME)


def _struct_hash(payload: dict[str, Any]) -> str:
    """对 edges 做确定性哈希，作为结构指纹（edges 变化即视为结构变化）。"""
    try:
        _ser = json.dumps(payload.get("edges") or [], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(_ser.encode("utf-8")).hexdigest()[:16]
    except Exception as e:
        silent_exc(e, where="tools.export_event_graph::_struct_hash", level="debug")
        return ""


def save_event_graph_cache(payload: dict[str, Any] | None = None,
                           cache_dir: str | None = None) -> str | None:
    """刀1：把图谱写盘到 event_graph.json（最新）+ event_graph_YYYYMMDD.json（滚动保留7份）。

    文件格式：{schema_version, struct_hash, generated_at, edge_count, nodes, edges, ...}。
    返回最新文件路径；失败返回 None（silent_exc 记录，不阻断调度）。
    """
    try:
        if payload is None:
            payload = export_event_graph()
        _dir = cache_dir or _graph_cache_dir()
        os.makedirs(_dir, exist_ok=True)
        _now = time.strftime("%Y%m%d")
        _iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        _out = dict(payload)
        _out["schema_version"] = 1
        _out["struct_hash"] = _struct_hash(_out)
        _out["generated_at"] = _iso
        _out["edge_count"] = len(_out.get("edges") or [])
        _out["nodes"] = sorted(set(
            [e.get("emitter") for e in _out.get("edges", []) if e.get("emitter")]
            + [e.get("subscriber") for e in _out.get("edges", []) if e.get("subscriber")]))
        _main = os.path.join(_dir, "event_graph.json")
        _dated = os.path.join(_dir, "event_graph_%s.json" % _now)
        _txt = json.dumps(_out, ensure_ascii=False, indent=2)
        for _p in (_dated, _main):
            with open(_p, "w", encoding="utf-8") as _f:
                _f.write(_txt)
        _dated_files = sorted(
            [os.path.join(_dir, f) for f in os.listdir(_dir)
             if f.startswith("event_graph_") and f.endswith(".json")
             and f != "event_graph.json"])
        for _old in _dated_files[:-_GRAPH_CACHE_RETENTION]:
            try:
                os.remove(_old)
            except OSError as _re:
                silent_exc(_re, where="tools.export_event_graph::save_event_graph_cache:滚动清理", level="debug")
        return _main
    except Exception as e:
        silent_exc(e, where="tools.export_event_graph::save_event_graph_cache", level="debug")
        return None


def load_event_graph_cache(cache_dir: str | None = None) -> dict[str, Any] | None:
    """刀1：只读 event_graph.json 缓存；不存在/损坏返回 None（绝不现扫全仓源码）。"""
    try:
        _dir = cache_dir or _graph_cache_dir()
        _main = os.path.join(_dir, "event_graph.json")
        if not os.path.isfile(_main):
            return None
        with open(_main, encoding="utf-8") as _f:
            return json.load(_f)
    except Exception as e:
        silent_exc(e, where="tools.export_event_graph::load_event_graph_cache", level="debug")
        return None


if __name__ == "__main__":
    print(export_event_graph(as_json=True))
