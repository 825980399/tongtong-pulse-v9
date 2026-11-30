#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.115 刀1/刀2 自测：图版本别名 + `completed` 作用域声明。

跑法：``python tools/m493115_check_graph_alias.py``

断言：
1. **刀1（源码级）**：`CallGraphAnalyzer._payload` 里有
   `setdefault("version", ...)` 与 `setdefault("generated_at", ...)`；
2. **刀1（文件级）**：`data/call_graph/graph_latest.json` 若已带别名 ⇒
   `version == code_version` 且 `generated_at == dumped_at`；
   **未带**（活体仍跑旧代码）⇒ `pending_restart=True`（不算失败，等下次重建）；
3. **刀2**：mock 跑 `_build_observability_snapshot(skip_slow=True)` ⇒
   `pulse.completed_scope == "per_subscriber"`、`completed_source == "PulseCore.notify_completed"`、
   `delivered == completed`（同一拍），且 `count_schema.completed_scope` 含 `per_subscriber`。

只读：文件级只读 `graph_latest.json`；刀2 全在内存 mock。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493115_check_graph_alias:stdout", level="debug")

from organs.core import PulseMetricsCollector as M  # noqa: E402

_CG_REL = "nucleus/self_awareness/CallGraphAnalyzer.py"
_GRAPH_REL = "data/call_graph/graph_latest.json"

_STUB_ATTRS = (
    "_cached_organ_stats", "_cached_heartbeat", "_cached_current_user",
    "_dream_count", "_dream_last_topic", "_reflection_count", "_reflection_last_domain",
    "_liver_compress_count", "_liver_fuse_count", "_instinct_upgrade_count",
    "_headless_stats", "_cached_social_emotions", "_cached_top_interests",
    "_cached_life_state", "_cached_emotion_state",
)


class _PC:
    def get_stats(self):
        return {"total_emitted": 2062, "total_completed": 19479,
                "total_timeout": 3, "pending": 2, "event_emitted": {}}


class _IF:
    def __init__(self):
        self.pulse_core = _PC()
        self._conditions = {}

    def get_stats(self):
        return {}

    def get_total_handled(self):
        return 18000


def _bare():
    _c = object.__new__(M.PulseMetricsCollector)
    _c._beat_count = 0
    _c.info_field = _IF()
    for _a in _STUB_ATTRS:
        setattr(_c, _a, {})
    _c._m403_warm_cache = {"__stub__": 0}
    _c._m403_warm_at = time.time()
    _c._m403_cold_cache = {"__stub__": 0}
    _c._m403_cold_at = time.time()
    _c._m403_tier_dirty = False
    _c._m493114_consistency_streak = 0
    _c._m493109_prev_event_emit = {}
    _c._m493114_last_emit_ts = {}
    _c._log = lambda *a, **k: None
    return _c


def main() -> int:
    _out: dict = {}

    # ① 刀1 源码级
    _src = (_ROOT / _CG_REL).read_text(encoding="utf-8")
    _out["graph_alias_src"] = {
        "has_setdefault_version": 'setdefault("version"' in _src,
        "has_setdefault_generated_at": 'setdefault("generated_at"' in _src,
        "uses_setdefault_not_assign": ('_payload["version"] = ' not in _src
                                       and '_payload["generated_at"] = ' not in _src),
    }

    # ② 刀1 文件级（无别名 ⇒ pending_restart，不算失败）
    _gp = _ROOT / _GRAPH_REL
    _g = {}
    if _gp.is_file():
        try:
            with open(_gp, encoding="utf-8") as _f:
                _g = json.load(_f) or {}
        except (OSError, ValueError) as _e_g:  # noqa: BLE001
            silent_exc(_e_g, where="m493115_check_graph_alias:graph_read", level="debug")
            _g = {}
    _has_alias = "version" in _g and "generated_at" in _g
    _out["graph_alias_file"] = {
        "file_exists": bool(_g),
        "has_alias": _has_alias,
        "version_eq_code_version": (bool(_g) and _g.get("version") == _g.get("code_version")),
        "generated_at_eq_dumped_at": (bool(_g) and _g.get("generated_at") == _g.get("dumped_at")),
        "pending_restart": bool(_g) and not _has_alias,
        "keys": sorted(_g.keys())[:12],
    }

    # ③ 刀2：mock 跑一拍
    _snap = _bare()._build_observability_snapshot(skip_slow=True) or {}
    _pulse = _snap.get("pulse") or {}
    _schema = _pulse.get("count_schema") or {}
    _out["pulse_scope"] = {
        "completed_scope": _pulse.get("completed_scope"),
        "completed_source": _pulse.get("completed_source"),
        "delivered": _pulse.get("delivered"),
        "completed": _pulse.get("completed"),
        "delivered_eq_completed": (_pulse.get("delivered") == _pulse.get("completed")),
        "delivered_is_int": isinstance(_pulse.get("delivered"), int),
        "schema_scope": _schema.get("completed_scope"),
        "old_completed_kept": ("completed" in _pulse
                               and _pulse.get("completed") == 19479),
    }

    _g1 = _out["graph_alias_src"]
    _p = _out["pulse_scope"]
    _ok = (
        _g1["has_setdefault_version"] is True
        and _g1["has_setdefault_generated_at"] is True
        and _g1["uses_setdefault_not_assign"] is True
        # 文件级：有别名就必须相等；没有别名 ⇒ pending_restart 允许
        and (not _out["graph_alias_file"]["has_alias"]
             or (_out["graph_alias_file"]["version_eq_code_version"]
                 and _out["graph_alias_file"]["generated_at_eq_dumped_at"]))
        and _p["completed_scope"] == "per_subscriber"
        and _p["completed_source"] == "PulseCore.notify_completed"
        and _p["delivered_eq_completed"] is True
        and _p["delivered_is_int"] is True
        and "per_subscriber" in str(_p["schema_scope"] or "")
        and _p["old_completed_kept"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
