# -*- coding: utf-8 -*-
"""★493.213：cold parquet 压实（默认「索引为真」，`--hot-judge` 仅诊断）。

保留判据：`node_id ∈ cold.index.json` **且** `∉ cold.tombstone.json`。
（212 的「热池为真」会把 1,042 条历史驱逐的正常知识误删，已改为可选诊断口径。）

默认 dry-run；真跑必须显式 --apply（由星轨停框执行；路灯不 apply）。

用法：
    python tools/xingrui/cold_compact_212.py [--root ROOT] [--hot-judge] [--apply]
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


def _warn_if_running(root):
    """★493.213B：只警告不阻断（停框确认由星轨负责）。"""
    try:
        _p = os.path.join(root, "data", "runtime_state.json")
        if not os.path.isfile(_p):
            return
        with open(_p, encoding="utf-8") as f:
            _d = json.load(f)
        _n = 0
        if isinstance(_d, dict):
            for _v in _d.values():
                if isinstance(_v, dict) and _v.get("running"):
                    _n += 1
        if _n:
            print(f"[213] ⚠️ 警告：runtime_state.json 显示 {_n} 个 running 器官，疑似曈曈在跑"
                  "（脚本不越权杀进程，请人工确认停框）")
    except Exception as _e:
        silent_exc(_e, where="cold_compact_212._warn_if_running", level="debug")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真跑（默认 dry-run）")
    ap.add_argument("--hot-judge", action="store_true",
                    help="诊断口径：以热池 L1 为真（会删非热池在册知识，勿用于 apply 决策）")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)
    kdir = os.path.join(args.root, "data", "knowledge")

    idx = _load_set(os.path.join(kdir, "cold.index.json"))
    if not idx:
        print("[213] cold.index.json 为空/不可读 ⇒ 拒跑（空索引绝不允许 apply）")
        return 2
    tomb = _load_set(os.path.join(kdir, "cold.tombstone.json"))
    hot, n_hot_files, newest = _hot_l1_ids(kdir)
    if args.hot_judge:
        print("[213] ⚠️ 使用 --hot-judge 诊断口径：热池判据会删除非热池在册知识，"
              "仅限诊断，不得作为 apply 依据")
    judge = hot if args.hot_judge else idx
    files = _cold_files(kdir)
    if not files:
        print("[213] 无 cold parquet，退出")
        return 0

    tables, total = [], 0
    for f in files:
        t = pq.read_table(f)
        total += t.num_rows
        tables.append(t)
    table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    ids = [str(x) for x in table.column("node_id").to_pylist()]
    keep_mask = [(i in judge) and (i not in tomb) for i in ids]
    keep_n = sum(1 for x in keep_mask if x)
    drop_n = total - keep_n
    print(f"[213] parquet 行={total} index={len(idx)} tombstone={len(tomb)} "
          f"hot={len(hot)}(files={n_hot_files}) 保留={keep_n} 删除={drop_n} "
          f"判据={'hot' if args.hot_judge else 'index'} "
          f"hot_mtime={time.strftime('%H:%M:%S', time.localtime(newest))}")

    dropped = [(ids[i], table.column("space_path")[i].as_py()
                if "space_path" in table.column_names else "")
               for i in range(len(ids)) if not keep_mask[i]]
    print(f"[213] 将删首 20 条（共 {len(dropped)}）：")
    for _nid, _p in dropped[:20]:
        print(f"    {_nid}  {_p}")

    if not args.apply:
        print("[213] dry-run：未写任何文件（真跑加 --apply）")
        return 0

    _warn_if_running(args.root)
    if args.hot_judge:
        print("[213] --hot-judge 不允许 --apply（诊断口径）⇒ 退出")
        return 2
    ts = time.strftime("%Y%m%d_%H%M%S")
    # ★493.213C（星轨实机补强）：备份必须放 cold/ 之外——rebuild 会递归扫 cold/ 子目录，
    #   放内部的 _backup_* 会被当冷存行读入（22:34 实测 parquet=9000 假行，白名单兜住才没坏索引）
    bak = os.path.join(kdir, "cold_backup", f"_backup_{ts}")
    print(f"[213] 二次确认：保留 {keep_n} 行 / 删除 {drop_n} 行 / 备份={bak}")
    os.makedirs(bak, exist_ok=True)
    for f in files:
        shutil.copy2(f, os.path.join(bak, os.path.basename(f)))
    new_table = table.filter(pa.array(keep_mask))
    tmp = os.path.join(kdir, "cold", f"_compact_tmp_{ts}.parquet")
    pq.write_table(new_table, tmp)
    for f in files:
        os.remove(f)
    os.replace(tmp, os.path.join(kdir, "cold", "part-0.parquet"))
    _check = pq.read_table(os.path.join(kdir, "cold", "part-0.parquet")).num_rows
    if _check != keep_n:
        print(f"[213] ❌ 自检失败：新 parquet {_check} 行 ≠ 保留 {keep_n} 行（备份在 {bak}）")
        return 3
    print(f"[213] apply 完成：保留 {keep_n} 行，备份={bak}；预期下次 rebuild 索引={keep_n}"
          "（cold.index.json 未动）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
