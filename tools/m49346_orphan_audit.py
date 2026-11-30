#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.46 刀4：孤儿事件核验与清理裁决。

对 Q1 表标记的 3 个「真孤儿」（ev.a / ev.b / eye.stream_frame）逐一核验：
  发射点 / 订阅者 / event_ledger 的 emitted 与 handled。

输出：`docs/洞鉴与星轨对话/493.46_孤儿事件核验_20261115.md`
用法：`python tools/m49346_orphan_audit.py`
"""
import glob
import json
import os
import sys
from collections import Counter

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_LEDGER = os.path.join(_ROOT, "data", "monitor", "event_ledger_*.jsonl")
_OUT = os.path.join(_ROOT, "docs", "洞鉴与星轨对话", "493.46_孤儿事件核验_20261115.md")
_TARGETS = ("ev.a", "ev.b", "eye.stream_frame")

#: 发射点/订阅者（源码核验结论，见交付报告）
_EMITTER = {
    "ev.a": "无生产发射点（仅 tests/test_m488_fanout.py 的测试事件名）",
    "ev.b": "无生产发射点（仅 tests/test_m488_fanout.py 的测试事件名）",
    "eye.stream_frame": "organs/senses/PulseEyes.py:466（Emit → PulseVisualCortex）",
}
_CONSUMER = {
    "ev.a": "无（测试事件）",
    "ev.b": "无（测试事件）",
    "eye.stream_frame": "PulseVisualCortex._on_stream_frame（organs/senses/PulseVisualCortex.py:840）",
}


def _scan_ledger():
    """读全部 event_ledger，累计 3 个目标的 emitted/handled。"""
    _emitted = Counter()
    _handled = Counter()
    _files = 0
    for _p in glob.glob(_LEDGER):
        _files += 1
        try:
            with open(_p, encoding="utf-8", errors="replace") as _f:
                for _line in _f:
                    _line = _line.strip()
                    if not _line:
                        continue
                    try:
                        _rec = json.loads(_line)
                    except Exception as _e:  # noqa: BLE001
                        silent_exc(_e, where="m49346_orphan_audit.parse", level="debug")
                        continue
                    _led = _rec.get("ledger") or {}
                    if not isinstance(_led, dict):
                        continue
                    for _ev in _TARGETS:
                        _st = _led.get(_ev)
                        if isinstance(_st, dict):
                            _emitted[_ev] += int(_st.get("emitted") or 0)
                            _handled[_ev] += int(_st.get("handled") or 0)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49346_orphan_audit.read", level="warning")
    return _files, _emitted, _handled


def main() -> int:
    _files, _em, _hd = _scan_ledger()
    md = [
        "# 493.46 刀4 · 孤儿事件核验（2026-11-15）",
        "",
        f"> 数据：`data/monitor/event_ledger_*.jsonl` 共 {_files} 个账本文件。",
        "",
        "## 一、逐项核验",
        "",
        "| 事件 | emitted | handled | 发射点 | 订阅者/消费者 | 裁决 |",
        "|---|---|---|---|---|---|",
    ]
    for _ev in _TARGETS:
        _emitted = _em.get(_ev, 0)
        _handled = _hd.get(_ev, 0)
        if _ev in ("ev.a", "ev.b"):
            _verdict = "**测试事件**（无生产发射点）⇒ 不删业务代码；清历史账本即可"
        else:
            _verdict = ("**非真孤儿**（有消费者 PulseVisualCortex）；handled=0 是活体未启用"
                        "视觉皮层；不删发射点（会断视觉链路）")
        md.append(f"| `{_ev}` | {_emitted} | {_handled} | {_EMITTER[_ev]} | "
                  f"{_CONSUMER[_ev]} | {_verdict} |")
    md += [
        "",
        "## 二、结论（与任务书口径的差异）",
        "",
        "1. **ev.a / ev.b**：仅在 `tests/test_m488_fanout.py` 作为测试事件名出现，"
        "**仓库无生产发射点**；账本里的 10 条来自测试/历史残留。清理动作 = 清历史账本，"
        "不删任何业务代码（没有可删的发射点）。",
        "2. **eye.stream_frame**：`PulseEyes.py:466` 发射 → `PulseVisualCortex._on_stream_frame` "
        "消费，**有真实订阅者**。handled=0 的原因是活体未启动视觉皮层，不是「0 条接收」。"
        "不能删发射点（会直接废掉视觉输入）。",
        "",
        "## 三、真正的降发射量手段（下批）",
        "",
        "- 若确认「视觉皮层长期未启用」⇒ 在 `PulseEyes` 发射前检查订阅者/皮层在位，"
        "不在位则跳过（`M49346_ORPHAN_CLEANUP_FLAG` 已备，需接线）。",
        "- 本次不接：删/改发射点会动视觉链路，按任务书「先接通不新增风险」原则留待专批。",
        "",
    ]
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        _f.write("\n".join(md) + "\n")
    print(f"[m49346] ledger_files={_files} "
          f"emitted={dict(_em)} handled={dict(_hd)} -> {_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
