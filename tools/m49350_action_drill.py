#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.50 刀3：动作执行演练（10 个 read 动作 → action_audit.jsonl）。

背景：动作库 35 个（read 28 / control 4 / write 3），生产长期只有 2 个消费者
（lung.dialog_history / layer.backpressure）。本批接 8 个 read 动作后，用本脚本
对 10 个动作逐个 `execute_action` 一次，产出可核对的审计记录。

纪律（**不虚报**）：
  * 默认只跑真实链路：停框架/无实例时 method 类会 blocked，如实记录；
  * `--inject` 才注入最小 fake 器官/InfoField 走成功路径，审计行带 `drill=true`，
    明确标注「非真实运行态实例」，**绝不冒充生产成功**。

用法：
    python tools/m49350_action_drill.py                 # 真实链路（停框架下多为 blocked）
    python tools/m49350_action_drill.py --inject        # 演练注入（审计行 drill=true）
"""
from __future__ import annotations

import argparse
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402
from nucleus.const import HeartEvent  # noqa: E402

#: 10 个 read 动作（2 个既有 + 8 个 493.50 新接）
_ACTIONS = [
    ("organ.stats", {"organ": "心脏"}),
    ("organ.inflight", {"organ": "心脏"}),
    ("event.subscribers", {"event": HeartEvent.BEAT}),
    ("module.imports", {"module": ""}),
    ("module.calls", {}),
    ("module.events", {}),
    ("channel.stats", {}),
    ("cortex.stats", {}),
    ("lung.dialog_history", {"n": 1}),
    ("layer.backpressure", {"layer": "L2"}),
]


def _inject() -> None:
    """注入最小 fake 器官 + InfoField 单例（仅演练；不碰真实装配）。"""
    import nucleus.field.InfoField as _IF
    import nucleus.self_index.action_executor as _ae

    class _FakeOrgan:
        def __init__(self, name):
            self.organ_name = name
            self.is_running = True
            self.status = "running"

        def get_stats(self):
            return {"organ": self.organ_name, "status": "running",
                    "running": True, "inflight": 3, "queue_depth": 0,
                    "error_count": 0, "success_rate": 1.0}

        def get_dialog_history(self, n=1):
            return [{"reply": "（演练）上一条回复"}]

        def get_channel_concurrency_stats(self):
            return {"default": {"in_flight": 0, "limit": 8}}

    _organs = {_n: _FakeOrgan(_n) for _n in ("心脏", "肺", "大脑皮层")}
    _ae._get_organs = lambda: _organs      # 仅本进程生效

    class _FakeInfo:
        def get_organ_inflight(self, organ_name):
            return 3

        def get_backpressure_stats(self):
            return {"L2": {"queue_depth": 0, "limit": 500, "ratio": 0.0}}

    _IF.get_info_field = lambda: _FakeInfo()


def run(inject: bool = False, audit_path: str | None = None) -> list[dict]:
    import nucleus.self_index.action_executor as _ae
    if audit_path:
        _ae._AUDIT_PATH = audit_path
    if inject:
        _inject()
    _out = []
    for _aid, _params in _ACTIONS:
        _p = dict(_params)
        if inject:
            _p["__drill__"] = True
        try:
            _r = _ae.execute_action(_aid, _p)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="m49350_action_drill.run", level="warning")
            _r = {"ok": False, "reason": f"异常: {type(_e).__name__}"}
        _out.append({"action_id": _aid, "ok": bool(_r.get("ok")),
                     "blocked": bool(_r.get("blocked")),
                     "reason": _r.get("reason")})
    return _out


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.50 刀3 动作执行演练")
    _ap.add_argument("--inject", action="store_true",
                     help="注入最小 fake 器官/InfoField（成功路径，审计行标 drill=true）")
    _ap.add_argument("--audit", default="",
                     help="审计文件路径（缺省 data/monitor/action_audit.jsonl）")
    _ns = _ap.parse_args()
    _out = run(_ns.inject, _ns.audit or None)
    _ok = sum(1 for x in _out if x["ok"])
    for x in _out:
        print("%-22s ok=%-5s blocked=%-5s %s" % (
            x["action_id"], x["ok"], x["blocked"], x.get("reason") or ""))
    print("\n[m49350] %d/%d 成功；distinct action_id=%d"
          % (_ok, len(_out), len({x["action_id"] for x in _out})))
    return 0 if _ok == len(_out) else 1


if __name__ == "__main__":
    raise SystemExit(main())
