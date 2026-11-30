#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.111 刀1+刀2 自测：经验库**精确键去重** + 写入侧计数/加锁。

跑法：``python tools/m493111_check_reasoning_dedup.py``

断言（任务书刀1/刀2 验收）：
1. **临时副本并发**：生产库复制到 tmp，10 线程同时 `record()` 同一 (问题, 类型)
   ⇒ **137 条**（136+1）、`exact_hits == 9`、`appended == 1`；
2. **精确命中**：同一问题二次写入 ⇒ 条数不变、`exact_hits += 1`；
3. **不同类型不误判**：同问题 + 不同类型 ⇒ **精确键不同**、`exact_hits` 不增
   （★`record()` 层会被既有「特征相似度 ≥0.85」模糊分支兜住，本刀不改该分支，
     只证明刀1 的精确键不把它当重复）；
4. **200 边界**：前 199 字符相同、第 200 字符不同 ⇒ **键不同**（`_m3_dedup_key` 纯函数）；
5. **407 闸**：模板 prompt 写 3 次 ⇒ `skipped_by_guard == 3`、条数不变；
6. **生产只读**：跑完后生产库 sha256 前 16 位不变（基线 `851c7bb5609eb0c5`）。

只读生产：全程只操作 `tmp/` 副本；**不写** `data/context/reasoning_experience.json`。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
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
    silent_exc(_e_out, where="m493111_check_reasoning_dedup:stdout", level="debug")

from nucleus.mnemosyne.ReasoningExperience import (  # noqa: E402
    ReasoningExperience, _m3_dedup_key)

PROD_REL = os.path.join("data", "context", "reasoning_experience.json")
BASE_SHA16 = "851c7bb5609eb0c5"
_DEDUP_KEYS = ("exact_hits", "appended", "updated", "skipped_by_guard")

#: 并发/精确命中用的问题：**结构特征取满**（序号/箭头/状态/比较/样本/类比/冲突/why），
#: 与存量 136 条（特征几乎全 False）最大相似度 ≈ 0.674 < 0.85
#: ⇒ 不会被既有模糊分支兜住，能真正走到 append。
_Q = ("规则1：甲→乙；1条 2个 3次；请判断 是否 满足；类比 映射到；"
      "冲突 矛盾 信任9；1、甲 2、乙 3、丙；为什么 m493111 并发？")


def _sha16(path: str) -> str:
    with open(path, "rb") as _f:
        return hashlib.sha256(_f.read()).hexdigest()[:16]


def main() -> int:
    _prod = str(_ROOT / PROD_REL)
    if not os.path.isfile(_prod):
        print(json.dumps({"ok": False, "why": "prod_missing"}))
        return 1
    _out: dict = {"base_sha16": _sha16(_prod), "base_sha16_expected": BASE_SHA16}

    _tmp = tempfile.mkdtemp(prefix="m493111_d12_")
    shutil.copy2(_prod, os.path.join(_tmp, "reasoning_experience.json"))
    _re = ReasoningExperience(data_dir=_tmp)
    _out["base_rows"] = len(_re._experiences)
    _out["prompt_guard_on"] = bool(_re._m407_prompt_guard_on())

    # ① 10 线程并发写同一 (问题, 类型)
    _n0 = len(_re._experiences)
    _ths = [threading.Thread(target=_re.record, args=(_Q, "inductive"))
            for _ in range(10)]
    for _t in _ths:
        _t.start()
    for _t in _ths:
        _t.join()
    _st1 = _re.get_stats().get("dedup") or {}
    _out["concurrent"] = {
        "rows": len(_re._experiences),
        "delta": len(_re._experiences) - _n0,
        "exact_hits": _st1.get("exact_hits"),
        "appended": _st1.get("appended"),
    }

    # ② 精确命中：同问题再写一次
    _h0, _r0 = int(_re._m3_dedup_hits), len(_re._experiences)
    _re.record(_Q, "inductive")
    _out["exact_hit"] = {"rows_delta": len(_re._experiences) - _r0,
                         "hits_delta": int(_re._m3_dedup_hits) - _h0}

    # ③ 不同 derivation_type：精确键必须不同（不被刀1 误判）
    _h1, _r1 = int(_re._m3_dedup_hits), len(_re._experiences)
    _re.record(_Q, "deductive")
    _out["different_type"] = {
        "keys_differ": _m3_dedup_key(_Q, "inductive") != _m3_dedup_key(_Q, "deductive"),
        "dedup_hits_delta": int(_re._m3_dedup_hits) - _h1,
        "rows_delta": len(_re._experiences) - _r1,
    }

    # ④ 200 字符边界：前 199 相同、第 200 不同 ⇒ 键不同
    _head = ("规则1：甲→乙；1条 2个 3次；请判断 是否 满足；类比 映射到；"
             "冲突 矛盾 信任9；1、甲 2、乙 3、丙；为什么 m493111 去重")
    _pad = max(0, 199 - len(_head))
    _s1 = _head + "z" * _pad + "X"
    _s2 = _head + "z" * _pad + "Y"
    _out["boundary_200"] = {
        "len1": len(_s1), "len2": len(_s2),
        "same_prefix_199": _s1[:199] == _s2[:199],
        "keys_differ": _m3_dedup_key(_s1, "inductive") != _m3_dedup_key(_s2, "inductive"),
        "first_key": _m3_dedup_key(_s1, "inductive"),
        "second_key": _m3_dedup_key(_s2, "inductive"),
    }

    # ⑤ 407 闸：模板 prompt 写 3 次
    _g0, _r3 = int(_re._m3_skipped_by_guard), len(_re._experiences)
    _tpl = "请分析以下Python方法 方法名: foo 代码: x=1 返回格式: json"
    for _ in range(3):
        _re.record(_tpl, "inductive")
    _out["guard_407"] = {"skipped_delta": int(_re._m3_skipped_by_guard) - _g0,
                         "rows_delta": len(_re._experiences) - _r3}

    # ⑥ 计数器形态 + 生产只读
    _d = _re.get_stats().get("dedup") or {}
    _out["dedup_types"] = {_k: isinstance(_d.get(_k), int) for _k in _DEDUP_KEYS}
    _out["dedup_keys_present"] = all(_k in _d for _k in _DEDUP_KEYS)
    _out["prod_sha_after"] = _sha16(_prod)
    _out["prod_unchanged"] = (
        _out["prod_sha_after"] == _out["base_sha16"] == BASE_SHA16)

    _ok = (
        _out["base_rows"] == 136
        and _out["prompt_guard_on"] is True
        and _out["concurrent"]["rows"] == 137
        and _out["concurrent"]["delta"] == 1
        and _out["concurrent"]["exact_hits"] == 9
        and _out["concurrent"]["appended"] == 1
        and _out["exact_hit"]["rows_delta"] == 0
        and _out["exact_hit"]["hits_delta"] == 1
        and _out["different_type"]["keys_differ"] is True
        and _out["different_type"]["dedup_hits_delta"] == 0
        and _out["boundary_200"]["len1"] == 200
        and _out["boundary_200"]["len2"] == 200
        and _out["boundary_200"]["same_prefix_199"] is True
        and _out["boundary_200"]["keys_differ"] is True
        and _out["guard_407"]["skipped_delta"] == 3
        and _out["guard_407"]["rows_delta"] == 0
        and _out["dedup_keys_present"] is True
        and all(_out["dedup_types"].values())
        and _out["prod_unchanged"] is True
    )
    _out["ok"] = bool(_ok)
    print(json.dumps(_out, ensure_ascii=False, indent=1))
    return 0 if _ok else 1


if __name__ == "__main__":
    sys.exit(main())
