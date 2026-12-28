# -*- coding: utf-8 -*-
"""★493.470 A196 WP0：统一原子写基础层（atomic_io）。

API（洞鉴 493.469 §2.2/§2.3/WP0）：
  atomic_write_json / atomic_write_text / atomic_write_bytes /
  atomic_append_line / atomic_update_json / lock_for(path)
  WriteResult(ok, path, tmp, error, guard, attempts)

硬不变量：
  I-1 同目录唯一 tmp（pid + 单调计数）；
  I-2 写 → flush → fsync（M49470_ATOMIC_FSYNC 可关）；
  I-3 os.replace 退避重试（0.05/0.10/0.20s，最多 replace_retries 次）；
      用尽 ⇒ ok=False、目标字节不变、tmp 保留、ERROR 日志 + 失败计数（不吞异常）；
  I-4 锁序 L1→L2→L3：路径 RLock → 按 normcase(abspath) 的路径锁表(LRU) →
      OS 文件锁 <target>.lock（Windows msvcrt.locking / POSIX fcntl.flock）；
      超时 M49470_LOCK_TIMEOUT_MS=3000 ⇒ ok=False,error="lock_timeout"（fail-closed）；
      平台锁不可用 ⇒ 降级 + 一次 WARNING + LOCK_DEGRADED=True；
  I-5 explicit=False 先过 write_guard；被拒 ⇒ guard="refused_by_guard"，不降级裸写。
"""
from __future__ import annotations

import copy
import errno
import itertools
import json
import os
import threading
import time
from collections import OrderedDict
from typing import NamedTuple

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_module_logger = get_module_logger("AtomicIO")

_M49470_LOCK_LRU_MAX = 1024
_M49470_REPLACE_BACKOFF = (0.05, 0.10, 0.20)
_PATH_LOCKS: "OrderedDict[str, threading.RLock]" = OrderedDict()
_PATH_LOCKS_GUARD = threading.Lock()
_TMP_COUNTER = itertools.count(1)
_LOCK_HELD = threading.local()

LOCK_DEGRADED = False
_LOCK_DEGRADED_WARNED = False
_LOCK_MODE = "inproc"
_LOCK_STATE_GUARD = threading.Lock()

ATOMIC_FAIL_COUNT: dict[str, int] = {}
_ATOMIC_FAIL_LAST: dict[str, dict] = {}
_FAIL_COUNT_LOCK = threading.Lock()


class LockTimeoutError(OSError):
    """三层锁超时（fail-closed）。"""

    def __init__(self, path: str, timeout_ms: int):
        super().__init__(f"lock_timeout: {path} ({timeout_ms}ms)")
        self.error = "lock_timeout"


class WriteResult(NamedTuple):
    """原子写结果（与洞鉴 API 草案一致；bool(res) == res.ok）。"""

    ok: bool
    path: str
    tmp: str | None
    error: str | None
    guard: str
    attempts: int

    def __bool__(self) -> bool:
        return bool(self.ok)


def _cfg(name: str, default):
    try:
        import config
        return getattr(config, name, default)
    except Exception as _e:
        silent_exc(_e, where=f"atomic_io::_cfg({name})", level="debug")
        return default


def _m49470_fsync_on(fsync) -> bool:
    if fsync is None:
        return bool(_cfg("M49470_ATOMIC_FSYNC", True))
    return bool(fsync)


def _m49470_timeout_ms(timeout_ms=None) -> int:
    _v = timeout_ms if timeout_ms is not None else _cfg("M49470_LOCK_TIMEOUT_MS", 3000)
    try:
        _i = int(_v)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="atomic_io::_m49470_timeout_ms", level="debug")
        return 3000
    return _i if _i > 0 else 3000


def _record_failure(path: str, tmp: str | None, exc: Exception) -> None:
    """失败可见化：ERROR 日志 + ATOMIC_FAIL_COUNT 计数（禁止吞异常）。"""
    _txt = f"{type(exc).__name__}: {exc}"
    try:
        with _FAIL_COUNT_LOCK:
            ATOMIC_FAIL_COUNT[str(path)] = int(ATOMIC_FAIL_COUNT.get(str(path), 0)) + 1
            _ATOMIC_FAIL_LAST[str(path)] = {
                "error": _txt, "tmp": tmp, "ts": time.time(),
            }
    except Exception as _e:
        silent_exc(_e, where="atomic_io::_record_failure.count", level="warning")
    _module_logger.error(
        "[493.470][A196][atomic_io] 写入失败 path=%s tmp=%s error=%s",
        path, tmp or "-", _txt)
    silent_exc(exc, where="atomic_io::write", level="error")


def _m49470_degrade_lock(reason: str) -> None:
    """OS 文件锁平台不可用：降级为进程内锁 + 单写者约定，打一次 WARNING + LOCK_DEGRADED。"""
    global LOCK_DEGRADED, _LOCK_DEGRADED_WARNED, _LOCK_MODE
    with _LOCK_STATE_GUARD:
        LOCK_DEGRADED = True
        _LOCK_MODE = "inproc_degraded"
        _first = not _LOCK_DEGRADED_WARNED
        _LOCK_DEGRADED_WARNED = True
    if _first:
        _module_logger.warning(
            "[493.470][A196][atomic_io] 跨进程文件锁不可用（%s）⇒ 降级进程内锁；"
            "LOCK_DEGRADED=True", reason)


def _m49470_platform_lock_mode():
    """平台 OS 锁模式：Windows=msvcrt / POSIX=flock / 不可用=None。"""
    if os.name == "nt":
        try:
            import msvcrt  # noqa: F401
            return "msvcrt"
        except Exception as _e:
            silent_exc(_e, where="atomic_io::platform_lock_mode(msvcrt)", level="debug")
            return None
    try:
        import fcntl  # noqa: F401
        return "flock"
    except Exception as _e:
        silent_exc(_e, where="atomic_io::platform_lock_mode(fcntl)", level="debug")
        return None


def _get_path_rlock(key: str) -> threading.RLock:
    with _PATH_LOCKS_GUARD:
        _lk = _PATH_LOCKS.get(key)
        if _lk is not None:
            _PATH_LOCKS.move_to_end(key)
            return _lk
        _lk = threading.RLock()
        _PATH_LOCKS[key] = _lk
        if len(_PATH_LOCKS) > _M49470_LOCK_LRU_MAX:
            _PATH_LOCKS.popitem(last=False)
        return _lk


def path_lock_table_size() -> int:
    with _PATH_LOCKS_GUARD:
        return len(_PATH_LOCKS)


def _m49470_acquire_os_lock(target: str, timeout_ms: int):
    """获取 <target>.lock 的 OS 排他锁；超时抛 LockTimeoutError；平台不可用降级返回 (None, 'degraded')。"""
    global _LOCK_MODE
    _mode = _m49470_platform_lock_mode()
    if _mode is None:
        _m49470_degrade_lock("platform_lock_unavailable")
        return None, "degraded"
    _lock_path = f"{target}.lock"
    _deadline = time.monotonic() + (timeout_ms / 1000.0)
    _fd = os.open(_lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        while True:
            try:
                if _mode == "msvcrt":
                    import msvcrt
                    if os.fstat(_fd).st_size == 0:
                        os.write(_fd, b"\0")
                    os.lseek(_fd, 0, os.SEEK_SET)
                    msvcrt.locking(_fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with _LOCK_STATE_GUARD:
                    if not LOCK_DEGRADED:
                        _LOCK_MODE = _mode
                return _fd, _mode
            except OSError as _e:
                if time.monotonic() >= _deadline:
                    raise LockTimeoutError(_lock_path, timeout_ms) from _e
                time.sleep(0.02)
    except BaseException:
        try:
            os.close(_fd)
        except OSError as _ce:
            silent_exc(_ce, where="atomic_io::acquire_os_lock.close_on_error", level="debug")
        raise


def _m49470_release_os_lock(fd, mode: str) -> None:
    try:
        if mode == "msvcrt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        elif mode == "flock":
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError as _e:
        silent_exc(_e, where="atomic_io::release_os_lock.unlock", level="warning")
    finally:
        try:
            os.close(fd)
        except OSError as _ce:
            silent_exc(_ce, where="atomic_io::release_os_lock.close", level="debug")


class _M49470PathLock:
    """lock_for(path) 的上下文：RLock(L1) + 路径锁表(L2) + OS 文件锁(L3)，支持同线程重入。"""

    def __init__(self, key: str, target: str, timeout_ms: int):
        self.key = key
        self.target = target
        self.timeout_ms = timeout_ms
        self._rlock: threading.RLock | None = None
        self._fd = None
        self._os_mode = ""
        self._hook_depth = 0

    def __enter__(self):
        _depths = getattr(_LOCK_HELD, "depths", None)
        if _depths is None:
            _depths = {}
            _LOCK_HELD.depths = _depths
        _depth = int(_depths.get(self.key, 0))
        _rlock = _get_path_rlock(self.key)
        _timeout_s = self.timeout_ms / 1000.0
        _got = _rlock.acquire(timeout=_timeout_s if _timeout_s > 0 else -1)
        if not _got:
            raise LockTimeoutError(self.target, self.timeout_ms)
        self._rlock = _rlock
        self._hook_depth = _depth
        if _depth == 0:
            try:
                self._fd, self._os_mode = _m49470_acquire_os_lock(
                    self.target, self.timeout_ms)
            except BaseException:
                try:
                    _rlock.release()
                except RuntimeError as _re:
                    silent_exc(_re, where="atomic_io::lock.unlock_on_enter_error", level="debug")
                raise
        _depths[self.key] = _depth + 1
        return self

    def __exit__(self, exc_type, exc, tb):
        _depths = getattr(_LOCK_HELD, "depths", None) or {}
        _cur = int(_depths.get(self.key, 1))
        _new = max(0, _cur - 1)
        if _new == 0:
            _depths.pop(self.key, None)
        else:
            _depths[self.key] = _new
        try:
            if self._hook_depth == 0 and self._fd is not None:
                _m49470_release_os_lock(self._fd, self._os_mode)
                self._fd = None
        finally:
            if self._rlock is not None:
                try:
                    self._rlock.release()
                except RuntimeError as _re:
                    silent_exc(_re, where="atomic_io::lock.release", level="debug")
        return False


def lock_for(path, *, timeout_ms=None) -> _M49470PathLock:
    """返回 path 的路径锁上下文（L1 RLock + L2 路径锁表 LRU + L3 OS 文件锁）。"""
    _target = str(os.path.abspath(os.fspath(path)))
    _key = os.path.normcase(_target)
    return _M49470PathLock(_key, _target, _m49470_timeout_ms(timeout_ms))


def _m49470_guard_check(path: str, explicit: bool, component: str):
    """返回 (ok, guard_status, error_text)。被拒或守卫故障均不降级裸写。"""
    if explicit:
        return True, "", None
    try:
        from nucleus.data import write_guard as _wg
        _allowed = bool(_wg.guard_write(
            path, explicit=False, component=component or "atomic_io"))
    except Exception as _e:
        silent_exc(_e, where="atomic_io::guard_check", level="warning")
        return False, "guard_error", f"guard_error: {type(_e).__name__}: {_e}"
    if not _allowed:
        return False, "refused_by_guard", "refused_by_guard"
    return True, "", None


def _m49470_ensure_parent(path: str, make_parents: bool):
    """返回 (ok, error_text)；父目录不存在时按 make_parents 语义处理。"""
    _dir = os.path.dirname(os.path.abspath(path)) or "."
    if os.path.isdir(_dir):
        return True, None
    if not make_parents:
        _err = FileNotFoundError(
            errno.ENOENT, "parent directory missing (make_parents=False)", _dir)
        return False, f"{type(_err).__name__}: {_err}"
    try:
        os.makedirs(_dir, exist_ok=True)
    except OSError as _e:
        silent_exc(_e, where="atomic_io::_m49470_ensure_parent", level="warning")
        return False, f"{type(_e).__name__}: {_e}"
    return True, None


def _m49470_next_tmp(target: str) -> str:
    _pid = os.getpid()
    for _ in range(1000):
        _tmp = f"{target}.{_pid}.{next(_TMP_COUNTER)}.tmp"
        if not os.path.exists(_tmp):
            return _tmp
    raise OSError("atomic_io: 无法生成唯一临时文件名")


def _m49470_write_locked(target: str, payload: bytes, *, fsync: bool,
                         replace_retries: int, backup: bool) -> WriteResult:
    """已持锁状态下的写 tmp→fsync→replace 重试；失败保留 tmp 并记 ERROR/计数。"""
    if backup:
        try:
            from nucleus.data.DataAccessLayer import _keep_backup as _kb
            _kb(target)
        except Exception as _be:
            silent_exc(_be, where="atomic_io::write.keep_backup", level="debug")
    _tmp = None
    try:
        _tmp = _m49470_next_tmp(target)
        _fd = os.open(_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            _f = os.fdopen(_fd, "wb")
        except Exception:
            try:
                os.close(_fd)
            except OSError as _ce:
                silent_exc(_ce, where="atomic_io::write.fdopen_close", level="debug")
            raise
        with _f:
            _f.write(payload)
            _f.flush()
            if fsync:
                os.fsync(_f.fileno())
    except OSError as _e:
        _keep_tmp = _tmp if (_tmp and os.path.exists(_tmp)) else None
        _record_failure(target, _keep_tmp, _e)
        return WriteResult(False, target, _keep_tmp, f"{type(_e).__name__}: {_e}", "", 0)
    except Exception as _e:
        _keep_tmp = _tmp if (_tmp and os.path.exists(_tmp)) else None
        _record_failure(target, _keep_tmp, _e)
        return WriteResult(False, target, _keep_tmp, f"{type(_e).__name__}: {_e}", "", 0)
    _max_try = max(1, int(replace_retries or 1))
    _attempts = 0
    _last_exc = None
    for _i in range(_max_try):
        _attempts = _i + 1
        try:
            os.replace(_tmp, target)
            _last_exc = None
            break
        except OSError as _e:
            _last_exc = _e
            if _i < _max_try - 1:
                _sleep = _M49470_REPLACE_BACKOFF[
                    min(_i, len(_M49470_REPLACE_BACKOFF) - 1)]
                time.sleep(_sleep)
    if _last_exc is not None:
        _record_failure(target, _tmp, _last_exc)
        return WriteResult(False, target, _tmp,
                           f"{type(_last_exc).__name__}: {_last_exc}", "", _attempts)
    return WriteResult(True, target, None, None, "", _attempts)


def _m49470_atomic_write_bytes(path, data: bytes, *, fsync=None,
                               replace_retries: int = 3,
                               make_parents: bool = True,
                               explicit: bool = False, component: str = "",
                               backup: bool = False, timeout_ms=None,
                               _lock_held: bool = False,
                               _guard_status: str = "") -> WriteResult:
    _target = str(os.path.abspath(os.fspath(path)))
    _payload = bytes(data)
    _use_fsync = _m49470_fsync_on(fsync)
    _retries = int(replace_retries)
    if not _lock_held:
        _g_ok, _g_status, _g_err = _m49470_guard_check(
            _target, bool(explicit), str(component or "atomic_write_bytes"))
        if not _g_ok:
            return WriteResult(False, _target, None, _g_err,
                               _g_status or _guard_status, 0)
        _p_ok, _p_err = _m49470_ensure_parent(_target, bool(make_parents))
        if not _p_ok:
            _record_failure(_target, None, OSError(_p_err or "parent_dir_error"))
            return WriteResult(False, _target, None, _p_err, "", 0)
    if _lock_held:
        return _m49470_write_locked(_target, _payload, fsync=_use_fsync,
                                    replace_retries=_retries, backup=bool(backup))
    try:
        with lock_for(_target, timeout_ms=timeout_ms):
            return _m49470_write_locked(_target, _payload, fsync=_use_fsync,
                                        replace_retries=_retries, backup=bool(backup))
    except LockTimeoutError as _lt:
        _record_failure(_target, None, _lt)
        return WriteResult(False, _target, None, "lock_timeout", "", 0)
    except OSError as _e:
        _record_failure(_target, None, _e)
        return WriteResult(False, _target, None, f"{type(_e).__name__}: {_e}", "", 0)


def atomic_write_bytes(path, data, *, fsync=None, replace_retries: int = 3,
                       make_parents: bool = True, explicit: bool = False,
                       component: str = "", backup: bool = False,
                       timeout_ms=None, **kw) -> WriteResult:
    """原子写字节串（唯一 tmp + flush/fsync + os.replace 退避重试）。"""
    try:
        _bytes = bytes(data)
    except Exception as _e:
        silent_exc(_e, where="atomic_io::atomic_write_bytes.cast", level="warning")
        _record_failure(str(path), None, _e)
        return WriteResult(False, str(path), None,
                           f"{type(_e).__name__}: {_e}", "", 0)
    return _m49470_atomic_write_bytes(
        path, _bytes, fsync=fsync, replace_retries=replace_retries,
        make_parents=make_parents, explicit=explicit,
        component=component or "atomic_write_bytes", backup=backup,
        timeout_ms=timeout_ms)


def atomic_write_text(path, text, *, encoding: str = "utf-8",
                      newline: str = "\n", **kw) -> WriteResult:
    """原子写文本（默认 LF 不改写；newline='\\r\\n' 时显式转换）。"""
    try:
        _t = "" if text is None else str(text)
        if newline == "\r\n":
            _t = _t.replace("\r\n", "\n").replace("\n", "\r\n")
        _bytes = _t.encode(encoding)
    except Exception as _e:
        silent_exc(_e, where="atomic_io::atomic_write_text.encode", level="warning")
        _record_failure(str(path), None, _e)
        return WriteResult(False, str(path), None,
                           f"{type(_e).__name__}: {_e}", "", 0)
    _kw = dict(kw)
    _kw.setdefault("component", "atomic_write_text")
    return _m49470_atomic_write_bytes(
        path, _bytes, fsync=_kw.pop("fsync", None),
        replace_retries=_kw.pop("replace_retries", 3),
        make_parents=_kw.pop("make_parents", True),
        explicit=_kw.pop("explicit", False),
        component=_kw.pop("component", "atomic_write_text"),
        backup=_kw.pop("backup", False),
        timeout_ms=_kw.pop("timeout_ms", None))


def atomic_write_json(path, obj, *, indent=None, ensure_ascii: bool = False,
                      backup: bool = False, fsync=None,
                      replace_retries: int = 3, make_parents: bool = True,
                      explicit: bool = False, component: str = "",
                      encoding: str = "utf-8", default=None, **kw) -> WriteResult:
    """原子写 JSON（空/None/异常均返回 WriteResult，不抛）。"""
    try:
        _txt = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent,
                          default=default)
        _bytes = _txt.encode(encoding)
    except Exception as _e:
        silent_exc(_e, where="atomic_io::atomic_write_json.dump", level="warning")
        _record_failure(str(path), None, _e)
        return WriteResult(False, str(path), None,
                           f"{type(_e).__name__}: {_e}", "", 0)
    return _m49470_atomic_write_bytes(
        path, _bytes, fsync=fsync, replace_retries=replace_retries,
        make_parents=make_parents, explicit=explicit,
        component=component or "atomic_write_json", backup=backup,
        timeout_ms=kw.get("timeout_ms"))


def atomic_append_line(path, line, *, fsync=None, encoding: str = "utf-8",
                       make_parents: bool = True, explicit: bool = False,
                       component: str = "", timeout_ms=None,
                       **kw) -> WriteResult:
    """单行追加（open('a') + write(line+'\\n') + flush/fsync）；失败返回 ok=False。"""
    _target = str(os.path.abspath(os.fspath(path)))
    _g_ok, _g_status, _g_err = _m49470_guard_check(
        _target, bool(explicit), str(component or "atomic_append_line"))
    if not _g_ok:
        return WriteResult(False, _target, None, _g_err, _g_status, 0)
    _p_ok, _p_err = _m49470_ensure_parent(_target, bool(make_parents))
    if not _p_ok:
        _record_failure(_target, None, OSError(_p_err or "parent_dir_error"))
        return WriteResult(False, _target, None, _p_err, "", 0)
    _use_fsync = _m49470_fsync_on(fsync)
    try:
        if isinstance(line, (bytes, bytearray)):
            _data = bytes(line)
        else:
            _data = str("" if line is None else line).encode(encoding)
        if not _data.endswith(b"\n"):
            _data += b"\n"
    except Exception as _e:
        silent_exc(_e, where="atomic_io::atomic_append_line.encode", level="warning")
        _record_failure(_target, None, _e)
        return WriteResult(False, _target, None,
                           f"{type(_e).__name__}: {_e}", "", 0)
    try:
        with lock_for(_target, timeout_ms=timeout_ms):
            with open(_target, "ab") as _f:
                _f.write(_data)
                _f.flush()
                if _use_fsync:
                    os.fsync(_f.fileno())
        return WriteResult(True, _target, None, None, "", 0)
    except LockTimeoutError as _lt:
        _record_failure(_target, None, _lt)
        return WriteResult(False, _target, None, "lock_timeout", "", 0)
    except OSError as _e:
        _record_failure(_target, None, _e)
        return WriteResult(False, _target, None, f"{type(_e).__name__}: {_e}", "", 0)
    except Exception as _e:
        silent_exc(_e, where="atomic_io::atomic_append_line", level="warning")
        _record_failure(_target, None, _e)
        return WriteResult(False, _target, None, f"{type(_e).__name__}: {_e}", "", 0)


def atomic_update_json(path, mutate, *, default=None, **kw) -> WriteResult:
    """读-改-写在同一把 lock_for(path) 锁内（同线程可重入；不丢并发更新）。"""
    _target = str(os.path.abspath(os.fspath(path)))
    _explicit = bool(kw.get("explicit", False))
    _component = str(kw.get("component") or "atomic_update_json")
    _make_parents = bool(kw.get("make_parents", True))
    _fsync = _m49470_fsync_on(kw.get("fsync"))
    _retries = int(kw.get("replace_retries", 3))
    _timeout = kw.get("timeout_ms")
    _backup = bool(kw.get("backup", False))
    _indent = kw.get("indent")
    _ensure_ascii = bool(kw.get("ensure_ascii", False))
    _default = kw.get("default", None)
    if _default is None:
        _default = default if default is not None else {}
    _g_ok, _g_status, _g_err = _m49470_guard_check(
        _target, _explicit, _component)
    if not _g_ok:
        return WriteResult(False, _target, None, _g_err, _g_status, 0)
    _p_ok, _p_err = _m49470_ensure_parent(_target, _make_parents)
    if not _p_ok:
        _record_failure(_target, None, OSError(_p_err or "parent_dir_error"))
        return WriteResult(False, _target, None, _p_err, "", 0)
    try:
        with lock_for(_target, timeout_ms=_timeout):
            _data = None
            if os.path.isfile(_target):
                try:
                    with open(_target, encoding="utf-8") as _f:
                        _raw = _f.read()
                    _data = (copy.deepcopy(_default) if not _raw.strip()
                             else json.loads(_raw))
                except (OSError, ValueError) as _e:
                    silent_exc(_e, where="atomic_io::atomic_update_json.read", level="warning")
                    _record_failure(_target, None, _e)
                    return WriteResult(False, _target, None,
                                       f"{type(_e).__name__}: {_e}", "", 0)
            else:
                _data = copy.deepcopy(_default)
            try:
                _new = mutate(_data)
            except Exception as _e:
                silent_exc(_e, where="atomic_io::atomic_update_json.mutate", level="warning")
                _record_failure(_target, None, _e)
                return WriteResult(False, _target, None,
                                   f"{type(_e).__name__}: {_e}", "", 0)
            if _new is None:
                _new = _data
            try:
                _payload = json.dumps(
                    _new, ensure_ascii=_ensure_ascii, indent=_indent,
                    default=kw.get("default")).encode("utf-8")
            except Exception as _e:
                silent_exc(_e, where="atomic_io::atomic_update_json.dump", level="warning")
                _record_failure(_target, None, _e)
                return WriteResult(False, _target, None,
                                   f"{type(_e).__name__}: {_e}", "", 0)
            return _m49470_write_locked(
                _target, _payload, fsync=_fsync, replace_retries=_retries,
                backup=_backup)
    except LockTimeoutError as _lt:
        _record_failure(_target, None, _lt)
        return WriteResult(False, _target, None, "lock_timeout", "", 0)
    except OSError as _e:
        _record_failure(_target, None, _e)
        return WriteResult(False, _target, None, f"{type(_e).__name__}: {_e}", "", 0)


def get_atomic_io_health() -> dict:
    """★493.470 A196：原子写/锁健康字段（只读拷贝；供快照/测试）。"""
    with _FAIL_COUNT_LOCK:
        _fails = dict(ATOMIC_FAIL_COUNT)
        _last = {k: dict(v) for k, v in _ATOMIC_FAIL_LAST.items()}
    with _LOCK_STATE_GUARD:
        _degraded = bool(LOCK_DEGRADED)
        _mode = _LOCK_MODE
    return {"lock_degraded": _degraded, "LOCK_DEGRADED": _degraded,
            "lock_mode": _mode, "fail_count": _fails, "fail_last": _last,
            "path_lock_table_size": path_lock_table_size()}
