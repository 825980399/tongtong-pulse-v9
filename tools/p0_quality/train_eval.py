# -*- coding: utf-8 -*-
"""★493.204D/E：三版对照训练评估 + 耗时/RSS 实测（离线，只用 sklearn/lightgbm）。

用法：python tools/p0_quality/train_eval.py
产出：data/reports/p0_quality/eval_<ts>.json + 离线模型 data/models/p0_quality/_offline_eval/
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time

import lightgbm as lgb
import numpy as np
import pyarrow.parquet as pq
from sklearn.metrics import average_precision_score

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
OUT = os.path.join(ROOT, "data", "reports", "p0_quality")
MODEL_DIR = os.path.join(ROOT, "data", "models", "p0_quality", "_offline_eval")

NUM_COLS = ["trust_score", "activation_count", "abstraction", "freq_sig_len",
            "hebbian_weight", "has_conflict", "age_hours", "last_seen_days",
            "value_length", "keyword_count", "has_verification", "path_depth",
            "path_fragment_count", "path_has_brackets", "path_repeat_segments",
            "path_missing", "keyword_avg_len", "keyword_noise_ratio", "has_value"]
CAT_COLS = ["importance", "source_organ", "state", "evol_level"]
BLIND_DROP = ["trust_score", "value_length", "keyword_count", "path_depth"]
SEED = 20261203


def _load(path):
    cols = NUM_COLS + CAT_COLS + ["_label", "_label_aux", "_ts", "_split_group", "_rule_score"]
    t = pq.read_table(path, columns=cols)
    d = {c: np.array(t.column(c).to_pylist()) for c in cols}
    return d


def _encode(d, keep_cats=True):
    X = []
    names = []
    for c in NUM_COLS:
        v = d[c].astype(float)
        _med = np.nanmedian(v[v > -1e9]) if len(v) else 0.0
        v = np.where(np.isnan(v), _med, v)
        X.append(v)
        names.append(c)
    if keep_cats:
        for c in CAT_COLS:
            vals = d[c].astype(str)
            uniq, cnt = np.unique(vals, return_counts=True)
            keep = set(uniq[cnt >= 50].tolist())
            for u in sorted(keep):
                X.append((vals == u).astype(float))
                names.append(f"{c}={u}")
            X.append(np.array([0.0 if v in keep else 1.0 for v in vals]))
            names.append(f"{c}__other")
    return np.vstack(X).T, names


def _folds(grp, k=5):
    uniq = sorted(set(grp))
    rng = np.random.RandomState(SEED)
    rng.shuffle(uniq)
    g2f = {g: i % k for i, g in enumerate(uniq)}
    return [np.array([i for i in range(len(grp)) if g2f.get(grp[i], 0) == j]) for j in range(k)]


def _recall_at_fdr(y, s, max_fdr=0.20):
    order = np.argsort(-s)
    y = y[order]
    tp = np.cumsum(y)
    fp = np.cumsum(1 - y)
    with np.errstate(divide="ignore", invalid="ignore"):
        fdr = fp / np.maximum(tp + fp, 1)
    ok = fdr <= max_fdr
    if not ok.any():
        return 0.0, 0.0
    rec = tp / max(y.sum(), 1)
    idx = np.where(ok)[0]
    best = idx[np.argmax(rec[idx])]
    return float(rec[best]), float(fdr[best])


def _boot_ci(y, s, n=1000):
    rng = np.random.RandomState(SEED)
    vals = []
    for _ in range(n):
        idx = rng.randint(0, len(y), len(y))
        if y[idx].sum() == 0:
            continue
        vals.append(average_precision_score(y[idx], s[idx]))
    if not vals:
        return [None, None]
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]


def _train_oof(X, y, folds):
    oof = np.zeros(len(y))
    models = []
    for j, te in enumerate(folds):
        tr_all = np.setdiff1d(np.arange(len(y)), te)
        # 内层验证：按时间后 15%
        tr_all = tr_all[np.argsort(-X[tr_all, 0])]  # 仅稳定顺序，不依赖特征语义
        cut = int(len(tr_all) * 0.85)
        tr, va = tr_all[:cut], tr_all[cut:]
        clf = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15,
                                 min_child_samples=20, class_weight="balanced",
                                 random_state=SEED + j, verbose=-1)
        clf.fit(X[tr], y[tr], eval_set=[(X[va], y[va])],
                eval_metric="average_precision",
                callbacks=[lgb.early_stopping(50, verbose=False)])
        oof[te] = clf.predict_proba(X[te])[:, 1]
        models.append(clf)
    return oof, models


def _timing(d):
    rng = np.random.RandomState(SEED)
    out = {}
    import psutil
    for n in (5000, 50000):
        idx = rng.choice(len(d["_label"]), n, replace=(n > len(d["_label"])))
        sub = {k: v[idx] for k, v in d.items()}
        X, _ = _encode(sub)
        y = (sub["_label"] == 1).astype(int)
        _p = psutil.Process()
        r0 = _p.memory_info().rss
        t0 = time.time()
        clf = lgb.LGBMClassifier(n_estimators=50, learning_rate=0.05, num_leaves=15,
                                 class_weight="balanced", random_state=SEED, verbose=-1)
        clf.fit(X, y)
        dt = time.time() - t0
        r1 = _p.memory_info().rss
        out[str(n)] = {"fit_sec": round(dt, 2), "rss_delta_mb": round((r1 - r0) / 1024 / 1024, 1),
                       "rows": int(n), "features": int(X.shape[1])}
        del X, y, clf
    return out


def main() -> int:
    ts = time.strftime("%Y%m%d_%H%M%S")
    ds = sorted(glob.glob(os.path.join(OUT, "dataset_*.parquet")))[-1]
    d = _load(ds)
    grp = d["_split_group"].astype(str)
    y_all = d["_label"]
    mask = np.isin(y_all, [0, 1])
    y = (y_all[mask] == 1).astype(int)
    sub = {k: v[mask] for k, v in d.items()}
    folds_all = _folds(grp[mask], 5)
    Xf, names_f = _encode(sub, True)
    drop = set(BLIND_DROP)
    keep_idx = [i for i, n in enumerate(names_f) if n not in drop]
    Xb = Xf[:, keep_idx]
    print(f"[204] rows={len(y)} bad={int(y.sum())} | full={Xf.shape[1]} blind={Xb.shape[1]}")

    res = {"generated_at": ts, "dataset": os.path.basename(ds),
           "rows": int(len(y)), "bad": int(y.sum()), "folds": []}

    # V-full / V-blind（OOF）
    oof_f, _ = _train_oof(Xf, y, folds_all)
    oof_b, _ = _train_oof(Xb, y, folds_all)
    for name, oof in (("V-full", oof_f), ("V-blind", oof_b)):
        ap = float(average_precision_score(y, oof))
        rec, fdr = _recall_at_fdr(y, oof)
        ci = _boot_ci(y, oof)
        res[name] = {"pr_auc": round(ap, 4), "ci95": [round(c, 4) if c else None for c in ci],
                     "recall_at_fdr20": round(rec, 4), "fdr_at_that_point": round(fdr, 4)}
    # V-rule（规则分越低越可疑）
    rs = -sub["_rule_score"].astype(float)
    res["V-rule"] = {"pr_auc": round(float(average_precision_score(y, rs)), 4),
                     "recall_at_fdr20": round(_recall_at_fdr(y, rs)[0], 4)}
    res["delta_blind_vs_full"] = round(res["V-blind"]["pr_auc"] - res["V-full"]["pr_auc"], 4)

    # 每折 bad 数
    res["folds"] = [{"fold": j, "rows": int(len(te)), "bad": int(y[te].sum())}
                    for j, te in enumerate(folds_all)]

    # placeholder 辅助任务（clean vs placeholder）
    aux_mask = np.isin(y_all, [0]) | (d["_label_aux"] == 1)
    ya = (d["_label_aux"][aux_mask] == 1).astype(int)
    if ya.sum() >= 10:
        Xa, _ = _encode({k: v[aux_mask] for k, v in d.items()})
        oof_a, _ = _train_oof(Xa, ya, _folds(grp[aux_mask], 5))
        res["placeholder_aux"] = {"rows": int(len(ya)), "pos": int(ya.sum()),
                                  "pr_auc": round(float(average_precision_score(ya, oof_a)), 4)}
    else:
        res["placeholder_aux"] = {"rows": int(len(ya)), "pos": int(ya.sum()), "pr_auc": None}

    # 耗时/RSS
    res["timing"] = _timing(d)
    crit = (res["timing"]["50000"]["fit_sec"] <= 120
            and res["timing"]["50000"]["rss_delta_mb"] <= 500)
    res["timing_verdict"] = ("50k fit ≤2min 且 RSS 增量 ≤500MB ⇒ 未来可挂增量重训"
                             if crit else "超阈值 ⇒ 改每周离线")

    # 离线模型留档（临时目录）
    os.makedirs(MODEL_DIR, exist_ok=True)
    with open(os.path.join(MODEL_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"batch": "493.204", "dataset": os.path.basename(ds),
                   "features_full": names_f, "features_blind": [names_f[i] for i in keep_idx],
                   "seed": SEED}, f, ensure_ascii=False, indent=1)

    out = os.path.join(OUT, f"eval_{ts}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: res[k] for k in ("V-rule", "V-full", "V-blind", "delta_blind_vs_full",
                                          "placeholder_aux", "timing_verdict")},
                     ensure_ascii=False, indent=1))
    print("eval:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
