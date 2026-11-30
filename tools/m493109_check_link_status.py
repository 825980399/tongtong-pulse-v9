#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.109 刀1 自测：per-event 发射计数 + `link_status` 真实流量判据。

跑法：``python tools/m493109_check_link_status.py``

验证三条：
1. 真实 `PulseCore`：同事件 emit 100 次 ⇒ `get_stats()["event_emitted"][ev] == 100`；
2. mock collector 两拍（第 1 拍 5 次发射、第 2 拍 0 次）⇒
   第 1 拍 `connected` + `emitted_delta=5`，第 2 拍 `declared_only` + `emitted_delta=0`；
3. 无 `pulse_core`（但有订阅）⇒ `declared_only`（不冒充 connected、不误报 orphan）。

全程只读：不写任何 `data/` 文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus.const import ChatEvent, EyeEvent, MouthEvent  # noqa: E402
from nucleus.pulse.PulseCore import PulseCore  # noqa: E402
from organs.core.PulseMetricsCollector import PulseMetricsCollector  # noqa: E402

_out: dict = {}

# ① 真实 PulseCore：同事件 emit 100 次
_pc = PulseCore()
_ev = "m493109.test.event"
for _i in range(100):
    _pc.emit("测试器官", _ev, {"i": _i})
_st = _pc.get_stats()
_out["step1_event_emitted"] = (_st.get("event_emitted") or {}).get(_ev)
_out["step1_total_emitted"] = _st.get("total_emitted")
_out["step1_ok"] = _out["step1_event_emitted"] == 100


class _PC:
    """最小 pulse_core：只提供 `get_stats().event_emitted`。"""

    def __init__(self):
        self.counts: dict[str, int] = {}

    def add(self, et: str, n: int = 1) -> None:
        self.counts[et] = self.counts.get(et, 0) + int(n)

    def get_stats(self):
        return {"event_emitted": dict(self.counts)}


class _IF:
    def __init__(self, pc):
        self.pulse_core = pc
        self._conditions = {
            "c_eye": {"condition": {"organ_name": "视觉皮层",
                                    "event_types": [EyeEvent.STREAM_FRAME]}},
            "c_chat": {"condition": {"organ_name": "对话模块",
                                     "event_types": [ChatEvent.USER_PRESENCE_DETECTED]}},
            "c_mouth": {"condition": {"organ_name": "嘴巴",
                                      "event_types": [MouthEvent.SPEAK]}},
        }


def _bare(pc):
    _c = object.__new__(PulseMetricsCollector)
    _c.info_field = _IF(pc) if pc is not None else _IF(None)
    if pc is None:
        _c.info_field.pulse_core = None
    # 别名匹配恒真 ⇒ 本期只验「流量判据」，不掺订阅别名逻辑
    _c._m50_subscriber_matches = lambda _r, _s: True
    _c._log = lambda *a, **k: None
    return _c


# ② 两拍：第 1 拍 5 次发射，第 2 拍 0 次
_pc2 = _PC()
_c = _bare(_pc2)
_pc2.add(str(EyeEvent.STREAM_FRAME), 5)
_r1 = _c._collect_link_status()
_l1 = _r1["eye_to_visual"]
_out["step2_first"] = {k: _l1.get(k) for k in
                       ("status", "emitted_delta", "emitted_total", "matched")}

_r2 = _c._collect_link_status()
_l2 = _r2["eye_to_visual"]
_out["step2_second"] = {k: _l2.get(k) for k in
                        ("status", "emitted_delta", "emitted_total", "matched")}
_out["step2_other_links"] = {k: _r2[k].get("status")
                             for k in _r2 if k != "eye_to_visual"}
_out["step2_ok"] = (
    _l1["status"] == "connected" and _l1["emitted_delta"] == 5
    and _l2["status"] == "declared_only" and _l2["emitted_delta"] == 0
)

# ③ 无 pulse_core（但有订阅）⇒ declared_only
_c3 = _bare(None)
_r3 = _c3._collect_link_status()
_out["step3"] = {k: v.get("status") for k, v in _r3.items()}
_out["step3_ok"] = all(v.get("status") == "declared_only" for v in _r3.values())

_out["ok"] = bool(_out["step1_ok"] and _out["step2_ok"] and _out["step3_ok"])
print(json.dumps(_out, ensure_ascii=False, indent=2))
sys.exit(0 if _out["ok"] else 1)
