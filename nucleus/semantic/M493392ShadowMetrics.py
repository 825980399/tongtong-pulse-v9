# -*- coding: utf-8 -*-
"""493.392 MVP-2：影子对照统计门禁纯函数（标准库 only，无 I/O、无 numpy）。"""
from __future__ import annotations

import math as _math
import random as _random
from typing import Iterable, Sequence


def _as_list(seq: Iterable, name: str) -> list:
    if isinstance(seq, (str, bytes)):
        raise ValueError(f"{name} must be a non-empty sequence")
    try:
        return list(seq)
    except TypeError as _e:
        raise ValueError(f"{name} must be a sequence: {_e}") from _e


def top1_accuracy(preds: Sequence, labels: Sequence) -> float:
    """Top-1 准确率；等长非空，空/不等长抛 ValueError，返回 0..1。"""
    _p = _as_list(preds, "preds")
    _l = _as_list(labels, "labels")
    if not _p or not _l or len(_p) != len(_l):
        raise ValueError("preds/labels must be non-empty and equal length")
    _ok = sum(1 for a, b in zip(_p, _l) if a == b)
    return float(_ok) / float(len(_l))


def wilson_ci(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 95% 置信区间；验证 0<=k<=n, n>0；边界 k=0 下界 0、k=n 上界 1，不越界。"""
    if isinstance(k, bool) or isinstance(n, bool):
        raise ValueError("k/n must be ints, not bool")
    if not isinstance(k, int) or not isinstance(n, int):
        raise ValueError("k/n must be ints")
    if not _math.isfinite(float(k)) or not _math.isfinite(float(n)) or not _math.isfinite(float(z)):
        raise ValueError("k/n/z must be finite")
    if n <= 0 or k < 0 or k > n:
        raise ValueError("require n>0 and 0<=k<=n")
    _p = float(k) / float(n)
    _z2 = float(z) * float(z)
    _den = 1.0 + _z2 / float(n)
    _center = (_p + _z2 / (2.0 * float(n))) / _den
    _rad = float(z) * _math.sqrt(
        (_p * (1.0 - _p) / float(n)) + (_z2 / (4.0 * float(n) * float(n)))) / _den
    _low = max(0.0, _center - _rad)
    _high = min(1.0, _center + _rad)
    if k <= 0:
        _low = 0.0
    if k >= n:
        _high = 1.0
    return (float(_low), float(_high))


def _quantile_linear(sorted_vals: list[float], q: float) -> float:
    """线性插值分位数（q∈[0,1]）；sorted_vals 非空。"""
    if not sorted_vals:
        raise ValueError("empty quantile sample")
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    _pos = (len(sorted_vals) - 1) * float(q)
    _lo = int(_math.floor(_pos))
    _hi = int(_math.ceil(_pos))
    if _lo == _hi:
        return float(sorted_vals[_lo])
    _frac = _pos - _lo
    return float(sorted_vals[_lo] * (1.0 - _frac) + sorted_vals[_hi] * _frac)


def evaluate_g2(qica_correct: Sequence, llm_correct: Sequence, *,
                n_boot: int = 10000, seed: int = 42) -> dict:
    """配对 bootstrap 评估 G2：点估计≥+10pp 且 CI 下界>0 才 pass_g2=True。"""
    _q = _as_list(qica_correct, "qica_correct")
    _l = _as_list(llm_correct, "llm_correct")
    if not _q or not _l or len(_q) != len(_l):
        raise ValueError("qica_correct/llm_correct must be non-empty and equal length")
    if isinstance(n_boot, bool) or not isinstance(n_boot, int) or n_boot <= 0:
        raise ValueError("n_boot must be positive int")
    _q01: list[int] = []
    _l01: list[int] = []
    for _v in _q:
        if isinstance(_v, bool):
            _q01.append(1 if _v else 0)
        elif isinstance(_v, int) and _v in (0, 1):
            _q01.append(int(_v))
        else:
            raise ValueError(f"qica_correct contains invalid value: {_v!r}")
    for _v in _l:
        if isinstance(_v, bool):
            _l01.append(1 if _v else 0)
        elif isinstance(_v, int) and _v in (0, 1):
            _l01.append(int(_v))
        else:
            raise ValueError(f"llm_correct contains invalid value: {_v!r}")
    _n = len(_q01)
    _diffs = [_l01[i] - _q01[i] for i in range(_n)]
    _point = 100.0 * (sum(_diffs) / float(_n))
    _rng = _random.Random(seed)
    _boot: list[float] = []
    for _ in range(n_boot):
        _s = 0
        for _i in range(_n):
            _s += _diffs[_rng.randrange(_n)]
        _boot.append(100.0 * (_s / float(_n)))
    _boot.sort()
    _lo = _quantile_linear(_boot, 0.025)
    _hi = _quantile_linear(_boot, 0.975)
    _lo = max(-100.0, min(100.0, _lo))
    _hi = max(-100.0, min(100.0, _hi))
    return {
        "n": _n,
        "point_diff_pp": float(_point),
        "ci_low_pp": float(_lo),
        "ci_high_pp": float(_hi),
        "pass_g2": bool(_lo > 0.0 and _point >= 10.0),
        "n_boot": int(n_boot),
        "seed": int(seed),
    }
