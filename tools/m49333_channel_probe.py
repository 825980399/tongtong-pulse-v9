#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.33 刀5/刀6/刀7/刀8：渠道替换/接入后真机验证（发一条测试请求，确认不返回 403）。

只读 config.REMOTE_API_CHANNELS，对本次变更的目标渠道各发一条最小 chat
completions 请求，报告 HTTP 状态码与判定。失败原因分级：
  - ok(2xx)         ：渠道真能用（配额内）
  - 401/403         ：鉴权或额度问题（本批要消灭的「失效」）
  - 400/422         ：请求格式（探针本身需调整，不一定是渠道问题）
  - conn/timeout    ：环境网络受限，非代码缺陷（如实报出）

用法：
  python -X utf8 tools/m49333_channel_probe.py            # 测全部目标渠道
  python -X utf8 tools/m49333_channel_probe.py --out tmp/m49333_chan.json
  python -X utf8 tools/m49333_channel_probe.py --names bailian-glm53 volcengine-doubao-pro
"""
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error

# 统一可见化：优先项目内 silent_exc（cw2 门禁认它）；独立运行兜底等价实现。
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from nucleus._silent_except import silent_exc
except Exception:  # 独立运行兜底（不静默：写 stderr）
    def silent_exc(e, where="", level="debug"):  # type: ignore[misc]
        sys.stderr.write(f"[probe] {where} {type(e).__name__}: {e}\n")

# 目标渠道：刀5 替换的 4 个百炼渠道 + 刀6 火山豆包 + 刀6(real) ark + 刀7 魔搭 + 刀8 智谱
TARGETS = [
    "bailian-deepseek-v41-flash",
    "bailian-glm53",
    "bailian-deepseek-v4-pro",
    "bailian-qwen35-flash",
    "volcengine-doubao-pro",
    "volcengine-doubao-lite",
    "ark-seed-evolving-new",       # 刀6(real)：换 Key 后验证
    "modelscope",                  # 刀7：既有渠道换 Key 后验证
    "modelscope-qwen-plus",        # 刀7：新增
    "zhipu-glm-47",                # 刀8：新增 GLM-4.7
    "zhipu-glm-45-air",            # 刀8：新增 GLM-4.5-Air
]


def _probe(name: str, url: str, key: str, model: str, timeout: float = 25.0) -> dict:
    _body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "你好"}],
        "max_tokens": 16,
    }).encode("utf-8")
    _req = urllib.request.Request(url, data=_body, method="POST")
    _req.add_header("Content-Type", "application/json")
    _req.add_header("Authorization", f"Bearer {key}")
    _t0 = time.time()
    try:
        with urllib.request.urlopen(_req, timeout=timeout) as _r:
            _status = _r.status
            _txt = _r.read(400).decode("utf-8", "replace")
        return {"name": name, "model": model, "status": _status,
                "ok": 200 <= _status < 300,
                "elapsed_sec": round(time.time() - _t0, 2),
                "snippet": _txt[:200]}
    except urllib.error.HTTPError as _e:
        _txt = _e.read(400).decode("utf-8", "replace") if hasattr(_e, "read") else ""
        silent_exc(_e, where="m49333_channel_probe._probe", level="debug")
        return {"name": name, "model": model, "status": _e.code,
                "ok": False,
                "elapsed_sec": round(time.time() - _t0, 2),
                "error": f"HTTP {_e.code}: {_txt[:200]}"}
    except Exception as _e:  # 连接失败 / 超时 / SSL 等环境层
        silent_exc(_e, where="m49333_channel_probe._probe", level="debug")
        return {"name": name, "model": model, "status": None,
                "ok": False,
                "elapsed_sec": round(time.time() - _t0, 2),
                "error": f"{type(_e).__name__}: {str(_e)[:160]}"}


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.33 渠道真机验证")
    _ap.add_argument("--out", default="")
    _ap.add_argument("--names", nargs="*", default=None,
                     help="只测指定渠道名（默认测全部目标渠道）")
    _ap.add_argument("--timeout", type=float, default=25.0)
    _ns = _ap.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import config
    _chs = {c["name"]: c for c in config.REMOTE_API_CHANNELS.get("default_channels", [])}
    _names = _ns.names or TARGETS
    _missing = [n for n in _names if n not in _chs]
    if _missing:
        print(f"[WARN] 以下渠道在 REMOTE_API_CHANNELS 中不存在：{_missing}",
              file=sys.stderr)
    _results = []
    for _n in _names:
        _c = _chs.get(_n)
        if _c is None:
            _results.append({"name": _n, "status": None, "ok": False,
                             "error": "channel_not_found"})
            continue
        if not _c.get("enabled"):
            _results.append({"name": _n, "status": None, "ok": False,
                             "error": "channel_disabled"})
            continue
        _r = _probe(_n, _c["api_url"], _c["api_key"], _c["model"], _ns.timeout)
        _results.append(_r)
        _mark = "OK " if _r["ok"] else "FAIL"
        print(f"  [{_mark}] {_n:28s} model={_c['model']:24s} "
              f"status={_r.get('status')} {_r.get('error','') or _r.get('snippet','')[:60]}")
    _passed = sum(1 for r in _results if r["ok"])
    _summary = {
        "targets": _names, "results": _results,
        "passed": _passed, "total": len(_results),
        "all_ok": _passed == len(_results),
        "note": "本批只验证「替换/接入后不发 403」；环境网络受限时 conn/timeout "
                "属环境层，不代表渠道配置错误，需在生产网络重测。",
    }
    print(f"\n通过 {_passed}/{len(_results)} 个目标渠道"
          f"（{'全部通过' if _summary['all_ok'] else '存在未通过'}）")
    if _ns.out:
        os.makedirs(os.path.dirname(_ns.out) or ".", exist_ok=True)
        with open(_ns.out, "w", encoding="utf-8") as _f:
            json.dump(_summary, _f, ensure_ascii=False, indent=2)
    return 0 if _summary["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
