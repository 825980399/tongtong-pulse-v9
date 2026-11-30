#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.110 刀1（G-39）：`link_status` **扩面**自测 + 事件→订阅者图导出。

跑法：``python tools/m493110_check_link_status_breadth.py [--map]``

两件事：
1. **订阅图**（任务书刀1 第一步）：从活体 `info_field._conditions` 生成
   `data/reports/m493110_event_subscriber_map.json`（字段 `event_type / subscribers[] /
   conditions_count / source`）。活体单例取不到时（独立进程）退化为
   `data/self_index/self_index.json:events`（同一份订阅关系的落盘版），`source` 如实标注。
2. **自测**（任务书验收②）：断言 `_collect_link_status()` 返回 **≥12 条**、五类各 ≥1、
   `matched>0` 的条数 **≥8**、四字段**无 None**。

只读：不改 `info_field`、不写账本；唯一产物是 `data/reports/` 下的订阅图（任务书要求）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493110_check_link_status_breadth:stdout", level="debug")

from organs.core.PulseMetricsCollector import PulseMetricsCollector  # noqa: E402

MAP_REL = os.path.join("data", "reports", "m493110_event_subscriber_map.json")

#: 五类归属（任务书刀1：感知≥2 / 认知≥3 / 表达≥2 / 进化≥2 / 联世≥1）
CATEGORIES = {
    "eye_to_visual": "感知",
    "visual_to_chat": "感知",
    "ears_to_interest": "感知",
    "touch_to_health": "感知",
    "cortex_to_knowledge": "认知",
    "reflection_to_self": "认知",
    "inference_to_cortex": "认知",
    "chat_to_mouth": "表达",
    "emotion_to_expression": "表达",
    "mouth_to_chat": "表达",
    "code_to_sandbox": "进化",
    "consent_to_decision": "进化",
    "controller_to_web": "联世",
}

_REQUIRED_FIELDS = ("status", "emitted_total", "emitted_delta", "matched")


def collect_subscribers() -> tuple[dict, str]:
    """返回 ``({event_type: [organ,...]}, source)``。

    ① 同进程（活体）优先读 `info_field._conditions`；
    ② 独立进程取不到活体单例 ⇒ 读 `data/self_index/self_index.json:events`（落盘订阅表）。
    """
    try:
        from nucleus.field.InfoField import get_info_field
        _if = get_info_field()
        _conds = getattr(_if, "_conditions", None) if _if is not None else None
        if isinstance(_conds, dict) and _conds:
            _m: dict = {}
            for _cd in _conds.values():
                _c = (_cd or {}).get("condition") or {}
                _organ = str(_c.get("organ_name") or "").strip()
                for _et in (_c.get("event_types") or []):
                    _m.setdefault(str(_et), []).append(_organ)
            if _m:
                return _m, "info_field._conditions(live)"
    except Exception as _e_live:  # noqa: BLE001
        silent_exc(_e_live, where="m493110_check_link_status_breadth:live", level="debug")

    _p = _ROOT / "data" / "self_index" / "self_index.json"
    _out: dict = {}
    if not os.path.isfile(_p):
        return _out, "unavailable"
    try:
        _d = json.loads(_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as _e_read:  # noqa: BLE001
        silent_exc(_e_read, where="m493110_check_link_status_breadth:self_index",
                   level="warning")
        return _out, "unavailable"
    for _et, _subs in ((_d or {}).get("events") or {}).items():
        _orgs = [str(_s.get("organ") or "").strip()
                 for _s in (_subs or ()) if isinstance(_s, dict)]
        _out[str(_et)] = [_o for _o in _orgs if _o]
    return _out, "self_index.json:events(offline)"


def write_map(sub_map: dict, source: str) -> str:
    """落订阅图（任务书刀1 第一步指定产物）。返回绝对路径。"""
    _rows = [{"event_type": _et,
              "subscribers": _orgs,
              "conditions_count": len(_orgs)}
             for _et, _orgs in sorted(sub_map.items())]
    _doc = {
        "schema": "m493110_event_subscriber_map.v1",
        "generated_at": __import__("time").time(),
        "source": source,
        "event_types": len(_rows),
        "rows": _rows,
    }
    _p = _ROOT / MAP_REL
    os.makedirs(str(_p.parent), exist_ok=True)
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_doc, _f, ensure_ascii=False, indent=1)
    return str(_p)


def _mock_collector(sub_map: dict, emit_map: dict):
    """最小 collector：`_conditions` 按真实订阅者逐条铺开，`pulse_core` 给发射计数。"""
    class _PC:
        def get_stats(self):
            return {"event_emitted": dict(emit_map)}

    class _IF:
        def __init__(self):
            self.pulse_core = _PC()
            self._conditions = {}
            for _et, _orgs in sub_map.items():
                for _i, _org in enumerate(_orgs or [""]):
                    self._conditions["cond:%s:%d" % (_et, _i)] = {
                        "condition": {"organ_name": _org, "event_types": [_et]}}

    _c = object.__new__(PulseMetricsCollector)
    _c.info_field = _IF()
    _c._log = lambda *a, **k: None
    return _c


def main() -> int:
    _sub_map, _src = collect_subscribers()
    # 任务书刀1 第一步要求落图 ⇒ 默认就落（`--map` 保留为显式同义词）
    _map_path = write_map(_sub_map, _src)

    # 让前 5 条链有发射、其余为 0（混合 connected / declared_only）
    #   事件名用 `const.py` 常量（禁裸点分字符串：pre-commit 事件字符串门禁）
    from nucleus.const import (ChatEvent, EarEvent, EyeEvent,  # noqa: E402
                               KnowledgeEvent, MouthEvent)
    _emit = {}
    for _i, _et in enumerate((EyeEvent.STREAM_FRAME,
                              ChatEvent.USER_PRESENCE_DETECTED,
                              MouthEvent.SPEAK,
                              EarEvent.HEARD,
                              KnowledgeEvent.FUSED)):
        _emit[_et] = 3 + _i
    _c = _mock_collector(_sub_map, _emit)
    _links = _c._collect_link_status()

    _counts = {}
    for _k, _v in _links.items():
        _counts[CATEGORIES.get(_k, "未分类")] = _counts.get(CATEGORIES.get(_k, "未分类"), 0) + 1
    _matched_positive = sum(1 for _v in _links.values() if int(_v.get("matched") or 0) > 0)
    _none_fields = [
        "%s.%s" % (_k, _f) for _k, _v in _links.items() for _f in _REQUIRED_FIELDS
        if _v.get(_f) is None
    ]
    _declared = sum(1 for _v in _links.values() if _v.get("status") == "declared_only")
    _connected = sum(1 for _v in _links.values() if _v.get("status") == "connected")

    _ok = (
        len(_links) >= 12
        and _counts.get("感知", 0) >= 2
        and _counts.get("认知", 0) >= 3
        and _counts.get("表达", 0) >= 2
        and _counts.get("进化", 0) >= 2
        and _counts.get("联世", 0) >= 1
        and _matched_positive >= 8
        and not _none_fields
        and _declared >= 3
    )
    _out = {
        "ok": bool(_ok),
        "map_path": _map_path,
        "subscribers_source": _src,
        "subscriber_events": len(_sub_map),
        "link_count": len(_links),
        "category_counts": _counts,
        "matched_positive": _matched_positive,
        "connected": _connected,
        "declared_only": _declared,
        "none_fields": _none_fields,
        "links": {_k: {_f: _v.get(_f) for _f in _REQUIRED_FIELDS}
                  for _k, _v in _links.items()},
    }
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
