# -*- coding: utf-8 -*-
"""★493.487 B 组纯日志显示小修（LOG-01/04/05/06）必测（全部 tmp_path/内存，零生产写入）。"""
from __future__ import annotations

import logging
import os
import re
import types

import pytest

import config
import nucleus.llm.call_recorder as CR
import nucleus.m363_diag_bridge as DIAG
import nucleus.evolution.night_orchestration as NO
import nucleus.mnemosyne.verification_learning_hub as VLH
from nucleus.logging.display import preview_text
from nucleus.logger import PulseFormatter
from nucleus.reasoning.PatchManager import PatchManager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as _f:
        return _f.read()


# ============================================================ T1 LOG-01 空模型 + current
def test_t1_log01_empty_models_current(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(CR, "get_daily_tokens", lambda base_dir=None: {
        "date": "2027-01-01", "source": "current",
        "total_tokens": 25216, "free_tokens": 25216, "paid_tokens": 0,
        "paid_by_model": {},
    })
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = CR.paid_usage_line(base_dir=str(tmp_path), log=True)
    lines = [r.getMessage() for r in caplog.records if "[360付费占比]" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    assert "date=2027-01-01(当日累计)" in line
    assert "(current)" not in line and "absent" not in line
    assert "top付费模型=无（当日未调用付费模型）" in line
    assert "top付费模型=-" not in line
    assert "付费token=0" in line and "免费token=25216" in line
    assert out["source"] == "current" and out["top_paid_models"] == {}
    assert set(out.keys()) == {
        "schema", "date", "source", "paid_tokens", "free_tokens",
        "total_tokens", "paid_share", "free_share", "top_paid_models"}
    assert out["paid_share"] == 0.0 and out["free_share"] == 1.0


# ============================================================ T2 LOG-01 非空排序 + absent
def test_t2_log01_nonempty_order_and_absent(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(CR, "get_daily_tokens", lambda base_dir=None: {
        "date": "2027-01-01", "source": "current",
        "total_tokens": 22, "free_tokens": 0, "paid_tokens": 22,
        "paid_by_model": {
            "z-model": {"tokens": 5}, "a-model": {"tokens": 10},
            "b-model": {"tokens": 7},
        },
    })
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = CR.paid_usage_line(base_dir=str(tmp_path), log=True)
    line = [r.getMessage() for r in caplog.records if "[360付费占比]" in r.getMessage()][0]
    assert "top付费模型=a-model=10,b-model=7,z-model=5" in line
    assert "(当日累计)" in line and "(current)" not in line
    assert list(out["top_paid_models"].keys()) == ["a-model", "b-model", "z-model"]
    assert out["source"] == "current"

    monkeypatch.setattr(CR, "get_daily_tokens", lambda base_dir=None: {
        "source": "absent", "date": "", "total_tokens": 0,
        "free_tokens": 0, "paid_tokens": 0, "paid_by_model": {}})
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out_abs = CR.paid_usage_line(base_dir=str(tmp_path), log=True)
    line_abs = [r.getMessage() for r in caplog.records
                if "[360付费占比]" in r.getMessage()][0]
    assert "(无当日记录)" in line_abs
    assert "(absent)" not in line_abs and "source=absent" not in line_abs
    assert out_abs["source"] == "absent" and out_abs["top_paid_models"] == {}
    assert "top付费模型=无（当日未调用付费模型）" in line_abs


# ============================================================ T3 LOG-04 preview_text 纯函数
def test_t3_log04_preview_text_semantics():
    assert preview_text("abc", 5) == "abc"
    assert "…" not in preview_text("abcde", 5)
    assert preview_text("x" * 25, 20) == "x" * 20 + "…(+5字)"
    assert preview_text("0123456789", 4) == "0123…(+6字)"
    assert preview_text("a\nb", 10) == "a\\nb"
    assert preview_text("a\r\nb", 10) == "a\\r\\nb"
    assert "\n" not in preview_text("第一行\n第二行\n第三行", 10)
    assert "\r" not in preview_text("第一行\r\n第二行", 10)
    assert preview_text("a\r\nb", 10) == r"a\r\nb"
    assert preview_text(None, 10) == "None"
    assert preview_text(12345, 3) == "123…(+2字)"
    assert preview_text("abcdef", 0) == "…(+6字)"
    # 格式化后单行且不产生续行
    _fmt = logging.Formatter("%(message)s")
    _rec = logging.LogRecord("pulse.organ.PulseStomach", logging.INFO,
                             __file__, 1, preview_text("第一行\n第二行" + "x" * 30, 20),
                             None, None)
    _line = _fmt.format(_rec)
    assert "\n" not in _line and "\\n" in _line
    assert "…(+" in _line


# ============================================================ T4 LOG-04 三文件锚点静态检查
def test_t4_log04_static_anchor_logs():
    st = _src("organs/body/PulseStomach.py")
    lv = _src("organs/body/PulseLiver.py")
    sc = _src("organs/brain/PulseSubconscious.py")
    for _s in (st, lv, sc):
        assert "from nucleus.logging.display import preview_text" in _s
    assert "preview_text(content, 20)" in st
    assert "content={str(content)[:20]}" not in st
    assert "preview_text(_m277_c, 40)" in lv
    assert "preview_text(_content, 40)" in lv
    assert "preview_text(_content, 50)" in lv
    assert "str(_content)[:40]" not in lv
    assert "str(_content)[:50]" not in lv
    assert "preview_text(soliloquy_content, 60)" in sc
    assert "soliloquy_content[:60]" not in sc
    assert "内容={preview_text(soliloquy_content, 60)}..." not in sc
    for _rel in ("organs/body/PulseStomach.py", "organs/body/PulseLiver.py",
                 "organs/brain/PulseSubconscious.py"):
        _s = _src(_rel)
        for _line in _s.splitlines():
            if "_log" in _line and "[:" in _line:
                assert "preview_text(" in _line or "_tb[:500]" in _line, _line


# ============================================================ T5 LOG-05 cost=None
def test_t5_log05_cost_none_displayed(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "ENABLE_LLM_CALL_RECORDER", True)
    rec = CR.LLMCallRecorder(base_dir=str(tmp_path))
    seen = []
    import nucleus.evolution.evolution_budget as EB
    monkeypatch.setattr(EB, "record_cost",
                        lambda cost, ts, **kw: seen.append(cost))

    monkeypatch.setattr(CR, "_compute_cost_estimate", lambda model, tokens: None)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        tid = rec.record(origin=CR.ORIGIN_USER_QUERY, prompt="p", response="r",
                         model="unknown-model", tokens=5)
    assert tid and tid.startswith("m40-")
    lines = [r.getMessage() for r in caplog.records if "[340预算]" in r.getMessage()]
    assert lines and "cost=未定价" in lines[-1]
    assert "cost=None" not in lines[-1]
    assert seen and seen[-1] is None

    monkeypatch.setattr(CR, "_compute_cost_estimate",
                        lambda model, tokens: 0.0123)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        rec.record(origin=CR.ORIGIN_USER_QUERY, prompt="p", response="r",
                   model="priced-model", tokens=5)
    lines2 = [r.getMessage() for r in caplog.records if "[340预算]" in r.getMessage()]
    assert lines2 and "cost=0.0123" in lines2[-1]
    assert seen[-1] == pytest.approx(0.0123)


# ============================================================ T6 LOG-05 PatchManager 挡因
def test_t6_log05_patch_blocker_none_displayed(caplog):
    pm = PatchManager.__new__(PatchManager)
    pm._m332_block_log_ts = 0.0
    pm._pending_file = "unused.json"
    pm._load_patch_list = lambda _p: [{"id": "patch_x"}]
    pm._m332_block_reasons = lambda _p: [
        ("risk", None, None), ("trust", 2, 3), ("other", 0, None)]
    caplog.clear()
    with caplog.at_level(logging.INFO):
        n = pm.m332_log_pending_blockers()
    assert n == 3
    lines = [r.getMessage() for r in caplog.records
             if "[332刀3][挡因]" in r.getMessage()]
    assert len(lines) == 3
    assert "actual=基线缺失 threshold=基线缺失" in lines[0]
    assert "actual=2 threshold=3" in lines[1]
    assert "actual=0 threshold=基线缺失" in lines[2]
    assert "actual=None" not in "\n".join(lines)
    assert "threshold=None" not in "\n".join(lines)


# ============================================================ T7 LOG-05 夜间编排
def test_t7_log05_night_orchestration_none_displayed(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(NO, "_m348_impl_maybe_run_night_digest",
                        lambda *a, **k: {"reason": None, "ymd": "20270101",
                                         "ran": False, "added": None})
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        out = NO.maybe_run_night_digest(str(tmp_path))
    assert out["reason"] is None and out["added"] is None
    lines = [r.getMessage() for r in caplog.records
             if "[夜间编排] 调用" in r.getMessage()]
    assert lines and "reason=无原因" in lines[-1]
    assert "added=未新增" in lines[-1]
    assert "reason=None" not in lines[-1] and "added=None" not in lines[-1]
    assert "proc_gen=" in lines[-1]

    monkeypatch.setattr(NO, "_m348_impl_maybe_run_night_digest",
                        lambda *a, **k: {"reason": "out_of_window",
                                         "ymd": "20270101", "ran": False,
                                         "added": 3})
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        out2 = NO.maybe_run_night_digest(str(tmp_path))
    lines2 = [r.getMessage() for r in caplog.records
              if "[夜间编排] 调用" in r.getMessage()]
    assert "reason=out_of_window" in lines2[-1]
    assert "added=3" in lines2[-1]
    assert out2["reason"] == "out_of_window" and out2["added"] == 3


# ============================================================ T8 LOG-05/06 吸收 reason + 短类名
def test_t8_log05_06_absorb_reason_and_short_class(caplog, monkeypatch):
    import nucleus.observability.noise_throttle as NT
    monkeypatch.setattr(NT, "is_noise_throttle_on", lambda: False)
    hub = VLH.VerificationLearningHub.__new__(VLH.VerificationLearningHub)
    hub._organ_appliers = {}
    hub._applier_aliases = {}
    hub._applier_dispatch_seq = 0
    hub._applier_last_dispatch = {}
    hub._m335_persist_batch = lambda *a, **k: {
        "ok": True, "total": 1, "cumulative": 1, "path": "unused"}

    def _cb_zero(rules):
        return 0

    _long_q = "PulseFramework._register_learning_hub_appliers.<locals>._code_learner_applier"
    _cb_zero.__qualname__ = _long_q
    _cb_zero.__name__ = "_code_learner_applier"

    def _cb_pos(rules):
        return 2

    _cb_pos.__qualname__ = "PulseFramework._register_learning_hub_appliers.<locals>._pos_applier"

    class _Owner:
        _m331_absorb_stats = {"reason": {"why": "已记录"}}

        def _cb_reason(self, rules):
            return 1

    _cb_reason = _Owner()._cb_reason
    hub._organ_appliers = {"organA": [("t0", _cb_zero), ("t1", _cb_pos),
                                      ("t2", _cb_reason)]}
    rules = [{"type": "x", "issue_type": "y", "organ": "organA"}]
    caplog.clear()
    with caplog.at_level(logging.INFO):
        hub.apply_rules("organA", rules)
    absorb_lines = [r.getMessage() for r in caplog.records
                    if "[326刀5][absorb]" in r.getMessage()]
    assert len(absorb_lines) == 3, absorb_lines
    assert "class=_code_learner_applier" in absorb_lines[0]
    assert _long_q not in absorb_lines[0]
    assert "reason=未记录原因（applied=0，上游未提供）" in absorb_lines[0]
    assert "reason=无原因" in absorb_lines[1]
    assert "class=_pos_applier" in absorb_lines[1]
    assert "reason={'why': '已记录'}" in absorb_lines[2]
    assert "class=_Owner" in absorb_lines[2]

    per = {p["tag"]: p for p in hub._applier_last_dispatch["per_channel"]}
    assert per["t0"]["class"] == _long_q
    assert per["t0"]["absorb_reason"] is None
    assert per["t1"]["class"] == "PulseFramework._register_learning_hub_appliers.<locals>._pos_applier"
    assert per["t2"]["absorb_reason"] == {"why": "已记录"}


# ============================================================ T9 LOG-06 diag_line
def test_t9_log06_diag_line(tmp_path):
    line = DIAG.diag_line({
        "tool_flags": {"compileall": {"degraded": True},
                       "ruff": {"degraded": False},
                       "mypy": {"degraded": True},
                       "bandit": {"degraded": False}},
        "channel_diag": {"semantic": {"hit_rate": 1.0}},
    })
    assert "[363B3]" in line
    assert "工具降级=2" in line
    assert "语义通道命中覆盖=100.0%" in line
    assert "tool=" not in line and "共振命中率=" not in line
    assert "None" not in line

    line0 = DIAG.diag_line({
        "tool_flags": {"state": "no_instance"},
        "channel_diag": {"semantic": {"hit_rate": 0.0}},
    })
    assert "工具降级=no_instance" in line0
    assert "语义通道命中覆盖=0.0%" in line0
    assert "None" not in line0

    line_ns = DIAG.diag_line({"channel_diag": {"semantic": {"hit_rate": None}}})
    assert "不适用（无查询样本）" in line_ns
    assert "None" not in line_ns
    line_no = DIAG.diag_line({"channel_diag": {"state": "no_instance"}})
    assert "不适用（无通道诊断）" in line_no
    assert "None" not in line_no

    from nucleus.synapsys.ResonanceEngine import ResonanceEngine
    e = ResonanceEngine()
    e._total_queries = 2000
    e._semantic_calls = 7
    d = e.m360_channel_diag()
    assert d["semantic"]["hit_rate"] == pytest.approx(0.0035, abs=1e-6)
    assert d["total_queries"] == 2000 and d["semantic"]["calls"] == 7
    line2 = DIAG.diag_line({"channel_diag": d})
    assert "语义通道命中覆盖=0.4%" in line2


# ============================================================ T10 LOG-06 进程戳去重
def test_t10_log06_formatter_proc_stamp_dedup(monkeypatch):
    monkeypatch.delenv("PULSE_LOG_NO_PROC_STAMP", raising=False)
    fmt = PulseFormatter(fmt="[%(organ_tag)s] %(levelname)s: %(message)s")

    rec_plain = logging.LogRecord("pulse.organ.PulseHeart", logging.WARNING,
                                  __file__, 1, "hello", None, None)
    line_plain = fmt.format(rec_plain)
    assert re.search(r"  pid=\d+ gen=\S+$", line_plain)

    rec_has = logging.LogRecord(
        "pulse.organ.PulseHeart", logging.WARNING, __file__, 1,
        "hello proc_gen=pid123@20270101-000000 world", None, None)
    line_has = fmt.format(rec_has)
    assert "proc_gen=pid123@20270101-000000" in line_has
    assert line_has.count("proc_gen=") == 1
    assert line_has.endswith("world")
    assert not re.search(r"  pid=\d+ gen=\S+$", line_has)

    rec_fake = logging.LogRecord(
        "pulse.organ.PulseHeart", logging.WARNING, __file__, 1,
        "hello my_proc_gen=abc", None, None)
    line_fake = fmt.format(rec_fake)
    assert re.search(r"  pid=\d+ gen=\S+$", line_fake)

    monkeypatch.setenv("PULSE_LOG_NO_PROC_STAMP", "1")
    rec_kill = logging.LogRecord("pulse.organ.PulseHeart", logging.WARNING,
                                 __file__, 1, "hello", None, None)
    line_kill = fmt.format(rec_kill)
    assert "pid=" not in line_kill and "gen=" not in line_kill
    rec_kill2 = logging.LogRecord(
        "pulse.organ.PulseHeart", logging.WARNING, __file__, 1,
        "hello proc_gen=p1", None, None)
    line_kill2 = fmt.format(rec_kill2)
    assert line_kill2.endswith("hello proc_gen=p1")
    assert line_kill2.count("pid=") == 0
