# -*- coding: utf-8 -*-
"""426 刀4：modelscope 渠道降级（不删配置、只降级、可一键恢复）。

basetemp：`--basetemp=tmp/m426_bt_d4`（本批每文件独立 basetemp，铁律 58）。
"""

import config


def _ch(name, include_disabled=False):
    for _c in config.get_active_channels(include_disabled=include_disabled):
        if _c.get("name") == name:
            return _c
    return None


def test_10_dead_channel_not_selectable():
    """★478：402 余额耗尽的 siliconflow 已 enabled=False ⇒ 不在 active 列表里。

    （魔搭 478 起已恢复启用，不再承担"不可选"的反例角色。）
    """
    _names = [c["name"] for c in config.get_active_channels()]
    assert "siliconflow-qwen2-7b" not in _names
    assert config.get_primary_usable_channel().get("name") != "siliconflow-qwen2-7b"


def test_20_config_kept_verbatim_so_it_can_be_re_enabled():
    """★478：426 的「只降级不删配置」已被验证生效 —— 探针实测新模型可用后，
    魔搭以 Qwen/Qwen3.8-Flash-Next 恢复启用（p5）。

    本用例改守「结构字段仍在 + 已恢复」，即当年保留配置的**目的**已达成。
    """
    _c = _ch("modelscope", include_disabled=True)
    assert _c is not None, "整个渠道条目被删掉了 —— 违反「只降级不删配置」"
    assert _c["enabled"] is True
    assert _c["priority"] == 5
    assert _c["model"] == "Qwen/Qwen3.8-Flash-Next"
    assert _c["api_url"] == "https://api-inference.modelscope.cn/v1/chat/completions"
    assert "api_key" in _c and "api_url" in _c and "quota_type" in _c


def test_30_other_six_channels_order_untouched():
    """★493.328：已由「466 全表快照」改为**不变量断言**（渠道扩容不再假红）。

    守的仍是「modelscope 降级/恢复不影响他人」：优先级非递减、末位付费兜底、
    除已知并列外无重号、锚点渠道仍在池、旧 ark 不复活。
    """
    # p8 已知并列：qwen36-flash 因原 p2 与 qwen38-flash 重号，327 调到 p8 与 zhipu 并列。
    _KNOWN_TIES = {8: {"bailian-qwen36-flash", "zhipu"}}
    _chans = config.get_active_channels()
    _order = [(c["name"], c["priority"]) for c in _chans]
    assert [p for _, p in _order] == sorted(p for _, p in _order), _order
    assert _order[-1][0] == "deepseek" and _order[-1][1] == 13, _order[-1]
    _seen = {}
    for _n, _p in _order:
        _seen.setdefault(_p, set()).add(_n)
    # 与 m96 D3 同口径：只对 p1/p2/p5–p7 要求唯一（p3/p4 为历史上有意并列的百炼档；
    # p9–p12 的 TokenHub/豆包/智谱并列是新池的容量档，非顺序契约）。
    _dup = {p: names for p, names in _seen.items()
            if p <= 7 and p not in (3, 4) and len(names) > 1}
    assert _dup == {}, f"p1/p2/p5–p7 出现未登记并列: {_dup}"
    assert _seen.get(8) == _KNOWN_TIES[8], f"p8 并列集变化: {_seen.get(8)}"
    _by_name = {c["name"]: c["priority"] for c in _chans}
    for _n, _p in (("bailian-qwen38-flash", 2), ("modelscope", 5),
                   ("bailian-kimi-k3", 7), ("deepseek", 13)):
        assert _by_name.get(_n) == _p, f"锚点渠道 {_n} 应为 p{_p}，实际 {_by_name.get(_n)}"
    assert "ark-seed-evolving-new" not in _by_name
    assert len(_order) == len(config.get_active_channels())


def test_40_load_balance_never_returns_it():
    """418 负载均衡重排（真实消费点）拿到的是 active 列表，不会把 modelscope 捞回来。"""
    from nucleus.llm.channel_balance import order_by_load

    _ordered, _info = order_by_load(list(config.get_active_channels()))
    _names = [c["name"] for c in _ordered]
    _active = {c["name"] for c in config.get_active_channels()}
    assert "siliconflow-qwen2-7b" not in _names
    assert "modelscope" in _names
    assert len(_names) == len(config.get_active_channels())
    assert set(_names) == _active
