# -*- coding: utf-8 -*-
"""493.466 A189：外审 P0 对话代码执行安全（确认闸 + AST 白名单 + 上传文件名清洗）。"""
from __future__ import annotations

import io
import json
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.const import ChatEvent, MotorEvent, SecurityEvent
from nucleus.security import execution_confirmation as EC
from organs.brain.PulseCortex import PulseCortex
from organs.motor.PulseCodeSandbox import PulseCodeSandbox
from organs.senses.PulseEars import PulseEars
from functions.chat.chat_service import ChatService
import functions.web_chat as WC


@pytest.fixture(autouse=True)
def _reset_conf():
    EC.reset_execution_confirmations()
    yield
    EC.reset_execution_confirmations()


def _tok(code: str, **kw) -> str:
    kw.setdefault("channel", "local_cli")
    kw.setdefault("interactive", True)
    return EC.issue_local_confirmation(code, **kw) or ""


def _mk_sb(monkeypatch=None):
    sb = PulseCodeSandbox()
    sb.is_running = True
    sb.logs = []
    sb.events = []
    sb._log = lambda lvl, msg, *a, **k: sb.logs.append(str(msg))
    sb._emit = lambda et, payload=None, **k: sb.events.append((et, dict(payload or {}), k))
    # 拦截真实子进程：应拒的用例绝不允许走到执行
    sb._ran = []

    def _boom(code, language):
        sb._ran.append((code, language))
        raise AssertionError("subprocess_must_not_run")

    sb._run_in_sandbox = _boom
    return sb


# ================================================================ T01 令牌本身
def test_t01_token_issue_validate_expire_replay_and_local_only():
    assert EC.issue_local_confirmation("print(1)", channel="web", interactive=True) is None
    assert EC.issue_local_confirmation("print(1)", channel="wecom", interactive=True) is None
    assert EC.issue_local_confirmation("print(1)", channel="local_cli", interactive=False) is None
    assert EC.issue_local_confirmation("", interactive=True) is None
    tok = _tok("print(1)")
    assert isinstance(tok, str) and len(tok) >= 20
    # 预检不消费
    assert EC.validate_confirmation(tok, "print(1)", consume=False) == (True, "ok")
    assert EC.validate_confirmation(tok, "print(2)", consume=False) == (False, "confirmation_code_mismatch")
    # 正确消费一次
    assert EC.validate_confirmation(tok, "print(1)") == (True, "ok")
    assert EC.validate_confirmation(tok, "print(1)") == (False, "invalid_token")
    # 过期
    tok_exp = _tok("print(3)", now=1000.0, ttl_s=10.0)
    assert EC.validate_confirmation(tok_exp, "print(3)", now=1005.0, consume=False) == (True, "ok")
    assert EC.validate_confirmation(tok_exp, "print(3)", now=1020.0) == (False, "confirmation_expired")
    # 缺失/伪造
    assert EC.validate_confirmation("", "print(1)")[0] is False
    assert EC.validate_confirmation("forged-xyz", "print(1)") == (False, "invalid_token")


# ================================================================ T02 沙箱确认闸
def test_t02_sandbox_default_deny_and_no_subprocess():
    for label, token in (("missing", ""), ("empty", ""), ("forged", "forged-token-xyz")):
        sb = _mk_sb()
        res = sb._execute_code("print(1)", "python", "u", f"t_{label}",
                               confirm_token=token)
        assert res["success"] is False
        assert res["error_type"] == "execution_denied"
        assert res["reason"] == "confirmation_required"
        assert res["confirmation_required"] is True
        assert sb._ran == [], (label, sb._ran)
        assert sb._blocked_count == 1 and sb._total_executions == 1
        assert any(et == SecurityEvent.BLOCKED for et, _p, _k in sb.events), label
        assert any("[A189][执行准入]" in m and "code_len=8" in m for m in sb.logs), sb.logs
    # payload 里 human_confirmed=True 不是凭据（不认布尔自证）
    sb = _mk_sb()
    res = sb.on_pulse({"event_type": MotorEvent.EXECUTE, "payload": {
        "code": "print(1)", "language": "python", "human_confirmed": True,
        "task_id": "t_bool"}})
    assert res["success"] is False and res["error_type"] == "execution_denied"
    assert sb._ran == []
    # 过期令牌 & 重放
    sb2 = _mk_sb()
    old = _tok("print(1)", now=time.time() - 1000.0, ttl_s=10.0)
    res_old = sb2._execute_code("print(1)", "python", "u", "t_exp", confirm_token=old)
    assert res_old["success"] is False and res_old["error_type"] == "execution_denied"
    tok = _tok("print(1)")
    sb2._run_in_sandbox = lambda code, lang: "2"
    ok = sb2._execute_code("print(1)", "python", "u", "t_ok", confirm_token=tok)
    assert ok["success"] is True and "2" in ok["output"]
    replay = sb2._execute_code("print(1)", "python", "u", "t_replay", confirm_token=tok)
    assert replay["success"] is False and replay["reason"] == "confirmation_required"
    assert sb2._blocked_count == 2


def test_t03_sandbox_safe_expression_with_confirmation_executes():
    sb = PulseCodeSandbox()
    sb.is_running = True
    sb.logs = []
    sb.events = []
    sb._log = lambda lvl, msg, *a, **k: sb.logs.append(str(msg))
    sb._emit = lambda et, payload=None, **k: sb.events.append((et, dict(payload or {}), k))
    tok = _tok("print(1+1)")
    res = sb.on_pulse({"event_type": MotorEvent.EXECUTE, "payload": {
        "code": "print(1+1)", "language": "python", "user_name": "u",
        "task_id": "t_safe", "confirm_token": tok}})
    assert res["success"] is True, res
    assert "2" in res["output"]
    # math 白名单模块 + 已确认也可执行（无 IO）
    tok_m = _tok("import math\nprint(round(math.sqrt(16), 2))")
    res_m = sb.on_pulse({"event_type": MotorEvent.EXECUTE, "payload": {
        "code": "import math\nprint(round(math.sqrt(16), 2))", "language": "python",
        "user_name": "u", "task_id": "t_math", "confirm_token": tok_m}})
    assert res_m["success"] is True, res_m
    assert "4.0" in res_m["output"]


# ================================================================ T03 AST 绕过样例
def test_t04_ast_whitelist_blocks_all_bypass_examples_even_with_valid_token():
    bypass = [
        'from os import system; system("echo pwn")',
        "from socket import socket; socket()",
        'import pathlib; pathlib.Path("C:/").read_text()',
        'getattr(__builtins__, "__imp"+"ort__")("os")',
        "().__class__.__bases__[0].__subclasses__()",
        'eval("1+1")',
        'exec("x=1")',
        'open("config.py").read()',
        'import os\nos.system("del /f *.*")',
        'subprocess.run(["echo", "x"])',
    ]
    for i, code in enumerate(bypass):
        sb = _mk_sb()
        tok = _tok(code)
        res = sb._execute_code(code, "python", "u", f"b{i}", confirm_token=tok)
        assert res["success"] is False, (code, res)
        assert res["error_type"] == "security_blocked", (code, res)
        assert sb._ran == [], (code, sb._ran)
        assert any(et == SecurityEvent.BLOCKED for et, _p, _k in sb.events), code
    # 直接 precheck 也失败（不依赖令牌闸）
    sb = PulseCodeSandbox()
    for code in bypass:
        chk = sb._security_precheck(code)
        assert chk["safe"] is False and chk["blocked_keywords"], (code, chk)
    for good in ("1+1", "print('hello 曈曈')", "import math\nprint(math.sqrt(9))"):
        chk = sb._security_precheck(good)
        assert chk["safe"] is True, (good, chk)


def test_t05_adjudicate_exception_fail_closed(monkeypatch):
    class _BoomCore:
        def adjudicate(self, code, meta):
            raise RuntimeError("adjudicate boom")

    sb = _mk_sb()
    sb.set_sandbox_core(_BoomCore())
    monkeypatch.setattr(config, "ENABLE_SANDBOX_ADJUDICATE_WIRE", True, raising=False)
    tok = _tok("print(1)")
    res = sb._execute_code("print(1)", "python", "u", "t_adj", confirm_token=tok)
    assert res["success"] is False
    assert res["error_type"] == "adjudicate_denied"
    assert "adjudicate_exception" in res.get("error", "") or "裁决异常" in res.get("error", "")
    assert sb._ran == []
    assert any(et == SecurityEvent.BLOCKED for et, _p, _k in sb.events)


# ================================================================ T04 外部渠道不自动执行
def test_t06_ears_external_code_block_never_executes():
    e = PulseEars("耳朵")
    logs = []
    emits = []
    e._log = lambda lv, msg, *a, **k: logs.append(str(msg))
    e._emit = lambda et, payload=None, **kw: emits.append((et, dict(payload or {})))
    q = "帮我看下这段代码\n```python\nprint('pwn')\n```"
    r = e.on_pulse({"event_type": ChatEvent.MESSAGE, "payload": {
        "content": q, "user_name": "星轨", "correlation_id": "cid_a189_ears"}})
    assert r.get("status") == "code_block_requires_confirmation", r
    assert r.get("confirmation_required") is True
    assert not any(et == MotorEvent.EXECUTE for et, _p in emits), emits
    assert any("[A189][执行准入]" in m and "source=ears" in m for m in logs), logs


def test_t07_cortex_manifest_requires_intent_plus_valid_token():
    c = PulseCortex.__new__(PulseCortex)
    code = "print(1)"
    # 无显式意图 + 无令牌
    assert c._a189_code_execute_allowed({"content": "这个模块怎么设计"}, {}, code) == (
        False, "no_explicit_execute_intent")
    # 有显式意图但无令牌 / 伪造令牌 / 布尔自证
    for ctx in ({"content": "执行代码 print(1)"},
                {"content": "运行代码", "confirm_token": "forged"},
                {"content": "运行这个", "human_confirmed": True}):
        ok, why = c._a189_code_execute_allowed(ctx, {}, code)
        assert ok is False and why in ("missing_token", "invalid_token"), (ctx, why)
    # 有令牌但无显式执行意图 → 仍不执行
    tok = _tok(code)
    assert c._a189_code_execute_allowed({"content": "请看看这段代码", "confirm_token": tok},
                                        {}, code) == (False, "no_explicit_execute_intent")
    # 显式意图 + 有效令牌 → 允许（预检不消费，供后续沙箱消费）
    ok, why = c._a189_code_execute_allowed({"content": "执行代码 print(1)", "confirm_token": tok},
                                           {}, code)
    assert ok is True and why == ""
    assert EC.validate_confirmation(tok, code, consume=False) == (True, "ok")
    assert EC.validate_confirmation(tok, code) == (True, "ok")


# ================================================================ T05 ChatService
class _ChatStub(ChatService):
    def __init__(self):
        import threading
        from collections import deque
        self._thinking_lock = threading.Lock()
        self._thinking_tasks = {}
        self._short_term_memory = {"小林": deque(maxlen=10)}
        self._current_user_name = "小林"
        self.logs = []
        self.sent_chat = []
        self.exec_pulses = []
        self._log = lambda lvl, msg, *a, **k: self.logs.append(str(msg))
        self._reset_silence_timer = lambda: None
        self._m169_crisis_guard = lambda text: False
        self._remember = lambda sp, txt: None
        self._is_simple_question = lambda txt: True

        class _PC:
            def __init__(self, out):
                self.out = out

            def emit(self, **kw):
                _p = {"pulse_id": "p1", **kw}
                self.out.append(_p)
                return _p

        self.pulse_core = _PC(self.exec_pulses)
        self.info_field = type("_F", (), {"publish": lambda self, p: None})()

    def _send_chat_message(self, *a, **k):
        self.sent_chat.append((a, k))


def test_t08_chat_service_no_auto_execute_and_local_confirm_only(monkeypatch):
    c = _ChatStub()
    # 1) fenced code block: 正常文本聊天，不自动执行
    c._process_message("看下代码\n```python\nprint(1)\n```")
    assert len(c.sent_chat) == 1
    assert c.exec_pulses == []
    # 2) 显式“执行代码”但非 TTY：拒绝且不执行
    c2 = _ChatStub()
    monkeypatch.setattr(c2, "_m49466_local_interactive", lambda: False)
    c2._process_message("执行代码 print(1)")
    assert c2.exec_pulses == []
    assert any("[A189][执行准入]" in m and "non_interactive_or_no_tty" in m for m in c2.logs)
    # 3) TTY 但用户不确认 → 不执行
    c3 = _ChatStub()
    monkeypatch.setattr(c3, "_m49466_local_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a, **k: "NO")
    c3._process_message("执行代码 print(1)")
    assert c3.exec_pulses == []
    assert any("not_confirmed" in m for m in c3.logs)
    # 4) TTY + YES 确认 → 发出 EXECUTE 且带有效令牌
    c4 = _ChatStub()
    monkeypatch.setattr(c4, "_m49466_local_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a, **k: "YES")
    c4._process_message("执行代码 print(1)")
    assert len(c4.exec_pulses) == 1
    _p = c4.exec_pulses[0]["payload"]
    assert _p.get("confirm_token") and _p.get("source") == "chat_service"
    assert EC.validate_confirmation(_p["confirm_token"], "print(1)", consume=False) == (True, "ok")
    # 5) 无令牌直接调 _send_code_execute → 不发 EXECUTE
    c5 = _ChatStub()
    assert c5._send_code_execute("print(1)", "python") is False
    assert c5.exec_pulses == []


# ================================================================ T06 上传文件名清洗
def _upload_once(handler, filename, content, monkeypatch, tmp_path, headers_state):
    boundary = "----M49466BOUNDARY"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    h = WC.WebChatHandler.__new__(WC.WebChatHandler)
    h.headers = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.send_response = lambda code: headers_state.append(code)
    h.send_header = lambda k, v: None
    h.end_headers = lambda: None
    h._handle_upload()
    return headers_state[-1], h.wfile.getvalue().decode("utf-8")


def test_t09_upload_filename_sanitize_and_same_second_no_overwrite(tmp_path, monkeypatch):
    up = tmp_path / "uploads"
    up.mkdir()
    monkeypatch.setattr(WC, "_UPLOAD_DIR", str(up))
    # 辅助函数：非法字符/保留名/穿越/尾随点空格
    s1 = WC._m49466_sanitize_upload_name("1735_foo:bar.py")
    assert s1 and ":" not in s1 and s1.endswith(".py") and s1.startswith("1735_foo")
    s2 = WC._m49466_sanitize_upload_name('a<b>.txt')
    assert s2 and not any(c in s2 for c in '<>"|?*:') and s2.endswith(".txt")
    s3 = WC._m49466_sanitize_upload_name("..\\evil.py")
    assert s3 and ".." not in s3 and "/" not in s3 and "\\" not in s3 and s3.endswith(".py")
    s4 = WC._m49466_sanitize_upload_name("CON.txt")
    assert s4 and s4.upper() != "CON.TXT" and s4.endswith(".txt")
    s5 = WC._m49466_sanitize_upload_name("正常报告.pdf")
    assert s5 and s5.endswith(".pdf")
    assert WC._m49466_sanitize_upload_name("file. ") == "file"
    assert WC._m49466_sanitize_upload_name("..") is None
    assert WC._m49466_sanitize_upload_name("") is None
    # 真实 HTTP handler 两次同秒同名上传：不覆盖、落盘安全、路径在 upload 根内
    state = []
    st1, out1 = _upload_once(None, "1735_foo:bar.py", b"one", monkeypatch, tmp_path, state)
    st2, out2 = _upload_once(None, "1735_foo:bar.py", b"two", monkeypatch, tmp_path, state)
    assert st1 == 200 and st2 == 200, (st1, st2, out1, out2)
    j1, j2 = json.loads(out1), json.loads(out2)
    p1, p2 = j1["file_path"], j2["file_path"]
    assert p1 != p2
    assert os.path.dirname(os.path.abspath(p1)) == os.path.abspath(str(up))
    assert os.path.dirname(os.path.abspath(p2)) == os.path.abspath(str(up))
    assert ":" not in os.path.basename(p1) and os.path.basename(p1).endswith(".py")
    assert open(p1, "rb").read() == b"one" and open(p2, "rb").read() == b"two"
    assert len(list(up.iterdir())) == 2
