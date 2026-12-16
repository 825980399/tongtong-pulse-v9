# -*- coding: utf-8 -*-
"""A109 悬空边存量清理（星轨自写，停框批专用）。

口径（与 PulseNodePool._m297_node_alive 六池停框磁盘等价）：
    存活全集 = parquet node_id ∪ 本能节点 ∪ 冷索引节点（不含墓碑）。
    墓碑 = data/knowledge/cold.tombstone.json（已死节点，不算存活）。

用法（须在曈曈停止窗口内执行）：
    python tools/a109_clean_parquet.py --dry-run          # 只统计，不写盘
    python tools/a109_clean_parquet.py --apply            # 实跑（先检查备份）

安全：
    --apply 前必须存在 .bak_batch102/data_knowledge_parquet_* 全量备份目录。
    写盘为原子替换（临时文件 + os.replace），不改节点、不改 schema、不重建索引。
"""
import os
import sys
import json
import glob
import argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pyarrow as pa
import pyarrow.parquet as pq

P_DATA = os.path.join(ROOT, "data", "knowledge")
P_PARQUET = os.path.join(P_DATA, "parquet")
P_INSTINCT = os.path.join(P_DATA, "pulse_instinct_snapshot.json")
P_COLD_INDEX = os.path.join(P_DATA, "cold.index.json")
P_TOMBSTONE = os.path.join(P_DATA, "cold.tombstone.json")
P_BAK = os.path.join(ROOT, ".bak_batch102")


def load_universe(parquet_dir):
    ids = set()
    for fp in glob.glob(os.path.join(parquet_dir, "evol_level=*", "*.parquet")):
        t = pq.read_table(fp)
        for nid in t.column("node_id").to_pylist():
            if nid:
                ids.add(str(nid))
    if os.path.isfile(P_INSTINCT):
        d = json.load(open(P_INSTINCT, encoding="utf-8", errors="replace"))
        for n in (d.get("nodes") or []):
            if isinstance(n, dict) and n.get("node_id"):
                ids.add(str(n["node_id"]))
    if os.path.isfile(P_COLD_INDEX):
        d = json.load(open(P_COLD_INDEX, encoding="utf-8", errors="replace"))
        if isinstance(d, dict):
            for k in d.keys():
                ids.add(str(k))
    return ids


def scan(parquet_dir, ids):
    tot = dang = 0
    for fp in glob.glob(os.path.join(parquet_dir, "evol_level=*", "*.parquet")):
        t = pq.read_table(fp)
        for r in t.to_pylist():
            sr = r.get("semantic_relations")
            if isinstance(sr, list):
                for e in sr:
                    tot += 1
                    if str(e.get("target_node_id")) not in ids:
                        dang += 1
            ln = r.get("linked_nodes")
            if isinstance(ln, list):
                for x in ln:
                    if x is None:
                        continue
                    tot += 1
                    if str(x) not in ids:
                        dang += 1
    return tot, dang


def clean(parquet_dir, ids, dry_run=True):
    files = sorted(glob.glob(os.path.join(parquet_dir, "evol_level=*", "*.parquet")))
    total_changed = 0
    total_removed = 0
    for fp in files:
        t = pq.read_table(fp)
        rows = t.to_pylist()
        changed = 0
        removed = 0
        for r in rows:
            sr = r.get("semantic_relations")
            if isinstance(sr, list):
                new_sr = [e for e in sr if str(e.get("target_node_id")) in ids]
                if len(new_sr) != len(sr):
                    r["semantic_relations"] = new_sr
                    removed += len(sr) - len(new_sr)
                    changed += 1
            ln = r.get("linked_nodes")
            if isinstance(ln, list):
                new_ln = [x for x in ln if x is not None and str(x) in ids]
                if len(new_ln) != len(ln):
                    r["linked_nodes"] = new_ln
                    removed += len(ln) - len(new_ln)
                    changed += 1
        if changed and not dry_run:
            col_data = {name: [r.get(name) for r in rows] for name in t.column_names}
            new_t = pa.table(col_data, schema=t.schema)
            tmp = fp + ".a109.tmp"
            pq.write_table(new_t, tmp)
            os.replace(tmp, fp)
        if changed:
            print(f"  {os.path.relpath(fp, parquet_dir)}: 改 {changed} 行, 删 {removed} 边")
        total_changed += changed
        total_removed += removed
    return total_changed, total_removed


def check_backup():
    if not os.path.isdir(P_BAK):
        print("!! 未发现 .bak_batch102/ 备份目录，拒绝执行 --apply")
        return False
    baks = glob.glob(os.path.join(P_BAK, "data_knowledge_parquet_*"))
    if not baks:
        print("!! 未发现 parquet 全量备份（data_knowledge_parquet_*），拒绝执行 --apply")
        return False
    print(f"备份目录已确认: {len(baks)} 个")
    return True


def verify(parquet_dir, ids):
    files = glob.glob(os.path.join(parquet_dir, "evol_level=*", "*.parquet"))
    n = sum(pq.read_table(f).num_rows for f in files)
    tot, dang = scan(parquet_dir, ids)
    return n, tot, dang


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=P_PARQUET, help="parquet 目录（默认生产 data/knowledge/parquet）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    ids = load_universe(args.data)
    print(f"存活全集: {len(ids)}")
    n0, tot0, dang0 = verify(args.data, ids)
    print(f"清理前: 节点 {n0}, 总边 {tot0}, 悬空 {dang0}")

    if args.dry_run:
        changed, removed = clean(args.data, ids, dry_run=True)
        print(f"[dry-run] 将改 {changed} 行, 删 {removed} 边")
    elif args.apply:
        if not check_backup():
            sys.exit(2)
        changed, removed = clean(args.data, ids, dry_run=False)
        print(f"[apply] 已改 {changed} 行, 删 {removed} 边")
        n1, tot1, dang1 = verify(args.data, ids)
        print(f"清理后: 节点 {n1}, 总边 {tot1}, 悬空 {dang1}")
        assert n1 == n0, f"节点数变化 {n0} -> {n1}，异常"
        assert dang1 == 0, f"清理后仍有悬空边 {dang1}"
        print("三证据齐：节点数不变 + 悬空归 0 + 清理完成 ✅")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
