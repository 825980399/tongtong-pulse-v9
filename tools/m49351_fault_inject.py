#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.51 刀4：故障注入工具（5 场景）。

场景：
  1. ``disk_full``         —— StateCommitter 落盘 ENOSPC（**只在临时目录/monkeypatch**，绝不碰真实盘）
  2. ``disk_readonly``     —— 落盘 PermissionError（同上）
  3. ``cpu_spike``         —— N 个忙循环线程短时抢占，验证主线程仍能完成提交
  4. ``organ_death``       —— 假死/崩溃两级器官状态，验证软恢复与诚实失败
  5. ``llm_network_down``  —— socket/网络不可达，验证本地 fastpath 仍可答（降级不崩）

安全铁律：
  * ``ENABLE_FAULT_INJECTION`` 默认 True，仅非生产维护窗允许；
  * **活体装配态（PulseCore._instance 非空）默认拒绝**，需显式 ``--allow-production``；
  * 磁盘满/只读只做 monkeypatch，**不写真实系统盘**。

用法：
    python -X utf8 tools/m49351_fault_inject.py                 # 5 场景，观察 5s
    python -X utf8 tools/m49351_fault_inject.py --observe-sec 60 # 生产演练口径
    python -X utf8 tools/m49351_fault_inject.py --scenario disk_full
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT_DIR = os.path.join(_ROOT, "tmp")
_SCENARIOS = ("disk_full", "disk_readonly", "cpu_spike", "organ_death",
              "llm_network_down")


def _fault_on() -> bool:
    try:
        import config as _c
        return bool(getattr(_c, "ENABLE_FAULT_INJECTION", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.flag", level="debug")
        return True


def _in_production() -> bool:
    """活体装配态判定：PulseCore._instance 存在即视为生产运行态。"""
    try:
        from nucleus.pulse.PulseCore import PulseCore
        return getattr(PulseCore, "_instance", None) is not None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.prod_probe", level="debug")
        return False


def _observe(sec: float) -> None:
    """观察窗：只 sleep，不阻塞注入线程（等待故障效应显现）。"""
    if sec > 0:
        time.sleep(sec)


def _scenario_disk_full(tmp: str, observe: float) -> dict:
    """落盘 ENOSPC：commit 必须显式失败（不静默丢数据），WAL 仍留痕。"""
    import nucleus.state_committer as _sc

    _orig = _sc.StateCommitter._write_state

    def _boom(self, payload):
        raise OSError(errno.ENOSPC, "No space left on device (injected)")

    _sc.StateCommitter._write_state = _boom
    _raised = False
    _c = _sc.StateCommitter(os.path.join(tmp, "lf.json"),
                            wal_path=os.path.join(tmp, "lf.wal"),
                            manifest_path=os.path.join(tmp, "manifest.json"))
    try:
        _c.commit({"scenario": "disk_full"})
    except OSError as _e:  # noqa: BLE001
        # 注入场景的预期失败：记 debug 留痕（不静默），不影响 passed 判定
        silent_exc(_e, where="m49351_fault_inject.disk_full.commit", level="debug")
        _raised = True
    finally:
        _sc.StateCommitter._write_state = _orig
    _observe(observe)
    _wal_rows = 0
    try:
        with open(os.path.join(tmp, "lf.wal"), encoding="utf-8") as _f:
            _wal_rows = sum(1 for _l in _f if _l.strip())
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.disk_full.wal", level="debug")
    return {"passed": _raised,
            "detail": "commit 显式 OSError（未静默丢数据）" if _raised
                      else "commit 未抛错 —— 磁盘满被静默吞掉",
            "metrics": {"wal_rows": _wal_rows, "raised": _raised}}


def _scenario_disk_readonly(tmp: str, observe: float) -> dict:
    """落盘只读：commit 必须显式失败。"""
    import nucleus.state_committer as _sc

    _orig = _sc.StateCommitter._write_state

    def _boom(self, payload):
        raise PermissionError(errno.EROFS, "Read-only file system (injected)")

    _sc.StateCommitter._write_state = _boom
    _raised = False
    _c = _sc.StateCommitter(os.path.join(tmp, "ro.json"),
                            wal_path=os.path.join(tmp, "ro.wal"),
                            manifest_path=os.path.join(tmp, "ro_manifest.json"))
    try:
        _c.commit({"scenario": "disk_readonly"})
    except PermissionError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.disk_readonly.commit", level="debug")
        _raised = True
    finally:
        _sc.StateCommitter._write_state = _orig
    _observe(observe)
    return {"passed": _raised,
            "detail": "commit 显式 PermissionError" if _raised
                      else "commit 未抛错 —— 只读被静默吞掉",
            "metrics": {"raised": _raised}}


def _scenario_cpu_spike(tmp: str, observe: float, workers: int = 4) -> dict:
    """CPU 抢占：忙循环线程短时占满，验证主线程仍能完成一次 WAL 提交。"""
    import nucleus.state_committer as _sc

    _stop = threading.Event()

    def _burn():
        while not _stop.is_set():
            _x = 0
            for _i in range(20000):
                _x += _i * _i

    _ts = [threading.Thread(target=_burn, daemon=True) for _ in range(workers)]
    [_t.start() for _t in _ts]
    _t0 = time.time()
    _ok = False
    _err = None
    _lat: list[float] = []
    try:
        _c = _sc.StateCommitter(os.path.join(tmp, "cpu.json"),
                                wal_path=os.path.join(tmp, "cpu.wal"),
                                manifest_path=os.path.join(tmp, "cpu_manifest.json"))
        _r = _c.commit({"scenario": "cpu_spike"}, source="fault-inject")
        _ok = int(_r.get("version") or 0) >= 1
        # 493.53 刀5：观察窗内持续提交，采集延迟分布（p95 而非单次耗时）
        _w0 = time.time()
        while observe > 0 and (time.time() - _w0) < observe:
            _s = time.time()
            _c.commit({"i": len(_lat)}, source="fault-inject-load")
            _lat.append((time.time() - _s) * 1000)
            time.sleep(0.1)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.cpu_spike", level="warning")
        _err = type(_e).__name__
    _elapsed = round(time.time() - _t0, 3)
    _stop.set()
    [_t.join(timeout=2) for _t in _ts]
    _p95 = (sorted(_lat)[min(len(_lat) - 1, int(len(_lat) * 0.95))]
            if _lat else 0.0)
    return {"passed": _ok and bool(_lat),
            "detail": ("高并发下 commit 仍成功（含 p95 延迟）" if _ok
                       else f"commit 失败: {_err}"),
            "metrics": {"workers": workers, "commit_elapsed_ms": _elapsed * 1000,
                        "samples": len(_lat),
                        "latency_p95_ms": round(_p95, 2),
                        "latency_max_ms": round(max(_lat), 2) if _lat else 0.0}}


def _scenario_organ_death(tmp: str, observe: float) -> dict:
    """器官死亡：假死 → 软恢复 True；实例不可达 → 诚实 False。"""
    from organs.core.PulseEmergencyHandler import PulseEmergencyHandler
    import organs.brain.PulseInnerWorld as _piw

    class _FakeOrgan:
        def __init__(self):
            self.is_running = False
            self.status = "fused"
            self._error_count = 3
            self._fuse_until = 999.0
            self._queue = [1, 2]
            self.heartbeats = []

        def on_pulse(self, pulse):
            self.heartbeats.append(pulse)

    class _Ref:
        def __init__(self, organs):
            self._framework_ref = type("_R", (), {"organs": organs})()

    _h = PulseEmergencyHandler("紧急处理")
    _old = getattr(_piw.PulseInnerWorld, "_instance", None)
    _organ = _FakeOrgan()
    _piw.PulseInnerWorld._instance = _Ref({"心脏": _organ})
    try:
        _soft = _h._attempt_recovery("organ_failure", "心脏")
        _hb = len(_organ.heartbeats)
        _piw.PulseInnerWorld._instance = _Ref({"胃": _FakeOrgan()})
        _crashed = _h._attempt_recovery("organ_failure", "心脏")
    finally:
        if _old is not None:
            _piw.PulseInnerWorld._instance = _old
        else:
            try:
                del _piw.PulseInnerWorld._instance
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="m49351_fault_inject.organ.cleanup", level="debug")
    # 493.53 刀5：观察窗内每 10s 补一次心跳（证明「软恢复后心跳可继续」而非只补一次）
    from nucleus.const import HeartEvent
    _hb = len(_organ.heartbeats)
    _w0 = time.time()
    while observe > 0 and (time.time() - _w0) < observe:
        time.sleep(min(10.0, max(0.01, observe - (time.time() - _w0))))
        try:
            _organ.on_pulse({"event_type": str(HeartEvent.BEAT),
                             "payload": {"beat": _hb}, "priority": 1, "layer": "L0"})
            _hb += 1
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49351_fault_inject.organ_death.hb", level="debug")
    # observe>0（默认 60s）要求观察窗内心跳持续 >1；observe=0 快速自检只要求补过 1 次
    _hb_ok = (_hb > 1) if observe > 0 else (_hb >= 1)
    _ok = bool(_soft) and _crashed is False and _hb_ok
    return {"passed": _ok,
            "detail": ("假死软恢复 True、崩溃诚实 False、观察窗内心跳持续" if _ok
                       else f"soft={_soft} crashed={_crashed} heartbeats={_hb}"),
            "metrics": {"soft_recover": bool(_soft), "heartbeats": _hb,
                        "crashed_honest_false": _crashed is False}}


def _scenario_llm_network_down(tmp: str, observe: float) -> dict:
    """网络中断：socket 不可达时本地 fastpath 仍能给出答案（降级不崩）。"""
    _orig = socket.create_connection

    def _boom(*a, **kw):
        raise ConnectionRefusedError("network down (injected)")

    socket.create_connection = _boom
    _ans = None
    _err = None
    try:
        from nucleus.self_index.fastpath import self_query_fastpath_explain
        _ex = self_query_fastpath_explain("心脏状态怎么样")
        _ans = (_ex or {}).get("answer")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.network.fastpath", level="warning")
        _err = type(_e).__name__
    finally:
        socket.create_connection = _orig
    _observe(observe)
    _ok = bool(_ans)
    return {"passed": _ok,
            "detail": ("断网时本地 fastpath 仍可答" if _ok
                       else f"本地兜底缺失: {_err}"),
            "metrics": {"answer_len": len(_ans or ""), "error": _err}}


_HANDLERS = {
    "disk_full": _scenario_disk_full,
    "disk_readonly": _scenario_disk_readonly,
    "cpu_spike": _scenario_cpu_spike,
    "organ_death": _scenario_organ_death,
    "llm_network_down": _scenario_llm_network_down,
}


def run(scenarios=None, observe_sec: float = 5.0,
        allow_production: bool = False, out_dir: str | None = None) -> list[dict]:
    _names = list(scenarios or _SCENARIOS)
    if not _fault_on():
        raise RuntimeError("ENABLE_FAULT_INJECTION=False，故障注入已禁用")
    if _in_production() and not allow_production:
        raise RuntimeError("检测到活体装配态（PulseCore._instance 非空）："
                           "默认拒绝注入，需 --allow-production")
    _out = out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _results = []
    for _name in _names:
        _tmp = tempfile.mkdtemp(prefix=f"m49351_{_name}_")
        _t0 = time.time()
        try:
            _r = _HANDLERS[_name](_tmp, observe_sec)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where=f"m49351_fault_inject.{_name}", level="warning")
            _r = {"passed": False, "detail": f"场景异常: {type(_e).__name__}",
                  "metrics": {}}
        _rec = {"scenario": _name, "injected": True,
                "observed_sec": observe_sec,
                "elapsed_sec": round(time.time() - _t0, 2),
                "restored": True, **_r,
                "ts": round(time.time(), 3)}
        _p = os.path.join(_out, f"m49351_fault_{_name}.json")
        with open(_p, "w", encoding="utf-8") as _f:
            json.dump(_rec, _f, ensure_ascii=False, indent=2)
        _rec["report_path"] = _p
        _results.append(_rec)
    return _results


# ══════════════════════════════════════════════════════════════════
# 493.52 刀7：8 个崩溃窗口 + 崩溃循环（只碰临时目录，绝不碰活体）
# ══════════════════════════════════════════════════════════════════

_WINDOW_NAMES = {
    1: "wal_append_half_line",
    2: "wal_fsync_before_state",
    3: "state_tmp_before_replace",
    4: "state_replace_before_manifest",
    5: "manifest_rename_before_replace",
    6: "manifest_replace_before_truncate",
    7: "wal_truncate_tmp_before_replace",
    8: "wal_rolled_to_gen1",
}

_CHILD_CODE = """
import os, sys
sys.path.insert(0, r"__ROOT__")
from nucleus.state_committer import StateCommitter
_t, _i = sys.argv[1], int(sys.argv[2])
_c = StateCommitter(os.path.join(_t, "lf.json"),
                    wal_path=os.path.join(_t, "lf.wal"),
                    manifest_path=os.path.join(_t, "manifest.json"))
_c.commit({"i": _i}, source="crash-loop")
os.kill(os.getpid(), 9)      # Windows: TerminateProcess（真崩溃）
"""


def _new_committer(tmp: str):
    from nucleus.state_committer import StateCommitter
    return StateCommitter(os.path.join(tmp, "lf.json"),
                          wal_path=os.path.join(tmp, "lf.wal"),
                          manifest_path=os.path.join(tmp, "manifest.json"))


def _seed(tmp: str, n: int = 1) -> None:
    _c = _new_committer(tmp)
    for _i in range(n):
        _c.commit({"seed": _i}, source="seed")


# ── 8 个崩溃窗口 ──

def _window_1(tmp):
    """WAL append 半行 → 跳过坏行 + 落 .bad。"""
    _seed(tmp, 1)
    with open(os.path.join(tmp, "lf.wal"), "a", encoding="utf-8") as _f:
        _f.write('{"half":' + "\n")
    _r = _new_committer(tmp).recover()
    _bad_file = os.path.join(tmp, "lf.wal.bad")
    _ok = (_r.get("bad_wal_lines", 0) >= 1 and os.path.isfile(_bad_file)
           and _r.get("version") == 1)
    return {"passed": bool(_ok), "recover": _r,
            "bad_file": os.path.isfile(_bad_file)}


def _window_2(tmp):
    """WAL fsync 后、状态写前崩溃 → wal_replay。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 1)
    _orig = _sc.StateCommitter._write_state

    def _boom(self, payload):
        raise OSError("inject: state write")

    _sc.StateCommitter._write_state = _boom
    try:
        _new_committer(tmp).commit({"v": 2}, source="w2-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_2", level="debug")
    finally:
        _sc.StateCommitter._write_state = _orig
    _r = _new_committer(tmp).recover()
    return {"passed": _r.get("reason") == "wal_replay" and _r.get("version") == 2,
            "recover": _r}


def _window_3(tmp):
    """状态 tmp 已写、replace 前崩溃 → wal_replay。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 1)
    _orig = _sc.os.replace

    def _replace(src, dst, *a, **kw):
        if str(dst).endswith("lf.json"):
            raise OSError("inject: state replace")
        return _orig(src, dst, *a, **kw)

    _sc.os.replace = _replace
    try:
        _new_committer(tmp).commit({"v": 2}, source="w3-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_3", level="debug")
    finally:
        _sc.os.replace = _orig
    _r = _new_committer(tmp).recover()
    return {"passed": _r.get("reason") == "wal_replay" and _r.get("version") == 2,
            "recover": _r}


def _window_4(tmp):
    """状态 replace 后、manifest 前崩溃 → manifest 重建（不降级）。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 1)
    _orig = _sc.StateCommitter._write_manifest

    def _boom(self, row):
        raise OSError("inject: manifest write")

    _sc.StateCommitter._write_manifest = _boom
    try:
        _new_committer(tmp).commit({"v": 2}, source="w4-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_4", level="debug")
    finally:
        _sc.StateCommitter._write_manifest = _orig
    _r = _new_committer(tmp).recover()
    _ok = (_r.get("reason") in ("manifest_rebuilt", "manifest_from_bak")
           and not _r.get("readonly") and _r.get("version") == 2)
    return {"passed": bool(_ok), "recover": _r}


def _window_5(tmp):
    """manifest rename 后、replace 前崩溃 → .bak 校验 → 重建。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 2)
    _orig = _sc.os.replace

    def _replace(src, dst, *a, **kw):
        # 只让「tmp → manifest.json」失败，允许「manifest → .bak」成功（模拟 rename 后崩）
        if str(dst).endswith("manifest.json"):
            raise OSError("inject: manifest replace")
        return _orig(src, dst, *a, **kw)

    _sc.os.replace = _replace
    try:
        _new_committer(tmp).commit({"v": 3}, source="w5-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_5", level="debug")
    finally:
        _sc.os.replace = _orig
    _r = _new_committer(tmp).recover()
    _ok = (_r.get("reason") in ("manifest_from_bak", "manifest_rebuilt")
           and not _r.get("readonly"))
    return {"passed": bool(_ok), "recover": _r}


def _window_6(tmp):
    """manifest replace 后、WAL 截断前崩溃 → 正常，下次截断。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 1)
    _orig = _sc.StateCommitter._truncate_wal

    def _boom(self):
        raise OSError("inject: truncate")

    _sc.StateCommitter._truncate_wal = _boom
    try:
        _new_committer(tmp).commit({"v": 2}, source="w6-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_6", level="debug")
    finally:
        _sc.StateCommitter._truncate_wal = _orig
    _r = _new_committer(tmp).recover()
    return {"passed": _r.get("reason") == "already_current" and _r.get("version") == 2,
            "recover": _r}


def _window_7(tmp):
    """WAL 截断 tmp 后、replace 前崩溃 → 原 WAL 完整。"""
    import nucleus.state_committer as _sc
    _seed(tmp, 1)
    _orig = _sc.os.replace

    def _replace(src, dst, *a, **kw):
        if str(dst).endswith("lf.wal"):
            raise OSError("inject: wal truncate replace")
        return _orig(src, dst, *a, **kw)

    _sc.os.replace = _replace
    try:
        _new_committer(tmp).commit({"v": 2}, source="w7-crash")
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.window_7", level="debug")
    finally:
        _sc.os.replace = _orig
    _r = _new_committer(tmp).recover()
    _wal_ok = os.path.isfile(os.path.join(tmp, "lf.wal"))
    return {"passed": _r.get("version") == 2 and _wal_ok, "recover": _r,
            "wal_intact": _wal_ok}


def _window_8(tmp):
    """WAL 滚动到 .1 后 → 扫 .1 回放到正确版本。"""
    _seed(tmp, 3)
    _wal = os.path.join(tmp, "lf.wal")
    os.replace(_wal, _wal + ".1")       # 滚动
    with open(_wal, "w", encoding="utf-8"):
        pass                            # 新空 current
    _r = _new_committer(tmp).recover()
    return {"passed": _r.get("version") == 3, "recover": _r}


_WINDOWS = {
    1: _window_1, 2: _window_2, 3: _window_3, 4: _window_4,
    5: _window_5, 6: _window_6, 7: _window_7, 8: _window_8,
}


def run_windows(count: int = 8, out_dir: str | None = None) -> list[dict]:
    """493.52 刀7：跑 8 个崩溃窗口，各出 json 报告。"""
    if not _fault_on():
        raise RuntimeError("ENABLE_FAULT_INJECTION=False，故障注入已禁用")
    if _in_production():
        raise RuntimeError("检测到活体装配态（PulseCore._instance 非空）："
                           "崩溃窗口严禁对活体执行")
    _out = out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _results = []
    for _n in range(1, min(count, 8) + 1):
        _tmp = tempfile.mkdtemp(prefix=f"m49352_w{_n}_")
        _t0 = time.time()
        try:
            _r = _WINDOWS[_n](_tmp)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where=f"m49351_fault_inject.window_{_n}", level="warning")
            _r = {"passed": False, "detail": f"窗口异常: {type(_e).__name__}",
                  "recover": {}}
        _rec = {"window": _n, "name": _WINDOW_NAMES[_n],
                "passed": bool(_r.get("passed")),
                "elapsed_sec": round(time.time() - _t0, 2),
                "ts": round(time.time(), 3), **_r}
        _p = os.path.join(_out, f"m49352_window_{_n}.json")
        with open(_p, "w", encoding="utf-8") as _f:
            json.dump(_rec, _f, ensure_ascii=False, indent=2)
        _rec["report_path"] = _p
        _results.append(_rec)
    return _results


def crash_loop(iterations: int = 20, out_dir: str | None = None) -> dict:
    """493.52 刀7：临时目录崩溃循环（子进程 commit 后 TerminateProcess）。

    验证：版本单调 +20、无重复、manifest sha 与最终状态一致。
    """
    if not _fault_on():
        raise RuntimeError("ENABLE_FAULT_INJECTION=False，故障注入已禁用")
    if _in_production():
        raise RuntimeError("检测到活体装配态（PulseCore._instance 非空）："
                           "崩溃循环严禁对活体执行")
    from nucleus.state_committer import _checksum
    _tmp = tempfile.mkdtemp(prefix="m49352_crashloop_")
    _child = os.path.join(_tmp, "_child.py")
    with open(_child, "w", encoding="utf-8") as _f:
        _f.write(_CHILD_CODE.replace("__ROOT__", _ROOT))
    _versions = []
    for _i in range(max(1, iterations)):
        _p = subprocess.Popen([sys.executable, "-X", "utf8", _child, _tmp, str(_i)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _p.wait(timeout=60)
        _r = _new_committer(_tmp).recover()
        _versions.append(_r.get("version"))
    _mono = all(_versions[i] <= _versions[i + 1]
                for i in range(len(_versions) - 1))
    _dup = len(_versions) - len(set(_versions))
    _state = _new_committer(_tmp).read()
    _mf = {}
    try:
        with open(os.path.join(_tmp, "manifest.json"), encoding="utf-8") as _f:
            _mf = json.load(_f)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.crash_loop.manifest", level="debug")
    _sha_ok = bool(_mf.get("sha256")) and _mf.get("sha256") == _checksum(
        _state.get("state"))
    _ok = (_mono and _dup == 0
           and _versions and _versions[-1] == max(1, iterations)
           and _sha_ok)
    _rec = {"scenario": "crash_loop", "iterations": iterations,
            "versions": _versions, "monotonic": _mono,
            "duplicates": _dup, "final_version": _versions[-1] if _versions else None,
            "manifest_sha_ok": _sha_ok, "passed": bool(_ok),
            "ts": round(time.time(), 3)}
    _out = out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    with open(os.path.join(_out, "m49352_crash_loop.json"), "w",
              encoding="utf-8") as _f:
        json.dump(_rec, _f, ensure_ascii=False, indent=2)
    return _rec


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.51/493.52 故障注入（5 场景 + 8 窗口 + 崩溃循环）")
    _ap.add_argument("--windows", type=int, default=0,
                     help="493.52 刀7：跑前 N 个崩溃窗口（1-8）")
    _ap.add_argument("--crash-loop", type=int, default=0,
                     help="493.52 刀7：崩溃循环次数（20）")
    _ap.add_argument("--scenario", default="",
                     help=f"单场景（{'/'.join(_SCENARIOS)}），缺省全部")
    # 493.53 刀5（E6）：默认 60s——1s 观察窗证明不了「30s 告警」，快速自检用 --observe-sec 1
    _ap.add_argument("--observe-sec", type=float, default=60.0,
                     help="每场景观察窗秒数（默认 60；快速自检用 1）")
    _ap.add_argument("--allow-production", action="store_true",
                     help="允许在活体装配态注入（危险，仅维护窗）")
    _ap.add_argument("--out-dir", default="", help="报告输出目录（缺省 tmp/）")
    _ns = _ap.parse_args()
    # 493.52 刀7：崩溃窗口矩阵 / 崩溃循环（只临时目录，拒绝活体）
    if _ns.windows or _ns.crash_loop:
        _all_ok = True
        if _ns.windows:
            try:
                _ws = run_windows(_ns.windows, _ns.out_dir or None)
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="m49351_fault_inject.main.windows", level="warning")
                print(f"[m49352] 崩溃窗口拒绝/失败：{_e}")
                return 2
            for _w in _ws:
                print("window %d %-34s passed=%-5s %s" % (
                    _w["window"], _w["name"], _w["passed"],
                    (_w.get("recover") or {}).get("reason")))
                _all_ok = _all_ok and _w["passed"]
        if _ns.crash_loop:
            try:
                _cl = crash_loop(_ns.crash_loop, _ns.out_dir or None)
            except Exception as _e:  # noqa: BLE001
                silent_exc(_e, where="m49351_fault_inject.main.crash_loop", level="warning")
                print(f"[m49352] 崩溃循环拒绝/失败：{_e}")
                return 2
            print("crash_loop %d 次：versions=%s...%s monotonic=%s dup=%s sha_ok=%s passed=%s"
                  % (_cl["iterations"], _cl["versions"][:3], _cl["versions"][-1:],
                     _cl["monotonic"], _cl["duplicates"],
                     _cl["manifest_sha_ok"], _cl["passed"]))
            _all_ok = _all_ok and _cl["passed"]
        print(f"\n[m49352] {'全部通过' if _all_ok else '存在失败'}；"
              f"报告目录 {_ns.out_dir or _OUT_DIR}")
        return 0 if _all_ok else 1
    _sc = [_ns.scenario] if _ns.scenario else None
    try:
        _rs = run(_sc, _ns.observe_sec, _ns.allow_production, _ns.out_dir or None)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49351_fault_inject.main", level="warning")
        print(f"[m49351] 拒绝/失败：{_e}")
        return 2
    _ok = sum(1 for _r in _rs if _r.get("passed"))
    for _r in _rs:
        print("%-18s passed=%-5s %s" % (_r["scenario"], _r.get("passed"),
                                        _r.get("detail")))
    print(f"\n[m49351] {_ok}/{len(_rs)} 通过；报告目录 {_rs[0]['report_path'] if _rs else '-'}")
    return 0 if _ok == len(_rs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
