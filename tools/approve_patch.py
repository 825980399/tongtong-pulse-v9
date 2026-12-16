# -*- coding: utf-8 -*-
"""★493.362 刀2：人工裁定通道（只允许白名单操作者，必须留 operator/reason/ts）。

用法：python tools/approve_patch.py <patch_id> --operator 星轨 --reason "..." [--root <隔离根>]
"""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
import time

ALLOWED_OPERATORS = ("小林", "星轨")


def _decode_u_escapes(code: str) -> str:
    """A117：只把 \\uXXXX 转义还原为中文字符，其余原样。"""
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), str(code or ""))


def approve(root: str, patch_id: str, operator: str, reason: str) -> dict:
    if operator not in ALLOWED_OPERATORS:
        raise ValueError(f"operator 不在白名单: {operator!r}")
    if not str(patch_id or "").strip():
        raise ValueError("patch_id 为空")
    if not str(reason or "").strip():
        raise ValueError("reason 为空")
    _base = os.path.join(root, "data", "patches")
    _pp = os.path.join(_base, "pending_patches.json")
    _tp = os.path.join(_base, "approval_trace.jsonl")
    with open(_pp, encoding="utf-8") as f:
        rows = json.load(f)
    if not isinstance(rows, list):
        raise ValueError("pending_patches.json 非列表")
    _idx = next((i for i, r in enumerate(rows) if isinstance(r, dict) and r.get("id") == patch_id), None)
    if _idx is None:
        raise KeyError(f"patch_id 不存在: {patch_id}")
    row = dict(rows[_idx])
    if row.get("applied") is True:
        # 幂等：不发重复记录
        return {"status": "already_applied", "patch_id": patch_id}
    changed = False
    if patch_id == "patch_llm_1797267317_1d59":
        _mc = str(row.get("modified_code") or "")
        _fixed = _decode_u_escapes(_mc)
        if _fixed != _mc:
            row["modified_code"] = _fixed
            row["a117_unescaped"] = True
            changed = True
    _ts = time.time()
    row["applied"] = True
    row["approved_by"] = operator
    row["approval_reason"] = reason
    row["approved_at"] = _ts
    row["status"] = "approved"
    rows[_idx] = row
    os.makedirs(_base, exist_ok=True)
    _tmp = _pp + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    os.replace(_tmp, _pp)
    trace = {
        "kind": "manual_approval", "approved": True, "blocked": "",
        "patch_id": patch_id, "file": row.get("file", ""),
        "operator": operator, "reason": reason,
        "ts": _ts, "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_ts)),
        "day": time.strftime("%Y-%m-%d", time.localtime(_ts)),
        "source": "manual_channel",
    }
    with open(_tp, "a", encoding="utf-8") as f:
        f.write(json.dumps(trace, ensure_ascii=False) + "\n")
    return {"status": "approved", "patch_id": patch_id, "trace": trace, "changed_code": changed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="493.362 人工裁定补丁通道")
    ap.add_argument("patch_id")
    ap.add_argument("--operator", required=True)
    ap.add_argument("--reason", required=True)
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    a = ap.parse_args(argv)
    try:
        r = approve(a.root, a.patch_id, a.operator, a.reason)
        print(json.dumps(r, ensure_ascii=False))
        return 0
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
