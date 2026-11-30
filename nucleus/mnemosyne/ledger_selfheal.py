# -*- coding: utf-8 -*-
"""493.31 刀0：两套账**启动自愈**（durable sidecar → 活体单例主账重放）。

493.30 交付后重启实测（pid49924@20261113-212407）：
    absorb_trace=3 条 applied，但主账 verification_learning 134 条 applied=0，
    sidecar 3 条链的 vl_id 全部悬空。

根因（493.30「合并写没真生效」的真相）：
  * ``VerificationLearningHub._save`` 的合并写是**对的**（写出前重读磁盘、保留
    disk-only 条目、``os.replace`` 原子落盘），它保得住「当下盘上还在」的条目；
  * 但 3 条 applied 是 20:07:32 由恢复工具在**493.30 之前的旧代码**下写入的，
    随后被活体旧版整文件覆盖式 ``_save`` 抹掉（恢复工具用的是**独立
    VerificationLearningHub 实例**，条目从未进过活体单例内存）；
  * 21:24 重启时新代码 ``_load()`` 读到的是**已被抹掉**的文件 —— 合并写无法
    复活不在盘上的条目；而启动流程**没有任何从 durable sidecar 重放的动作**，
    sidecar 的 vl_id 遂永远悬空，applied 永远为 0。

修复：本模块 ``selfheal_on_startup`` 由 ``main.start`` 在启动期非阻断调用：
  * ``diagnose`` 只读核对主账 applied 数 + sidecar 的 vl_id 可解析性；
  * 不健康时，**经活体单例** ``get_verification_learning_hub().record()``
    重新登记 applied=True 验证条目（条目活在活体内存里，后续任意 ``_save()``
    都会带着它，不会再被抹掉），并把新 vl_id 回写 sidecar 与 absorb_trace；
  * 幂等：健康时零写入，重启两次不会重复登记。

隔离（493.31 刀2）：``root`` 参数把三本账整体指向 tmp 沙箱；生产不传 → 真实 data/。
测试只测本模块逻辑 + 注入 tmp root，绝不写生产 data/。
"""
from __future__ import annotations

import json
import os
import time

from nucleus._silent_except import silent_exc

_AT_REL = os.path.join("data", "self_index", "absorb_trace.jsonl")
_VL_REL = os.path.join("data", "verification_learning.json")
_REC_REL = os.path.join("data", "self_index", "ledger_recovery_links.json")
_APPLIED_RESULTS = ("applied", "applied_correction_edge")


def resolve_paths(root: str | None = None) -> tuple[str, str, str]:
    """三本账路径。``root=None`` → 真实 data/；否则 ``<root>/`` 下的隔离副本。"""
    if not root:
        return _AT_REL, _VL_REL, _REC_REL
    return (
        os.path.join(root, "self_index", "absorb_trace.jsonl"),
        os.path.join(root, "verification_learning.json"),
        os.path.join(root, "self_index", "ledger_recovery_links.json"),
    )


def _read_json(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as _f:
            return json.load(_f)
    except Exception as _e:
        silent_exc(_e, where="ledger_selfheal._read_json", level="debug")
        return default


def _read_at(path: str) -> list[dict]:
    _out: list[dict] = []
    if not os.path.isfile(path):
        return _out
    try:
        with open(path, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _out.append(json.loads(_line))
                except Exception as _e:
                    silent_exc(_e, where="ledger_selfheal._read_at.line", level="debug")
    except Exception as _e:
        silent_exc(_e, where="ledger_selfheal._read_at", level="debug")
    return _out


def diagnose(root: str | None = None) -> dict:
    """只读诊断：主账 applied 数、sidecar 悬空链、absorb_trace applied 规则。

    返回 {main_entries, main_applied, main_ids, at_rows, applied_rules,
          chains, dangling, healthy}。``healthy`` = 主账 applied≥1 且无悬空链。
    """
    _at, _vl, _rec = resolve_paths(root)
    _vl_d = _read_json(_vl, {})
    _entries = _vl_d.get("entries", []) if isinstance(_vl_d, dict) else []
    _main_ids = {e.get("id") for e in _entries
                 if isinstance(e, dict) and e.get("id")}
    _main_applied = sum(1 for e in _entries
                        if isinstance(e, dict) and e.get("applied"))
    _at_rows = _read_at(_at)
    _rules = [r.get("rule_id") for r in _at_rows
              if r.get("result") in _APPLIED_RESULTS and r.get("rule_id")]
    _rec_d = _read_json(_rec, {})
    _chains = _rec_d.get("chains", {}) if isinstance(_rec_d, dict) else {}
    if not isinstance(_chains, dict):
        _chains = {}
    _dangling = [rid for rid, c in _chains.items()
                 if not (isinstance(c, dict) and c.get("vl_id") in _main_ids)]
    return {
        "main_entries": len(_entries),
        "main_applied": _main_applied,
        "main_ids": _main_ids,
        "at_rows": _at_rows,
        "applied_rules": _rules,
        "chains": _chains,
        "dangling": _dangling,
        "healthy": _main_applied >= 1 and not _dangling,
    }


def selfheal_on_startup(hub=None, root: str | None = None) -> dict:
    """启动期自愈重放：把 durable sidecar 对应的 applied 链重建进**活体单例**。

    Args:
        hub: 主账 hub 实例。``None`` → ``get_verification_learning_hub()`` 活体单例
             （生产路径）；测试传指向 tmp 的独立实例以隔离生产 data/。
        root: 三本账根。``None`` → 真实 data/；测试传 tmp_path。

    Returns:
        {status, before, after, replayed:[{rule_id, vl_id}], ...}
        ``status`` ∈ healthy / replayed / no_applied_trace / failed。
        幂等：健康时零写入（不碰任何文件的 mtime）。
    """
    _before = diagnose(root)
    if _before["healthy"]:
        return {"status": "healthy", "replayed": [], "before": _before,
                "after": _before}
    if not _before["applied_rules"]:
        return {"status": "no_applied_trace", "replayed": [],
                "before": _before, "after": _before}
    if hub is None:
        from nucleus.mnemosyne.verification_learning_hub import (
            get_verification_learning_hub)
        hub = get_verification_learning_hub()

    _at, _vl, _rec = resolve_paths(root)
    _at_rows = list(_before["at_rows"])
    _chains = dict(_before["chains"])
    # 只重放「悬空链」+「主账 applied=0 时按 applied trace 补齐」两条口径：
    # 已有可解析链不重复登记（幂等，重启两次不增长条目）。
    _need = set(_before["dangling"])
    if _before["main_applied"] < 1:
        _need |= set(_before["applied_rules"])
    _need |= set(_before["applied_rules"]) - set(_chains.keys())
    _replayed: list[dict] = []
    # ``hub.record()`` 在累计条目达阈值（默认 200）时会顺带触发自动蒸馏 +
    # apply_rules 回灌；启动时主账常已数百条，自愈不该夹带这种副作用。临时
    # 抬高阈值、finally 复原，保证本刀只做「重放 3 条链」这一件事。
    _prev_threshold = getattr(hub, "_distill_threshold", None)
    if _prev_threshold is not None:
        hub._distill_threshold = len(getattr(hub, "_entries", [])) + len(_need) + 8
    try:
        for _rule in sorted(_before["applied_rules"]):
            if _rule not in _need:
                continue
            _vl_id = hub.record(
                organ="self_index",
                task_type="absorb_trace_recovery",
                input_summary=f"两套账启动自愈 trace={_rule}",
                local_result={"note": "启动自愈：trace→verification(applied=True)→回指",
                              "rule_id": _rule},
                confidence=1.0,
                relevance_score=1.0,
                needs_verification=False,
                remediation_triggered=True,   # → applied=True
                origin="m49331_selfheal",
                absorb_trace_id=_rule,
            )
            for _r in _at_rows:
                if _r.get("rule_id") == _rule:
                    _r["verification_learning_id"] = _vl_id
            _chains[_rule] = {
                "vl_id": _vl_id,
                "applied": True,
                "recovered_at": time.time(),
                "note": "启动自愈（活体单例）：trace→verification(applied=True)→回指 rule_id",
            }
            _replayed.append({"rule_id": _rule, "vl_id": _vl_id})
    finally:
        if _prev_threshold is not None:
            hub._distill_threshold = _prev_threshold

    if not _replayed:
        return {"status": "healthy", "replayed": [], "before": _before,
                "after": diagnose(root)}
    # 原子回写 absorb_trace（独立 jsonl）与 durable sidecar
    for _path, _rows in ((_at, _at_rows),):
        try:
            os.makedirs(os.path.dirname(_path) or ".", exist_ok=True)
            _tmp = _path + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as _f:
                for _r in _rows:
                    _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
            os.replace(_tmp, _path)
        except Exception as _e:
            silent_exc(_e, where="ledger_selfheal.write_at", level="warning")
            return {"status": "failed", "replayed": _replayed,
                    "before": _before, "after": diagnose(root)}
    try:
        os.makedirs(os.path.dirname(_rec) or ".", exist_ok=True)
        _tmp = _rec + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump({"chains": _chains}, _f, ensure_ascii=False, indent=2)
        os.replace(_tmp, _rec)
    except Exception as _e:
        silent_exc(_e, where="ledger_selfheal.write_sidecar", level="warning")
        return {"status": "failed", "replayed": _replayed,
                "before": _before, "after": diagnose(root)}
    _after = diagnose(root)
    return {"status": "replayed" if _after["healthy"] else "failed",
            "replayed": _replayed, "before": _before, "after": _after}
