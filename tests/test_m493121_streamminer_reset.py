# -*- coding: utf-8 -*-
"""★493.121 刀3（M-5）：`shutdown_stream_miner` 复位入锁 —— 4 例（任务书 §4.4）。

关键：`_miner` 的「读+置空」在 `_miner_lock` 内；`_sd()` **必须在锁外**
（否则 shutdown 内部回调 `get_stream_miner()` 会在非可重入锁上自死锁）。

⚠ 事实：`StreamMiner` 类本身没有 `shutdown`/`stop`，本函数实际只做「置 None」。
本测试用**假实例**验证竞态与锁外调用，不触碰真实 StreamMiner 的构造。
"""
from __future__ import annotations

import os
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.genesis import StreamMiner as _SM  # noqa: E402


class _FakeMiner:
    """有 `shutdown` 的假实例（计数 + 可选副作用）。"""

    def __init__(self, on_shutdown=None):
        self.calls = 0
        self._on_shutdown = on_shutdown

    def shutdown(self):
        self.calls += 1
        if self._on_shutdown is not None:
            self._on_shutdown()


def _reset():
    with _SM._miner_lock:
        _SM._miner = None


def test_d3_concurrent_get_and_shutdown():
    """8 线程并发 get + shutdown 各 300 次 ⇒ 无异常、最后 get 能拿到非 None。"""
    _reset()
    _errs = []

    def _worker():
        try:
            for _ in range(300):
                _SM.get_stream_miner()
                _SM.shutdown_stream_miner()
        except Exception as _e:  # noqa: BLE001
            _errs.append("%s: %s" % (type(_e).__name__, _e))

    _ts = [threading.Thread(target=_worker) for _ in range(8)]
    for _t in _ts:
        _t.start()
    for _t in _ts:
        _t.join()

    assert not _errs, _errs[:3]
    assert _SM.get_stream_miner() is not None, "最后 get 必须能拿到实例"


def test_d3_double_shutdown_calls_once():
    """两线程同时 shutdown ⇒ 假实例的 `shutdown()` 只被调 1 次。"""
    _reset()
    _fake = _FakeMiner()
    _SM._miner = _fake
    _barrier = threading.Barrier(2, timeout=5.0)

    def _worker():
        _barrier.wait()
        _SM.shutdown_stream_miner()

    _ts = [threading.Thread(target=_worker) for _ in range(2)]
    for _t in _ts:
        _t.start()
    for _t in _ts:
        _t.join()

    assert _fake.calls == 1, "双 shutdown 只能生效一次，实际 %d" % _fake.calls
    assert _SM._miner is None


def test_d3_new_instance_not_overwritten():
    """覆盖窗口：shutdown 期间另一线程建了新实例 ⇒ 返回后 `_miner` 仍是新实例。"""
    _reset()
    _new = _FakeMiner()

    def _on_sd():
        # 模拟「置空之后、shutdown 返回之前」另一个线程 get 建了新实例
        time.sleep(0.05)
        with _SM._miner_lock:
            if _SM._miner is None:
                _SM._miner = _new

    _SM._miner = _FakeMiner(on_shutdown=_on_sd)
    _SM.shutdown_stream_miner()
    assert _SM._miner is _new, "新实例不得被复位的 None 覆盖"


def test_d3_no_deadlock_when_shutdown_reenters():
    """`shutdown()` 内部回调 `get_stream_miner()` ⇒ 必须 3 秒内返回（证明锁外调用）。"""
    _reset()
    _holder = {"inst": None}

    def _on_sd():
        _holder["inst"] = _SM.get_stream_miner()   # 若 shutdown 在锁内 ⇒ 自死锁

    _SM._miner = _FakeMiner(on_shutdown=_on_sd)
    _t0 = time.time()
    _th = threading.Thread(target=_SM.shutdown_stream_miner, daemon=True)
    _th.start()
    _th.join(3.0)
    _dt = time.time() - _t0

    assert not _th.is_alive(), "shutdown 自死锁（超过 3s 未返回）"
    assert _dt < 3.0
    assert _holder["inst"] is not None
