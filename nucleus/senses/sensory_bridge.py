# -*- coding: utf-8 -*-
"""感官桥客户端（★477批，3.14t 主进程侧）。

主进程跑 3.14t（自由线程 / GIL disabled），`cv2` / `sounddevice`(PortAudio) /
`pyttsx3`(COM) 这些 C 扩展在此会**原生崩溃**（0xC0000005）。本模块把「眼睛/嘴巴/耳朵」
的脏活转交给 **Python 3.12 sidecar**（`tools/senses/sensory_bridge.py`），主进程只做
子进程 + JSON 通信，保持纯 Python、不碰任何会崩的原生库。

对外接口（**全部 graceful**：任何失败都返回 `{"ok": False, ...}`，绝不抛异常给调用方）：
  caps()              能力自检
  look(save=None)     拍一帧：亮度 / 人脸数 / 尺寸 / 一句话描述
  listen(seconds=5)   录音 → Vosk 中文识别 → 文本
  speak(text)         pyttsx3(SAPI) 朗读
  selftest()          caps + look

灰度：`config.ENABLE_SENSORY_BRIDGE=False` 时所有接口直接返回 `{"ok": False,
"error": "disabled"}`（零副作用回退）。
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_logger = get_module_logger("SensoryBridge")

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ★493.295 刀3：读超时计数（只增，供运维/测试观测；不参与任何判定）
_M295_READ_TIMEOUTS = 0


def _m295_read_timeout() -> float:
    """493.295 刀3：握手读超时（env 覆盖 > config > 默认 5.0 秒）。"""
    _env = os.environ.get("SENSORY_BRIDGE_READ_TIMEOUT")
    if _env:
        try:
            return max(0.5, float(_env))
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="sensory_bridge::_m295_read_timeout[env]", level="debug")
    try:
        return max(0.5, float(_cfg("SENSORY_BRIDGE_READ_TIMEOUT", 5.0)))
    except (TypeError, ValueError) as _e2:
        silent_exc(_e2, where="sensory_bridge::_m295_read_timeout[cfg]", level="debug")
        return 5.0


class _M295StdoutReader:
    """493.295 刀3：带超时的 stdout 行读取器（daemon 线程 + queue，只起一次）。

    原实现直接 `stdout.readline()`：子进程不吐数据时**永久阻塞**，把调用线程挂死。
    这里用一条 daemon 线程循环 readline 塞队列，主路径 `queue.get(timeout)`；
    超时返回空串、不杀进程（可能只是慢），并累计 `_M295_READ_TIMEOUTS`。
    """

    def __init__(self, stream, cmd: str = "") -> None:
        self._stream = stream
        self._cmd = cmd
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._pump, name="m295-sensory-reader", daemon=True)

    def start(self) -> "_M295StdoutReader":
        self._thread.start()
        return self

    def _pump(self) -> None:
        try:
            for _line in iter(self._stream.readline, ""):
                self._q.put(_line)
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge::_M295StdoutReader._pump", level="debug")
        finally:
            self._q.put("")          # 流结束哨兵：后续 readline 立即返回空串

    def readline(self, timeout: float) -> str:
        global _M295_READ_TIMEOUTS
        try:
            return self._q.get(timeout=max(0.1, float(timeout)))
        except queue.Empty:
            _M295_READ_TIMEOUTS += 1
            _logger.warning("[493.295] 感官桥读超时 %.1fs cmd=%s (进程未杀，等待下一轮)",
                            float(timeout), self._cmd or "-")
            return ""



def _script_path() -> str:
    return os.path.join(_PROJECT_ROOT, "tools", "senses", "sensory_bridge.py")


def _cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:
        silent_exc(_e, where="nucleus.senses.sensory_bridge::_cfg", level="debug")
        return default


def enabled() -> bool:
    """感官桥总开关（默认开；`PULSE_SENSORY_BRIDGE=0` 可关）。"""
    return bool(_cfg("ENABLE_SENSORY_BRIDGE", True))


def bridge_python() -> str:
    """3.12 解释器路径（sidecar 必须用它跑）。"""
    return str(_cfg("SENSORY_BRIDGE_PYTHON", "") or "")


# ------------------------------------------------------------------ ★493.414 刀1/刀2：speak 短播报与短超时
_M493414_SPEAK_MAX_CHARS_DEFAULT = 120
_M493414_SPEAK_TIMEOUT_DEFAULT = 10.0


def _m493414_is_timeout(exc: BaseException) -> bool:
    """493.414 刀2：区分「/speak 请求超时」与「daemon 不可达/其他异常」。"""
    if isinstance(exc, TimeoutError):
        return True
    _reason = getattr(exc, "reason", None)
    if isinstance(_reason, TimeoutError):
        return True
    return "timed out" in str(exc).lower()


def _m493414_speak_max_chars() -> int:
    """493.414 刀1：实际送 SAPI 的最大字数（env > config > 默认 120，范围 1..500）。"""
    _env = (os.environ.get("SENSORY_BRIDGE_SPEAK_MAX_CHARS")
            or os.environ.get("PULSE_SENSORY_BRIDGE_SPEAK_MAX_CHARS"))
    if _env:
        try:
            return max(1, min(500, int(float(_env))))
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="sensory_bridge::_m493414_speak_max_chars[env]", level="debug")
    try:
        return max(1, min(500, int(_cfg("SENSORY_BRIDGE_SPEAK_MAX_CHARS",
                                        _M493414_SPEAK_MAX_CHARS_DEFAULT))))
    except (TypeError, ValueError) as _e2:
        silent_exc(_e2, where="sensory_bridge::_m493414_speak_max_chars[cfg]", level="debug")
        return _M493414_SPEAK_MAX_CHARS_DEFAULT


def _m493414_speak_timeout() -> float:
    """493.414 刀2：speak 专用短超时（env > config > 默认 10s，范围 0.1..60s）。"""
    _env = (os.environ.get("SENSORY_BRIDGE_SPEAK_TIMEOUT")
            or os.environ.get("PULSE_SENSORY_BRIDGE_SPEAK_TIMEOUT"))
    if _env:
        try:
            return max(0.1, min(60.0, float(_env)))
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="sensory_bridge::_m493414_speak_timeout[env]", level="debug")
    try:
        return max(0.1, min(60.0, float(_cfg("SENSORY_BRIDGE_SPEAK_TIMEOUT",
                                             _M493414_SPEAK_TIMEOUT_DEFAULT))))
    except (TypeError, ValueError) as _e2:
        silent_exc(_e2, where="sensory_bridge::_m493414_speak_timeout[cfg]", level="debug")
        return _M493414_SPEAK_TIMEOUT_DEFAULT


def _m493414_default_timeout(cmd: str) -> float:
    """493.414 刀2：speak 用短超时；其余命令保持 SENSORY_BRIDGE_TIMEOUT 既有语义。"""
    if cmd == "speak":
        return _m493414_speak_timeout()
    return float(_cfg("SENSORY_BRIDGE_TIMEOUT", 30.0))


def _m493414_effective_timeout(cmd: str, timeout: float) -> float:
    """493.414 刀2：speak 允许短到 0.1s；其他命令保留 max(5.0, timeout) 旧下限。"""
    _t = float(timeout)
    if cmd == "speak":
        return max(0.1, _t)
    return max(5.0, _t)


def _m493414_port_reachable(port: int, eff_timeout: float) -> bool:
    """493.414 刀2：超时后轻量探测 daemon 端口是否在监听（区分请求超时 vs 不可达）。

    Windows 上连接未监听端口也可能抛 `URLError(TimeoutError)`，单看异常类型无法区分；
    这里用独立短 TCP 连接探测：连得上 ⇒ daemon 可连接（请求超时，禁止二次 spawn）；
    连不上 ⇒ daemon 不可达（允许按需 spawn 一次）。
    """
    if int(port) <= 0:
        return False
    _probe_to = min(0.25, max(0.05, float(eff_timeout) * 0.25))
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=_probe_to):
            return True
    except OSError as _e:
        _logger.debug("[493.414] daemon 端口可达性探测失败 port=%s: %s", port, type(_e).__name__)
        return False


# ------------------------------------------------------------------ ★493.144 刀3：常驻客户端
_DAEMON_LOCK = threading.Lock()
_DAEMON = None
_DAEMON_MAX_RESTART = 5          # 起不来超过 N 次就不再重试（防每次调用都卡在 spawn 上）
_DAEMON_FAIL_LIMIT = 3           # 连续 HTTP 失败 N 次 ⇒ available=False，全量回退按需 spawn


class _SensoryDaemon:
    """感官桥常驻客户端（localhost HTTP）。

    骨架照抄 `nucleus/semantic/bridge_encoder.py` 的 BridgeEncoder：
    懒启动 / 握手读端口 / `_MAX_RESTART` / `_FAIL_LIMIT` / stderr 落文件 / 禁代理 / 环回校验 /
    `PULSE_SIDECAR_PPID` 传父 PID（sidecar 自杀防孤儿）。
    """

    def __init__(self) -> None:
        self._proc = None
        self._port = 0
        self._fails = 0
        self._restarts = 0
        self._err_fh = None
        self._reader = None
        self._lock = threading.Lock()

    # ---- 生命周期 ----
    def available(self) -> bool:
        return self._proc is not None and self._port > 0 and self._fails < _DAEMON_FAIL_LIMIT

    def _spawn(self, handshake_timeout: float | None = None) -> bool:
        _py = bridge_python()
        _script = os.path.join(_PROJECT_ROOT, "tools", "senses", "sensory_bridge_daemon.py")
        if not _py or not os.path.isfile(_py) or not os.path.isfile(_script):
            return False
        try:
            _err_path = os.path.join(_PROJECT_ROOT, "logs", "sensory_daemon.err.log")
            os.makedirs(os.path.dirname(_err_path), exist_ok=True)
            self._err_fh = open(_err_path, "a", encoding="utf-8", errors="replace")
            _env = dict(os.environ)
            _env["PULSE_SIDECAR_PPID"] = str(os.getpid())
            self._proc = subprocess.Popen(
                [_py, _script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self._err_fh, text=True, encoding="utf-8", errors="replace",
                env=_env, cwd=_PROJECT_ROOT,
            )
            _line = ""
            # ★493.295 刀3：readline 加读超时（线程+队列，不杀进程）
            _rd_to = _m295_read_timeout()
            if handshake_timeout is not None:
                # ★493.414 刀2：speak 的 daemon 握手也受短超时约束
                _rd_to = min(_rd_to, max(0.1, float(handshake_timeout)))
            try:
                self._reader = _M295StdoutReader(self._proc.stdout, cmd="spawn").start()
                _line = (self._reader.readline(_rd_to) or "").strip()
            except Exception as _e_rd:
                silent_exc(_e_rd, where="sensory_bridge::_SensoryDaemon._spawn readline",
                           level="debug")
                _line = ""
            if not _line:
                # 读超时/流结束：不杀进程（可能是慢而不是死），交给 PPID 看门狗；
                #   本次判定失败，下次调用再重试 spawn。
                self._proc = None
                self._port = 0
                self._reader = None
                return False
            _d = json.loads(_line) if _line.startswith("{") else {}
            if not _d.get("ready") or not _d.get("port"):
                self._kill()
                return False
            self._port = int(_d["port"])
            self._fails = 0
            self._restarts += 1
            return True
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge::_SensoryDaemon._spawn", level="debug")
            self._kill()
            return False

    def _kill(self, wait_timeout: float = 3.0, async_reap: bool = False) -> None:
        if async_reap:
            # ★493.414补正 B1：熔断清理不阻塞本次 speak 返回；terminate 同步，wait/kill 后台收尾
            _proc = self._proc
            _fh = self._err_fh
            self._proc = None
            self._port = 0
            self._err_fh = None
            try:
                if _proc is not None:
                    _proc.terminate()
            except Exception as _e:
                silent_exc(_e, where="sensory_bridge::daemon.kill_async", level="debug")

            def _reap():
                try:
                    if _proc is not None:
                        try:
                            _proc.wait(timeout=max(0.05, float(wait_timeout)))
                        except Exception as _e_w:
                            silent_exc(_e_w, where="sensory_bridge::daemon.wait_async",
                                       level="debug")
                            try:
                                _proc.kill()
                            except Exception as _e_k:
                                silent_exc(_e_k, where="sensory_bridge::daemon.kill_async2",
                                           level="debug")
                except Exception as _e_r:
                    silent_exc(_e_r, where="sensory_bridge::daemon.reap_async", level="debug")
                finally:
                    try:
                        if _fh is not None:
                            _fh.close()
                    except Exception as _e2:
                        silent_exc(_e2, where="sensory_bridge::daemon.close_log_async",
                                   level="debug")

            threading.Thread(target=_reap, name="m493414-daemon-reap", daemon=True).start()
            return
        try:
            if self._proc is not None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=max(0.05, float(wait_timeout)))
                except Exception as _e_w:
                    silent_exc(_e_w, where="sensory_bridge::daemon.wait", level="debug")
                    self._proc.kill()
        except Exception as _e:
            silent_exc(_e, where="sensory_bridge::daemon.kill", level="debug")
        finally:
            self._proc = None
            self._port = 0
            try:
                if self._err_fh is not None:
                    self._err_fh.close()
            except Exception as _e2:
                silent_exc(_e2, where="sensory_bridge::daemon.close_log", level="debug")
            self._err_fh = None

    # ---- 调用 ----
    def call(self, cmd: str, kwargs: dict, timeout: float) -> dict | None:
        """成功返回 dict；不可用/失败返回 None（由 run() 回退按需 spawn）。

        ★493.414 刀3：HTTP 请求不持全局 `_lock`（只在取端口/更新 _fails/_restarts/
        熔断时短持锁），慢 `/speak` 不再阻塞 caps/look/listen。
        ★493.414 刀2：daemon 可连接但 `/speak` 请求超时 ⇒ 返回结构化 timeout，
        不再返回 None（阻止 run() 回退二次 spawn）。
        """
        if cmd == "selftest":
            return None
        _eff_to = _m493414_effective_timeout(cmd, timeout)
        with self._lock:
            if not self.available():
                _sp_ok = self._spawn(_eff_to) if cmd == "speak" else self._spawn()
                if not _sp_ok:
                    self._fails = _DAEMON_FAIL_LIMIT
                    return None
            if self._restarts > _DAEMON_MAX_RESTART and not self.available():
                return None
            _port = int(self._port)
        if _port <= 0:
            return None
        try:
            _base = f"http://127.0.0.1:{_port}"
            if cmd == "caps":
                _req = urllib.request.Request(_base + "/caps", method="GET")
                _body = None
            elif cmd in ("look", "listen", "speak"):
                _payload = {}
                if cmd == "look":
                    _payload = {"save": kwargs.get("save")}
                elif cmd == "listen":
                    _payload = {"seconds": kwargs.get("seconds") or 5.0}
                else:
                    _payload = {"text": kwargs.get("text") or ""}
                _body = json.dumps(_payload, ensure_ascii=False).encode("utf-8")
                _req = urllib.request.Request(_base + "/" + cmd, data=_body,
                                              method="POST",
                                              headers={"Content-Type": "application/json"})
            else:
                return None
            _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with _opener.open(_req, timeout=_eff_to) as _resp:
                _d = json.loads(_resp.read().decode("utf-8") or "{}")
            if not isinstance(_d, dict):
                return None
            _d.setdefault("cmd", cmd)
            _d.setdefault("transport", "daemon")
            with self._lock:
                self._fails = 0
            if cmd == "speak" and not _d.get("ok") and _d.get("error") == "busy":
                _logger.warning("[493.414] 感官桥 speak 忙碌(busy): 服务端已有朗读，拒绝叠加")
            return _d
        except BaseException as _e:
            # ★493.144 返工2（P0）：daemon 崩后连接重置，3.14t 下 urllib 可能抛
            #   KeyboardInterrupt（BaseException）—— 原来的 except Exception 漏掉它，
            #   异常会传播到调用方。这里必须**绝不向上抛**（失败统一 return None 回退）。
            _is_timeout = _m493414_is_timeout(_e)
            # ★493.414补正 B1：先判定「speak 请求超时且当时端口可达」，再累加 _fails/熔断清理；
            #   否则 _fails 达阈值时 _kill() 先关端口会把可达性探测变成 False，误回退二次 spawn。
            _speak_req_timeout = (
                cmd == "speak" and _is_timeout
                and _m493414_port_reachable(_port, _eff_to)
            )
            _tripped = False
            with self._lock:
                self._fails += 1
                if self._fails >= _DAEMON_FAIL_LIMIT:
                    _tripped = True
                    if cmd == "speak" and _is_timeout:
                        # 结论已确定后的清理不得拉长本次 speak 墙钟
                        self._kill(wait_timeout=min(0.2, max(0.05, _eff_to * 0.25)),
                                   async_reap=True)
                    else:
                        self._kill()
            if _speak_req_timeout:
                _logger.warning(
                    "[493.414] 感官桥 speak 请求超时 %.1fs（daemon 可连接，快速失败，不再二次 spawn%s）",
                    _eff_to, "；已触发熔断清理" if _tripped else "")
                return {"ok": False, "error": "timeout", "cmd": "speak",
                        "transport": "daemon", "seconds": round(_eff_to, 2),
                        "ts": time.time()}
            if cmd == "speak" and _is_timeout:
                _logger.warning(
                    "[493.414] 感官桥 speak 不可达 %.1fs（daemon 端口未监听，允许按需 spawn 一次）",
                    _eff_to)
                return None
            silent_exc(_e, where="sensory_bridge::daemon.call", level="debug")
            if cmd == "speak":
                _logger.warning("[493.414] 感官桥 speak 调用失败 %s（非请求超时，可回退按需 spawn）",
                                type(_e).__name__)
            return None


def _daemon_call(cmd: str, timeout: float | None, **kwargs) -> dict | None:
    """取全局 daemon 并调用（懒建单例）。失败返回 None ⇒ run() 走按需 spawn 回退。"""
    global _DAEMON
    try:
        if not enabled() or cmd == "selftest":
            return None
        with _DAEMON_LOCK:
            if _DAEMON is None:
                _DAEMON = _SensoryDaemon()
        _to = float(timeout if timeout is not None else _m493414_default_timeout(cmd))
        return _DAEMON.call(cmd, kwargs, _to)
    except Exception as _e:
        silent_exc(_e, where="sensory_bridge::_daemon_call", level="debug")
        return None


def daemon_stats() -> dict:
    """★493.144 刀3：常驻客户端状态（运维/测试用，不影响任何调用路径）。"""
    _d = _DAEMON
    if _d is None:
        return {"inited": False}
    return {"inited": True, "available": _d.available(), "port": _d._port,
            "fails": _d._fails, "restarts": _d._restarts}


def run(cmd: str, timeout: float | None = None, **kwargs) -> dict:
    """调用 sidecar 一次，返回解析后的 JSON dict。

    参数：
      cmd: caps / look / listen / speak / selftest
      kwargs: 透传为 `--key value`（None/False 跳过；True 只带 flag）
    """
    if not enabled():
        return {"ok": False, "error": "disabled"}
    _to = float(timeout if timeout is not None else _m493414_default_timeout(cmd))
    _t_start = time.time()
    # ★493.144 刀3：优先常驻 HTTP；不可用/失败 ⇒ 回退下方按需 spawn（双轨保底）
    _d = _daemon_call(cmd, _to, **kwargs)
    if _d is not None:
        return _d
    _py = bridge_python()
    _script = _script_path()
    if not _py or not os.path.isfile(_py):
        return {"ok": False, "error": f"bridge_python_missing: {_py}"}
    if not os.path.isfile(_script):
        return {"ok": False, "error": f"bridge_script_missing: {_script}"}

    _argv = [_py, _script, "--cmd", str(cmd)]
    for _k, _v in (kwargs or {}).items():
        if _v is None or _v is False:
            continue
        _flag = "--" + str(_k).replace("_", "-")
        if _v is True:
            _argv.append(_flag)
        else:
            _argv.extend([_flag, str(_v)])

    _run_to = _m493414_effective_timeout(cmd, _to)
    if cmd == "speak":
        # ★493.414 刀2：daemon 尝试 + 按需 spawn 共用同一短超时预算（最坏 = 短超时 + 小余量）
        _remain = _to - (time.time() - _t_start)
        _run_to = max(0.1, min(_run_to, _remain))
    _t0 = time.time()
    try:
        _cp = subprocess.run(_argv, capture_output=True, text=True, check=False,
                             timeout=_run_to, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as _e:
        if cmd == "speak":
            _logger.warning(
                "[493.414] 感官桥 speak 按需 spawn 超时 %.1fs（短超时，不二次 spawn）", _run_to)
            silent_exc(_e, where="nucleus.senses.sensory_bridge::run speak timeout",
                       level="debug")
            return {"ok": False, "error": "timeout", "cmd": cmd,
                    "seconds": round(time.time() - _t0, 2),
                    "timeout": round(_run_to, 2)}
        silent_exc(_e, where="nucleus.senses.sensory_bridge::run timeout"
                       "（桥解释器=312 设计如此：主进程 314t 无桥依赖）", level="debug")
        return {"ok": False, "error": "timeout", "cmd": cmd,
                "seconds": round(time.time() - _t0, 2)}
    except Exception as _e:
        silent_exc(_e, where="nucleus.senses.sensory_bridge::run spawn", level="debug")
        return {"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}",
                "cmd": cmd, "seconds": round(time.time() - _t0, 2)}

    # 从 stdout 里取最后一行 JSON（原生库可能往 stdout 打杂讯）
    _lines = (_cp.stdout or "").strip().splitlines()
    for _ln in reversed(_lines):
        _s = _ln.strip()
        if _s.startswith("{"):
            try:
                _d = json.loads(_s)
                if isinstance(_d, dict):
                    _d.setdefault("cmd", cmd)
                    return _d
            except Exception as _e:
                silent_exc(_e, where="nucleus.senses.sensory_bridge::run parse",
                           level="debug")
    _tail = ((_cp.stderr or "").strip() or (_cp.stdout or "").strip())[-200:]
    # ★493.89 刀2：**stderr 落盘**（单次截断 4KB，文件滚动 1MB）——
    #   原来只把 stderr 尾巴 200 字塞进返回值，进程一退就没了，无法事后定位原生崩溃。
    try:
        if _cp.stderr:
            _m49389_dump_stderr(cmd, str(_cp.stderr))
        # ★493.96 刀6（H2S-10）：**stdout 也落盘**（改前只有 stderr）。
        #   `sensory_bridge` 用 `subprocess.run(capture_output=True)` ⇒ 不会
        #   阻塞（会读完），但**崩溃时 stdout 里的原生库杂讯会丢**。
        #   落到同一有界文件的 `[stdout]` 段（复用 4KB/次 + 1MB 滚动）。
        if _cp.stdout:
            try:
                _m49389_dump_stderr(cmd + " [stdout]", str(_cp.stdout))
            except Exception as _e_d96b:  # noqa: BLE001
                silent_exc(_e_d96b,
                           where="sensory_bridge::run.dump_stdout",
                           level="debug")
    except Exception as _e_d:  # noqa: BLE001
        silent_exc(_e_d, where="sensory_bridge::run.dump_stderr", level="debug")
    return {"ok": False, "error": "no_json_output", "cmd": cmd,
            "rc": int(_cp.returncode or 0), "tail": _tail,
            "seconds": round(time.time() - _t0, 2),
            "ts": time.time()}


def _m49389_dump_stderr(cmd: str, text: str) -> None:
    """★493.89 刀2：把 sidecar stderr 追加到 `data/monitor/sensory_bridge_err.log`。

    单次最多写 4KB（防爆）；文件超 1MB 时截断保留后半（粗滚动，够定位用）。
    """
    import os as _os
    _root = _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__))))
    _p = _os.path.join(_root, "data", "monitor", "sensory_bridge_err.log")
    _os.makedirs(_os.path.dirname(_p), exist_ok=True)
    _body = (text or "")[:4096]
    with open(_p, "a", encoding="utf-8", errors="replace") as _f:
        _f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} cmd={cmd} =====\n")
        _f.write(_body)
    try:
        _sz = _os.path.getsize(_p)
        if _sz > 1024 * 1024:
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _all = _f.read()
            with open(_p, "w", encoding="utf-8") as _f:
                _f.write(_all[-512 * 1024:])
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="sensory_bridge::_m49389_dump_stderr.trim", level="debug")


# ------------------------------------------------------------------ 便捷封装
def caps() -> dict:
    return run("caps", timeout=20.0)


def look(save: str | None = None) -> dict:
    return run("look", timeout=25.0, save=save)


def listen(seconds: float = 5.0) -> dict:
    return run("listen", timeout=float(seconds) + 25.0, seconds=seconds)


def speak(text: str) -> dict:
    """★493.414 刀1/刀2：短上限 + 专用短超时；返回 truncated/original_chars。"""
    _t = (text or "").strip()
    if not _t:
        return {"ok": False, "error": "empty_text"}
    _orig = len(_t)
    _limit = _m493414_speak_max_chars()
    _say = _t if _orig <= _limit else _t[:_limit]
    _to = _m493414_speak_timeout()
    _res = run("speak", timeout=_to, text=_say)
    if not isinstance(_res, dict):
        _res = {"ok": False, "error": "invalid_result"}
    _res["cmd"] = "speak"
    _chars = _res.get("chars")
    if not isinstance(_chars, int) or _chars < 0:
        _chars = len(_say)
        _res["chars"] = _chars
    _side_orig = _res.get("original_chars")
    _side_trunc = bool(_res.get("truncated"))
    if isinstance(_side_orig, int) and _side_orig > _chars:
        _side_trunc = True
    if _orig > _chars or _side_trunc:
        _res["original_chars"] = max(
            _orig, (_side_orig if isinstance(_side_orig, int) else 0))
        _res["truncated"] = True
        _logger.info("[493.414] speak 文本截断: original_chars=%d chars=%d limit=%d",
                     _res["original_chars"], _chars, _limit)
    else:
        _res.setdefault("original_chars", _orig)
        _res.setdefault("truncated", False)
    return _res


def selftest() -> dict:
    return run("selftest", timeout=40.0)
