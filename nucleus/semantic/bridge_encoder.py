"""★479：语义桥客户端（3.14t 侧）—— 把 3.12 sidecar 伪装成 fastembed 的 `TextEmbedding`。

## 用法（在 VectorEncoder 里就一行）

::

    from nucleus.semantic.bridge_encoder import get_bridge
    _b = get_bridge(cache_dir="data/models")
    if _b is not None and _b.available:
        self._model = _b        # 鸭子类型：.embed(texts, batch_size=N)
        self._state = "ready"

`BridgeEncoder.embed()` 与 fastembed 的签名/返回**同构**（`list[list[float]]`），
所以 `VectorEncoder.encode()` 连一行都不用改 —— 维度校验、L2 归一化、
批量大小全部照旧生效。这是本模块刻意追求的最小侵入。

## 为什么走子进程 + HTTP（★两次踩坑后的最终形态）

3.14t 是自由线程构建，`fastembed`/`onnxruntime` 没有 cp314t wheel；
而 3.12 里模型与 ONNX 齐备，实测编码 0.004s、维度 512、
与存量向量库（14899×512）最高相似 0.6525 ⇒ 同一语义空间，无需重建。

**第一版用长驻 stdin/stdout 管道，在 3.14t 下不可靠**：
  · 主进程退出时 `Popen.__del__` 报 `OSError: [WinError 6] 句柄无效`；
  · 生产里 sidecar 崩后再起不来，`VectorEncoder` 持续拿到空向量
    ⇒ 刷 `维度异常: 期望 (200,512)，实际 (0,)`（实测 45 条）。
  · 而且 `readline()` 是阻塞的，sidecar 卡住会把调用线程一起挂死。

现在：**管道只用于一次性握手（读端口号）**，之后全走
`http://127.0.0.1:<port>/embed`。HTTP 天然支持超时、不受句柄失效影响、
进程死了立刻 `URLError` 可重启。

## 可靠性（每条都对应一次真实故障）

  · 懒启动：首次 `embed()` 才 spawn，失败不拖慢框架启动；
  · **超时**：`urlopen(timeout=30)`，绝不无限阻塞；
  · **stderr 落文件**（`logs/encoder_sidecar.err.log`）：不 PIPE，避免缓冲区
    撑满导致 sidecar 阻塞；失败时把末几行贴进日志，不再是诊断盲区；
  · **显式禁用代理**：localhost 绝不能走系统代理（fastembed 就是被代理 502 拖死的）；
  · 保活：进程死了下次调用自动重启（`_MAX_RESTART=5`）；
  · 连续失败 ≥3 次 ⇒ `available=False`，本次运行内放弃桥，回落关键词通道；
  · 所有异常吞掉并 `silent_exc`，**绝不向上抛**（语义降级不该影响主链路）。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from nucleus._silent_except import silent_exc

# ★A72：主进程必须知道"嘴被换了"。旧实现 sidecar 重建全程静默，
#   日志里查不到任何痕迹（实测 13:25 那次重建主进程零记录）。
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("语义桥")

_DEFAULT_SCRIPT = os.path.join("tools", "semantic", "encoder_sidecar.py")
_DEFAULT_ERR_LOG = os.path.join("logs", "encoder_sidecar.err.log")
_DEFAULT_SPAWN_TIMEOUT = 30.0  # ★493.374 刀1：3.12 冷导入 numpy+ort+fastembed 约 7~10s，10s 不足
_SPAWN_TIMEOUT_ENV = "PULSE_SEMANTIC_BRIDGE_SPAWN_TIMEOUT"
_EXPECT_DIM = 512
_MAX_RESTART = 5
_FAIL_LIMIT = 3

# ★493.167 刀2：sidecar 的 port 文件（与 `tools/semantic/encoder_sidecar.py` 同一路径约定）。
# ★493.351 刀1：父进程与 sidecar 同源（PULSE_SIDECAR_PORT_DIR）
_PORT_DIR = (os.environ.get("PULSE_SIDECAR_PORT_DIR")
             or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
                 os.path.abspath(__file__)))), "data", "semantic"))
_PORT_FILE = os.path.join(_PORT_DIR, "sidecar_port.json")
_PORT_TTL_SEC = 120

_lock = threading.RLock()
# 用字符串注解：类还没定义，避免任何运行时求值风险
_singleton: BridgeEncoder | None = None

# localhost 必须绕过系统代理（否则可能被代理拦成 502）
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _cfg(name: str, default: Any) -> Any:
    try:
        import config as _c
        return getattr(_c, name, default)
    except (ImportError, AttributeError) as _e:
        silent_exc(_e, where=f"bridge_encoder::_cfg({name})", level="debug")
        return default


def _is_child_process() -> bool:
    """★493.349B 刀2：multiprocessing 子进程（spawn 后 parent_process 非 None）。"""
    try:
        import multiprocessing as _mp
        return _mp.parent_process() is not None
    except Exception as _e:
        silent_exc(_e, "bridge_encoder._is_child_process", level="debug")
        return False


class BridgeEncoder:
    """把 3.12 编码 sidecar 包成 fastembed 风格的对象（HTTP 传输）。"""

    def __init__(self, python_exe: str | None = None, script: str | None = None,
                 timeout: float = 30.0, err_log: str | None = None,
                 port_file: str | None = None, spawn_timeout: float | None = None):
        # ★493.295 刀4：解释器由 config 探测（env → 现存 3.12 → sys.executable），
        #   这里必须保留 312（主进程 314t 无 fastembed，493.132 刀5 设计说明）。
        self._py = str(python_exe or _cfg("SEMANTIC_BRIDGE_PYTHON", "") or "")
        if not self._py:
            raise RuntimeError(
                "BridgeEncoder: SEMANTIC_BRIDGE_PYTHON 为空（config 探测未给出可用解释器）")
        self._script = str(script or _cfg("SEMANTIC_BRIDGE_SCRIPT", _DEFAULT_SCRIPT))
        self._timeout = float(timeout)
        self._err_log = str(err_log or _cfg("SEMANTIC_BRIDGE_ERR_LOG", _DEFAULT_ERR_LOG))
        # ★493.167：握手文件路径与等待上限（单测注入临时路径/短超时）
        self._port_file = str(port_file or _PORT_FILE)
        # ★493.374 刀1：显式传参优先；否则 env（有限且>0）→ 默认 30s；非法值告警不抛
        if spawn_timeout is not None:
            self._spawn_timeout = float(spawn_timeout)
        else:
            _raw_to = os.environ.get(_SPAWN_TIMEOUT_ENV)
            if _raw_to is None or not str(_raw_to).strip():
                self._spawn_timeout = _DEFAULT_SPAWN_TIMEOUT
            else:
                try:
                    import math as _math374
                    _v_to = float(str(_raw_to).strip())
                    if not _math374.isfinite(_v_to) or _v_to <= 0:
                        raise ValueError(f"invalid spawn timeout: {_raw_to!r}")
                    self._spawn_timeout = _v_to
                except Exception as _e374to:
                    _module_logger.warning(
                        "[493.374] 非法 %s=%r，回落默认 %.1fs: %s",
                        _SPAWN_TIMEOUT_ENV, _raw_to, _DEFAULT_SPAWN_TIMEOUT, _e374to)
                    self._spawn_timeout = _DEFAULT_SPAWN_TIMEOUT
        self._err_log_offset = 0
        self._prev_port_ts = 0.0
        self._ping_info: dict = {}
        self._handshake_elapsed = 0.0
        self._proc: subprocess.Popen | None = None
        self._err_fh = None
        self._base = ""
        self._port = 0
        self._ready = False
        self._dim = _EXPECT_DIM
        self._restarts = 0
        self._fails = 0
        self._last_error = ""
        self._state_reason = "未启动"
        self._attached_pid = 0
        self._attached_port = 0

    # ---------------- 生命周期 ----------------
    def _spawn(self) -> bool:
        """启动 sidecar 并**优先 attach 活端口**；sidecar 内禁递归。

        ★493.167 刀2：**不再 `readline()`**。原实现在 stdout 上阻塞读一行握手，
        而 3.14t 父进程持有的管道句柄会失效（sidecar 侧 `flush()` 抛 Errno 22），
        sidecar 若不写 stdout 就永久阻塞。现在 stdout 全部交给 drain，握手走文件。
        **调用方必须已持锁**。
        """
        # ★493.349B 刀2：multiprocessing 子进程禁 spawn（真实派生关系）
        if _is_child_process():
            _module_logger.info("[493.349][A99] 非主进程不起 sidecar，本次降级关键词")
            self._last_error = "multiprocessing 子进程禁 spawn"
            self._state_reason = self._last_error
            return False
        # ★493.349B 刀3：命令行工具显式逃生门（明知自己在干什么）
        if str(os.environ.get("PULSE_ALLOW_SIDECAR_SPAWN", "")) == "1":
            pass
        elif str(os.environ.get("PULSE_MAIN_PROCESS", "")) != "1":
            # ★493.349 刀1(A99d)：非主进程只 attach 不 spawn
            _module_logger.info("[493.349][A99] 非主进程不起 sidecar，本次降级关键词")
            self._last_error = "非主进程禁 spawn（PULSE_MAIN_PROCESS!=1）"
            self._state_reason = self._last_error
            return False
        if str(os.environ.get("PULSE_IN_SIDECAR", "")) == "1":
            # ★493.346 刀4(A74)②：sidecar 内不许再 spawn（旧实现会嵌套 sidecar）
            _module_logger.error("[493.346][sidecar] 禁递归：进程已在 sidecar 内，拒绝 spawn")
            self._last_error = "PULSE_IN_SIDECAR=1 禁递归"
            self._state_reason = self._last_error
            return False
        if not os.path.isfile(self._script):
            self._last_error = f"sidecar 脚本不存在: {self._script}"
            self._state_reason = self._last_error
            return False
        if not os.path.isfile(self._py):
            self._last_error = f"桥解释器不存在: {self._py}"
            self._state_reason = self._last_error
            return False

        _t0 = time.time()
        # ① 启动前只读一次旧 port 文件（仅作判据，**不删他人件**）
        self._prev_port_ts = self._read_port_ts()

        # ★493.374 刀3：记录本次 spawn 前的 stderr 文件偏移（只读不截断）
        try:
            self._err_log_offset = os.path.getsize(self._err_log) if os.path.isfile(self._err_log) else 0
        except OSError as _e374off:
            silent_exc(_e374off, "bridge_encoder._spawn.err_offset", level="debug")
            self._err_log_offset = 0

        # ★stderr 落文件，不 PIPE：①不会撑满缓冲区阻塞 sidecar ②失败时可回读诊断
        try:
            _d = os.path.dirname(self._err_log)
            if _d:
                os.makedirs(_d, exist_ok=True)
            # 长持句柄（要交给 Popen 当 stderr，不能用 with 立即关）⇒ 故意不加 with
            self._err_fh = open(  # noqa: SIM115
                self._err_log, "a", encoding="utf-8", errors="replace")
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::spawn errlog", level="debug")
            self._err_fh = None

        try:
            # ★479：把本进程 PID 传给 sidecar，让它在我们退出后自杀
            #   （否则每次重启留一个 200~400MB 的孤儿，实测累积 699MB）。
            _env = dict(os.environ)
            _env["PULSE_SIDECAR_PPID"] = str(os.getpid())
            _env["PULSE_IN_SIDECAR"] = "1"  # ★493.346 A74：子进程内禁再 spawn
            _env["PULSE_SIDECAR_PORT_FILE"] = str(self._port_file)  # ★493.351 J1
            self._proc = subprocess.Popen(
                [self._py, self._script],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=(self._err_fh or subprocess.DEVNULL),
                env=_env,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::spawn", level="warning")
            self._last_error = f"{type(_e).__name__}: {str(_e)[:150]}"
            self._state_reason = self._last_error
            return False

        # ② ★493.167 刀2：drain **立即**起（采全部 stdout；不再 readline 消费首行）
        try:
            from nucleus import subprocess_drain as _drain96
            _drain96.start_drain(
                getattr(self._proc, "stdout", None),
                "encoder.stdout",
                os.path.join(os.path.dirname(self._err_log),
                             "encoder_sidecar_out.log"))
        except Exception as _e_d96:  # noqa: BLE001
            silent_exc(_e_d96, where="bridge_encoder::spawn.drain", level="debug")

        # ③ 双校验：port 文件（pid + ts + ok/ready）→ `/ping`（ok/dim/pid/instance）
        _h = self._await_port(self._spawn_timeout)
        if _h is None:
            _poll = self._proc.poll() if self._proc is not None else "no-proc"
            self._last_error = f"sidecar 未落 port 文件（poll={_poll}）{self._err_tail()}"
            self._state_reason = "sidecar_handshake_unavailable"
            self._kill()
            return False
        try:
            self._port = int(_h.get("port") or 0)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::spawn port parse", level="warning")
            self._port = 0
        if not self._port:
            self._last_error = f"port 文件缺 port（mode={_h.get('mode')}）"
            self._state_reason = "sidecar_handshake_unavailable"
            self._kill()
            return False
        self._base = f"http://127.0.0.1:{self._port}"
        _p = self._ping(self._base, expect=_h)
        if _p is None:
            self._last_error = ("sidecar /ping 校验失败（ok/dim/pid/instance 不符）"
                                + self._err_tail())
            self._state_reason = "sidecar_handshake_unavailable"
            self._kill()
            return False
        try:
            self._dim = int(_h.get("dim") or _EXPECT_DIM)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::spawn dim parse", level="debug")
            self._dim = _EXPECT_DIM
        self._ping_info = _p
        self._handshake_elapsed = round(time.time() - _t0, 3)
        self._ready = True
        self._state_reason = (f"就绪（model={_h.get('model')}, dim={self._dim}, "
                             f"port={self._port}, load={_h.get('load_cost')}s, "
                             f"handshake={self._handshake_elapsed}s）")
        return True

    def _read_port_file(self) -> dict | None:
        """读 port 文件（不存在/损坏 ⇒ None，不抛）。"""
        try:
            # ★493.349 刀1(A99c)：删 TTL（活 sidecar mtime 会过期，误杀活端口）
            with open(self._port_file, encoding="utf-8") as _f:
                _d = json.load(_f)
            return _d if isinstance(_d, dict) else None
        except (OSError, ValueError, TypeError) as _e:
            silent_exc(_e, where="bridge_encoder::read_port_file", level="debug")
            return None

    def _read_port_ts(self) -> float:
        """只取旧 port 文件的 ts（启动前判陈旧用；不删件）。"""
        _d = self._read_port_file() or {}
        try:
            return float(_d.get("ts") or 0.0)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::read_port_ts", level="debug")
            return 0.0

    def _await_port(self, timeout: float | None = None) -> dict | None:
        """★493.167 刀2：轮询 port 文件，认出**自己 Popen 出来的那个** sidecar。

        认领三条件全满足：`ok and ready` + `int(pid) == self._proc.pid` + `ts` 在 TTL 内。
        每轮先看 `_proc.poll()`：进程已退立即返回 None（不空等满超时）。
        """
        _limit = time.time() + float(self._spawn_timeout if timeout is None else timeout)
        while time.time() < _limit:
            if self._proc is None or self._proc.poll() is not None:
                return None
            _d = self._read_port_file()
            if _d is not None:
                _ok = False
                try:
                    _ok = (bool(_d.get("ok")) and bool(_d.get("ready"))
                           and int(_d.get("pid") or 0) == int(self._proc.pid)
                           and (time.time() - float(_d.get("ts") or 0.0))
                           <= _PORT_TTL_SEC)
                except (TypeError, ValueError) as _e:
                    silent_exc(_e, where="bridge_encoder::await_port 判据",
                               level="debug")
                    _ok = False
                if _ok:
                    return _d
            time.sleep(0.1)
        return None

    def _ping(self, base: str, timeout: float = 3.0,
              expect: dict | None = None) -> dict | None:
        """★493.167 刀2：`GET /ping` 校验；任一不符返回 None（判未通过）。"""
        _url = str(base).rstrip("/") + "/ping"
        try:
            with _OPENER.open(_url, timeout=timeout) as _r:
                _raw = _r.read()
            _d = json.loads(_raw.decode("utf-8", "replace"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError,
                ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::ping", level="warning")
            return None
        if not isinstance(_d, dict) or _d.get("ok") is not True:
            return None
        try:
            if int(_d.get("dim") or 0) != _EXPECT_DIM:
                return None
            if expect is not None:
                if int(_d.get("pid") or 0) != int(expect.get("pid") or 0):
                    return None
                if str(_d.get("instance") or "") != str(expect.get("instance") or ""):
                    return None
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::ping 判据", level="debug")
            return None
        return _d


    def _err_tail(self, lines: int = 3) -> str:
        """回读本次 spawn 之后新增的 stderr 末几行（不吃陈旧尾部；失败也不抛）。"""
        try:
            if not os.path.isfile(self._err_log):
                return ""
            _size = os.path.getsize(self._err_log)
            _off = int(getattr(self, "_err_log_offset", 0) or 0)
            if _size < _off:
                _off = 0  # 外部轮转/截断：从头读新内容
            with open(self._err_log, "rb") as _f:
                _f.seek(_off)
                _new_bytes = _f.read()
            if not _new_bytes:
                return ""
            _txt = _new_bytes.decode("utf-8", errors="replace")
            _tail = _txt.splitlines()[-lines:]
            if not _tail:
                return ""
            return " | stderr: " + "\n".join(_tail).strip()[:300]
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="bridge_encoder::_err_tail", level="debug")
            return ""

    def _kill(self) -> None:
        """关掉子进程与句柄（幂等）。"""
        _p, self._proc = self._proc, None
        self._ready = False
        self._base = ""
        self._port = 0
        if _p is not None:
            try:
                _p.terminate()
                _p.wait(timeout=3)
            except (OSError, ValueError, subprocess.TimeoutExpired) as _e:
                silent_exc(_e, where="bridge_encoder::kill term", level="debug")
                try:
                    _p.kill()
                except (OSError, ValueError) as _e2:
                    silent_exc(_e2, where="bridge_encoder::kill force", level="debug")
            try:
                if _p.stdout:
                    _p.stdout.close()
            except (OSError, ValueError) as _e:
                silent_exc(_e, where="bridge_encoder::kill stdout", level="debug")
        _fh, self._err_fh = self._err_fh, None
        if _fh is not None:
            try:
                _fh.close()
            except (OSError, ValueError) as _e:
                silent_exc(_e, where="bridge_encoder::kill errlog", level="debug")

    def close(self) -> None:
        with _lock:
            self._kill()
            self._state_reason = "已关闭"

    # ---------------- 状态 ----------------
    @property
    def available(self) -> bool:
        if self._fails >= _FAIL_LIMIT:
            return False
        return self._ready or self._ensure()

    def status(self) -> dict:
        """状态快照。★493.167 刀3：新增 `state` 三态（不改既有 key）。"""
        _alive = self._proc is not None and self._proc.poll() is None
        if self._ready and _alive:
            _state = "degraded" if self._fails > 0 else "ready"
        else:
            _state = "unavailable"
        return {
            "state": _state,
            "ready": self._ready, "dim": self._dim, "port": self._port,
            "restarts": self._restarts, "fails": self._fails,
            "reason": self._state_reason, "last_error": self._last_error,
            "python": self._py, "script": self._script, "err_log": self._err_log,
            "port_file": self._port_file,
            "handshake": {"elapsed": self._handshake_elapsed,
                          "ping": dict(self._ping_info or {})},
        }

    def _m346_attach(self) -> bool:
        """★493.346 刀4(A74)①：发现活端口且 pid 活、ping 通、dim/model 一致 ⇒ attach。"""
        try:
            _d = self._read_port_file() or {}
            _pid = int(_d.get("pid") or 0)
            _port = int(_d.get("port") or 0)
            _not_ready = (int(_d.get("ready", 1)) == 0 or _d.get("ok") is False)
            if _pid <= 0 or _port <= 0:
                return False
            _alive = False
            try:
                import psutil as _ps346
                _alive = bool(_ps346.pid_exists(_pid))
            except (ImportError, OSError) as _e346ps:
                silent_exc(_e346ps, "bridge_encoder._m346_attach.psutil", level="debug")
                _alive = False
            if _not_ready:
                if _alive:
                    _module_logger.info("[493.349][A99b] 端口 %s ready=false 但 pid=%s 活着，等待", _port, _pid)
                return False
            if not _alive:
                return False
            import urllib.request as _ur346
            with _ur346.urlopen(f"http://127.0.0.1:{_port}/ping", timeout=0.3) as _r346:
                _p = json.loads(_r346.read().decode("utf-8", "ignore"))
            if int(_p.get("dim") or 0) != int(_EXPECT_DIM):
                _module_logger.warning(
                    "[493.346][sidecar] 端口 %s dim=%s≠%s，不 attach",
                    _port, _p.get("dim"), _EXPECT_DIM)
                return False
            _model = str(_p.get("model") or "")
            if _model and "bge" not in _model.lower():
                _module_logger.warning(
                    "[493.346][sidecar] 端口 %s model=%s 不符，不 attach", _port, _model)
                return False
            self._port = _port
            self._base = f"http://127.0.0.1:{_port}"
            self._ready = True
            self._attached_pid = _pid
            self._attached_port = _port
            self._state_reason = f"attached pid={_pid} port={_port}"
            _module_logger.info("[493.346][sidecar] attach 活端口 pid=%s port=%s", _pid, _port)
            return True
        except Exception as _e346a:
            silent_exc(_e346a, "bridge_encoder._m346_attach", level="debug")
            return False

    def _m352_lock_path(self) -> str:
        _pf = str(getattr(self, "_port_file", "") or _PORT_FILE)
        return os.path.join(os.path.dirname(_pf) or ".", "spawn.lock")

    def _m352_lock_acquire(self):
        """★493.352 刀2(A112)：跨进程冷启动锁（O_CREAT|O_EXCL，带超时，异常必释放）。"""
        import time as _t
        _lp = self._m352_lock_path()
        try:
            os.makedirs(os.path.dirname(_lp) or ".", exist_ok=True)
        except OSError as _e:
            silent_exc(_e, "bridge_encoder.m352_lock.mkdir", level="debug")
        _to = float(os.environ.get("PULSE_SIDECAR_LOCK_TIMEOUT", "30") or 30)
        _t0 = _t.time()
        while True:
            try:
                _fd = os.open(_lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(_fd, (str(os.getpid()) + "\n" + ("%.3f" % _t.time())).encode())
                return _fd
            except FileExistsError:
                # ★493.353 刀1(A114)：锁自愈——死 PID / 垃圾内容 / 超龄锁视为脏锁清理
                if self._m352_lock_is_stale(_lp):
                    try:
                        os.remove(_lp)
                    except OSError as _er:
                        silent_exc(_er, "bridge_encoder.m352_lock.stale_remove", level="debug")
                    continue
                if _t.time() - _t0 > _to:
                    return None
                _t.sleep(0.1)
            except OSError as _e:
                silent_exc(_e, "bridge_encoder.m352_lock.open", level="debug")
                return None

    def _m352_lock_is_stale(self, _lp: str) -> bool:
        """★493.353 A114：锁文件 PID 死/解析失败/超龄 ⇒ 脏锁。

        策略：pid_exists 且 mtime 新鲜才认为活锁；psutil 判活异常按死锁；
        PID 复用风险用 STALE_SEC 兜底（默认 120s，env PULSE_SIDECAR_LOCK_STALE_SEC）。
        """
        try:
            with open(_lp, encoding="utf-8", errors="ignore") as _f:
                _txt = _f.read().strip()
            _pid = int(_txt.splitlines()[0].strip())  # ★493.354 刀5：兼容 pid\nts 与新老格式
            if _pid <= 0:
                return True
            try:
                import psutil as _ps
                _alive = bool(_ps.pid_exists(_pid))
            except Exception as _e:
                silent_exc(_e, "bridge_encoder.m352_lock_is_stale.psutil", level="debug")
                return True
            if not _alive:
                return True
            try:
                _age = time.time() - os.path.getmtime(_lp)
                _stale = float(os.environ.get("PULSE_SIDECAR_LOCK_STALE_SEC", "120") or 120)
                if _age > _stale:
                    return True
            except OSError as _e2:
                silent_exc(_e2, "bridge_encoder.m352_lock_is_stale.mtime", level="debug")
                return True
            return False
        except (OSError, ValueError, TypeError) as _e3:
            silent_exc(_e3, "bridge_encoder.m352_lock_is_stale.parse", level="debug")
            return True

    def _m352_lock_release(self, _fd) -> None:
        if _fd is not None:
            try:
                os.close(_fd)
            except OSError as _e:
                silent_exc(_e, "bridge_encoder.m352_lock.close", level="debug")
        try:
            os.remove(self._m352_lock_path())
        except OSError as _e:
            silent_exc(_e, "bridge_encoder.m352_lock.remove", level="debug")

    def _ensure(self) -> bool:
        """确保 sidecar 活着（必要时重启，有次数上限）。**自身加锁**。"""
        with _lock:
            # ★493.347 刀3(A91)：attach 来的实例每次验 pid；死则降级重走 attach/spawn
            if self._ready and self._attached_pid:
                _alive = False
                try:
                    import psutil as _ps347
                    _alive = bool(_ps347.pid_exists(int(self._attached_pid)))
                except (ImportError, OSError) as _e347p:
                    silent_exc(_e347p, "bridge_encoder._ensure.attached_pid", level="debug")
                    _alive = False
                if _alive:
                    return True
                _module_logger.warning(
                    "[493.347][sidecar] attach 端口 %s 的 pid=%s 已死，降级重连",
                    self._attached_port, self._attached_pid)
                self._ready = False
                self._attached_pid = 0
                self._attached_port = 0
            elif self._ready and self._proc is not None and self._proc.poll() is None:
                return True
            # ★493.346 A74：先 attach 已有活端口，避免短命子进程各起一份 sidecar
            if self._m346_attach():
                return True
            if self._proc is not None:
                # 进程已死或状态不明：清掉再重启
                self._kill()
            _lfd352 = self._m352_lock_acquire()
            if _lfd352 is None:
                _module_logger.warning("[493.352][sidecar] spawn 锁等待超时，降级关键词")
                self._state_reason = "spawn_lock_timeout"
                return False
            try:
                if self._m346_attach():
                    return True
                if self._restarts >= _MAX_RESTART:
                    self._state_reason = f"重启达上限 {_MAX_RESTART}，本次运行放弃桥"
                    return False
                _ok = self._spawn()
                if _ok:
                    self._restarts = 0
                    self._attached_pid = 0
                    self._attached_port = 0
                    _module_logger.info(
                        "[语义桥][A72] sidecar 就绪 pid=%s port=%s 握手=%ss",
                        self._proc.pid if self._proc is not None else "?",
                        self._port, self._handshake_elapsed)
                else:
                    self._restarts += 1
                    _module_logger.warning(
                        "[语义桥][A72] sidecar 启动失败 第%s次 reason=%s%s",
                        self._restarts, self._state_reason, self._err_tail())
                return _ok
            finally:
                self._m352_lock_release(_lfd352)

    # ---------------- 编码（fastembed 同构接口） ----------------
    def embed(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """与 `fastembed.TextEmbedding.embed` 同构：返回 `list[list[float]]`。

        失败返回空列表 —— `VectorEncoder.encode()` 会因维度不符判失败并回落关键词，
        不会抛异常。
        """
        _list = [str(t) for t in (texts or [])]
        if not _list:
            return []
        with _lock:
            if not self._ensure():
                return []
            _url = f"{self._base}/embed"
            try:
                _body = json.dumps(
                    {"texts": _list, "batch_size": int(batch_size)},
                    ensure_ascii=False).encode("utf-8")
                # ★493.85 刀1：sidecar 必须是**环回**地址（防 base 被配成外部 URL）。
                #   注意：这里**不能**用 `is_safe_http_url`——它拒绝环回，会直接废掉
                #   fastembed 桥（本项目本地优先部署的正常路径）。
                if "_m49385_loopback_checked" not in locals():
                    from urllib.parse import urlparse as _m49385_up
                    _h85 = (_m49385_up(str(_url)).hostname or "").lower()
                    if _h85 not in ("127.0.0.1", "::1", "localhost"):
                        raise ValueError(
                            f"[SSRF] encoder sidecar 必须是环回地址，实际: {_h85}")
                _req = urllib.request.Request(
                    _url, data=_body, method="POST",
                    headers={"Content-Type": "application/json; charset=utf-8"})
                with _OPENER.open(_req, timeout=self._timeout) as _r:
                    _raw = _r.read()
            except (urllib.error.URLError, urllib.error.HTTPError, OSError,
                    ValueError) as _e:
                silent_exc(_e, where="bridge_encoder::embed http", level="warning")
                self._note_fail(f"{type(_e).__name__}: {str(_e)[:150]}{self._err_tail()}")
                self._kill()
                return []
            try:
                _res = json.loads(_raw.decode("utf-8", "replace"))
            except (json.JSONDecodeError, ValueError) as _e:
                silent_exc(_e, where="bridge_encoder::embed parse", level="warning")
                self._note_fail(f"响应非 JSON（{len(_raw)} 字节）")
                return []
            if not _res.get("ok"):
                self._note_fail(str(_res.get("error") or "sidecar 返回 ok=false"))
                return []
            _vecs = _res.get("vectors") or []
            _dim = int(_res.get("dim") or self._dim)
            if len(_vecs) != len(_list) or (len(_vecs) and len(_vecs[0]) != _dim):
                self._note_fail(
                    f"维度/条数不符: 期望 {len(_list)}x{_dim}，"
                    f"实际 {len(_vecs)}x{len(_vecs[0]) if _vecs else 0}")
                return []
            self._fails = 0
            return _vecs

    def _note_fail(self, why: str) -> None:
        self._fails += 1
        self._last_error = why
        self._state_reason = f"失败 {self._fails}/{_FAIL_LIMIT}: {why}"
        if self._fails >= _FAIL_LIMIT:
            # 达到上限后本次运行放弃桥，避免每批都去 spawn 拖慢主链路
            self._kill()
            try:
                from nucleus.logger import get_logger
                get_logger("semantic.bridge").warning(
                    "[语义桥] 连续失败 %d 次，本次运行放弃桥接（回落关键词通道）: %s",
                    self._fails, why)
            except (ImportError, AttributeError, RuntimeError) as _e:
                silent_exc(_e, where="bridge_encoder::note_fail log", level="debug")


def get_bridge(cache_dir: str = "") -> BridgeEncoder | None:
    """取全局桥单例；开关关闭或依赖缺失返回 None。"""
    _ = cache_dir  # 缓存路径由 sidecar 内部 DEFAULT_CACHE 决定
    if not bool(_cfg("ENABLE_M479_SEMANTIC_BRIDGE", False)):
        return None
    global _singleton
    with _lock:
        if _singleton is None:
            try:
                _singleton = BridgeEncoder()
            except (OSError, ValueError, RuntimeError) as _e:
                silent_exc(_e, where="bridge_encoder::get_bridge", level="warning")
                return None
        return _singleton


def reset_bridge_for_test() -> None:
    """单测用：清掉单例（不要在业务代码里调）。"""
    global _singleton
    with _lock:
        if _singleton is not None:
            _singleton.close()
        _singleton = None
