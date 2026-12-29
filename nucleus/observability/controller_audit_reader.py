#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.98 刀1（D-02）：**控制器审计只读 reader**。

## 为什么要它

洞鉴全局体检的 P0 之一：`data/monitor/controller_audit.log` **只写不读**——
B0 刀1 把审计落盘做到了 73 行，但**没有任何代码读它**，不告警、不进 health。
「有日志但没人看」等价于没有。

本模块是**只读**的解析层，作为后续所有项（B 假成功 / E DNS / F 肺锁）的**验收尺子**。

## 硬约束（逐条对应任务书 §刀1）

1. **只读**：绝不写审计文件（不 open("a")、不改 mtime）；
2. **只读尾部** `max_bytes`（默认 2MB）：避免心跳全量扫描几十 MB；
3. **先 `.log` 再 `.1`**，合并后按 `timestamp` 排序（`.1` 是更旧的历史）；
4. **解析失败记 `parse_errors`**，不静默丢行、不用 0 代替「没读到」；
5. `fake_success`：同一 `target` + `operation=open_url` + `reason=open_failed` 之后
   **`FAKE_SUCCESS_WINDOW_MS`（10ms）内**出现 `success` ——
   这是 B 项「浏览器没打开却报 success」的机械证据；
6. `target` 已在写侧脱敏（`_m49394_redact_url` + `_m49396_redact_user`），
   reader **不再二次脱敏**（二次脱敏会把 `<redacted>` 再包一层）；
7. `ssrf_block_stats()` 取不到写 **`None`**，**不写 0**（0 会被误读成「零拦截」）。
"""
from __future__ import annotations

import io
import json
import os
import time

import logging as _logging

_LOGGER = _logging.getLogger("pulse").getChild("observability.audit_reader")


def _silent(exc, where: str, level: str = "debug") -> None:
    """★493.98 D：内部异常记录（**永不抛**，且**不静默**）。

    为什么不用 `try: from ... import silent_exc / except ImportError: pass`：
    那样会成为 **5 处**被 cw2 判定的静默点（每个调用点一份）。
    这里收敛成**一个**函数，且 `ImportError` 时用标准 `logging` 兜底
    （日志本身失败才吞——那已无路可走）。
    """
    try:
        from nucleus._silent_except import silent_exc as _se
        _se(exc, where=where, level=level)
    except ImportError as _e_imp:
        # silent_exc 不可用（极早期/独立运行）⇒ 用标准 logging，**不是静默**
        _LOGGER.debug("[%s] %s: %s（silent_exc 不可用: %s）",
                      where, type(exc).__name__, exc, _e_imp)


#: 假成功判定窗口（毫秒）——任务书 §刀1 硬约束 4
FAKE_SUCCESS_WINDOW_MS = 10.0

#: 默认尾部读取上限（2MB）——任务书 §刀1 硬约束 2
DEFAULT_MAX_BYTES = 2_000_000

#: 视为「失败」的 result 值（用于 fake_success 的「前一次」判定）。
#:
#: ★493.99 刀7（G-06）：**`open_failed` 是 reason，不是 result** ——
#:   493.98 把它混进 result 列表是笔误（真实记录的 `result` 只有
#:   `success/error/denied`）。这里只留真正的 result 值。
_FAIL_RESULTS = ("error",)

#: ★493.99 刀7（G-06）：**`fake_success` 只认 `open_url` 的这一次失败**。
#:
#: 为什么必须加（烛微 G-06）：`_on_open_url` 内部会调 `_fetch_url_text`，
#: 后者从本批起写 `operation="fetch_url"`。若不加 operation 约束，
#: 会出现「**fetch 失败 + 紧接 open_url 成功**」被误判成 open_url 假成功
#: （两者 target 相同、时间差常 <10ms）—— **误报**，会掩盖真实问题。
_FAKE_SUCCESS_OPERATION = "open_url"
_FAKE_SUCCESS_REASON = "open_failed"


def _audit_paths() -> list:
    """审计文件路径（`.log` 在前，`.1` 在后）。

    路径来源优先读 `config.CONTROLLER_PERMISSION.audit_log_path`
    （与写侧 `PulseController._m49394_audit_path` 同源），取不到退默认。
    """
    _rel = "data/monitor/controller_audit.log"
    try:
        import config as _c
        _p = (getattr(_c, "CONTROLLER_PERMISSION", {}) or {}).get(
            "audit_log_path") or _rel
        _rel = str(_p)
    except Exception as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_audit_paths', level='debug')
    if not os.path.isabs(_rel):
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _rel = os.path.join(_root, _rel)
    return [_rel, _rel + ".1"]


def _read_tail_lines(path: str, max_bytes: int) -> tuple:
    """★只读文件尾部 `max_bytes`，返回 `(lines, truncated)`。

    **只读**：用 `"rb"` + `seek`，不写、不 touch。
    尾部截断时**丢掉第一行**（可能是半行 JSON）。
    """
    if not os.path.isfile(path):
        return [], False
    try:
        _size = os.path.getsize(path)
        with io.open(path, "rb") as _f:
            if _size > max_bytes:
                _f.seek(_size - max_bytes)
                _raw = _f.read()
                _trunc = True
            else:
                _f.seek(0)
                _raw = _f.read()
                _trunc = False
    except OSError as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_read_tail_lines', level='warning')
        return [], True
    _txt = _raw.decode("utf-8", errors="replace")
    _lines = _txt.splitlines()
    if _trunc and _lines:
        # 截断点可能落在 JSON 中间 ⇒ 丢掉首个残缺行
        _lines = _lines[1:]
    return _lines, _trunc


def _m49471_state_audit_on() -> bool:
    """★493.471 L19：审计坏行归档开关（默认关；关时 reader 严格只读不变）。"""
    try:
        import config as _c
        return bool(getattr(_c, "M49471_STATE_AUDIT_FIX", False))
    except Exception as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_m49471_state_audit_on', level='debug')
        return False


def _m49471_bad_digest(raw_line: str) -> str:
    import hashlib as _hl
    return _hl.sha1(raw_line.encode("utf-8", errors="replace")).hexdigest()


def _m49471_archive_bad_lines(path: str, bad_lines: list[str]) -> tuple:
    """★493.471 L19：坏行原样归档到 `<path>.bad.<时间戳>`（一次；重复读取不重归档）。

    Returns: (archived_count, skipped_count, archive_path_or_empty)
    """
    if not bad_lines:
        return 0, 0, ""
    _manifest = path + ".bad_index.json"
    _seen: dict = {}
    try:
        if os.path.isfile(_manifest):
            with io.open(_manifest, encoding="utf-8") as _mf:
                _md = json.load(_mf)
            if isinstance(_md, dict) and isinstance(_md.get("digests"), dict):
                _seen = dict(_md["digests"])
    except Exception as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_m49471_archive_bad_lines.read_index',
                level='debug')
        _seen = {}
    _new: list[str] = []
    _new_digests: list[str] = []
    _skipped = 0
    for _raw in bad_lines:
        _dg = _m49471_bad_digest(_raw)
        if _dg in _seen:
            _skipped += 1
            continue
        _seen[_dg] = True
        _new.append(_raw)
        _new_digests.append(_dg)
    if not _new:
        return 0, _skipped, ""
    _ts = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    _arch = f"{path}.bad.{_ts}"
    _suffix = 1
    while os.path.exists(_arch):
        _arch = f"{path}.bad.{_ts}_{_suffix}"
        _suffix += 1
    try:
        with io.open(_arch, "a", encoding="utf-8", newline="\n") as _af:
            for _raw in _new:
                _af.write(_raw + "\n")
    except OSError as _e:  # noqa: BLE001
        _silent(_e, where=f'controller_audit_reader::_m49471_archive_bad_lines.write:{_arch}',
                level='warning')
        return 0, _skipped, ""
    try:
        _payload = {
            "schema": "controller_audit_bad_index/1",
            "source": os.path.basename(path),
            "digests": {str(k): True for k in _seen.keys()},
            "last_archive": os.path.basename(_arch),
            "updated_ts": time.time(),
        }
        _tmp = _manifest + f".tmp.{os.getpid()}"
        with io.open(_tmp, "w", encoding="utf-8") as _mf:
            json.dump(_payload, _mf, ensure_ascii=False)
            _mf.flush()
        os.replace(_tmp, _manifest)
    except Exception as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_m49471_archive_bad_lines.write_index',
                level='debug')
    return len(_new), _skipped, _arch


def _ssrf_stats() -> dict | None:
    """读 `ssrf_block_stats()`；取不到 ⇒ `None`（**不写 0**）。"""
    try:
        from nucleus.ssrf_guard import ssrf_block_stats
        _v = ssrf_block_stats()
        return _v if isinstance(_v, dict) else None
    except Exception as _e:  # noqa: BLE001
        _silent(_e, where='controller_audit_reader::_ssrf_stats', level='debug')
        return None


def snapshot(window_s: int = 3600, max_bytes: int = DEFAULT_MAX_BYTES) -> dict:
    """★493.98 刀1：读审计日志并聚合（**只读**）。

    返回结构（键一个不少，取不到的用 `None` 而非 0）：

    ```
    {
      "window_s": 3600,
      "window_start_ts": 1795...,
      "total": 73,                 # 窗口内条数
      "total_all": 73,             # 文件内总条数（不受窗口限制）
      "parse_errors": 0,
      "truncated": False,
      "last_ts": 1795...,
      "first_ts": 1795...,
      "by_result": {...}, "by_reason": {...}, "by_detail": {...},
      "by_operation": {...},
      "fake_success": {"count": 8, "samples": [...]},
      "ssrf_block_stats": {...} | None
    }
    ```
    """
    _now = time.time()
    _wstart = _now - max(1, int(window_s))
    _all = []
    _parse_errors = 0
    _truncated = False
    # ★493.464 A188-2：坏行先聚合，每个快照最多 1 行汇总 DEBUG（不再逐行刷屏）
    _bad_files: dict[str, int] = {}
    _bad_samples: list[str] = []
    _m49471_on = _m49471_state_audit_on()
    _m49471_bad_raw: dict[str, list[str]] = {}

    # ① 先 `.log` 再 `.1`（`.1` 更旧）
    for _p in _audit_paths():
        _lines, _tr = _read_tail_lines(_p, max_bytes)
        _truncated = _truncated or _tr
        _bf = os.path.basename(str(_p))
        for _ln_no, _l in enumerate(_lines, 1):
            _raw_line = _l
            _l = _l.strip()
            if not _l:
                continue
            try:
                _row = json.loads(_l)
            except (json.JSONDecodeError, ValueError) as _e_pj:
                _parse_errors += 1        # 不静默丢行（计数）；合法行不受影响
                _bad_files[_bf] = _bad_files.get(_bf, 0) + 1
                if _m49471_on:
                    _m49471_bad_raw.setdefault(str(_p), []).append(_raw_line)
                if len(_bad_samples) < 3:
                    _bad_samples.append(
                        f"{_bf}:{_ln_no}:{type(_e_pj).__name__}")
                continue
            if isinstance(_row, dict):
                _all.append(_row)

    _m49471_archived = 0
    _m49471_skipped = 0
    _m49471_arch_files: list[str] = []
    if _m49471_on and _m49471_bad_raw:
        for _bp, _blines in _m49471_bad_raw.items():
            _na, _ns, _af = _m49471_archive_bad_lines(_bp, _blines)
            _m49471_archived += _na
            _m49471_skipped += _ns
            if _af:
                _m49471_arch_files.append(_af)

    if _parse_errors:
        _LOGGER.debug(
            "[controller_audit_reader] 解析失败汇总 count=%d files=%s samples=%s",
            _parse_errors,
            ",".join(f"{_k}:{_v}" for _k, _v in sorted(_bad_files.items())),
            " | ".join(_bad_samples))

    # ② 按 timestamp 排序（两文件合并后乱序）
    _all.sort(key=lambda r: float(r.get("timestamp") or 0.0))

    _win = [r for r in _all
            if float(r.get("timestamp") or 0.0) >= _wstart]

    _by_result = {}
    _by_reason = {}
    _by_detail = {}
    _by_op = {}
    for _r in _win:
        _res = str(_r.get("result") or "<无>")
        _by_result[_res] = _by_result.get(_res, 0) + 1
        _rsn = str(_r.get("reason") or "<无>")[:60]
        _by_reason[_rsn] = _by_reason.get(_rsn, 0) + 1
        _dtl = str(_r.get("detail") or "<无>")[:80]
        _by_detail[_dtl] = _by_detail.get(_dtl, 0) + 1
        _op = str(_r.get("operation") or "<无>")
        _by_op[_op] = _by_op.get(_op, 0) + 1

    # ③ fake_success：同 target + 同 operation(open_url) + prev reason=open_failed，
    #    10ms 内 success（★493.99 刀7：三条约束缺一不可）
    _fake = []
    #: key = (target, operation)，避免把 fetch_url 的失败配到 open_url 的成功上
    _last_fail = {}
    for _r in _win:
        _t = str(_r.get("target") or "")
        _res = str(_r.get("result") or "")
        _op = str(_r.get("operation") or "")
        _rsn = str(_r.get("reason") or "")
        _ts = float(_r.get("timestamp") or 0.0)
        if not _t:
            continue

        # ★493.99 刀7：**只有 open_url 的 open_failed** 才进配对表。
        #   `outbound_guard` / `permission_denied` 属「正常拦截」——
        #   后续 success 是**另一次调用**成功，不是同一次写两次终态。
        if (_res in _FAIL_RESULTS
                and _op == _FAKE_SUCCESS_OPERATION
                and _rsn == _FAKE_SUCCESS_REASON):
            _last_fail[(_t, _op)] = (_ts, _res, _rsn)
        elif _res == "success" and _op == _FAKE_SUCCESS_OPERATION:
            _prev = _last_fail.get((_t, _op))
            if _prev is not None:
                _delta_ms = (_ts - _prev[0]) * 1000.0
                if 0 <= _delta_ms <= FAKE_SUCCESS_WINDOW_MS:
                    _fake.append({
                        "target": _t[:200],
                        "delta_ms": round(_delta_ms, 2),
                        "prev_result": _prev[1],
                        "prev_reason": _prev[2],
                        "operation": _op,
                        "ts": _ts,
                        "ts_iso": str(_r.get("ts_iso") or ""),
                    })

    _out = {
        "window_s": int(window_s),
        "window_start_ts": _wstart,
        "total": len(_win),
        "total_all": len(_all),
        "parse_errors": _parse_errors,
        "truncated": _truncated,
        "phase1_read_max_bytes": int(max_bytes),
        "first_ts": (float(_all[0].get("timestamp") or 0.0) if _all else None),
        "last_ts": (float(_all[-1].get("timestamp") or 0.0) if _all else None),
        "first_ts_iso": (str(_all[0].get("ts_iso") or "") if _all else ""),
        "last_ts_iso": (str(_all[-1].get("ts_iso") or "") if _all else ""),
        "by_result": _by_result,
        "by_reason": _by_reason,
        "by_detail": _by_detail,
        "by_operation": _by_op,
        "fake_success": {
            "window_ms": FAKE_SUCCESS_WINDOW_MS,
            "count": len(_fake),
            "samples": _fake[:10],          # 只留 10 条样本（health 体积）
        },
        "ssrf_block_stats": _ssrf_stats(),
    }
    if _m49471_on:
        _out["bad_archived"] = _m49471_archived
        _out["bad_archive_skipped"] = _m49471_skipped
        _out["bad_archive_files"] = _m49471_arch_files
        _out["state_audit_fix"] = True
    return _out


def health_summary(window_s: int = 3600) -> dict:
    """★493.98 刀2 用的**瘦身版**（<2KB）：只放计数 + top reason。

    health 里**不放**整行、不放 samples（任务书红线：
    「不把 fake_success 明细整行塞进 health（只放计数）」）。
    """
    _s = snapshot(window_s=window_s)
    _top_reason = sorted((_s.get("by_reason") or {}).items(),
                         key=lambda kv: -kv[1])[:5]
    _top_detail = sorted((_s.get("by_detail") or {}).items(),
                         key=lambda kv: -kv[1])[:5]
    return {
        "window_s": _s.get("window_s"),
        "total": _s.get("total"),
        "parse_errors": _s.get("parse_errors"),
        "truncated": _s.get("truncated"),
        "last_ts_iso": _s.get("last_ts_iso"),
        "by_result": _s.get("by_result"),
        "top_reason": dict(_top_reason),
        "top_detail": dict(_top_detail),
        "fake_success_count": (_s.get("fake_success") or {}).get("count"),
        "ssrf_block_stats": _s.get("ssrf_block_stats"),
    }


# ══════════════════════════════════════════════════════════════════════
# ★493.98 刀3（D-02）：**4 条审计告警阈值**
# ══════════════════════════════════════════════════════════════════════
#
# 落点：**本模块**（reader 内），由 `health_snapshot` 消费——不另建告警聚合器，
# 因为「读审计 → 判阈值 → 出告警」是同一个数据流，拆开会重复读盘。
#
# 口径（星轨批准 / 小林拍板⑥）：
#   · 窗口 **30min**（1800s）；· 最小样本 **20**（不足则不给 denied_spike，
#     避免「3 条里 2 条 denied」就报警）；
#   · 4MB×2 的轮转容量是写侧的事，reader 只读尾部 2MB。

#: 告警默认窗口（30 分钟）
ALERT_WINDOW_S = 1800
#: 最小样本（少于此不判 denied_spike）
ALERT_MIN_SAMPLE = 20
#: denied 占比阈值
ALERT_DENIED_RATIO = 0.5

#: DNS 类拒绝的 detail 特征（刀9 会把 reason 细分，这里做**前向兼容**）
_DNS_HINTS = ("无法解析", "dns", "私网", "非公网", "private_ip", "dns_unresolved")


def check_alerts(window_s: int = ALERT_WINDOW_S,
                 min_sample: int = ALERT_MIN_SAMPLE) -> list:
    """★493.98 刀3：返回告警列表（每条 `{code, level, message, evidence}`）。

    | 告警 | 条件 | 级别 |
    |---|---|---|
    | `audit_denied_spike` | `denied/total > 0.5` 且 `total >= 20` | WARNING |
    | `audit_dns_guard` | `outbound_guard` 且 detail 含 DNS/私网特征 > 0 | WARNING |
    | `audit_fake_success` | `fake_success > 0` | **ERROR** |
    | `audit_write_failures` | 写侧失败计数 > 0 | ERROR |

    **只读**：本函数不写任何文件，只把结论返回给调用方（health / CLI）。
    """
    _s = snapshot(window_s=window_s)
    _out = []
    _total = int(_s.get("total") or 0)
    _by_res = _s.get("by_result") or {}
    _denied = int(_by_res.get("denied") or 0)

    # ① denied 占比突增（有最小样本门槛）
    if _total >= int(min_sample) and _total > 0:
        _ratio = _denied / float(_total)
        if _ratio > ALERT_DENIED_RATIO:
            _out.append({
                "code": "audit_denied_spike",
                "level": "WARNING",
                "message": (f"审计 denied 占比 {_ratio:.0%} > "
                            f"{ALERT_DENIED_RATIO:.0%}（{_denied}/{_total}）"),
                "evidence": {"denied": _denied, "total": _total,
                             "ratio": round(_ratio, 3),
                             "min_sample": int(min_sample)},
            })

    # ② DNS/私网类守卫拒绝
    _dns_hits = 0
    _dns_samples = []
    for _k, _n in (_s.get("by_detail") or {}).items():
        _kl = str(_k).lower()
        if any(_h in _kl for _h in _DNS_HINTS):
            _dns_hits += int(_n)
            if len(_dns_samples) < 5:
                _dns_samples.append(str(_k)[:80])
    if _dns_hits > 0:
        _out.append({
            "code": "audit_dns_guard",
            "level": "WARNING",
            "message": f"DNS/私网类守卫拒绝 {_dns_hits} 次",
            "evidence": {"count": _dns_hits, "samples": _dns_samples},
        })

    # ③ 假成功（**ERROR**：这是「浏览器没打开却报 success」的机械证据）
    _fake_n = int((_s.get("fake_success") or {}).get("count") or 0)
    if _fake_n > 0:
        _out.append({
            "code": "audit_fake_success",
            "level": "ERROR",
            "message": (f"检测到 {_fake_n} 次假成功"
                        f"（同 target 在失败后 {FAKE_SUCCESS_WINDOW_MS:.0f}ms 内报 success）"),
            "evidence": {"count": _fake_n,
                         "window_ms": FAKE_SUCCESS_WINDOW_MS,
                         "samples": ((
                             _s.get("fake_success") or {}).get("samples") or [])[:3]},
        })

    # ④ 写侧失败（B0 刀1 的 `_m49394_audit_write_failures`）
    _wf = _write_failure_count()
    if _wf is not None and int(_wf) > 0:
        _out.append({
            "code": "audit_write_failures",
            "level": "ERROR",
            "message": f"审计写侧失败 {int(_wf)} 次（条目只在内存，重启即丢）",
            "evidence": {"write_failures": int(_wf)},
        })

    return _out


def _write_failure_count():
    """★493.98 刀3：读写侧失败计数（取不到 ⇒ `None`，**不写 0**）。

    写侧计数在 `PulseController._m49394_audit_write_failures`（实例属性），
    reader 这里是独立进程/调用栈，**拿不到实例** ⇒ 退而读进程级兜底
    （`nucleus.observability` 不持有实例）。
    因此：**本函数默认返回 None**，由持有 controller 的调用方（health）
    自行传入真实值。这样避免「编一个 0 说是零失败」。
    """
    return None
