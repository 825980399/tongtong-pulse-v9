# -*- coding: utf-8 -*-
"""★493.222 V6：高置信噪音下线回滚（flag 按 retired_from 恢复；向量仅统计）。

默认 dry-run；真跑加 --apply。向量不自动重编码（如实给统计，由人工决定补编）。
"""
from __future__ import annotations

import glob
import json
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
AUDIT = os.path.join(ROOT, "data", "reports", "m222_apply_audit.json")
K = os.path.join(ROOT, "data", "knowledge")


def main(argv=None) -> int:
    apply = "--apply" in (argv if argv is not None else sys.argv[1:])
    with open(AUDIT, encoding="utf-8") as f:
        audit = json.load(f)
    back = {i["node_id"]: i["old"] for i in audit.get("items", []) if i.get("old")}
    print(f"[222V6] 待恢复={len(back)}（审计 {audit.get('generated_at')}）")
    files = []
    for lv in ("L1", "L2", "L3"):
        files += sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet")))
    hit = 0
    for f in files:
        t = pq.read_table(f, columns=["node_id", "quality_flag"])
        ids = [str(x) for x in t.column("node_id").to_pylist()]
        fl = t.column("quality_flag").to_pylist()
        hit += sum(1 for i, q in zip(ids, fl) if i in back and str(q).startswith("retired"))
    print(f"[222V6] parquet 中可恢复={hit}；向量补编需人工（本脚本不重编码）")
    if not apply:
        print("[222V6] dry-run：未写任何文件（真跑加 --apply）")
        return 0
    n = 0
    for f in files:
        t = pq.read_table(f)
        ids = [str(x) for x in t.column("node_id").to_pylist()]
        if not any(i in back for i in ids):
            continue
        fl = [back.get(i, t.column("quality_flag")[k].as_py()) for k, i in enumerate(ids)]
        t = t.set_column(t.column_names.index("quality_flag"),
                         pa.field("quality_flag", pa.string()), pa.array(fl))
        tmp = f + ".tmp222r"
        pq.write_table(t, tmp)
        os.replace(tmp, f)
        n += 1
    print(f"[222V6] apply 完成: 恢复 {len(back)} 条（涉及 {n} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
