# -*- coding: utf-8 -*-
"""★493.224：P0 知识质量判别器 —— 特征/规则标签/推断（shadow_only 用）。

模型只做建议：输出 {node_id, suspect_score, reasons}，不执行删除/合并/写入。
"""
from __future__ import annotations

import os
import time
from typing import Any

from nucleus._silent_except import silent_exc

FEATURE_NAMES = [
    "trust_score", "abstraction", "freq_sig_len", "hebbian_weight",
    "activation_count", "cooccurrence_count", "conflict_count", "has_conflict",
    "path_depth", "path_avg_seg_len", "value_len", "keyword_count",
    "age_days", "idle_days", "ephemeral", "instinct", "is_l1", "is_l2", "is_l3",
    "is_importance_c",
]


def _g(node: Any, name: str, default=None):
    if isinstance(node, dict):
        return node.get(name, default)
    return getattr(node, name, default)


def extract_features(node: Any, now: float | None = None) -> dict[str, float]:
    """★493.224：20 维特征（空节点/缺字段全部走默认值，绝不抛）。"""
    _now = time.time() if now is None else now
    try:
        _path = str(_g(node, "space_path", "") or "")
        _parts = [p for p in _path.split("/") if p]
        _val = str(_g(node, "value", "") or "")
        _kws = _g(node, "keywords", []) or []
        _ct = float(_g(node, "created_at", 0) or 0)
        _la = float(_g(node, "last_activated", 0) or 0)
        _lv = str(_g(node, "evol_level", "") or "")
        return {
            "trust_score": float(_g(node, "trust_score", 50.0) or 50.0),
            "abstraction": float(_g(node, "abstraction", 0.0) or 0.0),
            "freq_sig_len": float(len(str(_g(node, "frequency_signature", "") or ""))),
            "hebbian_weight": float(_g(node, "hebbian_weight", 0.0) or 0.0),
            "activation_count": float(_g(node, "activation_count", 0) or 0),
            "cooccurrence_count": float(_g(node, "cooccurrence_count", 0) or 0),
            "conflict_count": float(_g(node, "conflict_count", 0) or 0),
            "has_conflict": 1.0 if float(_g(node, "conflict_count", 0) or 0) > 0 else 0.0,
            "path_depth": float(len(_parts)),
            "path_avg_seg_len": float(sum(len(p) for p in _parts) / len(_parts)) if _parts else 0.0,
            "value_len": float(len(_val)),
            "keyword_count": float(len(_kws)),
            "age_days": max(0.0, (_now - _ct) / 86400.0) if _ct else 0.0,
            "idle_days": max(0.0, (_now - _la) / 86400.0) if _la else 0.0,
            "ephemeral": 1.0 if _g(node, "ephemeral", False) else 0.0,
            "instinct": 1.0 if _g(node, "instinct", False) else 0.0,
            "is_l1": 1.0 if _lv == "L1" else 0.0,
            "is_l2": 1.0 if _lv == "L2" else 0.0,
            "is_l3": 1.0 if _lv == "L3" else 0.0,
            "is_importance_c": 1.0 if str(_g(node, "importance", "")) == "C" else 0.0,
        }
    except Exception as _e:
        silent_exc(_e, where="quality_discriminator.extract_features", level="debug")
        return {k: 0.0 for k in FEATURE_NAMES}


def rule_delete_label(node: Any, now: float | None = None) -> int:
    """★493.224：规则粗标签（1=规则会淘汰；0=保留）。"""
    try:
        _now = time.time() if now is None else now
        _age_h = (_now - float(_g(node, "created_at", 0) or 0)) / 3600.0
        _age_d = _age_h / 24.0
        _lv = str(_g(node, "evol_level", "") or "")
        _trust = float(_g(node, "trust_score", 50.0) or 50.0)
        _act = int(_g(node, "activation_count", 0) or 0)
        _imp = str(_g(node, "importance", "") or "")
        _path = str(_g(node, "space_path", "") or "")
        _flag = str(_g(node, "quality_flag", "") or "")
        if _flag in ("retired_alias", "retired_short", "polluted"):
            return 1
        if _g(node, "ephemeral", False) and _lv != "L3" and _age_h > 24:
            return 1
        if _lv == "L1":
            if _age_d > 30 and _imp == "C":
                return 1
            if _age_d > 30 and _act < 2:
                return 1
            if _path and "/自我理解/代码" not in _path and _trust < 20 and _age_d > 7:
                return 1
        if _lv == "L2" and _path.startswith("/自我理解/代码") and _trust < 15 and _age_h > 1:
            return 1
        return 0
    except Exception as _e:
        silent_exc(_e, where="quality_discriminator.rule_delete_label", level="debug")
        return 0


def score_nodes(nodes: list, model, now: float | None = None) -> list[dict]:
    """★493.224：批量打分 → [{node_id, suspect_score, reasons}]（score∈[0,1]）。"""
    import numpy as np
    out = []
    if not nodes:
        return out
    try:
        X = np.array([[extract_features(n, now)[k] for k in FEATURE_NAMES] for n in nodes],
                     dtype="float32")
        _p = np.asarray(model.predict_proba(X), dtype='float64')[:, 1]
    except Exception as _e:
        silent_exc(_e, where="quality_discriminator.score_nodes", level="debug")
        return out
    for n, s in zip(nodes, _p):
        _s = float(max(0.0, min(1.0, s)))
        _reasons = []
        if float(_g(n, "trust_score", 50) or 50) < 30:
            _reasons.append("low_trust")
        if float(_g(n, "activation_count", 0) or 0) < 2:
            _reasons.append("low_activation")
        if str(_g(n, "quality_flag", "") or "") in ("retired_alias", "retired_short", "polluted"):
            _reasons.append("flagged_noise")
        out.append({"node_id": str(_g(n, "node_id", "") or ""), "suspect_score": _s,
                    "reasons": _reasons})
    return out


def load_model(path: str):
    """★493.224：加载模型；文件缺失/损坏返回 None（调用方回退规则）。"""
    try:
        if not path or not os.path.isfile(path):
            return None
        import joblib
        return joblib.load(path)
    except Exception as _e:
        silent_exc(_e, where="quality_discriminator.load_model", level="debug")
        return None
