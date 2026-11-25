#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.111 刀4（§5.5）自测：`health_snapshot` 顶层 `gate_label` **接线**是否正确。

跑法：``python tools/m493111_check_gate_field.py``

缺陷背景（星轨 20:10 实查）：110 刀4 把 gate 标签拼在
`_print_console_snapshot` / `_print_body_ui` / `_log_observability` 三个
**全仓零调用点**的死方法上 ⇒ 永远不会输出，`health_snapshot.json` 也无该字段。

断言：
1. mock `official_verdict.json` = `OPEN` + `6/7 步达成` ⇒
   `_build_observability_snapshot(skip_slow=True)["gate_label"] == "gate=OPEN 6/7（⑦未判）"`；
2. `UNAVAILABLE` ⇒ `"gate=UNAVAILABLE"`；
3. 文件缺失 ⇒ `"gate=ABSENT"`；
4. 源码级：`snapshot["gate_label"]` 出现在 `_build_observability_snapshot` 的
   `return snapshot` **之前**；且三个死方法**原样保留**（未被删改）。

只读生产：mock 文件写在系统临时目录，`_m493110_gate_label` 通过 `functools.partial`
临时绑定到 mock 路径（测完立刻还原），不写 `data/monitor/`。
"""
from __future__ import annotations

import functools
import json
import os
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493111_check_gate_field:stdout", level="debug")

from organs.core import PulseMetricsCollector as M  # noqa: E402

_PC_REL = "organs/core/PulseMetricsCollector.py"

_STUB_ATTRS = (
    "_cached_organ_stats", "_cached_heartbeat", "_cached_current_user",
    "_dream_count", "_dream_last_topic", "_reflection_count", "_reflection_last_domain",
    "_liver_compress_count", "_liver_fuse_count", "_instinct_upgrade_count",
    "_headless_stats", "_cached_social_emotions", "_cached_top_interests",
    "_cached_life_state", "_cached_emotion_state",
)


class _PC:
    def get_stats(self):
        return {"total_emitted": 179, "total_completed": 1067,
                "total_timeout": 3, "pending": 2}


class _IF:
    def __init__(self):
        self.pulse_core = _PC()
        self._conditions = {}

    def get_stats(self):
        return {}


def _bare():
    _c = object.__new__(M.PulseMetricsCollector)
    _c._beat_count = 0
    _c.info_field = _IF()
    for _a in _STUB_ATTRS:
        setattr(_c, _a, {})
    # ★`skip_slow=True` 时 `_m403_tier_block` 读温/冷缓存；预置「非空且新鲜」的缓存，
    #   让它直接 return dict(_cache)、不去调 `_m403_collect_warm/cold`（那些要遍历器官）。
    _c._m403_warm_cache = {"__stub__": 0}
    _c._m403_warm_at = time.time()
    _c._m403_cold_cache = {"__stub__": 0}
    _c._m403_cold_at = time.time()
    _c._m403_tier_dirty = False
    _c._log = lambda *a, **k: None
    return _c


def _gate_of(verdict, reason, tmpdir) -> str:
    _p = os.path.join(tmpdir, "official_verdict.json")
    if verdict is None:
        if os.path.exists(_p):
            os.remove(_p)
    else:
        with open(_p, "w", encoding="utf-8") as _f:
            json.dump({"official_verdict": verdict,
                       "official_reason": reason}, _f, ensure_ascii=False)
    M._M493110_GATE_CACHE.update({"ts": 0.0, "key": "", "label": ""})
    _orig = M._m493110_gate_label
    M._m493110_gate_label = functools.partial(_orig, _p)
    try:
        _snap = _bare()._build_observability_snapshot(skip_slow=True) or {}
        return str(_snap.get("gate_label") or "")
    finally:
        M._m493110_gate_label = _orig


def _source_checks() -> dict:
    _src = (_ROOT / _PC_REL).read_text(encoding="utf-8")
    _ls = _src.splitlines()
    _fn_i = next((i for i, l in enumerate(_ls)
                  if l.startswith("    def _build_observability_snapshot(")), None)
    _ret_i = next((i for i, l in enumerate(_ls)
                   if i > (_fn_i or 0) and l.strip() == "return snapshot"), None)
    _gate_i = next((i for i, l in enumerate(_ls)
                    if 'snapshot["gate_label"] = _m493110_gate_label()' in l), None)
    return {
        "has_gate_field": _gate_i is not None,
        "gate_before_return": bool(_fn_i is not None and _gate_i is not None
                                   and _ret_i is not None
                                   and _fn_i < _gate_i < _ret_i),
        "dead_methods_kept": all(
            ("def %s(" % _n) in _src
            for _n in ("_print_console_snapshot", "_print_body_ui",
                       "_log_observability")),
        "no_verdict_recompute": "_m493110_gate_label()" in _src,
    }


def main() -> int:
    _tmp = tempfile.mkdtemp(prefix="m493111_d4_")
    _out = {
        "open_6_7": _gate_of("OPEN", "含未判步骤：⑦ K1三证＋对表（条件_7 不成立）"
                                     "⇒ 未判步骤不计通过（6/7 步达成）", _tmp),
        "unavailable": _gate_of("UNAVAILABLE", "图未重建，判据不可用", _tmp),
        "absent": _gate_of(None, "", _tmp),
    }
    _out["source"] = _source_checks()
    _ok = (
        _out["open_6_7"] == "gate=OPEN 6/7（⑦未判）"
        and _out["unavailable"] == "gate=UNAVAILABLE"
        and _out["absent"] == "gate=ABSENT"
        and _out["source"]["has_gate_field"] is True
        and _out["source"]["gate_before_return"] is True
        and _out["source"]["dead_methods_kept"] is True
        and _out["source"]["no_verdict_recompute"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
