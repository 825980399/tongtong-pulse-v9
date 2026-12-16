# -*- coding: utf-8 -*-
import json, os, subprocess, sys, time, types
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def test_t1_spawn_timeout_env_real_subprocess(tmp_path):
    code = ("import sys\n"
            f"sys.path.insert(0, r'{ROOT}')\n"
            "from nucleus.semantic.bridge_encoder import BridgeEncoder\n"
            f"b = BridgeEncoder(python_exe=sys.executable, err_log=r'{tmp_path/'e.log'}', "
            f"port_file=r'{tmp_path/'p.json'}')\n")
    def run(env_extra, tail=""):
        env = dict(os.environ)
        env.pop("PULSE_SEMANTIC_BRIDGE_SPAWN_TIMEOUT", None)
        env.update(env_extra)
        r = subprocess.run([sys.executable, "-c", code + tail], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return [x.strip() for x in r.stdout.splitlines() if x.strip()][-1]
    assert run({}, "print(b._spawn_timeout)\n") == "30.0"
    assert run({"PULSE_SEMANTIC_BRIDGE_SPAWN_TIMEOUT": "12.5"}, "print(b._spawn_timeout)\n") == "12.5"
    for bad in ("abc", "0", "-3"):
        assert run({"PULSE_SEMANTIC_BRIDGE_SPAWN_TIMEOUT": bad}, "print(b._spawn_timeout)\n") == "30.0"
    assert run({"PULSE_SEMANTIC_BRIDGE_SPAWN_TIMEOUT": "12.5"},
               f"b2 = BridgeEncoder(python_exe=sys.executable, err_log=r'{tmp_path/'e2.log'}', "
               f"port_file=r'{tmp_path/'p2.json'}', spawn_timeout=1.5)\nprint(b2._spawn_timeout)\n") == "1.5"


_FAKE_DELAY = r'''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT_FILE = {port_file!r}
time.sleep(1.0)
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): return
    def do_GET(self):
        d = {{"ok": True, "ready": True, "dim": 512, "pid": os.getpid(), "instance": "delay-inst-1"}}
        b = json.dumps(d).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
p = dict(ok=True, ready=True, port=port, dim=512, pid=os.getpid(), instance="delay-inst-1",
         ts=time.time(), model="fake", load_cost=0.01, mode="http")
tmp = PORT_FILE + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(p, f); f.flush(); os.fsync(f.fileno())
os.replace(tmp, PORT_FILE)
srv.serve_forever(0.1)
'''


def test_t2_delayed_fake_sidecar_spawn(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_ALLOW_SIDECAR_SPAWN", "1")
    from nucleus.semantic.bridge_encoder import BridgeEncoder
    pf = str(tmp_path / "port.json")
    sp = tmp_path / "fake_delay.py"; sp.write_text(_FAKE_DELAY.format(port_file=pf), encoding="utf-8")
    b = BridgeEncoder(python_exe=sys.executable, script=str(sp),
                      err_log=str(tmp_path / "e.log"), port_file=pf, spawn_timeout=2.0)
    try:
        assert b._spawn() is True, b._last_error
        assert b._ready and b._port > 0
    finally:
        b.close()
    assert b._proc is None


class _FakeBridge:
    available = True
    def status(self):
        return {"reason": "bridge-ready-493374"}


def _ve_setup(tmp_path, monkeypatch, results):
    import nucleus.semantic.VectorEncoder as VE
    import nucleus.semantic.bridge_encoder as BE
    class _BadFastembed(types.ModuleType):
        def __getattr__(self, name):
            raise ModuleNotFoundError("No module named 'fastembed'")
    monkeypatch.setitem(sys.modules, "fastembed", _BadFastembed("fastembed"))
    cfg = {"enable_semantic_kernel": True, "expected_dim": 512,
           "cache_dir": str(tmp_path / "models"), "download_mirrors": ["http://fake"],
           "model_name": "fake-model"}
    monkeypatch.setattr(VE, "_load_config", lambda: dict(cfg))
    monkeypatch.setattr(BE, "get_bridge", lambda *a, **k: None)
    calls = []
    def fake_try(cache_dir):
        calls.append(cache_dir)
        i = len(calls) - 1
        return results[i] if i < len(results) else None
    monkeypatch.setattr(VE, "_m479_try_bridge", fake_try)
    sleeps = []
    monkeypatch.setattr(VE.time, "sleep", lambda sec: sleeps.append(sec))
    e = VE.VectorEncoder()
    return VE, e, calls, sleeps


def test_t3_first_fail_retry_success(tmp_path, monkeypatch):
    fake = _FakeBridge()
    VE, e, calls, sleeps = _ve_setup(tmp_path, monkeypatch, [None, fake])
    e._load_model()
    assert len(calls) == 2 and sleeps == [1.0]
    assert e._model is fake and e._state == "ready"
    assert e._state_reason == "bridge-ready-493374"


def test_t4_both_fail_still_disabled(tmp_path, monkeypatch):
    VE, e, calls, sleeps = _ve_setup(tmp_path, monkeypatch, [None, None])
    e._load_model()
    assert len(calls) == 2 and sleeps == [1.0]
    assert e._state == "disabled" and e._model is None
    assert "No module named 'fastembed'" in e._last_error


OLD_ERR = ("[静默异常可见化] encoder_sidecar::serve_forever KeyboardInterrupt:/n"
           "Exception ignored in: <_io.TextIOWrapper name='<stdout>' mode='w' encoding='utf-8'>\n"
           "OSError: [Errno 22] Invalid argument\n")


def _spawn_fake_sidecar(tmp_path, monkeypatch, body, old=OLD_ERR):
    monkeypatch.setenv("PULSE_ALLOW_SIDECAR_SPAWN", "1")
    from nucleus.semantic.bridge_encoder import BridgeEncoder
    err = tmp_path / "err.log"; err.write_text(old, encoding="utf-8")
    sp = tmp_path / "fake_side.py"
    sp.write_text("import sys, time\n" + body + "\ntime.sleep(30)\n", encoding="utf-8")
    pf = tmp_path / "port.json"
    enc = BridgeEncoder(python_exe=sys.executable, script=str(sp), err_log=str(err),
                        port_file=str(pf), spawn_timeout=0.8)
    return enc, err


def test_t5_stale_stderr_not_leaked(tmp_path, monkeypatch):
    enc, err = _spawn_fake_sidecar(tmp_path, monkeypatch, "pass")
    try:
        assert enc._spawn() is False
        tail = enc._err_tail()
        assert "KeyboardInterrupt" not in enc._last_error and "Errno 22" not in enc._last_error
        assert "静默异常" not in enc._last_error
        assert "KeyboardInterrupt" not in tail and "Errno 22" not in tail and "静默异常" not in tail
        assert err.read_text(encoding="utf-8") == OLD_ERR
        enc._kill()
        assert enc._proc is None
    finally:
        enc.close()


def test_t6_new_stderr_visible_and_tail3(tmp_path, monkeypatch):
    body = "sys.stderr.write('REAL_NEW_ERR_493374: sidecar import boom\\n'); sys.stderr.flush()"
    enc, err = _spawn_fake_sidecar(tmp_path, monkeypatch, body)
    try:
        assert enc._spawn() is False
        tail = enc._err_tail()
        assert "REAL_NEW_ERR_493374" in tail and "REAL_NEW_ERR_493374" in enc._last_error
        assert "KeyboardInterrupt" not in tail and "Errno 22" not in tail
        with open(err, "a", encoding="utf-8") as f:
            for i in range(5):
                f.write(f"NEWLINE_{i}_493374\n")
        tail2 = enc._err_tail()
        assert "NEWLINE_0_493374" not in tail2 and "NEWLINE_1_493374" not in tail2
        assert "NEWLINE_2_493374" in tail2 and "NEWLINE_4_493374" in tail2
        assert len(tail2) <= len(" | stderr: ") + 300
        enc._kill(); assert enc._proc is None
    finally:
        enc.close()
