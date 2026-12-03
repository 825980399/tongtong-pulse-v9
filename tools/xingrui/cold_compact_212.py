# -*- coding: utf-8 -*-
"""★493.212B：cold parquet 对账压缩（以热池为真）。

保留判据：`node_id ∈ 热池 L1 parquet` 且 `∉ cold.tombstone.json`。
默认 dry-run；真跑必须显式 --apply（本批只交付 + dry-run，不 apply）。

用法：
    python tools/xingrui/cold_compact_212.py [--root ROOT] [--apply]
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
sys.path.insert(0, ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402


def _load_set(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return set(d) if isinstance(d, dict) else set()
    except Exception as _e:
        silent_exc(_e, where="cold_compact_212._load_set", level="debug")
        return set()


def _hot_l1_ids(kdir):
    """热池 L1 的 node_id 集合（读 evol_level=L1 全部 parquet）。"""
    files = sorted(glob.glob(os.path.join(kdir, "parquet", "evol_level=L1", "*.parquet")))
    ids = set()
    newest = 0.0
    for f in files:
        try:
            t = pq.read_table(f, columns=["node_id"])
            ids.update(str(x) for x in t.column("node_id").to_pylist())
            newest = max(newest, os.path.getmtime(f))
        except Exception as _e:
            silent_exc(_e, where="cold_compact_212._hot_l1_ids", level="debug")
    return ids, len(files), newest


def _cold_files(kdir):
    return [p for p in sorted(glob.glob(os.path.join(kdir, "cold", "*.parquet")))
            if os.path.basename(os.path.dirname(p)) == "cold"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真跑（默认 dry-run）")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)
    kdir = os.path.join(args.root, "data", "knowledge")

    hot, n_hot_files, newest = _hot_l1_ids(kdir)
    if not hot:
        print("[212B] 热池 L1 parquet 为空/不可读 ⇒ 拒跑（防全删）")
        return 2
    tomb = _load_set(os.path.join(kdir, "cold.tombstone.json"))
    files = _cold_files(kdir)
    if not files:
        print("[212B] 无 cold parquet，退出")
        return 0

    tables = []
    total = 0
    for f in files:
        t = pq.read_table(f)
        total += t.num_rows
        tables.append(t)
    table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    ids = [str(x) for x in table.column("node_id").to_pylist()]
    keep_mask = [(i in hot) and (i not in tomb) for i in ids]
    keep_n = sum(1 for x in keep_mask if x)
    drop_n = total - keep_n
    print(f"[212B] parquet 行={total} 热池={len(hot)}(files={n_hot_files}) "
          f"墓碑={len(tomb)} 保留={keep_n} 删除={drop_n} "
          f"hot_mtime={time.strftime('%H:%M:%S', time.localtime(newest))}")
    if not args.apply:
        print("[212B] dry-run：未写任何文件（真跑加 --apply）")
        return 0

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
    print(f"[212B] apply 完成：保留 {keep_n} 行，备份={bak}（cold.index.json 未动）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
