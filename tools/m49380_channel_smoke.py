#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.80 刀6：百炼/千帆渠道逐渠道最小 smoke（每渠道 1 次，记录 http/耗时/key_len）。

纪律：
  * 每渠道**只发 1 次**、`max_tokens=1`，不批量压测；
  * key 只从 config 渠道配置里取（已是 `os.environ.get(...)`），**不打印明文**，只打长度；
  * 结果落 `data/monitor/channel_smoke_49380.json`；
  * 给出 ok / exhausted(invalid) / invalid 三态建议，不自动改 config（由人裁决）。

用法：
    python -X utf8 tools/m49380_channel_smoke.py --dry-run
    python -X utf8 tools/m49380_channel_smoke.py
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
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT = os.path.join(_ROOT, "data", "monitor", "channel_smoke_49380.json")

# 任务书点名的渠道（百炼 5 替换 + kimi/qwen38-max 三条 ok+http_error + 千帆）
_NAMES = [
    "bailian-qwen36-flash", "bailian-qwen35-flash",
    "bailian-deepseek-v41-flash", "bailian-glm53",
    "bailian-deepseek-v4-pro", "qianfan-ernie51",
    "bailian-kimi-k31-pro", "bailian-kimi-k3", "bailian-qwen38-max",
]


def _channels() -> list[dict]:
    import config
    _ls = config.REMOTE_API_CHANNELS.get("default_channels") or []
    _by = {c.get("name"): c for c in _ls}
    return [(_by[n] | {"name": n}) for n in _NAMES if n in _by]


def _one(ch: dict, timeout: float = 25.0) -> dict:
    _url = str(ch.get("api_url") or "")
    _key = str(ch.get("api_key") or "")
    _model = str(ch.get("model") or "")
    _t0 = time.time()
    if not _url or not _key:
        return {"http": None, "ok": False, "elapsed_ms": 0,
                "error": "missing_url_or_key", "key_len": len(_key)}
    _body = json.dumps({
        "model": _model,
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 1, "stream": False,
    }).encode("utf-8")
    _req = urllib.request.Request(
        _url, data=_body,
        headers={"Authorization": f"Bearer {_key}",
                 "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(_req, timeout=timeout) as _r:
            _txt = _r.read().decode("utf-8", errors="replace")
            return {"http": int(_r.status), "ok": True,
                    "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                    "key_len": len(_key), "body_head": _txt[:160]}
    except urllib.error.HTTPError as _e:
        try:
            _txt = _e.read().decode("utf-8", errors="replace")
        except Exception as _re:  # noqa: BLE001
            silent_exc(_re, where="m49380_channel_smoke.read_err", level="debug")
            _txt = ""
        return {"http": int(_e.code), "ok": False,
                "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                "key_len": len(_key), "body_head": _txt[:200]}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49380_channel_smoke._one", level="debug")
        return {"http": None, "ok": False,
                "elapsed_ms": round((time.time() - _t0) * 1000, 1),
                "key_len": len(_key), "error": f"{type(_e).__name__}: {_e}"}


def _verdict(r: dict) -> str:
    if r.get("ok"):
        return "ok"
    _h = r.get("http")
    _b = str(r.get("body_head") or "").lower()
    if _h in (401, 402):
        return "invalid_auth"
    if _h == 403 or "free quota exhausted" in _b or "insufficient" in _b \
            or "allocationquota" in _b:
        return "exhausted"
    if _h == 429:
        return "rate_limited"
    return f"error_{_h}"


def main() -> int:
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()
    _chs = _channels()
    if _ns.dry_run:
        print(json.dumps([{"name": c.get("name"), "model": c.get("model"),
                           "priority": c.get("priority"),
                           "key_len": len(str(c.get("api_key") or ""))}
                          for c in _chs], ensure_ascii=False, indent=2))
        return 0
    _rows = []
    for _c in _chs:
        _r = _one(_c)
        _v = _verdict(_r)
        _row = {"name": _c.get("name"), "model": _c.get("model"),
                "priority": _c.get("priority"),
                "enabled": _c.get("enabled"),
                "ts": round(time.time(), 3), "_verdict": _v, **_r}
        _rows.append(_row)
        print(f"[smoke] {_row['name']:30s} http={_r.get('http')} "
              f"{_r.get('elapsed_ms')}ms key_len={_r.get('key_len')} -> {_v}")
    os.makedirs(os.path.dirname(_OUT), exist_ok=True)
    with open(_OUT, "w", encoding="utf-8") as _f:
        json.dump({"ts": round(time.time(), 3), "rows": _rows},
                  _f, ensure_ascii=False, indent=2)
    print(f"[smoke] 落盘 {os.path.relpath(_OUT, _ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
