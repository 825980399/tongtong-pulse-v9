# -*- coding: utf-8 -*-
"""★493.484 A203-P0 WP5：待审批补丁只读说明工具（无写盘、无审批调用）。

用法：
    python -m tools.m49482_pending_report [--root DIR] [--json]

只读边界：只读取 `<root>/data/patches/pending_patches.json`；不创建目录/临时文件/锁，
不修改任何文件，不调用 PatchManager / 审批 / apply / 修订接口。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from nucleus._silent_except import silent_exc

_READ_ONLY_NOTE = (
    "只读边界：本工具只读取 pending_patches.json；不写任何文件、不建目录/临时文件/锁、"
    "不调用 PatchManager/审批/apply/修订接口、不联网。"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pending_path(root: str | None = None) -> str:
    _root = os.path.abspath(str(root or _project_root()))
    return os.path.join(_root, "data", "patches", "pending_patches.json")


def _is_high_risk(risk_level) -> bool:
    _r = str(risk_level or "").strip().lower()
    return _r in ("高", "high", "critical") or _r.startswith("高")


def _unavailable(path: str, reason: str) -> dict:
    return {
        "state": "unavailable",
        "read_only": True,
        "path": path,
        "reason": str(reason or "unavailable"),
        "summary": {"total": 0, "by_status": {}, "by_verdict": {},
                    "auto_approve_allowed": 0},
        "items": [],
    }


def _classify_item(rec) -> dict:
    if not isinstance(rec, dict):
        return {
            "id": "", "file": "", "method": "", "status": "",
            "source": "", "risk_level": "",
            "approved_field_present": False, "approved": False,
            "approved_source": "", "requires_confirmation": None,
            "verdict": "blocked_by_policy",
            "auto_approve_allowed": False,
            "what_is_missing": ["parseable_entry"],
            "blocked_by": ["bad_entry"],
            "note": "bad_entry（条目非对象，无法解析，不猜测）。",
        }
    _id = str(rec.get("id") or "")
    _status = str(rec.get("status") or "")
    _source = str(rec.get("source") or "")
    _risk = str(rec.get("risk_level") or "")
    _app_present = "approved" in rec
    _approved = bool(rec.get("approved"))
    _approved_source = str(rec.get("approved_source") or "")
    _requires_conf = (rec.get("requires_confirmation")
                      if "requires_confirmation" in rec else None)
    _missing: list = []
    _blocked: list = []
    _note = ""
    if _approved:
        _auto = bool(rec.get("auto_approved") or rec.get("auto_released"))
        if _approved_source == "human" and not _auto:
            _verdict = "approved_by_human"
            _note = "已有人工批准记录（approved_source=human，无自动标记）；只读展示，不执行审批/应用。"
        else:
            _verdict = "invalid_approval"
            if _approved_source != "human":
                _missing.append("approved_source=human")
            if _auto:
                _missing.append("human_only_approval")
            _blocked.append("invalid_approval_fail_closed")
            _note = "批准标记无效（缺人工来源或含自动标记），按 fail-closed 不视为可自动放行。"
    elif _status == "pending":
        _verdict = "pending_verification"
        if not str(rec.get("original_code") or "").strip():
            _missing.append("original_code")
        if not str(rec.get("modified_code") or "").strip():
            _missing.append("modified_code")
        _missing.extend(["runtime_verification", "human_approval"])
        _blocked.append("status_pending")
        if _is_high_risk(_risk):
            _blocked.append("risk_high")
        _blocked.append("awaiting_human_approval")
        _note = "待验证候选：缺代码/运行验证/人工批准，不可直接 apply。"
    elif _status in ("rejected", "blocked", "expired_pending", "expired",
                     "wontfix", "wont_fix", "archived", "runtime_failed",
                     "failed"):
        _verdict = "blocked_by_policy"
        _blocked.append("status_" + (_status or "unknown"))
        _note = "该条目状态为 %s，不可自动审批/自动放行。" % (_status or "unknown")
    else:
        _verdict = "manual_approval_required"
        _missing.extend(["approved", "human_signer"])
        _blocked.append("awaiting_human_approval")
        if _source == "llm":
            _blocked.append("source_llm_hard_redline")
            _note = ("需人工裁决：LLM 补丁一律不得自动审批/自动放行"
                     "（PatchManager 硬红线），只能人工逐条裁决，绝不自动批。")
        else:
            _note = ("尚未人工批准：缺 approved / human_signer"
                     "（approved_source==human），等待人工逐条裁决。")
    return {
        "id": _id,
        "file": str(rec.get("file") or ""),
        "method": str(rec.get("method") or ""),
        "status": _status,
        "source": _source,
        "risk_level": _risk,
        "approved_field_present": bool(_app_present),
        "approved": bool(_approved),
        "approved_source": _approved_source,
        "requires_confirmation": _requires_conf,
        "verdict": _verdict,
        "auto_approve_allowed": False,
        "what_is_missing": _missing,
        "blocked_by": _blocked,
        "note": _note,
    }


def build_pending_report(root: str | None = None) -> dict:
    _path = pending_path(root)
    if not os.path.isfile(_path):
        return _unavailable(_path, "file_not_found")
    try:
        with open(_path, encoding="utf-8-sig") as _f:
            _obj = json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="tools.m49482_pending_report.read", level="debug")
        return _unavailable(_path, "%s: %s" % (type(_e).__name__, _e))
    if isinstance(_obj, list):
        _raw_items = _obj
    elif isinstance(_obj, dict) and isinstance(_obj.get("items"), list):
        _raw_items = _obj["items"]
    elif isinstance(_obj, dict) and isinstance(_obj.get("patches"), list):
        _raw_items = _obj["patches"]
    else:
        return _unavailable(_path, "bad_structure")
    _items = [_classify_item(_it) for _it in _raw_items]
    _by_status: dict = {}
    _by_verdict: dict = {}
    for _it in _items:
        _st = str(_it.get("status") or "unknown")
        _by_status[_st] = _by_status.get(_st, 0) + 1
        _vd = str(_it.get("verdict") or "unknown")
        _by_verdict[_vd] = _by_verdict.get(_vd, 0) + 1
    return {
        "state": "ok",
        "read_only": True,
        "path": _path,
        "summary": {
            "total": len(_items),
            "by_status": _by_status,
            "by_verdict": _by_verdict,
            "auto_approve_allowed": 0,
        },
        "items": _items,
    }


def format_human(report: dict) -> str:
    _rep = report if isinstance(report, dict) else {}
    _lines: list = []
    if _rep.get("state") != "ok":
        _lines.append("待审批补丁只读说明: state=%s reason=%s" % (
            _rep.get("state", "unavailable"), _rep.get("reason", "")))
        _lines.append(_READ_ONLY_NOTE)
        return "\n".join(_lines)
    _sum = _rep.get("summary") or {}
    _lines.append("待审批补丁只读说明: state=ok total=%s auto_approve_allowed=%s path=%s" % (
        _sum.get("total", 0), _sum.get("auto_approve_allowed", 0),
        _rep.get("path", "")))
    for _it in (_rep.get("items") or []):
        _lines.append(
            "%s | %s::%s | %s/%s/%s | %s | 缺什么:%s | 谁拦的:%s | %s" % (
                _it.get("id", ""), _it.get("file", ""), _it.get("method", ""),
                _it.get("status", ""), _it.get("source", ""),
                _it.get("risk_level", ""), _it.get("verdict", ""),
                ",".join(str(x) for x in (_it.get("what_is_missing") or [])) or "-",
                ",".join(str(x) for x in (_it.get("blocked_by") or [])) or "-",
                _it.get("note", "")))
    _lines.append("汇总: total=%s by_status=%s by_verdict=%s auto_approve_allowed=0" % (
        _sum.get("total", 0), _sum.get("by_status", {}),
        _sum.get("by_verdict", {})))
    _lines.append(_READ_ONLY_NOTE)
    return "\n".join(_lines)


def main(argv=None) -> int:
    _ap = argparse.ArgumentParser(
        description="待审批补丁只读说明工具（只读 pending_patches.json，不写任何文件）")
    _ap.add_argument("--root", default=None, help="项目根目录（默认当前仓库根）")
    _ap.add_argument("--json", action="store_true", help="仅输出合法 JSON")
    _args = _ap.parse_args(argv)
    _rep = build_pending_report(_args.root)
    if _args.json:
        print(json.dumps(_rep, ensure_ascii=False))
    else:
        print(format_human(_rep))
    return 0 if _rep.get("state") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
