"""493.80 批 · 幽灵真根因（cancelled future）+ scnet 状态 + 补丁协议 + 心跳续链。"""
import concurrent.futures as _cf
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ 刀1：cancelled future ⇒ 记 dropped ⇒ ghost 归零 ══════════

def _on(monkeypatch, name, val=True):
    import config
    monkeypatch.setattr(config, name, val)


def test_m49380_knife1_cancelled_future_is_dropped(monkeypatch):
    """最小复现：1 个 dispatch 的 future 被 cancel ⇒ 必须记 dropped，ghost 归零。"""
    _on(monkeypatch, "ENABLE_M488_EVENT_LEDGER", True)
    _on(monkeypatch, "ENABLE_M488_FANOUT_STAT", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _et = "time.tick"
    # 模拟"matched 已计 1"（派发前）+ dispatch future 被取消
    _f._event_matched_count[_et] = 1
    _fut = _cf.Future()
    _fut.cancel()
    _f._m49380_make_cancel_probe(_et)(_fut)
    _row = _f._m488_compute_ledger()[_et]
    assert _row["matched"] == 1
    assert _row["handled"] == 0
    assert _row["dropped"].get("future_cancel") == 1
    assert _row["ghost_loss"] == 0, f"ghost 未归零：{_row}"


def test_m49380_knife1_normal_future_not_dropped(monkeypatch):
    """正常完成的 future 不得被误记 dropped（否则 ghost 会变负/掩盖真问题）。"""
    _on(monkeypatch, "ENABLE_M488_EVENT_LEDGER", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _fut = _cf.Future()
    _fut.set_result(True)
    _f._m49380_make_cancel_probe("time.tick")(_fut)
    assert not _f._event_dropped.get("time.tick")


def test_m49380_knife1_submit_has_cancel_probe():
    """静态守卫：pool.submit 之后必须挂 add_done_callback（防回退）。"""
    _src = open(os.path.join(_ROOT, "nucleus", "field", "InfoField.py"),
                encoding="utf-8").read()
    _i = _src.index("_fut = pool.submit(self._dispatch_handler")
    _ctx = _src[_i:_i + 1200]
    assert "add_done_callback" in _ctx, "submit 后未挂 cancel 探针"
    assert "_m49380_make_cancel_probe" in _src


# ══════════ 刀2：scnet 状态口径 ══════════

def test_m49380_knife2_scnet_not_placeholder_auth_failed():
    """scnet 不得停留在 `auth_failed + fail_count=0` 的初始化占位。"""
    _p = os.path.join(_ROOT, "data", "monitor", "llm_channel_state.json")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("状态文件缺失")
    with open(_p, encoding="utf-8") as _f:
        _d = json.load(_f)
    _r = ((_d.get("channels") or {}).get("scnet-tokenplan") or {})
    if not _r:
        import pytest
        pytest.skip("scnet 未登记")
    _placeholder = (str(_r.get("state")) == "auth_failed"
                    and int(_r.get("fail_count") or 0) == 0)
    assert not _placeholder, f"scnet 仍是占位 auth_failed：{_r}"


def test_m49380_knife2_channel_governance():
    """#26 治理三项：PAID_CHANNELS 含 scnet / priority 末位 / 月额表有条目。"""
    import config
    assert "scnet-tokenplan" in set(config.PAID_CHANNELS), "PAID_CHANNELS 缺 scnet"
    _ls = config.REMOTE_API_CHANNELS.get("default_channels") or []
    _scnet = next((c for c in _ls if c.get("name") == "scnet-tokenplan"), None)
    assert _scnet, "scnet 渠道缺失"
    # 排除 >=90 的下架哨兵（如 modelscope 的 priority=99）
    _max_pri = max(int(c.get("priority") or 0) for c in _ls
                   if c.get("name") != "deepseek"
                   and int(c.get("priority") or 0) < 90)
    assert int(_scnet.get("priority") or 0) >= _max_pri, \
        f"scnet priority={_scnet.get('priority')} 未排最后（max={_max_pri}）"
    from nucleus.llm.call_recorder import CHANNEL_MONTHLY_QUOTA as _Q
    assert "scnet-tokenplan" in _Q, "月额表缺 scnet"
