# -*- coding: utf-8 -*-
"""★493.167：encoder sidecar 握手收口（port 文件 + `/ping` 双校验）7 条。

全部用**临时脚本/临时端口/临时目录**，不启停生产 sidecar、不启停曈曈。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus import subprocess_drain as SD  # noqa: E402
from nucleus.semantic.bridge_encoder import BridgeEncoder  # noqa: E402

_FAKE = '''\
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT_FILE = {port_file!r}
PID = {pid_expr}
TS = {ts_expr}
INSTANCE = "fake-instance-1"
PING_EXTRA = {ping_extra}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        return

    def do_GET(self):
        _d = {{"ok": True, "ready": True, "dim": 512}}
        if PING_EXTRA:
            _d["pid"] = PID
            _d["instance"] = INSTANCE
        _b = json.dumps(_d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_b)))
        self.end_headers()
        self.wfile.write(_b)

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
_port = srv.server_address[1]
if PORT_FILE:
    _p = dict(ok=True, ready=True, port=_port, dim=512, pid=PID,
              instance=INSTANCE, ts=TS, model="fake", load_cost=0.01, mode="http")
    _tmp = PORT_FILE + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(_p, _f)
        _f.flush()
        os.fsync(_f.fileno())
    os.replace(_tmp, PORT_FILE)
srv.serve_forever(0.1)
'''


def _mk_fake(port_file: str, *, wrong_pid: bool = False, old_ts: bool = False,
             ping_extra: bool = True) -> str:
    _td = tempfile.mkdtemp(prefix="m493167_fake_")
    _p = os.path.join(_td, "fake_sidecar.py")
    _src = _FAKE.format(
        port_file=port_file,
        pid_expr=("os.getpid() + 99991" if wrong_pid else "os.getpid()"),
        ts_expr=("time.time() - 9999" if old_ts else "time.time()"),
        ping_extra=bool(ping_extra))
    with open(_p, "w", encoding="utf-8") as _f:
        _f.write(_src)
    return _p


def _mk_bridge(script: str, port_file: str, timeout: float = 2.0):
    _td = tempfile.mkdtemp(prefix="m493167_br_")
    return BridgeEncoder(python_exe=sys.executable, script=script,
                         err_log=os.path.join(_td, "sidecar.err.log"),
                         port_file=port_file, spawn_timeout=timeout)


class TestM493167SidecarHandshake(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_write_port_file_atomic(self):
        """`_write_port_file` 原子写：无 `.tmp` 残留、字段齐全。"""
        _spec = importlib.util.spec_from_file_location(
            "sidecar_for_test_493167",
            os.path.join(_ROOT, "tools", "semantic", "encoder_sidecar.py"))
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _td = tempfile.mkdtemp(prefix="m493167_port_")
        _mod._PORT_DIR = _td
        _mod._PORT_FILE = os.path.join(_td, "sidecar_port.json")
        _ok = _mod._write_port_file({"ok": True, "ready": True, "port": 1234,
                                     "pid": os.getpid(), "instance": "x-1",
                                     "dim": 512, "ts": time.time()})
        self.assertTrue(_ok)
        self.assertFalse(os.path.exists(_mod._PORT_FILE + ".tmp"), ".tmp 有残留")
        with open(_mod._PORT_FILE, encoding="utf-8") as _f:
            _d = json.load(_f)
        for _k in ("pid", "instance", "dim", "ts"):
            self.assertIn(_k, _d)

    # ---------- 刀2 ----------
    def test_02_spawn_ok_with_fake_sidecar(self):
        """假 sidecar 落 port + 起 /ping ⇒ `_spawn` 成功。"""
        _td = tempfile.mkdtemp(prefix="m493167_ok_")
        _pf = os.path.join(_td, "sidecar_port.json")
        _b = _mk_bridge(_mk_fake(_pf), _pf)
        try:
            self.assertTrue(_b._spawn(), _b._last_error)
            self.assertTrue(_b._ready)
            self.assertGreater(_b._port, 0)
            self.assertEqual(_b._dim, 512)
            self.assertIn("ping", _b.status()["handshake"])
        finally:
            _b.close()

    def test_03_pid_mismatch_not_claimed(self):
        """port 文件 pid 与 `_proc.pid` 不符 ⇒ 不认领，超时回落。"""
        _td = tempfile.mkdtemp(prefix="m493167_pid_")
        _pf = os.path.join(_td, "sidecar_port.json")
        _b = _mk_bridge(_mk_fake(_pf, wrong_pid=True), _pf, timeout=1.5)
        try:
            self.assertFalse(_b._spawn())
            self.assertIn("port 文件", _b._last_error)
            self.assertIsNone(_b._proc, "失败后必须 _kill")
        finally:
            _b.close()

    def test_04_stale_ts_not_claimed(self):
        """`ts` 超 TTL ⇒ 不认领。"""
        _td = tempfile.mkdtemp(prefix="m493167_ts_")
        _pf = os.path.join(_td, "sidecar_port.json")
        _b = _mk_bridge(_mk_fake(_pf, old_ts=True), _pf, timeout=1.5)
        try:
            self.assertFalse(_b._spawn())
            self.assertIsNone(_b._proc)
        finally:
            _b.close()

    def test_05_no_port_file_fails_fast(self):
        """sidecar 不写 port ⇒ 短超时内返回 False、无残留子进程。"""
        _td = tempfile.mkdtemp(prefix="m493167_none_")
        _pf = os.path.join(_td, "sidecar_port.json")
        _b = _mk_bridge(_mk_fake("", ping_extra=True), _pf, timeout=2.0)
        _t0 = time.time()
        try:
            self.assertFalse(_b._spawn())
            _cost = time.time() - _t0
            self.assertLess(_cost, 8.0, f"等待过久: {_cost:.1f}s")
            self.assertTrue(_b._last_error)
            self.assertIsNone(_b._proc, "失败后必须 _kill，不能留子进程")
        finally:
            _b.close()

    # ---------- 刀4-V3 ----------
    def test_06_drain_redacts_four_kinds(self):
        """V3：一行含 4 类敏感值 ⇒ redacted≥4、lines=1、bytes>0、dropped=0，落盘无原文。"""
        SD.reset_for_tests()
        _td = tempfile.mkdtemp(prefix="m493167_drain_")
        _log = os.path.join(_td, "drain.log")
        _name = "m493167.redact"
        _line = ("https://x.com/p?a=1&token=abc123 key=sk-ABCDEFGH12345678 "
                 "Authorization: Bearer eyJhbGciOiJIUzI1 "
                 "C:\\Users\\Administrator\\AppData\\Roaming\n")
        _r, _w = os.pipe()
        _rf = os.fdopen(_r, "r", encoding="utf-8", errors="replace")
        _wf = os.fdopen(_w, "w", encoding="utf-8")
        _wf.write(_line)
        _wf.flush()
        _wf.close()
        _t = SD.start_drain(_rf, _name, _log)
        if _t is not None:
            _t.join(timeout=10)
        _st = SD.get_drain_stats()["pipes"][_name]
        self.assertEqual(_st["lines"], 1, _st)
        self.assertGreaterEqual(_st["redacted"], 4, _st)
        self.assertGreater(_st["bytes"], 0, _st)
        self.assertEqual(_st["dropped"], 0, _st)
        with io.open(_log, encoding="utf-8") as _f:
            _txt = _f.read()
        for _secret in ("abc123", "sk-ABCDEFGH12345678",
                        "eyJhbGciOiJIUzI1", "Administrator"):
            self.assertNotIn(_secret, _txt, f"未脱敏: {_secret}")

    def test_07_ping_without_pid_is_rejected(self):
        """/ping 缺 pid/instance ⇒ 判未通过（不判 ready）。"""
        _td = tempfile.mkdtemp(prefix="m493167_ping_")
        _pf = os.path.join(_td, "sidecar_port.json")
        _b = _mk_bridge(_mk_fake(_pf, ping_extra=False), _pf, timeout=2.0)
        try:
            self.assertFalse(_b._spawn())
            self.assertIn("/ping", _b._last_error)
            self.assertIsNone(_b._proc)
        finally:
            _b.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
