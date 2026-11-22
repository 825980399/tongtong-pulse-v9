"""493.92 批 · 四项拍板项（持股追踪 / channel 错误明细 / 4980 半接线 / patch_chain 路径）。"""
import io
import logging
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _dl():
    from nucleus import m491_deadlock as _d
    return _d


# ══════════ 项1（P0）：锁持有者追踪 ══════════

def test_m49392_item1_switch_off_no_holder(monkeypatch):
    """两开关都关 ⇒ 不记 holder（零开销）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49392_LOCK_HOLDER_TRACE", False,
                        raising=False)
    monkeypatch.setattr(config, "ENABLE_M491_DEADLOCK_DETECT", False,
                        raising=False)
    _d = _dl()
    _d.reset_holders_for_tests()
    _d.note_acquired("内在世界", "time.tick")
    assert _d.holder_of("内在世界") == {}
    assert _d.holders_snapshot()["holders"] == {}


def test_m49392_item1_records_holder_detail(monkeypatch):
    """开关开 ⇒ 记 tid/thread/stack/event/acquired_at。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49392_LOCK_HOLDER_TRACE", True,
                        raising=False)
    _d = _dl()
    _d.reset_holders_for_tests()
    _d.note_acquired("内在世界", "time.tick")
    _h = _d.holder_of("内在世界")
    assert _h, "未记录 holder"
    for _k in ("tid", "thread", "stack", "event", "acquired_at"):
        assert _k in _h, f"缺 {_k}"
    assert _h["event"] == "time.tick"
    assert "test_m49392_items" in _h["stack"], _h["stack"]


def test_m49392_item1_release_clears(monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_M49392_LOCK_HOLDER_TRACE", True,
                        raising=False)
    _d = _dl()
    _d.reset_holders_for_tests()
    _d.note_acquired("内在世界", "time.tick")
    _d.note_released("内在世界")
    assert _d.holder_of("内在世界") == {}


def test_m49392_item1_long_hold_named(monkeypatch):
    """持有 ≥5s ⇒ 点名（WARNING 落盘）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49392_LOCK_HOLDER_TRACE", True,
                        raising=False)
    _d = _dl()
    _d.reset_holders_for_tests()
    _buf = io.StringIO()
    _h = logging.StreamHandler(_buf)
    _lg = logging.getLogger("pulse")
    _lg.addHandler(_h)
    _old = _lg.level
    _lg.setLevel(logging.DEBUG)
    try:
        _d.note_acquired("内在世界", "time.tick")
        # 把 acquired_at 拨到 6s 前（不真等 6 秒）
        with _d._LOCK:
            _d._HOLDERS["内在世界"]["acquired_at"] -= 6.0
        _d.note_released("内在世界")
    finally:
        _lg.removeHandler(_h)
        _lg.setLevel(_old)
    _out = _buf.getvalue()
    assert "长持有" in _out, _out
    assert "内在世界" in _out
    assert _d.holders_snapshot()["long_hold_count"] >= 1


def test_m49392_item1_acquired_called_in_infofield():
    """`note_acquired` 必须在 acquire 后被调用（补 491 半接线）。"""
    _s = _read("nucleus/field/InfoField.py")
    assert "note_acquired(organ_name" in _s
    assert "note_released(organ_name)" in _s


def test_m49392_item1_config_default_off():
    import config
    assert config.ENABLE_M49392_LOCK_HOLDER_TRACE is False


# ══════════ 项2（P1）：channel 错误明细落盘 ══════════

def test_m49392_item2_last_error_carries_status_code():
    """`last_error` 必须带 HTTP 状态码，不再只有 `http_error` 一个词。"""
    _s = _read("nucleus/llm/channel_health.py")
    # 记录入口接受 detail / status_code
    assert "status_code" in _s or "detail" in _s


def test_m49392_item2_snapshot_exposes_last_error():
    from nucleus.llm.channel_health import ChannelHealthTracker as _T
    _t = _T(circuit_break_threshold=10)
    _t.record("probe", False, detail="http=400 body=Access denied for model")
    _snap = _t.snapshot()["probe"]
    assert "http=400" in str(_snap.get("last_error")), _snap
    assert "Access denied" in str(_snap.get("last_error")), _snap


def test_m49392_item2_existing_calls_unaffected():
    """旧调用 `record(name, False)` 仍可用（detail 可选）。"""
    from nucleus.llm.channel_health import ChannelHealthTracker as _T
    _t = _T(circuit_break_threshold=10)
    _t.record("c1", False)
    _t.record("c1", True, latency=1.2)
    assert _t.snapshot()["c1"]["calls"] == 2
