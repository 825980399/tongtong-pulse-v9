# -*- coding: utf-8 -*-
"""★493.145 反向用例：父进程存活性探测三态（存活 / 已死 / 不发信号）。

关键：`os.kill(pid, 0)` 在 Windows 上等价于 `GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid)`
—— 会给目标进程发 Ctrl+C。本测试的核心断言就是「探测不发信号」。
"""
from __future__ import annotations

import os
import sys
import signal
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SENSES = os.path.join(_ROOT, "tools", "senses")
for _p in (_ROOT, _SENSES):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import sensory_bridge_daemon as _dm


class TestM493145ParentAlive(unittest.TestCase):
    def test_01_alive_self(self):
        self.assertTrue(_dm._parent_alive(os.getpid()))

    def test_02_dead_nonexistent(self):
        self.assertFalse(_dm._parent_alive(99999999))

    def test_03_ppid_zero_conservative(self):
        self.assertTrue(_dm._parent_alive(0))

    def test_04_probe_does_not_signal(self):
        """核心：调 _parent_alive 绝不能给目标进程发信号（旧实现会发 Ctrl+C）。"""
        _hits = []

        def _h(sig, frame):
            _hits.append(sig)

        _old = signal.signal(signal.SIGINT, _h)
        try:
            for _ in range(3):
                self.assertTrue(_dm._parent_alive(os.getpid()))
        finally:
            signal.signal(signal.SIGINT, _old)
        self.assertEqual(_hits, [], f"探测过程中收到了信号: {_hits}")

    def test_05_no_os_kill_zero_in_source(self):
        """静态（AST 级）：两份源码里不得再有**可执行**的 os.kill(pid, 0)。

        用 AST 而不是文本 grep —— 文档字符串里写「禁用 os.kill(pid,0)」是说明，不是调用。
        """
        import ast
        for _rel in ("tools/senses/sensory_bridge_daemon.py",
                     "nucleus/evolution/task_ledger.py"):
            _p = os.path.join(_ROOT, _rel)
            with open(_p, encoding="utf-8") as _f:
                _src = _f.read()
            _tree = ast.parse(_src, filename=_p)
            for _node in ast.walk(_tree):
                if not isinstance(_node, ast.Call):
                    continue
                _f = _node.func
                _is_os_kill = (isinstance(_f, ast.Attribute) and _f.attr == "kill"
                               and isinstance(_f.value, ast.Name) and _f.value.id == "os")
                if not _is_os_kill or len(_node.args) < 2:
                    continue
                _sig = _node.args[1]
                if isinstance(_sig, ast.Constant) and _sig.value == 0:
                    self.fail(f"{_rel}:{_node.lineno} 仍有可执行 os.kill(pid, 0)")

    def test_06_task_ledger_pid_state(self):
        from nucleus.evolution import task_ledger as _tl
        self.assertEqual(_tl._pid_state(os.getpid()), "alive")
        self.assertEqual(_tl._pid_state(99999999), "dead")


if __name__ == "__main__":
    unittest.main(verbosity=2)
