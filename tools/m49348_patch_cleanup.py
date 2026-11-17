#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.48 刀6：补丁池清理——删 bd06/9cdc、5a0b 标「可安全审批」+ issue_type 纠正。

任务书刀6（小林裁决2）：
  * 删 bd06：空操作——PulseSemanticComprehension._save_lessons 已用 safe_write_json，
    LLM 改的只是注释措辞，无实际行为变更，删除。
  * 删 9cdc：与 5a0b 完全重复（同 file/method、同样 finally 复位），且 modified_code
    标点噪声严重（原注释标点被破坏），删除。
  * 5a0b：finally 复位是真修复（config.py 启动 _watch_config_file 监控线程），可安全审批；
    原 issue_type=dead_code 是误标（它没删/接死代码），纠正为 thread_exit_flag_fix。

用法：
    python tools/m49348_patch_cleanup.py            # 执行清理并写回
    python tools/m49348_patch_cleanup.py --dry-run  # 只打印前后清单，不写回
"""
from __future__ import annotations

import argparse
import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_P = os.path.join(_ROOT, "data", "patches", "pending_patches.json")

#: 要删除的补丁 id
_DROP = {"patch_llm_1794724981_bd06", "patch_llm_1794730513_9cdc"}
#: 要标「可安全审批」并纠正 issue_type 的补丁 id
_APPROVE = {"patch_llm_1794682473_5a0b"}

_NEW_ISSUE_TYPE = "thread_exit_flag_fix"
_APPROVE_NOTE = (
    "小林裁决2：_watch_config_file 非死代码（config.py 定义并启动监控线程），"
    "finally 复位是真修复，可安全审批；原 issue_type=dead_code 误标，"
    "已纠正为 thread_exit_flag_fix"
)


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.48 刀6 补丁池清理")
    _ap.add_argument("--dry-run", action="store_true")
    _ns = _ap.parse_args()

    with open(_P, encoding="utf-8") as _f:
        _rows = json.load(_f)
    _before = [r["id"] for r in _rows]

    _keep = [r for r in _rows if r["id"] not in _DROP]
    for _r in _keep:
        if _r["id"] in _APPROVE:
            _r["issue_type"] = _NEW_ISSUE_TYPE
            _r["m49348_human_approve"] = True
            _r["m49348_approve_note"] = _APPROVE_NOTE
            _pe = _r.get("patch_evidence")
            if isinstance(_pe, dict):
                if isinstance(_pe.get("risk"), dict):
                    _pe["risk"]["basis"] = f"issue_type={_NEW_ISSUE_TYPE}"
                if isinstance(_pe.get("trust"), dict):
                    _pe["trust"]["basis"] = f"issue_type={_NEW_ISSUE_TYPE} 分值（非恒 70 默认）"

    _after = [r["id"] for r in _keep]

    print(f"删除前 live 池（{len(_before)} 条）：")
    for _i in _before:
        print("  -", _i)
    print(f"删除后 live 池（{len(_after)} 条）：")
    for _i in _after:
        print("  -", _i)
    for _r in _keep:
        if _r["id"] in _APPROVE:
            print(f"5a0b 已标可批：issue_type={_r['issue_type']} "
                  f"approve={_r['m49348_human_approve']}")
            print("   risk.basis =", (_r.get("patch_evidence") or {}).get("risk", {}).get("basis"))
            print("   trust.basis =", (_r.get("patch_evidence") or {}).get("trust", {}).get("basis"))

    if _ns.dry_run:
        print("（dry-run，未写回）")
        return 0

    with open(_P, "w", encoding="utf-8") as _f:
        json.dump(_keep, _f, ensure_ascii=False, indent=2)
        _f.write("\n")
    print("已写回", _P)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
