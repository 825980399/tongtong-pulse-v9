# -*- coding: utf-8 -*-
"""★493.205B：无监督离群探针（bge-small ONNX；只读，不碰 FAISS / 不启曈曈）。

用 Python 3.12 运行：
    "D:\\Program Files\\Python312\\python.exe" tools/unsup_probe/probe_outlier.py
产物：data/reports/unsup_probe/{emb_<ts>.npy, probe_<ts>.json}
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time

import numpy as np
import pyarrow.parquet as pq

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
K = os.path.join(ROOT, "data", "knowledge")
MODEL = os.path.join(ROOT, "data", "models", "fast-bge-small-zh-v1.5")
OUT = os.path.join(ROOT, "data", "reports", "unsup_probe")
os.makedirs(OUT, exist_ok=True)
SEED = 20261203


def _load_rows():
    rows, seen = [], set()
    for lv in ("L1", "L2", "L3"):
        for f in sorted(glob.glob(os.path.join(K, "parquet", f"evol_level={lv}", "*.parquet"))):
            t = pq.read_table(f, columns=["node_id", "value", "quality_flag"])
            for r in t.to_pylist():
                nid = str(r.get("node_id") or "")
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                r["_lv"] = lv
                rows.append(r)
    for f in sorted(glob.glob(os.path.join(K, "cold", "*.parquet"))):
        t = pq.read_table(f, columns=["node_id", "value", "quality_flag"])
        for r in t.to_pylist():
            nid = str(r.get("node_id") or "")
            if not nid or nid in seen:
                continue
            seen.add(nid)
            rows.append(r)
    return rows


def _sample(rows):
    rng = np.random.RandomState(SEED)
    by = {"clean_l1": [], "clean_l2": [], "clean_l3": [], "bad": [], "ph": [], "none": []}
    for r in rows:
        q = str(r.get("quality_flag"))
        lv = r.get("_lv", "L1")
        if q == "clean":
            by["clean_" + lv.lower()].append(r)
        elif q in ("suspect", "polluted"):
            by["bad"].append(r)
        elif q == "placeholder_alias":
            by["ph"].append(r)
    out = []
    for key, n in (("clean_l1", 800), ("clean_l2", 1200), ("clean_l3", 500)):
        pool = by[key]
        if len(pool) > n:
            idx = rng.choice(len(pool), n, replace=False)
            out += [pool[i] for i in idx]
        else:
            out += pool
    out += by["bad"] + by["ph"]
    none_pool = [r for r in rows if str(r.get("quality_flag")) in ("None", "NoneType", "")]
    if len(none_pool) > 500:
        idx = rng.choice(len(none_pool), 500, replace=False)
        out += [none_pool[i] for i in idx]
    else:
        out += none_pool
    return out


def main() -> int:
    import onnxruntime as ort
    import psutil
    from tokenizers import Tokenizer
    from sklearn.metrics import roc_auc_score
    from sklearn.neighbors import NearestNeighbors

    ts = time.strftime("%Y%m%d_%H%M%S")
    t_all = time.time()
    p = psutil.Process()
    rss0 = p.memory_info().rss

    rows = _load_rows()
    samp = _sample(rows)
    empty = sum(1 for r in samp if not str(r.get("value") or "").strip())
    samp = [r for r in samp if str(r.get("value") or "").strip()]
    print(f"[205B] 样本={len(samp)} 跳过空正文={empty}")

    tok = Tokenizer.from_file(os.path.join(MODEL, "tokenizer.json"))
    tok.enable_truncation(max_length=512)
    tok.enable_padding(pad_id=0, pad_token="[PAD]")
    sess = ort.InferenceSession(os.path.join(MODEL, "model_optimized.onnx"),
                                providers=["CPUExecutionProvider"])
    in_names = [i.name for i in sess.get_inputs()]
    out_name = sess.get_outputs()[0].name

    embs = []
    B = 32
    t0 = time.time()
    for i in range(0, len(samp), B):
        texts = [str(r.get("value")) for r in samp[i:i + B]]
        encs = tok.encode_batch(texts)
        ids = np.array([e.ids for e in encs], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in in_names:
            feed["token_type_ids"] = np.zeros_like(ids)
        out = sess.run([out_name], feed)[0]
        cls = out[:, 0, :]
        cls = cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-9)
        embs.append(cls.astype(np.float32))
    E = np.vstack(embs)
    emb_sec = time.time() - t0
    np.save(os.path.join(OUT, f"emb_{ts}.npy"), E)

    # kNN（k=10, cosine 距离）
    k = min(10, len(E) - 1)
    nn = NearestNeighbors(n_neighbors=k + 1, metric="cosine").fit(E)
    dist, _ = nn.kneighbors(E)
    knn_score = dist[:, 1:].mean(axis=1)
    centroid = E.mean(axis=0, keepdims=True)
    centroid /= np.maximum(np.linalg.norm(centroid, axis=1, keepdims=True), 1e-9)
    cen_score = 1.0 - (E @ centroid.T).ravel()

    labels = np.array([str(r.get("quality_flag")) for r in samp])
    is_bad = labels == "suspect"
    is_bad |= labels == "polluted"
    is_ph = labels == "placeholder_alias"
    is_clean = labels == "clean"
    is_none = ~(is_bad | is_ph | is_clean)

    def _auc(score, pos_mask):
        m = pos_mask | is_clean
        y = pos_mask[m].astype(int)
        if y.sum() == 0 or y.sum() == len(y):
            return None
        return float(roc_auc_score(y, score[m]))

    res = {
        "generated_at": ts, "rows": int(len(E)), "empty_value_skipped": int(empty),
        "model": os.path.basename(MODEL), "output": out_name,
        "emb_sec": round(emb_sec, 2), "total_sec": round(time.time() - t_all, 2),
        "rss_delta_mb": round((p.memory_info().rss - rss0) / 1024 / 1024, 1),
        "auc_knn": {"clean_vs_bad": _auc(knn_score, is_bad),
                    "clean_vs_placeholder": _auc(knn_score, is_ph),
                    "clean_vs_none": _auc(knn_score, is_none)},
        "auc_centroid": {"clean_vs_bad": _auc(cen_score, is_bad),
                         "clean_vs_placeholder": _auc(cen_score, is_ph),
                         "clean_vs_none": _auc(cen_score, is_none)},
        "group_stats": {},
    }
    for name, m in (("clean", is_clean), ("bad", is_bad), ("placeholder", is_ph), ("none", is_none)):
        if m.sum() == 0:
            continue
        res["group_stats"][name] = {
            "n": int(m.sum()),
            "knn_mean": round(float(knn_score[m].mean()), 4),
            "knn_median": round(float(np.median(knn_score[m])), 4),
            "centroid_mean": round(float(cen_score[m].mean()), 4),
        }
    with open(os.path.join(OUT, f"probe_{ts}.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: res[k] for k in ("rows", "auc_knn", "auc_centroid",
                                          "group_stats", "emb_sec", "rss_delta_mb")},
                     ensure_ascii=False, indent=1))
    print("report:", os.path.join(OUT, f"probe_{ts}.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
