# -*- coding: utf-8 -*-
"""★493.211E：cold parquet 压缩（保留判据：node_id ∈ 索引 且 ∉ 墓碑）。

默认 dry-run；真跑必须显式 --apply。必须备份后才覆盖。
用法：
    python tools/xingrui/cold_compact_211.py            # 只报告
    python tools/xingrui/cold_compact_211.py --apply    # 备份→重写
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import time

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
def _k(root):
    return os.path.join(root, "data", "knowledge")


def _load_set(path):
    """读 JSON 集合；文件不存在返回空集，读/解析失败返回 None（调用方拒跑）。"""
    if not os.path.isfile(path):
        return set()
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return set(d) if isinstance(d, dict) else set()
    except Exception as _e:
        print(f"[211E] 读 {path} 失败: {type(_e).__name__}: {_e}", file=sys.stderr)
        return None


def _cold_files(kdir):
    return [p for p in sorted(glob.glob(os.path.join(kdir, "cold", "*.parquet")))
            if os.path.basename(os.path.dirname(p)) == "cold"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真跑（默认 dry-run）")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)

    kdir = _k(args.root)
    idx = _load_set(os.path.join(kdir, "cold.index.json"))
    tomb = _load_set(os.path.join(kdir, "cold.tombstone.json"))
    if idx is None or tomb is None:
        print("[211E] 索引/墓碑读取或解析失败，拒绝继续（防误删全表）")
        return 2
    files = _cold_files(kdir)
    if not files:
        print("[211E] 无 cold parquet，退出")
        return 0

    tables = []
    total = 0
    for f in files:
        t = pq.read_table(f)
        total += t.num_rows
        tables.append(t)
    table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    ids = table.column("node_id").to_pylist()
    keep_mask = [(str(i) in idx) and (str(i) not in tomb) for i in ids]
    keep_n = sum(1 for x in keep_mask if x)
    drop_n = total - keep_n
    print(f"[211E] parquet 行={total} 保留={keep_n} 删除={drop_n} "
          f"(index={len(idx)} tombstone={len(tomb)}) files={len(files)}")
    if not args.apply:
        print("[211E] dry-run：未写任何文件（真跑加 --apply）")
        return 0
    if not idx:
        print("[211E] 索引为空，拒绝 apply（空索引会删掉全部行）")
        return 2

    ts = time.strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(kdir, "cold", f"_backup_{ts}")
    os.makedirs(bak, exist_ok=True)
    for f in files:
        shutil.copy2(f, os.path.join(bak, os.path.basename(f)))
    new_table = table.filter(pa.array(keep_mask))
    tmp = os.path.join(kdir, "cold", f"_compact_tmp_{ts}.parquet")
    pq.write_table(new_table, tmp)
    for f in files:
        os.remove(f)
    os.replace(tmp, os.path.join(kdir, "cold", "part-0.parquet"))
    print(f"[211E] apply 完成：保留 {keep_n} 行，备份={bak}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
