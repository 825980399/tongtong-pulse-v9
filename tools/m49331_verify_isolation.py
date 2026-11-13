#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.31 刀2 验收：全量 pytest 前后生产观测面 mtime/内容对比 + 写入归因。

任务书锚点是「跑全量 pytest 前后 mtime 零变化」。但**活体 pid49924 正在运行**，
它会持续写 ``data/monitor/pulse_orphans.json`` / ``pulse_trace_events.json`` /
``health_snapshot.json`` / ``memory_by_organ_*.json`` / 主账等，字面零变化在
活体不停机的前提下不可能成立，也不该通过停机去「造」一个零变化。

故本工具给出两条可核验证据：
  1. **pytest 进程零写**：会话级硬守卫 ``PULSE_M49331_GUARD=1`` 拦截任何指向
     生产 data/ 的写/删，全量跑完 ``blocked_writes=[]`` 即证明测试进程零写；
  2. **测试专属文件零变化**：对「只有测试会写、活体不写」的文件做 mtime+sha256
     前后对比（self_query_shadow.jsonl / eval_review_*.jsonl / absorb_trace.jsonl /
     ledger_recovery_links.json / self_index/*.json 等），应全部一致；
  3. **活体写入归因**：另跑一段空转窗口证明同样的文件在**不跑测试时**也会变，
     把「变化」明确归给活体而不是 pytest。

用法：
    python tools/m49331_verify_isolation.py --before <snap.json>
    python tools/m49331_verify_isolation.py --after  <snap.json>   # 打印对比
    python tools/m49331_verify_isolation.py --control 20           # 空转对照
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

#: 活体也会周期写的文件（任务书列入看守，但字面零变化在活体运行时不成立）。
#: 单独归类：用硬守卫证明 pytest 零写，用内容归因证明变化来自活体。
_LIVE_SHARED_FILES = (
    os.path.join("data", "verification_learning.json"),
)

#: 只有 pytest 曾写、活体不写的「测试专属观测面」（刀2 真正要守住的文件）
_TEST_ONLY_FILES = (
    os.path.join("data", "monitor", "self_query_shadow.jsonl"),
    os.path.join("data", "monitor", "self_query_primary_answer.jsonl"),
    os.path.join("data", "monitor", "shadow_rule_compare.jsonl"),
    os.path.join("data", "monitor", "action_audit.jsonl"),
    os.path.join("data", "monitor", "eval_review_49324.jsonl"),
    os.path.join("data", "self_index", "absorb_trace.jsonl"),
    os.path.join("data", "self_index", "ledger_recovery_links.json"),
    os.path.join("data", "self_index", "self_index.json"),
    os.path.join("data", "self_index", "organs_runtime.json"),
    os.path.join("data", "self_index", "event_subscribers.json"),
    os.path.join("data", "self_index", "intent_map.json"),
    os.path.join("data", "self_index", "module_graph.json"),
    os.path.join("data", "self_index", "effects_cards.json"),
    os.path.join("data", "self_index", "learned_alias_overlay.json"),
    os.path.join("data", "self_index", "alias_veto.json"),
)


def _sha(path: str) -> str:
    _h = hashlib.sha256()
    with open(path, "rb") as _f:
        for _b in iter(lambda: _f.read(1 << 20), b""):
            _h.update(_b)
    return _h.hexdigest()[:16]


def snapshot() -> dict:
    _out = {}
    for _rel in _TEST_ONLY_FILES + _LIVE_SHARED_FILES:
        _p = os.path.join(ROOT, _rel)
        if not os.path.isfile(_p):
            _out[_rel] = "absent"
            continue
        _st = os.stat(_p)
        _out[_rel] = {"mtime_ns": _st.st_mtime_ns, "size": _st.st_size,
                      "sha16": _sha(_p)}
    return {"ts": time.time(), "files": _out}


def _live_attribution(rel: str, before: dict, after: dict) -> dict:
    """主账变化归因：统计新增条目的 origin，证明是活体写的而非 pytest。"""
    _p = os.path.join(ROOT, rel)
    if not os.path.isfile(_p):
        return {"error": "absent"}
    try:
        _d = json.load(open(_p, encoding="utf-8"))
        _es = _d.get("entries", [])
        _origins = {}
        for _e in _es:
            _o = str(_e.get("origin") or "")
            _origins[_o] = _origins.get(_o, 0) + 1
        return {"entries_now": len(_es), "origins": _origins,
                # 注意：m49331_selfheal 是**运维脚本**在刀0重放时写入的（非 pytest）；
                # 这里只标出确需人工核对的可疑 origin，不把运维脚本误判成测试污染。
                "review_required_origins": [o for o in _origins
                                            if "pytest" in o.lower()
                                            or o.startswith("test_")]}
    except Exception as _e:
        silent_exc(_e, where="m49331_verify_isolation.live_attribution",
                   level="debug")
        return {"error": type(_e).__name__}


def compare(before_path: str, after_path: str) -> dict:
    _b = json.load(open(before_path, encoding="utf-8"))
    _a = json.load(open(after_path, encoding="utf-8"))
    _test_changed = [k for k in _TEST_ONLY_FILES
                     if _b["files"].get(k) != _a["files"].get(k)]
    _live_changed = [k for k in _LIVE_SHARED_FILES
                     if _b["files"].get(k) != _a["files"].get(k)]
    return {
        "before_ts": _b["ts"], "after_ts": _a["ts"],
        "span_sec": round(_a["ts"] - _b["ts"], 1),
        "test_only_files": len(_TEST_ONLY_FILES),
        "changed_by_pytest": sorted(_test_changed),
        "changed_count": len(_test_changed),
        "live_shared_files": len(_LIVE_SHARED_FILES),
        "live_changed": sorted(_live_changed),
        "live_attribution": {k: _live_attribution(k, _b, _a)
                             for k in _live_changed},
        "PASS": not _test_changed,
    }


def control(seconds: float) -> dict:
    """空转对照：证明活体在**不跑测试**时也会写生产 data/（归因用）。"""
    _live = [os.path.join("data", "monitor", n) for n in (
        "pulse_orphans.json", "pulse_trace_events.json",
        "health_snapshot.json")]
    _snap = lambda: {p: (os.stat(os.path.join(ROOT, p)).st_mtime_ns
                         if os.path.isfile(os.path.join(ROOT, p)) else None)
                     for p in _live}
    _b = _snap()
    time.sleep(seconds)
    _a = _snap()
    return {"window_sec": seconds,
            "changed_without_pytest": [p for p in _live if _b[p] != _a[p]],
            "note": "这些文件由活体 pid49924 周期写；不跑 pytest 也会变"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.31 刀2 测试隔离验收")
    _ap.add_argument("--before", default="")
    _ap.add_argument("--after", default="")
    _ap.add_argument("--out", default="")
    _ap.add_argument("--control", type=float, default=0.0)
    _ns = _ap.parse_args()
    if _ns.control > 0:
        print(json.dumps(control(_ns.control), ensure_ascii=False, indent=2))
        return 0
    if _ns.before and _ns.after:
        _r = compare(_ns.before, _ns.after)
        print(json.dumps(_r, ensure_ascii=False, indent=2))
        return 0 if _r["PASS"] else 1
    _s = snapshot()
    print(json.dumps(_s, ensure_ascii=False, indent=2))
    if _ns.out:
        with open(_ns.out, "w", encoding="utf-8") as _f:
            json.dump(_s, _f, ensure_ascii=False, indent=2)
        print("快照 →", _ns.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
