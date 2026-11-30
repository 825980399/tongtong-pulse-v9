"""493.93 批 · 死渠道收口 + 历史红基线 + K1a 判据 + 三无高频观测。"""
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1（P0）：retired 必须被 filter_candidates 跳过 ══════════

def _store():
    from nucleus.llm import channel_state_store as _s
    return _s


def test_m49393_knife1_retired_constant_exists():
    _s = _store()
    assert hasattr(_s, "_RETIRED"), "缺 _RETIRED 常量"
    assert _s._RETIRED == "retired"


def test_m49393_knife1_retired_filtered_out(monkeypatch):
    """`retired` 渠道必须被 `filter_candidates` 跳过（刀1 核心）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M491_CHANNEL_STATE_PERSIST", True,
                        raising=False)
    _s = _store()
    _s.reset_for_tests()
    # 按名字区分：死渠道 retired，活渠道 ok
    monkeypatch.setattr(_s, "state_of",
                        lambda _n: _s._RETIRED if _n == "dead-ch" else _s._OK)
    _out = _s.filter_candidates([{"name": "dead-ch", "priority": 1},
                                 {"name": "live-ch", "priority": 2}])
    assert [c["name"] for c in _out] == ["live-ch"], _out


def test_m49393_knife1_all_dead_states_filtered(monkeypatch):
    """4 个旧状态 + retired 都要被跳过（不能只加 retired 漏了旧的）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M491_CHANNEL_STATE_PERSIST", True,
                        raising=False)
    _s = _store()
    for _st in (_s._EXHAUSTED, _s._DEAD, _s._AUTH_FAILED,
                _s._RATE_LIMITED, _s._RETIRED):
        _s.reset_for_tests()
        monkeypatch.setattr(_s, "state_of", lambda _n, _v=_st: _v)
        assert _s.filter_candidates([{"name": "x"}]) == [], _st
    # ok 的必须留
    _s.reset_for_tests()
    monkeypatch.setattr(_s, "state_of", lambda _n: _s._OK)
    assert len(_s.filter_candidates([{"name": "x"}])) == 1


def test_m49393_knife1_switch_off_passthrough(monkeypatch):
    """开关关 ⇒ 原样返回（逐字回改前，不读状态）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M491_CHANNEL_STATE_PERSIST", False,
                        raising=False)
    _s = _store()
    _in = [{"name": "a"}, {"name": "b"}]
    assert _s.filter_candidates(_in) is _in


def test_m49393_knife1_state_of_keeps_retired(monkeypatch, tmp_path):
    """`state_of` 必须保留 `retired`（不得归一成 ok）。"""
    _s = _store()
    monkeypatch.setattr(_s, "_STATES", {"ch": {"state": "retired",
                                              "fail_count": 201}})
    monkeypatch.setattr(_s, "persist_on", lambda: True)
    monkeypatch.setattr(_s, "_load_locked", lambda: None)
    assert _s.state_of("ch") == "retired"


def test_m49393_knife1_smoke_does_not_revive_retired():
    """红线：smoke 归一**不得**把 `retired` 改回 ok（人工下线不可自动复活）。"""
    _src = _read("nucleus/llm/channel_state_store.py")
    # smoke 归一集合必须仍只有 exhausted/dead
    assert '_EXHAUSTED, _DEAD, "exhausted", "dead"' in _src
    assert "_RETIRED" not in _src.split("_sm = _m49381_smoke_ok_map")[1].split(
        "_STATES")[0], "smoke 归一里混入了 _RETIRED（会导致人工下线被自动复活）"


def test_m49393_knife1_auth_normalize_does_not_touch_retired():
    """auth_failed 归一只针对 `_AUTH_FAILED`，不得误伤 retired。"""
    _src = _read("nucleus/llm/channel_state_store.py")
    _seg = _src.split("_AUTH_FAILED")[1][:400] if "_AUTH_FAILED" in _src else ""
    assert "_RETIRED" not in _seg


def test_m49393_knife1_retired_reason_kept():
    """493.90 刀5 写的 `retired_reason` 字段必须保留（不删）。"""
    import json
    _p = os.path.join(_ROOT, "data", "monitor", "llm_channel_state.json")
    if not os.path.isfile(_p):
        return          # 状态文件缺失时跳过（不误判）
    _d = json.load(io.open(_p, encoding="utf-8"))
    _ch = (_d.get("channels") or {}).get("bailian-deepseek-v41-flash") or {}
    if _ch.get("state") == "retired":
        assert _ch.get("retired_reason"), "retired_reason 被删了"
        assert int(_ch.get("fail_count") or 0) == 201, "fail_count 被清零"
