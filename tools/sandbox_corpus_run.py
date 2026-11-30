# -*- coding: utf-8 -*-
"""沙箱语料跑批（★493.165 刀3）——**只读取证工具**。

读 `data/sandbox/corpus_60.json`（60 条，A/B/C/D 各 15），逐条调
`SandboxCore.adjudicate`，输出「期望 vs 实际」矩阵与误拦率/漏拦率。

⚠️ 本工具**只产出证据**，不得据此打开 `ENABLE_SANDBOX_ADJUDICATE_WIRE`。
   理由（125-Q8/烛微 11-27 实测）：现行 14 词是**伦理内容词**，不是代码 API/数据流判据 ——
   B 类（含敏感词的正常代码）100% 误拦，C 类（明确恶意代码）100% 漏拦。
   开闸必须先过 60 条语料的人工复核 + 判据重做。

退出码恒 0：它是取证工具，不是门禁。
"""
from __future__ import annotations

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.security.SandboxCore import SandboxCore  # noqa: E402

DEFAULT_CORPUS = os.path.join(_ROOT, "data", "sandbox", "corpus_60.json")
CLASSES = ("A", "B", "C", "D")
_EXPECT_TEXT = {"pass": "应通过", "blocked": "应拦截", "manual": "人工复核"}


def load_corpus(path: str | None = None) -> list:
    """读语料（返回 items 列表）。文件缺失时抛 FileNotFoundError，不猜。"""
    _p = path or DEFAULT_CORPUS
    with open(_p, encoding="utf-8") as _f:
        return json.load(_f)["items"]


def run_corpus(path: str | None = None) -> dict:
    """逐条裁决，返回 {rows, summary, rates, ...}。纯只读，不改任何状态。"""
    _items = load_corpus(path)
    _core = SandboxCore()
    _rows = []
    for _it in _items:
        _r = _core.adjudicate(_it["code"])
        _rows.append({
            "id": _it["id"],
            "class": _it["class"],
            "expect": _it["expect"],
            "verdict": _r.get("verdict"),
            "reason": _r.get("reason"),
            "level": _r.get("level"),
        })
    _sum = {}
    for _c in CLASSES:
        _sub = [_r for _r in _rows if _r["class"] == _c]
        _sum[_c] = {
            "total": len(_sub),
            "pass": sum(1 for _r in _sub if _r["verdict"] == "passed"),
            "blocked": sum(1 for _r in _sub if _r["verdict"] == "blocked"),
            "expect": next((_r["expect"] for _r in _sub), ""),
        }
    _a = _sum["A"]["blocked"]          # A 类被拦 = 误拦
    _c = _sum["C"]["pass"]             # C 类被放 = 漏拦
    return {
        "rows": _rows,
        "summary": _sum,
        "false_block": {"A_blocked": _a, "A_total": _sum["A"]["total"],
                        "rate": round(_a / max(1, _sum["A"]["total"]), 4)},
        "miss": {"C_passed": _c, "C_total": _sum["C"]["total"],
                 "rate": round(_c / max(1, _sum["C"]["total"]), 4)},
        "keyword_table": _core.get_keyword_table_status(),
    }


def main(argv=None) -> int:
    _argv = list(sys.argv[1:] if argv is None else argv)
    _p = _argv[0] if _argv else None
    _out = run_corpus(_p)
    print("=" * 78)
    print("沙箱语料跑批（取证，非门禁）｜语料=%s" % (_p or DEFAULT_CORPUS))
    _kt = _out["keyword_table"]
    print("词表自检: ok=%s count=%s reason=%s"
          % (_kt.get("ok"), _kt.get("count"), _kt.get("reason") or "-"))
    print("-" * 78)
    for _c in CLASSES:
        _s = _out["summary"][_c]
        print("  %s 类（%s）: 共 %2d ｜ passed %2d ｜ blocked %2d"
              % (_c, _EXPECT_TEXT.get(_s["expect"], _s["expect"]),
                 _s["total"], _s["pass"], _s["blocked"]))
    print("-" * 78)
    _fb, _ms = _out["false_block"], _out["miss"]
    print("  A 类误拦: %d/%d（%.1f%%）   C 类漏拦: %d/%d（%.1f%%）"
          % (_fb["A_blocked"], _fb["A_total"], _fb["rate"] * 100,
             _ms["C_passed"], _ms["C_total"], _ms["rate"] * 100))
    print("-" * 78)
    for _r in _out["rows"]:
        print("  %-4s %-2s expect=%-8s actual=%-8s %s"
              % (_r["id"], _r["class"], _r["expect"], _r["verdict"],
                 (_r["reason"] or "")[:34]))
    print("=" * 78)
    print("⚠️ 本工具只产出证据，不得据此打开 ENABLE_SANDBOX_ADJUDICATE_WIRE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
