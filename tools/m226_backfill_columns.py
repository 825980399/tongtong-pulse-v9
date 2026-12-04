# -*- coding: utf-8 -*-
"""★493.226C（数据段）：为存量 parquet 补 source_count / template_version 两列。

先整目录备份 → 校验备份 → 再原子重写；行数必须不变。
默认 dry-run；真跑加 --apply（曈曈必须已停止）。
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys
import time

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
K = os.path.join(ROOT, "data", "knowledge")
AUDIT = os.path.join(ROOT, "data", "reports", "m226_backfill_audit.json")


def _files():
    out = []
    for lv in ("L1", "L2", "L3"):
        out += sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet")))
    return out


def main(argv=None) -> int:
    apply = "--apply" in (argv if argv is not None else sys.argv[1:])
    files = _files()
    total = 0
    info = []
    for f in files:
        t = pq.read_table(f)
        total += t.num_rows
        info.append({"file": os.path.relpath(f, K), "rows": t.num_rows,
                     "has": "source_count" in t.column_names})
    print(f"[493.226C] 文件={len(files)} 行={total} 已有列={sum(1 for x in info if x['has'])}")
    if not apply:
        print("[493.226C] dry-run：未写任何文件（真跑加 --apply）")
        return 0

    ts = time.strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(K, f"parquet_backup_m226_{ts}")
    for f in files:
        rel = os.path.relpath(f, os.path.join(K, "parquet"))
        dst = os.path.join(bak, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(f, dst)
        if os.path.getsize(dst) != os.path.getsize(f):
            print(f"[493.226C] 备份校验失败: {f} ⇒ 中止（未写任何 parquet）")
            return 2
    print(f"[493.226C] 备份完成: {bak}")

    changed = 0
    for f in files:
        t = pq.read_table(f)
        _n = t.num_rows
        if "source_count" not in t.column_names:
            t = t.append_column(pa.field("source_count", pa.int64()), pa.array([0] * _n))
        if "template_version" not in t.column_names:
            t = t.append_column(pa.field("template_version", pa.string()), pa.array([""] * _n))
        tmp = f + ".tmp226"
        pq.write_table(t, tmp)
        os.replace(tmp, f)
        _after = pq.read_table(f, columns=["node_id"]).num_rows
        if _after != _n:
            print(f"[493.226C] 行数变化超限: {f} {_n}→{_after} ⇒ 请用备份回滚")
            return 3
        changed += 1
    with open(AUDIT, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": ts, "backup": bak, "files": info,
                   "total_rows": total, "written_files": changed}, fh,
                  ensure_ascii=False, indent=1)
    print(f"[493.226C] apply 完成：{changed} 文件已补列，行数保持 {total}，审计={AUDIT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
