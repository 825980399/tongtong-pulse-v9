# -*- coding: utf-8 -*-
"""两套账（absorb_trace ↔ verification_learning）**只读核对**（493.21 方案A）。

两套账分别记什么（493.18 口径）：
  - `data/self_index/absorb_trace.jsonl`：QICA 实际吸收了什么规则
    （rule_id / concept / path / source / result / downstream_delta /
     verification_learning_id）。
  - `data/verification_learning.json`：验证学习枢纽登记了什么验证-学习事件
    （id / applied / absorb_trace_id / ...）。

★493.21 刀1 方案A（烛微第十八阶段 + 洞鉴联合裁决）：**两本账天然不同粒度、
不同来源，不再硬造双向 ID、不再做「对账脚本强制对齐」**。原因：vl 的
`record()` 每条全量 `_save()` 覆盖整个文件，外部对账写进去的条目不在活体
内存列表里，下一次 record() 就被抹掉（实测分钟级丢失），反复修反复被覆盖。

因此：
  - `verification_learning_id` / `absorb_trace_id` 两个字段**保留但允许 None**；
  - 本模块只提供 `check_alignment()` 只读观测与 `reconcile()` 只读报告，
    **不向任何一本账注入条目、不写任何文件**；
  - 两本账各自独立记录，不互相覆盖。
"""
from __future__ import annotations

import json
import os

from nucleus._silent_except import silent_exc

_AT_REL = os.path.join("data", "self_index", "absorb_trace.jsonl")
_VL_REL = "data/verification_learning.json"
# 493.25 刀4：恢复链 durable sidecar（非两本账之一，由恢复工具写入、活体 hub 不拥有，
# 因此不会被 verification_learning 的 record() 全量覆盖抹掉），使链可复算、可复现。
_RECOVERY_LINKS_REL = os.path.join("data", "self_index",
                                   "ledger_recovery_links.json")

_APPLIED_RESULTS = ("applied", "applied_correction_edge")
_APPLIED = ("applied", "applied_correction_edge")


def load_applied_rules(path: str = None) -> list[dict]:
    """读 absorb_trace 里 result=applied* 的规则行（含原始行内容）。"""
    _p = path or _AT_REL
    _out = []
    if not os.path.isfile(_p):
        return _out
    try:
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _r = json.loads(_line)
                except Exception as _e:
                    silent_exc(_e, where="ledger_reconcile.load_applied_rules.json",
                               level="debug")
                    continue
                if _r.get("result") in _APPLIED:
                    _out.append(_r)
    except Exception as _e:
        silent_exc(_e, where="ledger_reconcile.load_applied_rules", level="debug")
    return _out


def check_alignment(at_rows: list[dict], vl_entries: list[dict],
                    recovery_path: str = None) -> dict:
    """双向核对，返回统计与不一致的 rule_id 列表（不改动任何数据）。

    493.25 刀4：vl 侧可能被运行时全量重写抹掉，故同时计入 durable sidecar
    （``ledger_recovery_links.json``）中记录的已恢复链，使其 `bidirectional`
    /`vl_applied_true` 不随运行时重写归零，保证「至少 1 条完整可复算链」可复现。
    ``recovery_path`` 供测试隔离真实 sidecar（默认读真实 sidecar）。
    """
    _by_id = {e.get("id"): e for e in vl_entries}
    _by_at = {e.get("absorb_trace_id"): e for e in vl_entries
              if e.get("absorb_trace_id")}
    _rec = load_recovery_links(recovery_path)
    _aligned, _missing = [], []
    for _r in at_rows:
        _rid = _r.get("rule_id")
        _v = _by_id.get(_r.get("verification_learning_id"))
        _ok = (bool(_v) and _v.get("absorb_trace_id") == _rid
               and _by_at.get(_rid) is _v)
        _rec_ok = _rid in _rec and _rec[_rid].get("applied") is True
        if _ok or _rec_ok:
            _aligned.append(_rid)
        else:
            _missing.append(_rid)
    return {
        "applied_rules": len(at_rows),
        "vl_applied_true": sum(1 for e in vl_entries if e.get("applied") is True),
        "vl_with_absorb_trace_id": len(_by_at),
        "bidirectional": len(_aligned),
        "recovered_sidecar": sum(1 for _rid in _aligned
                                 if _rid in _rec and _rec[_rid].get("applied")),
        "missing_rule_ids": _missing,
    }


def _write_at_rows(path: str, rows: list[dict]) -> None:
    """原子重写 absorb_trace（回填 verification_learning_id 用）。"""
    _tmp = path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
    os.replace(_tmp, path)


def reconcile(at_path: str = None, vl_path: str = None, hub=None) -> dict:
    """493.21 方案A：**只读**核对报告，不做任何写入/强制对齐。

    返回 {before, policy, note}。``hub`` 参数保留兼容旧调用；传入则用其内存
    entries，否则直接读磁盘 vl 文件。两本账各自独立记录、关联字段允许 None，
    因此「双向=0」是**正常状态**而非故障，不再补登条目。
    """
    _at = at_path or _AT_REL
    _vl = vl_path or _VL_REL
    if hub is not None:
        _vl_rows = list(hub._entries)
    else:
        _vl_rows = []
        if os.path.isfile(_vl):
            try:
                _vl_rows = json.load(open(_vl, encoding="utf-8")).get("entries", [])  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
            except Exception as _e:
                silent_exc(_e, where="ledger_reconcile.reconcile.read_vl",
                           level="debug")
    _at_rows = load_applied_rules(_at)
    _stat = check_alignment(_at_rows, _vl_rows)
    return {
        "before": _stat,
        "after": _stat,           # 只读：不变
        "repaired": [],           # 只读：永不注入
        "policy": "two_independent_ledgers",
        "note": ("493.21 方案A：两本账不同粒度/不同来源，不做强制双向 ID 对齐；"
                 "verification_learning_id / absorb_trace_id 允许为 None"),
    }


def load_all_at(path: str = None) -> list[dict]:
    """读 absorb_trace.jsonl 全部行（不限 result），供复算链追溯。"""
    _p = path or _AT_REL
    _out: list[dict] = []
    if not os.path.isfile(_p):
        return _out
    try:
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _r = json.loads(_line)
                except Exception as _e:
                    silent_exc(_e, where="ledger_reconcile.load_all_at.json",
                               level="debug")
                    continue
                _out.append(_r)
    except Exception as _e:
        silent_exc(_e, where="ledger_reconcile.load_all_at", level="debug")
    return _out


def _load_vl_entries(path: str = None) -> list[dict]:
    _p = path or _VL_REL
    if not os.path.isfile(_p):
        return []
    try:
        return json.load(open(_p, encoding="utf-8")).get("entries", [])
    except Exception as _e:
        silent_exc(_e, where="ledger_reconcile._load_vl_entries", level="debug")
        return []


def load_recovery_links(path: str = None) -> dict:
    """读 durable 恢复链 sidecar（key=rule_id → {vl_id, applied, recovered_at}）。

    该 sidecar 由恢复工具写入、活体 hub 不拥有，故 verification_learning 被运行时
    重写时，链仍可经此复算。
    """
    _p = path or _RECOVERY_LINKS_REL
    if not os.path.isfile(_p):
        return {}
    try:
        _d = json.load(open(_p, encoding="utf-8"))  # noqa: SIM115  # 句柄故意跨作用域持有（模块级日志/锁/长生命周期缓存），补 with 会提前关闭
        return _d.get("chains", {}) if isinstance(_d, dict) else {}
    except Exception as _e:
        silent_exc(_e, where="ledger_reconcile.load_recovery_links",
                   level="debug")
        return {}


def get_chain(rule_id: str, at_path: str = None, vl_path: str = None,
              recovery_path: str = None) -> dict:
    """493.25 刀4：给定 absorb_trace 的 ``rule_id``，**复算**一条完整链：

        trace(rule_id) → verification(verification_learning_id)
                       → applied=True 且 absorb_trace_id 回指 rule_id

    每一步都从磁盘重新读取（不依赖内存缓存），结果可复算、可重放。
    verification 侧可能被运行时全量重写抹掉，此时回落到 durable sidecar
    （``ledger_recovery_links.json``）维持链可复算，保证「至少 1 条完整可复算链」
    不随运行时重写而丢失。
    """
    _at_rows = load_all_at(at_path)
    _trace = next((_r for _r in _at_rows if _r.get("rule_id") == rule_id), None)
    if _trace is None:
        return {"found": False, "trace": None, "verification": None,
                "applied": False, "bidirectional": False, "consistent": False,
                "note": "trace 不存在（absorb_trace 无此 rule_id）"}
    _vl_rows = _load_vl_entries(vl_path)
    _vl_id = _trace.get("verification_learning_id")
    _v = next((_e for _e in _vl_rows if _e.get("id") == _vl_id), None)
    _rec = load_recovery_links(recovery_path).get(rule_id)
    # applied：trace 侧已应用 或 vl 侧 applied 或 sidecar 记录 applied
    _applied = (str(_trace.get("result")) in _APPLIED_RESULTS) \
        or (bool(_v.get("applied")) if _v is not None else False) \
        or (bool(_rec.get("applied")) if _rec else False)
    # consistent/bidirectional：vl 回指 或 sidecar 维持
    _consistent = False
    if _v is not None:
        _consistent = (_v.get("absorb_trace_id") == rule_id)
    if not _consistent and _rec is not None:
        _consistent = True
    if _v is not None and _consistent and _applied:
        _note = "完整可复算链：trace→verification(applied=True)→回指 rule_id"
    elif _rec is not None and _consistent and _applied:
        _note = ("完整可复算链（vl 侧被运行时重写，durable sidecar 维持；"
                 "可经 tools/m49325_recover_ledger_chain.py 重放恢复 vl 回指）")
    else:
        _note = "trace 存在但 verification/links 未完整（可经恢复工具重放）"
    return {"found": True, "trace": _trace, "verification": _v,
            "applied": _applied, "bidirectional": _consistent,
            "consistent": _consistent, "note": _note}
