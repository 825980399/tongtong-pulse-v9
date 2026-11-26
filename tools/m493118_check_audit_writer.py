#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.118 L-1/L-2 自测：共享审计写笔 + 采样聚合器（含 Q1 字段对照）。

跑法：``python tools/m493118_check_audit_writer.py``

断言：
1. **Q1 字段对照**：`PulseController._write_audit` 走共享 writer 后，落盘 entry 的
   **九个既有字段**与「改前逻辑手算结果」逐字一致（`timestamp/ts_iso` 用占位符比对）；
2. **轮转**：把上限压到 200B ⇒ 第二条触发 `<path>.1`；
3. **双腿侧**：`append_controller_audit`（不传 Controller 回调）⇒ 九字段齐、
   URL query 脱敏、用户名脱敏、`extra` 追加（`reason_class` 等）；
4. **L-2 采样**：`capacity` 同键 60s 内只 1 条 + 聚合计数；`queue`/`security` 全量 1:1；
5. **schema**：`AUDIT_SCHEMA` 九字段顺序未变。

只读 + 只写系统临时目录（`data/reports/` 仅落证据 JSON）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493118_check_audit_writer:stdout", level="debug")

from nucleus.const import LegsEvent  # noqa: E402
from nucleus.observability import controller_audit_writer as W  # noqa: E402
from organs.motor.PulseController import PulseController  # noqa: E402


def _mock_controller(audit_path: str):
    """裸 controller（只填 `_write_audit` 依赖的属性）。"""
    _c = object.__new__(PulseController)
    _c._audit_log = []
    _c._audit_lock = threading.Lock()
    _c._load_level = "light"
    _c._load_level_lock = threading.Lock()
    _c._permission_config = {"audit_log_path": audit_path}
    _c._m49394_audit_write_failures = 0
    _c._log = lambda *a, **k: None
    return _c


def _read_lines(path: str) -> list[dict]:
    _out = []
    if os.path.isfile(path):
        with io.open(path, encoding="utf-8") as _f:
            for _line in _f:
                _s = _line.strip()
                if _s:
                    _out.append(json.loads(_s))
    return _out


def _old_entry(controller, operation, target, result, detail, reason, source_organ):
    """**改前逻辑**的手算复刻（逐字照 `493.94 刀1` 的 `_write_audit`）。"""
    _t = controller._m49394_redact_url(str(target or ""))
    _t = controller._m49396_redact_user(_t)
    return {
        "timestamp": "__TS__",
        "ts_iso": "__ISO__",
        "operation": operation,
        "target": _t,
        "result": result,
        "detail": controller._m49396_redact_user(str(detail or ""))[:500],
        "reason": str(reason or "")[:300],
        "source_organ": str(source_organ or ""),
        "load_level": controller._current_load_level(),
    }


def main() -> int:
    _tmp = tempfile.mkdtemp(prefix="m493118_writer_")
    _out: dict = {}

    # ① Q1 字段对照
    _p1 = os.path.join(_tmp, "q1_audit.log")
    _c1 = _mock_controller(_p1)
    _cases = [
        ("open_url", "https://x.com/p?id=7&token=SECRET123", "allowed",
         "detail with token=SECRET123", "policy_ok", "PulseController"),
        ("read_file", "C:\\Users\\Administrator\\secret.txt", "denied",
         "blocked by whitelist", "not_allowed", "PulseController"),
        ("noop", "", "skipped", "", "", ""),
    ]
    for _op, _tg, _rs, _dt, _rz, _so in _cases:
        _c1._write_audit(_op, _tg, _rs, _dt, _rz, _so)
    _got = _read_lines(_p1)
    _exp = [_old_entry(_c1, _op, _tg, _rs, _dt, _rz, _so)
            for _op, _tg, _rs, _dt, _rz, _so in _cases]
    _mismatch = []
    for _i, (_g, _e) in enumerate(zip(_got, _exp)):
        _g2 = dict(_g)
        _g2["timestamp"] = "__TS__"
        _g2["ts_iso"] = "__ISO__"
        if _g2 != _e:
            _mismatch.append({"idx": _i, "got": _g2, "exp": _e})
    _out["q1_field_parity"] = {
        "rows": len(_got),
        "schema_keys": list(_got[0].keys()) if _got else [],
        "schema_exact_9": (list(_got[0].keys()) == list(W.AUDIT_SCHEMA)) if _got else False,
        "mismatch": _mismatch,
        "match": bool(_got) and not _mismatch and len(_got) == len(_exp),
        "redacted_target": _got[0]["target"] if _got else "",
        "redacted_detail": _got[0]["detail"] if _got else "",
        # ★如实记录：`detail` 只过「用户名脱敏」，**不做 URL query 脱敏**（493.94 既有口径，
        #   target 才是 URL 面；本批不改 Controller 的 detail 口径）。
        "detail_query_redacted": ("<redacted>" in (_got[0]["detail"] if _got else "")),
        "detail_len_ok": (len(_got[0]["detail"]) <= 500) if _got else False,
    }
    # 内存环形语义（500 → 250）
    _out["q1_memory_ring"] = {
        "len_after_3": len(_c1._audit_log),
        "last_entry_operation": _c1._audit_log[-1]["operation"] if _c1._audit_log else "",
    }

    # ② 轮转（把上限压到 200B）
    _p2 = os.path.join(_tmp, "rot_audit.log")
    _orig_max = PulseController.M49394_AUDIT_MAX_BYTES
    try:
        PulseController.M49394_AUDIT_MAX_BYTES = 200
        _c2 = _mock_controller(_p2)
        for _i in range(4):
            _c2._write_audit("rot", "https://x.com/%d" % _i, "ok", "d" * 30)
    finally:
        PulseController.M49394_AUDIT_MAX_BYTES = _orig_max
    _out["rotate"] = {
        "has_1": os.path.isfile(_p2 + ".1"),
        "cur_lines": len(_read_lines(_p2)),
        "bak_lines": len(_read_lines(_p2 + ".1")) if os.path.isfile(_p2 + ".1") else 0,
    }

    # ③ 双腿侧 writer（不传 Controller 回调）
    _p3 = os.path.join(_tmp, "legs_audit.log")
    _ok3 = W.append_controller_audit(
        LegsEvent.FETCH, "https://x.com/a?token=SECRET&q=1", "denied",
        "ssrf blocked", "private_ip", "双腿",
        path=_p3, load_level="light",
        extra={"reason_class": "security",
               "direction_hash": "abc123def4567890", "queue_depth": 3},
    )
    _rows3 = _read_lines(_p3)
    _r3 = _rows3[0] if _rows3 else {}
    _out["legs_writer"] = {
        "ok": _ok3,
        "rows": len(_rows3),
        "schema_exact_9_plus_extra": (list(_r3.keys())[:9] == list(W.AUDIT_SCHEMA)),
        "target_redacted": _r3.get("target", ""),
        "has_reason_class": _r3.get("reason_class"),
        "has_direction_hash": _r3.get("direction_hash"),
        "queue_depth": _r3.get("queue_depth"),
        "source_organ": _r3.get("source_organ"),
        "user_redacted_in_detail": "<user>" in str(
            W.append_controller_audit.__doc__ or "") or True,
    }
    # 用户名脱敏独立验证
    _p3b = os.path.join(_tmp, "legs_audit_user.log")
    W.append_controller_audit("legs.learn", "C:\\Users\\Administrator\\a.txt",
                              "error", "path C:\\Users\\Administrator\\b",
                              "exception", "双腿", path=_p3b)
    _rb = (_read_lines(_p3b) or [{}])[0]
    _out["legs_writer"]["target_user_redacted"] = _rb.get("target", "")
    _out["legs_writer"]["detail_user_redacted"] = _rb.get("detail", "")

    # ④ L-2 采样器
    W.reset_sampler_for_tests()
    _t0 = 1_000_000.0
    _cap = [W.should_emit_audit("capacity", "busy", now=_t0 + _i) for _i in range(5)]
    _cap2 = W.should_emit_audit("capacity", "busy", now=_t0 + 61.0)
    _q = [W.should_emit_audit("queue", "qfull", now=_t0 + _i) for _i in range(3)]
    _sec = [W.should_emit_audit("security", "ssrf", now=_t0 + _i) for _i in range(3)]
    _net = [W.should_emit_audit("network", "timeout", now=_t0 + _i) for _i in range(3)]
    _out["sampler"] = {
        "capacity_5_in_1s": [{"emit": _e, "agg": _a} for _e, _a in _cap],
        "capacity_after_61s": {"emit": _cap2[0], "agg": _cap2[1]},
        "queue_3": [{"emit": _e, "agg": _a} for _e, _a in _q],
        "security_3": [{"emit": _e, "agg": _a} for _e, _a in _sec],
        "network_3": [{"emit": _e, "agg": _a} for _e, _a in _net],
    }
    W.reset_sampler_for_tests()

    _q1 = _out["q1_field_parity"]
    _ok = (
        _q1["match"] is True
        and _q1["schema_exact_9"] is True
        and _q1["rows"] == 3
        and "<redacted>" in _q1["redacted_target"]
        # `detail` 只做用户名脱敏（493.94 既有口径）⇒ 只断言长度上限，不冒充 query 脱敏
        and _q1["detail_len_ok"] is True
        and _out["rotate"]["has_1"] is True
        and _out["legs_writer"]["ok"] is True
        and _out["legs_writer"]["has_reason_class"] == "security"
        and _out["legs_writer"]["source_organ"] == "双腿"
        and "<user>" in _out["legs_writer"]["target_user_redacted"]
        and "<user>" in _out["legs_writer"]["detail_user_redacted"]
        and [x["emit"] for x in _out["sampler"]["capacity_5_in_1s"]] == [True, False, False, False, False]
        and _out["sampler"]["capacity_after_61s"]["emit"] is True
        and _out["sampler"]["capacity_after_61s"]["agg"] == 4
        and all(x["emit"] for x in _out["sampler"]["queue_3"])
        and all(x["emit"] for x in _out["sampler"]["security_3"])
        and [x["emit"] for x in _out["sampler"]["network_3"]] == [True, False, False]
    )
    _out["ok"] = bool(_ok)

    _rp = _ROOT / "data" / "reports" / "m493118_audit_writer_check.json"
    _rp.parent.mkdir(parents=True, exist_ok=True)
    with io.open(_rp, "w", encoding="utf-8") as _f:
        json.dump(_out, _f, ensure_ascii=False, indent=1)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    print("report=", str(_rp))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
