# -*- coding: utf-8 -*-
"""★493.204C：按 created_at 时间块 70/15/15 切分（space_path 前两段分组）。

用法：python tools/p0_quality/split_dataset.py [dataset.parquet]
产出：data/reports/p0_quality/split_<ts>.json
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
OUT = os.path.join(ROOT, "data", "reports", "p0_quality")


def main() -> int:
    files = sorted(glob.glob(os.path.join(OUT, "dataset_*.parquet")))
    if not files:
        raise SystemExit("无 dataset_*.parquet")
    path = sys.argv[1] if len(sys.argv) > 1 else files[-1]
    t = pq.read_table(path, columns=["_label", "_ts", "_split_group"])
    lab = np.array(t.column("_label").to_pylist())
    ts = np.array(t.column("_ts").to_pylist(), dtype=float)
    grp = np.array(t.column("_split_group").to_pylist())
    order = np.argsort(ts, kind="mergesort")
    n = len(order)
    i70, i85 = int(n * 0.70), int(n * 0.85)
    tr, va, te = order[:i70], order[i70:i85], order[i85:]
    cut_tr = float(ts[order[i70 - 1]]) if i70 else 0.0
    cut_va = float(ts[order[i85 - 1]]) if i85 else 0.0

    def _stat(idx):
        return {"rows": int(len(idx)),
                "bad": int((lab[idx] == 1).sum()),
                "clean": int((lab[idx] == 0).sum())}

    ov_tv = len(set(grp[tr]) & set(grp[va]))
    ov_tt = len(set(grp[tr]) & set(grp[te]))
    res = {
        "dataset": os.path.basename(path),
        "rule": "time-block 70/15/15 by created_at, group=space_path first2",
        "train": _stat(tr), "val": _stat(va), "test": _stat(te),
        "cut_train_end": cut_tr, "cut_val_end": cut_va,
        "group_overlap_train_val": ov_tv, "group_overlap_train_test": ov_tt,
        "indices": {"train": tr.tolist(), "val": va.tolist(), "test": te.tolist()},
    }
    if res["test"]["bad"] < 15:
        # 退回 GroupKFold(5)：按组打乱后均分
        uniq = sorted(set(grp))
        rng = np.random.RandomState(20261203)
        rng.shuffle(uniq)
        g2f = {g: i % 5 for i, g in enumerate(uniq)}
        folds = []
        for k in range(5):
            idx = np.array([i for i in range(n) if g2f.get(grp[i], 0) == k])
            folds.append(_stat(idx))
        res["strategy"] = "GroupKFold5"
        res["folds"] = folds
    else:
        res["strategy"] = "time_block"
    out = os.path.join(OUT, "split_" + os.path.basename(path).split("_", 1)[1].replace(".parquet", ".json"))
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: res[k] for k in ("train", "val", "test", "strategy",
                                          "group_overlap_train_test")}, ensure_ascii=False))
    print("split:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
