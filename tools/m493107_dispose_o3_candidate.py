#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.107 刀5（烛微 #1，P0）：O3 唯一候选处置 —— 标 `wont_fix`，**不删方法**。

## 背景

候选 `id=o3_8e68d1dee8982068`（`nucleus/diagnostics.py::get_specific_metric`，
`line=530`，`issue_type=dead_code_candidate`，`risk_level=高`，
`requires_confirmation=true`）。小林 2026-11-25 拍板：**标 `wont_fix`，不删方法**
——`getattr` 等动态拼名调用不在四类 probe（string_ref/protocol_name/test_ref/
attr_bound）覆盖内，误删风险 > 清理收益。

该候选**从未进入** `patch_history.json`（id / 方法名 / dedup_key 三查皆无），
所以处置必须同时往 history 追加一条留痕，否则又是一条「账外裁决」（G-24 同型）。

## 用法

```
python tools/m493107_dispose_o3_candidate.py            # dry-run：只打印，不写任何文件
python tools/m493107_dispose_o3_candidate.py --apply    # 真写（备份 → update_pending → 追加 history → 读回校验）
```

## `--apply` 固定顺序（任一步失败 ⇒ 保留 .bak_493107、打印差异、退出码非 0，不重试覆盖）

1. 备份 `pending_patches.json` / `patch_history.json` → `*.bak_493107`（字节级 + sha256）；
2. 走**唯一写口** `update_pending(mutator, writer="m493107_dispose")` 改 pending：
   `status=pending→wont_fix`、`wont_fix_reason/at/by`、`o3_auto_dispatch_ready=False`；
3. **原子追加**一条 history 留痕（tmp + `os.replace` + 读回校验）；
4. 读回校验：pending 该条 `status=="wont_fix"` 且 `o3_auto_dispatch_ready is False`；
   history **旧 112 条逐条 sha256 不变**、仅多 1 条、`applied_at` 非空仍 **98**、
   `problem_fixed is True` 仍 **67**；新增条**不带 `applied_at` / `reconciled`**；
5. 打印 `pending_cleared` 当前状态（下一拍 `clear_cancelled_pending` 会自动补，
   属正常，不是漏改）。

## 红线

· **禁止**改 `nucleus/diagnostics.py`（含 `get_specific_metric`）；
· **禁止**动 `config._O3_INTAKE_MAX_PER_DAY` 与 intake 计数；
· **禁止**自己拼 JSON 直写 pending（必须走 `update_pending`）；
· **禁止**顺手处置其它候选（当前只有这 1 条）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

O3_ID = "o3_8e68d1dee8982068"
WONT_FIX_REASON = ("人工复核：保守保留，getattr 动态拼名调用不在四类 probe 覆盖内"
                   "（493.107 刀5）")
WONT_FIX_BY = "小林"
SOURCE = "manual_dispose_493107"
BAK_SUFFIX = ".bak_493107"
HISTORY_REL = os.path.join("data", "patches", "patch_history.json")


def _sha_file(path: str) -> str:
    with open(path, "rb") as _f:
        return hashlib.sha256(_f.read()).hexdigest()


def _sha_obj(obj) -> str:
    """逐条留痕的稳定指纹（键排序，避免 dict 顺序造成假差异）。"""
    return hashlib.sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True,
                   default=str).encode("utf-8")).hexdigest()


def _list_of(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for _k in ("patches", "pending", "items"):
            _v = payload.get(_k)
            if isinstance(_v, list):
                return _v
    return []


def _load(path: str):
    with open(path, encoding="utf-8") as _f:
        return json.load(_f)


def _find(rows: list, pid: str):
    for _r in (rows or []):
        if isinstance(_r, dict) and str(_r.get("id") or "") == pid:
            return _r
    return None


def _atomic_write_json(path: str, obj) -> None:
    _tmp = path + ".m493107.tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(obj, _f, ensure_ascii=False, indent=1)
        _f.flush()
        os.fsync(_f.fileno())
    os.replace(_tmp, path)


def _public_row(row: dict) -> dict:
    return {k: row.get(k) for k in (
        "id", "file", "method", "line", "issue_type", "status",
        "risk_level", "requires_confirmation", "o3_auto_dispatch_ready",
        "pending_cleared", "pending_cleared_reason")}


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _history_state(payload) -> dict:
    _rows = _list_of(payload)
    return {
        "rows": len(_rows),
        "applied_at_nonempty": sum(
            1 for _r in _rows if isinstance(_r, dict) and _r.get("applied_at")),
        "problem_fixed_true": sum(
            1 for _r in _rows if isinstance(_r, dict) and _r.get("problem_fixed") is True),
        "o3_in_history": any(
            isinstance(_r, dict) and str(_r.get("id") or "") == O3_ID for _r in _rows),
    }


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.107 刀5：O3 唯一候选标 wont_fix（不删方法）")
    _ap.add_argument("--apply", action="store_true", help="真写（默认 dry-run，不写任何文件）")
    _args = _ap.parse_args()

    from nucleus.evolution import pending_write as _pw
    from nucleus.evolution import patch_lifecycle as _pl

    _pending_path = _pw.pending_path()
    _history_path = os.path.join(str(_ROOT), HISTORY_REL)
    for _p in (_pending_path, _history_path):
        if not os.path.isfile(_p):
            _print({"ok": False, "why": "file_missing", "path": _p})
            return 2

    _pending_raw = _load(_pending_path)
    _history_raw = _load(_history_path)
    _pending_rows = _list_of(_pending_raw)
    _row = _find(_pending_rows, O3_ID)
    if _row is None:
        _print({"ok": False, "why": "o3_not_in_pending",
                "pending_rows": len(_pending_rows)})
        return 2

    _h_state = _history_state(_history_raw)
    _now = time.time()
    _new_entry = {
        "id": O3_ID,
        "file": _row.get("file"),
        "method": _row.get("method"),
        "line": _row.get("line"),
        "issue_type": _row.get("issue_type"),
        "status": "wont_fix",
        "wont_fix_reason": WONT_FIX_REASON,
        "wont_fix_at": _now,
        "wont_fix_by": WONT_FIX_BY,
        "source": SOURCE,
        "o3_auto_dispatch_ready": False,
    }

    _already = (str(_row.get("status") or "") == "wont_fix"
                and _h_state["o3_in_history"])
    if _already:
        _print({
            "ok": True,
            "mode": "apply" if _args.apply else "dry-run",
            "skipped": True,
            "why": "already_disposed",
            "target": _public_row(_row),
            "history": _h_state,
        })
        return 0

    if not _args.apply:
        _print({
            "ok": True,
            "mode": "dry-run",
            "writes": 0,
            "target": _public_row(_row),
            "will_change": {
                "status": "%s -> wont_fix" % (_row.get("status") or "<empty>"),
                "o3_auto_dispatch_ready": "%r -> False" % _row.get("o3_auto_dispatch_ready"),
                "wont_fix_reason": WONT_FIX_REASON,
                "wont_fix_by": WONT_FIX_BY,
            },
            "will_append_history": _new_entry,
            "history_before": _h_state,
            "pending_sha256": _sha_file(_pending_path),
            "history_sha256": _sha_file(_history_path),
            "pending_mtime": os.path.getmtime(_pending_path),
            "history_mtime": os.path.getmtime(_history_path),
        })
        return 0

    # ── --apply：1) 双备份（字节级） ──
    _pending_bak = _pending_path + BAK_SUFFIX
    _history_bak = _history_path + BAK_SUFFIX
    _pending_sha_before = _sha_file(_pending_path)
    _history_sha_before = _sha_file(_history_path)
    try:
        import shutil
        shutil.copy2(_pending_path, _pending_bak)
        shutil.copy2(_history_path, _history_bak)
    except OSError as _e:
        _print({"ok": False, "why": "backup_failed", "error": repr(_e)})
        return 1
    if _sha_file(_pending_bak) != _pending_sha_before or \
            _sha_file(_history_bak) != _history_sha_before:
        _print({"ok": False, "why": "backup_sha_mismatch"})
        return 1

    # ── 2) 唯一写口改 pending ──
    def _mutator(payload):
        _rows = _list_of(payload)
        _r = _find(_rows, O3_ID)
        if _r is None:
            raise RuntimeError("o3_not_in_pending")
        if str(_r.get("status") or "") == "wont_fix":
            return payload
        _mr = _pl.mark_history_wont_fix(
            _r, reason=WONT_FIX_REASON, by=WONT_FIX_BY, source=SOURCE)
        if not _mr.get("ok"):
            raise RuntimeError("mark_wont_fix_failed:%s" % _mr.get("reason"))
        return payload

    try:
        _up = _pw.update_pending(_mutator, writer="m493107_dispose")
    except Exception as _e:  # noqa: BLE001
        _print({"ok": False, "why": "update_pending_raised", "error": repr(_e),
                "backups": [_pending_bak, _history_bak]})
        return 1

    # ── 3) 原子追加 history 留痕 ──
    _rows_after = _list_of(_history_raw)
    if isinstance(_history_raw, list):
        _history_new = list(_rows_after) + [_new_entry]
    else:
        _history_new = dict(_history_raw)
        _key = next((_k for _k in ("patches", "pending", "items")
                     if isinstance(_history_raw.get(_k), list)), None)
        if _key is None:
            _print({"ok": False, "why": "history_shape_unknown",
                    "backups": [_pending_bak, _history_bak]})
            return 1
        _history_new[_key] = list(_rows_after) + [_new_entry]
    try:
        _atomic_write_json(_history_path, _history_new)
    except OSError as _e:
        _print({"ok": False, "why": "history_write_failed", "error": repr(_e),
                "backups": [_pending_bak, _history_bak]})
        return 1

    # ── 4) 读回校验（任一项不符 ⇒ 退出非 0，不重试覆盖） ──
    _verify: dict = {}
    try:
        _p_after = _load(_pending_path)
        _p_row = _find(_list_of(_p_after), O3_ID)
        _h_after = _load(_history_path)
        _h_after_rows = _list_of(_h_after)
        _old_len = len(_rows_after)
        _old_unchanged = (
            len(_h_after_rows) == _old_len + 1
            and all(_sha_obj(_a) == _sha_obj(_b)
                    for _a, _b in zip(_h_after_rows[:_old_len], _rows_after))
        )
        _new_row = _h_after_rows[-1] if _h_after_rows else {}
        _verify = {
            "pending_status": (_p_row or {}).get("status"),
            "pending_o3_auto_dispatch_ready": (_p_row or {}).get("o3_auto_dispatch_ready"),
            "history_rows": len(_h_after_rows),
            "history_rows_before": _old_len,
            "old_entries_sha_unchanged": bool(_old_unchanged),
            "applied_at_nonempty": _history_state(_h_after)["applied_at_nonempty"],
            "problem_fixed_true": _history_state(_h_after)["problem_fixed_true"],
            "new_entry_has_applied_at": "applied_at" in _new_row,
            "new_entry_has_reconciled": "reconciled" in _new_row,
            "new_entry_status": _new_row.get("status"),
            "new_entry_wont_fix_by": _new_row.get("wont_fix_by"),
            "pending_cleared": (_p_row or {}).get("pending_cleared"),
            "pending_cleared_reason": (_p_row or {}).get("pending_cleared_reason"),
        }
        _ok = (
            _verify["pending_status"] == "wont_fix"
            and _verify["pending_o3_auto_dispatch_ready"] is False
            and _verify["old_entries_sha_unchanged"]
            and _verify["history_rows"] == _old_len + 1
            and _verify["applied_at_nonempty"] == 98
            and _verify["problem_fixed_true"] == 67
            and _verify["new_entry_has_applied_at"] is False
            and _verify["new_entry_has_reconciled"] is False
        )
    except Exception as _e:  # noqa: BLE001
        _verify = {"verify_raised": repr(_e)}
        _ok = False

    _out = {
        "ok": bool(_ok),
        "mode": "apply",
        "backups": {
            "pending": {"path": _pending_bak, "sha256": _pending_sha_before},
            "history": {"path": _history_bak, "sha256": _history_sha_before},
        },
        "update_pending": {k: _up.get(k) for k in ("ok", "rows", "writer", "why", "path", "before")},
        "history_append": {"rows_before": len(_rows_after),
                           "rows_after": len(_list_of(_history_new))},
        "verify": _verify,
    }
    if not _ok:
        _out["why"] = "verify_failed_keep_backups_no_retry"
        _out["backups_hint"] = ("用 %s / %s 原样还原，并删除新增 history 条"
                                % (_pending_bak, _history_bak))
    _print(_out)
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
