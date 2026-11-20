#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.81 刀1（K1a）：器官真重建**故障注入** drill。

用真实的 `PulseFramework.restart_organ()` 逻辑（不启整个框架），注入最小
`organs` / `info_field` / `_organ_specs` / `_log`，验证四件事：

  1. 旧实例可达（fake organ 有 cond_ids）；
  2. 新实例**对象 id 变化**（不是原地复用）；
  3. registry（`framework.organs[name]`）指向新实例、且新 cond_ids 非空；
  4. 旧实例被 `stop()`；
  5. 失败路径（新实例构造抛异常）→ **回滚到旧实例** + `ok=False`（不谎报）。

产物：`data/monitor/recovery_result.json`（由 `PulseEmergencyHandler._m49381_k1a_rebuild`
落盘；本脚本额外写 `data/monitor/recovery_drill.json` 存 drill 自身结论）。
"""
from __future__ import annotations

import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

from nucleus.const import SystemEvent as _SE  # noqa: E402

_TICK = _SE.TIME_TICK      # 事件字符串门禁：不写裸点分事件名

_OUT = os.path.join(_ROOT, "data", "monitor", "recovery_drill.json")


class _FakeInfoField:
    def __init__(self) -> None:
        self._next = 100
        self.registered: list[int] = []
        self.unregistered: list[int] = []

    def register_condition(self, **_kw) -> int:
        self._next += 1
        self.registered.append(self._next)
        return self._next

    def unregister_condition(self, cid) -> None:
        self.unregistered.append(int(cid))


class _FakeOrgan:
    """最小器官：只有 restart_organ 会用到的四个方法/属性。"""

    instances: list["_FakeOrgan"] = []
    fail_next = False

    def __init__(self, name: str) -> None:
        if _FakeOrgan.fail_next:
            _FakeOrgan.fail_next = False
            raise RuntimeError("injected construction failure")
        self.name = name
        self._ids: list[int] = []
        self.stopped = False
        self.started = False
        _FakeOrgan.instances.append(self)

    # _create_organ 会调
    def set_info_field(self, _if) -> None:
        pass

    def set_pulse_core(self, _pc) -> None:
        pass

    # _register_organ 会调
    def start(self) -> None:
        self.started = True

    def get_resonance_conditions(self):
        return [{"organ_name": self.name, "event_types": [_TICK],
                 "min_priority": 1}]

    def on_pulse(self, _p) -> None:
        pass

    def set_registered_cond_ids(self, ids) -> None:
        self._ids = list(ids or [])

    def get_registered_cond_ids(self):
        return list(self._ids)

    def stop(self) -> None:
        self.stopped = True


def _mk_framework():
    """造一个只有 restart_organ 所需成员的最小 framework。"""
    import main as _m

    _fw = _m.PulseFramework.__new__(_m.PulseFramework)
    _fw.organs = {}
    _fw.info_field = _FakeInfoField()
    _fw.pulse_core = None
    _fw._organ_specs = {}
    _fw._logs = []
    _fw._log = lambda level, msg, **kw: _fw._logs.append(str(msg))
    return _fw


def main() -> int:
    import config
    import main as _m

    _res: dict = {"ts": None, "cases": []}
    import time
    _res["ts"] = round(time.time(), 3)

    # ── case1：正常重建（旧实例可达）──
    _fw = _mk_framework()
    _old = _fw._create_organ(_FakeOrgan, "测试器官")
    _fw._register_organ(_old, "测试器官")
    _old_id = id(_old)
    _old_ids = len(_old.get_registered_cond_ids())
    _r1 = _fw.restart_organ("测试器官")
    _new = _fw.organs.get("测试器官")
    _c1 = {
        "case": "normal_rebuild",
        "restart_result": _r1,
        "old_id": _old_id,
        "new_id": id(_new) if _new is not None else None,
        "id_changed": bool(_new is not None and id(_new) != _old_id),
        "registry_points_to_new": bool(_new is not None and _new is not _old),
        "old_stopped": bool(getattr(_old, "stopped", False)),
        "old_cond_count": _old_ids,
        "new_cond_count": len((_new.get_registered_cond_ids()
                               if _new is not None else []) or []),
        "unregistered_count": len(_fw.info_field.unregistered),
    }
    _c1["passed"] = bool(
        _r1.get("ok") and _c1["id_changed"] and _c1["registry_points_to_new"]
        and _c1["old_stopped"] and _c1["new_cond_count"] > 0
        and _c1["unregistered_count"] == _c1["old_cond_count"])
    _res["cases"].append(_c1)

    # ── case2：构造失败 → 必须回滚到旧实例 + ok=False ──
    _fw2 = _mk_framework()
    _old2 = _fw2._create_organ(_FakeOrgan, "测试器官2")
    _fw2._register_organ(_old2, "测试器官2")
    _FakeOrgan.fail_next = True
    _r2 = _fw2.restart_organ("测试器官2")
    _after = _fw2.organs.get("测试器官2")
    _c2 = {
        "case": "build_failure_rollback",
        "restart_result": _r2,
        "rolled_back": bool(_r2.get("rolled_back")),
        "ok_false": (not _r2.get("ok")),
        "registry_back_to_old": bool(_after is _old2),
    }
    _c2["passed"] = bool(_c2["ok_false"] and _c2["rolled_back"]
                         and _c2["registry_back_to_old"])
    _res["cases"].append(_c2)

    # ── case3：未登记 spec → 拒绝盲目重建（ok=False, 不猜）──
    _fw3 = _mk_framework()
    _old3 = _fw3._create_organ(_FakeOrgan, "测试器官3")
    _fw3._register_organ(_old3, "测试器官3")
    _fw3._organ_specs.pop("测试器官3", None)
    _r3 = _fw3.restart_organ("测试器官3")
    _c3 = {"case": "no_spec_refuse", "restart_result": _r3,
           "refused": bool(not _r3.get("ok")
                           and "no_organ_spec" in str(_r3.get("reason")))}
    _c3["passed"] = _c3["refused"]
    _res["cases"].append(_c3)

    _res["passed"] = all(c.get("passed") for c in _res["cases"])
    _res["k1a_flag"] = bool(getattr(config, "M49350_K1A_REBUILD_FLAG", False))
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump(_res, _f, ensure_ascii=False, indent=2)

    for _c in _res["cases"]:
        print(f"[k1a] {_c['case']:24s} passed={_c['passed']}")
    print(f"[k1a] overall passed={_res['passed']}  "
          f"flag={_res['k1a_flag']}  -> {os.path.relpath(_OUT, _ROOT)}")
    return 0 if _res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
