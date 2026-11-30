# -*- coding: utf-8 -*-
"""402 刀1：事件字典生成器（L2 语义软着陆 · 只落台账不阻断热路径）。

背景
----
洞鉴 400 + 烛微 401：`nucleus/const.py` 里有 200+ 条事件常量，但**没有 schema**、
没有 payload 形状、没有 producers/consumers。发方 misspelling 一个 key，
收方永远收不到，且没有任何机制会报错。

本工具的产出
------------
`data/contracts/event_dictionary.json`：每个事件一条记录，含
  class / version / payload / producers / consumers / required_keys

★T0 实测修正（票面数字与本机不符，详见交付报告偏差清单）
--------------------------------------------------------
  · 票面「223 条事件」= 189 条**字面量**事件常量 + 34 条非事件枚举
    （PulseLayer/ViewMode/OrganStatus/ErrorCode/LogLevel/PulseIntent）。
    189 之外还有 16 条 `Event` 注册表的**类引用别名**（`HEART_BEAT = HeartEvent.BEAT`），
    故真实事件常量条目 205 条 / **唯一值 185 个**。
  · 票面「4 组重复」只对**字面量层面**成立（189 - 185 = 4：`chat.message`
    /`curiosity.tick`/`digest.knowledge`/`inference.result`）。把 16 条别名计入后
    重复组变成 19 组，其中 **17 组是注册表刻意复用**（注释明写"单一事实来源，
    不重复定义值"），**真撞车只有 2 组**：`inference.result`、
    `controller.search_stage_completed`（三源）。
  · 票面「223 - 85 = 138 未发」= 实测 **110 已发 / 75 未发**；且三类里的
    「仅测试发」在本项目是**空集**（tests 只用 `ping`/`demo.*` 等虚构事件名）。
  · 票面「register_condition 反向补 consumers」**会漏掉全部器官订阅** ——
    器官走 `get_resonance_conditions()`（main.py 遍历批量注册），
    直调 `register_condition` 的只有 15 处对话/UI 模块 ⇒ 本工具**双源合并**。

只读设计
--------
本模块**不进热路径**：不被 main / organs / nucleus 生产代码 import，
只由 `tools` 侧与测试调用。生成失败不影响框架运行。
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

SCHEMA = "event_dictionary/402.v1"

#: 目录级排除（★只排"结构性"目录，不按业务名排 —— 见 401 批教训）
_SKIP_DIR_NAMES = frozenset({
    "__pycache__", "node_modules", "venv", ".venv", "site-packages",
    ".git", ".release-tmp", ".tmp_backup", ".pytest_tmp", "code_backups",
    "docker_build_ctx",
})

#: ★文件级排除：备份文件是**平铺在目录里**的（`.bak_batch347_X.py`），
#:   只靠目录名过滤会漏 —— T0 第一版探针就被它污染过。
_SKIP_FILE_PREFIX = (".bak", "tmp_", "~$")

#: 事件发射入口 → 事件实参在第几个位置参数
_EMIT_EVENT_POS = {
    "_emit": 0,
    "tap_publish": 0,
    "emit_event": 0,
    "publish": 0,
    "emit": 0,
    # ★493.162 刀1：`_emit_consent(event_type, payload, priority)` 的第 0 参是事件
    #   （`PatchManager.py:85` 定义；`:4639` PROPOSE / `:5000` DECIDE 调用）。
    #   不补这条 ⇒ consent.propose / consent.decide 必被判 orphan（假孤儿）。
    "_emit_consent": 0,
}

#: 器官名形态：`core.emit("耳朵", Event.X)` 的第一实参是**器官**不是事件。
_ORGAN_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{1,8}$")

#: never_emitted 三分类的注释线索
_RESERVED_HINTS = ("预留", "预埋", "待接线", "待接入", "拟接线", "协议未启用", "PHASE")

# ★402 刀4：配置驱动的定时发射通道（静态扫描的最大假阳性来源）
#   config.py 的该表由 TimeCore 按 interval 发射，事件名以 `task["event_type"]`
#   下标形态进 emit，静态无法归属 ⇒ 必须单独读表，否则会把在发的事件判成零发射。
_SCHEDULE_TABLE = "TIMECORE_SCHEDULE_CONFIG"
_SCHEDULE_PRODUCER = "TimeCore"

# ★402 刀4：人工核实过的例外。静态分析看不见的两条通道 + 已退役件，
#   逐条带证据留痕（行号会漂，故证据写"文件+特征串"不写死行号）。
#   verdict:
#     emitted_dynamic —— 确实在发，只是事件名经变量/字典间接进 emit ⇒ 计 producers
#     retired        —— 订阅方已知不加载（幽灵监听）⇒ 归 deprecated
#     broken_route   —— 真零发射，且已定位根因 ⇒ 留 orphan_consumer 带 root_cause
#   键写 `Class.MEMBER` 引用名（事件字符串门禁禁裸点分字面量），运行时解析成事件值。
_MANUAL_REVIEW = {
    "MediaEvent.IMAGE_DETECTED": (
        "emitted_dynamic",
        "PulseFileDigester._handle_media_file: `event_map` 字典取值后以 "
        "`event_type=specific_event` 进 emit，事件名经变量间接",
    ),
    "MediaEvent.AUDIO_DETECTED": ("emitted_dynamic", "同上 event_map 通道"),
    "MediaEvent.VIDEO_DETECTED": ("emitted_dynamic", "同上 event_map 通道"),
    "MediaEvent.UNKNOWN": (
        "emitted_dynamic",
        "`event_map.get(media_type, MediaEvent.UNKNOWN)` 的缺省值，同一通道",
    ),
    "HandsEvent.EXECUTE": (
        "broken_route",
        "PulseCortex._route_by_intent 首行 `route_target = self._intent_routes"
        ".get(intent, ...)  # noqa: F841` —— 算完从不使用，方法后续走硬编码分支；"
        "config.INTENT_ROUTES 里 \"代码\"/\"规划\" 都指向本事件 ⇒ 意图路由是断头路",
    ),
    "EyeEvent.SEARCH": (
        "broken_route",
        "同 hands.execute 的断头路；config.INTENT_ROUTES 里 \"知识\" 指向本事件",
    ),
    "InferenceEngineEvent.EXECUTE": (
        "retired",
        "nucleus/organ_loader.py 注释：跳过自动加载以消除「订阅了 inference.execute "
        "却无人发射」的幽灵监听 ⇒ 订阅方根本不加载",
    ),
}
_DEPRECATED_HINTS = ("废弃", "已摘除", "死常量", "不再使用", "已移除", "笔误遗留")


# ============================ 基础设施 ============================

def iter_py(root: str, *, include_tests: bool = False,
            include_tmp: bool = False):
    """遍历生产面 .py（默认排除 tests/tmp 与一切备份件）。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d not in _SKIP_DIR_NAMES]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            if any(fn.startswith(p) for p in _SKIP_FILE_PREFIX):
                continue
            fp = os.path.join(dirpath, fn)
            rel = os.path.relpath(fp, root).replace("\\", "/")
            if not include_tests and rel.startswith("tests/"):
                continue
            if not include_tmp and rel.startswith("tmp/"):
                continue
            yield rel, fp


def _read(fp: str) -> str:
    return io.open(fp, encoding="utf-8", errors="replace").read()


#: ★AST 解析缓存。本工具要跑三遍全库（发射面 / 订阅面 / tests 面），
#:   而 `ast.parse` 是绝对大头（实测 13s → 5s，见交付报告）。
#:   键用 `(root, rel)`：同一进程内跨用例复用不会串味（root 不同即隔离）。
_TREE_CACHE: dict = {}


def clear_tree_cache() -> None:
    _TREE_CACHE.clear()


def _parse_cached(root: str, rel: str, fp: str):
    key = (root, rel)
    if key in _TREE_CACHE:
        return _TREE_CACHE[key]
    tree = _parse(rel, fp)
    _TREE_CACHE[key] = tree
    return tree


def _parse(rel: str, fp: str):
    try:
        return ast.parse(_read(fp), filename=fp)
    except SyntaxError as _e:
        silent_exc(_e, where="m402_build_event_dictionary._parse:%s" % rel, level="debug")
        return None


# ============================ 1) 常量表 ============================

def collect_constants(root: str) -> dict:
    """从 `nucleus/const.py` 抽出全部 `*Event` 类常量。

    Returns: {
      "entries": [{"class","name","value","lineno","resolve_from"}],
      "non_event_classes": {类名: 条数},     # ★票面 223 的水分就在这
      "const_lines": [...],
    }
    """
    fp = os.path.join(root, "nucleus", "const.py")
    src = _read(fp)
    tree = ast.parse(src, filename=fp)
    lines = src.splitlines()

    per_class = {}          # cls -> [(name, value_or_None, lineno, ref)]
    non_event = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        items = []
        n_str = 0
        for b in node.body:
            if not (isinstance(b, ast.Assign) and len(b.targets) == 1
                    and isinstance(b.targets[0], ast.Name)):
                continue
            tgt = b.targets[0].id
            v = b.value
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                items.append((tgt, v.value, b.lineno, ""))
                n_str += 1
            elif isinstance(v, ast.Attribute):
                items.append((tgt, None, b.lineno, ast.unparse(v)))
        if node.name.endswith("Event"):
            per_class[node.name] = items
        elif n_str:
            non_event[node.name] = n_str

    # 解析类引用（`HEART_BEAT = HeartEvent.BEAT`）
    flat = {}
    for cls, items in per_class.items():
        for nm, val, ln, ref in items:
            if val is not None:
                flat["%s.%s" % (cls, nm)] = val

    entries = []
    for cls, items in per_class.items():
        for nm, val, ln, ref in items:
            if val is None:
                val = flat.get(ref)
            entries.append({
                "class": cls,
                "name": nm,
                "value": val,
                "lineno": ln,
                "resolve_from": ref,
                "comment": _near_comment(lines, ln),
            })
    return {"entries": entries, "non_event_classes": non_event,
            "const_lines": lines}


def _near_comment(lines, lineno: int) -> str:
    """取定义行**紧邻**上方的连续注释块（用于判预留/废弃）。

    ★402 刀4 修正：原实现固定回看 3 行再过滤注释行，会**跨越类边界** ——
    `nucleus/const.py:400` 的 `EyeEvent.SEARCH` 因此吃到了上一个类 `DecisionEvent`
    的「RESULT 已摘除…确认死常量」注释，被判成废弃件（实际是意图路由断头路）。
    改为遇空行/非注释行即停，取到的必然是**本定义专属**的注释。
    """
    try:
        out = []
        i = lineno - 2                     # lineno 是 1-based；本行自身不算
        while i >= 0:
            s = lines[i].strip()
            if not s or not s.startswith("#"):
                break
            out.append(s)
            i -= 1
        return "\n".join(reversed(out))
    except (IndexError, TypeError) as exc:
        silent_exc(exc, where="m402_build_event_dictionary._near_comment:%s" % lineno,
                   level="debug")
        return ""


# ============================ 2) 发射面 ============================

def _event_arg_index(func) -> int:
    """判定事件实参位置。

    ★这是本工具最易错的一处：`PulseCore.emit(source_organ, event_type, ...)`
      的事件在**第二**个位置参数，而器官内部 `self._emit(event_type, ...)`
      在第一。用正则统一抓第一实参，会把 86 处 `core.emit("耳朵", Event.X)`
      全部算成"未发射"（T0 实测：错判 84 → 真值更低）。
    """
    attr = getattr(func, "attr", None)
    if attr == "emit":
        recv = getattr(func.value, "id", "") if isinstance(func, ast.Attribute) else ""
        if recv in ("self", "cls", ""):
            return 0
        return 1        # core.emit / _pc.emit / backend.emit —— 器官在前
    return _EMIT_EVENT_POS.get(attr or "", 0)


#: ★493.162 刀1：`from X import Y as Z` 的**别名**收集表。
#:   根因：`_emit_consent(_CE405p.PROPOSE, ...)`（PatchManager:4639）解出 ref 是
#:   `_CE405p.PROPOSE`，而 `ref_to_value` 键是 `ConsentEvent.PROPOSE` ⇒ 映射失败
#:   ⇒ producers 为空 ⇒ consent.propose/decide 被判 orphan（假孤儿）。
_IMPORT_ALIASES = {}


def _collect_import_aliases(tree) -> None:
    """收集一个模块的 `import ... as ...` 别名（供 _const_ref 归一）。

    ★493.162 返工刀4：**每次调用先清空**。原实现只 `setdefault` 从不清空，
    别名表会在 os.walk 的文件间累积 ⇒ 若 A 文件 `import const as _c`、
    B 文件 `import config as _c`，B 的 `_c.X` 会被解成 `const.X`（结果依赖遍历顺序）。
    实测当前仓库 ref 命中冲突别名 0 次（改前/改后字典一致），但必须堵住。
    """
    _IMPORT_ALIASES.clear()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                if a.asname and a.name:
                    _IMPORT_ALIASES.setdefault(a.asname, a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.asname and a.name:
                    _IMPORT_ALIASES.setdefault(a.asname, a.name.split(".")[-1])


def _const_ref(node) -> str | None:
    """把 `Event.X` / `HeartEvent.BEAT` 还原成 (类, 名) 字符串键。"""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        _cls = _IMPORT_ALIASES.get(node.value.id, node.value.id)
        return "%s.%s" % (_cls, node.attr)
    return None


def _const_ref_multi(node) -> list:
    """★493.163 刀1：右值 → 事件引用列表（只有常量引用/三元两侧才算）。

    `PulseProprioception:415` 的真实形态是**三元**：
        `_ev = SystemEvent.DEVICE_ATTACHED if _on else SystemEvent.DEVICE_DETACHED`
        `self._emit(_ev, {...})`
    两侧都是常量引用 ⇒ 两条事件都记 producer；`ast.Name`/`ast.Call`/`ast.Subscript`
    一律返回空（只追 1 层，不跨函数、不猜下标）。
    """
    if isinstance(node, ast.IfExp):
        _out = []
        for _side in (node.body, node.orelse):
            _r = _const_ref(_side)
            if _r:
                _out.append(_r)
        return _out
    _r = _const_ref(node)
    return [_r] if _r else []


def _collect_scope_assigns(func_node) -> dict:
    """★493.163 刀1：收集**单个函数作用域**内的 `name -> 右值节点`。

    - 只记 `ast.Name` 单目标（`a, b = ...` / 属性赋值不记）；
    - 不下钻嵌套函数/类/lambda（作用域隔离，函数退出即失效）；
    - 同函数多次赋值以**最后一次**为准（按源码 `(lineno, col_offset)` 升序重放）。
    """
    _rows = []
    _stack = list(func_node.body)
    while _stack:
        _n = _stack.pop()
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(_n, ast.Assign) and len(_n.targets) == 1 \
                and isinstance(_n.targets[0], ast.Name):
            _rows.append((_n.lineno, _n.col_offset,
                          _n.targets[0].id, _n.value))
        _stack.extend(ast.iter_child_nodes(_n))
    # ★493.164 刀3：原实现直接用 `_stack.pop()` 的遍历顺序写入，那是**后序**
    #   （与源码顺序相反），注释声称的「后赋值覆盖前写」实际是**反向覆盖** ——
    #   同函数里 `if/else` 各赋一次 `_ev` 时会取错分支。改为按源码顺序升序重放。
    _rows.sort(key=lambda _r: (_r[0], _r[1]))
    return {_name: _val for _, _, _name, _val in _rows}


def _iter_calls_with_scope(tree):
    """★493.163 刀1：DFS 产出 `(call_node, 当前函数赋值表)`。

    模块级调用拿到空表；进入函数换成该函数的表；嵌套函数各用各的表
    （这样「函数 A 赋值、函数 B 使用」天然不会串）。
    """
    _out = []

    def _walk(node, tbl):
        for _ch in ast.iter_child_nodes(node):
            if isinstance(_ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _walk(_ch, _collect_scope_assigns(_ch))
                continue
            if isinstance(_ch, ast.Call):
                _out.append((_ch, tbl))
            _walk(_ch, tbl)

    _walk(tree, {})
    return _out



def _dict_keys(node) -> list | None:
    if isinstance(node, ast.Dict):
        out = []
        for k in node.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                out.append(k.value)
        return out
    return None


def scan_emits(root: str) -> dict:
    """扫生产面全部发射调用，返回 {事件值: {...}}。

    ★T0 第三处修正：事件实参可能是**关键字**而非位置 ——
      `self.pulse_core.emit(source_organ=..., event_type=ChatEvent.X, payload={...})`
      全库 68 处。只处理位置参数会把 `chat.user_presence_detected` 这类
      明明在发的件判成"零发射"（实测一度把契约断裂虚报成 73 个）。
      ⇒ 优先取关键字，其次位置参数。
    """
    out = defaultdict(lambda: {"producers": [], "payload_keys": [],
                               "dynamic_payload": 0, "sites": 0})
    unknown = Counter()
    _KW_EVENT = ("event_type", "name", "event")

    for rel, fp in iter_py(root):
        if rel == "nucleus/const.py":
            continue
        tree = _parse_cached(root, rel, fp)
        if tree is None:
            continue
        _collect_import_aliases(tree)   # ★493.162：先收别名再扫 emit
        # ★493.163 刀1：改带作用域的遍历 —— 每个 Call 自带其所在函数的赋值表
        for node, _scope_tbl in _iter_calls_with_scope(tree):
            if not isinstance(node, ast.Call):
                continue
            attr = getattr(node.func, "attr", None)
            fname = getattr(node.func, "id", None)
            if attr not in _EMIT_EVENT_POS and fname not in _EMIT_EVENT_POS:
                continue

            # ---- ① 关键字形态优先 ----
            arg = None
            payload_node = None
            for kw in node.keywords:
                if kw.arg in _KW_EVENT and arg is None:
                    arg = kw.value
                if kw.arg == "payload":
                    payload_node = kw.value
            # ---- ② 位置形态兜底 ----
            if arg is None:
                idx = _event_arg_index(node.func)
                if len(node.args) <= idx:
                    unknown["no_event_arg"] += 1
                    continue
                arg = node.args[idx]
                pidx = idx + 1
                if payload_node is None and len(node.args) > pidx:
                    payload_node = node.args[pidx]

            # ★493.162 刀1（续）：**dict 字面量承载事件**形态
            #   `field.publish({"event_type": SystemEvent.TIME_TICK, ...})`
            #   （TimeCore._broadcast:305）—— 事件在 dict 的 event_type 键里，
            #   不在实参位置 ⇒ `_const_ref(arg)` 看不到 ⇒ time.tick 假孤儿。
            if isinstance(arg, ast.Dict):
                for _dk, _dv in zip(arg.keys, arg.values):
                    if isinstance(_dk, ast.Constant) and str(_dk.value) in _KW_EVENT:
                        arg = _dv
                        break
            # ★493.163 刀1：**同函数局部变量承载**形态
            #   `_ev = SystemEvent.DEVICE_ATTACHED if _on else SystemEvent.DEVICE_DETACHED`
            #   `self._emit(_ev, {...})`（PulseProprioception:415-416）
            #   只追 1 层：右值仍是 Name / Call / Subscript ⇒ 不追，照旧计入 unknown。
            _refs: list = []
            literal = None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                literal = arg.value
            else:
                _r = _const_ref(arg)
                if _r is not None:
                    _refs = [_r]
                elif isinstance(arg, ast.Name) and arg.id in _scope_tbl:
                    _refs = _const_ref_multi(_scope_tbl[arg.id])
                if not _refs and not literal:
                    unknown["dynamic_event(%s)" % type(arg).__name__] += 1
                    continue
            _keys_list = [("LIT", literal)] if literal else [("REF", _r) for _r in _refs]

            keys = _dict_keys(payload_node) if payload_node is not None else None
            for key in _keys_list:
                if payload_node is not None and keys is None \
                        and not isinstance(payload_node, ast.Constant):
                    out[key]["dynamic_payload"] += 1
                out[key]["producers"].append(rel)
                out[key]["sites"] += 1
                if keys:
                    out[key]["payload_keys"].extend(keys)
    return {"by_key": out, "unknown": unknown}


# ============================ 3) 订阅面 ============================

def scan_consumers(root: str) -> dict:
    """双源收集 consumers。

    源 A：器官 `get_resonance_conditions()` 里声明的事件（main.py 遍历批量注册）
    源 B：直接 `register_condition(event_types=[...])` 调用（对话/UI 模块）
    """
    by_key = defaultdict(list)

    for rel, fp in iter_py(root):
        if rel == "nucleus/const.py":
            continue
        tree = _parse_cached(root, rel, fp)
        if tree is None:
            continue
        for node in ast.walk(tree):
            # ---- 源 A：器官订阅声明 ----
            if isinstance(node, ast.FunctionDef) and node.name == "get_resonance_conditions":
                organ = _organ_of_class(tree, node)
                for sub in ast.walk(node):
                    ref = _const_ref(sub)
                    if ref:
                        by_key[("REF", ref)].append(organ or rel)
                    elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        v = sub.value
                        if v == "*" or v.endswith(".*"):
                            by_key[("PAT", v)].append(organ or rel)
                        elif "." in v and not v.startswith(("/", "data", "nucleus")):
                            by_key[("LIT", v)].append(organ or rel)
            # ---- 源 B：直接注册 ----
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "register_condition":
                for kw in node.keywords:
                    if kw.arg != "event_types":
                        continue
                    if not isinstance(kw.value, (ast.List, ast.Tuple)):
                        continue
                    for e in kw.value.elts:
                        ref = _const_ref(e)
                        if ref:
                            by_key[("REF", ref)].append(rel)
                        elif isinstance(e, ast.Constant) and isinstance(e.value, str):
                            v = e.value
                            if v == "*" or v.endswith(".*"):
                                by_key[("PAT", v)].append(rel)
                            else:
                                by_key[("LIT", v)].append(rel)
    return by_key


def scan_schedule_table(root: str, ref_to_value: dict) -> dict:
    """读 config.py 的 TIMECORE_SCHEDULE_CONFIG -> {事件值: 任务名}。

    ★第三源。前两源（AST 扫 `.emit(...)`、扫订阅声明）都看不见这张表：
    表里存的是 `event_type` 字段，发射侧写 `self._emit(task_info["event_type"], ...)`，
    事件实参是下标取值，静态扫描只能归入 dynamic 盲区。
    不读这张表就会把**已在定时发射**的事件误报成「有订阅却零发射」。
    """
    fp = os.path.join(root, "config.py")
    if not os.path.isfile(fp):
        return {}
    tree = _parse_cached(root, "config.py", fp)
    if tree is None:
        return {}

    target = None
    for st in tree.body:
        if (isinstance(st, ast.Assign) and len(st.targets) == 1
                and isinstance(st.targets[0], ast.Name)
                and st.targets[0].id == _SCHEDULE_TABLE):
            target = st.value
            break
    if not isinstance(target, ast.Dict):
        return {}

    out = {}
    for k, v in zip(target.keys, target.values):
        if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
            continue
        if not isinstance(v, ast.Dict):
            continue
        ev = None
        for kk, vv in zip(v.keys, v.values):
            if not (isinstance(kk, ast.Constant) and kk.value == "event_type"):
                continue
            if isinstance(vv, ast.Constant) and isinstance(vv.value, str):
                ev = vv.value
            else:
                ref = _const_ref(vv)
                ev = ref_to_value.get(ref) if ref else None
        if ev:
            out[ev] = k.value
    return out


def _organ_of_class(tree, fn) -> str | None:
    """找该函数所属类的**类名**（consumers 的稳定唯一标识）。

    ★T0 实测：全库 consumers 里没有一个是中文 `organ_name` 字面量 ——
      器官的 `organ_name` 都在 `__init__` 或 mixin 里赋值，不是类体字面量。
      早期版本优先取类体 `organ_name` 字面量，会让迷你工程返回 `'心脏'`、
      真实工程返回 `PulseHeart`，两套口径不一致。统一为**类名优先**：
      类名唯一、跨批次稳定、可直接 grep 到文件；显示名不进 consumers 键。
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and fn in node.body:
            return node.name
    return None


# ============================ 3.5) 入站接口事件 ============================

def _iter_ifs_in_scope(func_node):
    """产出函数体内（**不递归**进嵌套 def/lambda/class）的全部 `ast.If`。"""
    _out = []
    _stack = list(func_node.body)
    while _stack:
        _n = _stack.pop()
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(_n, ast.If):
            _out.append(_n)
        _stack.extend(ast.iter_child_nodes(_n))
    return _out


def _collect_inbound_events(root: str, stats: dict | None = None) -> dict:
    """★493.164 刀1：器官 `on_pulse` 的 dispatch 分支 = 入站接口事件（接收声明）。

    判据全部机械，不认任何事件名白名单：
      · 函数名**恰为** `on_pulse`（本批不认 `on_event`/`handle_event` 等别名）；
      · 不递归进嵌套 `FunctionDef`/`Lambda`/`ClassDef`；
      · `if <Name "event_type"> == <comparator>`（`elif` 是嵌套 If，天然覆盖）；
      · comparator：`ast.Attribute` → 用 `nucleus/const.py` 真实常量表解析成事件值；
        字符串字面量直接用；其余（Name/Call/Subscript）记入 `stats["unresolved"]`
        （带 `file:line`），**不猜**。

    Returns:
        {事件值: ["rel:lineno", ...]}（同一事件多处 dispatch 证据全收）
    """
    if stats is None:
        stats = {}
    stats.setdefault("parse_skip", [])
    stats.setdefault("unresolved", [])
    stats.setdefault("files_scanned", 0)
    try:
        _refmap = {"%s.%s" % (_e["class"], _e["name"]): _e["value"]
                   for _e in collect_constants(root)["entries"] if _e["value"]}
    except Exception as _e:
        # 常量表拿不到 ⇒ 只能认字符串字面量，Attribute 一律进 unresolved（不猜）
        silent_exc(_e, where="m402._collect_inbound_events:const_table", level="warning")
        _refmap = {}
    out: dict = {}
    for rel, fp in iter_py(root):
        tree = _parse_cached(root, rel, fp)
        if tree is None:
            stats["parse_skip"].append(rel)
            continue
        stats["files_scanned"] += 1
        _collect_import_aliases(tree)
        for _fn in ast.walk(tree):
            if not isinstance(_fn, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    or _fn.name != "on_pulse":
                continue
            for _if in _iter_ifs_in_scope(_fn):
                _t = _if.test
                if not (isinstance(_t, ast.Compare)
                        and isinstance(_t.left, ast.Name)
                        and _t.left.id == "event_type"):
                    continue
                for _cmp, _op in zip(_t.comparators, _t.ops):
                    if not isinstance(_op, ast.Eq):
                        continue
                    _val = None
                    if isinstance(_cmp, ast.Constant) and isinstance(_cmp.value, str):
                        _val = _cmp.value
                    else:
                        _ref = _const_ref(_cmp)
                        if _ref is not None:
                            _val = _refmap.get(_ref)
                    if not _val:
                        stats["unresolved"].append("%s:%d" % (rel, _if.lineno))
                        continue
                    _sites = out.setdefault(_val, [])
                    _site = "%s:%d" % (rel, _if.lineno)
                    if _site not in _sites:
                        _sites.append(_site)
    return {_k: sorted(_v) for _k, _v in sorted(out.items())}


def _iter_returns_in_scope(func_node):
    """产出函数体内（**不递归**进嵌套 def/lambda/class）的全部 `ast.Return`。"""
    _out = []
    _stack = list(func_node.body)
    while _stack:
        _n = _stack.pop()
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(_n, ast.Return):
            _out.append(_n)
        _stack.extend(ast.iter_child_nodes(_n))
    return _out


def _collect_inbound_candidates(root: str, events, dispatch: dict | None = None) -> dict:
    """★493.164 刀2：给入站事件找**机械的候选生产方**（不做语义判断）。

    三条机械规则（都不含事件名白名单）：
      A. 全仓方法名 == 事件末段（`def allocate` ↔ `device.allocate`）；
      B. 事件末段 `X` 的近名方法（`X_*` / `_X` / `on_X`），**只在该事件的 dispatch 文件内**
         （避免 `search_web` 这类跨器官噪声）；
      C. 某函数 `return {"event_type": X, ...}` —— 跨函数返回动作 dict 的**真实动态发射源**。

    找不到 ⇒ `[]`（报告里判为外部入口，不许猜）。
    """
    _refmap = {}
    try:
        _refmap = {"%s.%s" % (_e["class"], _e["name"]): _e["value"]
                   for _e in collect_constants(root)["entries"] if _e["value"]}
    except Exception as _e:
        silent_exc(_e, where="m402._collect_inbound_candidates:const_table", level="warning")
    _want = set(events)
    _exact: dict = {}          # 方法名 -> ["rel:line"]
    _by_file: dict = {}        # rel -> {方法名: line}
    _ret: dict = {}            # 事件 -> ["rel:line def X（return event_type）"]
    for rel, fp in iter_py(root):
        tree = _parse_cached(root, rel, fp)
        if tree is None:
            continue
        _collect_import_aliases(tree)
        for _fn in ast.walk(tree):
            if not isinstance(_fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            _exact.setdefault(_fn.name, []).append("%s:%d" % (rel, _fn.lineno))
            _by_file.setdefault(rel, {})[_fn.name] = _fn.lineno
            for _r in _iter_returns_in_scope(_fn):
                if not isinstance(_r.value, ast.Dict):
                    continue
                for _dk, _dv in zip(_r.value.keys, _r.value.values):
                    if isinstance(_dk, ast.Constant) and _dk.value == "event_type":
                        _ref = _const_ref(_dv)
                        _val = _refmap.get(_ref) if _ref else None
                        if _val in _want:
                            _ret.setdefault(_val, []).append(
                                "%s:%d def %s（return event_type）"
                                % (rel, _fn.lineno, _fn.name))
    out = {}
    for _ev in sorted(_want):
        _seg = _ev.rsplit(".", 1)[-1]
        _dsp = (dispatch or {}).get(_ev) or [""]
        _dsp_file = _dsp[0].rsplit(":", 1)[0]
        _local = _by_file.get(_dsp_file) or {}
        _hits = []
        # 顺序即证据强度：同文件近名 → 同文件同名 → return event_type → 全仓同名
        for _name, _ln in _local.items():
            if _name != _seg and (_name.startswith(_seg + "_")
                                  or _name.endswith("_" + _seg)
                                  or _name == "on_" + _seg):
                _hits.append("%s:%d def %s" % (_dsp_file, _ln, _name))
        if _seg in _local:
            _hits.append("%s:%d def %s" % (_dsp_file, _local[_seg], _seg))
        _hits.extend(_ret.get(_ev, []))
        _hits.extend(_exact.get(_seg, []))
        out[_ev] = list(dict.fromkeys(_hits))[:8]
    return out


# ============================ 4) 组装 ============================

_LIT_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")


def _looks_like_event(s: str) -> bool:
    """字面量是否像事件名（小写点分）——用于剔除路径/模块名等噪声。"""
    return bool(s) and len(s) <= 64 and bool(_LIT_EVENT_RE.match(s))


def _expand_pat(pat: str, all_values) -> list:
    if pat == "*":
        return list(all_values)
    if pat.endswith(".*"):
        pre = pat[:-1]
        return [v for v in all_values if v.startswith(pre)]
    return [pat]


def build_dictionary(root: str, *, max_payload_samples: int = 12) -> dict:
    clear_tree_cache()          # ★每次重建都清：源码可能刚改过，缓存会 stale
    const = collect_constants(root)
    entries = const["entries"]

    # 值 → 别名
    aliases = defaultdict(list)          # value -> ["Cls.NAME", ...]
    ref_to_value = {}
    for e in entries:
        if e["value"] is None:
            continue
        ref_to_value["%s.%s" % (e["class"], e["name"])] = e["value"]
        k = "%s.%s" % (e["class"], e["name"])
        if k not in aliases[e["value"]]:
            aliases[e["value"]].append(k)

    all_values = set(aliases)
    emit_scan = scan_emits(root)
    emit = emit_scan["by_key"]
    cons = scan_consumers(root)
    # ★第三源：配置驱动的定时发射（不读这张表就会误报契约断裂）
    sched = scan_schedule_table(root, ref_to_value)

    # ★证据表的键是 `Class.MEMBER` 引用名，这里解析成事件值（过门禁 + 随常量改名）
    manual = {}
    for _ref, _meta in _MANUAL_REVIEW.items():
        _v = ref_to_value.get(_ref)
        if _v:
            manual[_v] = _meta

    # 解析 producers / consumers 到值
    producers = defaultdict(set)
    payload_keys = defaultdict(list)
    dynamic_payload = Counter()
    for (kind, k), rec in emit.items():
        v = ref_to_value.get(k) if kind == "REF" else k
        if v is None or v not in all_values:
            continue
        for r in rec["producers"]:
            producers[v].add(r)
        payload_keys[v].extend(rec["payload_keys"])
        dynamic_payload[v] += rec["dynamic_payload"]

    # ★调度表里的任务到点由 TimeCore 发射 ⇒ 计入 producers。
    #   402 刀4 纠偏：漏这一步时 50 条「契约断裂」里 27 条是假阳性。
    for _v in sched:
        if _v in all_values:
            producers[_v].add(_SCHEDULE_PRODUCER)

    # ★已人工核实「确实在发、只是变量间接」的条目：计入 producers，不留在 never 桶
    for _v, (_verdict, _ev) in manual.items():
        if _verdict == "emitted_dynamic" and _v in all_values:
            producers[_v].add("dynamic_channel")

    # ★consumers 必须区分「精确订阅」与「通配订阅」：
    #   只算精确订阅会把 `chat.*` 顺带能收到的事件也当成"有专人订阅"，
    #   让「有订阅者却零发射 = 契约断裂」这个诊断指标虚高。
    consumers = defaultdict(set)        # 精确
    consumers_wild = defaultdict(set)   # 通配（`*` / `x.*`）
    for (kind, k), orgs in cons.items():
        if kind == "PAT":
            targets = [(v, True) for v in _expand_pat(k, all_values)]
        elif kind == "REF":
            targets = [(ref_to_value.get(k), False)]
        else:
            targets = [(k, False)]
        for v, wild in targets:
            if not v or v not in all_values:
                continue
            for o in orgs:
                (consumers_wild if wild else consumers)[v].add(o)

    # ★tests 侧发射（用于区分"仅测试发"）
    test_emit = defaultdict(int)
    for rel, fp in iter_py(root, include_tests=True):
        if not rel.startswith("tests/"):
            continue
        tree = _parse_cached(root, rel, fp)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            attr = getattr(node.func, "attr", None)
            if attr not in _EMIT_EVENT_POS:
                continue
            idx = _event_arg_index(node.func)
            if len(node.args) <= idx:
                continue
            arg = node.args[idx]
            ref = _const_ref(arg)
            v = ref_to_value.get(ref) if ref else (
                arg.value if isinstance(arg, ast.Constant) else None)
            if v in all_values:
                test_emit[v] += 1

    # ★字面量事件：全库在发/在订，但 const.py 里**没有对应常量**。
    #   这正是票面担心的"拼错 key 无人报错"的温床 —— 两侧都是裸字符串，
    #   任何静态检查都看不见；只落台账，不阻断。
    literal_only = {}
    for (kind, k), rec in emit.items():
        if kind != "LIT" or k in all_values or not _looks_like_event(k):
            continue
        literal_only.setdefault(k, {"producers": [], "consumers": [],
                                    "consumers_wildcard": [], "payload": [],
                                    "has_constant": False})
        literal_only[k]["producers"] = sorted(set(rec["producers"]))
        literal_only[k]["payload"] = sorted(set(rec["payload_keys"]))
    for (kind, k), orgs in cons.items():
        if kind != "LIT" or k in all_values or not _looks_like_event(k):
            continue
        literal_only.setdefault(k, {"producers": [], "consumers": [],
                                    "consumers_wildcard": [], "payload": [],
                                    "has_constant": False})
        literal_only[k]["consumers"] = sorted(set(orgs))
    for k, r in literal_only.items():
        # ★只标**静态**孤儿：事件名可存进 config 再动态发射（`config.py:119`
        #   `"event_type": "snapshot.auto_save"` → `PulseHeart.py:1333`），
        #   静态扫不到。已知假阳性都出在这类"配置驱动发射"上，故名字带 static。
        r["static_orphan"] = bool(r["consumers"]) and not r["producers"]

    # 逐值组装
    events = {}
    for v in sorted(all_values):
        pk = payload_keys.get(v) or []
        cnt = Counter(pk)
        req = sorted([k for k, c in cnt.items() if c >= 2]) if cnt else []
        rec = {
            "class": sorted({a.split(".")[0] for a in aliases[v]}),
            "const_names": aliases[v],
            "version": 1,
            "payload": sorted(cnt),
            "payload_samples": cnt.most_common(max_payload_samples),
            "payload_dynamic": int(dynamic_payload.get(v, 0)),
            "producers": sorted(producers.get(v, ())),
            "consumers": sorted(consumers.get(v, ())),
            "consumers_wildcard": sorted(consumers_wild.get(v, ())),
            "required_keys": req,
            "never_emitted": v not in producers,
            "test_emit_count": int(test_emit.get(v, 0)),
            "scheduled_by": sched.get(v),
            "manual_verdict": (manual.get(v) or (None,))[0],
            "manual_evidence": (manual.get(v) or (None, None))[1],
        }
        events[v] = rec

    # never_emitted 分桶
    # ★T0 实测修正：票面要求的三类里「仅测试发」在本项目是**空集** ——
    #   tests 里的 emit 全是虚构事件名（`ping`/`x`/`a.one`/`demo.*`），
    #   没有任何**真实**事件只被测试发射。故按诊断价值重分为四类：
    #     orphan_consumer  有**精确**订阅却零发射 ⇒ 契约断裂（刀2 死信的核心输入）
    #     wildcard_only    只有通配订阅（`chat.*`/`*`）⇒ 顺带能收，非专人契约
    #     reserved         无任何订阅也零发射 ⇒ 真预留/未接线
    #     deprecated       有废弃线索（注释 / 同义事件已在发）
    never = [v for v, r in events.items() if r["never_emitted"]]
    buckets = {"orphan_consumer": [], "wildcard_only": [], "deprecated": [],
               "reserved": [], "test_only": [], "inbound_only": [],
               "dynamic_unresolved": []}
    why = {}
    _dep_by_comment: set = set()      # ★166：由 const.py 注释判据归入 deprecated 的事件
    for v in never:
        if events[v]["test_emit_count"] > 0:
            buckets["test_only"].append(v)
            why[v] = "tests 目录里有发射调用（生产零发射）"
            continue
        ctx = ""
        for e in entries:
            if e["value"] == v:
                ctx += (e.get("comment") or "") + "\n"
        _mv = manual.get(v)
        if _mv and _mv[0] == "retired":
            buckets["deprecated"].append(v)
            why[v] = "已退役：%s" % _mv[1]
            continue
        if any(h in ctx for h in _DEPRECATED_HINTS) and not (
                _mv and _mv[0] == "broken_route"):
            buckets["deprecated"].append(v)
            _dep_by_comment.add(v)
            why[v] = "const.py 定义处注释含废弃线索"
            continue
        norm = re.sub(r"^(?:controller|system|organ)\.", "", v)
        twin = [x for x in all_values
                if x != v and re.sub(r"^(?:controller|system|organ)\.", "", x) == norm
                and producers.get(x)]
        if twin:
            buckets["deprecated"].append(v)
            why[v] = "同义事件 %s 已在生产发射 ⇒ 本名为旧名/废弃名" % twin[0]
            continue
        if events[v]["consumers"]:
            buckets["orphan_consumer"].append(v)
            _rc = manual.get(v)
            if _rc and _rc[0] == "broken_route":
                why[v] = ("有 %d 个**精确**订阅方却零发射 ⇒ 契约断裂。"
                          "**根因已定位**：%s" % (len(events[v]["consumers"]), _rc[1]))
            else:
                why[v] = ("有 %d 个**精确**订阅方却零发射 ⇒ 契约断裂：订阅方永远收不到"
                          % len(events[v]["consumers"]))
            continue
        if events[v]["consumers_wildcard"]:
            buckets["wildcard_only"].append(v)
            why[v] = ("仅被通配订阅覆盖（%d 处）⇒ 顺带能收到，非专人契约；零发射属未接线"
                      % len(events[v]["consumers_wildcard"]))
            continue
        buckets["reserved"].append(v)
        why[v] = "既无发射也无订阅 ⇒ 预留或未接线"

    # ★493.164 刀1：**入站接口事件分账**。
    #   器官 `on_pulse` 里 `if event_type == <常量>` 的 dispatch 分支，就是该器官
    #   "我是这个事件的接收方"的硬声明（比 EventBus 订阅表更直接，两者同源）。
    #   这类事件零发射不是"本器官欠发"，而是**外部入口/悬空接口待裁定** ⇒ 单列，
    #   不计入契约断裂。判据完全由 `_collect_inbound_events` 机械解析得出，无白名单。
    _inb_stats: dict = {}
    inbound = _collect_inbound_events(root, _inb_stats)
    buckets["inbound_only"] = sorted(v for v in buckets["orphan_consumer"]
                                     if v in inbound)
    if buckets["inbound_only"]:
        buckets["orphan_consumer"] = [v for v in buckets["orphan_consumer"]
                                      if v not in inbound]
        for v in buckets["inbound_only"]:
            why[v] = ("★入站接口：%s 的 `on_pulse` 有 dispatch 分支（全仓无发射）⇒ "
                      "外部入口/悬空接口待裁定，**不是**契约断裂"
                      % "、".join(inbound[v][:2]))
    # ★493.166 刀1/刀3：**切分前的入站全集快照**。
    #   = `orphan_consumer ∩ inbound` + 已被注释判据归入 deprecated 的入站事件
    #   （qica.classify 走 const.py 的 `不再使用` 注释）。实测 13 条。
    #   ❗不能直接用 `sorted(inbound)`：`inbound` 是全仓 `on_pulse` 接收声明全集（131 条），
    #   其中只有「零发射」的这一小撮才是本批对象，直接遍历会引 118 条噪声。
    _inb_all = sorted(set(buckets["inbound_only"])
                      | {v for v in _dep_by_comment if v in inbound})
    _inb_cands = _collect_inbound_candidates(root, _inb_all, inbound)

    # ★493.166 刀1：**dynamic 三拆** —— 候选里出现 `return event_type` 的，说明
    #   发射源已定位（跨函数返回动作 dict）但静态不可解 ⇒ 检测能力债，不是入站契约。
    for _v in list(buckets["inbound_only"]):
        _dyn_hit = [c for c in (_inb_cands.get(_v) or []) if "return event_type" in c]
        if _dyn_hit:
            buckets["inbound_only"].remove(_v)
            buckets["dynamic_unresolved"].append(_v)
            why[_v] = ("★动态发射源已定位（%s）但静态不可解 ⇒ 检测能力债，"
                       "**不是**入站契约" % _dyn_hit[0])
    # 反向校验（硬）：只在**真实项目根**构建时生效（fixture 根没有 controller 事件，
    #   不该被这条守卫卡住）；不满足直接中止构建，不许静默降级。
    # ★事件字符串门禁：事件名必须引用 const 枚举，不写裸点分字面量（gate: event-string）
    from nucleus.const import ControllerEvent as _CtrlEv
    _dyn_expect = {_CtrlEv.LAUNCH_APP, _CtrlEv.LIST_DIRECTORY, _CtrlEv.READ_FILE}
    if os.path.abspath(root) == os.path.abspath(_ROOT) \
            and (len(buckets["dynamic_unresolved"]) != 3
                 or set(buckets["dynamic_unresolved"]) != _dyn_expect):
        raise SystemExit(
            "dynamic_unresolved 计数不符: 期望 3 实际 %d（%s）"
            % (len(buckets["dynamic_unresolved"]),
               sorted(buckets["dynamic_unresolved"])))

    for v in never:
        events[v]["never_reason"] = why.get(v, "")
        events[v]["never_bucket"] = next(
            (b for b in ("test_only", "deprecated", "dynamic_unresolved", "inbound_only",
                         "orphan_consumer", "wildcard_only", "reserved")
             if v in buckets[b]), "reserved")

    # 重复值分组
    dups = {}
    for v, al in aliases.items():
        if len(al) > 1:
            dups[v] = al
    # 区分「刻意复用」与「真撞车」：别名里含 `Event.` 的视为注册表复用
    reuse, colliding = {}, {}
    for v, al in dups.items():
        has_registry = any(a.startswith("Event.") for a in al)
        if has_registry and len(al) == 2:
            reuse[v] = al
        else:
            colliding[v] = al

    return {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "generated_by": "tools/m402_build_event_dictionary.py",
        "source": "nucleus/const.py",
        "totals": {
            "constant_entries": len(entries),
            "unique_events": len(all_values),
            "emitted_in_prod": len(all_values) - len(never),
            "never_emitted": len(never),
            "duplicate_value_groups": len(dups),
            "duplicate_reuse": len(reuse),
            "duplicate_colliding": len(colliding),
            # ★票面 223 的真实构成：189 字面量事件 + 34 非事件枚举
            "literal_event_constants": len([e for e in entries if not e["resolve_from"]]),
            "alias_event_constants": len([e for e in entries if e["resolve_from"]]),
            "non_event_enum_constants": sum(const["non_event_classes"].values()),
            "non_event_classes": const["non_event_classes"],
            "ticket_223_decomposition": (
                "票面 223 = 189 字面量事件常量 + 34 非事件枚举；"
                "205 = 189 + 16 条 Event 注册表类引用别名；唯一值 185"),
            # ★裸字符串事件：无常量、只有字面量在发/在订
            "literal_only_events": len(literal_only),
            "literal_only_static_orphan": len(
                [1 for r in literal_only.values() if r["static_orphan"]]),
            # ★第三源读数：调度表覆盖多少个事件（这些不是"零发射"）
            "scheduled_producers": len([v for v in sched if v in all_values]),
        },
        "never_emitted_breakdown": {
            "counts": {k: len(x) for k, x in buckets.items()},
            "note": ("票面三类中的「仅测试发」在本项目为空集（tests 只用虚构事件名）；"
                     "按诊断价值分六类，三段口径："
                     "① orphan_consumer = 有精确订阅、零发射、也无入站声明 ⇒ **契约断裂**；"
                     "② dynamic_unresolved = 动态发射源已定位（函数 return event_type）"
                     "但静态不可解 ⇒ **检测能力债**；"
                     "③ inbound_only = 只有 `on_pulse` 接收声明、全仓无发射 ⇒ **入站契约**"
                     "（外部入口待裁定，**不是**已修复）；"
                     "deprecated = 契约冗余 / 已有废弃线索"),
            "test_only": sorted(buckets["test_only"]),
            "deprecated": sorted(buckets["deprecated"]),
            "orphan_consumer": sorted(buckets["orphan_consumer"]),
            "dynamic_unresolved": sorted(buckets["dynamic_unresolved"]),
            "inbound_only": sorted(buckets["inbound_only"]),
            "wildcard_only": sorted(buckets["wildcard_only"]),
            "reserved": sorted(buckets["reserved"]),
        },
        # ★493.164 刀1/刀2 / ★493.166 刀3：入站全集证据（13 条，含 kind 三分）
        "inbound_evidence": {
            "note": ("items 覆盖**切分前的 13 条**入站全集（9 inbound_contract + "
                     "3 dynamic_unresolved + 1 deprecated），每条都满足：某器官 "
                     "`on_pulse` 有 `if event_type == X` 的 dispatch 分支（接收声明），"
                     "而全仓无任何 emit 调用。`kind` 是所在桶的反查值："
                     "dynamic_unresolved=检测能力债，inbound_contract=入站契约，"
                     "deprecated=已废弃。candidates 只给机械同名方法证据，空列表 = 无候选。"),
            "files_scanned": _inb_stats.get("files_scanned", 0),
            "parse_skip": _inb_stats.get("parse_skip", []),
            "unresolved": _inb_stats.get("unresolved", []),
            "items": {_ev: {"dispatch": inbound[_ev],
                            "candidates": _inb_cands.get(_ev, []),
                            "kind": {"inbound_only": "inbound_contract",
                                     "dynamic_unresolved": "dynamic_unresolved",
                                     "deprecated": "deprecated"}.get(
                                         events[_ev]["never_bucket"],
                                         "inbound_contract")}
                      for _ev in _inb_all},
        },
        "duplicates": {
            "reuse_by_registry": reuse,
            "colliding": colliding,
        },
        # ★诚实边界：静态分析做不到什么，必须写清楚，否则读数会被高估
        "static_limits": {
            "dynamic_emit_sites": sum(
                v for k, v in emit_scan["unknown"].items() if k.startswith("dynamic_event")),
            "dynamic_emit_detail": dict(emit_scan["unknown"]),
            "note": ("这些发射点的事件实参是变量/调用/下标（如 "
                     "`self._emit(task_info['event_type'], ...)`），静态无法归属到具体事件 "
                     "⇒ never_emitted / orphan_consumer 的判定以此为**已知盲区**："
                     "被判为「零发射」的事件，仍可能由 dynamic_emit_sites 所示的发射点覆盖。"),
            "schedule_channel": (
                "config.py 的 %s 表由 TimeCore 按 interval 发射，事件名以 "
                "`task[\"event_type\"]` 下标形态出现，静态扫描看不到 ⇒ 已单列"
                "第三源读入（事件记录里的 scheduled_by 字段即该表的任务名）。"
                "402 刀4 纠偏：未读入前曾把 27 条**在正常定时发射**的事件"
                "误报成契约断裂。" % _SCHEDULE_TABLE),
            "payload_unavailable": ("payload 为变量而非字典字面量时，key 列表为空（记 "
                                    "payload_dynamic 计数），不代表该事件没有 payload。"),
            "consumers_scope": ("consumers 只含**静态可解析**的订阅声明：器官 "
                                "`get_resonance_conditions()` 内的事件常量、以及 "
                                "`register_condition(event_types=[...])` 的字面量/常量。"
                                "运行时动态拼接的 event_types 不在内。键统一用**类名**"
                                "（无类可归时退化为文件相对路径），organ_name 显示名不入键。"),
            "literal_only_scope": ("literal_only 段收的是**裸字符串事件**："
                                   "发射/订阅两侧都写 `\"a.b\"`、const.py 里没有常量。"
                                   "只认小写点分形态（`^[a-z][a-z0-9_]*(\\.[a-z0-9_]+)+$`），"
                                   "路径与模块名已被过滤；仍可能有少量非事件噪声。"
                                   "`static_orphan=True` **已知含假阳性**：事件名可先存进 "
                                   "config 再动态发射（`config.py:119` 的 "
                                   "`snapshot.auto_save` → `PulseHeart.py:1333`），静态扫不到。"),
        },
        # ★人工核实过的例外（静态分析看不见的通道 + 已退役件），逐条带证据
        "manual_review": {
            "note": ("静态扫描看不见两条通道：① config.py 的调度表（已作第三源读入）"
                     "② 局部字典/变量间接进 emit（如 event_map -> specific_event）。"
                     "本段是**人工核过**的例外，每条带证据；未列入的 orphan_consumer "
                     "仍按静态口径判为契约断裂。"),
            "items": {k: {"verdict": v[0], "evidence": v[1]}
                      for k, v in sorted(manual.items())},
        },
        "literal_only": literal_only,
        "events": events,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="402 刀1：生成事件字典（只读台账）")
    ap.add_argument("--root", default=_ROOT)
    ap.add_argument("--out", default=os.path.join(_ROOT, "data", "contracts",
                                                  "event_dictionary.json"))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    d = build_dictionary(args.root)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with io.open(args.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.write("\n")

    if not args.quiet:
        t = d["totals"]
        print("=== 事件字典已生成 ===")
        print("  输出            : %s" % args.out)
        print("  常量条目        : %d" % t["constant_entries"])
        print("  唯一事件        : %d" % t["unique_events"])
        print("  生产已发射      : %d" % t["emitted_in_prod"])
        print("  从未发射        : %d" % t["never_emitted"])
        _bc = d["never_emitted_breakdown"]["counts"]
        print("     契约断裂(有精确订阅却零发射) : %d" % _bc.get("orphan_consumer", 0))
        print("     动态不可解(检测能力债)      : %d" % _bc.get("dynamic_unresolved", 0))
        print("     入站契约(外部入口待裁定)    : %d" % _bc.get("inbound_only", 0))
        print("     仅通配订阅                  : %d" % _bc.get("wildcard_only", 0))
        print("     预留未接线(无订阅)          : %d" % _bc.get("reserved", 0))
        print("     废弃未清                    : %d" % _bc.get("deprecated", 0))
        print("     仅测试发                    : %d" % _bc.get("test_only", 0))
        print("  重复值组        : %d（刻意复用 %d / 真撞车 %d）"
              % (t["duplicate_value_groups"], t["duplicate_reuse"],
                 t["duplicate_colliding"]))
        print("  非事件枚举(水分): %d  %s"
              % (t["non_event_enum_constants"], t["non_event_classes"]))
        print("  裸字符串事件    : %d 条（无常量；其中静态孤儿 %d）"
              % (t["literal_only_events"], t["literal_only_static_orphan"]))
        if d["duplicates"]["colliding"]:
            print("  ★真撞车明细：")
            for v, al in d["duplicates"]["colliding"].items():
                print("     %s <= %s" % (v, al))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
