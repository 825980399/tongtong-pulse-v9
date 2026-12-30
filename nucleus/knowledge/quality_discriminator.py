# -*- coding: utf-8 -*-
"""★493.224：P0 知识质量判别器 —— 特征/规则标签/推断（shadow_only 用）。

模型只做建议：输出 {node_id, suspect_score, reasons}，不执行删除/合并/写入。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Any

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_logger = get_module_logger("QualityDiscriminator")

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


def _m49476_project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def _m49476_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"quality_discriminator._m49476_cfg:{name}", level="debug")
        return default


def _m49476_reject(reason: str):
    try:
        _logger.warning("[493.476][WP7] 模型加载被拒（fail-closed）: reason=%s", reason)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="quality_discriminator._m49476_reject", level="debug")
    return None


def load_model(path: str, *, expected_sha256: str | None = None,
               allowed_root: str | None = None, max_bytes: int | None = None):
    """★493.476 WP7：校验路径/大小/摘要后再加载模型；任何校验失败 fail-closed 返回 None。

    允许目录：默认 `<project_root>/data/models`；显式配置的
    `P0_DISCRIMINATOR_MODEL_PATH` 文件路径（或 `allowed_root` 注入）。
    必须提供 `<path>.sha256` sidecar 或 expected_sha256，缺失/不匹配不调用 joblib.load。
    """
    try:
        if not path:
            return _m49476_reject("missing_path")
        _path = str(path)
        if os.path.islink(_path):
            return _m49476_reject("symlink_rejected")
        _abs = os.path.abspath(_path)
        _real = os.path.realpath(_abs)
        _roots = [os.path.realpath(os.path.join(
            _m49476_project_root(), "data", "models"))]
        _cand_roots = []
        try:
            import config as _cfg7
            _cmpath = str(getattr(_cfg7, "P0_DISCRIMINATOR_MODEL_PATH", "") or "").strip()
            if _cmpath:
                _cmp_real = os.path.realpath(os.path.abspath(_cmpath))
            else:
                _cmp_real = ""
        except Exception as _e_cfg:  # noqa: BLE001
            silent_exc(_e_cfg, where="quality_discriminator._m49476.cfg_path", level="debug")
            _cmpath = ""
            _cmp_real = ""
        if allowed_root:
            _cand_roots.append(os.path.realpath(str(allowed_root)))
        _allowed = False
        for _r in _roots + _cand_roots:
            if _real == _r or _real.startswith(_r + os.sep):
                _allowed = True
                break
        if _cmpath and _real == _cmp_real:
            _allowed = True
        if not _allowed:
            return _m49476_reject("path_out_of_allowed_dir")
        if not os.path.isfile(_real):
            return _m49476_reject("file_missing")
        # 大小上限（默认 16MB 可配）
        _max_b = int(max_bytes) if max_bytes is not None else int(
            float(_m49476_cfg("M49474_QUALITY_MODEL_MAX_MB", 16) or 16) * 1048576)
        try:
            _sz = os.path.getsize(_real)
        except OSError as _e_sz:  # noqa: BLE001
            silent_exc(_e_sz, where="quality_discriminator._m49476.size", level="debug")
            return _m49476_reject("size_unreadable")
        if _sz <= 0 or (_max_b > 0 and _sz > _max_b):
            return _m49476_reject("size_limit")
        # 摘要校验（sidecar 或显式 expected）
        _exp = str(expected_sha256 or "").strip().lower()
        if not _exp:
            _side = _real + ".sha256"
            if os.path.islink(_side) or not os.path.isfile(_side):
                return _m49476_reject("sha256_missing")
            try:
                with open(_side, encoding="utf-8") as _sf:
                    _parts = _sf.read().strip().split()
                _exp = (_parts[0] if _parts else "").strip().lower()
            except OSError as _e_sp:  # noqa: BLE001
                silent_exc(_e_sp, where="quality_discriminator._m49476.sidecar",
                           level="debug")
                return _m49476_reject("sha256_unreadable")
            if len(_exp) != 64 or any(c not in "0123456789abcdef" for c in _exp):
                return _m49476_reject("sha256_invalid")
        try:
            _h = hashlib.sha256()
            with open(_real, "rb") as _mf:
                while True:
                    _chunk = _mf.read(1024 * 1024)
                    if not _chunk:
                        break
                    _h.update(_chunk)
            _got = _h.hexdigest()
        except OSError as _e_h:  # noqa: BLE001
            silent_exc(_e_h, where="quality_discriminator._m49476.sha", level="debug")
            return _m49476_reject("sha256_read_failed")
        if len(_exp) != 64 or not hmac.compare_digest(_exp, _got):
            return _m49476_reject("sha256_mismatch")
        import joblib
        return joblib.load(_real)
    except Exception as _e:
        silent_exc(_e, where="quality_discriminator.load_model", level="debug")
        return None
