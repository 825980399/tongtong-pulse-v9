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


def test_m49392_knife3_no_threshold_change():
    """红线：不改降频判定阈值/暂停恢复逻辑。"""
    _s = _read("nucleus/runtime_metrics.py")
    for _k in ('QUEUE_DEPTH_THRESHOLD_MEDIUM',
               'QUEUE_DEPTH_THRESHOLD_HIGH',
               'QUEUE_DEPTH_THRESHOLD_CRITICAL',
               'def set_level'):
        assert _k in _s, f"降频核心（{_k}）被动了"
