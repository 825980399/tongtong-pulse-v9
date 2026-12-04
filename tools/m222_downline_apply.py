# -*- coding: utf-8 -*-
"""★493.222D：高置信噪音下线（parquet flag 改写 + 向量摘除）。

默认 --dry-run；apply 需曈曈停止。不删行、不写 cold.tombstone。

用法：
    python tools/m222_downline_apply.py [--apply]
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys
import time
from collections import Counter

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
sys.path.insert(0, ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402

K = os.path.join(ROOT, "data", "knowledge")
SRC = os.path.join(ROOT, "data", "reports", "m222_downline_recheck_20261204.json")
AUDIT = os.path.join(ROOT, "data", "reports", "m222_apply_audit.json")


def _items():
    with open(SRC, encoding="utf-8") as f:
        d = json.load(f)
    return d.get("items", [])


def _target(flag):
    return "retired_alias" if str(flag) == "placeholder_alias" else "retired_short"


def _write_atomic(table, path):
    tmp = path + ".tmp222"
    pq.write_table(table, tmp)
    os.replace(tmp, path)


def main(argv=None) -> int:
    apply = "--apply" in (argv if argv is not None else sys.argv[1:])
    items = _items()
    fmap = {str(i["node_id"]): _target(i.get("quality_flag")) for i in items}
    orig = {str(i["node_id"]): str(i.get("quality_flag")) for i in items}
    print(f"[493.222D] 名单={len(items)} 分布={dict(Counter(fmap.values()))} "
          f"原flag={dict(Counter(orig.values()))}")

    files = []
    for lv in ("L1", "L2", "L3"):
        files += sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet")))
    rows_before = 0
    hit = 0
    for f in files:
        t = pq.read_table(f, columns=["node_id"])
        ids = [str(x) for x in t.column("node_id").to_pylist()]
        rows_before += len(ids)
        hit += sum(1 for i in ids if i in fmap)
    print(f"[493.222D] parquet 行={rows_before} 命中名单={hit}/{len(items)}")

    store = None
    vec_before = -1
    vec_hit = 0
    try:
        from nucleus.semantic.VectorStore import get_vector_store
        store = get_vector_store()
        store._ensure_loaded()
        vec_before = int(store.status().get("count", -1))
        vec_hit = sum(1 for i in list(getattr(store, "_row_of", {})) if i in fmap)
        print(f"[493.222D] 向量 count={vec_before} 名单命中={vec_hit}")
    except Exception as _e:
        silent_exc(_e, where="m222_downline_apply.vectors.pre", level="debug")
        print("[493.222D] 向量库不可用（apply 时仅改 flag）")

    if not apply:
        print("[493.222D] dry-run：未写任何文件（真跑加 --apply）")
        return 0

    ts = time.strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(ROOT, "data", "reports", f"m222_parquet_backup_{ts}")
    os.makedirs(bak, exist_ok=True)
    changed = 0
    for f in files:
        t = pq.read_table(f)
        ids = [str(x) for x in t.column("node_id").to_pylist()]
        if not any(i in fmap for i in ids):
            continue
        shutil.copy2(f, os.path.join(bak, os.path.relpath(f, K).replace(os.sep, "__")))
        flags = []
        rfrom = []
        for i, nid in enumerate(ids):
            if nid in fmap:
                flags.append(fmap[nid])
                rfrom.append(orig.get(nid, ""))
                changed += 1
            else:
                flags.append(t.column("quality_flag")[i].as_py())
                rfrom.append(t.column("retired_from")[i].as_py()
                             if "retired_from" in t.column_names else "")
        t = t.set_column(t.column_names.index("quality_flag"),
                         pa.field("quality_flag", pa.string()), pa.array(flags))
        if "retired_from" in t.column_names:
            t = t.set_column(t.column_names.index("retired_from"),
                             pa.field("retired_from", pa.string()), pa.array(rfrom))
        else:
            t = t.append_column(pa.field("retired_from", pa.string()), pa.array(rfrom))
        _write_atomic(t, f)

    vec_removed = 0
    vec_after = -1
    if store is not None:
        try:
            for nid in list(fmap):
                if store.remove(nid):
                    vec_removed += 1
            store.flush(force=True)
            vec_after = int(store.status().get("count", -1))
        except Exception as _e:
            silent_exc(_e, where="m222_downline_apply.vectors.apply", level="debug")

    rows_after = 0
    for f in files:
        rows_after += pq.read_table(f, columns=["node_id"]).num_rows

    audit = {"generated_at": ts, "total": len(items), "changed": changed,
             "rows_before": rows_before, "rows_after": rows_after,
             "parquet_backup": bak,
             "vec_before": vec_before, "vec_removed": vec_removed, "vec_after": vec_after,
             "items": [{"node_id": i["node_id"], "old": orig.get(i["node_id"]),
                        "new": fmap[i["node_id"]]} for i in items]}
    with open(AUDIT, "w", encoding="utf-8") as fh:
        json.dump(audit, fh, ensure_ascii=False, indent=1)
    print(f"[493.222D] apply 完成: 改flag={changed} 行数 {rows_before}→{rows_after} "
          f"向量 {vec_before}→{vec_after}（摘除 {vec_removed}）审计={AUDIT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
