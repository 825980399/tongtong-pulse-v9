"""493.96 批 · B1 补修 + B2 搜索抓取 + B4 诊断可见。"""
import io
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def _ctl(wl, bl):
    """构造只带域名单状态的 controller 替身。"""
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._headless_cfg = {"domain_whitelist": wl, "domain_blacklist": bl}
    _c._log = lambda *a, **k: None
    _c._get_headless_config = lambda k, d=None: _c._headless_cfg.get(k, d)
    return _c


# ══════════════════════════════════════════════════════════════════════
# 刀1：pay.* / admin.* / login.* 前缀通配（493.95 刀1 的回归）
# ══════════════════════════════════════════════════════════════════════

def test_m49396_knife1_prefix_blacklist_blocks_subdomain():
    """★核心回归：`pay.*` 必须拦 `pay.bing.com`（改前被白名单放行）。"""
    _c = _ctl(wl=["*.bing.com"], bl=["pay.*", "admin.*", "login.*"])
    for _u in ("https://pay.bing.com/", "https://admin.bing.com/",
               "https://login.bing.com/"):
        assert _c._check_domain_permission(_u) is False, _u


def test_m49396_knife1_prefix_does_not_overreach():
    """前缀通配不得误伤：`www.bing.com` 仍要放行。"""
    _c = _ctl(wl=["*.bing.com"], bl=["pay.*", "admin.*", "login.*"])
    for _u in ("https://www.bing.com/", "https://cn.bing.com/search?q=x"):
        assert _c._check_domain_permission(_u) is True, _u


def test_m49396_knife1_prefix_exact_and_suffix():
    """`pay.com`（等于前缀）、`pay.com.evil`（H32 不回退）也要拒。"""
    _c = _ctl(wl=["*"], bl=["pay.*"])
    # 白名单 `*` 归一为空 ⇒ 不命中 ⇒ 只有黑名单能拦
    for _u in ("https://pay.com/", "https://pay.com.evil/"):
        assert _c._check_domain_permission(_u) is False, _u


def test_m49396_knife1_suffix_blacklist_still_works():
    """后缀黑名单 `*.facebook.com` 不受影响（两个方向不互相污染）。"""
    _c = _ctl(wl=["*.bing.com"], bl=["*.facebook.com"])
    assert _c._check_domain_permission("https://www.facebook.com/") is False
    assert _c._check_domain_permission("https://www.bing.com/") is True


def test_m49396_knife1_prefix_branch_present():
    """源码必须有前缀通配分支（`endswith(".*")`）。"""
    _s = _read("organs/motor/PulseController.py")
    assert '_pp.endswith(".*")' in _s
    assert '_domain.startswith(_prefix + ".")' in _s


def test_m49396_knife1_h32_not_regressed():
    """H32 不回退：`baidu.com.evil` 仍不命中 `baidu.com`。"""
    _c = _ctl(wl=["baidu.com"], bl=[])
    assert _c._check_domain_permission("https://baidu.com.evil/") is False
    assert _c._check_domain_permission("https://www.baidu.com/") is True
