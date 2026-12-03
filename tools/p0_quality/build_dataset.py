# -*- coding: utf-8 -*-
"""★493.204B：P0 知识质量判别器 —— 数据集冻结与特征工程（离线只读）。

用法：python tools/p0_quality/build_dataset.py
产出：data/reports/p0_quality/{snapshot,dataset}_<ts>.json|parquet
红线：quality_flag/quality_reason 只作标签，绝不入特征；不写生产数据。
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import sys
import time

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.knowledge_noise_filter import is_path_fragment_word  # noqa: E402
from nucleus.knowledge.KnowledgeQualityScorer import KnowledgeQualityScorer  # noqa: E402

K = os.path.join(ROOT, "data", "knowledge")
OUT = os.path.join(ROOT, "data", "reports", "p0_quality")
os.makedirs(OUT, exist_ok=True)

COLS = ["node_id", "value", "keywords", "importance", "abstraction", "created_at",
        "last_activated", "activation_count", "space_path", "state", "source_organ",
        "frequency_signature", "hebbian_weight", "cooccurrence_count", "conflict_count",
        "verification_history", "trust_score", "quality_flag", "ephemeral"]


def _sha(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()[:16]


def _frag_count(path: str) -> int:
    if not path:
        return 0
    n = 0
    for p in path.strip("/").split("/"):
        if p and is_path_fragment_word(p):
            n += 1
    return n


def _repeat_segments(path: str) -> int:
    if not path:
        return 0
    parts = [p for p in path.strip("/").split("/") if p]
    return max(0, len(parts) - len(set(parts)))


def _noise_words() -> set:
    try:
        return set(KnowledgeQualityScorer()._noise_words)
    except Exception as _e:
        silent_exc(_e, where="build_dataset._noise_words", level="debug")
        return set()


def main() -> int:
    ts = time.strftime("%Y%m%d_%H%M%S")
    _noise = _noise_words()
    _scorer = KnowledgeQualityScorer()
    files_by_level = {}
    files = []
    for lv in ("L1", "L2", "L3"):
        files_by_level[lv] = sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet")))
        files += files_by_level[lv]
    cold_files = sorted(glob.glob(os.path.join(K, "cold", "*.parquet")))

    rows = []
    seen = set()
    snap_files = []
    level_rows = {}
    flag_dist = {}

    def _load(files, level_hint):
        for f in files:
            t = pq.read_table(f)
            snap_files.append({"file": os.path.relpath(f, ROOT), "mtime": os.path.getmtime(f),
                               "sha16": _sha(f), "rows": t.num_rows})
            cols = [c for c in COLS if c in t.column_names]
            _lv_col = "evol_level" if "evol_level" in t.column_names else None
            for r in t.select(cols).to_pylist():
                lv = level_hint or r.get("_lv") or (r.get(_lv_col) if _lv_col else "") or "L1"
                yield r, lv

    for _lv_key in ("L1", "L2", "L3"):
        for r, lv in _load(files_by_level[_lv_key], _lv_key):
            nid = str(r.get("node_id") or "")
            if not nid or nid in seen:
                continue
            seen.add(nid)
            r["_lv"] = lv
            rows.append(r)

    # 冷存只补 hot 没有的 id（避免重复计数）
    for r, lv in _load(cold_files, None):
        nid = str(r.get("node_id") or "")
        if not nid or nid in seen:
            continue
        seen.add(nid)
        r["_lv"] = str(r.get("evol_level") or "L1")
        rows.append(r)

    now = time.time()
    feat = {k: [] for k in (
        "trust_score", "activation_count", "abstraction", "freq_sig_len", "hebbian_weight",
        "has_conflict", "age_hours", "last_seen_days", "value_length", "keyword_count",
        "importance", "source_organ", "state", "evol_level", "has_verification",
        "path_depth", "path_fragment_count", "path_has_brackets", "path_repeat_segments",
        "path_missing", "keyword_avg_len", "keyword_noise_ratio", "has_value",
        "_rule_score", "_label", "_label_aux", "_split_group", "_ts")}
    for r in rows:
        _v = r.get("value") or ""
        _kw = r.get("keywords") or []
        _path = str(r.get("space_path") or "")
        _flag = r.get("quality_flag")
        if _flag in ("suspect", "polluted"):
            lab, aux = 1, 0
        elif _flag == "placeholder_alias":
            lab, aux = -1, 1
        elif _flag == "clean":
            lab, aux = 0, 0
        else:
            lab, aux = -1, 0
        _ts = float(r.get("created_at") or 0.0)
        feat["trust_score"].append(float(r.get("trust_score") or 0.0))
        try:
            import math
            feat["activation_count"].append(math.log1p(max(0, int(r.get("activation_count") or 0))))
        except Exception as _e:
            silent_exc(_e, where="build_dataset.activation_count", level="debug")
            feat["activation_count"].append(0.0)
        feat["abstraction"].append(float(r.get("abstraction") or 0.0))
        feat["freq_sig_len"].append(float(len(str(r.get("frequency_signature") or ""))))
        feat["hebbian_weight"].append(float(r.get("hebbian_weight") or 0.0))
        feat["has_conflict"].append(1.0 if int(r.get("conflict_count") or 0) > 0 else 0.0)
        feat["age_hours"].append(max(0.0, (now - _ts) / 3600.0) if _ts else -1.0)
        _la = float(r.get("last_activated") or 0.0)
        feat["last_seen_days"].append(max(0.0, (now - _la) / 86400.0) if _la else -1.0)
        feat["value_length"].append(float(len(_v)))
        feat["keyword_count"].append(float(len(_kw)))
        feat["importance"].append(str(r.get("importance") or "__missing__"))
        feat["source_organ"].append(str(r.get("source_organ") or "__missing__"))
        feat["state"].append(str(r.get("state") or "__missing__"))
        feat["evol_level"].append(str(r.get("_lv") or "L1"))
        feat["has_verification"].append(1.0 if r.get("verification_history") else 0.0)
        feat["path_missing"].append(1.0 if not _path else 0.0)
        feat["path_depth"].append(float(len([p for p in _path.split("/") if p])) if _path else 0.0)
        feat["path_fragment_count"].append(float(_frag_count(_path)))
        feat["path_has_brackets"].append(
            1.0 if ("(" in _path or "（" in _path or ")" in _path or "）" in _path) else 0.0)
        feat["path_repeat_segments"].append(float(_repeat_segments(_path)))
        _avg = (sum(len(str(k)) for k in _kw) / len(_kw)) if _kw else 0.0
        feat["keyword_avg_len"].append(float(_avg))
        _noise_n = sum(1 for k in _kw if str(k) in _noise) if _kw else 0
        feat["keyword_noise_ratio"].append((_noise_n / len(_kw)) if _kw else 0.0)
        feat["has_value"].append(1.0 if _v.strip() else 0.0)
        # ★493.204D：V-rule 基线（KnowledgeQualityScorer.total_score）
        try:
            _rs = _scorer.score(_v, _kw, str(r.get("source_organ") or ""),
                                _path, float(r.get("trust_score") or 50.0))
            feat["_rule_score"].append(float(_rs.get("total_score", -1)))
        except Exception as _e:
            silent_exc(_e, where="build_dataset.rule_score", level="debug")
            feat["_rule_score"].append(-1.0)
        feat["_label"].append(lab)
        feat["_label_aux"].append(aux)
        _parts = [p for p in _path.strip("/").split("/") if p]
        feat["_split_group"].append("/".join(_parts[:2]) if _parts else "__no_path__")
        feat["_ts"].append(_ts)

    for lv in ("L1", "L2", "L3"):
        level_rows[lv] = sum(1 for r in rows if r["_lv"] == lv)
    for r in rows:
        flag_dist[str(r.get("quality_flag"))] = flag_dist.get(str(r.get("quality_flag")), 0) + 1

    table = pa.table({k: pa.array(v) for k, v in feat.items()})
    dpath = os.path.join(OUT, f"dataset_{ts}.parquet")
    pq.write_table(table, dpath)

    snap = {
        "generated_at": ts, "total_rows": len(rows), "level_rows": level_rows,
        "quality_flag_dist": flag_dist,
        "label_counts": {"clean": sum(1 for x in feat["_label"] if x == 0),
                         "bad": sum(1 for x in feat["_label"] if x == 1),
                         "placeholder_aux": sum(1 for x in feat["_label_aux"] if x == 1),
                         "unlabeled": sum(1 for x in feat["_label"] if x == -1)},
        "files": snap_files, "dataset_file": os.path.basename(dpath),
        "features": [k for k in feat if not k.startswith("_")],
    }
    with open(os.path.join(OUT, f"snapshot_{ts}.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: snap[k] for k in ("total_rows", "level_rows", "label_counts")},
                     ensure_ascii=False))
    print("dataset:", dpath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
