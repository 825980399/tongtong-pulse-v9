#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.111 刀4 自测：`count_schema["completed"]` 文案纠偏 + 反向断言未越界。

跑法：``python tools/m493111_check_count_schema_text.py``

断言：
1. `count_schema["completed"]` 含「每订阅者 1 次」且**不含**「每个事件至多 1 次」；
2. 其余键（`emitted` / `matched` / `handled` / `note`）文案**逐字未变**（给改前快照）；
3. `consistency` 代码段（`# 一致性断言：K 为 reasoned default` → `"note": _m493104_note}`）
   sha256 前 16 位 == **`6c53ef29e0a4b6ac`**（改前实测，证明判据一字未动）。

只读：不写任何文件。
"""
from __future__ import annotations

import hashlib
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
    silent_exc(_e_out, where="m493111_check_count_schema_text:stdout", level="debug")

from organs.core.PulseMetricsCollector import PulseMetricsCollector  # noqa: E402

_PC_REL = "organs/core/PulseMetricsCollector.py"
_CONSISTENCY_SHA16 = "6c53ef29e0a4b6ac"

#: 改前快照（其余键必须逐字不变）
_UNCHANGED = {
    "emitted": "累计（自本进程启动）新发出的事件数（每事件 1 次）",
    "matched": "累计（自本进程启动）被订阅匹配的次数（同一事件可匹配多次；见 info_field.matched）",
    "handled": "累计（自本进程启动）实际处理完成的次数（含重试/多次投递）",
    "note": ("本窗字段不可得：pulse_stats 只有累计 total_* 字段，"
             "本窗终态完成数无法单独读取；累计与本窗两者不可混读"),
}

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


def _snapshot_count_schema() -> dict:
    _c = object.__new__(PulseMetricsCollector)
    _c._beat_count = 0
    _c.info_field = _IF()
    for _a in _STUB_ATTRS:
        setattr(_c, _a, {})
    _c._log = lambda *a, **k: None
    _s = _c._build_observability_snapshot() or {}
    return ((_s.get("pulse") or {}).get("count_schema") or {})


def _consistency_sha16() -> tuple[str, int]:
    _src = (_ROOT / _PC_REL).read_text(encoding="utf-8")
    _ls = _src.splitlines()
    _i = next((i for i, l in enumerate(_ls)
               if "# 一致性断言：K 为 reasoned default" in l), None)
    _j = next((i for i, l in enumerate(_ls)
               if '"note": _m493104_note}' in l), None)
    if _i is None or _j is None or _j < _i:
        return "", -1
    _blk = "\n".join(_ls[_i:_j + 1])
    return hashlib.sha256(_blk.encode("utf-8")).hexdigest()[:16], (_j - _i + 1)


def main() -> int:
    _schema = _snapshot_count_schema()
    _completed = str(_schema.get("completed") or "")
    _sha16, _nlines = _consistency_sha16()

    _out = {
        "completed_text": _completed,
        "has_per_subscriber": "每订阅者 1 次" in _completed,
        "has_old_wrong_text": "每个事件至多 1 次" in _completed,
        "others_unchanged": {_k: (_schema.get(_k) == _v)
                             for _k, _v in _UNCHANGED.items()},
        "consistency_block_sha16": _sha16,
        "consistency_block_sha16_expected": _CONSISTENCY_SHA16,
        "consistency_block_lines": _nlines,
    }
    _ok = (
        _out["has_per_subscriber"] is True
        and _out["has_old_wrong_text"] is False
        and all(_out["others_unchanged"].values())
        and _sha16 == _CONSISTENCY_SHA16
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
