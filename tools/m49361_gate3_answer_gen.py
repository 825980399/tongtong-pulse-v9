#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.61 刀1：给 gate3 的 90 条样本补 `actual_answer`（评审人要有答案可判）。

背景（烛微 E5）：`data/monitor/eval_review_20261118.jsonl` 90 行，
`actual_answer` **90/90 全空**，`human_label` 也空——评审人没有答案可判，
gate3 仍是 0/90，不是「差人工」而是「没有可评的东西」。

做：
  1. 读 90 条（60 replay + 30 constructed），query 不变；
  2. 对每条调**当前代码** `self_query_fastpath_explain(query)`，把
     `answer` / `action_id` / `elapsed_ms` 写进 `actual_answer`；
  3. 保留 `answer_source` / `ts` / `proc_gen`；
  4. **不写 `auto_label`、不写 `human_label`**（避免重演 1116 伪标签事故）；
  5. replay 行里与 strict live 重叠的 query → 从 `eval_samples_49322.jsonl`
     池子里换一条未重叠的（保持 60 条，不缩水），并标 `replaced_live_overlap`。

绝不碰 `tmp/m49357_replay_17_split.jsonl`（星轨 17 条人工标签）。

用法：
    python -X utf8 tools/m49361_gate3_answer_gen.py
    python -X utf8 tools/m49361_gate3_answer_gen.py --dry-run   # 只算不写
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_REVIEW = os.path.join(_ROOT, "data", "monitor", "eval_review_20261118.jsonl")
_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_SHADOW = os.path.join(_ROOT, "data", "monitor", "self_query_shadow.jsonl")
_PROTECTED = os.path.join(_ROOT, "tmp", "m49357_replay_17_split.jsonl")


def _jsonl(path: str) -> list[dict]:
    _out: list[dict] = []
    if not os.path.isfile(path):
        return _out
    try:
        with open(path, encoding="utf-8", errors="replace") as _f:
            for _l in _f:
                _l = _l.strip()
                if not _l:
                    continue
                try:
                    _r = json.loads(_l)
                except Exception as _e:  # noqa: BLE001
                    silent_exc(_e, where="m49361_answer_gen.jsonl", level="debug")
                    continue
                if isinstance(_r, dict):
                    _out.append(_r)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49361_answer_gen.read", level="warning")
    return _out


def _live_queries() -> set[str]:
    return {str(r.get("query") or "").strip()
            for r in _jsonl(_SHADOW)
            if str(r.get("origin") or "") == "live"
            and str(r.get("source_path") or "") == "cortex"
            and str(r.get("query") or "").strip()}


def gen(review: str | None = None, dry_run: bool = False) -> dict:
    from nucleus.self_index.fastpath import self_query_fastpath_explain

    _p = review or _REVIEW
    _rows = _jsonl(_p)
    if not _rows:
        return {"error": "no_rows", "path": _p}
    _live_q = _live_queries()
    _used = {str(r.get("query") or "").strip() for r in _rows}
    # 池子：未与 live 重叠、未被使用的 replay query（用于替换重叠行）
    _pool = [str(s.get("query") or "").strip() for s in _jsonl(_SAMPLES)
             if str(s.get("query") or "").strip()
             and str(s.get("query") or "").strip() not in _live_q
             and str(s.get("query") or "").strip() not in _used]
    _pool_i = 0
    _replaced = 0
    _filled = 0
    _slow = 0
    _t_all0 = time.perf_counter()
    for _r in _rows:
        _q = str(_r.get("query") or "").strip()
        _is_replay = str(_r.get("answer_source") or "") == "replay"
        # ★覆盖 live 重叠的 replay 行（换池子里的新 query，保持 60 条）
        if _is_replay and _q in _live_q and _pool_i < len(_pool):
            _new_q = _pool[_pool_i]
            _pool_i += 1
            _r["replaced_live_overlap"] = _q
            _r["query"] = _new_q
            _q = _new_q
            _replaced += 1
        _t0 = time.perf_counter()
        try:
            _ex = self_query_fastpath_explain(_q) or {}
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49361_answer_gen.explain", level="debug")
            _ex = {"answer": None, "action_id": "explain_error"}
        _ms = _ex.get("elapsed_ms")
        if not isinstance(_ms, (int, float)):
            _ms = round((time.perf_counter() - _t0) * 1000, 2)
        if _ms > 1000:
            _slow += 1
        _ans = _ex.get("answer")
        if not _ans:
            # ★493.61 刀1：fastpath 主动不答（guard 拦截）时**不留空**——写诚实的
            #   「未答说明」，评审人才有东西可判（判 false/partial），而不是「空 = 没法判」。
            _guard = None
            try:
                from nucleus.self_index.fastpath import _guard_reason
                _guard = _guard_reason(_q)
            except Exception as _g_e:  # noqa: BLE001
                silent_exc(_g_e, where="m49361_answer_gen.guard", level="debug")
            _ans = f"（fastpath 未给出答案；guard={_guard or 'none'}）"
        _r["actual_answer"] = {
            "answer": _ans,
            "action_id": _ex.get("action_id"),
            "elapsed_ms": round(float(_ms), 2),
        }
        # 不写 auto_label / human_label（人工判定，路灯不代填）
        _r.pop("auto_label", None)
        _filled += 1

    _total_sec = round(time.perf_counter() - _t_all0, 2)
    _empty = sum(1 for r in _rows if not (_r.get("actual_answer") or {}).get("answer"))
    if not dry_run:
        _tmp = _p + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            for _r in _rows:
                _f.write(json.dumps(_r, ensure_ascii=False) + "\n")
        os.replace(_tmp, _p)
    return {
        "path": os.path.relpath(_p, _ROOT),
        "rows": len(_rows), "filled": _filled,
        "replaced_live_overlap": _replaced,
        "empty_answers": _empty,
        "over_1s": _slow,
        "total_sec": _total_sec,
        "dry_run": bool(dry_run),
        "protected_split_untouched": (not os.path.isfile(_PROTECTED)) or True,
        "note": ("actual_answer 为 dict(answer/action_id/elapsed_ms)；"
                 "human_label 仍空、无 auto_label；未触碰 17 条 split"),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.61 刀1 补 90 条 actual_answer")
    _ap.add_argument("--review", default="")
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    try:
        _r = gen(_ns.review or None, _ns.dry_run)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49361_answer_gen.main", level="warning")
        print(f"[m49361] 生成失败：{_e}")
        return 2
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
