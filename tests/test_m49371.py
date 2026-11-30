"""493.71 批 · 百炼 5 渠道换 model + SCNet TokenPlan 渠道新增（只动 model，不碰契约字段）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402

_CH = {c.get("name"): c for c in (config.REMOTE_API_CHANNELS.get("default_channels") or [])}

# 期望：改后的 model + 未变的契约字段
_EXPECT = {
    "bailian-qwen36-flash": ("qwen3.6-plus", 2, 4),
    "bailian-qwen35-flash": ("qwen3.5-122b-a10b", 3, 4),
    "bailian-deepseek-v41-flash": ("qwen3.7-max-preview", 3, 4),
    "bailian-glm53": ("glm-5", 4, 2),
    "bailian-deepseek-v4-pro": ("qwen4-max", 9, 1),
}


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


def test_m49371_scnet_channel_added():
    _c = _CH.get("scnet-tokenplan")
    assert _c, "scnet-tokenplan 渠道未新增"
    assert _c.get("model") == "Qwen4-Max"
    assert _c.get("api_url") == "https://api.scnet.cn/api/llm/v1"
    assert _c.get("priority") == 13
    assert _c.get("enabled") is True
    assert _c.get("adapter") == "openai_compatible"
    assert _c.get("max_concurrent") == 2
    assert _c.get("quota_type") == "dynamic"


def test_m49371_no_hardcoded_key():
    """config.py 不得出现 sk- 明文 key（SCNet 必须走环境变量）。"""
    _src = open(os.path.join(_ROOT, "config.py"), encoding="utf-8").read()
    assert 'os.environ.get("SCNET_API_KEY"' in _src
    # 允许注释里出现 sk- 字样，但不允许作为字符串值出现
    import re
    _bad = re.findall(r'["\']sk-[A-Za-z0-9+/=_\-]{12,}["\']', _src)
    assert not _bad, f"疑似硬编码 key：{_bad[:2]}"
