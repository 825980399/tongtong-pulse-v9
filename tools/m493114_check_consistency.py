#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.114 刀3 自测：`pulse.consistency` 新判据（loss + fanout 护栏 + null 语义 + 去抖）。

跑法：``python tools/m493114_check_consistency.py``

四个场景（任务书 §四 #5~#8）：
| 场景 | mock | 期望 |
|---|---|---|
| 1 正常 | emitted=63 / completed=489 / handled=443 | `ok=true`、`loss≈0.09`、`fanout≈7.7`、`samples=0` |
| 2 handled 不可得 | handled=0 | `ok=null`、`note="handled 不可得：ok=null（不判）"` |
| 3 漏投超阈 | delivered=100 / handled=75（loss=0.25），连续 3 拍 | 第 3 拍 `ok=false`、`samples=3` |
| 4 关 fanout 统计 | info_field 无 `get_fanout_stats` | `fanout_baseline=null`、A 护栏不参与判定 |

只读：mock 全在内存，不写 `data/`。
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
    silent_exc(_e_out, where="m493114_check_consistency:stdout", level="debug")

from organs.core import PulseMetricsCollector as M  # noqa: E402

_STUB_ATTRS = (
    "_cached_organ_stats", "_cached_heartbeat", "_cached_current_user",
    "_dream_count", "_dream_last_topic", "_reflection_count", "_reflection_last_domain",
    "_liver_compress_count", "_liver_fuse_count", "_instinct_upgrade_count",
    "_headless_stats", "_cached_social_emotions", "_cached_top_interests",
    "_cached_life_state", "_cached_emotion_state",
)


class _PC:
    def __init__(self, emitted, completed):
        self._e = emitted
        self._c = completed

    def get_stats(self):
        return {"total_emitted": self._e, "total_completed": self._c,
                "total_timeout": 0, "pending": 0, "event_emitted": {}}


class _IFBase:
    def __init__(self, emitted, completed, handled):
        self.pulse_core = _PC(emitted, completed)
        self._conditions = {}
        self._handled = handled

    def get_stats(self):
        return {}

    def get_total_handled(self):
        return self._handled


class _IFWithFanout(_IFBase):
    def get_fanout_stats(self):
        return {"ev.a": {"baseline_7d": 7.5}, "ev.b": {"baseline_7d": 7.8},
                "ev.c": {"baseline_7d": 8.0}}


def _bare(info_field):
    _c = object.__new__(M.PulseMetricsCollector)
    _c._beat_count = 0
    _c.info_field = info_field
    for _a in _STUB_ATTRS:
        setattr(_c, _a, {})
    # skip_slow=True 会读温/冷缓存 ⇒ 预置「非空且新鲜」，直接命中缓存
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


def _pulse(_c) -> dict:
    _s = _c._build_observability_snapshot(skip_slow=True) or {}
    return _s.get("pulse") or {}


def main() -> int:
    _out: dict = {}

    # ① 正常（63 emitted / 489 delivered / 443 handled ⇒ loss≈0.094、fanout≈7.76）
    _p1 = _pulse(_bare(_IFWithFanout(63, 489, 443)))
    _out["normal"] = {
        "ok": _p1.get("consistency", {}).get("ok"),
        "loss": _p1.get("consistency", {}).get("loss"),
        "fanout_ratio": _p1.get("consistency", {}).get("fanout_ratio"),
        "fanout_baseline": _p1.get("consistency", {}).get("fanout_baseline"),
        "samples": _p1.get("consistency", {}).get("samples"),
        "has_handled": "handled" in _p1,
        "handled": _p1.get("handled"),
        "handled_source": _p1.get("handled_source"),
        "keys": sorted(_p1.get("consistency", {}).keys()),
    }

    # ② handled 不可得 ⇒ ok=null（不是 true、不是 0）
    _p2 = _pulse(_bare(_IFWithFanout(63, 489, 0)))
    _out["handled_zero"] = {
        "ok": _p2.get("consistency", {}).get("ok"),
        "note": _p2.get("consistency", {}).get("note"),
        "ok_is_none": _p2.get("consistency", {}).get("ok") is None,
    }

    # ③ 连续 3 拍 loss=0.25 ⇒ 第 3 拍 ok=false、samples=3
    _c3 = _bare(_IFWithFanout(63, 100, 75))
    _seq = []
    for _ in range(3):
        _p = _pulse(_c3)
        _cs = _p.get("consistency", {})
        _seq.append({"ok": _cs.get("ok"), "samples": _cs.get("samples"),
                     "loss": _cs.get("loss")})
    _out["debounce"] = {"seq": _seq}

    # ④ 关 fanout 统计（info_field 没有 get_fanout_stats）⇒ baseline=null
    _p4 = _pulse(_bare(_IFBase(63, 489, 443)))
    _out["no_fanout_stats"] = {
        "fanout_baseline": _p4.get("consistency", {}).get("fanout_baseline"),
        "ok": _p4.get("consistency", {}).get("ok"),
    }

    _n = _out["normal"]
    _ok = (
        _n["ok"] is True
        and isinstance(_n["loss"], float) and 0.05 <= _n["loss"] <= 0.12
        and abs(float(_n["fanout_ratio"]) - 7.762) < 0.01
        and _n["fanout_baseline"] is not None
        and _n["samples"] == 0
        and _n["has_handled"] is True
        and _n["handled"] == 443
        and _n["handled_source"] == "info_field.get_total_handled"
        and set(_n["keys"]) == {"ok", "loss", "fanout_ratio", "fanout_baseline",
                                "reason", "samples", "note"}
        and _out["handled_zero"]["ok_is_none"] is True
        and "handled 不可得" in str(_out["handled_zero"]["note"])
        and _out["debounce"]["seq"][0]["ok"] is True
        and _out["debounce"]["seq"][1]["ok"] is True
        and _out["debounce"]["seq"][2]["ok"] is False
        and _out["debounce"]["seq"][2]["samples"] == 3
        and _out["no_fanout_stats"]["fanout_baseline"] is None
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
