"""493.92 批 · 重启窗前置诊断 + 写盘兜底 + 降频时间修复。"""
import io
import logging
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _logbuf():
    """把 `pulse.module.runtime_metrics` 的输出抓进 StringIO。"""
    _buf = io.StringIO()
    _h = logging.StreamHandler(_buf)
    _h.setLevel(logging.DEBUG)
    _lg = logging.getLogger("pulse.module.runtime_metrics")
    _lg.addHandler(_h)
    _lg.setLevel(logging.DEBUG)
    return _buf, _h, _lg


def _afc():
    from nucleus.runtime_metrics import AdaptiveFrequencyController
    _m = AdaptiveFrequencyController.__new__(AdaptiveFrequencyController)
    _m._pause_events = []
    return _m


# ══════════ 刀3（P1）：自适应降频 duration 负值修复 ══════════

def test_m49392_knife3_pause_no_duration_shows_in_progress():
    """暂停类（duration_s=None）必须打印 `duration=进行中`，不得是 `-s`。"""
    _buf, _h, _lg = _logbuf()
    try:
        _afc()._emit_pause_event("pause", scope="op", name="x",
                                 to_level="L2", duration_s=None, reason="高压")
    finally:
        _lg.removeHandler(_h)
    _out = _buf.getvalue()
    assert "duration=进行中" in _out, _out
    assert "duration=-s" not in _out, _out


def test_m49392_knife3_resume_positive_duration():
    _buf, _h, _lg = _logbuf()
    try:
        _afc()._emit_pause_event("resume_exec", scope="op", name="x",
                                 from_level="L2", to_level="L0",
                                 duration_s=1370.5, reason="恢复")
    finally:
        _lg.removeHandler(_h)
    _out = _buf.getvalue()
    assert "duration=1370.5s" in _out, _out
    assert "duration=-" not in _out, _out


def test_m49392_knife3_negative_clamped_not_hidden():
    """负数（理论不该出现）归零并标 `clamped`，不静默藏。"""
    _buf, _h, _lg = _logbuf()
    try:
        _afc()._emit_pause_event("resume_exec", scope="op", name="x",
                                 duration_s=-3.0, reason="异常")
    finally:
        _lg.removeHandler(_h)
    _out = _buf.getvalue()
    assert "duration=0s(clamped)" in _out, _out


def test_m49392_knife3_format_has_no_hardcoded_s():
    """格式串不得再写死 `%ss`（否则 None 拼接又成 `-s`）。"""
    _s = _read("nucleus/runtime_metrics.py")
    assert '" duration=%ss 因=%s"' not in _s
    assert '" duration=%s 因=%s"' in _s


def test_m49392_knife3_exec_path_already_guarded():
    """执行恢复路径仍保留 `max(0.0, ...)`（原保护不动）。"""
    _s = _read("nucleus/runtime_metrics.py")
    assert "max(0.0, _now - float(_paused_at))" in _s


# ══════════ 刀2（P1）：WinError 5 写盘失败兜底 ══════════

def _pr():
    from nucleus.data import persist_retry as _p
    return _p


def test_m49392_knife2_normal_write_ok(tmp_path):
    import json
    _p = str(tmp_path / "ok.json")
    _r = _pr().save_json_with_retry(_p, {"a": 1}, who="t")
    assert _r["ok"] is True and _r["attempts"] == 1
    assert json.load(io.open(_p, encoding="utf-8")) == {"a": 1}


def test_m49392_knife2_permission_retries_then_failed(tmp_path, monkeypatch):
    """写入被拒 → 重试 3 次 → 落 failed，**原文件未破坏**。"""
    import json
    _p = str(tmp_path / "vl.json")
    io.open(_p, "w", encoding="utf-8").write('{"old": "KEEP"}')

    _calls = [0]
    _real = os.replace

    def _bad(_s, _d):
        _calls[0] += 1
        raise PermissionError(13, "Access is denied", _d)

    monkeypatch.setattr(os, "replace", _bad)
    _r = _pr().save_json_with_retry(_p, {"new": "X"}, who="t.fail")
    monkeypatch.setattr(os, "replace", _real)

    assert _r["ok"] is False
    assert _r["attempts"] == 4, _r           # 1 首次 + 3 重试
    assert _calls[0] == 4
    # 原文件未破坏
    assert json.load(io.open(_p, encoding="utf-8")) == {"old": "KEEP"}
    # failed 落盘且载荷完整
    _fp = _r["failed_path"]
    assert _fp and os.path.isfile(_fp)
    _row = json.loads(io.open(_fp, encoding="utf-8").read().strip().splitlines()[-1])
    assert _row["payload"] == {"new": "X"}
    assert _row["error_type"] == "PermissionError"
    assert _row["path"] == _p


def test_m49392_knife2_failed_is_append_not_overwrite(tmp_path, monkeypatch):
    """failed 文件必须 **append**（第二次失败不覆盖第一次）。"""
    _p = str(tmp_path / "x.json")

    def _bad(_s, _d):
        raise PermissionError(13, "denied", _d)

    monkeypatch.setattr(os, "replace", _bad)
    _r1 = _pr().save_json_with_retry(_p, {"n": 1}, who="t1")
    _r2 = _pr().save_json_with_retry(_p, {"n": 2}, who="t2")
    _fp = _r1["failed_path"]
    assert _fp == _r2["failed_path"]
    _lines = [l for l in io.open(_fp, encoding="utf-8").read().strip().splitlines() if l]
    assert len(_lines) == 2, _lines


def test_m49392_knife2_switch_off_single_attempt(tmp_path, monkeypatch):
    """开关关 ⇒ 单次尝试、不写 failed 文件。"""
    import config
    _p = str(tmp_path / "y.json")
    monkeypatch.setattr(config, "ENABLE_M49392_PERSIST_RETRY", False, raising=False)

    def _bad(_s, _d):
        raise PermissionError(13, "denied", _d)

    monkeypatch.setattr(os, "replace", _bad)
    _r = _pr().save_json_with_retry(_p, {"x": 1}, who="t.off")
    assert _r["attempts"] == 1
    assert _r["failed_path"] is None
    assert not [f for f in os.listdir(str(tmp_path)) if ".failed_" in f]


def test_m49392_knife2_two_call_sites_wired():
    """两处写盘都必须走兜底。"""
    _s = _read("nucleus/mnemosyne/verification_learning_hub.py")
    assert _s.count("save_json_with_retry") >= 2, "lesson + verification 两处都要接"


def test_m49392_knife2_config_default_on():
    import config
    assert config.ENABLE_M49392_PERSIST_RETRY is True, "数据安全兜底必须默认开"


def test_m49392_knife2_stats_exposed():
    _st = _pr().get_stats()
    for _k in ("enabled", "retry_backoff_sec", "failed_suffix", "note"):
        assert _k in _st
    assert _st["retry_backoff_sec"] == [0.5, 1.0, 2.0]


# ══════════ 刀4（P2）：断言缺前缀 · 规范收口 ══════════

def _el():
    from nucleus.world_model import expectation_ledger as _e
    return _e


def test_m49392_knife4_a1_cluster_exempt_no_warning(monkeypatch):
    """`a1.cluster.*` 已登记豁免 ⇒ 返回 True 且**不告警**。"""
    _m = _el()
    _m._PREFIX_MISS_SEEN.clear()
    _buf = io.StringIO()
    _h = logging.StreamHandler(_buf)
    _lg = logging.getLogger("pulse")
    _lg.addHandler(_h)
    _old = _lg.level
    _lg.setLevel(logging.DEBUG)
    try:
        assert _m._m321_check_prefix(
            "a1.cluster.Foo.zero_in_degree_ratio") is True
    finally:
        _lg.removeHandler(_h)
        _lg.setLevel(_old)
    assert "a1.cluster" not in _buf.getvalue(), "豁免族仍在告警"


def test_m49392_knife4_unknown_prefix_still_warns():
    """真缺前缀的仍要告警（不许一豁免就全放过）。"""
    _m = _el()
    _m._PREFIX_MISS_SEEN.clear()
    assert _m._m321_check_prefix("weird.thing.without_prefix") is False


def test_m49392_knife4_existing_prefixes_unaffected():
    _m = _el()
    for _aid in ("mastery.x", "a4.coverage.X", "a4_old", "handbook.y",
                 "manual.z", "loop.w"):
        assert _m._m321_check_prefix(_aid) is True, _aid


def test_m49392_knife4_gap_reason_still_ok():
    _m = _el()
    assert _m._m321_check_prefix("whatever", "no_measurement_source") is True


def test_m49392_knife4_exempt_has_reason():
    """豁免必须带 reason（可审计）。"""
    _m = _el()
    assert "a1.cluster." in _m._ASSERT_ID_EXEMPT_PREFIXES
    _reason = _m._ASSERT_ID_EXEMPT_PREFIXES["a1.cluster."]
    assert "493.92" in _reason and len(_reason) > 20


def test_m49392_knife4_generator_prefix_unchanged():
    """红线：不改生成处前缀（`a1.cluster.` 仍由 collect_assertions 产出）。"""
    _s = _read("nucleus/world_model/expectation_ledger.py")
    assert '"a1.cluster.%s.zero_in_degree_ratio" % _cname' in _s
    # 小林裁决②：a1. 仍不得进 _CRITERIA_GAP_PREFIXES
    assert '_CRITERIA_GAP_PREFIXES = ("mastery.", "handbook.", "a4.", "a4_", "manual.")' in _s


def test_m49392_knife3_no_threshold_change():
    """红线：不改降频判定阈值/暂停恢复逻辑。"""
    _s = _read("nucleus/runtime_metrics.py")
    for _k in ('QUEUE_DEPTH_THRESHOLD_MEDIUM',
               'QUEUE_DEPTH_THRESHOLD_HIGH',
               'QUEUE_DEPTH_THRESHOLD_CRITICAL',
               'def set_level'):
        assert _k in _s, f"降频核心（{_k}）被动了"
