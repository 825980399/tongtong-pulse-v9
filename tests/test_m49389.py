"""493.89 批 · 打印分流根治 + 剩余未排项接线。"""
import io
import logging
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


# ══════════ 刀1（P0）：打印分流根治 ══════════

def test_m49389_knife1_silent_mixin_uses_pulse_child():
    """SilentLogMixin 必须用 `pulse` 命名空间的 getChild（不是裸 getLogger）。"""
    _s = _read("nucleus/logging/SilentLogMixin.py")
    assert 'logging.getLogger("pulse").getChild(' in _s
    # 不得再有裸 f-string 构造的非 pulse logger
    assert 'logging.getLogger(\n                f"{type(self).__module__}' not in _s


def test_m49389_knife1_log_lands_in_pulse_log(tmp_path):
    """端到端：SilentLogMixin 子类写 WARNING，必须能落到 `pulse` 的 handler。"""
    from nucleus.logging.SilentLogMixin import SilentLogMixin
    _pulse = logging.getLogger("pulse")
    _log = os.path.join(str(tmp_path), "pulse_probe.log")
    _fh = logging.FileHandler(_log, encoding="utf-8")
    _old_level = _pulse.level
    _pulse.addHandler(_fh)
    _pulse.setLevel(logging.DEBUG)

    class _P(SilentLogMixin):
        pass

    _marker = f"星轨打印分流验证_{int(time.time() * 1000)}"
    try:
        _P()._log("WARNING", _marker)
        _fh.flush()
    finally:
        _pulse.removeHandler(_fh)
        _fh.close()
        _pulse.setLevel(_old_level)
    _txt = io.open(_log, encoding="utf-8", errors="replace").read()
    assert _marker in _txt, "日志未落到 pulse handler"


def test_m49389_knife1_no_bare_getlogger_name():
    """生产路径不得遗留 `logging.getLogger(__name__)`（会传播到 root 丢日志）。"""
    _bad = []
    for _d in ("nucleus", "organs", "base", "functions", "hardware",
               "somatics", "utils"):
        _dd = os.path.join(_ROOT, _d)
        if not os.path.isdir(_dd):
            continue
        for _dp, _dn, _fns in os.walk(_dd):
            if "__pycache__" in _dp:
                continue
            for _fn in _fns:
                if not _fn.endswith(".py"):
                    continue
                _p = os.path.join(_dp, _fn)
                _s = io.open(_p, encoding="utf-8", errors="replace").read()
                if "logging.getLogger(__name__)" in _s:
                    _bad.append(os.path.relpath(_p, _ROOT))
    assert not _bad, f"仍有非 pulse logger: {_bad[:6]}"


def test_m49389_knife1_pulse_child_parent_chain():
    """`pulse.x.y` 必须在 `pulse` **命名空间下**（父链最终到 pulse，handler 才生效）。

    注意：`getChild("a.b.c")` 的**直接** parent 是 `pulse.a`（按点分层），
    不是 `pulse` 本身；所以断言「名字前缀 + 沿 parent 链能走到 pulse」。
    """
    _pulse = logging.getLogger("pulse")
    _child = logging.getLogger("pulse").getChild("nucleus.logging.SilentLogMixin.X")
    assert _child.name.startswith("pulse.")
    _cur = _child
    _hops = 0
    while _cur is not None and _hops < 10:
        if _cur is _pulse:
            break
        _cur = _cur.parent
        _hops += 1
    assert _cur is _pulse, f"父链未到达 pulse：{_child.name}"


def test_m49389_knife1_key_files_patched():
    """任务书点名的 5 个文件 + 补扫的 9 个文件都必须已改。"""
    _files = [
        "nucleus/logging/SilentLogMixin.py",
        "nucleus/logger.py",
        "organs/brain/PulseInnerWorld.py",
        "organs/body/PulseLung.py",
        "nucleus/ssrf_guard.py",
        "nucleus/drop_tracker.py",
        "nucleus/qica/QICA.py",
        "nucleus/self_awareness/quality_score_v2.py",
        "nucleus/semantic/sem_failure_note.py",
        "nucleus/semantic/VectorStore.py",
        "nucleus/world_model/expectation_ledger.py",
        "organs/brain/PulseCortex.py",
        "organs/brain/pulse_inner_world_creative.py",
        "organs/brain/pulse_inner_world_knowledge.py",
    ]
    for _f in _files:
        _s = _read(_f)
        assert 'getLogger("pulse").getChild' in _s, f"{_f} 未改"
