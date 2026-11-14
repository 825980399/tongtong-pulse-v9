#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.33 刀3：真实入站对话探针（走**生产** Web 对话端点，非合成影子行）。

任务书要求「真实对话触发的影子行 ≥10 条/天，且 origin=live 单独统计」。
影子 writer 是纯事件驱动的，没有真实入站 chat 就没有 live 行。本工具通过
``functions/web_chat.py:663 POST /send`` 发送真实聊天消息（payload 里
``is_synthetic=False``，与真实用户在 Web 聊天框输入走**完全同一条链**），
由 ``PulseCortex._on_chat_message`` 产生 ``origin=live`` 影子行。

★诚实口径：这些是**操作方主动发起的真实入站 chat 事件**，不是合成/回放/启动
  探针行（故 is_synthetic=False、origin=live），但也**不是自然用户流量**；
  报告里不得把它们说成「日活用户对话」。任务书 §三明确允许「主动交互」。

    python tools/m49333_chat_probe.py --count 12
    python tools/m49333_chat_probe.py --check
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nucleus._silent_except import silent_exc

_ENDPOINT = "http://127.0.0.1:5052/send"
_SHADOW = os.path.join("data", "monitor", "self_query_shadow.jsonl")

#: 互不相同的自我查询类问题（覆盖器官位置/功能/状态/身份等多类）。
QUERIES = [
    "我是谁", "胃在哪", "肝是干什么的", "肺现在怎么样", "心脏的功能是什么",
    "肾在哪", "肠负责什么", "脑在身体的什么位置", "脾的状态如何",
    "胰是干什么的", "胆在哪", "你现在有哪些器官在参与自我查询",
    "SelfIndexStore 是什么", "你的眼睛在哪", "胃的功能和状态怎么样",
    "心与肺有什么关系", "你现在感觉怎么样", "你有哪些身体器官",
]


def send_one(message: str, timeout: float = 20.0) -> dict:
    _body = json.dumps({"message": message}).encode("utf-8")
    _req = urllib.request.Request(
        _ENDPOINT, data=_body,
        headers={"Content-Type": "application/json", "Host": "127.0.0.1:5052"},
        method="POST")
    try:
        with urllib.request.urlopen(_req, timeout=timeout) as _r:
            return {"message": message, "http": _r.status,
                    "resp": _r.read().decode("utf-8", errors="replace")[:120]}
    except Exception as _e:
        silent_exc(_e, where="m49333_chat_probe.send_one", level="debug")
        return {"message": message, "http": None, "error": type(_e).__name__}


def daily_live_rows(date_str: str | None = None) -> dict:
    from nucleus.self_index import shadow_reinit as sr
    _date = date_str or time.strftime("%Y%m%d")
    _start = time.mktime(time.strptime(_date, "%Y%m%d"))
    _rows = sr.read_rows(_SHADOW)
    _today = [r for r in _rows if float(r.get("ts") or 0) >= _start]
    _live = [r for r in _today if r.get("origin") == "live"]
    _live_real = [r for r in _live if r.get("is_synthetic") is False]
    _tagged = {k: sum(1 for r in _today if sr.classify_origin(r) == k)
               for k in ("live", "synthetic", "replay", "startup_reinit",
                         "live_legacy", "unknown_legacy")}
    return {"date": _date, "today_rows": len(_today),
            "origin_live": len(_live), "live_is_synthetic_false": len(_live_real),
            "by_origin": {k: v for k, v in _tagged.items() if v},
            "target": 10, "PASS": len(_live) >= 10}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 刀3 真实入站对话探针")
    _ap.add_argument("--count", type=int, default=12)
    _ap.add_argument("--check", action="store_true")
    _ap.add_argument("--pause", type=float, default=0.4)
    _ns = _ap.parse_args()
    if _ns.check:
        print(json.dumps(daily_live_rows(), ensure_ascii=False, indent=2))
        return 0
    _before = daily_live_rows()["origin_live"]
    _sent = []
    for _i in range(_ns.count):
        _q = QUERIES[_i % len(QUERIES)]
        _sent.append(send_one(_q))
        time.sleep(_ns.pause)
    time.sleep(2.0)
    _after = daily_live_rows()
    print(json.dumps({
        "endpoint": _ENDPOINT, "sent": len(_sent),
        "http_200": sum(1 for x in _sent if x.get("http") == 200),
        "errors": [x for x in _sent if x.get("http") != 200],
        "live_before": _before, "live_after": _after["origin_live"],
        "live_delta": _after["origin_live"] - _before,
        "verify": _after,
    }, ensure_ascii=False, indent=2))
    return 0 if _after["PASS"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
