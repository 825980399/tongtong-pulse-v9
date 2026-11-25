#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.110 刀4（烛微 #12）自测：控制台闸门标签。

跑法：``python tools/m493110_check_gate_label.py``

喂三种 `official_verdict.json`（OPEN 6/7 / UNAVAILABLE / NOT_RUN），断言：
1. **OPEN 6/7** ⇒ `gate=OPEN 6/7（⑦未判）`（步数与未判符号**全部来自 reason**）；
2. **UNAVAILABLE / NOT_RUN** ⇒ 只报 verdict，**不出现"七步全过"/"PASS"/"OPEN"**；
3. **文件缺失** ⇒ `gate=ABSENT`；
4. **不硬编码 6/7**：再喂一份 `5/7` 的 reason，标签必须跟着变成 `5/7`。

全程只写系统临时目录，不碰生产 `official_verdict.json`（红线：只读）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493110_check_gate_label:stdout", level="debug")

from organs.core import PulseMetricsCollector as M  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="m493110_d4_")


def _feed(verdict: str, reason: str = "") -> str:
    _p = os.path.join(_TMP, "official_verdict.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump({"schema": "official_verdict/349.v1",
                   "as_of": 1795600000.0,
                   "official_verdict": verdict,
                   "official_reason": reason,
                   "step7": {"reason": reason}}, _f, ensure_ascii=False)
    M._M493110_GATE_CACHE.update({"ts": 0.0, "key": "", "label": ""})
    return _p


def main() -> int:
    _out: dict = {}

    # ① OPEN 6/7（reason 与生产同构）
    _p1 = _feed("OPEN", "含未判步骤：⑦ K1三证＋对表（条件_7 不成立）"
                        "⇒ 未判步骤不计通过（6/7 步达成）")
    _out["open_6_7"] = M._m493110_gate_label(_p1)

    # ② UNAVAILABLE / NOT_RUN
    _p2 = _feed("UNAVAILABLE", "图未重建，判据不可用")
    _out["unavailable"] = M._m493110_gate_label(_p2)
    _p3 = _feed("NOT_RUN", "判据面未跑")
    _out["not_run"] = M._m493110_gate_label(_p3)

    # ③ 文件缺失
    _p4 = os.path.join(_TMP, "not_exists.json")
    M._M493110_GATE_CACHE.update({"ts": 0.0, "key": "", "label": ""})
    _out["absent"] = M._m493110_gate_label(_p4)

    # ④ 不硬编码：5/7 必须跟着变
    _p5 = _feed("OPEN", "含未判步骤：⑥⑦（5/7 步达成）")
    _out["open_5_7"] = M._m493110_gate_label(_p5)

    _bad_words = ("七步全过", "PASS", "gate=OPEN")
    _ok = (
        _out["open_6_7"] == "gate=OPEN 6/7（⑦未判）"
        and _out["unavailable"] == "gate=UNAVAILABLE"
        and _out["not_run"] == "gate=NOT_RUN"
        and _out["absent"] == "gate=ABSENT"
        and _out["open_5_7"].startswith("gate=OPEN 5/7")
        and not any(_w in _out["unavailable"] for _w in _bad_words)
        and not any(_w in _out["not_run"] for _w in _bad_words)
        and not any(_w in _out["absent"] for _w in _bad_words)
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
