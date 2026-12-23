#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.423 停框批 · 清理测试轮跨存储残留（A162 旧节点 + A163 旁路/派生/状态）

⚠ 停框批：仅在曈曈已停止、无 python 主进程占用 data/ 时执行。
只清测试问句/测试 cid 产生的存量残迹，不改任何代码、不重建索引、不删其他数据。

用法：
  python tools\\m423_clean_test_artifacts.py --root .                         # dry-run 只读
  python tools\\m423_clean_test_artifacts.py --root . --apply --backup-dir .bak_batch423\\apply_<ts>
  python tools\\m423_clean_test_artifacts.py --root tmp\\v423stop\\sandbox --apply --backup-dir tmp\\v423stop\\sandbox_bak

清理清单（逐项带锚点校验，缺失即视为已清/幂等）：
  K1 pulse_l1_snapshot.json    删 node:5008b71bf450a9ce（value=请确认本周值班安排）
  K2 parquet L1                删同 node_id 行；L2/L3 必须无此节点
  K3 cold.tombstone/index      加墓碑 node:5008...，摘 cold.index；冷 parquet 行保留由墓碑屏蔽
  K4 vectors.npz/meta          删该 node_id 对应向量行与 meta 映射
  K5 snapshot_meta_state.json  删 emotion_timeline 测试条 + QICA star_live_20261223_422_s1 会话
  S1 semantic_lessons.json     删 7db53a9370 / 42c83d038c（按内容二次确认）
  S2 verification_learning.json 删 4 条测试条目（vl_1798010772823_2000 / 823_2000 / 9232386_2000 / 9233305_2000）
  S3 experience_pool.json      删 3 条语义综合优化派生条目（含 17:53:10 停机前派生）
  S4 context/inference_trace.json 删 2 条星轨测试 trace（其余 trace 保留）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

TARGET_NODE_ID = "node:5008b71bf450a9ce"
TARGET_NODE_VALUE = "请确认本周值班安排"
TEST_QUESTIONS = ("请确认本周值班安排", "请确认明天上午的值班人员")
TEST_CIDS = ("ctx:web:1798010766386:1", "ctx:web:1798019225801:1")
TEST_SESSION = "star_live_20261223_422_s1"
SEMANTIC_LESSON_KEYS = ("7db53a9370", "42c83d038c")
VERIFICATION_IDS = (
    "vl_1798010772823_2000",
    "vl_1798010773835_2000",
    "vl_1798019232386_2000",
    "vl_1798019233305_2000",
)
EXPERIENCE_IDS = (
    "exp_1798011084378_1423",
    "exp_1798014786807_1424",
    "exp_1798019590273_1425",
)

REL_SNAPSHOT = "data/knowledge/pulse_l1_snapshot.json"
REL_PARQUET = "data/knowledge/parquet"
REL_COLD = "data/knowledge/cold"
REL_COLD_INDEX = "data/knowledge/cold.index.json"
REL_TOMBSTONE = "data/knowledge/cold.tombstone.json"
REL_VEC = "data/knowledge/vectors.npz"
REL_VEC_META = "data/knowledge/vectors_meta.json"
REL_META_STATE = "data/knowledge/snapshot_meta_state.json"
REL_LESSONS = "data/semantic_lessons.json"
REL_VERIF = "data/verification_learning.json"
REL_EXP = "data/experience/experience_pool.json"
REL_TRACE = "data/context/inference_trace.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _dump_like(original_path: Path, obj) -> bytes:
    """尽量保持原文件排版：多行文件 indent=2 + 原换行风格；单行紧凑文件保持单行。"""
    raw = original_path.read_bytes()
    has_lf = b"\n" in raw
    crlf = b"\r\n" in raw
    trailing_nl = raw.endswith(b"\n")
    if has_lf:
        text = json.dumps(obj, ensure_ascii=False, indent=2)
        if crlf:
            text = text.replace("\n", "\r\n")
        if trailing_nl:
            text += "\r\n" if crlf else "\n"
    else:
        text = json.dumps(obj, ensure_ascii=False)
    return text.encode("utf-8")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + f".tmp_m423_{os.getpid()}")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _write_json_atomic(path: Path, obj) -> None:
    _atomic_write_bytes(path, _dump_like(path, obj))


def _backup_paths(root: Path, backup_dir: Path, paths: list[Path]) -> dict:
    if backup_dir.exists() and any(backup_dir.iterdir()):
        raise RuntimeError(f"备份目录已存在且非空，拒绝覆盖：{backup_dir}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for p in paths:
        rel = p.relative_to(root)
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        h_orig = _sha256(p)
        h_bak = _sha256(dst)
        if h_orig != h_bak:
            raise RuntimeError(f"备份哈希不一致：{rel}")
        manifest.append(f"{h_orig}  {rel.as_posix()}  {p.stat().st_size}")
    manifest_path = backup_dir / "SHA256_MANIFEST.txt"
    manifest_path.write_text("\n".join(manifest) + "\n", encoding="utf-8")
    return {"backup_dir": str(backup_dir), "files": len(manifest),
            "manifest": str(manifest_path), "manifest_sha256": _sha256(manifest_path)}


def _find_parquet(root: Path, level: str) -> list[Path]:
    d = root / REL_PARQUET / f"evol_level={level}"
    return sorted(d.glob("*.parquet"))


def _scan_text(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _check_no_test_text(label: str, text: str) -> None:
    hits = []
    for token in (*TEST_QUESTIONS, TEST_SESSION, *TEST_CIDS):
        if token in text:
            hits.append(token)
    if hits:
        raise RuntimeError(f"{label} 清理后仍命中测试字样：{hits}")


def run(root: Path, apply: bool, backup_dir: Path | None, report: Path | None) -> dict:
    root = root.resolve()
    if not (root / "data").is_dir():
        raise RuntimeError(f"root/data 不存在：{root}")

    p_snap = root / REL_SNAPSHOT
    p_cold_idx = root / REL_COLD_INDEX
    p_tomb = root / REL_TOMBSTONE
    p_vec = root / REL_VEC
    p_vec_meta = root / REL_VEC_META
    p_meta = root / REL_META_STATE
    p_lessons = root / REL_LESSONS
    p_verif = root / REL_VERIF
    p_exp = root / REL_EXP
    p_trace = root / REL_TRACE
    l1_files = _find_parquet(root, "L1")
    l2_files = _find_parquet(root, "L2")
    l3_files = _find_parquet(root, "L3")
    if len(l1_files) != 1 or not l2_files or not l3_files:
        raise RuntimeError(f"parquet 文件布局异常 L1={len(l1_files)} L2={len(l2_files)} L3={len(l3_files)}")
    p_l1 = l1_files[0]
    cold_files = sorted((root / REL_COLD).glob("*.parquet"))
    if not cold_files:
        raise RuntimeError("cold parquet 不存在")

    for p in (p_snap, p_cold_idx, p_tomb, p_vec, p_vec_meta, p_meta,
              p_lessons, p_verif, p_exp, p_trace, p_l1):
        if not p.is_file():
            raise RuntimeError(f"缺少目标文件：{p}")

    summary: dict = {"mode": "apply" if apply else "dry_run", "root": str(root),
                     "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "changes": {}}
    changed_paths: list[Path] = []

    # ---------- 预读 & 计算计划（任何守卫失败都在写盘前抛出）----------
    # K1 snapshot
    snap = _read_json(p_snap)
    nodes = snap.get("nodes") or []
    snap_hits = [n for n in nodes if n.get("node_id") == TARGET_NODE_ID]
    for n in snap_hits:
        if str(n.get("value", "")) != TARGET_NODE_VALUE:
            raise RuntimeError(f"snapshot 目标节点值不符：{n.get('value')!r}")
    other_test_nodes = [n.get("node_id") for n in nodes
                        if n.get("node_id") != TARGET_NODE_ID
                        and any(q in _scan_text(n) for q in TEST_QUESTIONS)]
    if other_test_nodes:
        raise RuntimeError(f"snapshot 出现清单外测试问句节点：{other_test_nodes[:5]}")
    new_nodes = [n for n in nodes if n.get("node_id") != TARGET_NODE_ID]
    snap_before = {"nodes": len(nodes), "l1_count": snap.get("l1_count")}
    snap_after = {"nodes": len(new_nodes), "l1_count": len(new_nodes)}
    snap_removed = len(nodes) - len(new_nodes)
    summary["changes"]["K1_snapshot"] = {"before": snap_before, "after": snap_after,
                                          "removed": snap_removed}
    if snap_removed:
        snap["nodes"] = new_nodes
        snap["l1_count"] = len(new_nodes)
        changed_paths.append(p_snap)

    # K2 parquet L1/L2/L3
    t_l1 = pq.read_table(p_l1)
    ids_l1 = t_l1["node_id"].to_pylist()
    hit_idx = [i for i, x in enumerate(ids_l1) if x == TARGET_NODE_ID]
    if len(hit_idx) > 1:
        raise RuntimeError(f"parquet L1 目标 node 出现多次：{len(hit_idx)}")
    if hit_idx:
        row_val = t_l1["value"][hit_idx[0]].as_py()
        if str(row_val or "") != TARGET_NODE_VALUE:
            raise RuntimeError(f"parquet L1 目标值不符：{row_val!r}")
    # 全表扫描删除前的测试问句（除目标行外应无）
    for i, v in enumerate(t_l1["value"].to_pylist()):
        if i == (hit_idx[0] if hit_idx else -1):
            continue
        if any(q in str(v or "") for q in TEST_QUESTIONS) or any(
                q in str(t_l1["space_path"][i].as_py() or "") for q in TEST_QUESTIONS):
            raise RuntimeError(f"parquet L1 第 {i} 行出现清单外测试问句：{str(v)[:80]}")
    for lv, files in (("L2", l2_files), ("L3", l3_files)):
        for f in files:
            tt = pq.read_table(f, columns=["node_id", "value", "space_path"])
            for i, nid in enumerate(tt["node_id"].to_pylist()):
                if nid == TARGET_NODE_ID:
                    raise RuntimeError(f"parquet {lv} 意外出现目标节点")
                v = str(tt["value"][i].as_py() or "")
                sp = str(tt["space_path"][i].as_py() or "")
                if any(q in v or q in sp for q in TEST_QUESTIONS):
                    raise RuntimeError(f"parquet {lv} 意外出现测试问句节点 {nid}")
    l1_before = t_l1.num_rows
    l1_after = l1_before - len(hit_idx)
    summary["changes"]["K2_parquet"] = {"l1_before": l1_before, "l1_after": l1_after,
                                        "removed_rows": len(hit_idx)}
    if hit_idx:
        mask = pa.array([x != TARGET_NODE_ID for x in ids_l1])
        new_t = t_l1.filter(mask)
        if new_t.schema != t_l1.schema:
            raise RuntimeError("parquet filter 后 schema 变化")
        tmp_pq = p_l1.with_name(p_l1.name + f".tmp_m423_{os.getpid()}")
        pq.write_table(new_t, tmp_pq)
        # 写后校验通过后再替换：先留临时文件，真正替换延迟到备份后
        summary["_pending_parquet_tmp"] = str(tmp_pq)
        summary["_pending_parquet_dst"] = str(p_l1)
        changed_paths.append(p_l1)

    # K3 tombstone + cold.index
    tomb = _read_json(p_tomb)
    if not isinstance(tomb, dict):
        raise RuntimeError("cold.tombstone.json 非 dict")
    tomb_added = 0
    if TARGET_NODE_ID not in tomb:
        chash = ""
        if snap_hits:
            chash = str(snap_hits[0].get("checksum", "") or "")
        tomb[TARGET_NODE_ID] = {"ts": time.time(), "reason": "m423_test_artifact_cleanup",
                                "chash": chash}
        tomb_added = 1
        changed_paths.append(p_tomb)
    cold_idx = _read_json(p_cold_idx)
    if not isinstance(cold_idx, dict):
        raise RuntimeError("cold.index.json 非 dict")
    cold_idx_removed = 1 if TARGET_NODE_ID in cold_idx else 0
    if cold_idx_removed:
        del cold_idx[TARGET_NODE_ID]
        changed_paths.append(p_cold_idx)
    summary["changes"]["K3_cold"] = {"tombstone_added": tomb_added,
                                      "cold_index_removed": cold_idx_removed,
                                      "cold_parquet_row_kept": True}

    # K4 vectors
    vm = _read_json(p_vec_meta)
    node_ids = list(vm.get("node_ids") or [])
    vec_hit = [i for i, x in enumerate(node_ids) if x == TARGET_NODE_ID]
    if len(vec_hit) > 1:
        raise RuntimeError(f"vectors_meta 目标出现多次：{vec_hit}")
    nparr = np.load(p_vec, allow_pickle=False)
    try:
        if "matrix" not in nparr.files:
            raise RuntimeError("vectors.npz 缺 matrix")
        matrix = np.array(nparr["matrix"], copy=True)
    finally:
        nparr.close()
    if matrix.shape[0] != len(node_ids):
        raise RuntimeError(f"vectors 行数不一致 matrix={matrix.shape[0]} meta={len(node_ids)}")
    vec_before = {"count": vm.get("count"), "matrix_rows": int(matrix.shape[0])}
    vec_after = {"count": len(node_ids) - len(vec_hit),
                 "matrix_rows": int(matrix.shape[0]) - len(vec_hit)}
    summary["changes"]["K4_vectors"] = {"before": vec_before, "after": vec_after,
                                         "removed": len(vec_hit)}
    if vec_hit:
        idx = vec_hit[0]
        new_matrix = np.delete(matrix, idx, axis=0).astype(matrix.dtype, copy=False)
        new_ids = [x for i, x in enumerate(node_ids) if i != idx]
        new_vm = dict(vm)
        new_vm["count"] = len(new_ids)
        new_vm["node_ids"] = new_ids
        for k in ("text_hash", "updated"):
            if isinstance(new_vm.get(k), dict):
                new_vm[k].pop(TARGET_NODE_ID, None)
        tmp_vec = p_vec.with_name(p_vec.name + f".tmp_m423_{os.getpid()}.npz")
        np.savez(tmp_vec, matrix=new_matrix)
        tmp_meta = p_vec_meta.with_name(p_vec_meta.name + f".tmp_m423_{os.getpid()}")
        tmp_meta.write_bytes(json.dumps(new_vm, ensure_ascii=False).encode("utf-8"))
        summary["_pending_vec"] = {
            "vec_tmp": str(tmp_vec), "vec_dst": str(p_vec),
            "meta_tmp": str(tmp_meta), "meta_dst": str(p_vec_meta),
        }
        changed_paths.extend([p_vec, p_vec_meta])

    # K5 snapshot_meta_state
    meta = _read_json(p_meta)
    extra = meta.get("extra_state") or {}
    et = extra.get("emotion_timeline") or []
    et_keep = [e for e in et if not (
        isinstance(e, dict) and str(e.get("content", "")) in TEST_QUESTIONS)]
    et_removed = len(et) - len(et_keep)
    qica = ((extra.get("organ_states") or {}).get("QICA") or {})
    sh = qica.get("session_histories")
    sh_removed = []
    if isinstance(sh, dict):
        for k in list(sh.keys()):
            if k == TEST_SESSION or any(q in _scan_text(sh[k]) for q in TEST_QUESTIONS):
                del sh[k]
                sh_removed.append(k)
    if et_removed:
        extra["emotion_timeline"] = et_keep
    meta_changed = bool(et_removed or sh_removed)
    if meta_changed:
        _check_no_test_text("snapshot_meta_state(计划)", _scan_text(meta))
        changed_paths.append(p_meta)
    summary["changes"]["K5_snapshot_meta"] = {
        "emotion_timeline_removed": et_removed,
        "session_histories_removed": sh_removed,
    }

    # S1 semantic_lessons
    lessons = _read_json(p_lessons)
    if not isinstance(lessons, dict):
        raise RuntimeError("semantic_lessons.json 非 dict")
    lesson_removed = []
    for k in list(lessons.keys()):
        v = lessons.get(k)
        if k in SEMANTIC_LESSON_KEYS or (isinstance(v, dict) and str(v.get("content", "")) in TEST_QUESTIONS):
            if not (isinstance(v, dict) and str(v.get("content", "")) in TEST_QUESTIONS):
                raise RuntimeError(f"semantic_lessons 键 {k} 内容不是测试问句：{str(v)[:80]}")
            del lessons[k]
            lesson_removed.append(k)
    summary["changes"]["S1_semantic_lessons"] = {
        "before": len(lessons) + len(lesson_removed), "after": len(lessons),
        "removed": lesson_removed,
    }
    if lesson_removed:
        _check_no_test_text("semantic_lessons(计划)", _scan_text(lessons))
        changed_paths.append(p_lessons)

    # S2 verification_learning
    verif = _read_json(p_verif)
    entries = verif.get("entries") or []
    verif_removed = []
    keep_entries = []
    for e in entries:
        if not isinstance(e, dict):
            keep_entries.append(e)
            continue
        if e.get("id") in VERIFICATION_IDS or str(e.get("input_summary", "")) in TEST_QUESTIONS:
            if str(e.get("input_summary", "")) not in TEST_QUESTIONS:
                raise RuntimeError(f"verification_learning {e.get('id')} 非测试问句：{str(e)[:100]}")
            verif_removed.append(e.get("id"))
        else:
            keep_entries.append(e)
    summary["changes"]["S2_verification_learning"] = {
        "before": len(entries), "after": len(keep_entries), "removed": verif_removed,
    }
    if verif_removed:
        verif["entries"] = keep_entries
        _check_no_test_text("verification_learning(计划)", _scan_text(verif))
        changed_paths.append(p_verif)

    # S3 experience_pool
    exp = _read_json(p_exp)
    exps = exp.get("experiences") or []
    exp_removed = []
    keep_exps = []
    for e in exps:
        if not isinstance(e, dict):
            keep_exps.append(e)
            continue
        summary_text = str(e.get("summary", ""))
        is_test_summary = any(q in summary_text for q in TEST_QUESTIONS)
        if e.get("id") in EXPERIENCE_IDS or is_test_summary:
            if not is_test_summary:
                raise RuntimeError(f"experience_pool {e.get('id')} 摘要不含测试问句：{summary_text[:100]}")
            exp_removed.append(e.get("id"))
        else:
            keep_exps.append(e)
    summary["changes"]["S3_experience_pool"] = {
        "before": len(exps), "after": len(keep_exps), "removed": exp_removed,
    }
    if exp_removed:
        exp["experiences"] = keep_exps
        _check_no_test_text("experience_pool(计划)", _scan_text(exp))
        changed_paths.append(p_exp)

    # S4 inference_trace
    trace = _read_json(p_trace)
    traces = trace.get("traces") or []
    trace_removed = []
    keep_traces = []
    for t in traces:
        if isinstance(t, dict) and str(t.get("question", "")) in TEST_QUESTIONS and str(t.get("user_name", "")) == "星轨":
            trace_removed.append({"ts": t.get("timestamp"), "q": t.get("question")})
        else:
            keep_traces.append(t)
    summary["changes"]["S4_inference_trace"] = {
        "before": len(traces), "after": len(keep_traces), "removed": trace_removed,
    }
    if trace_removed:
        trace["traces"] = keep_traces
        trace["total_count"] = len(keep_traces)
        _check_no_test_text("inference_trace(计划)", _scan_text(trace))
        changed_paths.append(p_trace)

    if not apply:
        summary["would_change_files"] = [str(p.relative_to(root)) for p in changed_paths]
        plan_counts = {
            "snapshot_node": snap_removed,
            "parquet_l1_row": len(hit_idx),
            "vector_row": len(vec_hit),
            "tombstone_added": tomb_added,
            "cold_index_removed": cold_idx_removed,
            "emotion_timeline_removed": et_removed,
            "session_histories_removed": len(sh_removed),
            "semantic_lessons_removed": len(lesson_removed),
            "verification_learning_removed": len(verif_removed),
            "experience_pool_removed": len(exp_removed),
            "inference_trace_removed": len(trace_removed),
        }
        summary["planned_counts"] = plan_counts
        summary["planned_total_change"] = sum(plan_counts.values())
        # 清理临时文件（dry-run 不写盘；K2/K4 预写临时文件也必须回收）
        tmp_pq = summary.pop("_pending_parquet_tmp", None)
        if tmp_pq and Path(tmp_pq).exists():
            Path(tmp_pq).unlink()
        summary.pop("_pending_parquet_dst", None)
        pend_vec = summary.pop("_pending_vec", None)
        if pend_vec:
            for _k in ("vec_tmp", "meta_tmp"):
                _p = Path(pend_vec.get(_k, ""))
                if _p.is_file():
                    _p.unlink()
        if report:
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    # ---------- apply：先备份，再提交 ----------
    backup_targets = sorted({p for p in changed_paths})
    # 即使无变化也备份一次，保证交付可核
    backup_info = None
    if backup_dir is not None:
        backup_info = _backup_paths(root, backup_dir.resolve(), backup_targets)
    summary["backup"] = backup_info

    # 写 JSON 类文件
    if snap_removed:
        _write_json_atomic(p_snap, snap)
    if tomb_added:
        _write_json_atomic(p_tomb, tomb)
    if cold_idx_removed:
        _write_json_atomic(p_cold_idx, cold_idx)
    if meta_changed:
        _write_json_atomic(p_meta, meta)
    if lesson_removed:
        _write_json_atomic(p_lessons, lessons)
    if verif_removed:
        _write_json_atomic(p_verif, verif)
    if exp_removed:
        _write_json_atomic(p_exp, exp)
    if trace_removed:
        _write_json_atomic(p_trace, trace)

    # 写 parquet
    tmp_pq = summary.pop("_pending_parquet_tmp", None)
    summary.pop("_pending_parquet_dst", None)
    if tmp_pq:
        os.replace(tmp_pq, p_l1)

    # 写 vectors
    pend_vec = summary.pop("_pending_vec", None)
    if pend_vec:
        os.replace(pend_vec["vec_tmp"], p_vec)
        os.replace(pend_vec["meta_tmp"], p_vec_meta)

    # ---------- 写后复核 ----------
    post = {}
    s2 = _read_json(p_snap)
    post["snapshot"] = {"nodes": len(s2.get("nodes") or []),
                        "l1_count": s2.get("l1_count"),
                        "target_present": any(n.get("node_id") == TARGET_NODE_ID for n in s2.get("nodes") or [])}
    _check_no_test_text("snapshot(post)", _scan_text(s2.get("nodes") or []))
    t2 = pq.read_table(p_l1)
    post["parquet_l1"] = {"rows": t2.num_rows,
                          "target_present": TARGET_NODE_ID in t2["node_id"].to_pylist()}
    for lv, files in (("L2", l2_files), ("L3", l3_files)):
        post[f"parquet_{lv}"] = {"rows": sum(pq.read_table(f).num_rows for f in files)}
    # cold 一致性
    main_ids = set()
    for f in _find_parquet(root, "L1") + l2_files + l3_files:
        main_ids.update(pq.read_table(f, columns=["node_id"]).column("node_id").to_pylist())
    cold_ids = set()
    for f in cold_files:
        cold_ids.update(pq.read_table(f, columns=["node_id"]).column("node_id").to_pylist())
    tomb_set = set(_read_json(p_tomb).keys())
    cidx = _read_json(p_cold_idx)
    post["cold"] = {
        "index_len": len(cidx), "cold_ids": len(cold_ids), "tombstone": len(tomb_set),
        "target_in_index": TARGET_NODE_ID in cidx,
        "target_in_tomb": TARGET_NODE_ID in tomb_set,
        "cold_only": len(cold_ids - main_ids - tomb_set),
        "index_eq": len(cidx) == len(cold_ids) - len(cold_ids & tomb_set),
    }
    vm2 = _read_json(p_vec_meta)
    with np.load(p_vec, allow_pickle=False) as _npz2:
        arr2 = np.array(_npz2["matrix"], copy=True)
    post["vectors"] = {"count": vm2.get("count"), "node_ids": len(vm2.get("node_ids") or []),
                       "matrix_rows": int(arr2.shape[0]),
                       "target_present": TARGET_NODE_ID in (vm2.get("node_ids") or []),
                       "unique": len(set(vm2.get("node_ids") or [])) == len(vm2.get("node_ids") or [])}
    _check_no_test_text("vectors_meta(post)", _scan_text(vm2))
    m2 = _read_json(p_meta)
    _check_no_test_text("snapshot_meta_state(post)", _scan_text(m2))
    post["snapshot_meta"] = {"emotion_timeline": len((m2.get("extra_state") or {}).get("emotion_timeline") or []),
                              "session_histories": list(((m2.get("extra_state") or {}).get("organ_states") or {}).get("QICA", {}).get("session_histories", {}).keys())}
    l2 = _read_json(p_lessons)
    _check_no_test_text("semantic_lessons(post)", _scan_text(l2))
    post["semantic_lessons"] = len(l2)
    v2 = _read_json(p_verif)
    _check_no_test_text("verification_learning(post)", _scan_text(v2))
    post["verification_learning"] = len(v2.get("entries") or [])
    e2 = _read_json(p_exp)
    _check_no_test_text("experience_pool(post)", _scan_text(e2))
    post["experience_pool"] = len(e2.get("experiences") or [])
    tr2 = _read_json(p_trace)
    _check_no_test_text("inference_trace(post)", _scan_text(tr2))
    post["inference_trace"] = {"traces": len(tr2.get("traces") or []), "total_count": tr2.get("total_count")}
    summary["post"] = post
    summary["changed_files"] = sorted(str(p.relative_to(root)) for p in changed_paths)
    summary["unchanged"] = not changed_paths
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description="493.423 停框批：清理测试轮跨存储残留")
    ap.add_argument("--root", default=".", help="项目根目录（含 data/；沙盘传副本根）")
    ap.add_argument("--apply", action="store_true", help="真正写盘（默认 dry-run）")
    ap.add_argument("--backup-dir", default="", help="apply 时的备份目录（必须在 data/ 之外）")
    ap.add_argument("--report", default="", help="可选：输出 JSON 报告路径")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    bdir = Path(a.backup_dir).resolve() if a.backup_dir else None
    if a.apply and not bdir:
        raise SystemExit("apply 必须显式提供 --backup-dir（禁止无备份写盘）")
    if bdir is not None and bdir.is_relative_to(root / "data"):
        raise SystemExit("--backup-dir 不得位于 data/ 内")
    rep = Path(a.report).resolve() if a.report else None
    try:
        s = run(root, a.apply, bdir, rep)
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    ok = True
    if a.apply:
        p = s.get("post", {})
        ok = (not p.get("snapshot", {}).get("target_present")
              and not p.get("parquet_l1", {}).get("target_present")
              and p.get("parquet_l1", {}).get("rows") == s["changes"]["K2_parquet"]["l1_after"]
              and p.get("vectors", {}).get("target_present") is False
              and p.get("vectors", {}).get("matrix_rows") == p.get("vectors", {}).get("node_ids")
              and p.get("cold", {}).get("cold_only") == 0
              and p.get("cold", {}).get("index_eq") is True)
    print(f"RESULT {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())