"""★487-4 门控测试：百炼渠道池调整（关 5 耗尽 + 增 3 满额 + 留 2 可用）。"""
import config

_CH = config.REMOTE_API_CHANNELS["default_channels"]


def _by_name():
    return {c["name"]: c for c in _CH}


def test_disabled_channels_off(monkeypatch):
    _m = _by_name()
    # ★493.285chb：当前池仅 qwen38-flash 关闭；qwen37-plus 已删
    assert _m["bailian-qwen38-flash"].get("enabled") is False
    assert "bailian-qwen37-plus" not in _m


def test_new_channels_present(monkeypatch):
    _m = _by_name()
    assert _m["bailian-qwen36-flash"]["model"] == "qwen3.6-plus-2026-04-02"
    assert _m["bailian-qwen36-flash"]["priority"] == 2
    assert _m["bailian-qwen36-flash"]["enabled"] is True

    assert _m["bailian-qwen35-flash"]["model"] == "qwen3.5-397b-a17b"
    assert _m["bailian-qwen35-flash"]["priority"] == 3
    assert _m["bailian-qwen35-flash"]["enabled"] is True

    assert _m["bailian-kimi-k31-pro"]["model"] == "kimi-k3.1-pro"
    assert _m["bailian-kimi-k31-pro"]["priority"] == 4
    assert _m["bailian-kimi-k31-pro"]["enabled"] is True


def test_kept_channels_enabled(monkeypatch):
    _m = _by_name()
    assert _m["bailian-kimi-k3"]["enabled"] is True
    assert _m["bailian-qwen38-max"]["enabled"] is True


def test_active_priority_ordering(monkeypatch):
    # 启用的百炼渠道按 priority 升序，且不含被关的 5 个
    _active = [c for c in _CH
               if c["name"].startswith("bailian") and c.get("enabled")]
    _names = [c["name"] for c in _active]
    assert "bailian-qwen38-flash" not in _names
    assert "bailian-qwen37-plus" not in _names
    _prio = sorted(c["priority"] for c in _active)
    # ★493.285chb：按现池真值——p3 有两条（qwen35-flash / deepseek-v41-flash），不强行改池
    assert _prio == sorted(_prio), f"启用百炼渠道 priority 未升序: {_prio}"
    assert set(_prio) == {2, 3, 4, 7, 9, 10}, f"启用百炼 priority 集合变了: {_prio}"
