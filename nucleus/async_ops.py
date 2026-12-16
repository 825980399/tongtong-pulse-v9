# -*- coding: utf-8 -*-
"""★493.375 刀2(A127 第一步)：进程内共享有界异步池（常驻 daemon worker，可拒绝/同 key 单飞/超时丢弃）。"""
from __future__ import annotations

import logging
import queue
import threading
import time

from nucleus._silent_except import silent_exc

_log = logging.getLogger("pulse")

M493375_ASYNC_MAX_WORKERS = 4
M493375_ASYNC_MAX_QUEUE = 16


class BoundedAsyncExecutor:
    def __init__(self, max_workers: int = M493375_ASYNC_MAX_WORKERS,
                 max_queue: int = M493375_ASYNC_MAX_QUEUE):
        self.max_workers = max(1, int(max_workers or 1))
        self.max_queue = max(1, int(max_queue or 1))
        self._q: queue.Queue = queue.Queue(maxsize=self.max_queue)
        self._lock = threading.Lock()
        self._pending: set = set()
        self._stop = threading.Event()
        self._workers = []
        for i in range(self.max_workers):
            t = threading.Thread(target=self._worker, name=f"A127-Async-{i}", daemon=True)
            t.start()
            self._workers.append(t)

    def submit(self, key, fn, *args, deadline_s=None, on_done=None, on_timeout=None, **kwargs):
        _k = key if key is not None else f"anon-{id(fn)}-{time.monotonic_ns()}"
        with self._lock:
            if _k in self._pending:
                return {"status": "accepted", "dedup": True, "key": _k}
            item = (_k, fn, args, kwargs, deadline_s, on_done, on_timeout)
            try:
                self._q.put_nowait(item)
            except queue.Full:
                _log.warning("[A127_ASYNC_REJECT] key=%s queue=%d workers=%d",
                             _k, self._q.qsize(), self.max_workers)
                return {"status": "rejected", "reason": "queue_full", "key": _k}
            self._pending.add(_k)
            return {"status": "accepted", "dedup": False, "key": _k, "queued": self._q.qsize()}

    def _worker(self):
        while True:
            item = self._q.get()
            if item is None:
                break
            _k, fn, args, kwargs, deadline_s, on_done, on_timeout = item
            _t0 = time.monotonic()
            _res = None
            _err = None
            try:
                _res = fn(*args, **kwargs)
            except Exception as _e:
                _err = _e
                _log.error("[A127_ASYNC_ERROR] key=%s err=%s: %s",
                           _k, type(_e).__name__, str(_e)[:200])
            _elapsed = time.monotonic() - _t0
            try:
                with self._lock:
                    self._pending.discard(_k)
            except Exception as _pe:
                silent_exc(_pe, "async_ops.pending_discard", level="debug")
            _timed_out = bool(deadline_s is not None and _elapsed > float(deadline_s))
            try:
                if _timed_out:
                    _log.warning("[A127_ASYNC_TIMEOUT] key=%s elapsed=%.3fs deadline=%.3fs",
                                 _k, _elapsed, float(deadline_s))
                    if on_timeout is not None:
                        on_timeout()
                elif on_done is not None:
                    on_done(_res if _err is None else {"status": "error", "error": str(_err)})
                    _log.info("[A127_ASYNC_DONE] key=%s elapsed=%.3fs", _k, _elapsed)
                else:
                    _log.info("[A127_ASYNC_DONE] key=%s elapsed=%.3fs", _k, _elapsed)
            except Exception as _ce:
                _log.error("[A127_ASYNC_CALLBACK_ERROR] key=%s err=%s: %s",
                           _k, type(_ce).__name__, str(_ce)[:200])
            finally:
                try:
                    self._q.task_done()
                except Exception as _te:
                    silent_exc(_te, "async_ops.task_done", level="debug")

    def shutdown(self, timeout: float = 2.0):
        self._stop.set()
        for _ in self._workers:
            try:
                self._q.put_nowait(None)
            except queue.Full as _fe:
                silent_exc(_fe, "async_ops.shutdown.sentinel", level="debug")
        for t in self._workers:
            t.join(timeout=timeout)
        self._workers = []
        with self._lock:
            self._pending.clear()


_default_executor: BoundedAsyncExecutor | None = None
_default_lock = threading.Lock()


def get_default_executor() -> BoundedAsyncExecutor:
    global _default_executor
    if _default_executor is None:
        with _default_lock:
            if _default_executor is None:
                _default_executor = BoundedAsyncExecutor(
                    max_workers=M493375_ASYNC_MAX_WORKERS,
                    max_queue=M493375_ASYNC_MAX_QUEUE)
    return _default_executor


def reset_default_executor_for_tests() -> None:
    global _default_executor
    with _default_lock:
        ex, _default_executor = _default_executor, None
    if ex is not None:
        ex.shutdown()
