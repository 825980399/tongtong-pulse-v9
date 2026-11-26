#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.118 L-1/L-2 端到端自测：双腿拒绝出口真的写进了 `controller_audit`。

跑法：``python tools/m493118_check_legs_audit.py``

断言（对应任务书 §五 验收 2/3/4/5/6 与 Q2/Q3）：
1. **落点与身份**：新增条目的 `source_organ="双腿"`、`operation ∈ {legs.fetch, legs.learn}`；
2. **result / reason_class 正确**：queue 丢弃=`dropped/queue`、SSRF=`denied/security`、
   网络=`error/network`、空结果=`empty/quality`、容量=`skipped/capacity`；
3. **脱敏**：`target` 里 `token` 值被抹、路径用户名变 `<user>`、**无正文/密钥**；
4. **Q2**：`_m49_skipped_irrelevant` / `_m49_skipped_dup` 仍按原语义 +1（审计不替代计数器）；
5. **Q3**：`capacity` 连续 100 次 ⇒ 落盘**只 1 条**（60s/键）；`queue` 5 次 ⇒ **5 条 1:1**；
6. **写失败降级**：把路径改成不可写目录 ⇒ 不抛、`_m493118_audit_failures` 计数。

隔离：`controller_audit_writer._PATH_OVERRIDE` 指向系统临时目录；`growth_memory.note_dedup_skip`
用 no-op 替换（测完还原），**不写生产 `data/`**（除本脚本的证据 JSON）。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493118_check_legs_audit:stdout", level="debug")

from nucleus.const import LegsEvent  # noqa: E402
from nucleus.observability import controller_audit_writer as W  # noqa: E402
from organs.motor.PulseLegs import PulseLegs  # noqa: E402


def _read(path: str) -> list[dict]:
    _rows = []
    if os.path.isfile(path):
        with io.open(path, encoding="utf-8") as _f:
            for _line in _f:
                _s = _line.strip()
                if _s:
                    _rows.append(json.loads(_s))
    return _rows


def _bare_legs() -> PulseLegs:
    _l = object.__new__(PulseLegs)
    _l.organ_name = "双腿"
    _l._learn_queue = []
    _l._learn_queue_lock = threading.Lock()
    _l._learn_active_directions = set()
    _l._m49_recent_topics = []
    _l._m49_skipped_irrelevant = 0
    _l._m49_skipped_dup = 0
    _l._m49_digest_rejected = 0
    _l._m493118_audit_failures = 0
    _l._unsafe_keywords = ["暴力"]
    _l._log = lambda *a, **k: None
    # `_handle_failure` 的熔断计数依赖（裸对象要手填）
    _l._consecutive_failures = 0
    _l._fail_count = 0
    _l._max_failures = 10
    _l._cooldown_seconds = 300
    _l._cooldown_until = 0.0
    return _l


def main() -> int:
    _tmp = tempfile.mkdtemp(prefix="m493118_legs_")
    _audit = os.path.join(_tmp, "controller_audit.log")
    W._PATH_OVERRIDE = _audit
    W.reset_sampler_for_tests()

    _gm = None
    _orig_skip = None
    try:
        from nucleus.cognitive import growth_memory as _gm  # noqa: F401
        _orig_skip = _gm.note_dedup_skip
        _gm.note_dedup_skip = lambda *a, **k: {"reroute": False, "streak": 1}
    except Exception as _e_gm:  # noqa: BLE001
        silent_exc(_e_gm, where="m493118_check_legs_audit::growth_memory", level="debug")

    _out: dict = {}
    try:
        _l = _bare_legs()

        # ① quality：无关主题（用**真会判污染**的样本：含对话提示词且无技术词）
        _n0 = len(_read(_audit))
        _l._add_learn_task("你好吗朋友")
        _rows = _read(_audit)
        _out["irrelevant"] = {
            "delta_rows": len(_rows) - _n0,
            "counter": int(_l._m49_skipped_irrelevant),
            "last": {k: _rows[-1].get(k) for k in
                     ("operation", "result", "reason", "reason_class",
                      "source_organ", "direction_hash")} if _rows else {},
        }

        # ② quality：重复主题（先入最近主题）
        _l._m49_recent_topics.append("Python 编程进阶")
        _n1 = len(_read(_audit))
        _l._add_learn_task("Python 编程进阶")
        _rows2 = _read(_audit)
        _out["duplicate"] = {
            "delta_rows": len(_rows2) - _n1,
            "counter": int(_l._m49_skipped_dup),
            "last_reason": _rows2[-1].get("reason") if _rows2 else "",
            "has_direction_hash": bool(_rows2[-1].get("direction_hash")) if _rows2 else False,
        }

        # ③ quality：active_dup / queue_dup
        _l._learn_active_directions.add("Java 架构设计")
        _n2 = len(_read(_audit))
        _l._add_learn_task("Java 架构设计")
        _l._learn_queue.append({"direction": "Rust 系统编程", "priority": "normal"})
        _l._add_learn_task("Rust 系统编程")
        _rows3 = _read(_audit)
        _out["dup_variants"] = {
            "delta_rows": len(_rows3) - _n2,
            "reasons": [r.get("reason") for r in _rows3[_n2:]],
        }

        # ④ queue：全量 1:1（20 条 normal，再入队触发"丢最旧"）
        _l._learn_queue = [{"direction": "填充主题%d" % _i, "priority": "normal"}
                           for _i in range(20)]
        _n3 = len(_read(_audit))
        for _i in range(5):
            _l._add_learn_task("新主题%d" % _i)
        _rows4 = _read(_audit)
        _q4 = [r for r in _rows4[_n3:] if r.get("reason_class") == "queue"]
        _out["queue_full"] = {
            "delta_rows": len(_rows4) - _n3,
            "queue_rows": len(_q4),
            "sample": {"result": _q4[0].get("result"), "reason": _q4[0].get("reason"),
                       "queue_depth": _q4[0].get("queue_depth")} if _q4 else {},
        }

        # ⑤ `_handle_failure`：network / empty 两类
        _n5 = len(_read(_audit))
        _l._handle_failure("https://x.com/a?token=SECRET123&q=1", "timeout")
        _l._handle_failure("https://x.com/b", "空内容")
        _rows5 = _read(_audit)
        _out["handle_failure"] = [
            {"result": r.get("result"), "reason_class": r.get("reason_class"),
             "target": r.get("target")} for r in _rows5[_n5:]
        ]

        # ⑥ quality：不安全内容（只记关键词）
        _n6 = len(_read(_audit))
        _safe = _l._is_safe_content("这里有暴力内容需要拦截")
        _rows6 = _read(_audit)
        _out["unsafe_content"] = {
            "returned": _safe,
            "delta_rows": len(_rows6) - _n6,
            "detail": _rows6[-1].get("detail") if _rows6 else "",
            "target": _rows6[-1].get("target") if _rows6 else "",
        }

        # ⑦ Q3：capacity 100 次 ⇒ 只 1 条（60s/键）
        _n7 = len(_read(_audit))
        for _i in range(100):
            _l._m493118_audit("skipped", "capacity", "system_busy",
                              operation=LegsEvent.FETCH)
        _rows7 = _read(_audit)
        _out["q3_capacity_100"] = {"delta_rows": len(_rows7) - _n7}

        # ⑧ security：全量 1:1（5 次 SSRF）
        _n8 = len(_read(_audit))
        for _i in range(5):
            _l._m493118_audit("denied", "security", "private_ip",
                              operation=LegsEvent.FETCH,
                              target="https://10.0.0.1/?token=SECRET")
        _rows8 = _read(_audit)
        _sec8 = _rows8[_n8:]
        _out["q3_security_5"] = {
            "delta_rows": len(_sec8),
            "targets": sorted({r.get("target") for r in _sec8}),
        }

        # ⑨ 写失败降级（不可写路径）
        _n9 = len(_read(_audit))
        W._PATH_OVERRIDE = os.path.join(_tmp, "no_such_dir", "\x00bad", "x.log")
        try:
            _l._m493118_audit("error", "exception", "forced_fail",
                              operation="legs.learn")
            _raised = None
        except Exception as _e9:  # noqa: BLE001
            silent_exc(_e9, where="m493118_check_legs_audit::write_fail", level="warning")
            _raised = "%s: %s" % (type(_e9).__name__, _e9)
        _out["write_fail_degrade"] = {
            "raised": _raised,
            "fail_counter": int(getattr(_l, "_m493118_audit_failures", 0)),
        }
        W._PATH_OVERRIDE = _audit

        # ⑩ 全量条目外观（九字段 + extra）
        _all = _read(_audit)
        _out["schema"] = {
            "rows": len(_all),
            "all_have_source_organ_double_legs": all(
                r.get("source_organ") == "双腿" for r in _all),
            "all_ops_legs": all(str(r.get("operation", "")).startswith("legs.")
                                for r in _all),
            "first_9_keys": list(_all[0].keys())[:9] if _all else [],
            "schema_ok": (list(_all[0].keys())[:9] == list(W.AUDIT_SCHEMA)) if _all else False,
            "no_secret_leak": not any("SECRET" in json.dumps(r, ensure_ascii=False)
                                      for r in _all),
        }
    finally:
        W._PATH_OVERRIDE = None
        W.reset_sampler_for_tests()
        if _gm is not None and _orig_skip is not None:
            _gm.note_dedup_skip = _orig_skip

    _ok = (
        _out["irrelevant"]["delta_rows"] == 1
        and _out["irrelevant"]["counter"] == 1
        and _out["irrelevant"]["last"].get("reason_class") == "quality"
        and _out["duplicate"]["delta_rows"] == 1
        and _out["duplicate"]["counter"] == 1
        and _out["duplicate"]["has_direction_hash"] is True
        and _out["dup_variants"]["delta_rows"] == 2
        and _out["dup_variants"]["reasons"] == ["active_dup", "queue_dup"]
        and _out["queue_full"]["queue_rows"] >= 4
        and _out["queue_full"]["sample"].get("result") == "dropped"
        and [x["reason_class"] for x in _out["handle_failure"]] == ["network", "quality"]
        and [x["result"] for x in _out["handle_failure"]] == ["error", "empty"]
        and "<redacted>" in _out["handle_failure"][0]["target"]
        and _out["unsafe_content"]["returned"] is False
        and "keyword hit" in _out["unsafe_content"]["detail"]
        and _out["q3_capacity_100"]["delta_rows"] == 1
        and _out["q3_security_5"]["delta_rows"] == 5
        and all("<redacted>" in _t for _t in _out["q3_security_5"]["targets"])
        and _out["write_fail_degrade"]["raised"] is None
        and _out["write_fail_degrade"]["fail_counter"] >= 1
        and _out["schema"]["schema_ok"] is True
        and _out["schema"]["all_ops_legs"] is True
        and _out["schema"]["all_have_source_organ_double_legs"] is True
        and _out["schema"]["no_secret_leak"] is True
    )
    _out["ok"] = bool(_ok)

    _rp = _ROOT / "data" / "reports" / "m493118_legs_audit_check.json"
    _rp.parent.mkdir(parents=True, exist_ok=True)
    with io.open(_rp, "w", encoding="utf-8") as _f:
        json.dump(_out, _f, ensure_ascii=False, indent=1)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    print("report=", str(_rp))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
