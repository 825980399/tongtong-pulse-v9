# -*- coding: utf-8 -*-
"""★493.295 刀3：感官桥 readline 读超时（线程 + 队列，不杀进程）。"""
from __future__ import annotations

import subprocess
import sys
import threading
import time

import nucleus.senses.sensory_bridge as sb


def _reader(code: str, cmd: str = "t"):
    p = subprocess.Popen([sys.executable, "-c", code],
                         stdout=subprocess.PIPE, text=True)
    return p, sb._M295StdoutReader(p.stdout, cmd=cmd).start()


def test_slow_child_returns_empty_within_timeout():
    p, r = _reader("import time,sys; time.sleep(30); print('x'); sys.stdout.flush()", "slow")
    try:
        _before = sb._M295_READ_TIMEOUTS
        t0 = time.time()
        line = r.readline(5.0)
        _dt = time.time() - t0
        assert line == ""
        assert 4.0 <= _dt <= 6.5, f"读超时耗时异常: {_dt:.2f}s"
        assert sb._M295_READ_TIMEOUTS == _before + 1
        assert p.poll() is None, "超时不得杀进程"
    finally:
        p.kill()
        p.wait()


def test_normal_child_reads_three_lines_in_order():
    p, r = _reader("import sys\nfor i in range(3): print('line%d' % i); sys.stdout.flush()", "ok")
    try:
        _before = sb._M295_READ_TIMEOUTS
        assert [r.readline(5.0).strip() for _ in range(3)] == ["line0", "line1", "line2"]
        assert sb._M295_READ_TIMEOUTS == _before, "正常读取不得产生超时"
    finally:
        p.wait()


def test_no_thread_leak_on_repeated_reads():
    p, r = _reader("import time; time.sleep(10)", "reuse")
    try:
        _before = threading.active_count()
        for _ in range(20):
            r.readline(0.1)
        assert threading.active_count() == _before, "重复读不得新增线程"
    finally:
        p.kill()
        p.wait()
