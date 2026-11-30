#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.114 刀1/刀2 自测：`link_status` 的 `reason` / `last_emit_at` 标注。

跑法：``python tools/m493114_check_link_reason.py``

断言（任务书 §四 #1/#2/#3/#4）：
1. 13 条链路每条都含 `reason`，取值 ∈ 六类（`no_camera` / `no_dialogue_input` /
   `no_input` / `no_dispatch` / `hardware_absent` / `idle`）；
2. 13 条每条都含 `last_emit_at`（数值）；本拍零增量的链 == `0.0`，有增量 > 0；
3. 四态判据 `connected` / `declared_only` / `mismatch` / `orphan` **零变更**
   （用同一 mock 在改前/改后语义下对照：有增量 ⇒ connected、零增量 ⇒ declared_only）；
4. `ears_to_interest` 的 `reason == "hardware_absent"`（刀2 的硬件闸标注）；
5. 源码级：`_collect_link_status` 函数体内 **0 处** `import cv2` / `PulseEyes` / `psutil`。

只读：mock `info_field` + `_conditions` 全在内存，不碰生产数据。
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493114_check_link_reason:stdout", level="debug")

from organs.core import PulseMetricsCollector as M  # noqa: E402
from organs.core.PulseMetricsCollector import PulseMetricsCollector  # noqa: E402
from nucleus.const import (  # noqa: E402
    ChatEvent, ConsentEvent, ControllerEvent, EarEvent, EyeEvent,
    HormonesEvent, InferenceEvent, KnowledgeEvent, MotorEvent, MouthEvent,
    ReflectionEvent, TouchEvent,
)

_PC_REL = "organs/core/PulseMetricsCollector.py"
_REASON_DOMAIN = {"no_camera", "no_dialogue_input", "no_input",
                  "no_dispatch", "hardware_absent", "idle"}

#: 事件 → mock 订阅者（只覆盖 13 条链用到的；其余事件不需要）
_EV_SUBS = {
    EyeEvent.STREAM_FRAME: ["PulseVisualCortex", "视觉皮层"],
    # ★ receiver="对话模块"：必须有含该子串的订阅者，否则会被判 mismatch（与生产一致）
    ChatEvent.USER_PRESENCE_DETECTED: ["PulseSelfAwareness", "对话模块-全局回复监听"],
    MouthEvent.SPEAK: ["兴趣模型", "嘴巴"],
    EarEvent.HEARD: ["兴趣模型", "风险感知"],
    TouchEvent.HARDWARE_SNAPSHOT: ["健康监控", "双腿"],
    KnowledgeEvent.FUSED: ["PulseCortex", "内在世界"],
    ReflectionEvent.INSIGHT: ["自我认知", "潜意识"],
    InferenceEvent.RESULT: ["动机循环", "大脑皮层"],
    HormonesEvent.EMOTION_DETECTED: ["兴趣模型", "大脑皮层"],
    MouthEvent.REPLY: ["主动交互", "大脑皮层"],
    MotorEvent.EXECUTE: ["代码沙箱"],
    ConsentEvent.PROPOSE: ["共同决策"],
    ControllerEvent.OPEN_URL: ["PulseController", "控制器"],
}
#: 只给前 4 条链真实发射（混合 connected / declared_only）
_EMIT = {EyeEvent.STREAM_FRAME: 7, ChatEvent.USER_PRESENCE_DETECTED: 5,
         MouthEvent.SPEAK: 3, EarEvent.HEARD: 2}


class _PC:
    def get_stats(self):
        return {"total_emitted": 120, "total_completed": 900,
                "total_timeout": 0, "pending": 1,
                "event_emitted": dict(_EMIT)}


class _IF:
    def __init__(self):
        self.pulse_core = _PC()
        self._conditions = {}
        for _et, _orgs in _EV_SUBS.items():
            for _i, _org in enumerate(_orgs):
                self._conditions["c:%s:%d" % (_et, _i)] = {
                    "condition": {"organ_name": _org, "event_types": [_et]}}


def _mock():
    _c = object.__new__(PulseMetricsCollector)
    _c.info_field = _IF()
    _c._log = lambda *a, **k: None
    _c._m493114_last_emit_ts = {}
    _c._m493109_prev_event_emit = {}
    return _c


def _func_body_src() -> str:
    """取 `_collect_link_status` 函数体的源码文本（用于「不 import 硬件」断言）。"""
    _src = (_ROOT / _PC_REL).read_text(encoding="utf-8")
    _tree = ast.parse(_src)
    _cls = next(n for n in _tree.body
                if isinstance(n, ast.ClassDef)
                and n.name == "PulseMetricsCollector")
    _fn = next(n for n in _cls.body
               if isinstance(n, ast.FunctionDef)
               and n.name == "_collect_link_status")
    _ls = _src.splitlines()
    return "\n".join(_ls[_fn.lineno - 1:_fn.end_lineno])


def main() -> int:
    _c = _mock()
    _links = _c._collect_link_status()
    _rows = {k: {"status": v.get("status"),
                 "reason": v.get("reason"),
                 "last_emit_at": v.get("last_emit_at"),
                 "emitted_delta": v.get("emitted_delta"),
                 "matched": v.get("matched")}
             for k, v in _links.items()}
    _body = _func_body_src()

    _missing = [k for k, v in _rows.items()
                if v["reason"] is None or v["last_emit_at"] is None]
    _bad_domain = {k: v["reason"] for k, v in _rows.items()
                   if v["reason"] not in _REASON_DOMAIN}
    _emit_zero = {k: v for k, v in _rows.items()
                  if int(v["emitted_delta"] or 0) == 0}
    _emit_pos = {k: v for k, v in _rows.items()
                 if int(v["emitted_delta"] or 0) > 0}
    _out = {
        "link_count": len(_rows),
        "missing_fields": _missing,
        "reason_domain_violations": _bad_domain,
        "reason_counts": {},
        "ears_reason": _rows.get("ears_to_interest", {}).get("reason"),
        "last_emit_zero_on_zero_delta": all(
            float(v["last_emit_at"]) == 0.0 for v in _emit_zero.values()),
        "last_emit_positive_on_positive_delta": all(
            float(v["last_emit_at"]) > 0 for v in _emit_pos.values()),
        "status_four_states_ok": (
            all(v["status"] == "connected" for v in _emit_pos.values())
            and all(v["status"] == "declared_only" for v in _emit_zero.values())),
        "emit_zero": len(_emit_zero),
        "emit_pos": len(_emit_pos),
        "hardware_import_in_func": [w for w in ("import cv2", "PulseEyes", "psutil")
                                    if w in _body],
        "ears_link_present": "ears_to_interest" in _rows,
        "rows": _rows,
    }
    for _v in _rows.values():
        _out["reason_counts"][_v["reason"]] = _out["reason_counts"].get(
            _v["reason"], 0) + 1

    _ok = (
        _out["link_count"] == 13
        and not _out["missing_fields"]
        and not _out["reason_domain_violations"]
        and _out["ears_reason"] == "hardware_absent"
        and _out["last_emit_zero_on_zero_delta"] is True
        and _out["last_emit_positive_on_positive_delta"] is True
        and _out["status_four_states_ok"] is True
        and not _out["hardware_import_in_func"]
        and _out["ears_link_present"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
