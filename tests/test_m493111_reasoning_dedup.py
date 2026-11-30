# -*- coding: utf-8 -*-
"""★493.111 刀1/刀2：推理经验库**精确键去重** + 写入侧计数/加锁（7 用例）。

覆盖：精确命中 / 不同类型不命中 / 200 边界键不同 / 10 线程并发 / 四计数器 /
407 闸仍第一 if（规格）/ 407 闸拦下计数。
"""
import ast
import json
import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.mnemosyne import ReasoningExperience as _mod  # noqa: E402
from nucleus.mnemosyne.ReasoningExperience import (  # noqa: E402
    ReasoningExperience, _m3_dedup_key)

#: 含疑问词 ⇒ 通过 452 闸；结构特征简单（不与空库首条自撞）
Q = "为什么 m493111 这条经验会被精确键拦下？"


def _mk(tmp_path, rows=None):
    """空库不写文件（`_load()` 走 FileNotFound 分支），有存量时才落 JSON。"""
    if rows:
        (tmp_path / "reasoning_experience.json").write_text(
            json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return ReasoningExperience(data_dir=str(tmp_path))


def test_exact_key_hit_dedups(tmp_path):
    """同 (问题, 类型) 二次写入 ⇒ 只 1 条，exact_hits=1、appended=1。"""
    _r = _mk(tmp_path)
    _r.record(Q, "inductive")
    _r.record(Q, "inductive")
    _d = _r.get_stats()["dedup"]
    assert len(_r._experiences) == 1
    assert _d["appended"] == 1
    assert _d["exact_hits"] == 1


def test_different_type_not_dedup(tmp_path):
    """同问题 + 不同类型 ⇒ **精确键不同** ⇒ 刀1 不把它当重复。

    ★注：`record()` 层仍会被**既有**「特征相似度 ≥0.85」模糊分支兜住
      （第 2 条走 updated 分支、不 append）——这是 493.99 之前的既有行为，
      本刀红线禁止改它，故这里只断言「精确键没拦」+「走的是模糊分支」。
    """
    _r = _mk(tmp_path)
    _r.record(Q, "inductive")
    _h0 = int(_r._m3_dedup_hits)
    _r.record(Q, "deductive")
    _d = _r.get_stats()["dedup"]
    assert _m3_dedup_key(Q, "inductive") != _m3_dedup_key(Q, "deductive")
    assert int(_r._m3_dedup_hits) == _h0, "刀1 精确键误把不同类型当重复"
    assert _d["updated"] >= 1, "既有模糊分支未兜住（说明判据被动过）"


def test_200_boundary_keys_differ():
    """前 199 字符相同、第 200 字符不同 ⇒ 键不同（不判重复）。"""
    _head = "为什么" + "a" * 196      # 199 字符
    _s1, _s2 = _head + "X", _head + "Y"
    assert len(_s1) == 200 and len(_s2) == 200
    assert _s1[:199] == _s2[:199]
    assert _m3_dedup_key(_s1, "inductive") != _m3_dedup_key(_s2, "inductive")


def test_concurrent_only_one_append(tmp_path):
    """10 线程同 (问题, 类型) ⇒ 1 条、exact_hits=9（刀2 的锁 + 刀1 的键）。"""
    _r = _mk(tmp_path)
    _ths = [threading.Thread(target=_r.record, args=(Q, "inductive"))
            for _ in range(10)]
    for _t in _ths:
        _t.start()
    for _t in _ths:
        _t.join()
    _d = _r.get_stats()["dedup"]
    assert len(_r._experiences) == 1
    assert _d["appended"] == 1
    assert _d["exact_hits"] == 9


def test_counters_in_get_stats(tmp_path):
    """`get_stats().dedup` 四键齐全且为 int。"""
    _r = _mk(tmp_path)
    _d = _r.get_stats()["dedup"]
    assert set(_d) == {"exact_hits", "appended", "updated", "skipped_by_guard"}
    assert all(isinstance(_d[_k], int) for _k in _d)


def test_407_gate_still_first_if():
    """★规格：407 闸必须仍是 `record()` 的第一个 `if`（刀1/刀2 不得提到它前面）。"""
    with open(_mod.__file__, encoding="utf-8") as _f:
        _tree = ast.parse(_f.read())
    _cls = next(n for n in _tree.body if isinstance(n, ast.ClassDef)
                and n.name == "ReasoningExperience")
    _fn = next(n for n in _cls.body if isinstance(n, ast.FunctionDef)
               and n.name == "record")
    _first_if = next((s for s in _fn.body if isinstance(s, ast.If)), None)
    assert _first_if is not None, "record() 里没有 if —— 闸门丢了？"
    _names = {n.id for n in ast.walk(_first_if.test) if isinstance(n, ast.Name)}
    _attrs = {n.attr for n in ast.walk(_first_if.test) if isinstance(n, ast.Attribute)}
    assert ("is_code_learning_prompt" in _names
            or any("prompt_guard" in a for a in _attrs)), \
        "record() 第一个 if 不是代码学习闸门，实际: %s" % sorted(_names | _attrs)


def test_407_gate_counts_skipped(tmp_path):
    """407 闸拦下 3 次 ⇒ `skipped_by_guard=3`、条数不变。"""
    _r = _mk(tmp_path)
    _tpl = "请分析以下Python方法 方法名: foo 代码: x=1 返回格式: json"
    for _ in range(3):
        _r.record(_tpl, "inductive")
    assert len(_r._experiences) == 0
    assert _r.get_stats()["dedup"]["skipped_by_guard"] == 3
