# -*- coding: utf-8 -*-
"""★493.245 内存归因文件触发面：data/mem_probe_request.json → m365_mem_attribution。

约定：
  - 请求件由运维/星轨写，代码只读 + 改名（.done），绝不自己创建请求件。
  - 节拍里只做一次 os.path.exists；存在才读这一份。
  - 任何异常走 silent_exc(level="warning")，并尽量把错误写进 result。
  - 不新开线程；start 的 already_running 原样透出。
"""
import json
import os
import time

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REQ = os.path.join(_ROOT, "data", "mem_probe_request.json")
_RES = os.path.join(_ROOT, "data", "mem_probe_result.json")
_DONE = _REQ + ".done"
_log = get_module_logger("m245_mem_probe_request")


def _enabled() -> bool:
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M245_MEM_PROBE_REQUEST", True))
    except Exception as _e:
        silent_exc(_e, where="mem_probe_request._enabled", level="debug")
        return True


def _write_result(payload: dict) -> None:
    try:
        _tmp = _RES + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(payload, _f, ensure_ascii=False)
            _f.flush()
            os.fsync(_f.fileno())
        os.replace(_tmp, _RES)
    except Exception as _e:
        silent_exc(_e, where="mem_probe_request._write_result", level="warning")


def _handle(req: dict) -> dict:
    from nucleus import m365_mem_attribution as _m
    _action = str(req.get("action") or "").lower()
    if _action == "start":
        _r = _m.start(duration=float(req.get("duration", 600.0)),
                      interval=float(req.get("interval", 30.0)),
                      warmup=float(req.get("warmup", 120.0)),
                      note=str(req.get("note", "")))
    elif _action == "status":
        _r = _m.status()
        _r["ok"] = True
    elif _action == "stop":
        _r = _m.stop()
        _r.setdefault("out", _m.status().get("out", ""))
    else:
        _r = {"ok": False, "why": "unknown_action"}
    _r = dict(_r)
    _r.setdefault("why", "")
    _r.setdefault("out", "")
    _r.setdefault("samples", 0)
    _r.setdefault("pid", os.getpid())
    _r["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return _r


def poll_once():
    """检查一次请求件；不存在即返回。返回处理结果（无请求时为 None）。"""
    if not _enabled():
        return None
    if not os.path.exists(_REQ):
        return None
    try:
        with open(_REQ, "r", encoding="utf-8") as _f:
            _req = json.load(_f)
        if not isinstance(_req, dict):
            raise ValueError("request_not_object")
        _res = _handle(_req)
    except Exception as _e:
        silent_exc(_e, where="mem_probe_request.poll_once", level="warning")
        _res = {"ok": False, "why": "%s: %s" % (type(_e).__name__, _e),
                "out": "", "pid": os.getpid(),
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "samples": 0}
    _write_result(_res)
    try:
        os.replace(_REQ, _DONE)
    except Exception as _e:
        silent_exc(_e, where="mem_probe_request.rename_done", level="warning")
    return _res
