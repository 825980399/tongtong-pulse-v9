#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.109 刀3 自测：`ledger_quality` 两套口径并列（`_rounds` vs `patch_history`）。

跑法：``python tools/m493109_check_ledger_quality.py``

验证三条：
1. 生产账本：新口径输出 `98 / 58 / 2 / 60 / 67 / 0.592 / 0.967`；
2. 不可读路径（空 base_dir）⇒ 全部 `None` + note 含「不可读」，**不编 0**；
3. 旧口径 `_ledger_quality()` 字段名与语义**未被改动**（仍返回 `applied_total` / `problem_fixed_true=None`）。

全程只读：不写任何账本文件（空 base_dir 也是新建的临时目录）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus.evolution.PatchAutoApprover import PatchAutoApprover  # noqa: E402

_out: dict = {}

# ① 生产账本（默认 base_dir = data/patches，只读）
_pa = PatchAutoApprover()
_out["old_rounds"] = _pa.ledger_quality()
_out["new_history"] = _pa._ledger_quality_from_history()

# ② 不可读路径 ⇒ 全 None + note
_tmp = tempfile.mkdtemp(prefix="m493109_d3_")
_pa2 = PatchAutoApprover(base_dir=_tmp)
_out["unreadable"] = _pa2._ledger_quality_from_history()

_new = _out["new_history"]
_old = _out["old_rounds"]
_ok = (
    _new.get("applied_total_history") == 98
    and _new.get("problem_fixed_true_history") == 58
    and _new.get("problem_fixed_false_history") == 2
    and _new.get("problem_fixed_known_history") == 60
    and _new.get("problem_fixed_true_all") == 67
    and _new.get("quality_on_applied_history") == 0.592
    and _new.get("quality_on_known_history") == 0.967
    and _out["unreadable"].get("applied_total_history") is None
    and _out["unreadable"].get("quality_on_applied_history") is None
    and "不可读" in str(_out["unreadable"].get("note") or "")
    # 旧字段名/语义未动
    and "applied_total" in _old
    and _old.get("problem_fixed_true") is None
    and "quality_on_applied" in _old
)
_out["ok"] = bool(_ok)
print(json.dumps(_out, ensure_ascii=False, indent=2))
sys.exit(0 if _ok else 1)
