# -*- coding: utf-8 -*-
"""447 刀3：清磁盘债（精确清单，默认只打印，`--apply` 才删）。

纪律
    * **只删显式清单里的绝对路径**，不做目录级递归删除、不用通配符扫目录。
    * 每个候选都要过四道复核：是文件不是目录 / 不是符号链接 / mtime 早于
      `--min-age-sec`（默认 3600s，防删正在写的文件）/ 不在保护名单里。
    * 删前把清单写成 `data/reports/m447_cleanup_<ts>.json`（路径/字节/mtime/分类），
      删后逐条回读确认"确实不在了"，再报释放量。
    * 保护名单（**永不删**）：`data/models/`、Parquet 主存、`pulse_knowledge_snapshot.json`
      本体与其最新 `.bak`、`.bak_batch445/446/447/`。

用法
    python tools/m447_disk_cleanup.py              # 只打印计划
    python tools/m447_disk_cleanup.py --apply      # 真删
"""
from __future__ import annotations

import argparse
import datetime
import glob
import gzip
import hashlib
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc

#: 永远不删的路径前缀（相对仓根）
PROTECTED = (
    "data/models/",
    "data/knowledge/pulse_knowledge_snapshot.json",
    "data/knowledge/vectors.npz",
)

#: pairs 保留日（任务书：最近 3 天）
PAIRS_KEEP = ("20261102", "20261103", "20261104")

# ★493.471 A200 WP3：pulse_pairs 保留清理（总门默认关；关时旧规划逐字不变）
_M49471_PAIR_HASH_FIELDS = ("user_question", "user_name", "content")
_M49471_PAIR_TRUNC_DEFAULT = 200


def _m49471_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where=f"tools/m447_disk_cleanup.py::_m49471_cfg:{name}",
                   level="debug")
        return default


def _m49471_pairs_gate_on() -> bool:
    return bool(_m49471_cfg("M49471_PULSE_PAIRS_CLEANUP", False))


def _m49471_pairs_apply_on() -> bool:
    return bool(_m49471_pairs_gate_on()
                and _m49471_cfg("M49471_PULSE_PAIRS_APPLY", False))


def _m49471_retention_days(override=None) -> int:
    _v = (override if override is not None
          else _m49471_cfg("PULSE_PAIRS_RETENTION_DAYS", 14))
    try:
        _n = int(_v)
    except (TypeError, ValueError) as _e_ret:
        silent_exc(_e_ret, where="tools/m447_disk_cleanup.py::_m49471_retention_days",
                   level="debug")
        _n = 14
    return max(1, _n)


def _m49471_salt(salt=None) -> str:
    return str(salt if salt is not None
               else _m49471_cfg("M49471_PULSE_PAIRS_HASH_SALT", "m49471_pairs_salt_v1"))


def m49471_hash_text(text, salt=None) -> str:
    """★493.471 WP3：不可逆 hash（稳定盐可配置）。"""
    _s = _m49471_salt(salt)
    _h = hashlib.sha256((_s + "\x00" + str(text)).encode("utf-8")).hexdigest()[:32]
    return "m49471_sha256:" + _h


def _m49471_sanitize_value(key: str, value, salt: str, stats: dict):
    if isinstance(value, dict):
        return {k: _m49471_sanitize_value(str(k), v, salt, stats)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_m49471_sanitize_value(key, v, salt, stats) for v in value]
    if isinstance(value, str):
        if key in _M49471_PAIR_HASH_FIELDS and value != "":
            stats["hashed"] += 1
            stats["fields"].add(key)
            return m49471_hash_text(value, salt)
        try:
            _lim = int(_m49471_cfg("M49471_PULSE_PAIRS_TRUNC_CHARS",
                                   _M49471_PAIR_TRUNC_DEFAULT) or
                       _M49471_PAIR_TRUNC_DEFAULT)
        except (TypeError, ValueError) as _e_lim:
            silent_exc(_e_lim, where="tools/m447_disk_cleanup.py::_m49471_sanitize_value.lim",
                       level="debug")
            _lim = _M49471_PAIR_TRUNC_DEFAULT
        _lim = max(16, _lim)
        if len(value) > _lim:
            stats["truncated"] += 1
            stats["fields"].add(key)
            return value[:_lim] + f"…[truncated:{len(value)}]"
    return value


def m49471_sanitize_pair_row(row: dict, salt=None) -> tuple:
    """★493.471 WP3：个人文本字段不可逆 hash / emit-receive 长文本截断。

    correlation_id 与结构/模型/时间等审计字段原样保留（join 可追溯）。
    Returns: (sanitized_row, stats)
    """
    _salt = _m49471_salt(salt)
    _st = {"hashed": 0, "truncated": 0, "fields": set()}
    _out = _m49471_sanitize_value("", row, _salt, _st)
    _st["fields"] = sorted(_st["fields"])
    return _out, _st


def m49471_pairs_plan(*, now: float | None = None, root: str | None = None,
                      retention_days: int | None = None) -> list:
    """★493.471 WP3：按保留窗口筛出 `pulse_pairs_*.jsonl` 窗口外文件（纯读）。"""
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _lt = time.localtime(_now)
    _today = datetime.date(_lt.tm_year, _lt.tm_mon, _lt.tm_mday)
    _keep_n = _m49471_retention_days(retention_days)
    _out: list = []
    for _p in sorted(glob.glob(os.path.join(
            _root, "data", "monitor", "pulse_pairs_*.jsonl"))):
        _day = os.path.basename(_p)[len("pulse_pairs_"):-len(".jsonl")]
        try:
            _dt = time.strptime(_day, "%Y%m%d")
            _d = datetime.date(_dt.tm_year, _dt.tm_mon, _dt.tm_mday)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_pairs_plan.day",
                       level="debug")
            continue                  # 文件名不可解析 ⇒ 不碰
        _age_days = (_today - _d).days
        if 0 <= _age_days < _keep_n:
            continue
        _out.append({
            "path": _p, "rel": _rel(_p, _root), "bytes": _size(_p),
            "mtime": os.path.getmtime(_p) if os.path.exists(_p) else 0.0,
            "category": "pulse_pairs_archive",
            "action": "gzip_sanitize_archive",
            "day": _day, "age_days": _age_days,
            "retention_days": _keep_n, "in_window": False,
        })
    return _out


def m49471_archive_and_sanitize_file(path: str, *, root: str | None = None,
                                     apply: bool = False, now: float | None = None,
                                     salt=None) -> dict:
    """★493.471 WP3：脱敏 → gzip 归档（唯一 `.gz`）→ 校验行数/可解压 → 删明文。

    apply=False 只做 dry-run 统计（不写不删）；任一步失败 ⇒ 保留原明文并标 failed。
    """
    _now = float(now if now is not None else time.time())
    _res = {
        "src": path, "src_rel": _rel(path, root), "apply": bool(apply),
        "status": "", "lines": 0, "lines_archived": 0,
        "archive": "", "archive_rel": "",
        "bytes_before": _size(path), "bytes_after": 0,
        "sanitize": {"hashed": 0, "truncated": 0, "unparsed": 0, "fields": []},
        "error": "",
    }
    # ★493.471 补正 P1-8：总门未开时归档执行入口自身必须拒绝（不写不删）
    if not _m49471_pairs_gate_on():
        _res["status"] = "disabled"
        _res["error"] = "gate_off"
        return _res
    if not os.path.isfile(path) or os.path.islink(path):
        _res["status"] = "skipped"
        _res["error"] = "not_regular_file"
        return _res
    if not apply:
        try:
            with open(path, "rb") as _f:
                _res["lines"] = sum(1 for _ in _f)
        except OSError as _e:  # noqa: BLE001
            silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive.dry",
                       level="debug")
            _res["error"] = f"{type(_e).__name__}: {_e}"
        _res["status"] = "dry_run"
        return _res

    _gz = path + ".gz"
    if os.path.exists(_gz):
        _ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(_now))
        _gz = f"{path}.{_ts}.gz"
        _i = 1
        while os.path.exists(_gz):
            _gz = f"{path}.{_ts}_{_i}.gz"
            _i += 1
    _salt = _m49471_salt(salt)
    _hashed = 0
    _truncated = 0
    _unparsed = 0
    _fields: set = set()
    _total = 0
    _tmp = _gz + f".tmp.{os.getpid()}"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as _src, \
                gzip.open(_tmp, "wt", encoding="utf-8", newline="\n") as _gz_f:
            for _ln in _src:
                _total += 1
                _s = _ln.rstrip("\r\n")
                if not _s.strip():
                    _gz_f.write("\n")
                    continue
                try:
                    _row = json.loads(_s)
                except Exception:  # noqa: BLE001
                    _unparsed += 1
                    _gz_f.write(json.dumps({
                        "_m49471_unparsed_line_sha256": m49471_hash_text(_s, _salt),
                        "len": len(_s),
                    }, ensure_ascii=False) + "\n")
                    continue
                if isinstance(_row, dict):
                    _clean, _st = m49471_sanitize_pair_row(_row, salt=_salt)
                    _hashed += _st["hashed"]
                    _truncated += _st["truncated"]
                    _fields.update(_st["fields"])
                    _gz_f.write(json.dumps(_clean, ensure_ascii=False) + "\n")
                else:
                    _clean_v, _st = m49471_sanitize_pair_row({"value": _row},
                                                             salt=_salt)
                    _hashed += _st["hashed"]
                    _truncated += _st["truncated"]
                    _fields.update(_st["fields"])
                    _gz_f.write(json.dumps(_clean_v.get("value"),
                                           ensure_ascii=False) + "\n")
        _check_lines = 0
        with gzip.open(_tmp, "rt", encoding="utf-8") as _chk:
            for _ in _chk:
                _check_lines += 1
        if _check_lines != _total:
            raise ValueError(f"line_count_mismatch:{_check_lines}!={_total}")
        os.replace(_tmp, _gz)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"{type(_e).__name__}: {_e}"
        _res["lines"] = _total
        _res["sanitize"] = {"hashed": _hashed, "truncated": _truncated,
                            "unparsed": _unparsed, "fields": sorted(_fields)}
        try:
            if os.path.isfile(_tmp):
                os.remove(_tmp)
        except OSError as _e2:  # noqa: BLE001
            silent_exc(_e2, where="tools/m447_disk_cleanup.py::m49471_archive.cleanup",
                       level="debug")
        return _res

    _res["lines"] = _total
    _res["lines_archived"] = _total
    _res["archive"] = _gz
    _res["archive_rel"] = _rel(_gz, root)
    _res["bytes_after"] = _size(_gz)
    _res["sanitize"] = {"hashed": _hashed, "truncated": _truncated,
                        "unparsed": _unparsed, "fields": sorted(_fields)}
    try:
        os.remove(path)
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_archive.remove_plain",
                   level="warning")
        _res["status"] = "failed"
        _res["error"] = f"delete_plaintext_failed:{type(_e).__name__}: {_e}"
        return _res
    if os.path.exists(path):
        _res["status"] = "failed"
        _res["error"] = "plaintext_still_exists"
        return _res
    _res["status"] = "archived"
    return _res


def m49471_run_pairs_cleanup(*, now: float | None = None, apply: bool = False,
                             root: str | None = None, dry_run: bool = True,
                             report_dir: str | None = None,
                             retention_days: int | None = None,
                             write_report: bool | None = None) -> dict:
    """★493.471 WP3：对窗口外 pulse_pairs 跑一遍（dry-run 默认），清单写报告目录。"""
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _do_apply = bool(apply and not dry_run)
    # ★493.471 补正 P1-8：总门关时入口强制禁用（不进入 plan/归档/删除/写清单）
    if not _m49471_pairs_gate_on():
        return {
            "gate": False, "disabled": True, "apply": False, "dry_run": True,
            "now": _now, "retention_days": _m49471_retention_days(retention_days),
            "planned": 0, "archived": 0, "failed": 0, "results": [],
            "report": "", "report_rel": "",
        }
    _items = m49471_pairs_plan(now=_now, root=_root,
                               retention_days=retention_days)
    _results = []
    for _it in _items:
        _results.append(m49471_archive_and_sanitize_file(
            _it["path"], root=_root, apply=_do_apply, now=_now))
    _failed = sum(1 for r in _results
                  if r.get("status") not in ("archived", "dry_run", "skipped"))
    _summary = {
        "gate": _m49471_pairs_gate_on(),
        "apply": _do_apply,
        "dry_run": not _do_apply,
        "now": _now,
        "retention_days": _m49471_retention_days(retention_days),
        "planned": len(_items),
        "archived": sum(1 for r in _results if r.get("status") == "archived"),
        "failed": _failed,
        "results": _results,
        "report": "",
        "report_rel": "",
    }
    _want_report = _do_apply if write_report is None else bool(write_report)
    if not _want_report:
        return _summary
    _rep_dir = report_dir or os.path.join(_root, "data", "reports")
    _rep = os.path.join(
        _rep_dir,
        "m49471_pairs_cleanup_%s.json" % time.strftime(
            "%Y%m%d_%H%M%S", time.localtime(_now)))
    try:
        os.makedirs(_rep_dir, exist_ok=True)
        _base = _rep[:-5]
        _i = 1
        while os.path.exists(_rep):
            _rep = f"{_base}_{_i}.json"
            _i += 1
        _summary["report"] = _rep
        _summary["report_rel"] = _rel(_rep, _root)
        _tmp = _rep + f".tmp.{os.getpid()}"
        with open(_tmp, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_summary, _f, ensure_ascii=False, indent=1)
        os.replace(_tmp, _rep)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="tools/m447_disk_cleanup.py::m49471_run_pairs.report",
                   level="warning")
        _summary["report_error"] = f"{type(_e).__name__}: {_e}"
    return _summary


def m49471_daily_entry(*, now: float | None = None, root: str | None = None,
                       report_dir: str | None = None) -> dict:
    """★493.471 WP3：日常调度入口（受总门 `M49471_PULSE_PAIRS_CLEANUP` 控制，默认不启）。"""
    if not _m49471_pairs_gate_on():
        return {"enabled": False, "status": "disabled"}
    _apply = bool(_m49471_cfg("M49471_PULSE_PAIRS_APPLY", False))
    _r = m49471_run_pairs_cleanup(
        now=now, apply=_apply, root=root, dry_run=not _apply,
        report_dir=report_dir, write_report=True)
    _r["enabled"] = True
    _r["status"] = ("failed" if _r.get("failed")
                    else ("applied" if _apply else "dry_run"))
    return _r


def _rel(p: str, root: str | None = None) -> str:
    return os.path.relpath(p, root or _ROOT).replace("\\", "/")


def _size(p: str) -> int:
    try:
        return os.path.getsize(p)
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_size", level="debug")
        return 0


def _guarded(p: str, *, min_age_sec: float, now: float,
             root: str | None = None) -> tuple[bool, str]:
    """四道复核。返回 ``(ok, why)``。`root` 仅供隔离单测注入。"""
    if not os.path.isfile(p):
        return False, "不是普通文件"
    if os.path.islink(p):
        return False, "符号链接"
    _r = _rel(p, root)
    if any(_r.startswith(_x) for _x in PROTECTED):
        return False, "保护名单"
    if os.path.basename(p) == "pulse_knowledge_snapshot.json":
        return False, "知识快照本体"
    try:
        _age = now - os.path.getmtime(p)
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::_guarded mtime", level="debug")
        return False, "读不到 mtime"
    if _age < min_age_sec:
        return False, f"太新（{_age:.0f}s < {min_age_sec:.0f}s）"
    return True, "ok"


def plan(*, now: float | None = None, orphan_min_mb: float = 100.0,
         root: str | None = None) -> list:
    """生成删除计划（纯读）。每项：path/rel/bytes/mtime/category。

    `root` 仅供隔离单测注入（默认仓根）；生产调用方不传。
    """
    _root = root or _ROOT
    _now = float(now if now is not None else time.time())
    _out: list = []

    def _add(p: str, category: str) -> None:
        _out.append({"path": p, "rel": _rel(p, _root), "bytes": _size(p),
                     "mtime": os.path.getmtime(p) if os.path.exists(p) else 0.0,
                     "category": category})

    # ① data/reports/memory/：tracemalloc 基线，只留**最新一份**；孤儿 .tmp 全删
    _mem = os.path.join(_root, "data", "reports", "memory")
    _all_mem = ([os.path.join(_mem, n) for n in os.listdir(_mem)]
                if os.path.isdir(_mem) else [])
    _all_mem = [p for p in _all_mem if os.path.basename(p).startswith("_tm_baseline")]
    # ★「留最新一份」只在**正式快照**里选；`.snap.tmp` 是写一半留下的临时件，
    #   一律删（它再新也不是可用基线，留着只会让下一个人以为是有效读数）。
    _snaps = sorted([p for p in _all_mem if p.endswith(".snap")],
                    key=lambda x: os.path.getmtime(x), reverse=True)
    for _p in _snaps[1:]:
        _add(_p, "tracemalloc_baseline")
    for _p in _all_mem:
        if _p.endswith(".snap.tmp"):
            _add(_p, "tracemalloc_baseline")

    # ② data/knowledge/：mkstemp 随机名孤儿快照（`snapshot_<8位随机>.json`）
    _kd = os.path.join(_root, "data", "knowledge")
    if os.path.isdir(_kd):
        for _n in sorted(os.listdir(_kd)):
            if not (_n.startswith("snapshot_") and _n.endswith(".json")):
                continue
            _p = os.path.join(_kd, _n)
            _stem = _n[len("snapshot_"):-len(".json")]
            if len(_stem) != 8 or not _stem.isalnum():
                continue                  # 不是 mkstemp 随机名，不碰
            # 任务书点名的是「2 个、约 1.3GB」这两个大件；同类的两个小件
            # （09-28 的 10.8MB / 9.1MB）**不在点名范围内** ⇒ 不删，只在计划里报出来
            # 供人裁决（删除动作宁少不多：多删一次要恢复，少删一次只是占地方）。
            if _size(_p) < orphan_min_mb * 1048576.0:
                print(f"   · 同类孤儿但不在任务书清单（保留待裁决）: {_rel(_p, _root)}  {_human(_size(_p))}")
                continue
            _add(_p, "orphan_knowledge_snapshot")

    # ③ data/monitor/pulse_pairs_*.jsonl：只留最近 3 天
    #   ★493.471 WP3：总门开时改走保留窗口 + gzip 归档/脱敏规划（旧规划逐字保留在 else）
    if _m49471_pairs_gate_on():
        for _it in m49471_pairs_plan(now=_now, root=_root):
            _out.append(_it)
    else:
        for _p in sorted(glob.glob(os.path.join(_root, "data", "monitor",
                                                "pulse_pairs_*.jsonl"))):
            _day = os.path.basename(_p)[len("pulse_pairs_"):-len(".jsonl")]
            if _day in PAIRS_KEEP:
                continue
            _add(_p, "pulse_pairs")

    # ④ data/_archive/：重复备份（.trim.bak 是仍在盘上的那份的裁切副本）
    _trim = os.path.join(_root, "data", "_archive",
                         "pulse_pairs_20261102.jsonl.trim.bak")
    if os.path.exists(_trim):
        _add(_trim, "archive_duplicate")
    _kb = os.path.join(_root, "data", "_archive", "knowledge_backups")
    if os.path.isdir(_kb):
        _gz = sorted([os.path.join(_kb, n) for n in os.listdir(_kb)],
                     key=lambda x: os.path.getmtime(x), reverse=True)
        for _p in _gz[1:]:                # 只留最新一份冷备
            _add(_p, "archive_duplicate")
    return _out


def _human(n: float) -> str:
    for _u in ("B", "KB", "MB", "GB"):
        if n < 1024 or _u == "GB":
            return f"{n:.1f}{_u}"
        n /= 1024.0
    return f"{n:.1f}GB"


def _du_mb(p: str) -> float:
    _t = 0
    for _dp, _dns, _fns in os.walk(p):
        _dns[:] = [_d for _d in _dns if not _d.startswith(".git")]
        for _f in _fns:
            _t += _size(os.path.join(_dp, _f))
    return _t / 1048576.0


def main(argv=None) -> int:
    _ap = argparse.ArgumentParser(description="447 刀3 磁盘清理")
    _ap.add_argument("--apply", action="store_true", help="真的删（默认只打印）")
    _ap.add_argument("--dry-run", action="store_true",
                     help="显式只打印计划（默认行为；优先于 --apply）")
    _ap.add_argument("--min-age-sec", type=float, default=3600.0)
    _args = _ap.parse_args(argv)

    _now = time.time()
    _m49471_gate = _m49471_pairs_gate_on()
    _items_all = plan(now=_now)
    # ★493.471 WP3：总门开时 pulse_pairs_archive 项走归档/脱敏管线，不进旧删除流程
    _pair_items = ([i for i in _items_all
                    if i.get("category") == "pulse_pairs_archive"]
                   if _m49471_gate else [])
    _items = ([i for i in _items_all
               if i.get("category") != "pulse_pairs_archive"]
              if _m49471_gate else _items_all)
    _by_cat: dict = {}
    for _it in _items:
        _by_cat.setdefault(_it["category"], [0, 0])
        _by_cat[_it["category"]][0] += 1
        _by_cat[_it["category"]][1] += _it["bytes"]

    _tot = _human(sum(i["bytes"] for i in _items))
    print(f"== 删除计划（{len(_items)} 项 / {_tot}）==")
    for _c, (_n, _b) in sorted(_by_cat.items(), key=lambda kv: -kv[1][1]):
        print(f"  {_c:<28s} {_n:3d} 项  {_human(_b)}")
    for _it in _items:
        print("   - {}  {}".format(_rel_ok(_it), _human(_it["bytes"])))

    _ok, _skip = [], []
    for _it in _items:
        _g, _why = _guarded(_it["path"], min_age_sec=_args.min_age_sec, now=_now,
                            root=_ROOT)
        (_ok if _g else _skip).append((_it, _why))
    if _skip:
        print(f"\n== 复核拦下 {len(_skip)} 项（不删）==")
        for _it, _why in _skip:
            print(f"   ! {_it['rel']}  ← {_why}")

    _freed_plan = _human(sum(i["bytes"] for i, _ in _ok))
    print(f"\n== 可删 {len(_ok)} 项 / {_freed_plan} ==")
    if _m49471_gate and _pair_items:
        print(f"\n== pulse_pairs 归档计划（保留窗口 {_m49471_retention_days()} 天）: "
              f"{len(_pair_items)} 项 ==")
        for _it in _pair_items:
            print("   - {}  {}  day={} age_days={}".format(
                _it["rel"], _human(_it["bytes"]), _it.get("day"), _it.get("age_days")))
    _do_apply = bool(_args.apply and not _args.dry_run)
    if not _do_apply:
        print("DRY-RUN：未删任何文件（加 --apply 才删）")
        if _m49471_gate:
            _pr_dry = m49471_run_pairs_cleanup(
                now=_now, apply=False, dry_run=True, write_report=False)
            print("pulse_pairs 归档 DRY-RUN：计划 {} 项 / 已归档 {} / 失败 {}".format(
                _pr_dry.get("planned"), _pr_dry.get("archived"),
                _pr_dry.get("failed")))
        return 0

    _before_mb = _du_mb(os.path.join(_ROOT, "data"))
    _manifest = os.path.join(_ROOT, "data", "reports",
                             "m447_cleanup_{}.json".format(time.strftime("%Y%m%d_%H%M%S")))
    try:
        os.makedirs(os.path.dirname(_manifest), exist_ok=True)
        with open(_manifest, "w", encoding="utf-8", newline="\n") as _f:
            json.dump({"at": _now, "at_str": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "apply": True, "planned": _items,
                       "skipped": [{"rel": i["rel"], "why": w} for i, w in _skip],
                       "data_dir_mb_before": round(_before_mb, 1)},
                      _f, ensure_ascii=False, indent=1)
        print("清单:", _rel(_manifest))
    except OSError as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::main 写清单", level="warning")
        print("FAIL: 清单写不出来，拒绝删除（无清单不删）")
        return 1

    _freed = 0
    _deleted, _failed = [], []
    for _it, _why in _ok:
        try:
            os.remove(_it["path"])
            if os.path.exists(_it["path"]):
                _failed.append((_it["rel"], "删后仍存在"))
                continue
            _freed += int(_it["bytes"])
            _deleted.append(_it["rel"])
        except OSError as _e:
            silent_exc(_e, where="tools/m447_disk_cleanup.py::main 删除", level="warning")
            _failed.append((_it["rel"], f"{type(_e).__name__}: {_e}"))

    _after_mb = _du_mb(os.path.join(_ROOT, "data"))
    print("\n== 结果 ==")
    print(f"  删除成功 {len(_deleted)} 项 / 失败 {len(_failed)} 项")
    print(f"  释放 {_human(_freed)}（{_freed} 字节）")
    print(f"  data 目录 {round(_before_mb, 1)} → {round(_after_mb, 1)} MB")
    for _r, _w in _failed:
        print(f"  ! 失败 {_r} ← {_w}")

    try:
        with open(_manifest, "r", encoding="utf-8") as _f:
            _doc = json.load(_f)
        _doc["deleted"] = _deleted
        _doc["failed"] = [{"rel": r, "why": w} for r, w in _failed]
        _doc["freed_bytes"] = _freed
        _doc["data_dir_mb_after"] = round(_after_mb, 1)
        with open(_manifest, "w", encoding="utf-8", newline="\n") as _f:
            json.dump(_doc, _f, ensure_ascii=False, indent=1)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="tools/m447_disk_cleanup.py::main 回填清单", level="warning")
    _m49471_pairs_failed = 0
    if _m49471_gate:
        _pairs_apply = _m49471_pairs_apply_on()
        _pr = m49471_run_pairs_cleanup(
            now=_now, apply=_pairs_apply, dry_run=not _pairs_apply,
            write_report=True)
        _m49471_pairs_failed = int(_pr.get("failed") or 0)
        print("\n== pulse_pairs 归档 ==")
        print("  gate=True APPLY={} planned={} archived={} failed={} report={}".format(
            _pairs_apply, _pr.get("planned"), _pr.get("archived"),
            _m49471_pairs_failed, _pr.get("report_rel", "")))
        if _m49471_pairs_failed:
            print("FAIL: pulse_pairs 归档存在失败项（原明文未删除，详见清单）")
    return 0 if (not _failed and not _m49471_pairs_failed) else 2


def _rel_ok(it: dict) -> str:
    return it.get("rel") or it.get("path") or ""


if __name__ == "__main__":
    sys.exit(main())
