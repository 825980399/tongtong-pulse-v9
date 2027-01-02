# -*- coding: utf-8 -*-
"""★493.492 外审遗留二组：三处网络出口严格逐跳重定向 + export_public
暂存发布/失败回滚 + self_inspector absorb 噪声签名去累计值。

全部 tmp_path/内存/桩，不写生产 data/logs。
T1 三处网络出口；T2 export_public 双形态；T3 absorb 噪声签名。
"""
import io
import json
import os
import shutil
import urllib.error
import zipfile

import pytest
import requests

import config
import tools.export_public as ep
from nucleus import ssrf_guard as SG
from nucleus import self_inspector as SI_MOD
from nucleus.knowledge import RssCollector as RSS
from nucleus.knowledge import WikiQuerier as WQ
from nucleus.observability.noise_throttle import NoiseGate
from nucleus.reasoning import channel_client as CC


# ============================================================ T1 helpers
class _FakeResp:
    def __init__(self, code=200, content=b"", headers=None, reason="OK"):
        self.status_code = int(code)
        self.content = bytes(content or b"")
        self.headers = dict(headers or {})
        self.reason = reason
        self.closed = False

    def raise_for_status(self):
        if not (200 <= self.status_code < 300):
            raise urllib.error.HTTPError(
                "http://fake", self.status_code, "HTTP error",
                self.headers, io.BytesIO(self.content))

    def close(self):
        self.closed = True


class _FakeSession:
    def __init__(self, handler, calls):
        self._handler = handler
        self._calls = calls
        self.closed = False

    def get(self, url, **kw):
        self._calls.append(("GET", url, kw))
        return self._handler("GET", url, kw)

    def request(self, method, url, **kw):
        self._calls.append((method, url, kw))
        return self._handler(method, url, kw)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.closed = True
        return False


def _patch_session(monkeypatch, handler):
    calls, sessions, resps = [], [], []

    def _h(*a, **k):
        r = _FakeResp(*a, **k)
        resps.append(r)
        return r

    def _factory(*a, **k):
        s = _FakeSession(handler, calls)
        sessions.append(s)
        return s

    monkeypatch.setattr(requests, "Session", _factory)
    return calls, sessions, _h


def _redirect_handler(table, default_code=200):
    """按 dict{url: (code, location)} 生成 handler；记录所有响应。"""
    def _handler(method, url, kw):
        row = table.get(url)
        if row is None:
            return _FakeResp(404, b"not found")
        code, loc = row
        hdr = {"Location": loc} if loc else {}
        body = b"final-body" if code == 200 else b""
        return _FakeResp(code, body, hdr)
    return _handler


# ============================================================ T1 RSS
def test_t1_rss_collector_strict_hops(monkeypatch):
    monkeypatch.setattr(SG, "is_safe_http_url", lambda _u: (True, ""))
    url = "https://rss.example.com/feed"
    calls, sessions, _ = _patch_session(monkeypatch, _redirect_handler({url: (200, "")}))
    data = RSS._default_fetch(url, timeout=3.0)
    assert data == b"final-body"
    assert len(calls) == 1 and calls[0][0] == "GET" and calls[0][1] == url
    assert calls[0][2].get("allow_redirects") is False
    _hdr = calls[0][2].get("headers") or {}
    assert "User-Agent" in _hdr and _hdr.get("Accept") == "*/*"
    assert sessions and all(s.closed for s in sessions)
    # 响应关闭：成功路径 _FakeResp 记录在 handler 内部，不在此断言（见下）
    # 非 2xx 保持抛错语义
    calls, sessions, _ = _patch_session(
        monkeypatch, _redirect_handler({url: (404, "")}))
    with pytest.raises(Exception):
        RSS._default_fetch(url, timeout=3.0)
    assert calls and sessions and all(s.closed for s in sessions)

    # 302 到内网/元数据/file://：第二跳零请求 + 失败
    for target in ("http://127.0.0.1/secret", "http://169.254.169.254/latest",
                   "file:///etc/passwd"):
        calls, sessions, _ = _patch_session(
            monkeypatch, _redirect_handler({url: (302, target)}))
        with pytest.raises(ValueError) as _ei:
            RSS._default_fetch(url, timeout=3.0)
        assert "[SSRF]" in str(_ei.value)
        assert len(calls) == 1, (target, calls)
        assert calls[0][1] == url
        assert all(s.closed for s in sessions)

    # 重定向链 >3 跳失败，且未请求第 5 跳
    chain = [f"https://rss.example.com/r{i}" for i in range(5)]
    table = {chain[i]: (302, chain[i + 1]) for i in range(4)}
    table[chain[4]] = (200, "")
    calls, sessions, _ = _patch_session(monkeypatch, _redirect_handler(table))
    with pytest.raises(ValueError) as _ei:
        RSS._default_fetch(chain[0], timeout=3.0)
    assert "too_many_hops" in str(_ei.value)
    assert len(calls) == 4 and all(c[1] != chain[4] for c in calls)

    # https → http 降级失败（第二跳不请求）
    down = "http://rss.example.com/plain"
    calls, sessions, _ = _patch_session(
        monkeypatch, _redirect_handler({url: (302, down), down: (200, "")}))
    with pytest.raises(ValueError) as _ei:
        RSS._default_fetch(url, timeout=3.0)
    assert "downgrade" in str(_ei.value)
    assert len(calls) == 1

    # 公开合法 302 链（≤3 跳）可跟随并成功
    a, b, c = (f"https://rss.example.com/{x}" for x in ("a", "b", "c"))
    calls, sessions, _ = _patch_session(
        monkeypatch, _redirect_handler({a: (302, b), b: (302, c), c: (200, "")}))
    assert RSS._default_fetch(a, timeout=3.0) == b"final-body"
    assert [x[1] for x in calls] == [a, b, c]
    assert all(call[2].get("allow_redirects") is False for call in calls)


# ============================================================ T1 Wiki
def test_t1_wiki_querier_strict_hops(monkeypatch):
    monkeypatch.setattr(SG, "is_safe_http_url", lambda _u: (True, ""))
    url = "https://baike.baidu.com/item/test"
    warnings = []
    monkeypatch.setattr(WQ._logger, "warning",
                        lambda msg, *a, **k: warnings.append(msg))
    calls, sessions, _ = _patch_session(monkeypatch, _redirect_handler({url: (200, "")}))
    text = WQ._default_fetch(url, timeout=3.0)
    assert text == "final-body"
    assert len(calls) == 1
    _hdr = calls[0][2].get("headers") or {}
    _hdr_ci = {str(k).lower(): v for k, v in _hdr.items()}
    assert _hdr_ci.get("user-agent") == WQ._get_ua()
    assert sessions and all(s.closed for s in sessions)

    # 302 到内网/元数据/file://：第二跳零请求 + 失败 + 留痕（不重试成 3 次）
    for target in ("http://127.0.0.1/secret", "http://169.254.169.254/latest",
                   "file:///etc/passwd"):
        warnings.clear()
        calls, sessions, _ = _patch_session(
            monkeypatch, _redirect_handler({url: (302, target)}))
        with pytest.raises(ValueError) as _ei:
            WQ._default_fetch(url, timeout=3.0)
        assert "[SSRF]" in str(_ei.value)
        assert len(calls) == 1, (target, calls)
        assert warnings and "抓取被拒" in warnings[-1]

    # >3 跳失败
    chain = [f"https://baike.baidu.com/item/r{i}" for i in range(5)]
    table = {chain[i]: (302, chain[i + 1]) for i in range(4)}
    table[chain[4]] = (200, "")
    calls, sessions, _ = _patch_session(monkeypatch, _redirect_handler(table))
    with pytest.raises(ValueError) as _ei:
        WQ._default_fetch(chain[0], timeout=3.0)
    assert "too_many_hops" in str(_ei.value)
    assert len(calls) == 4 and all(c[1] != chain[4] for c in calls)

    # https → http 降级失败
    down = "http://baike.baidu.com/item/plain"
    calls, sessions, _ = _patch_session(
        monkeypatch, _redirect_handler({url: (302, down), down: (200, "")}))
    with pytest.raises(ValueError) as _ei:
        WQ._default_fetch(url, timeout=3.0)
    assert "downgrade" in str(_ei.value)
    assert len(calls) == 1

    # 公开合法 302 链 ≤3 跳成功
    a, b, c = (f"https://baike.baidu.com/item/{x}" for x in ("a", "b", "c"))
    calls, sessions, _ = _patch_session(
        monkeypatch, _redirect_handler({a: (302, b), b: (302, c), c: (200, "")}))
    assert WQ._default_fetch(a, timeout=3.0) == "final-body"
    assert [x[1] for x in calls] == [a, b, c]


# ============================================================ T1 channel_client
class _Ad:
    def build_request(self, model, messages, **kw):
        return {"model": model, "messages": messages}

    def build_headers(self, key):
        return {"Authorization": "Bearer " + key,
                "Content-Type": "application/json"}

    def parse_response(self, data):
        return (data or {}).get("choices", [{}])[0].get("message", {}).get("content")

    def extract_usage(self, data):
        return {}


class _Reg:
    def get(self, t, default=None):
        return _Ad()


def test_t1_channel_client_strict_post_no_redirect(monkeypatch):
    import nucleus.evolution.evolution_budget as EB
    import nucleus.llm.adapter_registry as AR
    import nucleus.llm.paid_api_trace as PT

    url = "https://api.example.com/v1/chat"
    _key_dummy = "sk-secret-" + "493492-do-not-leak"
    monkeypatch.setattr(SG, "is_safe_http_url", lambda _u: (True, ""))
    monkeypatch.setattr(AR, "get_adapter_registry", lambda: _Reg())
    monkeypatch.setattr(EB, "check_call_gate", lambda **k: {"allowed": True})
    monkeypatch.setattr(CC, "_report_health", lambda *a, **k: None)
    trace = []
    monkeypatch.setattr(PT, "begin",
                        lambda *a, **k: trace.append(("begin", a, k)) or "rid-493")
    monkeypatch.setattr(PT, "finish",
                        lambda *a, **k: trace.append(("finish", a, k)))

    body_ok = json.dumps({
        "choices": [{"message": {"content": "ok-493492"}}],
        "usage": {"total_tokens": 3}}).encode("utf-8")

    def _handler_ok(method, u, kw):
        return _FakeResp(200, body_ok)

    calls, sessions, _ = _patch_session(monkeypatch, _handler_ok)
    out = CC.call_channel({"name": "ch1", "model": "m1", "api_url": url},
                          "hi", api_key=_key_dummy, timeout=5)
    assert out["ok"] is True and out["text"] == "ok-493492"
    assert len(calls) == 1 and calls[0][0] == "POST" and calls[0][1] == url
    assert calls[0][2].get("allow_redirects") is False
    assert (calls[0][2].get("headers") or {}).get("Authorization") == \
        "Bearer " + _key_dummy
    assert json.loads(calls[0][2]["data"].decode("utf-8"))["model"] == "m1"
    assert sessions and all(s.closed for s in sessions)
    assert any(e[0] == "finish" and e[1][1] is True for e in trace)

    # 任何 3xx：默认拒绝、不发起第二请求、Authorization 不泄漏到其它主机
    for code, loc in ((301, "https://evil.example/steal"),
                      (302, "https://evil.example/steal"),
                      (307, "https://api.example.com/same-host"),
                      (308, "http://127.0.0.1/ssrf")):
        trace.clear()
        def _handler_redir(method, u, kw, _code=code, _loc=loc):
            return _FakeResp(_code, b"", {"Location": _loc})
        calls, sessions, _ = _patch_session(monkeypatch, _handler_redir)
        out = CC.call_channel({"name": "ch1", "model": "m1", "api_url": url},
                              "hi", api_key=_key_dummy, timeout=5)
        assert out["ok"] is False, (code, out)
        assert str(code) in str(out.get("error")), (code, out)
        assert len(calls) == 1, (code, calls)
        assert calls[0][1] == url
        assert calls[0][2].get("allow_redirects") is False
        assert _key_dummy not in json.dumps(out, ensure_ascii=False)
        assert "evil.example" not in str(out.get("error"))
        assert any(e[0] == "finish" and e[1][1] is False for e in trace)
        assert sessions and all(s.closed for s in sessions)

    # 结构化错误分支兼容（403 -> HTTPError -> 结构化字段 + 响应体）
    monkeypatch.setattr(config, "ENABLE_M491_STRUCTURED_HTTP_ERROR", True,
                        raising=False)
    monkeypatch.setattr(config, "ENABLE_M491_CHANNEL_STATE_PERSIST", False,
                        raising=False)
    trace.clear()
    calls, sessions, _ = _patch_session(
        monkeypatch,
        lambda method, u, kw: _FakeResp(403, b'{"error":"quota"}'))
    out = CC.call_channel({"name": "ch1", "model": "m1", "api_url": url},
                          "hi", api_key=_key_dummy, timeout=5)
    assert out["ok"] is False and out["status_code"] == 403
    assert out["error_type"] == "quota_exhausted"
    assert "quota" in out["body_head"]
    assert any(e[0] == "finish" and e[1][1] is False for e in trace)


# ============================================================ T1 static no bare urlopen
def test_t1_no_bare_urlopen_in_three_exits():
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    paths = {
        "rss": os.path.join(base, "nucleus", "knowledge", "RssCollector.py"),
        "wiki": os.path.join(base, "nucleus", "knowledge", "WikiQuerier.py"),
        "cc": os.path.join(base, "nucleus", "reasoning", "channel_client.py"),
    }
    for name, path in paths.items():
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        assert "urlopen(" not in src, f"{name} 仍有裸 urlopen( 调用"
    with open(paths["rss"], encoding="utf-8") as fh:
        assert "safe_get_with_hops" in fh.read()
    with open(paths["wiki"], encoding="utf-8") as fh:
        assert "safe_get_with_hops" in fh.read()
    with open(paths["cc"], encoding="utf-8") as fh:
        _cc = fh.read()
    assert "allow_redirects=False" in _cc
    assert "_m49492_strict_post" in _cc


# ============================================================ T2 export_public
def _mk_export_src(tmp_path):
    root = tmp_path / "src"
    (root / "pkg").mkdir(parents=True)
    (root / "README.md").write_text("hello public\n", encoding="utf-8")
    (root / "pkg" / "hello.py").write_text("VALUE = 1\n", encoding="utf-8")
    return root


def _owner_env(tmp_path, monkeypatch, names=("SecretOwnerT492",)):
    cfg = tmp_path / "owner_pii.json"
    cfg.write_text(json.dumps({
        "names": list(names), "path_hints": [], "birthdays": []}),
        encoding="utf-8")
    monkeypatch.setenv("PULSE_OWNER_PII_FILE", str(cfg))
    monkeypatch.delenv("PULSE_OWNER_NAMES", raising=False)
    monkeypatch.delenv("PULSE_OWNER_PATH_HINTS", raising=False)
    monkeypatch.setattr(config, "_apply_placeholder_render", lambda: None)


def _no_leftover(tmp_path):
    return [p.name for p in tmp_path.iterdir()
            if ".staging." in p.name or ".backup." in p.name]


def test_t2_export_public_zip_gates_and_rollback(tmp_path, monkeypatch, capsys):
    _owner_env(tmp_path, monkeypatch)
    root = _mk_export_src(tmp_path)
    out = tmp_path / "dist.zip"
    out.write_bytes(b"OLD-ZIP-CONTENT")
    old_bytes, old_mtime = out.read_bytes(), os.stat(out).st_mtime_ns

    # 1) 源清单 verify_clean 命中 -> rc1、out 不变、无 staging、无导出完成
    (root / "README.md").write_text(
        "leak SecretOwnerT492 here\n", encoding="utf-8")
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 1
    assert "导出完成" not in cap.out
    assert out.read_bytes() == old_bytes
    assert os.stat(out).st_mtime_ns == old_mtime
    assert _no_leftover(tmp_path) == []
    (root / "README.md").write_text("hello public\n", encoding="utf-8")

    # 2) 包体 verify_package 命中 -> rc1、out 不变、无 staging、无导出完成
    monkeypatch.setattr(
        ep, "verify_package",
        lambda *a, **k: [("arc", "手机号", 1, "fake-snippet")])
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 1
    assert "导出完成" not in cap.out
    assert "包体复扫" in cap.err
    assert out.read_bytes() == old_bytes
    assert os.stat(out).st_mtime_ns == old_mtime
    assert _no_leftover(tmp_path) == []
    monkeypatch.undo()
    _owner_env(tmp_path, monkeypatch)

    # 3) 导出中途抛错 -> staging 清理、out 完好、rc!=0、不打印导出完成
    def _bad_export(_root, staging, _files):
        with open(staging, "wb") as fh:
            fh.write(b"partial")
        raise OSError("export boom")

    with monkeypatch.context() as _mp:
        _mp.setattr(ep, "export_zip", _bad_export)
        rc = ep.main(["--root", str(root), "--out", str(out)])
        cap = capsys.readouterr()
    assert rc != 0 and "导出完成" not in cap.out
    assert out.read_bytes() == old_bytes
    assert _no_leftover(tmp_path) == []

    # 4) 发布 os.replace 失败 -> staging 清理、out 完好、rc!=0、不打印导出完成
    with monkeypatch.context() as _mp:
        _mp.setattr(ep.os, "replace",
                    lambda *a, **k: (_ for _ in ()).throw(OSError("replace boom")))
        rc = ep.main(["--root", str(root), "--out", str(out)])
        cap = capsys.readouterr()
    assert rc != 0 and "导出完成" not in cap.out
    assert "发布失败" in cap.err
    assert out.read_bytes() == old_bytes
    assert os.stat(out).st_mtime_ns == old_mtime
    assert _no_leftover(tmp_path) == []

    # 5) 属主 PII 规则缺失 -> rc=2、不导出
    _owner_env(tmp_path, monkeypatch, names=())
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 2
    assert "导出完成" not in cap.out
    assert out.read_bytes() == old_bytes
    assert _no_leftover(tmp_path) == []
    _owner_env(tmp_path, monkeypatch)

    # 6) 成功路径 zip：旧 out 被新包替换、内容正确、staging 清理、rc0
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 0
    assert "导出完成" in cap.out
    assert zipfile.is_zipfile(str(out))
    with zipfile.ZipFile(str(out), "r") as zf:
        names = set(zf.namelist())
        assert "tongtong-pulse-net/README.md" in names
        assert "tongtong-pulse-net/pkg/hello.py" in names
        assert zf.read("tongtong-pulse-net/README.md") == \
            (root / "README.md").read_bytes()
        assert b"VALUE = 1" in zf.read("tongtong-pulse-net/pkg/hello.py")
    assert out.read_bytes() != old_bytes
    assert _no_leftover(tmp_path) == []

    # 7) --no-scan 仍走 staging 后发布；跳过 verify_package，无哨兵
    def _must_not_call(*a, **k):
        raise AssertionError("--no-scan 不应调用 verify_package")

    with monkeypatch.context() as _mp:
        _mp.setattr(ep, "verify_package", _must_not_call)
        out2 = tmp_path / "noscan.zip"
        rc = ep.main(["--root", str(root), "--out", str(out2), "--no-scan"])
        cap = capsys.readouterr()
    assert rc == 0
    assert "导出完成" in cap.out
    assert "已跳过 PII 复扫" in cap.out
    assert "source=post_render_package" not in cap.out
    assert zipfile.is_zipfile(str(out2))
    assert _no_leftover(tmp_path) == []


def test_t2_export_public_dir_success_and_rollback(tmp_path, monkeypatch, capsys):
    _owner_env(tmp_path, monkeypatch)
    root = _mk_export_src(tmp_path)
    out = tmp_path / "dist_dir"
    out.mkdir()
    (out / "old_marker.txt").write_text("OLD", encoding="utf-8")
    old_marker = out / "old_marker.txt"

    # 1) 源清单 PII 命中 -> rc1、旧目录完好、无 staging、无导出完成
    (root / "README.md").write_text(
        "leak SecretOwnerT492 here\n", encoding="utf-8")
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 1
    assert "导出完成" not in cap.out
    assert old_marker.read_text(encoding="utf-8") == "OLD"
    assert not (out / "tongtong-pulse-net").exists()
    assert _no_leftover(tmp_path) == []
    (root / "README.md").write_text("hello public\n", encoding="utf-8")

    # 2) 包体命中 -> rc1、旧目录完好、无 staging
    with monkeypatch.context() as _mp:
        _mp.setattr(
            ep, "verify_package",
            lambda *a, **k: [("arc", "手机号", 1, "fake-snippet")])
        rc = ep.main(["--root", str(root), "--out", str(out)])
        cap = capsys.readouterr()
    assert rc == 1
    assert "导出完成" not in cap.out
    assert old_marker.read_text(encoding="utf-8") == "OLD"
    assert _no_leftover(tmp_path) == []

    # 3) 目录换入失败（第二跳 os.replace 抛错）-> 恢复原 out、清理 staging、不打印导出完成
    real_replace = ep.os.replace

    def _flaky_replace(src, dst):
        if ".staging." in str(src):
            raise OSError("publish denied")
        return real_replace(src, dst)

    with monkeypatch.context() as _mp:
        _mp.setattr(ep.os, "replace", _flaky_replace)
        rc = ep.main(["--root", str(root), "--out", str(out)])
        cap = capsys.readouterr()
    assert rc != 0
    assert "导出完成" not in cap.out
    assert "发布失败" in cap.err
    assert old_marker.read_text(encoding="utf-8") == "OLD"
    assert not (out / "tongtong-pulse-net").exists()
    assert _no_leftover(tmp_path) == []

    # 4) 成功路径目录：旧 out 整体替换为新包、备份/暂存清理、内容正确
    rc = ep.main(["--root", str(root), "--out", str(out)])
    cap = capsys.readouterr()
    assert rc == 0 and "导出完成" in cap.out
    assert not old_marker.exists()
    pkg = out / "tongtong-pulse-net"
    assert (pkg / "README.md").read_bytes() == (root / "README.md").read_bytes()
    assert b"VALUE = 1" in (pkg / "pkg" / "hello.py").read_bytes()
    assert _no_leftover(tmp_path) == []


# ============================================================ T3 absorb noise key
class _RecGate(NoiseGate):
    def __init__(self, window_s=300.0):
        super().__init__(window_s=window_s)
        self.keys = []

    def hit(self, key, window_s=None):
        self.keys.append(key)
        return super().hit(key, window_s)

    def mark_transition(self, key):
        return super().mark_transition(key)


def _has_int_count(obj):
    if isinstance(obj, bool):
        return False
    if isinstance(obj, int):
        return True
    if isinstance(obj, (tuple, list, set, frozenset)):
        return any(_has_int_count(x) for x in obj)
    if isinstance(obj, dict):
        return any(_has_int_count(k) or _has_int_count(v)
                   for k, v in obj.items())
    return False


def _mk_si():
    si = SI_MOD.SelfInspector.__new__(SI_MOD.SelfInspector)
    si._m331_absorb_stats = None
    si._lesson_fix_strategies = {}
    si._m49471_noise_gate_obj = _RecGate(300.0)
    return si


def test_t3_absorb_noise_signature_stable_and_distinct(monkeypatch):
    monkeypatch.setattr(config, "M49471_NOISE_THROTTLE", True)
    msgs = []
    monkeypatch.setattr(SI_MOD._module_logger, "info",
                        lambda fmt, *a, **k: msgs.append(fmt % a if a else fmt))
    si = _mk_si()
    gate = si._m49471_noise_gate_obj
    rule_a = [{"type": "code_issue_lesson", "issue_type": "issue_a",
               "fix_strategy": "fix one"}]
    rule_b = [{"type": "code_issue_lesson", "issue_type": "issue_b",
               "fix_strategy": "fix two"}]

    msgs.clear()
    assert si.absorb_growth_rules(rule_a) == 1
    assert len(msgs) == 1
    assert "delivered=1 categorized=1 tier_checked=1 applied=1" in msgs[0]
    # 同一事件形状连续第二拍（计数增长）：key 相同、被抑制、不新增日志
    assert si.absorb_growth_rules(rule_a) == 0
    assert len(msgs) == 1
    assert len(gate.keys) == 2 and gate.keys[0] == gate.keys[1]
    assert not _has_int_count(gate.keys[0])
    st = gate.stats()
    assert st["total"] == 2 and st["suppressed"] == 1

    # 不同事件形状：key 不同、不被误合并、正常输出新日志
    assert si.absorb_growth_rules(rule_b) == 1
    assert len(msgs) == 2
    assert gate.keys[2] != gate.keys[0]
    assert not _has_int_count(gate.keys[2])
    assert "delivered=3 categorized=3 tier_checked=3 applied=2" in msgs[-1]
    st2 = gate.stats()
    assert st2["total"] == 3 and st2["suppressed"] == 1

    # 空分支重复：同一稳定 key 被抑制；与主分支 key 不同
    assert si.absorb_growth_rules([]) == 0
    assert len(msgs) == 3
    assert "delivered=0 categorized=0 tier_checked=0 applied=0" in msgs[-1]
    assert si.absorb_growth_rules([]) == 0
    assert len(msgs) == 3
    assert gate.keys[3] == gate.keys[4]
    assert gate.keys[3] != gate.keys[0]
    assert not _has_int_count(gate.keys[3])
    st3 = gate.stats()
    assert st3["total"] == 5 and st3["suppressed"] == 2
    assert "累计=" in msgs[0] or "累计=" in msgs[-1]


def test_t3_absorb_noise_switch_off_zero_gate(monkeypatch):
    monkeypatch.setattr(config, "M49471_NOISE_THROTTLE", False)
    msgs = []
    monkeypatch.setattr(SI_MOD._module_logger, "info",
                        lambda fmt, *a, **k: msgs.append(fmt % a if a else fmt))

    class _NoHitGate(NoiseGate):
        def hit(self, key, window_s=None):
            raise AssertionError("开关关时不得触发 NoiseGate.hit")

    si = _mk_si()
    si._m49471_noise_gate_obj = _NoHitGate(300.0)
    rule = [{"type": "code_issue_lesson", "issue_type": "issue_a",
             "fix_strategy": "fix one"}]
    si.absorb_growth_rules(rule)
    si.absorb_growth_rules(rule)
    si.absorb_growth_rules([])
    si.absorb_growth_rules([])
    main_lines = [m for m in msgs if "tier_filters_active=" in m]
    empty_lines = [m for m in msgs if "delivered=0 categorized=0" in m]
    assert len(msgs) == 4
    assert len(main_lines) == 2 and len(empty_lines) == 2
    assert all("累计=" not in m and "抑制=" not in m for m in msgs)
    assert "delivered=2 categorized=2 tier_checked=2 applied=1" in main_lines[-1]
