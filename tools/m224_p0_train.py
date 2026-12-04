# -*- coding: utf-8 -*-
"""★493.224C：P0 知识质量判别器训练/评估（离线；默认 dry-run）。

用法：
    python tools/m224_p0_train.py [--apply] [--incremental]
产出（--apply）：
    data/models/p0_quality_discriminator.pkl
    data/models/p0_versions.json
    data/reports/m224_ab.json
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
sys.path.insert(0, ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.knowledge.quality_discriminator import (  # noqa: E402
    FEATURE_NAMES, extract_features, rule_delete_label)

K = os.path.join(ROOT, "data", "knowledge")
MODEL = os.path.join(ROOT, "data", "models", "p0_quality_discriminator.pkl")
VERSIONS = os.path.join(ROOT, "data", "models", "p0_versions.json")
AB = os.path.join(ROOT, "data", "reports", "m224_ab.json")
COLS = ["node_id", "value", "keywords", "importance", "abstraction", "created_at",
        "last_activated", "activation_count", "space_path", "state", "source_organ",
        "frequency_signature", "hebbian_weight", "cooccurrence_count", "conflict_count",
        "trust_score", "quality_flag", "ephemeral", "evol_level"]


def _nodes():
    rows = []
    for f in sorted(glob.glob(os.path.join(K, "parquet", "evol_level=*", "*.parquet"))):
        _lv = os.path.basename(os.path.dirname(f)).split("=")[-1]
        t = pq.read_table(f, columns=[c for c in COLS if c in pq.read_schema(f).names])
        for r in t.to_pylist():
            r["evol_level"] = _lv
            rows.append(r)
    return rows


def _nid(n):
    return str(n.get("node_id", "") if isinstance(n, dict) else getattr(n, "node_id", ""))


def _autonomy_counts():
    out = {}
    for p in ("data/autonomy/experience.jsonl", "data/autonomy/all_collab.jsonl",
              "data/autonomy/patch_draft_shadow.jsonl"):
        fp = os.path.join(ROOT, p)
        try:
            with open(fp, encoding="utf-8", errors="ignore") as f:
                out[p] = sum(1 for _ in f)
        except Exception as _e:
            silent_exc(_e, where="m224_p0_train._autonomy_counts", level="debug")
            out[p] = 0
    return out


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    apply = "--apply" in argv
    t0 = time.time()
    nodes = _nodes()
    now = time.time()
    X = np.array([[extract_features(n, now)[k] for k in FEATURE_NAMES] for n in nodes],
                 dtype="float32")
    y = np.array([rule_delete_label(n, now) for n in nodes], dtype=int)
    npos, nneg = int(y.sum()), int(len(y) - y.sum())
    print(f"[493.224A] 样本={len(y)} 正(规则淘汰)={npos} 负={nneg} 特征={X.shape[1]} "
          f"自主信号={_autonomy_counts()}")
    if npos < 10 or nneg < 10:
        print("[493.224A] 正负样本不足（<10），停止")
        return 2

    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import StratifiedKFold
    import lightgbm as lgb

    aucs = []
    skf = StratifiedKFold(n_splits=5, shuffle=True, random_state=20261204)
    for tr, va in skf.split(X, y):
        _m = lgb.LGBMClassifier(n_estimators=120, learning_rate=0.05, num_leaves=15,
                                class_weight="balanced", random_state=20261204, verbose=-1)
        _m.fit(X[tr], y[tr])
        aucs.append(float(roc_auc_score(y[va], _m.predict_proba(X[va])[:, 1])))
    auc = float(np.mean(aucs))
    print(f"[493.224A] 5折 AUC={auc:.4f}（各折 {[round(a, 3) for a in aucs]}）")

    clf = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15,
                             class_weight="balanced", random_state=20261204, verbose=-1)
    clf.fit(X, y)
    p = clf.predict_proba(X)[:, 1]
    suspect = {_nid(nodes[i]) for i in range(len(nodes)) if p[i] >= 0.5}
    rule_del = {_nid(nodes[i]) for i in range(len(nodes)) if y[i] == 1}
    ab = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "samples": len(y),
          "pos": npos, "neg": nneg, "auc_cv5": round(auc, 4),
          "model_suspect": len(suspect), "rule_delete": len(rule_del),
          "overlap": len(suspect & rule_del),
          "model_only": len(suspect - rule_del), "rule_only": len(rule_del - suspect),
          "fit_sec": round(time.time() - t0, 2)}
    print(f"[493.224C] A/B: model={len(suspect)} rule={len(rule_del)} "
          f"重叠={ab['overlap']} 模型独有={ab['model_only']} 规则独有={ab['rule_only']}")

    if not apply:
        print("[493.224A] dry-run：未落盘（真跑加 --apply）")
        return 0

    import joblib
    os.makedirs(os.path.dirname(MODEL), exist_ok=True)
    joblib.dump(clf, MODEL)
    vers = {"version": time.strftime("m224_%Y%m%d_%H%M%S"), "samples": len(y),
            "features": FEATURE_NAMES, "auc_cv5": round(auc, 4),
            "fit_sec": ab["fit_sec"], "incremental": "--incremental" in argv,
            "model_path": MODEL}
    with open(VERSIONS, "w", encoding="utf-8") as f:
        json.dump(vers, f, ensure_ascii=False, indent=1)
    with open(AB, "w", encoding="utf-8") as f:
        json.dump(ab, f, ensure_ascii=False, indent=1)
    print(f"[493.224A] 模型已保存: {MODEL}（AUC={auc:.4f}, {ab['fit_sec']}s）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
