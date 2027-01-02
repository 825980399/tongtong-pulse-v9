# -*- coding: utf-8 -*-
"""★493.491 外审遗留一组：Origin 精确匹配 + Content-Length 校验 +
持久化异常清理 + 抓取失败原因分类。

全部 tmp_path/内存/桩，不写生产 data/logs。
T1 Origin/Host；T2 Content-Length；T3 persist_retry；T4 抓取原因分类。
"""
import builtins
import importlib
import io
import json
import os
import types

import pytest

import config
from functions import web_chat as WC
from nucleus import ssrf_guard as SG
from nucleus.data import persist_retry as PR
from organs.motor.PulseController import PulseController


# ============================================================ helpers
class _TrackReader(io.BytesIO):
    def __init__(self, data=b""):
        super().__init__(data)
        self.calls = []

    def read(self, n=-1):
        self.calls.append(n)
        return super().read(n)


def _handler(headers, body=b"", path="/"):
    h = WC.WebChatHandler.__new__(WC.WebChatHandler)
    h.headers = dict(headers)
    h.rfile = _TrackReader(body)
    h.wfile = io.BytesIO()
    h._status = []
    h._resp_headers = []
    h.path = path
    h.client_address = ("127.0.0.1", 50000)
    h.send_response = lambda code, *a, **k: h._status.append(code)
    h.send_header = lambda k, v: h._resp_headers.append((k, v))
    h.end_headers = lambda: None
    return h


def _multipart(filename, content, boundary="----M49491BOUNDARY"):
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")


class _FakeInfo:
    def __init__(self):
        self.published = []

    def publish(self, pulse):
        self.published.append(pulse)
        return True

    def get_current(self, *a, **k):
        return None


class _FakeCore:
    def __init__(self):
        self.emitted = []

    def emit(self, **kw):
        self.emitted.append(kw)
        return {"event_type": kw.get("event_type"),
                "payload": dict(kw.get("payload") or {})}


def _fake_srv():
    return types.SimpleNamespace(
        info_field=_FakeInfo(), pulse_core=_FakeCore(),
        _m286_last_presence_ts=0.0, _m286_last_presence_user="")


# ============================================================ T1 Origin/Host
def _ok_origin(headers):
    return _handler(headers)._check_origin()


def test_t1_origin_host_exact_match(tmp_path, monkeypatch):
    # 默认白名单：合法 origin/host（带端口、大小写归一路径）
    for _h in (
        {"Host": "127.0.0.1:5052", "Origin": "http://127.0.0.1:5052"},
        {"Host": "localhost:5052", "Origin": "https://localhost:5052"},
        {"Host": "LOCALHOST:5052", "Origin": "https://LOCALHOST:5052"},
        {"Host": "127.0.0.1", "Origin": "http://localhost/"},
        {"Host": "localhost:80"},
        {"Origin": "https://127.0.0.1:5052"},
        {},
    ):
        assert _ok_origin(_h) is True, _h

    # 前缀绕过 / userinfo / 错协议 / null / 畸形 Origin 全部拒绝
    for _origin in (
        "http://127.0.0.1.evil.com",
        "http://localhost.evil.com",
        "http://localhost@example.com",
        "http://evil.com",
        "file:///etc/passwd",
        "null",
        "://localhost",
        "http://",
        "http://localhost:notaport",
        "http://localhost:99999",
        "http://localhost/path",
        "http://localhost?x=1",
        "http://localhost/#frag",
        "http://u:p@localhost",
    ):
        assert _ok_origin({"Host": "127.0.0.1:5052", "Origin": _origin}) is False, _origin

    # Host 精确匹配 / 畸形拒绝
    for _host in (
        "127.0.0.1.evil.com",
        "localhost.evil.com",
        "localhost/evil",
        "localhost?x=1",
        "localhost#x",
        "user@localhost",
        "localhost:bad",
        "localhost:80:90",
        "http://localhost",
        "",
        "   ",
    ):
        assert _ok_origin({"Host": _host}) is False, _host
    assert _ok_origin({"Origin": "http://127.0.0.1:5052",
                       "Host": "127.0.0.1.evil.com"}) is False

    # 自定义 allowed_hosts（含空白/大小写归一、请求带端口通过；空配置拒绝）
    monkeypatch.setattr(config, "WEB_CHAT_ALLOWED_HOSTS",
                        (" Example.COM ", "myhost.local"), raising=False)
    assert _ok_origin({"Host": "EXAMPLE.com:8443",
                       "Origin": "https://example.com:8443"}) is True
    assert _ok_origin({"Host": "example.com.evil.com",
                       "Origin": "https://example.com"}) is False
    assert _ok_origin({"Host": "example.com",
                       "Origin": "http://example.com.evil.com"}) is False
    for _empty in ((), [], "", "   ", None):
        monkeypatch.setattr(config, "WEB_CHAT_ALLOWED_HOSTS", _empty,
                            raising=False)
        assert _ok_origin({}) is False, _empty
        assert _ok_origin({"Host": "127.0.0.1:5052"}) is False, _empty
        assert _ok_origin({"Origin": "http://127.0.0.1:5052"}) is False, _empty

    # IPv6 精确匹配（不再 split(':')[0]）
    monkeypatch.setattr(config, "WEB_CHAT_ALLOWED_HOSTS", ("::1",),
                        raising=False)
    assert _ok_origin({"Host": "[::1]:5052",
                       "Origin": "http://[::1]:5052"}) is True
    assert _ok_origin({"Host": "[2001:db8::1]:5052"}) is False

    # 正常同源 POST 行为不变；跨站 POST 仍 403 且不进入 handler
    monkeypatch.setattr(config, "WEB_CHAT_ALLOWED_HOSTS",
                        ("127.0.0.1", "localhost"), raising=False)
    calls = []
    h = _handler({"Host": "127.0.0.1:5052",
                  "Origin": "http://127.0.0.1:5052"}, path="/send")
    h._handle_send = lambda: calls.append("send")
    h.do_POST()
    assert calls == ["send"]
    h2 = _handler({"Host": "127.0.0.1:5052",
                   "Origin": "http://127.0.0.1.evil.com"}, path="/send")
    h2._handle_send = lambda: calls.append("bad")
    h2.do_POST()
    assert h2._status == [403] and calls == ["send"]


# ============================================================ T2 Content-Length
def test_t2_content_length_parse_and_upload_send(tmp_path, monkeypatch):
    # 纯解析口径
    assert WC._parse_content_length(None) == 0
    assert WC._parse_content_length("") == 0
    assert WC._parse_content_length("   ") == 0
    assert WC._parse_content_length("0") == 0
    assert WC._parse_content_length(" 42 ") == 42
    assert WC._parse_content_length("007") == 7
    for _bad in ("-1", "-0", "abc", "1.5", "+5", "1e2", "0x10",
                 "１２", "²", "1 2", "nan", "Infinity"):
        assert WC._parse_content_length(_bad) is None, _bad

    # 合法 upload 仍 200 且内容正确、目录按需创建
    up = tmp_path / "uploads_new"
    monkeypatch.setattr(WC, "_UPLOAD_DIR", str(up))
    boundary = "----M49491BOUNDARY"
    body = _multipart("doc.txt", b"hello-493491", boundary)
    h = _handler({
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }, body=body)
    h._handle_upload()
    assert h._status == [200]
    j = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert j["status"] == "ok"
    assert open(j["file_path"], "rb").read() == b"hello-493491"
    assert h.rfile.calls == [len(body)]

    # 合法 send 仍 200 且消息内容正确
    monkeypatch.setattr(WC, "_m420_print_input", lambda *a, **k: None)
    monkeypatch.setattr(WC, "push_user_message", lambda *a, **k: None)
    suh = importlib.import_module("nucleus.session_user_history")
    monkeypatch.setattr(suh, "record_user_message", lambda *a, **k: False)
    payload = {"message": "hello-send-493491"}
    sbody = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hs = _handler({"Content-Length": str(len(sbody))}, body=sbody, path="/send")
    hs.server = _fake_srv()
    hs._handle_send()
    assert hs._status == [200]
    js = json.loads(hs.wfile.getvalue().decode("utf-8"))
    assert js["status"] == "sent"
    assert hs.rfile.calls == [len(sbody)]
    emitted = [e for e in hs.server.pulse_core.emitted
               if (e.get("payload") or {}).get("content") == "hello-send-493491"]
    assert emitted, hs.server.pulse_core.emitted

    # 非法 Content-Length：upload/send 均 400 JSON 且完全不调用 rfile.read
    for _bad_cl in ("-1", "abc", "1.5", "+5"):
        hb = _handler({
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": _bad_cl,
        }, body=body)
        hb._handle_upload()
        assert hb._status == [400], (_bad_cl, hb._status)
        assert "error" in json.loads(hb.wfile.getvalue().decode("utf-8"))
        assert hb.rfile.calls == [], (_bad_cl, hb.rfile.calls)

        hsend = _handler({"Content-Length": _bad_cl}, body=sbody, path="/send")
        hsend.server = _fake_srv()
        hsend._handle_send()
        assert hsend._status == [400], (_bad_cl, hsend._status)
        assert "error" in json.loads(hsend.wfile.getvalue().decode("utf-8"))
        assert hsend.rfile.calls == [], (_bad_cl, hsend.rfile.calls)

    # 非法 upload 不创建 _UPLOAD_DIR（CL 非法 / 类型非法 / 缺 boundary）
    up2 = tmp_path / "must_not_exist" / "uploads"
    monkeypatch.setattr(WC, "_UPLOAD_DIR", str(up2))
    hbad = _handler({
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": "-1",
    }, body=body)
    hbad._handle_upload()
    assert hbad._status == [400] and not up2.exists()
    hct = _handler({
        "Content-Type": "application/json",
        "Content-Length": "2",
    }, body=b"{}")
    hct._handle_upload()
    assert hct._status == [400] and not up2.exists()
    hbd = _handler({
        "Content-Type": "multipart/form-data",
        "Content-Length": str(len(body)),
    }, body=body)
    hbd._handle_upload()
    assert hbd._status == [400] and not up2.exists()

    # 超过上限：upload/send 均 413 且不读取 body
    monkeypatch.setattr(config, "WEB_CHAT_MAX_UPLOAD_BYTES", 16, raising=False)
    huge = b"X" * 100
    h413 = _handler({
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(huge)),
    }, body=huge)
    h413._handle_upload()
    assert h413._status == [413]
    assert "文件过大" in json.loads(h413.wfile.getvalue().decode("utf-8"))["error"]
    assert h413.rfile.calls == []
    assert not up2.exists()

    s413 = _handler({"Content-Length": str(len(sbody))}, body=sbody, path="/send")
    s413.server = _fake_srv()
    s413._handle_send()
    assert s413._status == [413]
    assert "文件过大" in json.loads(s413.wfile.getvalue().decode("utf-8"))["error"]
    assert s413.rfile.calls == []

    # 恰好等于上限不拦（> 才 413），且合法上限下 upload 仍成功
    up3 = tmp_path / "uploads_eq"
    monkeypatch.setattr(WC, "_UPLOAD_DIR", str(up3))
    monkeypatch.setattr(config, "WEB_CHAT_MAX_UPLOAD_BYTES", len(body),
                        raising=False)
    heq = _handler({
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }, body=body)
    heq._handle_upload()
    assert heq._status == [200]
    assert heq.rfile.calls == [len(body)]
    s_eq = _handler({"Content-Length": str(len(sbody))}, body=sbody, path="/send")
    s_eq.server = _fake_srv()
    monkeypatch.setattr(config, "WEB_CHAT_MAX_UPLOAD_BYTES", len(sbody),
                        raising=False)
    s_eq._handle_send()
    assert s_eq._status == [200] and s_eq.rfile.calls == [len(sbody)]
    # 上限-1 必 413 不读
    monkeypatch.setattr(config, "WEB_CHAT_MAX_UPLOAD_BYTES", len(sbody) - 1,
                        raising=False)
    s_over = _handler({"Content-Length": str(len(sbody))}, body=sbody, path="/send")
    s_over.server = _fake_srv()
    s_over._handle_send()
    assert s_over._status == [413] and s_over.rfile.calls == []

    # 缺失/0 Content-Length 保持旧行为（按 0 读、无未捕获异常）
    up4 = tmp_path / "uploads_zero"
    monkeypatch.setattr(WC, "_UPLOAD_DIR", str(up4))
    for _headers in (
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        {"Content-Type": f"multipart/form-data; boundary={boundary}",
         "Content-Length": "0"},
        {"Content-Type": f"multipart/form-data; boundary={boundary}",
         "Content-Length": ""},
    ):
        hz = _handler(_headers, body=body)
        hz._handle_upload()
        assert hz._status == [400]
        assert hz.rfile.calls == [0]
        assert "error" in json.loads(hz.wfile.getvalue().decode("utf-8"))
    for _headers in ({}, {"Content-Length": "0"}, {"Content-Length": ""}):
        sz = _handler(_headers, body=sbody, path="/send")
        sz.server = _fake_srv()
        sz._handle_send()
        assert sz._status == [400]
        assert sz.rfile.calls == [0]
        assert "error" in json.loads(sz.wfile.getvalue().decode("utf-8"))


# ============================================================ T3 persist_retry
def _pr_sleep_recorder(monkeypatch):
    sleeps = []
    monkeypatch.setattr(PR.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def _tmp_leftovers(dirpath, prefix):
    return [f for f in os.listdir(str(dirpath)) if prefix in f]


def test_t3_persist_retry_cleanup_on_makedirs_failure(tmp_path, monkeypatch):
    target = tmp_path / "a.json"
    target.write_text('{"old": "KEEP"}', encoding="utf-8")
    before = target.read_bytes()
    sleeps = _pr_sleep_recorder(monkeypatch)

    def _bad_makedirs(*a, **k):
        raise OSError(5, "makedirs denied")

    monkeypatch.setattr(PR.os, "makedirs", _bad_makedirs)
    r = PR.save_json_with_retry(str(target), {"n": 1}, who="t.mk")
    assert r["ok"] is False
    assert r["attempts"] == 4
    assert "OSError" in r["error"]
    assert sleeps == [0.5, 1.0, 2.0]
    assert target.read_bytes() == before
    assert _tmp_leftovers(tmp_path, ".tmp.") == []


def test_t3_persist_retry_cleanup_on_open_dump_replace_failures(tmp_path,
                                                                monkeypatch):
    real_open = builtins.open

    # open 失败：tmp 未创建，清理不报错
    t1 = tmp_path / "open.json"
    t1.write_text('{"old": 1}', encoding="utf-8")
    b1 = t1.read_bytes()
    sleeps = _pr_sleep_recorder(monkeypatch)

    def _bad_open(file, *a, **k):
        if ".tmp." in str(file):
            raise OSError(13, "open denied")
        return real_open(file, *a, **k)

    with monkeypatch.context() as _mp:
        _mp.setattr(PR, "open", _bad_open, raising=False)
        r1 = PR.save_json_with_retry(str(t1), {"n": 1}, who="t.open")
    assert r1["ok"] is False and r1["attempts"] == 4
    assert "open denied" in r1["error"]
    assert sleeps == [0.5, 1.0, 2.0]
    assert t1.read_bytes() == b1
    assert _tmp_leftovers(tmp_path, ".tmp.") == []
    assert r1["failed_path"] and os.path.isfile(r1["failed_path"])

    # json.dump 失败：已创建 tmp 必须被清理，原文件不变
    t2 = tmp_path / "dump.json"
    t2.write_text('{"old": 2}', encoding="utf-8")
    b2 = t2.read_bytes()
    sleeps2 = _pr_sleep_recorder(monkeypatch)

    def _bad_dump(*a, **k):
        raise OSError("dump denied")

    with monkeypatch.context() as _mp2:
        _mp2.setattr(PR.json, "dump", _bad_dump)
        r2 = PR.save_json_with_retry(str(t2), {"n": 2}, who="t.dump")
    assert r2["ok"] is False and r2["attempts"] == 4
    assert "dump denied" in r2["error"]
    assert sleeps2 == [0.5, 1.0, 2.0]
    assert t2.read_bytes() == b2
    assert _tmp_leftovers(tmp_path, ".tmp.") == []
    assert r2["failed_path"] and os.path.isfile(r2["failed_path"])

    # os.replace 失败：tmp 清理、原文件不变、failed 备份完整
    t3 = tmp_path / "replace.json"
    t3.write_text('{"old": 3}', encoding="utf-8")
    b3 = t3.read_bytes()
    sleeps3 = _pr_sleep_recorder(monkeypatch)

    def _bad_replace(*a, **k):
        raise OSError(13, "replace denied")

    with monkeypatch.context() as _mp3:
        _mp3.setattr(PR.os, "replace", _bad_replace)
        r3 = PR.save_json_with_retry(str(t3), {"n": 3}, who="t.repl")
    assert r3["ok"] is False and r3["attempts"] == 4
    assert "replace denied" in r3["error"]
    assert sleeps3 == [0.5, 1.0, 2.0]
    assert t3.read_bytes() == b3
    assert _tmp_leftovers(tmp_path, ".tmp.") == []
    assert set(r3) == {"ok", "attempts", "failed_path", "error"}
    _row = json.loads(open(r3["failed_path"], encoding="utf-8").read().strip())
    assert _row["payload"] == {"n": 3}


def test_t3_persist_retry_success_and_switch_off(tmp_path, monkeypatch):
    t = tmp_path / "ok.json"
    r = PR.save_json_with_retry(str(t), {"a": 1}, who="t.ok")
    assert r == {"ok": True, "attempts": 1, "failed_path": None, "error": ""}
    assert json.loads(t.read_text(encoding="utf-8")) == {"a": 1}
    assert _tmp_leftovers(tmp_path, ".tmp.") == []

    # 开关关：单次尝试、不写 failed 文件
    monkeypatch.setattr(config, "ENABLE_M49392_PERSIST_RETRY", False,
                        raising=False)
    sleeps = _pr_sleep_recorder(monkeypatch)

    def _bad_replace(*a, **k):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(PR.os, "replace", _bad_replace)
    r_off = PR.save_json_with_retry(str(t), {"a": 2}, who="t.off")
    assert r_off["ok"] is False and r_off["attempts"] == 1
    assert r_off["failed_path"] is None and sleeps == []
    assert "PermissionError" in r_off["error"]
    assert json.loads(t.read_text(encoding="utf-8")) == {"a": 1}
    assert _tmp_leftovers(tmp_path, ".tmp.") == []
    assert not [f for f in os.listdir(str(tmp_path)) if ".failed_" in f]


# ============================================================ T4 fetch reason
def test_t4_fetch_failure_reason_classification():
    assert SG.classify_fetch_failure_reason(
        "request_error: ConnectTimeout") == "request_timeout"
    assert SG.classify_fetch_failure_reason(
        "request_error: TimeoutError") == "request_timeout"
    assert SG.classify_fetch_failure_reason(
        "request_error: ReadTimeout") == "request_timeout"
    assert SG.classify_fetch_failure_reason(
        "request_error: connecttimeout") == "request_timeout"
    assert SG.classify_fetch_failure_reason(
        "request_error: ConnectionError") == "request_error"
    assert SG.classify_fetch_failure_reason("request_error: OSError") == "request_error"

    for _w in ("redirect_302_without_location: x", "redirect_loop",
               "https_to_http_downgrade: http://a.com",
               "too_many_hops(>3)"):
        assert SG.classify_fetch_failure_reason(_w) == "redirect_denied", _w
    for _w in ("validate_reject: 协议不支持", "dns_reject: 私网地址",
               "dns_reject: dns_circuit_open"):
        assert SG.classify_fetch_failure_reason(_w) == "ssrf_rejected", _w
    for _w in ("circuit_open: 源熔断", "circuit_half_open", "circuit_open"):
        assert SG.classify_fetch_failure_reason(_w) == "circuit_open", _w
    for _w in ("", None, "deadline_exceeded", "empty_url", "whatever"):
        assert SG.classify_fetch_failure_reason(_w) == "fetch_failed", _w

    # safe_get_with_hops 原 why 字符串不变 + 分类衔接
    class ConnectTimeout(Exception):
        pass

    class _Sess:
        def get(self, *a, **k):
            raise ConnectTimeout("timed out")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(SG, "is_safe_http_url", lambda _u: (True, ""))
        resp, _fin, why = SG.safe_get_with_hops(
            _Sess(), "https://example.com/ok", timeout=1)
    finally:
        monkeypatch.undo()
    assert resp is None
    assert why == "request_error: ConnectTimeout"
    assert SG.classify_fetch_failure_reason(why) == "request_timeout"


def test_t4_controller_audit_reason_and_detail(monkeypatch):
    c = PulseController.__new__(PulseController)
    c._log = lambda *a, **k: None
    c._m229_fetch_timeout = lambda: 5.0
    c._m229_fetch_budget = lambda: 10.0
    audits = []
    c._audit_fetch = lambda *a, **k: None
    c._write_audit = lambda *a, **k: audits.append((a, k))

    monkeypatch.setattr(SG, "is_safe_http_url", lambda _u: (True, ""))
    monkeypatch.setattr(SG, "m49395_fetch_redirect_strict", lambda: True)

    cases = [
        ("request_error: ConnectTimeout", "request_timeout"),
        ("request_error: ConnectionError", "request_error"),
        ("redirect_302_without_location", "redirect_denied"),
        ("validate_reject: 协议", "ssrf_rejected"),
        ("circuit_open: 源熔断", "circuit_open"),
        ("deadline_exceeded", "fetch_failed"),
    ]
    for why, want in cases:
        audits.clear()
        monkeypatch.setattr(
            SG, "safe_get_with_hops",
            lambda *a, _why=why, **k: (None, "https://example.com/x", _why))
        r = c._fetch_url_text("https://example.com/x")
        assert r is None
        assert len(audits) == 1
        args, kw = audits[0]
        assert args[0] == "fetch_url" and args[1] == "https://example.com/x"
        assert args[2] == "denied"
        assert kw.get("reason") == want, (why, kw)
        assert kw.get("detail") == why
        assert kw.get("source_organ") == "PulseController"

    # 成功路径不变：strict 返回 200 响应 → 文本提取 + _audit_fetch success
    audits.clear()

    class _Resp:
        status_code = 200
        encoding = "utf-8"
        text = "<html><body><p>hello 493491</p></body></html>"

    got_fetch = []
    c._audit_fetch = lambda *a, **k: got_fetch.append((a, k))
    monkeypatch.setattr(
        SG, "safe_get_with_hops",
        lambda *a, **k: (_Resp(), "https://example.com/x", ""))
    r = c._fetch_url_text("https://example.com/x")
    assert r and "hello 493491" in r
    assert audits == []
    assert len(got_fetch) == 1
    assert "fetch_ok" in str(got_fetch[0])
