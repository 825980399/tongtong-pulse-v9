"""★493.144 刀3：感官桥常驻 sidecar（**必须用 3.12 跑**）。

## 为什么

现有 `/senses/sensory_bridge.py` 是「按需 spawn」：每次 look/listen/speak 都
`subprocess.run` 拉一次 3.12 进程、跑完退出 ⇒ spawn 开销 + 偶发 `no_json_output`。
本文件把它升级为「常驻 + localhost HTTP」，骨架照抄 `tools/semantic/encoder_sidecar.py`
（488 批已验证：3.14t 下长期持有 Popen 管道句柄不可靠，所以**管道只用一次**读端口，
之后全走 HTTP）。

## 协议

启动后在 stdout 打**一行**握手（随后不再用管道）::

    {"ok": true, "ready": true, "port": 51234, "python": "3.12.x"}

之后：

    GET  /ping            → {"ok": true, "ready": true}
    GET  /caps            → cmd_caps()
    POST /look   {"save": null}      → cmd_look(save)
    POST /listen {"seconds": 5}      → cmd_listen(seconds)
    POST /speak  {"text": "..."}     → cmd_speak(text)

## 用法

    python tools/senses/sensory_bridge_daemon.py             # HTTP 服务（长驻）
    python tools/senses/sensory_bridge_daemon.py --selftest  # 自检一次就退出

## 父进程退出自杀

读环境变量 `PULSE_SIDECAR_PPID`，后台线程每秒检查父进程是否还活着；不活就 `os._exit`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nucleus._silent_except import silent_exc
import sensory_bridge as _sb   # tools/senses/sensory_bridge.py 的 cmd_*


def _caps_in_subprocess() -> dict:
    """★493.144 返工1（P0）：caps 检测隔离到**短命子进程**。

    根因：常驻进程里依次初始化 cv2 + sounddevice + pyttsx3，响应返回后
    C 扩展（重点 pyttsx3 COM）清理会触发 0xC0000005（星轨实测：/caps 200 后
    daemon 立即 exit=-1073741819）。三库单独路径（/look、/speak、/listen）都不崩。

    做法：拉一个短命进程跑 `sensory_bridge.py --cmd caps`，跑完即退，
    C 扩展随进程正常清理，**不污染常驻进程**。
    """
    try:
        _script = os.path.join(_HERE, "sensory_bridge.py")
        _cp = subprocess.run([sys.executable, _script, "--cmd", "caps"],
                             capture_output=True, text=True, check=False,
                             timeout=40, encoding="utf-8", errors="replace")
        for _ln in reversed((_cp.stdout or "").strip().splitlines()):
            _t = _ln.strip()
            if _t.startswith("{"):
                try:
                    _d = json.loads(_t)
                    if isinstance(_d, dict):
                        return _d
                except Exception as _e_parse:
                    silent_exc(_e_parse, where="sensory_bridge_daemon::caps.parse",
                               level="debug")
        return {"ok": False, "error": "caps_no_json", "rc": int(_cp.returncode or 0)}
    except Exception as _e:
        silent_exc(_e, where="sensory_bridge_daemon::caps.subprocess", level="warning")
        return {"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}"}


def _parent_alive(ppid: int) -> bool:
    """跨平台判断父进程是否还活着 —— **只查存在性，绝不发信号**。

    ★493.145 刀1（P0）：**禁用 `os.kill(ppid, 0)`**。
    载荷事实：Windows 上 `CTRL_C_EVENT` 的常量值就是 **0**，CPython 的 `os.kill`
    判断 `sig == CTRL_C_EVENT` 命中后实际执行
    `GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid)` —— **不是查存在性，是给父进程发 Ctrl+C**。
    144 刀3 的原实现正是这个坑：daemon 的 `_watch_parent` 每秒调一次 ⇒
    每秒给主进程发一次 Ctrl+C ⇒ 主进程 `signal_handler` 置 exit_requested ⇒
    启动约 40 秒（眼睛初始化拉起 daemon 后 1 秒）自行退出。

    对端白名单：只改 `os.kill(pid, 0)` 这一型；`os.kill(pid, SIGTERM)` 语义正常，不动。
    """
    if ppid <= 0:
        return True
    try:
        import psutil
        return bool(psutil.pid_exists(ppid))
    except Exception as _e:
        silent_exc(_e, where="sensory_bridge_daemon::_parent_alive.psutil", level="debug")
        # psutil 不可用 ⇒ **保守返回 True**（不自杀）；绝不退回 os.kill
        return True


def _watch_parent(ppid: int) -> None:
    while True:
        time.sleep(1.0)
        if not _parent_alive(ppid):
            os._exit(0)


# ★493.414 刀3：/speak 单飞（已有 speak 执行时新请求立即 busy，不排队叠加 SAPI）。
_M493414_SPEAK_LOCK = threading.Lock()
_M493414_SPEAK_BUSY = False


def _m493414_acquire_speak() -> bool:
    global _M493414_SPEAK_BUSY
    with _M493414_SPEAK_LOCK:
        if _M493414_SPEAK_BUSY:
            return False
        _M493414_SPEAK_BUSY = True
        return True


def _m493414_release_speak() -> None:
    global _M493414_SPEAK_BUSY
    with _M493414_SPEAK_LOCK:
        _M493414_SPEAK_BUSY = False


class _Handler(BaseHTTPRequestHandler):
    server_version = "SensoryBridgeDaemon/493.144"

    def _send(self, obj: dict, code: int = 200) -> None:
        _body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(_body)))
        self.end_headers()
        self.wfile.write(_body)

    def _body(self) -> dict:
        try:
            _n = int(self.headers.get("Content-Length") or 0)
            _raw = self.rfile.read(_n) if _n > 0 else b"{}"
            _d = json.loads(_raw.decode("utf-8") or "{}")
            return _d if isinstance(_d, dict) else {}
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge_daemon::_body", level="debug")
            return {}

    def log_message(self, fmt, *args):   # 不往 stderr 刷访问日志
        return

    def do_GET(self):
        try:
            if self.path.split("?")[0] == "/ping":
                return self._send({"ok": True, "ready": True})
            if self.path.split("?")[0] == "/caps":
                # ★返工1：短命子进程跑 caps，**不在常驻进程内**碰 cv2/sounddevice/pyttsx3
                return self._send(_caps_in_subprocess() or {"ok": False})
            return self._send({"ok": False, "error": "not found"}, 404)
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge_daemon::do_GET", level="warning")
            return self._send({"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}"}, 500)

    def do_POST(self):
        _path = self.path.split("?")[0]
        _d = self._body()
        try:
            if _path == "/look":
                return self._send(_sb.cmd_look(_d.get("save")) or {"ok": False})
            if _path == "/listen":
                return self._send(_sb.cmd_listen(float(_d.get("seconds") or 5.0)) or {"ok": False})
            if _path == "/speak":
                # ★493.414 刀3：单飞保护；已有朗读在执行时立即 busy，不叠加 SAPI。
                if not _m493414_acquire_speak():
                    try:
                        sys.stderr.write("[493.414] daemon speak busy: 已有朗读在执行，拒绝叠加\n")
                        sys.stderr.flush()
                    except Exception as _e_log:
                        silent_exc(_e_log, where="sensory_bridge_daemon::speak.busy_log",
                                   level="debug")
                    return self._send({"ok": False, "error": "busy", "cmd": "speak",
                                       "ts": time.time()})
                try:
                    _r = _sb.cmd_speak(str(_d.get("text") or "")) or {"ok": False}
                finally:
                    _m493414_release_speak()
                return self._send(_r)
            return self._send({"ok": False, "error": "not found"}, 404)
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge_daemon::do_POST", level="warning")
            return self._send({"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}"}, 500)


def _serve() -> int:
    _ppid = int(os.environ.get("PULSE_SIDECAR_PPID") or 0)
    _srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    _port = int(_srv.server_address[1])

    # 握手：一行 JSON 到 stdout，随后不再使用管道
    sys.stdout.write(json.dumps({
        "ok": True, "ready": True, "port": _port,
        "python": "%d.%d.%d" % sys.version_info[:3],
    }, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    if _ppid > 0:
        threading.Thread(target=_watch_parent, args=(_ppid,), daemon=True).start()

    try:
        _srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt as _e_ki:
        silent_exc(_e_ki, where="sensory_bridge_daemon::_serve.ki", level="debug")
    finally:
        try:
            _srv.server_close()
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge_daemon::close", level="debug")
    return 0


def _selftest() -> int:
    try:
        _caps = _sb.cmd_caps() or {}
        print(json.dumps({"ok": bool(_caps.get("ok")), "caps": _caps},
                         ensure_ascii=False))
        return 0 if _caps.get("ok") else 1
    except Exception as _e:
        silent_exc(_e, where="sensory_bridge_daemon::selftest", level="error")
        print(json.dumps({"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}"},
                         ensure_ascii=False))
        return 1


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return _selftest()
    return _serve()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
