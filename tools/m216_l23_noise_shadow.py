# -*- coding: utf-8 -*-
"""★493.216C：Q2 L2/L3 噪音 shadow 清单（只读，不删不改）。

用法：python tools/m216_l23_noise_shadow.py
产出：data/reports/m216_l23_noise_shadow.json
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict

import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
K = os.path.join(ROOT, "data", "knowledge")
OUT = os.path.join(ROOT, "data", "reports", "m216_l23_noise_shadow.json")
COLS = ["node_id", "value", "space_path", "trust_score", "quality_flag"]


def _rows():
    out = {"L2": [], "L3": []}
    for lv in ("L2", "L3"):
        for f in sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet"))):
            t = pq.read_table(f, columns=COLS)
            for r in t.to_pylist():
                r["_lv"] = lv
                out[lv].append(r)
    return out


def main() -> int:
    rows = _rows()
    res = {"generated_at": __import__("time").strftime("%Y%m%d_%H%M%S"),
           "flag_dist": {}, "cand_a": [], "cand_b": [], "cand_c": []}
    for lv in ("L2", "L3"):
        res["flag_dist"][lv] = dict(Counter(str(r.get("quality_flag")) for r in rows[lv]))

    _a_ids = set()
    for lv in ("L2", "L3"):
        for r in rows[lv]:
            if str(r.get("quality_flag")) in ("placeholder_alias", "suspect", "polluted"):
                _a_ids.add(r["node_id"])
                res["cand_a"].append({"node_id": r["node_id"], "space_path": r.get("space_path"),
                                      "level": lv, "flag": str(r.get("quality_flag")),
                                      "value": str(r.get("value") or "")[:60]})
    for lv in ("L2", "L3"):
        for r in rows[lv]:
            if r["node_id"] in _a_ids:
                continue
            _v = str(r.get("value") or "")
            _t = float(r.get("trust_score") or 0.0)
            if len(_v) < 30 or _t < 40:
                res["cand_b"].append({"node_id": r["node_id"], "space_path": r.get("space_path"),
                                      "level": lv, "len": len(_v), "trust": _t,
                                      "value": _v[:60]})
    _groups = defaultdict(list)
    for r in rows["L3"]:
        _v = str(r.get("value") or "")
        if "（由" in _v and "条" in _v and "融合" in _v:
            _k = re.sub(r"（由\s*\d+\s*条", "（由N条", _v)[:80]
            _groups[_k].append(r["node_id"])
    for _k, _ids in _groups.items():
        if len(_ids) >= 2:
            res["cand_c"].append({"group": _k, "count": len(_ids), "node_ids": _ids[:20]})

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)

    print(f"[216C] L2={len(rows['L2'])} L3={len(rows['L3'])} "
          f"cand_a={len(res['cand_a'])} cand_b={len(res['cand_b'])} "
          f"cand_c_groups={len(res['cand_c'])}")
    print("flag_dist:", res["flag_dist"])
    for _x in res["cand_a"][:10]:
        print("  A", _x["level"], _x["flag"], _x["node_id"], str(_x["space_path"])[:50])
    for _x in res["cand_b"][:10]:
        print("  B", _x["level"], _x["trust"], _x["node_id"], str(_x["space_path"])[:50])
    for _x in res["cand_c"][:5]:
        print("  C", _x["count"], _x["group"][:60])
    print("report:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
