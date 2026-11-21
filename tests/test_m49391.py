"""493.91 批 · 运行信息第二通道 + 493.89 偏差收口。"""
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀3（P2）：锁等待阈值进 config ══════════

def test_m49391_knife3_default_value_unchanged(monkeypatch):
    """默认 50.0 与 493.89 硬编码逐字一致。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.setattr(config, "M49391_LOCK_WAIT_WARN_MS", 50.0, raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 50.0


def test_m49391_knife3_reads_config(monkeypatch):
    """改 config 后按新值判定。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.setattr(config, "M49391_LOCK_WAIT_WARN_MS", 30.0, raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 30.0


def test_m49391_knife3_missing_key_falls_back(monkeypatch):
    """config 缺键 ⇒ 回退 50.0（不崩）。"""
    import config
    from nucleus.self_inspector import SelfInspector
    monkeypatch.delattr(config, "M49391_LOCK_WAIT_WARN_MS", raising=False)
    _s = SelfInspector.__new__(SelfInspector)
    assert _s._m49391_lock_wait_warn_ms() == 50.0


def test_m49391_knife3_judgement_still_threshold_based():
    """判定逻辑不变：p95 >= 阈值才告警。"""
    _s = _read("nucleus/self_inspector.py")
    assert "_m49391_lock_wait_warn_ms()" in _s
    assert "float(_p95) < self._m49391_lock_wait_warn_ms()" in _s
    # 不得再引用旧硬编码
    assert "self.M49389_LOCK_WAIT_WARN_MS" not in _s


def test_m49391_knife3_config_present():
    import config
    assert float(config.M49391_LOCK_WAIT_WARN_MS) == 50.0
