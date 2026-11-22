"""493.96 批 · B1 补修 + B2 搜索抓取 + B4 诊断可见。"""
import inspect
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


def _v():
    from nucleus.ssrf_guard import validate_outbound_url
    return validate_outbound_url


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


# ══════════════════════════════════════════════════════════════════════
# 刀2：搜索/文章路径解除 5 域误伤（enforce_whitelist）
# ══════════════════════════════════════════════════════════════════════

def test_m49396_knife2_search_entry_not_blocked_by_whitelist():
    """搜索入口（sogou/duckduckgo/google）在 enforce=False 下放行。"""
    for _u in ("https://www.sogou.com/web",
               "https://lite.duckduckgo.com/lite/?q=x",
               "https://www.google.com/search?q=x",
               "https://example.org/article"):
        _ok, _why = _v()(_u, enforce_whitelist=False)
        assert _ok is True, f"{_u} -> {_why}"


def test_m49396_knife2_default_still_enforces_whitelist():
    """默认（open_url）仍走白名单：sogou 不在 5 域里 ⇒ 拒。"""
    assert _v()("https://www.sogou.com/web")[0] is False
    assert _v()("https://www.baidu.com/")[0] is True


def test_m49396_knife2_ssrf_checks_still_apply_when_false():
    """★核心：enforce=False **只跳过域名白名单**，SSRF 静态检查一条不少。"""
    _cases = [
        ("https://127.0.0.1/", "IP 字面量"),
        ("https://169.254.169.254/latest/meta-data/", "IP 字面量"),
        ("http://localhost/", "localhost"),
        ("http://foo.localhost/", "localhost"),
        ("file:///C:/Windows/win.ini", "协议"),
        ("http://example.com:8080/", "非标端口"),
        ("https://a@evil.com/", "userinfo"),
        ("http://[::1]/", "IP 字面量"),
    ]
    for _u, _kw in _cases:
        _ok, _why = _v()(_u, enforce_whitelist=False)
        assert _ok is False, f"{_u} 应被拒但放行"
        assert _kw in _why, f"{_u} 拒绝原因不含「{_kw}」：{_why}"


def test_m49396_knife2_blacklist_still_applies_when_false():
    """黑名单在 enforce=False 下**仍然生效**（只有白名单被跳过）。"""
    _ok, _why = _v()("https://www.sogou.com/", whitelist=[],
                     blacklist=["sogou.com"], enforce_whitelist=False)
    assert _ok is False and "黑名单" in _why


def test_m49396_knife2_signature_has_enforce_param():
    _p = inspect.signature(_v()).parameters
    assert "enforce_whitelist" in _p
    assert _p["enforce_whitelist"].default is True, "默认必须 True（open_url 语义）"


def test_m49396_knife2_wired_in_search_deep_only():
    """源码：`_search_deep` 的**实际调用**传 False，`_on_open_url` 用默认 True。

    注意：注释里也会提到 `enforce_whitelist=False`（解释性文字），
    所以不能用 `count()` 断言 1，要看**函数体内的调用行**。
    """
    _s = _read("organs/motor/PulseController.py")
    # 必须带 `(self` —— 否则 `def _search_deep` 会先匹配到 `_search_deep_headless`（:884）
    _i = _s.find("def _on_open_url(self")
    _j = _s.find("def _search_deep(self")
    assert _i > 0 and _j > _i, f"函数定位失败 i={_i} j={_j}"

    def _code_calls(_body: str) -> int:
        """只数**非注释**行里的 `enforce_whitelist=False`。"""
        return sum(1 for _l in _body.splitlines()
                   if "enforce_whitelist=False" in _l
                   and not _l.strip().startswith("#"))

    assert _code_calls(_s[_i:_j]) == 0, "open_url 不得跳过白名单"
    # `_search_deep` 到下一个 def 之前
    _k = _s.find("\n    def ", _j + 10)
    assert _code_calls(_s[_j:_k if _k > 0 else len(_s)]) == 1, \
        "_search_deep 必须有一处传 enforce_whitelist=False"
