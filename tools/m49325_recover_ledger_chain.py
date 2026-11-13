# -*- coding: utf-8 -*-
"""493.25 刀4：恢复两套账一条可复算链（trace → verification → applied=True）。

断点定位（实测）：
  - absorb_trace.jsonl 有 3 条 result=applied 的 trace，但其 verification_learning_id
    指向的验证条目已不存在（verification_learning.json 当前 applied_true=0、
    with_absorb_trace_id=0），故 trace→verification 与 verification→applied 双双断链。
  - 493.21 方案A 约定：ledger_reconcile 只读、绝不注入条目；vl 由
    VerificationLearningHub 自管（record() 全量 _save 覆盖整文件），外部写进去的
    条目会在下一次 record() 被抹掉。

恢复策略（符合 493.21 纪律，不破坏两本账独立性）：
  1. 通过**活体 hub** record_verification_event 登记一条 applied=True 的验证事件，
     并写入 absorb_trace_id=真实 rule_id（这样条目活在 hub 内存、随其自身 _save 持久，
     不会被后续 record() 抹掉）；
  2. 把该 trace 行（absorb_trace.jsonl）的 verification_learning_id 回填为新 vl_id
     （absorb_trace 是独立 jsonl，不被 hub 覆盖，回填安全）；
  3. 用 ledger_reconcile.get_chain / check_alignment 复算校验：至少 1 条
     trace→verification(applied=True)→回指 rule_id 的完整链。

用法：python tools/m49325_recover_ledger_chain.py
幂等：若已存在一条完整链（get_chain 返回 applied 且 bidirectional），则跳过新增。
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nucleus._silent_except import silent_exc
from nucleus.mnemosyne.ledger_reconcile import (
    load_all_at,
    get_chain,
    check_alignment,
    _RECOVERY_LINKS_REL,
)
from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub

_AT_REL = os.path.join("data", "self_index", "absorb_trace.jsonl")
_VL_REL = "data/verification_learning.json"
_REC_REL = _RECOVERY_LINKS_REL


def _already_recovered(rule_id: str) -> bool:
    _c = get_chain(rule_id)
    return bool(_c.get("found") and _c.get("applied") and _c.get("bidirectional"))


def _main_ids() -> set:
    """主账（verification_learning.json）当前条目 id 集合，用于判定 sidecar 的
    vl_id 是否悬空引用。"""
    try:
        _d = json.load(open(_VL_REL, encoding="utf-8"))
        return {e.get("id") for e in _d.get("entries", []) if isinstance(e, dict)}
    except Exception as _e:
        silent_exc(_e, where="m49325_recover._main_ids", level="debug")
        return set()


def _recover_one(hub, at_rows, rule, rec):
    """恢复单条 applied trace：活体 hub 登记 applied=True 验证条目并回指，
    回填 absorb_trace 的 verification_learning_id，写 durable sidecar。"""
    _vl_id = hub.record(
        organ="self_index",
        task_type="absorb_trace_recovery",
        input_summary=f"两套账恢复 trace={rule}",
        local_result={"note": "两套账恢复：trace→verification→applied 链",
                      "rule_id": rule},
        confidence=1.0,
        relevance_score=1.0,
        needs_verification=False,
        remediation_triggered=True,   # → applied=True
        origin="m49325_recover",
        absorb_trace_id=rule,         # links：verification→trace 回指
    )
    for _r in at_rows:
        if _r.get("rule_id") == rule:
            _r["verification_learning_id"] = _vl_id
    rec.setdefault("chains", {})[rule] = {
        "vl_id": _vl_id,
        "applied": True,
        "recovered_at": time.time(),
        "note": "trace→verification(applied=True)→回指 rule_id（可复算）",
    }
    return _vl_id


def main() -> int:
    _at_rows = load_all_at(_AT_REL)
    _applied = [r for r in _at_rows
                if r.get("result") in ("applied", "applied_correction_edge")]
    if not _applied:
        print("absorb_trace 无 applied 规则，无需恢复。")
        return 0

    # 读已有 sidecar（幂等：仅恢复尚未记录的 rule）
    _rec = {"chains": {}}
    if os.path.isfile(_REC_REL):
        try:
            _rec = json.load(open(_REC_REL, encoding="utf-8"))
            if not isinstance(_rec, dict) or "chains" not in _rec:
                _rec = {"chains": {}}
        except Exception as _e:
            silent_exc(_e, where="m49325_recover.read_sidecar", level="debug")
            _rec = {"chains": {}}
    # 493.30 刀1：sidecar 的 vl_id 必须在主账可解析；若悬空（上次写入后被活体 hub
    #   整文件覆盖抹掉），视为未恢复、强制重新恢复，避免指向已消失的 vl_id。
    _main = _main_ids()
    _todo = [r for r in _applied
             if r.get("rule_id") not in _rec
             or not _rec.get(r["rule_id"], {}).get("applied")
             or _rec.get(r["rule_id"], {}).get("vl_id") not in _main]
    if not _todo:
        print("已存在完整可复算链（%d 条），跳过。" % len(_applied))
        return 0

    _hub = VerificationLearningHub()
    print(f"待恢复 trace {len(_todo)} 条：{[r['rule_id'] for r in _todo]}")
    for _r in _todo:
        _rule = _r["rule_id"]
        _vl_id = _recover_one(_hub, _at_rows, _rule, _rec)
        print(f"  已恢复 {_rule} -> vl_id={_vl_id}（applied=True, 回指）")

    # 原子写回 absorb_trace（独立 jsonl，不被 hub 覆盖，安全）
    _tmp = _AT_REL + ".tmp"
    try:
        with open(_tmp, "w", encoding="utf-8") as _f:
            for _r in _at_rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
        os.replace(_tmp, _AT_REL)
    except Exception as _e:
        silent_exc(_e, where="m49325_recover.rewrite_at", level="warning")
        return 1

    # 写 durable sidecar（活体 hub 不拥有，不会被 vl 的 record() 重写抹掉）
    try:
        with open(_REC_REL, "w", encoding="utf-8") as _f:
            json.dump(_rec, _f, ensure_ascii=False, indent=2)
    except Exception as _e:
        silent_exc(_e, where="m49325_recover.write_sidecar", level="warning")
        return 1
    print(f"已写 durable sidecar：{_REC_REL}（chains={len(_rec.get('chains', {}))}）")

    # 复算校验：每条 applied trace 均应完整可复算
    _all_ok = True
    for _r in _applied:
        _c = get_chain(_r["rule_id"])
        if not (_c.get("applied") and _c.get("bidirectional")):
            _all_ok = False
        print("  链", _r["rule_id"], "=>", json.dumps(_c, ensure_ascii=False)[:90])
    _align = check_alignment(load_all_at(_AT_REL), _hub._entries)
    print("对齐统计：", json.dumps(_align, ensure_ascii=False))
    if not _all_ok:
        print("恢复失败：存在未完整链。")
        return 1
    print(f"两套账恢复成功：{len(_applied)} 条 trace→verification(applied=True)"
          f"→回指 完整可复算链。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
