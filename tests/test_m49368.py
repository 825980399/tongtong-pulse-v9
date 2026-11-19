"""493.68 批 · gate6 新鲜度守卫 + 债务清单路径候选回退。"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tools import m49353_cutover_gate as gate  # noqa: E402


def _env(tmp_path, monkeypatch, pid, ts, uptime=10 * 86400, rss=6000,
         proc_gen="pidX@20260101-000000"):
    _m = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_m, exist_ok=True)
    with open(os.path.join(_m, "health_snapshot.json"), "w", encoding="utf-8") as _f:
        json.dump({"pid": pid, "proc_gen": proc_gen, "timestamp": ts,
                   "memory": {"uptime_sec": uptime, "process_rss_mb": rss}}, _f)
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))


# ══════════ 刀1：gate6 进程存活 + 新鲜度守卫 ══════════

def test_m49368_knife1_dead_and_stale_unavailable(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, pid=999999, ts=time.time() - 3600)
    _ok, _d = gate._gate6()
    assert _ok is False
    assert _d.startswith("UNAVAILABLE"), _d
    assert "alive=False" in _d and "fresh=False" in _d


def test_m49368_knife1_alive_but_stale_unavailable(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, pid=os.getpid(), ts=time.time() - 3600)
    _ok, _d = gate._gate6()
    assert _ok is False and _d.startswith("UNAVAILABLE"), _d
    assert "fresh=False" in _d


def test_m49368_knife1_missing_proc_gen_unavailable(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, pid=os.getpid(), ts=time.time(), proc_gen="")
    _ok, _d = gate._gate6()
    assert _ok is False and _d.startswith("UNAVAILABLE"), _d


def test_m49368_knife1_alive_and_fresh_keeps_old_logic(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch, pid=os.getpid(), ts=time.time(),
         uptime=10 * 86400, rss=6000)
    _ok, _d = gate._gate6()
    assert _ok is True, _d
    assert "uptime=10.0 天" in _d


def test_m49368_knife1_main_three_states(tmp_path, monkeypatch):   # noqa: D103
    """main() 汇总行必须区分 UNAVAILABLE 与 FAIL。"""
    _env(tmp_path, monkeypatch, pid=999999, ts=time.time() - 3600)
    _rc = gate.main()
    assert _rc == 1
    _p = os.path.join(str(tmp_path), "m49353_cutover_gate.json")
    _rep = json.load(open(_p, encoding="utf-8"))
    _g6 = next(x for x in _rep["gates"] if x["gate"] == 6)
    assert _g6["status"] == "unavailable", _g6
    assert _g6["passed"] is False
