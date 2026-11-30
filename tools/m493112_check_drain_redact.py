#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.112 刀1 自测：subprocess drain 的**脱敏 / 每秒限流 / dropped·redacted**。

跑法：``python tools/m493112_check_drain_redact.py``

六个用例（任务书 §2.4）：
| 用例 | 输入 | 期望落盘 |
|---|---|---|
| URL query | `https://x.com/p?a=1&token=abc123` | `?a=***&token=***` |
| sk 密钥 | `key=sk-ABCDEFGH12345678` | `key=sk-***` |
| Bearer | `Authorization: Bearer eyJhbGciOiJIUzI1` | `Authorization: Bearer ***` |
| 盘符用户 | `C:\\Users\\Administrator\\AppData\\Roaming` | `C:\\Users\\***\\AppData\\Roaming` |
| 限流 | 一秒写 201 行 | 落盘 200 行、`dropped=1` |
| 关开关 | `M493112_DRAIN_REDACT=False` | 原样落盘、`redacted=0` |

全程走真实 `start_drain()` + `io.StringIO` 假管道，**只写系统临时目录**。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493112_check_drain_redact:stdout", level="debug")

import config  # noqa: E402
from nucleus import subprocess_drain as SD  # noqa: E402


def _run_drain(lines, tmpdir, name, max_bytes=16 * 1024 * 1024):
    """跑一次真实 drain（StringIO 假管道），返回 (落盘全文, stats)。"""
    SD.reset_for_tests()
    _p = os.path.join(tmpdir, name + ".log")
    _pipe = io.StringIO("".join(lines))
    _t = SD.start_drain(_pipe, name, _p, max_bytes=max_bytes)
    if _t is not None:
        _t.join(timeout=10)
    _txt = ""
    if os.path.isfile(_p):
        with open(_p, encoding="utf-8") as _f:
            _txt = _f.read()
    return _txt, SD.get_drain_stats()


def _body(txt: str) -> list:
    """去掉 drain 头行（`===== ts name =====`），返回正文行。"""
    _i = txt.find("=====")
    if _i < 0:
        return txt.splitlines()
    _nl = txt.find("\n", _i)
    return txt[_nl + 1:].splitlines() if _nl >= 0 else []


def main() -> int:
    _tmp = tempfile.mkdtemp(prefix="m493112_d1_")
    _out: dict = {}

    # ①-④ 四条脱敏规则（一次跑四条，逐条断言）
    _cases = {
        "url_query": ("https://x.com/p?a=1&token=abc123\n",
                      "https://x.com/p?a=***&token=***"),
        "sk_key": ("key=sk-ABCDEFGH12345678\n", "key=sk-***"),
        "bearer": ("Authorization: Bearer eyJhbGciOiJIUzI1\n",
                   "Authorization: Bearer ***"),
        "win_user": (r"C:\Users\Administrator\AppData\Roaming" + "\n",
                     r"C:\Users\***\AppData\Roaming"),
    }
    for _k, (_in, _exp) in _cases.items():
        _txt, _st = _run_drain([_in], _tmp, name=_k)
        _lines = _body(_txt)
        _out[_k] = {
            "got": _lines[0] if _lines else "",
            "expected": _exp,
            "match": bool(_lines) and _lines[0] == _exp,
            "redacted": int((_st.get("pipes") or {}).get(_k, {}).get("redacted", 0)),
        }

    # ⑤ 限流：一秒 201 行 ⇒ 落盘 200、dropped=1
    _t0 = time.time()
    _frac = _t0 - int(_t0)
    if _frac > 0.7:
        # 等到下一整秒开头，避免 201 行跨秒导致 dropped 不足
        time.sleep(1.02 - _frac)
    _rows = ["row-%03d\n" % _i for _i in range(201)]
    _txt5, _st5 = _run_drain(_rows, _tmp, name="rate")
    _body5 = _body(_txt5)
    _p5 = (_st5.get("pipes") or {}).get("rate", {})
    _out["rate_limit"] = {
        "written_lines": len(_body5),
        "dropped": int(_p5.get("dropped", 0)),
        "cap": _p5.get("lines"),
    }

    # ⑥ 关开关 ⇒ 原样落盘、redacted=0
    _orig = config.M493112_DRAIN_REDACT
    try:
        config.M493112_DRAIN_REDACT = False
        _txt6, _st6 = _run_drain(
            ["https://x.com/p?a=1&token=abc123\n"], _tmp, name="off")
    finally:
        config.M493112_DRAIN_REDACT = _orig
    _lines6 = _body(_txt6)
    _out["switch_off"] = {
        "got": _lines6[0] if _lines6 else "",
        "raw_kept": bool(_lines6) and _lines6[0] == "https://x.com/p?a=1&token=abc123",
        "redacted": int((_st6.get("pipes") or {}).get("off", {}).get("redacted", 0)),
    }

    # ⑦ stats 字段齐（`dropped` / `redacted` 必须在每个 pipes 项里）
    _pipes = (_st6.get("pipes") or {})
    _out["stats_fields"] = {
        "has_dropped": all("dropped" in _v for _v in _pipes.values()),
        "has_redacted": all("redacted" in _v for _v in _pipes.values()),
        "legacy_keys_kept": all(
            all(_k in _v for _k in ("lines", "bytes", "errors"))
            for _v in _pipes.values()),
        "redact_block": _st6.get("redact"),
    }

    _ok = (
        all(_out[_k]["match"] and _out[_k]["redacted"] >= 1 for _k in _cases)
        and _out["rate_limit"]["written_lines"] == 200
        and _out["rate_limit"]["dropped"] == 1
        and _out["switch_off"]["raw_kept"] is True
        and _out["switch_off"]["redacted"] == 0
        and _out["stats_fields"]["has_dropped"] is True
        and _out["stats_fields"]["has_redacted"] is True
        and _out["stats_fields"]["legacy_keys_kept"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
