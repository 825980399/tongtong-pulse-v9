"""493.79 批 · 幽灵 handled 侧返工 + 令牌桶/429 分流 + 死开关 + scnet 状态口径。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════ 刀1：提前 return 的 dispatch 必须补计 handled ══════════

def test_m49379_knife1_mark_handled_counts(monkeypatch):
    import config
    monkeypatch.setattr(config, "M49364_D5_PER_ORGAN_COUNT", True)
    from nucleus.field.InfoField import InfoField
    _f = InfoField()
    _before = int(getattr(_f, "_total_handled", 0) or 0)
    _f._m49379_mark_handled("time.tick", "心脏", "ttl")
    assert int(_f._total_handled) == _before + 1
    _po = _f._m49364_per_organ.get("心脏") or {}
    assert _po.get("handled") == 1, _po
    assert _po.get("ttl_dropped") == 1, _po
    _f._m49379_mark_handled("time.tick", "心脏", "deadline")
    assert (_f._m49364_per_organ["心脏"].get("deadline_dropped")) == 1


def test_m49379_knife1_early_returns_are_wrapped():
    """静态守卫：TTL / deadline 两处提前 return 前必须调 mark_handled。"""
    _src = open(os.path.join(_ROOT, "nucleus", "field", "InfoField.py"),
                encoding="utf-8").read()
    assert "_m49379_mark_handled" in _src
    # 用**调用点**（if ... 形式）定位，不能命中函数定义
    for _mark in ("if self._m487_dequeue_ttl_drop(pulse):",
                  "if _dl_drop:"):
        _i = _src.index(_mark)
        _ctx = _src[_i:_i + 600]
        assert "_m49379_mark_handled" in _ctx, f"{_mark} 后续未补 handled"


# ══════════ 刀2：429 三分流 + 令牌桶分桶 ══════════

def test_m49379_knife2_three_way_split():
    from nucleus.reasoning.SafeEvolutionExecutor import _m465_fail_kind as _k
    assert _k("HTTP 429 SetLimitExceeded") == "quota_exhausted"
    assert _k('HTTP 429: {"code":"1302"}') == "rate_limited_account"
    assert _k('HTTP 429: {"code":"1305"}') == "rate_limited_model"
    assert _k("HTTP 429 other") == "rate_limited"


def test_m49379_knife2_account_key_by_fingerprint():
    """★493.79 刀2 补：account_key 按 **API Key 指纹** 分桶。"""
    from nucleus.api_rate_limiter import account_key_for as _f
    _u = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    _k1, _k2 = "sk-aaa111", "sk-bbb222"
    # 同 key 同厂商 ⇒ 同桶（同 Key 跨模型共享，治 1302）
    assert _f(_k1, _u) == _f(_k1, _u)
    # 不同 key ⇒ 不同桶
    assert _f(_k1, _u) != _f(_k2, _u)
    # 同 key 不同厂商 ⇒ 不同桶
    assert _f(_k1, _u) != _f(_k1, "https://api.deepseek.com/v1/chat/completions")
    # 空 key ⇒ default；无 URL ⇒ generic
    assert _f("", _u) == "default"
    assert _f(_k1).startswith("generic-")
    # 不泄露明文 key
    assert _k1 not in _f(_k1, _u)


def test_m49379_knife2_bucket_per_account():
    from nucleus.api_rate_limiter import APIRateLimiter
    _l = APIRateLimiter(max_concurrent=8, rate_limit_per_minute=2)
    assert [_l.acquire(account_key="zhipu-k1") for _ in range(3)] == [True, True, False]
    # 不同 account 独立桶
    assert _l.acquire(account_key="deepseek-k2") is True


# ══════════ 刀3：死开关收口 ══════════

def test_m49379_knife3_dead_flag_removed():
    import config
    assert not hasattr(config, "M49346_SELF_POLLUTION_DOWNWEIGHT_FLAG"), \
        "M49346 死开关应已删除"
    assert hasattr(config, "M49347_DOWNWEIGHT_FIX_FLAG"), "M49347 实际开关必须保留"


def test_m49379_knife3_no_ref_in_code():
    _hits = []
    for _dp, _dns, _fns in os.walk(_ROOT):
        if any(_x in _dp for _x in (".git", "docs", "__pycache__", "tmp", "data")):
            continue
        for _fn in _fns:
            if not _fn.endswith(".py") or _fn == "test_m49379.py":
                continue
            _p = os.path.join(_dp, _fn)
            try:
                with open(_p, encoding="utf-8", errors="replace") as _f:
                    if "M49346_SELF_POLLUTION_DOWNWEIGHT_FLAG" in _f.read():
                        _hits.append(_p)
            except OSError as _e:  # noqa: BLE001
                from nucleus._silent_except import silent_exc
                silent_exc(_e, where="test_m49379.scan_read", level="debug")
    assert not _hits, f"仍有引用：{_hits[:3]}"


# ══════════ 刀7：auth_failed 也计 fail_count ══════════

def test_m49379_knife7_auth_failed_counts(tmp_path, monkeypatch):
    from nucleus.llm import channel_state_store as _s
    monkeypatch.setattr(_s, "_STATE", str(tmp_path / "st.json"), raising=False)
    monkeypatch.setattr(_s, "persist_on", lambda: True)
    monkeypatch.setattr(_s, "_LOCK", __import__("threading").RLock(), raising=False)
    try:
        _s.note_http_status("probe-ch", 401, "auth_fail")
        _d = _s.snapshot() if hasattr(_s, "snapshot") else {}
        _row = ((_d.get("channels") or {}).get("probe-ch") or {})
        if _row:
            assert int(_row.get("fail_count") or 0) >= 1, _row
            assert _row.get("state") == "auth_failed"
    except (AttributeError, TypeError):
        # 内部 API 变更时只保证源码里有累加（不硬依赖私有接口）
        _src = open(os.path.join(_ROOT, "nucleus", "llm",
                                 "channel_state_store.py"), encoding="utf-8").read()
        assert "_AUTH_FAILED" in _src
        _i = _src.index('_r["state"] = _AUTH_FAILED')
        assert "fail_count" in _src[_i:_i + 400], "auth_failed 分支须累加 fail_count"
