#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.109 刀3 自测：`ledger_quality` 两套口径并列（`_rounds` vs `patch_history`）。

跑法：``python tools/m493109_check_ledger_quality.py``

验证三条：
1. 生产账本：新口径输出 `98 / 58 / 2 / 60 / 67 / 0.592 / 0.967`；
2. 不可读路径（临时把模块级 `_project_root` 指向空目录）⇒ 七个数值字段全 `None`
   + `source="patch_history.json:unreadable"` + note 含「不可读」，**不编 0**；
3. 旧口径 `ledger_quality()` 字段名与语义**未被改动**（仍返回 `applied_total` /
   `problem_fixed_true=None`）。

★493.109-补刀1（星轨核验）：`ledger_quality()` 与 `_ledger_quality_from_history()`
都在 **`EvolutionEffectivenessMonitor`**（`PatchAutoApprover.py:527`），**不在**
`PatchAutoApprover`（`:105`）；不可读用例必须临时替换**模块级 `_project_root()`**
（路径来源，`:758` 调 `:95`），传 `base_dir` 拦不住（本类 `_base_dir` 是 `data/metrics`）。

全程只读：不写任何账本文件（临时空目录；**不删 / 不改名 / 不写** `patch_history.json`）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

# Windows 控制台默认 GBK，输出含 CJK/箭头会 UnicodeEncodeError ⇒ exit 非 0（假失败）。
# 重配 stdout 为 UTF-8 + backslashreplace：编码不了也不崩，判定结果不受影响。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493109_check_ledger_quality:stdout", level="debug")

import nucleus.evolution.PatchAutoApprover as _pa_mod  # noqa: E402
from nucleus.evolution.PatchAutoApprover import (  # noqa: E402
    EvolutionEffectivenessMonitor,
)

#: 不可读用例要断言的七个数值字段（任务书验收②：全 None）
_UNREADABLE_NUM_FIELDS = (
    "applied_total_history",
    "problem_fixed_true_history",
    "problem_fixed_false_history",
    "problem_fixed_known_history",
    "problem_fixed_true_all",
    "quality_on_applied_history",
    "quality_on_known_history",
)

_out: dict = {}

# ① 生产账本（只读）
_pa = EvolutionEffectivenessMonitor()
_out["old_rounds"] = _pa.ledger_quality()
_out["new_history"] = _pa._ledger_quality_from_history()

# ② 不可读路径 ⇒ 全 None + note
#   注意：_ledger_quality_from_history 的路径来自模块级 _project_root()（:758/:95），
#   不是 self._base_dir ⇒ 必须临时替换模块函数，用空目录让文件不存在。
_tmp = tempfile.mkdtemp(prefix="m493109_d3_")
_orig_project_root = _pa_mod._project_root
_pa_mod._project_root = lambda: _tmp
try:
    _out["unreadable"] = _pa_mod.EvolutionEffectivenessMonitor(
    )._ledger_quality_from_history()
finally:
    _pa_mod._project_root = _orig_project_root      # 必须恢复，别污染后续调用

# ③ 恢复后再取一次生产账本（反向确认 patch 恢复没把后续调用带偏）
_out["restored"] = EvolutionEffectivenessMonitor()._ledger_quality_from_history()

_new = _out["new_history"]
_old = _out["old_rounds"]
_unread = _out["unreadable"]
_restored = _out["restored"]

_ok = (
    # 新口径：七项逐项命中（任务书红线：不许放宽）
    _new.get("applied_total_history") == 98
    and _new.get("problem_fixed_true_history") == 58
    and _new.get("problem_fixed_false_history") == 2
    and _new.get("problem_fixed_known_history") == 60
    and _new.get("problem_fixed_true_all") == 67
    and _new.get("quality_on_applied_history") == 0.592
    and _new.get("quality_on_known_history") == 0.967
    and _new.get("source") == "patch_history.json"
    # 不可读：七个数值字段全 None + source + note
    and all(_unread.get(_k) is None for _k in _UNREADABLE_NUM_FIELDS)
    and _unread.get("source") == "patch_history.json:unreadable"
    and "不可读" in str(_unread.get("note") or "")
    # 恢复后仍读真账本
    and _restored.get("applied_total_history") == 98
    # 旧字段名/语义未动
    and "applied_total" in _old
    and _old.get("applied_total") == 0
    and _old.get("problem_fixed_true") is None
    and _old.get("quality_on_applied") == 0.0
)
_out["ok"] = bool(_ok)
print(json.dumps(_out, ensure_ascii=False, indent=2))
sys.exit(0 if _ok else 1)
