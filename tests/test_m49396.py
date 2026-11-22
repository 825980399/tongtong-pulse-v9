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
        ("https://a" + chr(64) + "evil.com/", "userinfo"),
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


# ══════════════════════════════════════════════════════════════════════
# 刀3：_open_browser_url 入口守卫（返回 bool + enforce_whitelist=False）
# ══════════════════════════════════════════════════════════════════════

def _browser_ctl(tmp_path, monkeypatch):
    """构造 controller + mock Popen（**不真开浏览器**）。"""
    import subprocess
    import threading
    import config

    _calls = []

    class _Proc:
        pid = 77777

    def _fake(args, **kw):
        _calls.append({"args": args, "kw": kw})
        return _Proc()

    monkeypatch.setattr(subprocess, "Popen", _fake)
    from organs.motor.PulseController import PulseController
    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION)
    _c._permission_config["audit_log_path"] = str(tmp_path / "audit.log")
    _c._permission_config["preferred_browser_path"] = os.sys.executable
    _c._audit_log = []
    _c._audit_lock = threading.RLock()
    _c._current_load_level = lambda: "L1"
    _c._browser_windows = []
    _c._log = lambda *a, **k: None
    _c._get_config = lambda k, d=None: {
        "use_subprocess_browser": True, "max_browser_windows": 3}.get(k, d)
    return _c, _calls


def test_m49396_knife3_dangerous_urls_rejected_no_popen(tmp_path, monkeypatch):
    """★核心：file:// / 本地 exe / 内网 IP / 元数据 ⇒ False 且**0 次 Popen**。"""
    _c, _calls = _browser_ctl(tmp_path, monkeypatch)
    for _u in ("file:///C:/Windows/win.ini",
               r"C:\Windows\System32\calc.exe",
               "http://127.0.0.1:1/",
               "https://169.254.169.254/latest/meta-data/"):
        _calls.clear()
        _r = _c._open_browser_url(_u)
        assert _r is False, f"{_u} 应返回 False，实际 {_r}"
        assert not _calls, f"{_u} 不应调 Popen"


def test_m49396_knife3_arbitrary_domain_allowed(tmp_path, monkeypatch):
    """搜索页/文章是任意域 ⇒ enforce=False 放行（不被 5 域白名单拒）。"""
    _c, _calls = _browser_ctl(tmp_path, monkeypatch)
    for _u in ("https://www.baidu.com/",
               "https://www.sogou.com/web?query=x",
               "https://example.org/article/123"):
        _calls.clear()
        _r = _c._open_browser_url(_u)
        assert _r is True, f"{_u} 应放行，实际 {_r}"
        assert len(_calls) == 1, f"{_u} 应调 1 次 Popen"


def test_m49396_knife3_popen_fail_returns_false(tmp_path, monkeypatch):
    """Popen 失败 ⇒ 返回 False（不假报 success），且不降级。"""
    import subprocess
    _c, _ = _browser_ctl(tmp_path, monkeypatch)

    def _boom(*a, **k):
        raise OSError("fake failure")

    monkeypatch.setattr(subprocess, "Popen", _boom)
    assert _c._open_browser_url("https://www.baidu.com/") is False


def test_m49396_knife3_returns_bool_and_audits(tmp_path, monkeypatch):
    """返回值是 bool；拒绝走 `open_browser_guard` 审计。"""
    _c, _ = _browser_ctl(tmp_path, monkeypatch)
    _r = _c._open_browser_url("http://127.0.0.1:1/")
    assert isinstance(_r, bool) and _r is False
    _p = str(tmp_path / "audit.log")
    _txt = io.open(_p, encoding="utf-8").read()
    assert "denied" in _txt
    assert "open_browser_guard" in _txt


def test_m49396_knife3_source_checks():
    """源码：入口用 enforce_whitelist=False、三个分支都 return bool。"""
    _s = _read("organs/motor/PulseController.py")
    _i = _s.find("def _open_browser_url(self")
    assert _i > 0
    _k = _s.find("\n    def ", _i + 10)
    _body = _s[_i:_k if _k > 0 else len(_s)]
    assert "enforce_whitelist=False" in _body
    assert "return False" in _body
    assert "return True" in _body
    assert "open_browser_guard" in _body


def test_m49396_knife3_caller_checks_result():
    """`_on_open_url` 必须检查返回值（改前是 None ⇒ 假报 success）。"""
    _s = _read("organs/motor/PulseController.py")
    assert "_m49396_browser_ok" in _s
    assert "open_browser_failed" in _s


# ══════════════════════════════════════════════════════════════════════
# 刀7：审计脱敏补全（用户名）+ 轮转确认
# ══════════════════════════════════════════════════════════════════════

def test_m49396_knife7_redact_user_paths():
    """路径里的用户名替换为 `<user>`（4 种常见形态）。"""
    from organs.motor.PulseController import PulseController
    _cases = [
        (r"C:\Users\Administrator\x.txt", "<user>"),
        ("C:/Users/admin/y.txt", "<user>"),
        ("/home/zhangsan/z", "<user>"),
        ("/Users/bob/w", "<user>"),
    ]
    for _src, _must in _cases:
        _out = PulseController._m49396_redact_user(_src)
        assert _must in _out, f"{_src} -> {_out}"
        assert "Administrator" not in _out
        assert "zhangsan" not in _out
        assert "bob" not in _out


def test_m49396_knife7_non_user_paths_untouched():
    """非用户目录的路径**不许**被改（避免失真）。"""
    from organs.motor.PulseController import PulseController
    for _src in ("/data/monitor/a.log", "D:/repo/nucleus/x.py",
                 "https://a.com/path?token=X", "relative/file.txt"):
        assert PulseController._m49396_redact_user(_src) == _src, _src


def test_m49396_knife7_write_audit_redacts_both_fields(tmp_path):
    """`_write_audit` 里 target 与 detail **都要**过用户名脱敏。"""
    import json
    import threading
    import config
    from organs.motor.PulseController import PulseController

    _p = str(tmp_path / "audit.log")
    _c = PulseController.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION)
    _c._permission_config["audit_log_path"] = _p
    _c._audit_log = []
    _c._audit_lock = threading.RLock()
    _c._current_load_level = lambda: "L1"
    _c._log = lambda *a, **k: None

    _c._write_audit("read_file", r"C:\Users\SecretUser\a.txt", "success",
                    detail=r"opened C:\Users\SecretUser\b.txt")
    _row = json.loads(io.open(_p, encoding="utf-8").read().strip().splitlines()[-1])
    assert "SecretUser" not in _row["target"], _row["target"]
    assert "SecretUser" not in _row["detail"], _row["detail"]
    assert "<user>" in _row["target"]
    assert "<user>" in _row["detail"]


def test_m49396_knife7_rotation_still_configured():
    """4MB 轮转仍在（B0 刀1 已做，本刀只确认没被破坏）。"""
    from organs.motor.PulseController import PulseController
    assert PulseController.M49394_AUDIT_MAX_BYTES == 4 * 1024 * 1024
    _s = _read("organs/motor/PulseController.py")
    assert "def _m49394_rotate_if_needed" in _s
    assert ".1" in _s


def test_m49396_knife7_sensitive_query_still_redacted(tmp_path):
    """B0 的 query 脱敏不回退（10 个敏感键）。"""
    from organs.motor.PulseController import PulseController
    _u = "https://a.com/p?token=LEAK&wd=keep&signature=ZZZ"
    _out = PulseController._m49394_redact_url(_u)
    assert "LEAK" not in _out and "ZZZ" not in _out
    assert "<redacted>" in _out
    assert "keep" in _out


# ══════════════════════════════════════════════════════════════════════
# 刀4：来源标记（source_url / untrusted）
# ══════════════════════════════════════════════════════════════════════

def _node():
    from nucleus.mnemosyne.PulseNode import PulseNode
    return PulseNode


def test_m49396_knife4_node_default_untrusted_false():
    assert _node()("x").untrusted is False


def test_m49396_knife4_node_explicit_untrusted():
    _n = _node()("x", source_url="https://a.com/p", untrusted=True)
    assert _n.untrusted is True
    assert _n.source_url == "https://a.com/p"


def test_m49396_knife4_node_roundtrip():
    """`to_dict` / `from_dict` 往返保留 `untrusted` 与 `source_url`。"""
    _n = _node()("x", source_url="https://a.com/p", untrusted=True)
    _d = _n.to_dict()
    assert _d["untrusted"] is True
    _n2 = _node().from_dict(_d)
    assert _n2.untrusted is True
    assert _n2.source_url == "https://a.com/p"


def test_m49396_knife4_old_snapshot_compat():
    """旧快照（无 `untrusted` 键）⇒ 自动 False，不报错。"""
    _n = _node()("x", source_url="https://a.com/p", untrusted=True)
    _d = dict(_n.to_dict())
    _d.pop("untrusted")
    _n2 = _node().from_dict(_d)
    assert _n2.untrusted is False


def test_m49396_knife4_emit_digest_optional_params():
    """`_emit_digest` 必须支持 source_url / untrusted 且默认空/False。"""
    import inspect
    from organs.motor.PulseController import PulseController
    _p = inspect.signature(PulseController._emit_digest).parameters
    assert "source_url" in _p and _p["source_url"].default == ""
    assert "untrusted" in _p and _p["untrusted"].default is False


def test_m49396_knife4_payload_only_when_present():
    """空/False 时**不写** payload 键（保持旧 payload 逐字一致）。"""
    _s = _read("organs/motor/PulseController.py")
    assert 'if source_url:' in _s
    assert '_payload["untrusted"] = True' in _s
    # 不得无条件写（否则旧调用点 payload 变了）
    assert '_payload["untrusted"] = bool(untrusted)' not in _s


def test_m49396_knife4_stomach_reads_both_fields():
    """PulseStomach 读两字段并透传给 `_do_digest`。"""
    _s = _read("organs/body/PulseStomach.py")
    assert 'payload.get("source_url"' in _s
    assert 'payload.get("untrusted"' in _s
    assert "source_url=node_source_url" in _s
    assert "untrusted=node_untrusted" in _s


def test_m49396_knife4_do_digest_signature():
    import inspect
    from organs.body.PulseStomach import PulseStomach
    _p = inspect.signature(PulseStomach._do_digest).parameters
    assert "source_url" in _p and _p["source_url"].default == ""
    assert "untrusted" in _p and _p["untrusted"].default is False


def test_m49396_knife4_web_path_marks_untrusted():
    """web 抓取路径传 `untrusted=True` + `source_url`。"""
    _s = _read("organs/motor/PulseController.py")
    assert "source_url=url, untrusted=True" in _s


def test_m49396_knife4_no_pollution_judgement():
    """红线：只**标记**不**判定**（不得写 `quality_flag="polluted"`）。"""
    _s = _read("organs/body/PulseStomach.py")
    assert 'untrusted' in _s
    # 不得因为 untrusted 就置 polluted
    _i = _s.find("node_untrusted")
    _seg = _s[_i:_i + 2000] if _i > 0 else ""
    assert 'polluted' not in _seg, "untrusted 不得触发污染判定"


# ══════════════════════════════════════════════════════════════════════
# 刀5：禁自动重定向（逐跳校验）
# ══════════════════════════════════════════════════════════════════════

class _Resp:
    def __init__(self, code, loc=""):
        self.status_code = code
        self.headers = {"Location": loc} if loc else {}


class _Sess:
    def __init__(self, table):
        self.table = table
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw.get("allow_redirects")))
        return self.table.get(url, _Resp(404))


def _safe_get(table, url, max_hops=3):
    """调 safe_get_with_hops，**DNS 层 mock 掉**（本测试只验逐跳逻辑）。"""
    import nucleus.ssrf_guard as _g
    _orig = _g.is_safe_http_url
    _g.is_safe_http_url = lambda _u: (True, "")
    try:
        _s = _Sess(table)
        _r, _fin, _why = _g.safe_get_with_hops(_s, url, max_hops=max_hops,
                                               timeout=1)
        return _r, _fin, _why, _s
    finally:
        _g.is_safe_http_url = _orig


def test_m49396_knife5_always_no_auto_redirect():
    """★核心：必须传 `allow_redirects=False`。"""
    _r, _f, _w, _s = _safe_get({"https://a.com/ok": _Resp(200)},
                               "https://a.com/ok")
    assert _r is not None
    assert all(_kw is False for _, _kw in _s.calls), _s.calls


def test_m49396_knife5_302_to_loopback_rejected():
    """302 到 127.0.0.1 ⇒ 拒（不管是「降级」还是「IP」拦的，**必须拒**）。"""
    _r, _f, _w, _s = _safe_get(
        {"https://a.com/r": _Resp(302, "http://127.0.0.1:8080/admin")},
        "https://a.com/r")
    assert _r is None, "302 到回环必须拒"
    assert _w, "必须给拒绝原因"


def test_m49396_knife5_302_to_metadata_rejected():
    _r, _f, _w, _s = _safe_get(
        {"https://a.com/r": _Resp(302, "http://169.254.169.254/x")},
        "https://a.com/r")
    assert _r is None


def test_m49396_knife5_relative_location_same_host_ok():
    _r, _f, _w, _s = _safe_get(
        {"https://a.com/r": _Resp(302, "/next"),
         "https://a.com/next": _Resp(200)}, "https://a.com/r")
    assert _r is not None
    assert _f == "https://a.com/next"


def test_m49396_knife5_https_to_http_downgrade_rejected():
    _r, _f, _w, _s = _safe_get(
        {"https://a.com/r": _Resp(302, "http://a.com/plain")}, "https://a.com/r")
    assert _r is None and "downgrade" in _w, _w


def test_m49396_knife5_http_to_https_allowed():
    _r, _f, _w, _s = _safe_get(
        {"http://a.com/x": _Resp(301, "https://a.com/x"),
         "https://a.com/x": _Resp(200)}, "http://a.com/x")
    assert _r is not None and _f == "https://a.com/x"


def test_m49396_knife5_redirect_loop_rejected():
    _u = "https://a.com/r"
    _r, _f, _w, _s = _safe_get(
        {_u: _Resp(302, "https://a.com/b"),
         "https://a.com/b": _Resp(302, _u)}, _u)
    assert _r is None and "loop" in _w, _w


def test_m49396_knife5_too_many_hops_rejected():
    _u = "https://a.com/r"
    _tab = {_u: _Resp(302, "https://a.com/2"),
            "https://a.com/2": _Resp(302, "https://a.com/3"),
            "https://a.com/3": _Resp(302, "https://a.com/4"),
            "https://a.com/4": _Resp(302, "https://a.com/5"),
            "https://a.com/5": _Resp(200)}
    _r, _f, _w, _s = _safe_get(_tab, _u, max_hops=3)
    assert _r is None and "too_many_hops" in _w, _w


def test_m49396_knife5_file_scheme_rejected_at_first_hop():
    _r, _f, _w, _s = _safe_get({}, "file:///C:/Windows/win.ini")
    assert _r is None and "validate_reject" in _w, _w


def test_m49396_knife5_switch_config_exists():
    """`M49395_FETCH_REDIRECT_STRICT` 默认 True（回滚开关）。"""
    import config
    assert config.M49395_FETCH_REDIRECT_STRICT is True
    from nucleus.ssrf_guard import m49395_fetch_redirect_strict
    assert m49395_fetch_redirect_strict() is True


# ══════════════════════════════════════════════════════════════════════
# 刀6：子进程 stdout/stderr 有界采集
# ══════════════════════════════════════════════════════════════════════

def _drain():
    from nucleus import subprocess_drain
    return subprocess_drain


def test_m49396_knife6_drains_to_file(tmp_path):
    """管道内容落盘 + stats 计数。"""
    import os
    _d = _drain()
    _d.reset_for_tests()
    _p = str(tmp_path / "out.log")
    _r, _w = os.pipe()
    _rf = os.fdopen(_r, "r", encoding="utf-8", errors="replace")
    _t = _d.start_drain(_rf, "probe.stdout", _p, max_bytes=4096,
                        first_line_consumed=True)
    assert _t is not None
    os.write(_w, b"lineA\nlineB\n")
    os.close(_w)
    _t.join(timeout=5)
    _txt = io.open(_p, encoding="utf-8").read()
    assert "lineA" in _txt and "lineB" in _txt
    _st = _d.get_drain_stats()["pipes"]["probe.stdout"]
    assert _st["lines"] >= 2 and _st["bytes"] > 0


def test_m49396_knife6_rotation_bounded(tmp_path):
    """超 `max_bytes` ⇒ 轮转到 `.1`（不无限膨胀）。"""
    import os
    _d = _drain()
    _d.reset_for_tests()
    _p = str(tmp_path / "rot.log")
    _r, _w = os.pipe()
    _rf = os.fdopen(_r, "r", encoding="utf-8", errors="replace")
    _t = _d.start_drain(_rf, "probe.rot", _p, max_bytes=200,
                        first_line_consumed=True)
    # 注意：`_write_bounded` 是**写前**检查轮转 ⇒ 要写到**超过** max_bytes
    # 之后的**下一次写**才轮转。三行 90B 足够跨过 200B。
    os.write(_w, (("x" * 90 + "\n") * 3).encode())
    os.close(_w)
    _t.join(timeout=5)
    assert os.path.isfile(_p + ".1"), (
        f"未轮转；size={os.path.getsize(_p) if os.path.isfile(_p) else 0}")


def test_m49396_knife6_switch_off_returns_none(tmp_path, monkeypatch):
    """开关关 ⇒ 返回 None（调用方保持原状）。"""
    import config
    monkeypatch.setattr(config, "ENABLE_M49396_SUBPROCESS_DRAIN", False,
                        raising=False)
    _d = _drain()
    _d.reset_for_tests()
    assert _d.start_drain(object(), "x", str(tmp_path / "a.log")) is None
    assert _d.drain_enabled() is False


def test_m49396_knife6_none_pipe_returns_none():
    _d = _drain()
    assert _d.start_drain(None, "x", "a.log") is None


def test_m49396_knife6_stats_shape():
    _d = _drain()
    _st = _d.get_drain_stats()
    for _k in ("enabled", "chunk_max_bytes", "default_max_bytes", "pipes",
               "live", "note"):
        assert _k in _st
    assert "握手第一行" in _st["note"]


def test_m49396_knife6_wired_in_bridge_encoder():
    _s = _read("nucleus/semantic/bridge_encoder.py")
    assert "subprocess_drain" in _s
    assert "encoder.stdout" in _s
    assert "first_line_consumed=True" in _s


def test_m49396_knife6_sensory_stdout_dumped():
    _s = _read("nucleus/senses/sensory_bridge.py")
    assert "[stdout]" in _s


def test_m49396_knife6_config_default_on():
    import config
    assert config.ENABLE_M49396_SUBPROCESS_DRAIN is True
