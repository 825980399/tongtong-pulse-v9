# -*- coding: utf-8 -*-
"""493.35 批单测：非 gold 补答案 / 融合竞态修复 / A/B 真值重做 / 统一每日重建。

数据文件（eval_samples_49322.jsonl / shadow_rule_compare.jsonl）均 gitignored，
属运维/调度产物，CI 无数据则对应用例 skip。
"""
import os
import re


# ───────────────────── 刀1 非 gold 补答案 ─────────────────────
def test_dao1_backfill_data():
    """刀1：非 gold 行非空率 ≥90%，且答案不含模块路径（如 PulseLung.py）。"""
    _p = "data/monitor/eval_samples_49322.jsonl"
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("样本文件本地未生成（gitignored），跳过")
    import json
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    _ng = [r for r in _rows if not r.get("gold")]
    _ne = [r for r in _ng if str(r.get("actual_answer") or "").strip()]
    _rate = (len(_ne) / len(_ng)) if _ng else 0.0
    assert _rate >= 0.9, f"非gold 非空率 {_rate:.2f} < 0.9"
    _mp = re.compile(r"Pulse\w+\.py|organs/|nucleus/")
    assert not any(_mp.search(str(r.get("actual_answer") or "")) for r in _ne), \
        "答案里出现模块路径（违反刀1验收）"


# ───────────────────── 刀2 融合竞态修复 ─────────────────────
def test_dao2_fuse_race_fix_atomic():
    """刀2：融合冷却「检查+写入」必须在 self._lock 下原子执行，杜绝双融合竞态。"""
    import inspect
    import organs.body.PulseLiver as liver_mod
    _src = inspect.getsource(liver_mod.PulseLiver._fuse_l2_to_l3)
    assert "with self._lock:" in _src, "融合冷却检查应在锁内原子执行"
    assert "self._last_fuse_time = now" in _src, "进入即占位 _last_fuse_time（防并发双融合）"


# ───────────────────── 刀3 A/B 真值重做 ─────────────────────
def test_dao3_ab_expand_mock(monkeypatch, tmp_path):
    """刀3：expand_daily 从非 gold 补全样本抽 query，落双渠道真对比行（mock 渠道）。"""
    import json
    import tools.m49334_ab_upgrade as abmod
    import tools.m49335_ab_rebuild as ab35

    _cmp = tmp_path / "cmp.jsonl"
    monkeypatch.setattr(abmod, "_COMPARE_REL", str(_cmp))

    _n = {"c": 0}

    def _fake(url, **kw):
        _n["c"] += 1
        return True, {"choices": [{"message": {"content": f"ans{_n['c']}"}}]}
    monkeypatch.setattr(abmod.sg, "safe_http_json", _fake)

    monkeypatch.setattr(ab35, "select_queries", lambda limit=0: ["q1", "q2", "q3"])
    _got = ab35.expand_daily(limit=3)
    assert _got >= 1
    _rows = [json.loads(l) for l in _cmp.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(_rows) >= 1
    assert all(r["source"] == "dual_channel_ab" for r in _rows)
    assert all(r["winner"] is None for r in _rows)


# ───────────────────── 刀5 A/B 扩容接入统一每日重建 ─────────────────────
def test_dao5_ab_expand_in_daily(monkeypatch):
    """刀5：run_daily_rebuild 触发 A/B 每日增量扩容（不爆炸、返回 ab_expand 计数）。"""
    import tools.daily_rebuild as dr

    _cap = {}

    def _fake_expand(limit=5, ch_a=None, ch_b=None):
        _cap["called"] = True
        return 2
    monkeypatch.setattr("tools.m49335_ab_rebuild.expand_daily", _fake_expand)
    # 避免重型 build_* 与真实渠道调用拖慢单测
    monkeypatch.setattr(dr, "build_self_index", lambda *a, **k: "x")
    monkeypatch.setattr(dr, "build_intent_map", lambda *a, **k: "y")
    monkeypatch.setattr(dr, "build_effects_cards", lambda *a, **k: "z")

    _r = dr.run_daily_rebuild()
    assert _cap.get("called") is True
    assert _r.get("ab_expand") == 2
