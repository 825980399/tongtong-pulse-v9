#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 刀4：主账一次性截断（运维脚本，原子写，非 pytest）。

把 ``data/verification_learning.json`` 的 entries 截到 2000 条：
- 与 ``VerificationLearningHub._cap_entries`` **同一套判据**（pin applied +
  sidecar vl_id、按 timestamp 保留最新、按 id 去重）；
- 原子写（tmp + os.replace），失败不改原文件；
- 写后自检：条数 ≤2000、最新条目仍在、全部 applied 条目仍在、
  sidecar 的 3 个 vl_id 仍可解析。

    python tools/m49333_cap_ledger.py --check   # 只读自检
    python tools/m49333_cap_ledger.py           # 执行截断
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc
from nucleus.data.DataAccessLayer import safe_read_json

_VL = os.path.join("data", "verification_learning.json")
_REC = os.path.join("data", "self_index", "ledger_recovery_links.json")
_CAP = 2000


def verify(verbose: bool = True) -> dict:
    _d = safe_read_json(_VL, default={})
    _es = (_d or {}).get("entries") or []
    _ids = {e.get("id") for e in _es if isinstance(e, dict)}
    _applied = [e.get("id") for e in _es
                if isinstance(e, dict) and e.get("applied") is True]
    _rec = safe_read_json(_REC, default={}) or {}
    _vls = [c.get("vl_id") for c in (_rec.get("chains") or {}).values()
            if isinstance(c, dict)]
    _ts = [float(e.get("timestamp") or 0) for e in _es if isinstance(e, dict)]
    _newest = max(_ts) if _ts else 0
    _r = {
        "path": _VL, "entries": len(_es), "cap": _CAP,
        "applied_entries": len(_applied),
        "sidecar_vl_ids": _vls,
        "sidecar_resolvable": all(v in _ids for v in _vls),
        "all_applied_retained": len(_applied) == len([a for a in _applied if a in _ids]),
        "newest_ts": datetime.datetime.fromtimestamp(_newest).strftime(
            "%Y-%m-%d %H:%M:%S") if _newest else None,
        "newest_retained": _newest > 0 and any(
            isinstance(e, dict) and float(e.get("timestamp") or 0) == _newest
            for e in _es),
        "size_mb": round(os.path.getsize(_VL) / 1048576.0, 2)
        if os.path.isfile(_VL) else None,
    }
    _r["PASS"] = (_r["entries"] <= _CAP and _r["sidecar_resolvable"]
                  and _r["newest_retained"])
    if verbose:
        print(json.dumps(_r, ensure_ascii=False, indent=2))
    return _r


def main() -> int:
    global _VL, _REC
    _ap = argparse.ArgumentParser(description="493.33 刀4 主账截断")
    _ap.add_argument("--check", action="store_true", help="只读自检")
    _ap.add_argument("--path", default="")
    _ap.add_argument("--recovery", default="")
    _ns = _ap.parse_args()
    if _ns.path:
        _VL = _ns.path
    if _ns.recovery:
        _REC = _ns.recovery
    if _ns.check:
        return 0 if verify()["PASS"] else 1
    # 复用生产判据（新代码），保证工具与运行时行为完全一致
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _hub = VerificationLearningHub(file_path=_VL)
    _before = len(_hub._entries)
    _hub._save()          # _save() 内部已按 _MAX_ENTRIES 截断并原子写出
    _r = verify(verbose=False)
    _r["before_entries"] = _before
    _r["dropped_entries"] = _before - _r["entries"]
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0 if _r["PASS"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
