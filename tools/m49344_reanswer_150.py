#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.44 刀3：生产链路重采 150 条非gold（扩展 493.43），每条带 answer_source。

  * local：fastpath 有答案（生产 fastpath）
  * none：fastpath 无答案（本批默认不调 LLM，避免慢/不稳）
输出 `data/monitor/eval_samples_49344_answered.jsonl`（**不覆盖**原样本）。
用法：`python tools/m49344_reanswer_150.py`
"""
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402

_SAMPLES = os.path.join(_ROOT, "data", "monitor", "eval_samples_49322.jsonl")
_OUT = os.path.join(_ROOT, "data", "monitor", "eval_samples_49344_answered.jsonl")


def main() -> int:
    _rows = [json.loads(l) for l in open(_SAMPLES, encoding="utf-8") if l.strip()]
    _ng = [r for r in _rows if not r.get("gold")]
    _out = []
    for _r in _ng:
        _q = str(_r.get("query") or "")
        _ex = {}
        try:
            _ex = self_query_fastpath_explain(_q)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49344_reanswer.fastpath", level="debug")
        _a = _ex.get("answer")
        _out.append({
            "id": _r.get("id"), "category": _r.get("category"), "query": _q,
            "actual_answer": _a or "",
            "answer_source": "local" if _a else "none",
            "action_id": _ex.get("action_id"),
            "confidence": _ex.get("confidence"),
        })
    with open(_OUT, "w", encoding="utf-8") as _f:
        for _x in _out:
            _f.write(json.dumps(_x, ensure_ascii=False) + "\n")
    _c = Counter(x["answer_source"] for x in _out)
    print(f"[m49344] total={len(_out)} sources={dict(_c)} -> {_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
