# -*- coding: utf-8 -*-
"""★493.438 A166 经验打分器语义修复（P0-A）：开关默认关；true==true 判等/记录置信参与/failure_mode 禁入。

覆盖：开关关旧打分器逐字同基线；false==false 旧得分新不得分；数值/字符串判等保持；
true==true 计分；记录置信压低最终分（低置信不再以 0.88 呈现）；failure_mode/remediation
禁入正常问答候选（含 include_diagnostic 诊断口）；140 条库只读回放；必要结构化命中不误伤。
"""
from __future__ import annotations

import copy
import json
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.mnemosyne.ReasoningExperience import (
    M49438_RECORD_CONF_FACTOR,
    ReasoningExperience,
)

_PROD_LIB = os.path.join(_ROOT, "data", "context", "reasoning_experience.json")
_PLAIN_Q = "今天天气怎么样"
_RICH_Q = ("规则1→A→B；规则2→B→C；请判断是否满足冲突与矛盾，连续运行3天，"
           "思考模式与类比映射，学习10条；一、甲 二、乙")
_FUTURE_TS = 1e18


def _mk(tmp_path, exps=None):
    re = ReasoningExperience(data_dir=str(tmp_path))
    re._experiences = list(exps or [])
    return re


def _exp(re, q, *, cap=None, conf=1.0, source="local", dtype="unknown",
         ts=_FUTURE_TS, feats=None):
    return {
        "features": copy.deepcopy(feats if feats is not None
                                  else re.extract_structural_features(q)),
        "derivation_type": dtype,
        "source": source,
        "confidence": conf,
        "timestamp": ts,
        "example_question": cap or q,
    }


# ================================================================ T01
def test_t01_switch_default_off_old_scorer_verbatim(tmp_path, monkeypatch):
    assert config.ENABLE_M49438_SCORER_SEMANTIC_FIX is False
    re = _mk(tmp_path)
    exp = _exp(re, _PLAIN_Q, dtype="unknown", source="local", conf=1.0)
    re._experiences = [exp]
    # 关：false==false 照旧得分，旧打分器命中
    res = re.search(_PLAIN_Q)
    assert res is not None
    assert res["confidence"] == 1.0
    assert "has_arrow_symbol" in res["features_matched"]
    # 关：诊断快照不出现新计数键
    assert "n_excluded_failure_mode" not in re.last_search_diagnostics
    assert re.last_search_diagnostics["best_score"] == 1.0
    # 关：failure_mode/remediation 照旧可进候选（旧行为）
    exp_fm = _exp(re, _PLAIN_Q, dtype="failure_mode", source="remediation", conf=1.0)
    re._experiences = [exp_fm]
    res_fm = re.search(_PLAIN_Q)
    assert res_fm is not None and res_fm["derivation_type"] == "failure_mode"


# ================================================================ T02
def test_t02_true_equals_true_only_bool_scoring_keeps_numeric_string(
        tmp_path, monkeypatch):
    re = _mk(tmp_path)
    f = re.extract_structural_features(_PLAIN_Q)
    # 构造一份完全相同的库特征：旧分 1.0；新分只剩 非布尔等值项（分号0+长度7+类型general）
    exp = _exp(re, _PLAIN_Q, feats=f)
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", False,
                        raising=False)
    old_score = re._calculate_feature_similarity(f, exp["features"])
    assert old_score == pytest.approx(1.0)
    re._experiences = [exp]
    assert re.search(_PLAIN_Q) is not None
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", True,
                        raising=False)
    new_score = re._calculate_feature_similarity(f, exp["features"])
    _total = sum(re.FEATURE_WEIGHTS.values())
    assert _total == pytest.approx(17.8)
    # 数值（semicolon 0.8 + length 0.5）与字符串（question_type_hint 2.0）保持原有语义
    assert new_score == pytest.approx((0.8 + 0.5 + 2.0) / _total)
    assert new_score < old_score
    # false==false 不得分；features_matched 不再把 false 布尔当匹配
    assert re.search(_PLAIN_Q) is None
    assert re.last_search_diagnostics["best_score"] == pytest.approx(new_score, abs=1e-4)
    _matched = re._get_matched_features(f, exp["features"])
    assert all(not isinstance(f.get(k), bool) or f.get(k) is True for k in _matched)
    assert "has_arrow_symbol" not in _matched
    # true==true 才得分：双方 true 的 has_arrow_symbol 增加 2.0 权重；单方 true 不得分
    f_true = dict(f, has_arrow_symbol=True)
    f_false = dict(f, has_arrow_symbol=False)
    _w = re.FEATURE_WEIGHTS["has_arrow_symbol"] / _total
    assert re._calculate_feature_similarity(f_true, f_true) == pytest.approx(
        new_score + _w)
    assert re._calculate_feature_similarity(f_true, f_false) == pytest.approx(new_score)
    assert re._calculate_feature_similarity(f_true, f_false) < \
        re._calculate_feature_similarity(f_true, f_true)


# ================================================================ T03
def test_t03_record_confidence_caps_final_score_and_ranking(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", True,
                        raising=False)
    re = _mk(tmp_path)
    f_rich = re.extract_structural_features(_RICH_Q)
    # 特征满分但记录置信 0.3：最终分被压到 0.3（<0.5 阈值）→ 不命中
    low = _exp(re, _RICH_Q, cap="低置信条", conf=0.3, feats=f_rich)
    re._experiences = [low]
    assert re.search(_RICH_Q) is None
    assert re.last_search_diagnostics["best_score"] <= 0.3 + 1e-6
    assert re.last_search_diagnostics["hit"] is False
    # 记录置信 0.75：命中但呈现 0.75（不再是满分/0.88）
    re._experiences = [dict(low, confidence=0.75)]
    res = re.search(_RICH_Q)
    assert res is not None
    assert res["confidence"] == 0.75
    assert res["confidence"] < 0.88
    assert M49438_RECORD_CONF_FACTOR == 1.0
    # 记录置信 1.0：保持满分
    re._experiences = [dict(low, confidence=1.0)]
    res_hi = re.search(_RICH_Q)
    assert res_hi is not None and res_hi["confidence"] == 1.0
    # 排序按「压低后的最终分」：高特征分低记录置信不再压过较低特征分高记录置信
    high_raw_low_conf = _exp(re, _RICH_Q, cap="raw满分低记录置信", conf=0.3, feats=f_rich)
    _f_b = copy.deepcopy(f_rich)
    _f_b["has_sequence_numbering"] = False
    _f_b["has_sample_list"] = False
    high_conf = _exp(re, _RICH_Q, cap="较低raw高记录置信", conf=1.0, feats=_f_b)
    re._experiences = [high_raw_low_conf, high_conf]
    res_rank = re.search(_RICH_Q)
    assert res_rank is not None
    assert res_rank["matched_example"] == "较低raw高记录置信"
    assert res_rank["confidence"] < 1.0


# ================================================================ T04
def test_t04_failure_mode_and_remediation_blocked_from_qa_candidates(
        tmp_path, monkeypatch):
    re = _mk(tmp_path)
    f_rich = re.extract_structural_features(_RICH_Q)
    exp_fm = _exp(re, _RICH_Q, dtype="failure_mode", source="remediation",
                  conf=1.0, feats=f_rich)
    exp_rem = _exp(re, _RICH_Q, dtype="inductive", source="remediation",
                   conf=1.0, feats=f_rich)
    exp_ok = _exp(re, _RICH_Q, dtype="unknown", source="local",
                  conf=1.0, feats=f_rich)
    # 开关关：failure_mode 仍在候选（旧行为）
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", False,
                        raising=False)
    re._experiences = [exp_fm]
    assert re.search(_RICH_Q) is not None
    assert "n_excluded_failure_mode" not in re.last_search_diagnostics
    # 开关开：两类都禁入正常问答候选（双门），只作内部诊断参考
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", True,
                        raising=False)
    re._experiences = [exp_fm, exp_rem]
    assert re.search(_RICH_Q) is None
    assert re.last_search_diagnostics["n_excluded_failure_mode"] == 2
    diag = re.search(_RICH_Q, include_diagnostic=True)
    assert diag is not None and diag["derivation_type"] in ("failure_mode", "inductive")
    assert re.last_search_diagnostics["n_excluded_failure_mode"] == 0
    # 同池有正常条：正常条胜出，failure_mode 被计数排除
    re._experiences = [exp_fm, exp_ok]
    res = re.search(_RICH_Q)
    assert res is not None and res["matched_example"] == _RICH_Q
    assert res["derivation_type"] == "unknown"
    assert re.last_search_diagnostics["n_excluded_failure_mode"] == 1


# ================================================================ T05
def test_t05_prod_library_readonly_replay_hit_drop(tmp_path, monkeypatch):
    if not os.path.isfile(_PROD_LIB):
        pytest.skip("prod reasoning_experience.json absent")
    with open(_PROD_LIB, encoding="utf-8") as _f:
        _data = json.load(_f)
    _exps = _data.get("experiences", [])
    _qs = [str(e.get("example_question") or "") for e in _exps]
    _skip = ("remote_api_confirmed", "remote_api")
    re_old = _mk(tmp_path / "old", copy.deepcopy(_exps))
    re_new = _mk(tmp_path / "new", copy.deepcopy(_exps))
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", False,
                        raising=False)
    _old_hits = sum(1 for q in _qs if re_old.search(q, exclude_types=_skip))
    _weather = "帮我搜索一下郑州今天的天气怎么样"
    _w_old = re_old.search(_weather, exclude_types=_skip)
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", True,
                        raising=False)
    _new_hits = sum(1 for q in _qs if re_new.search(q, exclude_types=_skip))
    _w_new = re_new.search(_weather, exclude_types=_skip)
    # 旧：天气问句命中 failure_mode 高置信（0.88 级）；新：不再命中且不呈现 0.88
    assert _w_old is not None
    assert _w_old["derivation_type"] == "failure_mode"
    assert _w_old["confidence"] >= 0.6
    assert _w_new is None
    assert re_new.last_search_diagnostics["best_score"] <= 0.5
    assert re_new.last_search_diagnostics["hit"] is False
    # 140 条库回放：旧全命中 → 新显著下降（当前库实测 140→0）
    assert _old_hits == len(_qs)
    if len(_qs) == 140:
        assert _old_hits == 140 and _new_hits == 0
    else:
        assert _new_hits < _old_hits
    # 只读：库文件内容与条数未被改写
    with open(_PROD_LIB, encoding="utf-8") as _f:
        _after = json.load(_f)
    assert len(_after.get("experiences", [])) == len(_exps)


# ================================================================ T06
def test_t06_necessary_structured_hit_not_hurt(tmp_path, monkeypatch):
    re = _mk(tmp_path)
    f_rich = re.extract_structural_features(_RICH_Q)
    exp = _exp(re, _RICH_Q, dtype="inductive", source="local", conf=0.9,
               feats=f_rich)
    re._experiences = [exp]
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", False,
                        raising=False)
    old = re.search(_RICH_Q)
    monkeypatch.setattr(config, "ENABLE_M49438_SCORER_SEMANTIC_FIX", True,
                        raising=False)
    new = re.search(_RICH_Q)
    # 结构化正向特征（true==true）的必要命中：开关前后都命中，新分=0.9 不失真
    assert old is not None and new is not None
    assert new["derivation_type"] == "inductive"
    assert new["confidence"] == pytest.approx(0.9)
    assert new["confidence"] >= 0.5
    assert time.time() < _FUTURE_TS  # 仅说明未来时间戳避免衰减干扰
