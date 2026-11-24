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
    assert _ok is False
    # ★493.99：493.98 刀9 把 reason **细分**了
    #   （`dns_unresolved` / `dns_timeout` / `dns_circuit_open` / `private_ip`），
    #   不再是笼统的「无法解析主机」。断言接受细分后的 DNS 类前缀。
    assert (_why.startswith("dns_unresolved")
            or _why.startswith("dns_timeout")) , _why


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
    """★493.99：493.98 刀13 **拆了 desktop 总门闩**。

    改前：`desktop_control_enabled=False` ⇒ open_url / read_file / launch_app **全拒**。
    改后：只有 `launch_app` 受 `desktop_launch_enabled`（新键）约束；
    `open_url` / `read_file` **各走自己的白名单**，不再被总开关一刀切。

    本测试改为验证**拆分后的真实语义**：
      · `desktop_control_enabled=False` 时 `open_url` **仍放行**（门闩已拆）；
      · `launch_app` 由 `desktop_launch_enabled`（默认 False）拦。
    """
    _c = _ctl(perm={"desktop_control_enabled": False,
                    "desktop_launch_enabled": False,
                    "command_blacklist": []})
    # open_url 不再受总开关约束
    assert _c._check_permission("open_url", "https://www.baidu.com/") is True
    # launch_app 受新键约束
    assert _c._check_permission("launch_app", "notepad.exe") is False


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


def test_m49394_check_domain_empty_host_bypass_fixed():
    """★493.95 刀1 已修（原 B0 xfail 转绿）：无 host 的畸形 URL 一律拒。"""
    _c = _ctl(headless={"domain_whitelist": ["*"]})
    assert _c._check_domain_permission("not-a-url") is False
    assert _c._check_domain_permission("") is False
    assert _c._check_domain_permission("///") is False


def test_m49394_check_domain_h32_wildcard_bypass_fixed():
    """★493.95 刀1 已修（原 B0 xfail 转绿）：通配不再放行 `baidu.com.evil`。

    改法：`split("/")[2]` → `urlparse().hostname`；`re.search` 子串 →
    **精确 host 或 `.suffix` 点边界**（`*baidu.com*` 归一成 `baidu.com`）。
    """
    _c = _ctl(headless={"domain_whitelist": ["*baidu.com*"]})
    assert _c._check_domain_permission("http://baidu.com.evil/") is False
    # 正常子域仍要放行（不能修过头）
    assert _c._check_domain_permission("https://www.baidu.com/") is True


def test_m49394_check_domain_userinfo_bypass_fixed():
    """★493.95 刀1 已修（原 B0 xfail 转绿）：userinfo 形态显式拒绝。"""
    _c = _ctl(headless={"domain_whitelist": ["*baidu.com*"]})
    assert _c._check_domain_permission("http://baidu.com@evil.example/") is False
    # 真实 host 是 evil.example，即便白名单写成 baidu.com 也不许过
    _c2 = _ctl(headless={"domain_whitelist": ["baidu.com"]})
    assert _c2._check_domain_permission("http://baidu.com@evil.example/") is False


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

def test_m49394_knife3_config_keys_exist():
    """★493.95 刀2 已变更：B0 的「空列表」是**接线前**的临时状态。

    B1（493.95 刀2）按任务书 §刀2 要求填了**最小起步白名单**（否则接线后
    open_url 全拒）。语义仍是「**未列即拒**」（fail-closed），只是集合非空了。
    """
    import config
    _p = config.CONTROLLER_PERMISSION
    assert "url_whitelist" in _p and "url_blacklist" in _p
    assert isinstance(_p["url_whitelist"], list)
    assert isinstance(_p["url_blacklist"], list)
    # B1 填的最小起步集（星轨批准）
    for _d in ("baidu.com", "bing.com", "dogedoge.com"):
        assert _d in _p["url_whitelist"], _d


def test_m49394_knife3_empty_config_rejects_whitelisted_url():
    """空即拒的**语义**仍成立（改用显式空白名单验证，不看 config 现值）。

    B0 时可以直接「不传 whitelist ⇒ 读 config ⇒ 空 ⇒ 拒」；
    B1 后 config 已填起步集，所以这里显式传 `whitelist=[]` 来验证同一语义。
    """
    _got, _why = _v()("https://www.baidu.com/s?wd=x", whitelist=[])
    assert _got is False and "白名单为空" in _why


def test_m49394_knife3_WIRED_in_b1():
    """★493.95 刀2 已接线（B0 的「不接线」是**临时约束**，B1 解除）。

    B0 铁律「B0 内不得让 open_url 读 url_whitelist」在 B1 到期：
    493.95 刀2 按任务书 §刀2 把 `validate_outbound_url` 接进
    `_on_open_url` 与 `_search_deep`（三层守卫 ②）。
    本测试改为**正向断言接线存在** + 回滚开关存在。
    """
    _s = io.open(os.path.join(_ROOT, "organs", "motor", "PulseController.py"),
                 encoding="utf-8").read()
    assert "validate_outbound_url" in _s, "B1 应已接线"
    assert "_m49395_outbound_allowed" in _s
    # 回滚开关必须在
    assert "M49395_OUTBOUND_GUARD_WIRED" in _s
