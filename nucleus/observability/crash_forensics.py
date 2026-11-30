# -*- coding: utf-8 -*-
"""★493.111 刀3：**崩溃取证补全**（烛微 4 条按本项目实际裁剪）。

| 件 | 做什么 | 落点 |
|---|---|---|
| 3a `preserve_prev_log_tail` | 启动前把上一份 `pulse.log` 尾 200 行存到 `pulse_prev_tail.log` | `main.py` 入口（日志初始化前） |
| 3b `rss_watermark` | RSS 两级水位（7000 警戒 / 7500 高水位），同档 300s 节流，**只 WARNING** | `_liveness_watchdog` 循环内 |
| 3c `last_exit_reason` | 用系统事件日志（1074 / 6008 / 6006→6005）标注上次退出原因 | `framework.start()` 之后 |
| 3d `write_exit_reason` | append `logs/exit_reason.jsonl`（uncaught / normal_exit） | `_crash_hook` 末尾 + `os._exit(0)` 前 |

## 两条「不能照抄」的说明

1. **不引入 `atexit`**：本框架退出走 `os._exit`（`main.py:6139-6141` 明文注明会跳过所有
   atexit 钩子），引入了也永远不执行 —— 只会给人「已覆盖」的假象。
2. **`win32evtlog` / `pywintypes` 本机不可用**（`find_spec` 均为 None）⇒ 3c 只能走
   Windows 自带 `wevtutil.exe` 子进程。

## 红线

- 3b **绝不 kill / restart / 强制 `gc.collect()`**，只 WARNING；
- 3c 取不到就写「未知」，**不把"不知道"编成"正常"**；
- 所有函数 **try/except 全包**，任何失败都不得阻断启动或退出。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import time
from typing import Any

from nucleus._silent_except import silent_exc

#: RSS 两级水位（MB）—— 另起一套 RSS 观测，**不复用** `release_policy.thresholds()` 的 heap 阈值
RSS_HIGH_MB = 7500.0
RSS_WARN_MB = 7000.0
#: 同档位节流（秒）
RSS_RENOTIFY_S = 300.0
#: 3a 默认保留行数
PREV_TAIL_LINES = 200
#: 3c 只看最近 7 天
EXIT_EVENT_WINDOW_S = 7 * 86400


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def _logs_dir(logs_dir: str | None = None) -> str:
    return str(logs_dir) if logs_dir else os.path.join(_repo_root(), "logs")


# ============ 3a：崩溃前日志尾巴 ============

def _tail_lines(path: str, n: int) -> list[str]:
    """读文件尾 `n` 行（倒读 1MB；首行可能被截断 ⇒ 丢掉）。"""
    with open(path, "rb") as _f:
        _f.seek(0, 2)
        _size = _f.tell()
        _back = min(_size, 1 << 20)
        _f.seek(_size - _back)
        _chunk = _f.read().decode("utf-8", errors="replace")
    _ls = _chunk.splitlines(keepends=True)
    if _back < _size and _ls:
        _ls = _ls[1:]
    return _ls[-int(n):]


def preserve_prev_log_tail(logs_dir: str | None = None,
                           keep_lines: int = PREV_TAIL_LINES) -> dict[str, Any]:
    """把**上一份** `pulse.log` 尾 `keep_lines` 行覆盖写到 `pulse_prev_tail.log`。

    · `pulse.log` 存在且 >0 ⇒ 用它；否则退 `pulse.log.1`；
    · **只读源文件**：不删、不改、不轮转；
    · 失败返回 `{"ok": False, "why": ...}`，**不抛异常**（不许中断启动）。
    """
    _dir = _logs_dir(logs_dir)
    _out: dict[str, Any] = {
        "ok": False, "src": "", "dst": os.path.join(_dir, "pulse_prev_tail.log"),
        "lines": 0, "why": "",
    }
    _src = os.path.join(_dir, "pulse.log")
    if not (os.path.isfile(_src) and os.path.getsize(_src) > 0):
        _alt = _src + ".1"
        if os.path.isfile(_alt) and os.path.getsize(_alt) > 0:
            _src = _alt
        else:
            _out["why"] = "no_source"
            return _out
    try:
        _lines = _tail_lines(_src, int(keep_lines))
        os.makedirs(_dir, exist_ok=True)
        # ★`newline=""`：源文件可能是 CRLF（Windows 日志），默认的换行转换会把
        #   已有的 `\r\n` 再转一次 ⇒ 目标文件变成 `\r\r\n`（行数翻倍、出现空行）。
        with open(_out["dst"], "w", encoding="utf-8", newline="") as _f:
            _f.write("".join(_lines))
        _out.update({"ok": True, "src": _src, "lines": len(_lines)})
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::preserve_prev_log_tail", level="debug")
        _out["why"] = "%s: %s" % (type(_e).__name__, str(_e)[:120])
    return _out


# ============ 3b：RSS 两级水位（纯判定，不处置） ============

def rss_level(rss_mb: Any, high: float = RSS_HIGH_MB,
              warn: float = RSS_WARN_MB) -> str:
    """返回 `'high'` / `'warn'` / `''`（纯函数）。"""
    try:
        _mb = float(rss_mb or 0.0)
    except (TypeError, ValueError) as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::rss_level", level="debug")
        return ""
    if _mb >= float(high):
        return "high"
    if _mb >= float(warn):
        return "warn"
    return ""


def rss_watermark(rss_mb: Any, last_warn_ts: float = 0.0,
                  now: float | None = None,
                  renotify_s: float = RSS_RENOTIFY_S) -> dict[str, Any]:
    """两级水位判定 + 同档 300s 节流（纯函数，调用方负责记录 `last_warn_ts`）。

    Returns: ``{"level": "high"|"warn"|"", "emit": bool, "text": str}``

    ★`emit` 为真只表示「该打这条 WARNING」，**不含任何处置动作**（不 kill/restart/gc）。
    """
    _now = float(now if now is not None else time.time())
    _lvl = rss_level(rss_mb)
    if not _lvl:
        return {"level": "", "emit": False, "text": ""}
    try:
        _mb = float(rss_mb or 0.0)
    except (TypeError, ValueError) as _e_mb:  # noqa: BLE001
        silent_exc(_e_mb, where="crash_forensics::rss_watermark:float", level="debug")
        _mb = 0.0
    _emit = (_now - float(last_warn_ts or 0.0)) >= float(renotify_s)
    _tag = "高水位" if _lvl == "high" else "警戒"
    _thr = RSS_HIGH_MB if _lvl == "high" else RSS_WARN_MB
    return {
        "level": _lvl,
        "emit": bool(_emit),
        "text": "[内存水位] RSS=%.1fMB ≥ %.0fMB（%s）" % (_mb, _thr, _tag),
    }


def top_memory_organs(limit: int = 20) -> dict[str, Any]:
    """尽力带 top-N 对象/器官（读 `data/monitor/health_snapshot.json` 的 `memory_by_organ`）。

    覆盖率仅约 0.1%（493.32 实测）⇒ 返回体带 `coverage_note`，**不能当归因**。
    """
    _p = os.path.join(_repo_root(), "data", "monitor", "health_snapshot.json")
    _out: dict[str, Any] = {"rows": [], "coverage_note": "memory_by_organ 覆盖率低，不能当归因"}
    try:
        if not os.path.isfile(_p):
            return _out
        with open(_p, encoding="utf-8") as _f:
            _d = json.load(_f) or {}
        _m = ((_d.get("world_model") or {}).get("memory_by_organ")
              or _d.get("memory_by_organ") or {})
        if isinstance(_m, dict):
            _rows = sorted(({"organ": str(k), "mb": float(v or 0.0)}
                            for k, v in _m.items()),
                           key=lambda x: -x["mb"])[:int(limit)]
            _out["rows"] = _rows
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::top_memory_organs", level="debug")
    return _out


# ============ 3c：上次退出原因（wevtutil） ============

def _parse_ts(s: str) -> float | None:
    for _fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(str(s)[:26], _fmt).timestamp()
        except ValueError as _e_ts:  # noqa: BLE001
            silent_exc(_e_ts, where="crash_forensics::_parse_ts", level="debug")
            continue
    return None


def parse_event_log(text: str) -> list[tuple[int, float | None]]:
    """解析 `wevtutil /f:text` 输出 ⇒ `[(event_id, ts), ...]`（按输出顺序，最近在前）。"""
    _rows: list[tuple[int, float | None]] = []
    _cur_id: int | None = None
    _cur_ts: float | None = None
    for _ln in str(text or "").splitlines():
        _s = _ln.strip()
        if _s.startswith("Event["):
            if _cur_id is not None:
                _rows.append((_cur_id, _cur_ts))
            _cur_id, _cur_ts = None, None
        elif _s.startswith("Event ID:"):
            try:
                _cur_id = int(_s.split(":", 1)[1].strip())
            except (ValueError, IndexError) as _e:  # noqa: BLE001
                silent_exc(_e, where="crash_forensics::parse_event_log:id", level="debug")
                _cur_id = None
        elif _s.startswith("Date:"):
            _cur_ts = _parse_ts(_s.split(":", 1)[1].strip())
    if _cur_id is not None:
        _rows.append((_cur_id, _cur_ts))
    return _rows


def _query_wevtutil(timeout: float = 10.0) -> tuple[str | None, str]:
    if os.name != "nt":
        return None, "not_windows"
    _cmd = [
        "wevtutil", "qe", "System",
        "/q:*[System[(EventID=1074 or EventID=6008 or EventID=6006)]]",
        "/f:text", "/c:5", "/rd:true",
    ]
    try:
        _cp = subprocess.run(_cmd, capture_output=True, text=True,
                             timeout=float(timeout), encoding="utf-8",
                             errors="replace")
        if _cp.returncode != 0:
            return None, "rc=%s" % _cp.returncode
        return _cp.stdout or "", ""
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::_query_wevtutil", level="debug")
        return None, "%s: %s" % (type(_e).__name__, str(_e)[:80])


def last_exit_reason(output: str | None = None, now: float | None = None,
                     window_s: float = EXIT_EVENT_WINDOW_S
                     ) -> tuple[str, str, str]:
    """判定上次退出原因，返回 ``(label, source, detail)``。

    · 最近一条 1074 ⇒ 外部重启；
    · 最近一条 6008 ⇒ 意外断电/非正常关机；
    · 最近一条 6006 且其后（更早）有 6005 ⇒ 正常关机；
    · 取不到/超时/非 Windows/超出 7 天 ⇒ ``("上次退出：未知", ..., ...)``（**不许猜**）。
    """
    _now = float(now if now is not None else time.time())
    if output is None:
        output, _why = _query_wevtutil()
        if output is None:
            return "上次退出：未知", "unavailable", _why
    _rows = [(_i, _t) for (_i, _t) in parse_event_log(output)
             if _t is None or (_now - _t) <= float(window_s)]
    if not _rows:
        return "上次退出：未知", "wevtutil", "no_recent_event"
    _first = _rows[0][0]
    if _first == 1074:
        return "上次退出：外部重启（Event 1074）", "wevtutil", "1074"
    if _first == 6008:
        return "上次退出：意外断电/非正常关机（Event 6008）", "wevtutil", "6008"
    if _first == 6006:
        if any(_i == 6005 for _i, _t in _rows):
            return "上次退出：正常关机（Event 6006→6005）", "wevtutil", "6006+6005"
        return "上次退出：正常关机（Event 6006）", "wevtutil", "6006"
    return "上次退出：未知", "wevtutil", "event_%s" % _first


# ============ 3d：exit_reason.jsonl ============

def _read_proc_gen() -> str:
    """从 `health_snapshot.json` 尽力读 `proc_gen`（读不到就空串，不编造）。"""
    _p = os.path.join(_repo_root(), "data", "monitor", "health_snapshot.json")
    try:
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8") as _f:
                return str((json.load(_f) or {}).get("proc_gen") or "")
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::_read_proc_gen", level="debug")
    return ""


def write_exit_reason(reason: str, logs_dir: str | None = None,
                      **fields: Any) -> bool:
    """append 一行到 `logs/exit_reason.jsonl`；**失败绝不影响退出**（返回 bool）。"""
    _dir = _logs_dir(logs_dir)
    _row: dict[str, Any] = {
        "ts": time.time(),
        "reason": str(reason),
        "pid": os.getpid(),
        "proc_gen": str(os.environ.get("M493_PROC_GEN", "") or _read_proc_gen()),
    }
    for _k, _v in (fields or {}).items():
        if _v is not None:
            _row[_k] = _v
    try:
        os.makedirs(_dir, exist_ok=True)
        with open(os.path.join(_dir, "exit_reason.jsonl"), "a",
                  encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        return True
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="crash_forensics::write_exit_reason", level="debug")
        return False
