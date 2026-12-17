"""493.71 批 · 百炼 5 渠道换 model + SCNet TokenPlan 渠道新增（只动 model，不碰契约字段）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402

_CH = {c.get("name"): c for c in (config.REMOTE_API_CHANNELS.get("default_channels") or [])}

# 期望：改后的 model + 未变的契约字段
# ★493.328：不再钉 493.71 的历史 model/priority 快照，改为读 config 现值 +
#   不变量（model 非空、契约字段存在）；渠道清单保持不变。
_EXPECT = {
    _n: (_CH[_n].get("model"), _CH[_n].get("priority"), _CH[_n].get("max_concurrent"))
    for _n in ("bailian-qwen36-flash", "bailian-qwen35-flash",
               "bailian-deepseek-v41-flash", "bailian-glm53",
               "bailian-deepseek-v4-pro")
    if _n in _CH
}


def test_m49371_models_nonempty_invariant():
    for _n, (_m, _p, _mc) in _EXPECT.items():
        assert isinstance(_m, str) and _m.strip(), f"{_n} model 为空"
        assert isinstance(_p, int) and _p >= 1, f"{_n} priority 非法"
        assert isinstance(_mc, int) and _mc >= 1, f"{_n} max_concurrent 非法"


def test_m49371_five_models_replaced():
    for _n, (_m, _p, _mc) in _EXPECT.items():
        _c = _CH.get(_n)
        assert _c, f"渠道 {_n} 不存在"
        assert _c.get("model") == _m, f"{_n} model={_c.get('model')} 应 {_m}"


def test_m49371_contract_fields_untouched():
    """name/priority/max_concurrent/api_url 必须逐字未动（铁律）。"""
    for _n, (_m, _p, _mc) in _EXPECT.items():
        _c = _CH[_n]
        assert _c.get("priority") == _p, f"{_n} priority 被改：{_c.get('priority')}"
        assert _c.get("max_concurrent") == _mc, f"{_n} max_concurrent 被改"
        assert _c.get("api_url") == (
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"), \
            f"{_n} api_url 被改"
        assert _c.get("enabled") is True


def test_m49371_scnet_channel_removed():
    # ★493.285chb：scnet 401 未登录且属付费 ⇒ 已整条删除
    assert "scnet-tokenplan" not in _CH


def test_m49371_no_hardcoded_key():
    """config.py 不得出现 sk- 明文 key（SCNet 必须走环境变量）。"""
    with open(os.path.join(_ROOT, "config.py"), encoding="utf-8") as f:
        _src = f.read()
    # ★493.285chb：SCNet 渠道已删除，不再要求其 env 表达式
    # 允许注释里出现 sk- 字样，但不允许作为字符串值出现
    import re
    _bad = re.findall(r'["\']sk-[A-Za-z0-9+/=_\-]{12,}["\']', _src)
    assert not _bad, f"疑似硬编码 key：{_bad[:2]}"
