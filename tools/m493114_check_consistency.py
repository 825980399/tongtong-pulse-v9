#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.114 刀3 自测：`pulse.consistency` 新判据（loss + **同量纲** fanout 护栏 + null + 去抖）。

跑法：``python tools/m493114_check_consistency.py``

★返工说明（星轨 23:4x）：首版 A 护栏拿「全局 completed/emitted（9.447）」比
「单事件 baseline_7d 中位（≈2.0）」⇒ 4.72 恒超 1.6 ⇒ `ok` 永远 false（等于没修）。
返工后护栏改为**逐事件** `current / baseline_7d`，取「超限事件占比」，>30% 才 bad。

六个用例（返工补充 §三）：
| # | mock fanout | 期望 |
|---|---|---|
| 1 | current=8.0 / baseline=7.5（ratio 1.067） | 不 bad、`ok=True`、`fanout_frac=0` |
| 2 | current=15.0 / baseline=7.5（ratio 2.0） | 第 3 拍 `ok=False`、`samples=3` |
| 3 | 全部 baseline_7d=0 | `fanout_n=0` ⇒ 护栏跳过、`ok` 由 loss 决定 |
| 4 | handled=0 | `ok=None`（不管护栏） |
| 5 | 10 事件 4 超限（40%） | bad ⇒ 第 3 拍 `ok=False` |
| 6 | 10 事件 2 超限（20%） | 不 bad ⇒ `ok=True` |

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


class _IF:
    """base：无 `get_fanout_stats`（等价于 M488 统计关）。"""

    def __init__(self, emitted, completed, handled):
        self.pulse_core = _PC(emitted, completed)
        self._conditions = {}
        self._handled = handled

    def get_stats(self):
        return {}

    def get_total_handled(self):
        return self._handled


class _IFFanout(_IF):
    def __init__(self, emitted, completed, handled, fanout):
        super().__init__(emitted, completed, handled)
        self._fanout = fanout

    def get_fanout_stats(self):
        return dict(self._fanout)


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


def _consistency(_c) -> dict:
    _s = _c._build_observability_snapshot(skip_slow=True) or {}
    return (_s.get("pulse") or {}).get("consistency") or {}


def _pulse(_c) -> dict:
    _s = _c._build_observability_snapshot(skip_slow=True) or {}
    return _s.get("pulse") or {}


def _fanout_mix(over: int, total: int) -> dict:
    _d = {}
    for _i in range(total):
        _d["ev.%02d" % _i] = {
            "current": 15.0 if _i < over else 7.5,
            "baseline_7d": 7.5,
        }
    return _d


def main() -> int:
    _out: dict = {}
    _E, _C, _H = 63, 489, 443       # 正常 loss≈0.094、全局 fanout=7.762

    # ① 正常（单事件 ratio 1.067 ⇒ 不 bad）
    _c1 = _bare(_IFFanout(_E, _C, _H, {"ev.a": {"current": 8.0, "baseline_7d": 7.5}}))
    _p1 = _pulse(_c1)
    _cs1 = _p1.get("consistency") or {}
    _out["normal"] = {
        "ok": _cs1.get("ok"), "loss": _cs1.get("loss"),
        "fanout_ratio": _cs1.get("fanout_ratio"),
        "fanout_frac": _cs1.get("fanout_frac"),
        "fanout_n": _cs1.get("fanout_n"),
        "samples": _cs1.get("samples"),
        "handled": _p1.get("handled"),
        "handled_source": _p1.get("handled_source"),
        "keys": sorted(_cs1.keys()),
    }

    # ② 单事件 ratio 2.0 ⇒ 第 3 拍 ok=False
    _c2 = _bare(_IFFanout(_E, _C, _H, {"ev.a": {"current": 15.0, "baseline_7d": 7.5}}))
    _seq2 = [_consistency(_c2) for _ in range(3)]
    _out["over_2x"] = {"seq": [{"ok": _x.get("ok"), "samples": _x.get("samples"),
                                "frac": _x.get("fanout_frac")} for _x in _seq2]}

    # ③ 全 baseline=0 ⇒ 护栏跳过（fanout_n=0）
    _c3 = _bare(_IFFanout(_E, _C, _H, {"ev.a": {"current": 5.0, "baseline_7d": 0.0}}))
    _cs3 = _consistency(_c3)
    _out["no_baseline"] = {"ok": _cs3.get("ok"), "fanout_n": _cs3.get("fanout_n"),
                           "fanout_baseline": _cs3.get("fanout_baseline")}

    # ④ handled=0 ⇒ ok=None（不管护栏）
    _c4 = _bare(_IFFanout(_E, _C, 0, {"ev.a": {"current": 15.0, "baseline_7d": 7.5}}))
    _cs4 = _consistency(_c4)
    _out["handled_zero"] = {"ok": _cs4.get("ok"), "note": _cs4.get("note")}

    # ⑤ 10 事件 4 超限（40%）⇒ 第 3 拍 ok=False
    _c5 = _bare(_IFFanout(_E, _C, _H, _fanout_mix(4, 10)))
    _seq5 = [_consistency(_c5) for _ in range(3)]
    _out["mix_40pct"] = {"seq": [{"ok": _x.get("ok"), "samples": _x.get("samples"),
                                  "frac": _x.get("fanout_frac")} for _x in _seq5]}

    # ⑥ 10 事件 2 超限（20%）⇒ 不 bad
    _c6 = _bare(_IFFanout(_E, _C, _H, _fanout_mix(2, 10)))
    _cs6 = _consistency(_c6)
    _out["mix_20pct"] = {"ok": _cs6.get("ok"), "frac": _cs6.get("fanout_frac"),
                         "samples": _cs6.get("samples")}

    _n = _out["normal"]
    _ok = (
        _n["ok"] is True
        and isinstance(_n["loss"], float) and 0.05 <= _n["loss"] <= 0.12
        and abs(float(_n["fanout_ratio"]) - 7.762) < 0.01
        and _n["fanout_frac"] == 0.0 and _n["fanout_n"] == 1
        and _n["samples"] == 0
        and _n["handled"] == 443
        and _n["handled_source"] == "info_field.get_total_handled"
        and {"ok", "loss", "fanout_ratio", "fanout_frac", "fanout_n",
             "fanout_baseline", "reason", "samples", "note"} <= set(_n["keys"])
        and [x["ok"] for x in _out["over_2x"]["seq"]] == [True, True, False]
        and _out["over_2x"]["seq"][2]["samples"] == 3
        and _out["no_baseline"]["fanout_n"] == 0
        and _out["no_baseline"]["fanout_baseline"] is None
        and _out["no_baseline"]["ok"] is True
        and _out["handled_zero"]["ok"] is None
        and "handled 不可得" in str(_out["handled_zero"]["note"])
        and [x["ok"] for x in _out["mix_40pct"]["seq"]] == [True, True, False]
        and _out["mix_20pct"]["ok"] is True
        and abs(float(_out["mix_20pct"]["frac"]) - 0.2) < 1e-6
        and _out["mix_20pct"]["samples"] == 0
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
