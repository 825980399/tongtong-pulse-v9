#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.110 刀3（**纯诊断**）：pulse `completed` 到底数的是什么。

跑法：``python tools/m493110_diag_pulse_completion.py``

产出三段（任务书刀3 验收）：
1. `accum_sites[]`：`PulseCore` 里 `_total_completed += 1` 的**每个**累加点
   （`file:line` + 所在函数 + 层级判定）；
2. `experiment`：测试环境实测（1 个事件 + 3 个订阅者）四计数变化量；
3. `verdict_candidate`：A/B 倾向 + 理由（**只给建议，本刀不改任何口径**）。

红线：不 import/不修改生产口径；唯一副作用是**本进程内**建一个 `PulseCore()` 实例
（不写盘、不碰活体）。
"""
from __future__ import annotations

import ast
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
    silent_exc(_e_out, where="m493110_diag_pulse_completion:stdout", level="debug")

PULSE_CORE_REL = "nucleus/pulse/PulseCore.py"
INFO_FIELD_REL = "nucleus/field/InfoField.py"


def scan_accum_sites() -> list:
    """AST 扫 `_total_completed += N`，标出 `file:line` 与所在函数。"""
    _p = _ROOT / PULSE_CORE_REL
    _src = _p.read_text(encoding="utf-8")
    _tree = ast.parse(_src)
    _sites: list = []

    class _V(ast.NodeVisitor):
        def __init__(self):
            self.func = "<module>"

        def visit_FunctionDef(self, node):  # noqa: N802
            _prev = self.func
            self.func = node.name
            self.generic_visit(node)
            self.func = _prev

        def visit_AugAssign(self, node):  # noqa: N802
            _t = node.target
            if isinstance(_t, ast.Attribute) and _t.attr == "_total_completed":
                try:
                    _val = ast.unparse(node.value)
                except Exception as _e_un:  # noqa: BLE001
                    silent_exc(_e_un, where="m493110_diag_pulse_completion:unparse",
                               level="debug")
                    _val = "?"
                _sites.append({
                    "file": PULSE_CORE_REL,
                    "line": node.lineno,
                    "func": self.func,
                    "expr": "_total_completed += %s" % _val,
                })
            self.generic_visit(node)

    _V().visit(_tree)
    return _sites


def _level_of(site: dict) -> str:
    """层级判定：dispatch 是「每事件 1 次」；notify_completed 是「每订阅者 1 次」。"""
    if site["func"] == "dispatch":
        return "①每事件1次（终态）——但生产分发不走此路径（InfoField 主导）"
    if site["func"] == "notify_completed":
        return "②每订阅者1次——InfoField.dispatch 在 per-organ 循环里逐订阅者调用"
    return "未判定"


def experiment() -> dict:
    """测试环境实证：1 个事件 emit 一次 + 3 个订阅者各完成一次。"""
    from nucleus.pulse.PulseCore import PulseCore

    _pc = PulseCore()
    _ev = "m493110.diag.event"
    _b = _pc.get_stats()
    _pc.emit("诊断器官", _ev, {"k": 1})
    _m = _pc.get_stats()
    # 与 `InfoField.py:1888-1893` 的 per-organ 调用同构：每个订阅者各通知一次
    _pulse = {"pulse_id": "m493110-diag-1", "event_type": _ev, "payload": {"k": 1}}
    for _ in range(3):
        _pc.notify_completed(_pulse)
    _a = _pc.get_stats()
    return {
        "scenario": "1 事件 + 3 订阅者（每订阅者调一次 notify_completed）",
        "counts_before": {k: _b.get(k) for k in
                          ("total_emitted", "total_completed", "total_timeout")},
        "after_emit": {k: _m.get(k) for k in
                       ("total_emitted", "total_completed")},
        "after_3_subscribers": {k: _a.get(k) for k in
                                ("total_emitted", "total_completed")},
        "delta": {
            "emitted": _a["total_emitted"] - _b["total_emitted"],
            "completed": _a["total_completed"] - _b["total_completed"],
        },
    }


def ledger_cross_check() -> dict:
    """生产账本旁证：取最新窗口里订阅者最多的事件，看 handled/emitted 倍率。"""
    _p = _ROOT / "data" / "monitor" / (
        "event_ledger_" + __import__("time").strftime("%Y%m%d") + ".jsonl")
    if not os.path.isfile(_p):
        return {"available": False, "why": "event_ledger 当日文件不存在"}
    _last = None
    try:
        with open(_p, "rb") as _f:
            _f.seek(0, 2)
            _size = _f.tell()
            _back = min(_size, 1 << 20)
            _f.seek(_size - _back)
            for _line in reversed(_f.read().decode("utf-8", "replace").splitlines()):
                if _line.strip():
                    _last = json.loads(_line)
                    break
    except (OSError, ValueError) as _e_read:  # noqa: BLE001
        silent_exc(_e_read, where="m493110_diag_pulse_completion:ledger",
                   level="warning")
        return {"available": False, "why": "ledger_read_failed"}
    _led = (_last or {}).get("ledger") or {}
    _rows = []
    for _et, _r in _led.items():
        if not isinstance(_r, dict):
            continue
        _e = int(_r.get("emitted") or 0)
        _h = int(_r.get("handled") or 0)
        if _e <= 0:
            continue
        _rows.append({"event_type": _et, "emitted": _e, "handled": _h,
                      "ratio_handled_per_emitted": round(_h / _e, 2)})
    _rows.sort(key=lambda x: -x["ratio_handled_per_emitted"])
    return {"available": True, "window_ts": (_last or {}).get("ts"),
            "top_ratio": _rows[:8]}


def main() -> int:
    _sites = scan_accum_sites()
    for _s in _sites:
        _s["level"] = _level_of(_s)
    _exp = experiment()
    _led = ledger_cross_check()

    _has_dispatch = any(_s["func"] == "dispatch" for _s in _sites)
    _has_notify = any(_s["func"] == "notify_completed" for _s in _sites)
    _verdict = {
        "choice": "A",
        "reason": (
            "累加点共 %d 处：①`dispatch()` 是每事件 1 次，但生产分发由 InfoField 主导、"
            "不走该路径；②`notify_completed()` 由 `InfoField.dispatch` 的 **per-organ 循环**"
            "（%s:1888-1893）逐订阅者调用 ⇒ `completed` 实际是**每订阅者 1 次**（跨事件聚合）。"
            "实验：1 次 emit + 3 次 notify ⇒ emitted+%d / completed+%d。"
            "因此 `count_schema.completed` 的「每个事件至多 1 次」与实现不符 —— 属**文案/命名错**，"
            "应改名/改义为 `handled`（每订阅者/每次投递），另立批执行。"
            % (len(_sites), INFO_FIELD_REL,
               _exp["delta"]["emitted"], _exp["delta"]["completed"])
        ),
    }
    _ok = (
        len(_sites) >= 2 and _has_dispatch and _has_notify
        and _exp["delta"]["emitted"] == 1
        and _exp["delta"]["completed"] == 3
    )
    print(json.dumps({
        "ok": bool(_ok),
        "accum_sites": _sites,
        "notify_completed_caller": {
            "file": INFO_FIELD_REL,
            "line_hint": "1888-1893",
            "code": "for organ: ... self.pulse_core.notify_completed(pulse)",
            "level": "②每订阅者1次",
        },
        "experiment": _exp,
        "ledger_cross_check": _led,
        "verdict_candidate": _verdict,
        "answer_one_sentence": (
            "`completed` 数的是【事件 × 订阅者】的**完成投递次数**（每订阅者 1 次），"
            "不是「每事件至多 1 次」的终态计数 —— 所以 45 订阅者的 heart.beat 一次发射"
            "会记 45 次 completed，整体倍率 5.8 完全由订阅者数决定。"
        ),
    }, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
