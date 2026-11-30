"""493.69 批 · gate6 存活检查去 psutil（纯 stdlib/c ​types）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools.m49353_cutover_gate import _gate6_pid_alive  # noqa: E402


def test_m49369_alive_self_pid():
    assert _gate6_pid_alive(os.getpid()) is True


def test_m49369_dead_pid():
    assert _gate6_pid_alive(999999) is False


def test_m49369_zero_and_none():
    assert _gate6_pid_alive(0) is False
    assert _gate6_pid_alive(None) is False


def test_m49369_no_psutil_dependency():
    """源码里不得再出现 `import psutil`（本批核心）。"""
    _src = open(os.path.join(_ROOT, "tools", "m49353_cutover_gate.py"),
                encoding="utf-8").read()
    # 只看**真实调用**（注释里会提到 import psutil 作为历史说明，不算依赖）
    assert "psutil.pid_exists" not in _src, "gate6 仍在依赖 psutil"
    assert "import psutil" not in _src.replace("`import psutil`", ""), \
        "仍有真实 import psutil"
    assert "_gate6_pid_alive" in _src
    assert "GetExitCodeProcess" in _src and "OpenProcess" in _src
