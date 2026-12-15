"""★479：语义编码 sidecar（**必须用 3.12 跑**）。

## 为什么需要它

3.14t 是自由线程构建，`fastembed` / `onnxruntime` 没有 cp314t wheel ⇒
`VectorEncoder` 只能走关键词通道 ⇒ 语义缓存、知识检索、经验召回全部退化。
而 3.12 里模型齐备（`data/models/fast-bge-small-zh-v1.5/`，94MB ONNX），实测：
加载 0.11s(热)/1.56s(冷)、编码 0.004~0.006s、维度 512，
与存量 `data/knowledge/vectors.npz`（14899×512）最高相似 0.6525
⇒ **同一语义空间，存量向量无需重建**。

## 为什么用 localhost HTTP 而不是管道（★踩坑后的结论）

第一版用「长驻 + stdin/stdout 管道」，在 3.14t 下会死：
主进程退出时报 `OSError: [WinError 6] 句柄无效`（`Popen.__del__` 里），
生产里 sidecar 崩掉后再起不来，`VectorEncoder` 一直拿到空向量
⇒ 刷 `维度异常: 期望 (200,512)，实际 (0,)`。

**自由线程构建下长期持有 Popen 管道句柄不可靠。**
所以改成：管道**只用一次**（读端口号），之后全走 `127.0.0.1:<随机端口>` 的 HTTP。
HTTP 天然支持超时、不受句柄失效影响、进程死了立刻连接失败可重启。

## 协议

启动后在 stdout 打**一行**握手（随后不再用管道）::

    {"ok": true, "ready": true, "port": 51234, "dim": 512, "model": "...", "load_cost": 0.11}

之后：

    POST http://127.0.0.1:<port>/embed
      {"texts": ["文本1","文本2"], "batch_size": 32}
    → {"ok": true, "dim": 512, "vectors": [[...]], "count": N, "elapsed": 0.004}

    GET  http://127.0.0.1:<port>/ping
    → {"ok": true, "ready": true, "dim": 512}

## 用法

    python tools/semantic/encoder_sidecar.py              # HTTP 服务（长驻）
    python tools/semantic/encoder_sidecar.py --selftest   # 自检一次就退出
    python tools/semantic/encoder_sidecar.py --stdio      # 旧的管道模式（仅调试用）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc

DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_CACHE = "data/models"
EXPECT_DIM = 512
MAX_TEXTS = 512          # 单请求上限，防一次塞爆
_ENC_LOCK = threading.Lock()   # fastembed 的 embed 不保证线程安全

# ★493.167 刀1：**握手落文件**（替代 stdout 一次性握手）。
#   根因：3.14t 父进程持有的 stdout 管道句柄会失效，`sys.stdout.flush()` 抛
#   `OSError [Errno 22]`（err.log 338 次同栈）⇒ 握手根本没进管道。
#   现在改：原子写 `data/semantic/sidecar_port.json`，父进程轮询该文件。
# ★493.350 A102：测试/隔离可用 PULSE_SIDECAR_PORT_DIR 指定独立 port 目录
_PORT_DIR = os.environ.get("PULSE_SIDECAR_PORT_DIR") or os.path.join(_ROOT, "data", "semantic")
# ★493.351 刀1：完整路径优先 > DIR > 默认
_PORT_FILE = (os.environ.get("PULSE_SIDECAR_PORT_FILE")
              or os.path.join(_PORT_DIR, "sidecar_port.json"))
_PORT_TTL_SEC = 120      # 超过即视为陈旧（父进程也按同一 TTL 判）
_START_TS = time.time()
# ★493.349B 刀1(A101)：空闲超时（默认 300s），每次 /ping /embed 刷新
_LAST_REQUEST_TS = _START_TS


def _touch_request() -> None:
    global _LAST_REQUEST_TS
    _LAST_REQUEST_TS = time.time()
_INSTANCE = f"{os.getpid()}-{int(_START_TS)}"


def _load_model(model_name: str = DEFAULT_MODEL, cache_dir: str = DEFAULT_CACHE):
    """加载本地模型。**只读本地缓存**，不联网。"""
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    # ★关键：本地已有模型时绝不探远端（否则代理 502 会把启动拖死）
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from fastembed import TextEmbedding
    _t0 = time.time()
    _m = TextEmbedding(model_name=model_name, cache_dir=cache_dir, threads=4)
    return _m, round(time.time() - _t0, 2)


def _encode(model, texts: list[str], batch_size: int = 32) -> dict:
    _t0 = time.time()
    if len(texts) > MAX_TEXTS:
        return {"ok": False, "dim": EXPECT_DIM, "vectors": [],
                "error": f"单请求文本数上限 {MAX_TEXTS}，收到 {len(texts)}"}
    with _ENC_LOCK:
        _vecs = [list(map(float, v))
                 for v in model.embed(texts, batch_size=batch_size)]
    return {
        "ok": True,
        "dim": len(_vecs[0]) if _vecs else EXPECT_DIM,
        "vectors": _vecs,
        "count": len(_vecs),
        "elapsed": round(time.time() - _t0, 4),
    }


def _write_stdout_line(obj: dict) -> None:
    """★493.167 刀1：stdout 握手**降级为尽力而为**。

    管道句柄失效（`OSError [Errno 22]`）在 3.14t 下是常态；它**不得**影响服务启动。
    """
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="encoder_sidecar::stdout_handshake(降级)", level="debug")


def _write_port_file(payload: dict) -> bool:
    """★493.167 刀1：原子写 port 文件（tmp → fsync → `os.replace`）。

    禁止直接覆盖正式文件：父进程可能正在读，半截 JSON 会被判成损坏。
    失败只 `silent_exc(warning)` 并返回 False，**不抛**。
    """
    try:
        os.makedirs(_PORT_DIR, exist_ok=True)
        _tmp = _PORT_FILE + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(payload, _f, ensure_ascii=False)
            _f.flush()
            os.fsync(_f.fileno())
        os.replace(_tmp, _PORT_FILE)
        return True
    except (OSError, ValueError, TypeError) as _e:
        silent_exc(_e, where="encoder_sidecar::write_port_file", level="warning")
        return False


def _cleanup_stale_port() -> None:
    """★493.167 刀1：启动时**只删自己的过期件**。

    判据（满足其一才删）：`pid` 经 `psutil.pid_exists` 判不存在，或 `ts` 距今超 TTL。
    **禁止无条件删** —— 多实例/他人进程的 port 文件不得误删。
    """
    try:
        if not os.path.isfile(_PORT_FILE):
            return
        with open(_PORT_FILE, encoding="utf-8") as _f:
            _d = json.load(_f)
        _pid = int(_d.get("pid") or 0)
        _ts = float(_d.get("ts") or 0.0)
    except (OSError, ValueError, TypeError) as _e:
        silent_exc(_e, where="encoder_sidecar::cleanup_stale(read)", level="debug")
        return
    _stale = (time.time() - _ts) > _PORT_TTL_SEC
    if not _stale and _pid > 0:
        try:
            import psutil
            _stale = not bool(psutil.pid_exists(_pid))
        except Exception as _e:  # noqa: BLE001
            # 判不了 ⇒ 不当陈旧（安全侧：绝不误删）
            silent_exc(_e, where="encoder_sidecar::cleanup_stale(pid_exists)",
                       level="debug")
            _stale = False
    if not _stale:
        return
    try:
        os.remove(_PORT_FILE)
    except OSError as _e:
        silent_exc(_e, where="encoder_sidecar::cleanup_stale(remove)", level="debug")


class _Handler(BaseHTTPRequestHandler):
    """极简 JSON 服务。模型句柄挂在类属性上（由 main 注入）。"""

    model = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        """★静音默认日志（它会往 stderr 打，既是噪音也可能撑爆缓冲区）。"""
        return

    def _send(self, obj: dict, code: int = 200) -> None:
        try:
            _b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(_b)))
            self.end_headers()
            self.wfile.write(_b)
        except (OSError, ValueError) as _e:
            silent_exc(_e, where="encoder_sidecar::_send", level="debug")

    def do_GET(self) -> None:
        _touch_request()
        if self.path.rstrip("/") == "/ping":
            # ★493.167 刀1：补 pid/instance/ts —— 父进程要用它们做**多实例认领**
            self._send({"ok": True, "ready": self.model is not None,
                        "dim": EXPECT_DIM, "model": DEFAULT_MODEL,
                        "pid": os.getpid(), "instance": _INSTANCE,
                        "ts": round(_START_TS, 3)})
        else:
            self._send({"ok": False, "error": "unknown path"}, 404)

    def do_POST(self) -> None:
        _touch_request()
        if self.path.rstrip("/") != "/embed":
            self._send({"ok": False, "error": "unknown path"}, 404)
            return
        try:
            _n = int(self.headers.get("Content-Length") or 0)
            _body = self.rfile.read(_n) if _n > 0 else b"{}"
            _req = json.loads(_body.decode("utf-8", "replace") or "{}")
        except (ValueError, OSError) as _e:
            silent_exc(_e, where="encoder_sidecar::do_POST read", level="warning")
            self._send({"ok": False, "dim": EXPECT_DIM, "vectors": [],
                        "error": f"请求解析失败: {type(_e).__name__}"}, 400)
            return
        _texts = _req.get("texts") or []
        if not isinstance(_texts, list) or not _texts:
            self._send({"ok": False, "dim": EXPECT_DIM, "vectors": [],
                        "error": "texts 为空或非数组"}, 400)
            return
        try:
            _resp = _encode(self.model, [str(t) for t in _texts],
                            int(_req.get("batch_size") or 32))
        except Exception as _e:
            silent_exc(_e, where="encoder_sidecar::do_POST encode", level="warning")
            _resp = {"ok": False, "dim": EXPECT_DIM, "vectors": [],
                     "error": f"{type(_e).__name__}: {str(_e)[:200]}"}
        self._send(_resp)


def _watch_idle() -> None:
    """★493.349B A101：空闲超时自杀（不绑父进程，谁都不问就自己回家）。"""
    import threading
    try:
        _idle = float(os.environ.get("PULSE_SIDECAR_IDLE_EXIT_SEC", "300") or 300)
    except ValueError as _e:
        silent_exc(_e, "encoder_sidecar._watch_idle.env", level="debug")
        _idle = 300.0

    def _loop() -> None:
        while True:
            time.sleep(5.0)
            if time.time() - _LAST_REQUEST_TS > _idle:
                _log_exit("idle_timeout", f"idle>{_idle:.0f}s thr={_idle:.0f}s")
                _release_port_file(os.getpid())
                os._exit(0)

    threading.Thread(target=_loop, name="idle-watch", daemon=True).start()


def _serve_http() -> int:
    # ★493.167 刀1：先清自己的陈旧件（不无条件删他人件）
    _cleanup_stale_port()
    try:
        _model, _cost = _load_model()
    except Exception as _e:
        silent_exc(_e, where="encoder_sidecar::load", level="error")
        _err = f"{type(_e).__name__}: {str(_e)[:200]}"
        # ★失败也要落盘：让父进程**快速失败**，而不是干等 10s 超时
        _write_port_file({"ok": False, "ready": False, "error": _err,
                          "pid": os.getpid(), "instance": _INSTANCE,
                          "ts": time.time()})
        _write_stdout_line({"ok": False, "ready": False, "dim": EXPECT_DIM,
                            "error": _err})
        return 1

    _watch_parent()
    _watch_idle()
    _Handler.model = _model
    try:
        _srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    except OSError as _e:
        silent_exc(_e, where="encoder_sidecar::bind", level="error")
        _err = f"端口绑定失败: {str(_e)[:150]}"
        _write_port_file({"ok": False, "ready": False, "error": _err,
                          "pid": os.getpid(), "instance": _INSTANCE,
                          "ts": time.time()})
        _write_stdout_line({"ok": False, "ready": False, "dim": EXPECT_DIM,
                            "error": _err})
        return 1
    _srv.daemon_threads = True
    _port = int(_srv.server_address[1])

    # ★493.167 刀1：主路径 = **port 文件**；stdout 那一行保留但已降级为尽力而为。
    _payload = {"ok": True, "ready": True, "port": _port, "dim": EXPECT_DIM,
                "pid": os.getpid(), "instance": _INSTANCE,
                "model": DEFAULT_MODEL, "load_cost": _cost, "mode": "http",
                "ts": time.time()}
    _write_port_file(_payload)
    _write_stdout_line(_payload)

    try:
        _srv.serve_forever(poll_interval=0.5)
    except (KeyboardInterrupt, OSError) as _e:
        silent_exc(_e, where="encoder_sidecar::serve_forever", level="warning")
    finally:
        try:
            _srv.server_close()
        except OSError as _e:
            silent_exc(_e, where="encoder_sidecar::server_close", level="debug")
    return 0


# 防御性分支的「同类只记一次」容器（避免每次探活都刷同一条）
_SEEN_DEFER: set = set()

# 看护间隔（秒）。生产 30s 足够；单测/调试可用环境变量调小以便验证。
try:
    _PPID_WATCH_SEC = float(os.environ.get("PULSE_SIDECAR_PPID_WATCH_SEC") or 30.0)
except (TypeError, ValueError) as _e:
    if "watch_sec" not in _SEEN_DEFER:
        _SEEN_DEFER.add("watch_sec")
        silent_exc(_e, where="encoder_sidecar::ppid_watch_sec 回落 30s",
                   level="debug")
    _PPID_WATCH_SEC = 30.0


_ERROR_INVALID_PARAMETER = 87      # Win32：pid 不存在
# ★A70：连续多少次"判不了"才放弃。30s/次 × 20 ≈ 10 分钟，足够扛过句柄抖动。
_PID_UNKNOWN_LIMIT = 20


def _probe_pid(pid: int) -> str:
    """父进程状态三态：`alive` / `dead` / `unknown`。

    ★A70：**绝不把 unknown 当 dead**。旧实现 `if not _h: return False` 与它
    自己 docstring 承诺的"判不了就当活着"是相反的 —— `OpenProcess` 在
    ACCESS_DENIED / 句柄耗尽 / 系统资源不足时同样返回 0，一次抖动就
    `os._exit(0)` 让 sidecar 静默消失。

    现在只有 Win32 明确回 `ERROR_INVALID_PARAMETER(87)`（该 pid 不存在）才判
    `dead`；其余失败一律 `unknown`（按存活处理，由调用方累计次数兜底）。
    """
    if pid <= 0:
        return "alive"
    try:
        import ctypes
        _k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        _k.OpenProcess.restype = ctypes.c_void_p
        _k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                   ctypes.c_uint32]
        ctypes.set_last_error(0)
        _h = _k.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not _h:
            _err = ctypes.get_last_error()
            if _err == _ERROR_INVALID_PARAMETER:
                return "dead"
            if "probe_unknown" not in _SEEN_DEFER:
                _SEEN_DEFER.add("probe_unknown")
                sys.stderr.write(
                    f"[encoder_sidecar] OpenProcess({pid}) 失败 err={_err}"
                    " ⇒ 判不了，按存活处理\n")
                sys.stderr.flush()
            return "unknown"
        try:
            # ★必须再查退出码：Windows 上「已退出但句柄未释放」的僵尸进程
            #   仍能被 OpenProcess 打开 ⇒ 只看句柄会把死进程判成活的。
            _code = ctypes.c_ulong(0)
            if not _k.GetExitCodeProcess(_h, ctypes.byref(_code)):
                return "unknown"
            return "alive" if _code.value == 259 else "dead"  # STILL_ACTIVE
        finally:
            _k.CloseHandle(_h)
    except (AttributeError, OSError, ValueError) as _e:
        # 判不了就当活着（安全侧：绝不误杀）。同类只记一次，否则跨平台
        # 场景（无 windll）会每次探活刷一条。
        if "pid_alive" not in _SEEN_DEFER:
            _SEEN_DEFER.add("pid_alive")
            silent_exc(_e, where="encoder_sidecar::_pid_alive 判不了 ⇒ 视为存活",
                       level="debug")
        return "unknown"


def _pid_alive(pid: int) -> bool:
    """父进程是否还活着。**判不了就返回 True**（安全侧：绝不误杀）。

    ★A70：布尔门面保留（`tests/test_m479_sidecar_orphan.py` 四条判据依赖它）：
    `0/-1/自身`⇒True，`不存在 pid/僵尸子进程`⇒False。
    """
    return _probe_pid(pid) != "dead"


def _log_exit(reason: str, detail: str = "") -> None:
    """★A71：sidecar 退出必须留痕。

    旧实现只往 stderr 写一行就 `os._exit(0)` —— 主进程日志里零痕迹，
    出现"嘴被换了"时无人知晓。现在同时落 `logs/sidecar_exit.log`。
    """
    _line = (f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] pid={os.getpid()} "
             f"reason={reason} {detail}").strip()
    try:
        _p = os.path.join(_ROOT, "logs", "sidecar_exit.log")
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        with open(_p, "a", encoding="utf-8") as _f:
            _f.write(_line + "\n")
            _f.flush()
            os.fsync(_f.fileno())
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="encoder_sidecar::log_exit", level="debug")
    try:
        sys.stderr.write(_line + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _release_port_file(self_pid: int) -> None:
    """★A73：自己退出时把 port 文件标成 not-ready（只碰自己持有的那份）。

    旧行为：sidecar 消失后 port 文件仍写着它的 pid 且 `ready=true`，
    读端会拿到一个死地址（实测 14:39:08 的 38632 就是这样留下的）。
    """
    try:
        if not os.path.isfile(_PORT_FILE):
            return
        with open(_PORT_FILE, encoding="utf-8") as _f:
            _d = json.load(_f)
        if int(_d.get("pid") or 0) != int(self_pid):
            return                       # 不是自己的件，绝不碰
        # ★493.349 刀1(A99a)：删文件而不是写 ready=false 墓碑
        os.remove(_PORT_FILE)
    except (OSError, ValueError, TypeError) as _e:
        silent_exc(_e, where="encoder_sidecar::release_port_file", level="debug")


def _watch_parent() -> None:
    """★479：父进程退出则自杀 —— 防止每次重启留下一个 200~400MB 的孤儿。

    实测：三个残留 sidecar 合计 699MB（父进程分别是已死/已死/测试进程）。
    只在 `PULSE_SIDECAR_PPID` 被显式设置时启用；手工直接跑不启用（行为不变）。
    """
    # ★493.349B A101：默认取消绑父进程（改成空闲超时）；显式开关才启用旧看护
    if str(os.environ.get("PULSE_SIDECAR_WATCH_PARENT", "0")) != "1":
        return
    try:
        _ppid = int(os.environ.get("PULSE_SIDECAR_PPID") or 0)
    except (TypeError, ValueError) as _e:
        if "ppid_parse" not in _SEEN_DEFER:
            _SEEN_DEFER.add("ppid_parse")
            silent_exc(_e, where="encoder_sidecar::PULSE_SIDECAR_PPID 非法 ⇒ 不启用看护",
                       level="debug")
        _ppid = 0
    if _ppid <= 0:
        return
    import threading

    def _loop() -> None:
        _unknown = 0
        while True:
            time.sleep(_PPID_WATCH_SEC)
            _st = _probe_pid(_ppid)
            if _st == "alive":
                _unknown = 0
                continue
            if _st == "dead":
                # 只有 err=87 / 退出码非 259 这种明确判据才走到这里
                _log_exit("parent_gone", f"ppid={_ppid}")
                _release_port_file(os.getpid())
                os._exit(0)
            # ★A70：判不了 ⇒ 累计，绝不单次就杀
            _unknown += 1
            if _unknown >= _PID_UNKNOWN_LIMIT:
                _log_exit("parent_unknown_limit",
                          f"ppid={_ppid} 连续 {_unknown} 次无法确认")
                _release_port_file(os.getpid())
                os._exit(0)

    threading.Thread(target=_loop, name="ppid-watch", daemon=True).start()


def _serve_stdio() -> int:
    """旧的管道模式（仅调试用；生产已改 HTTP）。"""
    try:
        _model, _cost = _load_model()
    except Exception as _e:
        silent_exc(_e, where="encoder_sidecar::load(stdio)", level="error")
        return 1
    sys.stdout.write(json.dumps({"ok": True, "ready": True, "dim": EXPECT_DIM,
                                 "model": DEFAULT_MODEL, "load_cost": _cost,
                                 "mode": "stdio"}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    for _line in sys.stdin:
        _line = _line.strip()
        if not _line:
            continue
        try:
            _req = json.loads(_line)
            _resp = _encode(_model, [str(t) for t in (_req.get("texts") or [])],
                            int(_req.get("batch_size") or 32))
        except Exception as _e:
            silent_exc(_e, where="encoder_sidecar::stdio handle", level="warning")
            _resp = {"ok": False, "dim": EXPECT_DIM, "vectors": [],
                     "error": f"{type(_e).__name__}: {str(_e)[:200]}"}
        sys.stdout.write(json.dumps(_resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


def _selftest() -> int:
    try:
        _model, _cost = _load_model()
        _r = _encode(_model, ["曈曈的语义内核如何工作", "hello world"])
    except Exception as _e:
        silent_exc(_e, where="encoder_sidecar::selftest", level="error")
        print(json.dumps({"ok": False, "error": f"{type(_e).__name__}: {str(_e)[:200]}"},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"ok": _r["ok"], "dim": _r["dim"], "count": _r["count"],
                      "load_cost": _cost, "encode_cost": _r["elapsed"]},
                     ensure_ascii=False))
    return 0 if _r["ok"] else 1


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return _selftest()
    if "--stdio" in argv:
        return _serve_stdio()
    return _serve_http()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
