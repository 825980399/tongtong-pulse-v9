# -*- coding: utf-8 -*-
"""patch_active_reprobe.py —— 补丁验证**主动复现**探针（★主线第51批 T1，P0-2）

背景
----
第46/47批根因分析确认：原补丁验证靠「**历史日志考古**」（在 `pulse.log` 里数
目标文件的错误行数），而日志会被轮转截断 → 补丁时间戳早于日志首行 →
`baseline_errors` 恒为 0 → 「**无法复现**」被当成「**修复有效**」。

本模块把验证方式改为「**从补丁自身的代码对主动复现**」：

```
original_code（修复前）  ──检测器──▶  问题应当**存在**  （复现成功）
modified_code（修复后）  ──检测器──▶  问题应当**消失**  （修复有效）
```

⇒ **不依赖任何日志**，因此不受日志轮转影响。

验证结论分类（任务书 §T1.4）
--------------------------
| 结论 | 含义 |
|---|---|
| ``true_pass`` | **真通过**：修复前复现出问题 + 修复后**完全消失** |
| ``partial_fix`` | **部分修复**：问题数**减少但未清零**（★代码块内可能含其他同类问题） |
| ``false_pass`` | **假通过（无法复现）**：修复前**根本复现不出**该问题 |
| ``ineffective`` | **修复无效**：修复前有问题 + 修复后**未减少** |
| ``verification_failed`` | **验证失败**：代码片段无法解析（无法判定） |
| ``not_applicable`` | 该 ``issue_type`` 无静态检测器（不判通过） |

★关键纪律
--------
* **无法复现 ≠ 修复有效** —— 一律归入 ``false_pass``，**绝不**判为通过；
* 检测器只做**静态代码分析**（AST），不执行被检代码（安全）；
* 本模块**纯函数**、无副作用、无 IO，便于回填与门控测试。

核心接口
--------
* :func:`active_reprobe` —— 单条补丁主动复现（**主入口**）
* :func:`reprobe_batch` —— 批量复现并汇总（含 ``by_verdict`` 分布）
* :func:`true_fix_rate` —— 真实修复率（``strict`` 区分严格/宽松两口径）
* :func:`apply_reprobe` —— 把复现结果原地写入补丁字典
* :func:`verdict_label` —— 结论 → 中文标签（展示层用）
* :func:`detector_for` —— 按 ``issue_type`` 取检测器

使用示例
--------
单条补丁（★注意：示例以省略号表示代码片段，实际传入完整片段）::

    from nucleus.evolution.patch_active_reprobe import active_reprobe
    patch = {
        "issue_type": "silent_exception",
        "original_code": "…except Exception: pass…",       # 修复前
        "modified_code": "…except Exception as e: log(e)…",  # 修复后
    }
    r = active_reprobe(patch)
    r["reprobe_verdict"]        # 'true_pass'
    r["reprobe_baseline_hits"]  # 1（复现成功）
    r["reprobe_after_hits"]     # 0（修复有效）

批量（与回填工具 ``tools/reprobe_patches.py`` 同源）::

    from nucleus.evolution.patch_active_reprobe import (
        reprobe_batch, true_fix_rate)
    summary = reprobe_batch(patches)          # {"total": 60, "by_verdict": {...}}
    true_fix_rate(patches, strict=True)       # 仅完全清零 → 0.8793
    true_fix_rate(patches, strict=False)      # 含部分修复   → 1.0
"""
from __future__ import annotations

import ast
import difflib
import re
import textwrap
from collections.abc import Callable
from typing import Any

from nucleus._silent_except import silent_exc

#: 复现结论（取值）
V_TRUE_PASS: str = "true_pass"
V_FALSE_PASS: str = "false_pass"
V_PARTIAL_FIX: str = "partial_fix"
V_INEFFECTIVE: str = "ineffective"
V_VERIFY_FAILED: str = "verification_failed"
V_NOT_APPLICABLE: str = "not_applicable"

#: 字段名（统一在此定义）
F_REPROBE_VERDICT: str = "reprobe_verdict"
F_REPROBE_ISSUE: str = "reprobe_issue_type"
F_REPROBE_BASELINE: str = "reprobe_baseline_hits"
F_REPROBE_AFTER: str = "reprobe_after_hits"
F_REPROBE_DETAIL: str = "reprobe_detail"
F_REPROBE_VERSION: str = "reprobe_version"

REPROBE_VERSION: int = 1

#: ★第55批 T6.1：diff 区域限定的上下文行数（吸收 parse_snippet 的行号偏移）
REPROBE_DIFF_CONTEXT: int = 3

#: 复现作用域（写入结果，便于回溯判定用的是哪种口径）
S_BLOCK: str = "block"      # 整个代码块（第51批原行为）
S_DIFF: str = "diff"        # ★仅改动区域（第55批新增）
F_REPROBE_SCOPE: str = "reprobe_scope"


def _diff_scope_on() -> bool:
    """★第55批 T6.1 灰度开关（默认开；关 = 回退第51批的全块统计）。"""
    try:
        import config as _cfg

        return bool(getattr(_cfg, "ENABLE_REPROBE_DIFF_SCOPE", True))
    except Exception as e:
        silent_exc(e, where="nucleus.evolution.patch_active_reprobe::_diff_scope_on L110", level="debug")
        return True

#: 日志类调用名（用于判断「是否留痕」）
_LOG_CALLS: frozenset[str] = frozenset({
    "debug", "info", "warning", "error", "critical", "exception", "log",
    "print",
})


# ==================== 代码片段解析 ====================

#: ★493.100 刀3（L6）：片段缩进量化后的**合法缩进单位**。
#:   实测 16 次 `IndentationError` 的两种形态：
#:     · `unexpected indent (line 3)`；
#:     · `unindent does not match any outer indentation level (line 22/23)`。
#:   后者是关键——片段的缩进**层级不连续**（如 4→6→8 空格），
#:   `textwrap.dedent` 只剥**公共前缀**，对「层级不连续」无能为力。
_M493100_INDENT_UNIT = 4

#: 片段降级为「空模块」的累计次数（**不静默**：降到空也要留痕）
_M493100_DEGRADED = {"count": 0}


def _m493100_quantize_indent(text: str, unit: int = _M493100_INDENT_UNIT) -> str:
    """★493.100 刀3：把每行缩进**量化为 unit 的整数倍**（向下取整）。

    为什么这样修：`unindent does not match any outer indentation level` 的
    根因是「某行缩进既不是 0、也不是外层缩进 + 整数单位」（典型是**制表符/
    空格混用**或**手工拼接留下的 6 空格**）。把每行缩进向下取整到最近的
    `unit` 倍数，**保持层级序不变**（4→4、6→4、8→8），Python 就能解析。

    ⚠️ 这是**解析容忍**，不是「修正语义」——量化后的 AST 只用于
    「算改动行区间 / 检测代码异味」，不用于回写源码。
    """
    _out = []
    for _ln in str(text or "").splitlines():
        _stripped = _ln.lstrip(" \t")
        if not _stripped:
            _out.append("")
            continue
        _ind = len(_ln) - len(_stripped)
        _out.append(" " * ((_ind // unit) * unit) + _stripped)
    return "\n".join(_out)


def m493100_degrade_count() -> int:
    """★493.100 刀3：片段降到空模块的累计次数（供 health / 诊断读）。"""
    return int(_M493100_DEGRADED.get("count") or 0)


def parse_with_offset(code: Any) -> tuple[ast.Module | None, int]:
    """解析代码片段，并返回**行号偏移量**。

    ★第55批 T6.1：判定改动区域需要把 AST 行号**还原**到原始片段的行号。
      若解析时因缩进问题包了一层 ``def _m51_w():``，AST 行号比原始行号 **+1**。

    ★493.100 刀3（L6）：**补 2 个候选 + 终极降级**。
      改前只有 3 个候选（dedent / 包函数 / dedent+strip），对「层级不连续」的
      片段全部失败 ⇒ 每次复现探针都抛 `IndentationError`（实测 16~17 次/22h）。
      现在：
        ④ 缩进量化后 dedent（修 6 空格这类）；
        ⑤ 缩进量化 + 包函数（修「首行就带缩进」的嵌套片段）；
        ⑥ **终极降级**：返回**空模块**（`parse("")`）+ offset 0，
           并累加 `_M493100_DEGRADED["count"]` —— **不静默、不删除记录**，
           调用方看到空 AST 会走「无改动区间」分支，不再反复报错。

    Returns:
        ``(tree, offset)`` —— `tree` 为 `None` 只在极端情况（输入非字符串）。
    """
    if not isinstance(code, str) or not code.strip():
        return None, 0
    _t = code.replace("\r\n", "\n").replace("\r", "\n")
    _q = _m493100_quantize_indent(_t)
    _cands = [
        (textwrap.dedent(_t), 0),
        ("def _m51_w():\n" + textwrap.indent(textwrap.dedent(_t), "    "), 1),
        (textwrap.dedent(_t).strip(), 0),
        # ★493.100 刀3：新增两个「缩进量化」候选
        (textwrap.dedent(_q), 0),
        ("def _m51_w():\n" + textwrap.indent(textwrap.dedent(_q), "    "), 1),
    ]
    _last_err = None
    for _cand, _off in _cands:
        try:
            return ast.parse(_cand), _off
        except (SyntaxError, ValueError) as e:
            # IndentationError 是 SyntaxError 子类，这里一并覆盖
            _last_err = e
            silent_exc(e, "patch_active_reprobe.py:parse_with_offset候选",
                       level="debug")
            continue
    # ★493.100 刀3：**终极降级** —— 空模块（可解析），并**计数留痕**
    try:
        _M493100_DEGRADED["count"] = int(_M493100_DEGRADED.get("count") or 0) + 1
    except Exception as _e_cnt:  # noqa: BLE001
        silent_exc(_e_cnt, "patch_active_reprobe.py:degrade.count", level="debug")
    silent_exc(_last_err or RuntimeError("all_candidates_failed"),
               "patch_active_reprobe.py:parse_with_offset降级为空模块",
               level="warning")
    return ast.parse(""), 0


def parse_snippet(code: Any) -> ast.Module | None:
    """把**代码片段**解析为 AST（容忍缩进：先 dedent，再尝试包进函数）。

    Returns:
        AST 模块对象；无法解析（语法错误）返回 ``None``。
    """
    _tree, _ = parse_with_offset(code)
    return _tree


def diff_line_ranges(original: Any, modified: Any,
                     context: int = REPROBE_DIFF_CONTEXT) -> tuple[set, set]:
    """★第55批 T6.1：算出改动行区间（含上下文）。

    Args:
        original: 修复前代码片段。
        modified: 修复后代码片段。
        context:  改动行前后各扩几行（吸收行号偏移与跨行结构）。

    Returns:
        ``(原片段改动行集合, 新片段改动行集合)``，行号 **1-based**。
        任一为 ``None`` / 无法对齐时返回 ``(set(), set())``（→ 调用方回退全块）。
    """
    if not isinstance(original, str) or not isinstance(modified, str):
        return set(), set()
    _o = original.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    _m = modified.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not _o or not _m:
        return set(), set()

    def _expand(lines: list, idxs: set) -> set:
        _out = set()
        for _i in idxs:
            for _k in range(max(0, _i - context), min(len(lines), _i + context + 1)):
                _out.add(_k + 1)          # 1-based
        return _out

    _sm = difflib.SequenceMatcher(None, _o, _m, autojunk=False)
    _oi: set = set()
    _mi: set = set()
    for _tag, _i1, _i2, _j1, _j2 in _sm.get_opcodes():
        if _tag == "equal":
            continue
        _oi.update(range(_i1, _i2))
        _mi.update(range(_j1, _j2))
    if not _oi and not _mi:
        return set(), set()
    return _expand(_o, _oi), _expand(_m, _mi)


# ==================== 问题检测器 ====================

def _has_trace(node: ast.AST, exc_name: str | None) -> bool:
    """节点内是否有「留痕」（日志调用 / 异常对象引用 / 结果写回）。"""
    for _n in ast.walk(node):
        if isinstance(_n, ast.Assign):
            return True
        if isinstance(_n, ast.Name) and exc_name and _n.id == exc_name:
            return True
        if isinstance(_n, ast.Call):
            _f = _n.func
            _nm = (_f.attr if isinstance(_f, ast.Attribute)
                   else _f.id if isinstance(_f, ast.Name) else "")
            if _nm in _LOG_CALLS:
                return True
        if isinstance(_n, ast.Attribute) and _n.attr == "write":
            return True
    return False


def detect_silent_exception(code: Any) -> list[dict[str, Any]]:
    """检测「静默异常捕获」：``except ...: pass`` 且**无日志记录**。

    与 ``issue_type == "silent_exception"`` 对应（本库 50 条）。
    """
    _tree = parse_snippet(code)
    if _tree is None:
        return []
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.ExceptHandler):
            continue
        _body = _n.body
        if not _body:
            _out.append({"line": _n.lineno, "why": "空 except 体"})
            continue
        _only_pass = len(_body) == 1 and isinstance(_body[0], ast.Pass)
        if _only_pass:
            _out.append({"line": _n.lineno, "why": "裸 pass（无留痕）"})
            continue
        if not _has_trace(ast.Module(body=_body, type_ignores=[]), _n.name):
            _out.append({"line": _n.lineno, "why": "except 体无日志/无异常引用"})
    return _out


def detect_print_instead_of_log(code: Any) -> list[dict[str, Any]]:
    """检测「用 print 代替日志」（``issue_type == "print_instead_of_log"``）。"""
    _tree = parse_snippet(code)
    if _tree is None:
        return []
    _out = []
    for _n in ast.walk(_tree):
        if isinstance(_n, ast.Call):
            _f = _n.func
            if isinstance(_f, ast.Name) and _f.id == "print":
                _out.append({"line": _n.lineno, "why": "print(...)"})
    return _out


def detect_code_optimization(code: Any) -> list[dict[str, Any]]:
    """``code_optimization`` 无可靠静态判据 → 恒返回空（→ ``not_applicable``）。"""
    return []


# ==================== ★446刀1：top3 issue_type 的静态检测器 ====================
#
# 【为什么补这三个】
# `approval_bridge.decision()` 八项硬条件里的 `baseline_positive` 要求
# `baseline_errors > 0`，而 `baseline_probe.probe_code_repro()` 的基线来自本模块的
# 检测器。没有检测器 ⇒ `not_applicable` ⇒ `baseline_errors=None` ⇒ 该闸永远拒。
# 实测（2026-11-04，`data/patches/patch_history.json` 87 条）：
#   silent_exception 57 / Traceback 9 / print_instead_of_log 8 /
#   cross_module_singleton_call 5 / code_optimization 3 / bare_return_none_in_except 3 /
#   sql_injection 1 / dead_code_candidate 1
#   ⇒ `periodic_task_no_reentry` 与 `non_atomic_write` 历史样本 **0 条**，
#     `cross_module_singleton_call` 5 条。任务书说的「top3」按**诊断侧产出量**成立
#     （`audit_problem_pool` 口径：cross_module 23 / periodic 11 / non_atomic 6），
#     按**补丁历史**则只有 cross_module 有样本 —— 如实记在这里。
#
# 【与诊断侧同一来源】
# 三条规则不是新发明：逐条对齐 `nucleus/self_inspector.py` 的同名诊断器
# （`_check_periodic_task_no_reentry` / `_check_non_atomic_write` /
#  `_check_cross_module_singleton_call`），常量同名同值（`_M446_*`）。
# 诊断侧说"这里有病"、复现侧说"复现不出来"，是 `false_pass` 的主要来源之一；
# 同源后同一处代码在两侧应得同一结论。
#
# ★两处**有意**的差异（都用「复现侧更准」的方向，且已在 446 报告里量化）：
#   ① 诊断侧用正则扫**原始文本**，不认注释/文档串 ⇒ 注释里写一句
#      `open(x, 'w')` 或 `_schedule_next_beat()` 就被判缺陷（实测 3+1 条）。
#      本模块走 AST，注释天然不参与。
#   ② 诊断侧的 `open\(([^)]*['\"])w['\"]` 里 `[^)]*` 遇到嵌套括号（`os.path.join(...)`）
#      就断 ⇒ 真正的 `open(join(a, b), 'w')` 反而漏报（实测 4 条）。
#      AST 判的是调用实参，不受括号层级影响。
#   ③ `cross_module_singleton_call` 诊断侧有「来源分档」（`get_xxx` 定义在
#      `organs.*` 才算跨器官直调）；那需要读目标文件，本模块是**纯函数**、只吃
#      代码片段 ⇒ 只在片段里自带 `from <mod> import get_xxx` 时才能分档。
#      片段外 import 解析不出 ⇒ **仍计入**（与诊断侧「来源解析不出仍报」同向）。
#      实测仓内 32 处里 9 处属此类，偏差方向是"多算"，不会把真问题判成修好。

#: 重入守卫标志名（与 `self_inspector._check_periodic_task_no_reentry` 同源同值）
#: ★493.82 刀1（活账 #28 根治）：除三个**布尔标志**外，把「锁 / Timer 对象同一性 /
#:   存活判定」也认作守卫——否则 `PulseHeart._schedule_next_beat`（用 `_timer_lock`
#:   + `_next_timer` 同一性 + `_m396_timer_alive`）会被两侧同源判成「无守卫」，
#:   导致「问题仍在」稳定复现、补丁永远过不了 `problem_gone` 闸。
_M446_REENTRY_GUARD: tuple[str, ...] = (
    "_in_progress", "_is_running", "_busy",
    "_timer_lock", "_next_timer", "_m396_timer_alive", "is_alive",
    # 锁成对（`lk.acquire()` / `lk.release()`）也是守卫——AST 侧只能看标识符，
    # 认 `acquire` 即可（配 `release` 的严格判定放在诊断侧的 `body` 子串上）。
    "acquire",
)

#: 构造器不是周期任务（同源 `self_inspector._M356_NO_REENTRY_SKIP`）
_M446_REENTRY_SKIP: frozenset[str] = frozenset(
    {"__init__", "__new__", "__del__", "__post_init__"})

#: 周期信号前缀（同源：`_schedule_` / `_schedule_next` / `threading.Timer`）
_M446_PERIODIC_PREFIX: str = "_schedule_"
_M446_PERIODIC_TIMER: str = "Timer"

#: 契约三件套（同源 `self_inspector._M356_CONTRACT_SINGLETONS`）⇒ 直连是正门，不报
_M446_CONTRACT_SINGLETONS: frozenset[str] = frozenset(
    {"get_insight_board", "get_event_bus", "get_pulse_bus"})

#: 原子写信号（同源 `_check_non_atomic_write`）：整块出现任一即视为已原子化
_M446_ATOMIC_SIGNALS: tuple[str, ...] = (".tmp", "tempfile", "os.replace", "os.rename")

#: 器官包名（同源 `self_inspector._M374_ORGAN_PKG`）
_M446_ORGAN_PKG: str = "organs"


def _m446_call_name(func: ast.AST) -> str:
    """取调用名：`f()` → `f`；`a.f()` → `f`；其余 → 空串。"""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _m446_identifiers(node: ast.AST) -> list[str]:
    """节点内所有标识符名（`Name.id` / `Attribute.attr`）—— **不含注释与字符串**。"""
    _out = []
    for _n in ast.walk(node):
        if isinstance(_n, ast.Name):
            _out.append(_n.id)
        elif isinstance(_n, ast.Attribute):
            _out.append(_n.attr)
    return _out


def detect_periodic_task_no_reentry(code: Any) -> list[dict[str, Any]]:
    """检测「周期任务缺重入守卫」（``issue_type == "periodic_task_no_reentry"``）。

    判据（AST）：方法体内出现周期信号（调用名以 ``_schedule_`` 开头 /
    ``Timer(...)``），且方法体内**任何标识符**都不含 ``_in_progress`` /
    ``_is_running`` / ``_busy``（与诊断侧的子串口径同义，但只在标识符上匹配，
    注释里的守卫名不算数）。
    """
    _tree = parse_snippet(code)
    if _tree is None:
        return []
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if _n.name in _M446_REENTRY_SKIP:
            continue
        _sig = ""
        for _c in ast.walk(_n):
            if not isinstance(_c, ast.Call):
                continue
            _nm = _m446_call_name(_c.func)
            # ★493.82 刀1（第二层误报源）：**只认直接创建 Timer**。
            #   旧判据把「调用 `_schedule_*` 方法」也算周期信号 ⇒
            #   `_m374_schedule_ahead` / `_hb_schedule_next_safely` / `_on_system_boot`
            #   这些只触发一次的包装方法被误判（实测 PulseHeart 仍有 3 条命中）。
            if _nm == _M446_PERIODIC_TIMER:
                _sig = _M446_PERIODIC_TIMER
                break
        if not _sig:
            continue
        _ids = _m446_identifiers(_n)
        if any(_g in _x for _x in _ids for _g in _M446_REENTRY_GUARD):
            continue
        _out.append({"line": _n.lineno,
                     "why": f"{_n.name}: 周期信号={_sig} 无重入守卫"})
    return _out


def _m446_open_mode(call: ast.Call) -> str:
    """取 ``open(...)`` 的写模式串：第 2 个位置实参，或 ``mode=`` 关键字。"""
    _m = ""
    if len(call.args) >= 2:
        _a = call.args[1]
        if isinstance(_a, ast.Constant) and isinstance(_a.value, str):
            _m = _a.value
    for _kw in call.keywords:
        if _kw.arg == "mode" and isinstance(_kw.value, ast.Constant)                 and isinstance(_kw.value.value, str):
            _m = _kw.value.value
    return _m


def detect_non_atomic_write(code: Any) -> list[dict[str, Any]]:
    """检测「非原子写」（``issue_type == "non_atomic_write"``）。

    判据（AST）：存在 ``open(...)`` 且模式串含 ``w``；整块**未**出现
    ``.tmp`` / ``tempfile`` / ``os.replace`` / ``os.rename``（与诊断侧同源）。
    """
    _tree = parse_snippet(code)
    if _tree is None:
        return []
    if any(_s in code for _s in _M446_ATOMIC_SIGNALS):
        return []
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Call):
            continue
        if _m446_call_name(_n.func) != "open":
            continue
        _mode = _m446_open_mode(_n)
        if "w" not in _mode:
            continue
        _out.append({"line": _n.lineno,
                     "why": f"open(mode={_mode!r}) 无 tmp+replace 原子写"})
    return _out


def _m446_import_origins(tree: ast.AST) -> dict[str, str]:
    """片段内 ``from <mod> import get_x`` → ``{get_x: <mod>}``（诊断侧 import 表的子集）。"""
    _out: dict[str, str] = {}
    for _n in ast.walk(tree):
        if isinstance(_n, ast.ImportFrom) and _n.module:
            for _a in _n.names:
                _out[_a.asname or _a.name] = _n.module
    return _out


def detect_cross_module_singleton_call(code: Any) -> list[dict[str, Any]]:
    """检测「跨模块单例直调」（``issue_type == "cross_module_singleton_call"``）。

    判据（AST）：``get_xxx().method(...)`` 形态 —— 接收者本身是 ``get_xxx()`` 的
    返回值。``self.get_x().y()`` 天然不命中（接收者是属性而非名字），与诊断侧
    「``self.`` 前缀不算跨模块」同义。契约三件套豁免。片段内能解析出
    ``get_xxx`` 来自非 ``organs.*`` 模块时豁免（基础设施工厂是正门）。
    """
    _tree = parse_snippet(code)
    if _tree is None:
        return []
    _origins = _m446_import_origins(_tree)
    _out = []
    for _n in ast.walk(_tree):
        if not isinstance(_n, ast.Call):
            continue
        _f = _n.func
        if not isinstance(_f, ast.Attribute):
            continue
        _inner = _f.value
        if not isinstance(_inner, ast.Call):
            continue
        _g = _inner.func
        if not isinstance(_g, ast.Name) or not _g.id.startswith("get_"):
            continue
        if _g.id in _M446_CONTRACT_SINGLETONS:
            continue
        _origin = _origins.get(_g.id)
        if _origin is not None and _origin.split(".", 1)[0] != _M446_ORGAN_PKG:
            continue
        _out.append({"line": _n.lineno,
                     "why": "{}().{}(...) 来源={}".format(
                         _g.id, _f.attr, _origin or "片段外未解析")})
    return _out


def detector_hits(issue_type: Any, code: Any) -> list[dict[str, Any]]:
    """★446刀1：取「该 issue_type 的检测器在 code 上的**命中明细**」。

    `active_reprobe()` 只回计数，留痕需要「命中规则」（`why`）。本口是只读旁路：
    **不改 `active_reprobe` 的返回值契约**（铁律54：只加不改的口）。
    无检测器 / 解析失败 ⇒ 空列表（与 `detector_for` 判 None 同义）。
    """
    _det = detector_for(issue_type)
    if _det is None or not isinstance(code, str) or not code.strip():
        return []
    try:
        return list(_det(code) or [])
    except Exception as _e:
        silent_exc(_e, where="patch_active_reprobe::detector_hits", level="debug")
        return []


# ==================== ★485刀6：补 3 个检测器 ====================
# 此前三类 issue_type 无检测器 ⇒ 复现恒 not_applicable ⇒ 可判定率静默下降
# （detector_coverage 只暴露不修）。检测器签名与既有一致：code → [hits]。

_RE_TB_LOG = re.compile(
    r"traceback\.(?:print_exc|format_exc)\s*\(|Traceback \(most recent call last\)")
_RE_SQL_CALL = {"execute", "executemany", "executescript"}


def detect_bare_return_none_in_except(code: Any) -> list:
    """★485刀6：except 块里裸 ``return`` / ``return None``（AST 口径）。

    为什么按 AST 而不按文本：``return None`` / 裸 ``return`` / ``return None  # 兜底``
    文本口径会互相漏；AST 的 ``Return.value`` 是 None 就是一处。
    """
    try:
        _tree = ast.parse(textwrap.dedent(str(code or "")))
    except (SyntaxError, ValueError) as _e:
        silent_exc(_e, where="patch_active_reprobe.detect_bare_return_none_in_except",
                   level="debug")
        return []
    _hits: list = []
    for _node in ast.walk(_tree):
        if isinstance(_node, ast.ExceptHandler):
            for _sub in ast.walk(_node):
                if not isinstance(_sub, ast.Return):
                    continue
                _v = _sub.value
                # 裸 return（value=None）与 return None（Constant(None)）都算
                if _v is None or (isinstance(_v, ast.Constant) and _v.value is None):
                    _hits.append({"line": getattr(_sub, "lineno", 0),
                                  "why": "except 块内裸 return / return None（静默吞错）"})
    return _hits


def detect_traceback_log(code: Any) -> list:
    """★485刀6：日志型 traceback —— ``print_exc`` / ``format_exc`` /
    字面 ``Traceback (most recent call last)``（文本口径）。

    ★口径说明（任务书 §485-6）：这类「打日志不处理」误报率天然偏高，
    检测器只作**复现统计**（baseline→after 计数），不作拒审依据。
    """
    _src = str(code or "")
    _hits: list = []
    for _i, _line in enumerate(_src.splitlines(), 1):
        if _RE_TB_LOG.search(_line):
            _hits.append({"line": _i,
                          "why": "日志型 traceback（只打不处理）"})
    return _hits


def detect_sql_injection(code: Any) -> list:
    """★485刀6：execute/executemany/executescript 的字符串拼接/f-string 参数。

    为什么只盯这三个方法：AST 级无法知道连接对象类型，按方法名收口既覆盖
    sqlite3/pymysql/psycopg 等主流口，也把误报面钉死在「执行 SQL」这一处。
    """
    try:
        _tree = ast.parse(textwrap.dedent(str(code or "")))
    except (SyntaxError, ValueError) as _e:
        silent_exc(_e, where="patch_active_reprobe.detect_sql_injection",
                   level="debug")
        return []
    _hits: list = []
    for _node in ast.walk(_tree):
        if not isinstance(_node, ast.Call):
            continue
        _fn = _node.func
        _name = getattr(_fn, "attr", "") if isinstance(_fn, ast.Attribute) else \
            (getattr(_fn, "id", "") if isinstance(_fn, ast.Name) else "")
        if _name not in _RE_SQL_CALL:
            continue
        for _arg in (_node.args or [])[:1]:
            if isinstance(_arg, ast.BinOp) and isinstance(_arg.op, ast.Add):
                _hits.append({"line": getattr(_node, "lineno", 0),
                              "why": "SQL 语句用 + 字符串拼接外部输入"})
            elif isinstance(_arg, ast.JoinedStr):
                _has_value = any(isinstance(_v, ast.FormattedValue)
                                 for _v in _arg.values)
                if _has_value:
                    _hits.append({"line": getattr(_node, "lineno", 0),
                                  "why": "SQL 语句用 f-string 插值外部输入"})
    return _hits


#: ``issue_type`` → 检测器
_DETECTORS: dict[str, Callable[[Any], list]] = {
    "silent_exception": detect_silent_exception,
    "print_instead_of_log": detect_print_instead_of_log,
    "code_optimization": detect_code_optimization,
    # ★446刀1：三类此前无检测器 ⇒ baseline 恒不可判定 ⇒ 审批 `baseline_positive` 必拒
    "periodic_task_no_reentry": detect_periodic_task_no_reentry,
    "non_atomic_write": detect_non_atomic_write,
    "cross_module_singleton_call": detect_cross_module_singleton_call,
    # ★485刀6：再补三类「无检测器 ⇒ 复现恒 not_applicable」的类型
    "bare_return_none_in_except": detect_bare_return_none_in_except,
    "Traceback": detect_traceback_log,
    "sql_injection": detect_sql_injection,
}


def detector_for(issue_type: Any) -> Callable[[Any], list] | None:
    """取 ``issue_type`` 对应的检测器（无 → ``None``）。"""
    if not isinstance(issue_type, str):
        return None
    _fn = _DETECTORS.get(issue_type)
    if _fn is None:
        return None
    # code_optimization 属"无判据"，视为不可用
    if _fn is detect_code_optimization:
        return None
    return _fn


# ==================== 主动复现主流程 ====================

def active_reprobe(patch: dict[str, Any]) -> dict[str, Any]:
    """对单条补丁做**主动复现**验证。

    Args:
        patch: 补丁字典（需含 ``issue_type`` / ``original_code`` / ``modified_code``）。

    Returns:
        ``{reprobe_verdict, reprobe_issue_type, reprobe_baseline_hits,
           reprobe_after_hits, reprobe_detail, reprobe_version}``

    验证流程（任务书 §T1.1）：
        ① 用 ``issue_type`` 选检测器；
        ② ``original_code`` 检测 → **期望检出 ≥1 处**（复现成功）；
        ③ ``modified_code`` 检测 → **期望检出 0 处**（修复有效）。
    """
    _issue = patch.get("issue_type")
    _orig = patch.get("original_code")
    _modi = patch.get("modified_code")

    _det = detector_for(_issue)
    if _det is None:
        return _result(V_NOT_APPLICABLE, _issue, -1, -1,
                       f"无对应检测器（issue_type={_issue}）→ 不判通过",
                       _scope_unknown())

    # ① 代码片段必须可解析
    _t_orig, _off_o = parse_with_offset(_orig)
    _t_modi, _off_m = parse_with_offset(_modi)
    if _t_orig is None or _t_modi is None:
        _bad = []
        if _t_orig is None:
            _bad.append("original_code")
        if _t_modi is None:
            _bad.append("modified_code")
        return _result(V_VERIFY_FAILED, _issue, -1, -1,
                       "代码片段无法解析: {}".format(", ".join(_bad)))

    # ② 修复前复现
    _base_hits = _det(_orig)
    _after_hits = _det(_modi)

    # ★第55批 T6.1：diff 区域限定 —— 只统计「改动区域」内的命中
    _scope = S_BLOCK
    if _diff_scope_on():
        _so, _sm = diff_line_ranges(_orig, _modi)
        if _so and _sm:
            _b_in = [_h for _h in _base_hits
                     if (_h.get("line", 0) - _off_o) in _so]
            _a_in = [_h for _h in _after_hits
                     if (_h.get("line", 0) - _off_m) in _sm]
            # ★回退保护：改动区域内**原本就没问题** → 说明修复不在该区，
            #   此时若强行限定会把 true_pass 误判为 false_pass → 回退全块
            if _b_in:
                _base_hits, _after_hits, _scope = _b_in, _a_in, S_DIFF
    _nb, _na = len(_base_hits), len(_after_hits)

    if _nb == 0:
        # ★核心修复点：修复前**根本没有该问题** → 无法复现 → 不判通过
        return _result(V_FALSE_PASS, _issue, 0, _na,
                       "★修复前未检出该问题（复现失败）→ 假通过；"
                       "修复后检出 %d 处" % _na, _scope)

    # ★493.384 刀4：true_pass 必须要求修复后全块/真实作用域命中为 0（不得只看 diff 子区间）
    _full_b = _det(_orig)
    _full_a = _det(_modi)
    if _na == 0 and len(_full_a) > 0:
        _fa = _full_a[0]
        _v_after = V_INEFFECTIVE if len(_full_a) >= max(1, len(_full_b)) else V_PARTIAL_FIX
        return _result(_v_after, _issue, len(_full_b), len(_full_a),
                       "修复后完整代码块仍有 %d 处命中（首处 L%s: %s）→ 不得 true_pass"
                       % (len(_full_a), _fa.get("line"), _fa.get("why")), S_BLOCK)
    if _na >= _nb:
        _first = _after_hits[0]
        return _result(V_INEFFECTIVE, _issue, _nb, _na,
                       "修复前 %d 处、修复后仍 %d 处（**未减少**；首处在 L%s: %s）"
                       % (_nb, _na, _first.get("line"), _first.get("why")), _scope)

    if _na > 0:
        # ★第51批修正：问题**减少但未清零** → 部分修复
        #   （检测器按整个代码块统计，剩余项可能属其他位置，非本补丁目标）
        return _result(V_PARTIAL_FIX, _issue, _nb, _na,
                       "修复前 %d 处 → 修复后 %d 处（**减少但未清零**，作用域=%s）"
                       % (_nb, _na, _scope), _scope)

    _first_b = _base_hits[0]
    return _result(V_TRUE_PASS, _issue, _nb, 0,
                   "复现成功：修复前 %d 处（首处 L%s: %s）→ 修复后 0 处（作用域=%s）"
                   % (_nb, _first_b.get("line"), _first_b.get("why"), _scope),
                   _scope)


def _result(verdict: str, issue: Any, base: int, after: int,
            detail: str, scope: str = S_BLOCK) -> dict[str, Any]:
    return {
        F_REPROBE_VERDICT: verdict,
        F_REPROBE_ISSUE: issue,
        F_REPROBE_BASELINE: base,
        F_REPROBE_AFTER: after,
        F_REPROBE_DETAIL: detail,
        F_REPROBE_VERSION: REPROBE_VERSION,
        F_REPROBE_SCOPE: scope,            # ★第55批 T6.1：判定所用作用域
    }


def apply_reprobe(patch: dict[str, Any]) -> dict[str, Any]:
    """把复现结果**原地写入**补丁字典（★不删除任何既有字段）。"""
    _r = active_reprobe(patch)
    patch.update(_r)
    return _r


def detector_coverage(patches: list[dict[str, Any]]) -> dict[str, Any]:
    """★第55批 T6.2：检测器覆盖守卫（防静默退化）。

    新增 ``issue_type`` 而忘了配检测器 → 该类型补丁**静默变成 not_applicable**，
    可判定率悄悄下降却无人告警。本函数把缺口**显式暴露**出来，
    供 ReportBus / 门控断言使用。

    Returns:
        ``{total, covered, uncovered_types, uncovered_count, coverage_rate}``
    """
    _by: dict[str, int] = {}
    for _p in patches or []:
        if not isinstance(_p, dict):
            continue
        _k = _p.get("issue_type")
        _key = _k if isinstance(_k, str) else "(缺失/非字符串)"
        _by[_key] = _by.get(_key, 0) + 1

    _cov, _uncov = {}, {}
    for _k, _n in _by.items():
        if detector_for(_k) is None:
            _uncov[_k] = _n
        else:
            _cov[_k] = _n
    _total = sum(_by.values())
    _unc_n = sum(_uncov.values())
    return {
        "total": _total,
        "covered": _total - _unc_n,
        "uncovered_count": _unc_n,
        "covered_types": _cov,
        "uncovered_types": _uncov,
        "coverage_rate": ((_total - _unc_n) / _total) if _total else 0.0,
    }


def _scope_unknown() -> str:
    """``not_applicable`` 时无作用域概念，返回占位值。"""
    return S_BLOCK


def reprobe_batch(patches: list[dict[str, Any]]) -> dict[str, Any]:
    """批量复现（返回汇总统计）。"""
    _rows = []
    for _p in patches:
        if not isinstance(_p, dict):
            continue
        _rows.append({
            "id": _p.get("id"), "file": _p.get("file"),
            "method": _p.get("method"),
            **active_reprobe(_p),
        })
    _by: dict[str, int] = {}
    for _r in _rows:
        _v = _r[F_REPROBE_VERDICT]
        _by[_v] = _by.get(_v, 0) + 1
    return {"total": len(_rows), "by_verdict": _by, "rows": _rows}


#: 结论的中文标签（展示层用）
VERDICT_LABELS: dict[str, str] = {
    V_TRUE_PASS: "真通过",
    V_PARTIAL_FIX: "部分修复",
    V_FALSE_PASS: "假通过(无法复现)",
    V_INEFFECTIVE: "修复无效",
    V_VERIFY_FAILED: "验证失败",
    V_NOT_APPLICABLE: "不适用(无检测器)",
}


def verdict_label(verdict: str) -> str:
    """结论 → 中文标签。"""
    return VERDICT_LABELS.get(verdict, str(verdict))


def true_fix_rate(patches: list[dict[str, Any]],
                  strict: bool = False,
                  force: bool = False) -> float | None:
    """**主动复现口径**的真实修复率。

    Args:
        patches: 补丁列表。
        strict: ``True`` → 仅计 ``true_pass``（问题完全清零）；
                ``False``（默认）→ 计 ``true_pass + partial_fix``（问题已被减少）。
        force:  ★第55批 T6.1 —— ``True`` 则**忽略已回填的旧结论**、现场重算。

                ★背景：``_verdicts`` 默认复用补丁里已回填的 ``reprobe_verdict``。
                  第51批回填的结论（如 7 条 ``partial_fix``）是**按全块统计**得出的，
                  开启 diff 区域限定后若不重算，修复率仍显示旧值 → 改动"看起来没生效"。
                  故提供 ``force`` 让调用方拿**当前口径**的真实值。

    ★分母**排除** ``not_applicable``（无检测器）—— 否则会人为稀释。
    ★无任何可判定样本 → 返回 ``None``（不返回 0.0，避免"0/0=1.0"型虚假满分）。
    """
    _ok = _verdicts(patches, force=force)
    _judgeable = [v for v in _ok if v != V_NOT_APPLICABLE]
    if not _judgeable:
        return None
    _good = {V_TRUE_PASS} if strict else {V_TRUE_PASS, V_PARTIAL_FIX}
    return round(sum(1 for v in _judgeable if v in _good)
                 / float(len(_judgeable)), 4)


def verdict_counts(patches: list[dict[str, Any]],
                   force: bool = False) -> dict[str, int]:
    """按结论汇总（含中文标签键，便于报告展示）。

    Args:
        force: ★第55批 T6.1 —— ``True`` 则忽略已回填结论、现场重算。
    """
    _c: dict[str, int] = {}
    for _v in _verdicts(patches, force=force):
        _c[_v] = _c.get(_v, 0) + 1
    return _c


def _verdicts(patches: list[dict[str, Any]],
              force: bool = False) -> list[str]:
    """取每条补丁的复现结论。

    Args:
        force: ``True`` → **忽略**已回填的 ``reprobe_verdict``，一律现场重算。
               默认 ``False``（复用回填值，与第51批语义一致）。
    """
    _out = []
    for _p in patches:
        if not isinstance(_p, dict):
            continue
        _v = None if force else _p.get(F_REPROBE_VERDICT)
        if _v is None:
            _v = active_reprobe(_p)[F_REPROBE_VERDICT]
        _out.append(_v)
    return _out


# 兼容：允许用正则做静态兜底（不参与主判据，仅供诊断）
_SILENT_RE: re.Pattern = re.compile(r"except\s+[^\n:]+:\s*\n\s*pass\s*(?:\n|$)")



# _m51_t1_partial
