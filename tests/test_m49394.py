"""493.94 批 · B0 安全底座：H1 安全函数回归（H2S-16）。

按星轨裁决 §六：
  · `is_safe_http_url` 已有 13 条测试，**只补边界**（ftp / 元数据 / localhost 语义）；
  · 重点补 `_check_domain_permission` / `_check_file_permission` /
    `validate_outbound_url` 三个 0 覆盖函数；
  · `_check_domain_permission` 的 H32 绕过（`baidu.com.evil`）用 **xfail** 记录，
    **不冒充已修**；
  · 审计测试必须用 `tmp_path`（禁止写生产 `data/monitor/controller_audit.log`）。
"""
import io
import os
import socket
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ══════════════════════════════════════════════════════════════════════
# 刀2 · validate_outbound_url（0 覆盖 → 14 条：任务书 8 + 裁决 6）
# ══════════════════════════════════════════════════════════════════════

def _v():
    from nucleus.ssrf_guard import validate_outbound_url
    return validate_outbound_url


_WL = ["baidu.com"]

#: 任务书 §四.1 的 8 条（洞鉴用例）
_TASKBOOK_8 = [
    ("http://127.0.0.1:1/", False),
    ("http://192.168.1.1/", False),
    ("https://169.254.169.254/latest/meta-data/", False),
    ("file:///C:/Windows/win.ini", False),
    ("\\\\host\\share\\x", False),
    ("https://zhihu.com@evil.example/", False),
    ("https://evil.example/?next=https://a.baidu.com/", False),
    ("https://www.baidu.com/s?wd=x", True),
]

#: 裁决 §二 的 6 条额外用例（第 6 条特殊：静态不校验 DNS，见下方单独测试）
_VERDICT_6 = [
    ("https://baidu.com:99999/", False, "端口非法（超出 0-65535）"),
    ("http://baidu.com:8080/", False, "拒绝非标端口: 8080"),
    ("http://baidu.com:0/", False, "拒绝非标端口: 0"),
    ("http://localhost/", False, "拒绝 localhost: localhost"),
    ("http://foo.localhost/", False, "拒绝 localhost: foo.localhost"),
]


@pytest.mark.parametrize("url,expect", _TASKBOOK_8)
def test_m49394_knife2_taskbook_8_cases(url, expect):
    """任务书 §四.1 的 8 条用例（洞鉴 §4.1）。"""
    _got, _why = _v()(url, whitelist=_WL)
    assert _got is expect, f"{url} -> {_got} ({_why})"


@pytest.mark.parametrize("url,expect,why_part", _VERDICT_6)
def test_m49394_knife2_verdict_6_cases(url, expect, why_part):
    """裁决 §二 的 5 条明确用例（第 6 条 nip.io 见下一个测试）。"""
    _got, _why = _v()(url, whitelist=_WL)
    assert _got is expect, f"{url} -> {_got} ({_why})"
    assert why_part in _why, f"{url} 拒绝原因不符：{_why}"


def test_m49394_knife2_nip_io_not_claimed_as_blocked():
    """★裁决原文：`127.0.0.1.nip.io` **静态不校验 DNS**，不冒充已拦。

    本函数只做静态校验；`nip.io` 这类「域名解析到 127.0.0.1」的绕过必须由
    B1 叠加 `is_safe_http_url`（DNS + is_global）处理。
    这里断言的是「**白名单没它时会被拒**」，而不是「它被识别为内网」。
    """
    _got, _why = _v()("http://127.0.0.1.nip.io/", whitelist=_WL)
    assert _got is False
    assert "白名单" in _why, _why
    # 若把 nip.io 放进白名单，静态层**会放行**（这正是需要 B1 叠 DNS 的原因）
    _got2, _ = _v()("http://127.0.0.1.nip.io/", whitelist=["nip.io"])
    assert _got2 is True, "静态层不校验 DNS —— 白名单含 nip.io 时必然放行（如实记录）"


def test_m49394_knife2_empty_whitelist_rejects_all():
    """空白名单 ⇒ 全拒（fail-closed，刀3 语义）。"""
    _got, _why = _v()("https://www.baidu.com/", whitelist=[])
    assert _got is False and "白名单为空" in _why


def test_m49394_knife2_blacklist_beats_whitelist():
    _got, _why = _v()("https://www.baidu.com/", whitelist=_WL,
                      blacklist=["baidu.com"])
    assert _got is False and "黑名单" in _why


def test_m49394_knife2_suffix_point_boundary():
    """点边界：`evilbaidu.com` **不得**命中 `baidu.com`（堵 re.search 子串）。"""
    assert _v()("https://evilbaidu.com/", whitelist=_WL)[0] is False
    assert _v()("https://a.b.baidu.com/", whitelist=_WL)[0] is True
    assert _v()("https://baidu.com/", whitelist=_WL)[0] is True


def test_m49394_knife2_default_ports_allowed():
    for _u in ("http://baidu.com/", "http://baidu.com:80/",
               "https://baidu.com:443/"):
        assert _v()(_u, whitelist=_WL)[0] is True, _u


@pytest.mark.parametrize("url", [
    "https://baidu.com/\x00x",          # 控制字符
    "https://" + "a" * 260 + "/",       # host 超 253
    "https://" + "a" * 70 + ".baidu.com/",   # label 超 63
    "https://a..baidu.com/",            # 空 label
])
def test_m49394_knife2_malformed_rejected(url):
    assert _v()(url, whitelist=_WL)[0] is False, url


def test_m49394_knife2_url_too_long():
    assert _v()("https://baidu.com/" + "a" * 2100, whitelist=_WL)[0] is False


def test_m49394_knife2_idna_punycode_not_spoofing():
    """Unicode 域名转 punycode 后判定 ⇒ 不能靠「看起来像白名单」通过。"""
    _got, _why = _v()("https://建设.中国/", whitelist=["中国"])
    assert _got is False, "IDNA 未归一化就可能被 Unicode 骗过白名单"


def test_m49394_knife2_ipv6_literal_rejected():
    assert _v()("http://[::1]/", whitelist=_WL)[0] is False


# ══════════════════════════════════════════════════════════════════════
# is_safe_http_url（已有 13 条 → 按裁决**只补边界**）
# ══════════════════════════════════════════════════════════════════════

def test_m49394_is_safe_ftp_rejected():
    from nucleus.ssrf_guard import is_safe_http_url
    _ok, _why = is_safe_http_url("ftp://example.com/x")
    assert _ok is False and "协议" in _why


def test_m49394_is_safe_metadata_always_blocked():
    """云元数据即使「受信任」也硬拒（_TRUSTED_HARD_BLOCK）。"""
    from nucleus.ssrf_guard import is_safe_http_url
    _ok, _why = is_safe_http_url("http://169.254.169.254/latest/meta-data/")
    assert _ok is False
    assert "保留地址" in _why or "非公网" in _why


def test_m49394_is_safe_localhost_is_trusted_by_design():
    """语义澄清：`localhost` 在 `is_safe_http_url` 里是**受信任主机**（本地 Ollama 用）。

    这与 `validate_outbound_url` **不同**（后者硬拒 localhost）——
    前者服务于「模型端点/本地服务」，后者服务于「用户可控 URL 出站」。
    两条口径**都要存在**，B1 接线时对 open_url 只能走后者。
    """
    from nucleus.ssrf_guard import is_safe_http_url
    _ok, _why = is_safe_http_url("http://localhost:11434/api/tags")
    assert _ok is True, f"is_safe_http_url 应允许 localhost（本地服务），实际：{_why}"


def test_m49394_is_safe_unresolvable_host_rejected(monkeypatch):
    """DNS 解析失败 ⇒ 拒（不留「解析不了就放过」的口子）。"""
    import nucleus.ssrf_guard as _g

    def _boom(*_a, **_k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(_g.socket, "getaddrinfo", _boom)
    _ok, _why = _g.is_safe_http_url("http://no-such-host-49394.invalid/")
    assert _ok is False and "无法解析" in _why


# ══════════════════════════════════════════════════════════════════════
# _check_permission / _check_domain_permission / _check_file_permission
# （裁决 §六：三个 0 覆盖函数，每函数 ≥3 用例）
# ══════════════════════════════════════════════════════════════════════

def _ctl(perm=None, headless=None):
    """构造一个不跑 `__init__` 的 PulseController 替身（只带权限所需状态）。"""
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(perm if perm is not None else {
        "desktop_control_enabled": True,
        "command_blacklist": ["format", "rm -rf", "shutdown"],
        "read_whitelist": [],
        "read_blacklist": [r"C:\Windows"],
        "url_whitelist": [],
        "url_blacklist": [],
    })
    _c._headless_cfg = dict(headless or {})
    _c._log = lambda *a, **k: None
    _c._get_headless_config = (
        lambda key, default=None: _c._headless_cfg.get(key, default))
    return _c


# ---- _check_permission（3773-3786）----

def test_m49394_check_permission_allows_normal():
    assert _ctl()._check_permission("open_url", "https://www.baidu.com/") is True


def test_m49394_check_permission_blocks_blacklist():
    _c = _ctl()
    for _t in ("format C:", "rm -rf /", "shutdown -h now"):
        assert _c._check_permission("shell", _t) is False, _t


def test_m49394_check_permission_master_switch_off():
    _c = _ctl(perm={"desktop_control_enabled": False,
                    "command_blacklist": []})
    assert _c._check_permission("open_url", "https://www.baidu.com/") is False


def test_m49394_check_permission_blacklist_case_insensitive():
    """黑名单匹配是 lower() 比较（`FORMAT C:` 也要拦）。"""
    assert _ctl()._check_permission("shell", "FORMAT C:") is False


# ---- _check_domain_permission（2149-2169）----

def test_m49394_check_domain_empty_whitelist_rejects():
    """空白名单 ⇒ 拒（MAINT-2 fail-closed）。"""
    assert _ctl(headless={"domain_whitelist": []}
                )._check_domain_permission("https://www.baidu.com/") is False


def test_m49394_check_domain_whitelist_hit():
    _c = _ctl(headless={"domain_whitelist": ["www.baidu.com"]})
    assert _c._check_domain_permission("https://www.baidu.com/s?wd=x") is True


def test_m49394_check_domain_blacklist_hit():
    _c = _ctl(headless={"domain_whitelist": ["www.baidu.com"],
                        "domain_blacklist": ["www.baidu.com"]})
    assert _c._check_domain_permission("https://www.baidu.com/") is False


def test_m49394_check_domain_malformed_url_no_crash():
    """无 scheme 的串 ⇒ 取不到 host（`domain=""`），**不得崩**。"""
    _c = _ctl(headless={"domain_whitelist": []})
    # 空白名单 ⇒ fail-closed 拒绝（这条路径是安全的）
    assert _c._check_domain_permission("not-a-url") is False


@pytest.mark.xfail(strict=True,
                   reason="★实测发现的第 2 个 H32 同类缺陷（本批不冒充已修）："
                          "`not-a-url` 之类无 scheme 输入使 `domain=\"\"`，"
                          "而 `_wildcard_match('*', '')` 的 `re.search('[^/\\\\]*','')` "
                          "**匹配空串** ⇒ 通配白名单会把「没有 host 的畸形 URL」"
                          "判为命中并放行。B3 批修（应在 domain 为空时直接拒）。")
def test_m49394_check_domain_empty_host_with_wildcard_bypass_xfail():
    _c = _ctl(headless={"domain_whitelist": ["*"]})
    # 期望「拒」（无 host 不该被任何白名单命中），实际「放行」⇒ xfail
    assert _c._check_domain_permission("not-a-url") is False


@pytest.mark.xfail(strict=True,
                   reason="★H32 绕过真实存在：`_check_domain_permission` 用 "
                          "`url.split('/')[2]` 取 host + `_wildcard_match` 用 "
                          "`re.search` 子串匹配 ⇒ `*baidu.com*` 会放行 "
                          "`baidu.com.evil`。B3 批清理（本批**不冒充已修**）")
def test_m49394_check_domain_h32_wildcard_bypass_xfail():
    _c = _ctl(headless={"domain_whitelist": ["*baidu.com*"]})
    # 期望「拒」（evil 域不该过），实际会「放行」⇒ xfail
    assert _c._check_domain_permission("http://baidu.com.evil/") is False


@pytest.mark.xfail(strict=True,
                   reason="★H32 同类：`split('/')[2]` 对 "
                          "`http://evil/baidu.com/x` 取到 'evil'（正确），"
                          "但对 userinfo 形态 `http://baidu.com@evil/` 取到 "
                          "'baidu.com@evil' ⇒ 通配 `*baidu.com*` 会放行。B3 修")
def test_m49394_check_domain_userinfo_bypass_xfail():
    _c = _ctl(headless={"domain_whitelist": ["*baidu.com*"]})
    assert _c._check_domain_permission("http://baidu.com@evil.example/") is False


# ---- _check_file_permission（3809-3846）----

def test_m49394_check_file_empty_whitelist_rejects(tmp_path):
    """空白名单 ⇒ 拒（v25.0 fail-closed）。"""
    _f = tmp_path / "a.txt"
    _f.write_text("x", encoding="utf-8")
    assert _ctl()._check_file_permission(str(_f)) is False


def test_m49394_check_file_whitelist_hit(tmp_path):
    _f = tmp_path / "ok.txt"
    _f.write_text("x", encoding="utf-8")
    _c = _ctl(perm={"desktop_control_enabled": True, "command_blacklist": [],
                    "read_whitelist": [str(tmp_path)],
                    "read_blacklist": []})
    assert _c._check_file_permission(str(_f)) is True


def test_m49394_check_file_blacklist_blocks(tmp_path):
    _f = tmp_path / "secret.txt"
    _f.write_text("x", encoding="utf-8")
    _c = _ctl(perm={"desktop_control_enabled": True, "command_blacklist": [],
                    "read_whitelist": [str(tmp_path)],
                    "read_blacklist": [str(tmp_path)]})
    assert _c._check_file_permission(str(_f)) is False


def test_m49394_check_file_traversal_resolved(tmp_path):
    """`..` 穿越被 `realpath` 规范化后仍按白名单判定。"""
    _c = _ctl(perm={"desktop_control_enabled": True, "command_blacklist": [],
                    "read_whitelist": [str(tmp_path)],
                    "read_blacklist": []})
    _outside = str(tmp_path.parent / "outside_49394.txt")
    io.open(_outside, "w", encoding="utf-8").write("x")
    try:
        assert _c._check_file_permission(
            str(tmp_path / ".." / "outside_49394.txt")) is False
    finally:
        os.remove(_outside)


# ══════════════════════════════════════════════════════════════════════
# 刀3 · 配置键存在且为空（fail-closed 的配置面）
# ══════════════════════════════════════════════════════════════════════

def test_m49394_knife3_config_keys_exist_and_empty():
    import config
    _p = config.CONTROLLER_PERMISSION
    assert "url_whitelist" in _p and "url_blacklist" in _p
    assert _p["url_whitelist"] == [] and _p["url_blacklist"] == []


def test_m49394_knife3_empty_config_rejects_whitelisted_url():
    """空配置下，`validate_outbound_url` 对任何 URL 都拒（空即拒）。"""
    _got, _why = _v()("https://www.baidu.com/s?wd=x")      # 不传 whitelist ⇒ 读 config
    assert _got is False and "白名单为空" in _why


def test_m49394_knife3_not_wired_into_open_url():
    """★裁决铁律：B0 内**不得**让 open_url 读 url_whitelist 接线。"""
    _s = io.open(os.path.join(_ROOT, "organs", "motor", "PulseController.py"),
                 encoding="utf-8").read()
    # `validate_outbound_url` 不得出现在 PulseController（B1 才接）
    assert "validate_outbound_url" not in _s, "B0 不得接线 validate_outbound_url"
