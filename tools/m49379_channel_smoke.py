#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.79 刀4：新增智谱模型最小 smoke（每个模型**只发 1 次**最小请求）。

纪律：
  * 每模型 1 次、`max_tokens=1`，不批量压测、不消耗免费额度；
  * key 只读环境变量 `ZHIPU_API_KEY`，**不硬编码、不打印完整 key**；
  * 结果落 `data/monitor/channel_smoke_49379.json`，429/403 给出 invalid 建议。

用法：
    python -X utf8 tools/m49379_channel_smoke.py
    python -X utf8 tools/m49379_channel_smoke.py --dry-run   # 只列模型不请求
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_OUT = os.path.join(_ROOT, "data", "monitor", "channel_smoke_49379.json")

if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402
_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"

# 493.77 刀4 新增的 3 个模型
_MODELS = [
    ("zhipu-4-flash", "glm-4-flash", 10),
    ("zhipu-4-flash-250414", "glm-4-flash-250414", 11),
    ("zhipu-z1-flash", "glm-z1-flash", 12),
]


def _one(model: str, key: str, timeout: float = 20.0) -> dict:
    _body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 1,
        "stream": False,
    }).encode("utf-8")
    _req = urllib.request.Request(
        _URL, data=_body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"},
        method="POST")
    _t0 = time.time()
    try:
        with urllib.request.urlopen(_req, timeout=timeout) as _r:
            _txt = _r.read().decode("utf-8", errors="replace")
            return {"http": int(_r.status), "ok": True,
                    "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                    "body_head": _txt[:180]}
    except urllib.error.HTTPError as _e:
        try:
            _txt = _e.read().decode("utf-8", errors="replace")
        except Exception as _re:  # noqa: BLE001
            silent_exc(_re, where="m49379_channel_smoke.read_err_body", level="debug")
            _txt = ""
        return {"http": int(_e.code), "ok": False,
                "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                "body_head": _txt[:180]}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49379_channel_smoke._one", level="warning")
        return {"http": None, "ok": False,
                "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                "error": f"{type(_e).__name__}: {_e}"}


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    _key = os.environ.get("ZHIPU_API_KEY", "")
    if _ns.dry_run:
        print(json.dumps({"models": [m for m, _, _ in _MODELS],
                          "key_len": len(_key)}, ensure_ascii=False))
        return 0
    if not _key:
        print("[smoke] ZHIPU_API_KEY 未设，无法 smoke（不做假结论）")
        return 2
    _rows = []
    for _name, _model, _pri in _MODELS:
        _r = _one(_model, _key)
        _verdict = ("ok" if _r.get("ok")
                    else ("invalid" if _r.get("http") in (429, 403)
                          else f"error_{_r.get('http')}"))
        _row = {"channel": _name, "model": _model, "priority": _pri,
                "ts": round(time.time(), 3), **_r, "verdict": _verdict}
        _rows.append(_row)
        print(f"[smoke] {_name:24s} http={_r.get('http')} "
              f"{_r.get('elapsed_ms')}ms -> {_verdict}")
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump({"ts": round(time.time(), 3), "key_len": len(_key),
                   "rows": _rows}, _f, ensure_ascii=False, indent=2)
    print(f"[smoke] 结果落盘 {os.path.relpath(_OUT, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
