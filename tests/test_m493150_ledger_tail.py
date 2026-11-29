# -*- coding: utf-8 -*-
"""★493.150 反向用例：账尾清扫 + 观测修正。

刀1：5 处 save_pending_patch 调用全部消费返回值（AST）+ 一处行为验证
刀2：_read_json 无 ResourceWarning
刀3：config.M49390_GHOST_DEBOUNCE_ENABLED is True
刀4：迁移脚本幂等（tmp 上跑两次）
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import unittest
import warnings
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_XR = os.path.join(_ROOT, "tools", "xingrui")
for _p in (_ROOT, _XR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_FILES = [
    "main.py",
    "organs/brain/PulseCodeLearner.py",
    "nucleus/evolution/patch_generator.py",
    "nucleus/audit_problem_pool_consumer.py",
    "nucleus/reasoning/SafeEvolutionExecutor.py",
]


class TestM493150LedgerTail(unittest.TestCase):
    # ---------- 刀1 ----------
    def test_01_no_bare_save_calls_anywhere(self):
        """全仓 5 个文件：save_pending_patch 不得作为裸 Expr 出现。"""
        _bare = []
        for _rel in _FILES:
            with open(os.path.join(_ROOT, _rel), encoding="utf-8") as _f:
                _tree = ast.parse(_f.read(), filename=_rel)
            for _n in ast.walk(_tree):
                if isinstance(_n, ast.Expr) and isinstance(_n.value, ast.Call):
                    if "save_pending_patch" in ast.unparse(_n.value):
                        _bare.append(f"{_rel}:{_n.lineno}")
        self.assertEqual(_bare, [], f"仍有裸调用: {_bare}")

    def test_02_save_calls_are_in_conditions_or_assigned(self):
        """每个调用点必须出现在 If.test 或赋值右侧（而不是被丢弃）。"""
        _used = 0
        for _rel in _FILES:
            with open(os.path.join(_ROOT, _rel), encoding="utf-8") as _f:
                _tree = ast.parse(_f.read(), filename=_rel)
            for _n in ast.walk(_tree):
                if isinstance(_n, ast.If) and "save_pending_patch" in ast.unparse(_n.test):
                    _used += 1
                if isinstance(_n, ast.Assign) and "save_pending_patch" in ast.unparse(_n.value):
                    _used += 1
        self.assertGreaterEqual(_used, 11, f"消费点应 ≥11（149:6 + 150:5），实际 {_used}")

    def test_03_audit_consumer_reports_false(self):
        """问题池消费口：save 返回 False ⇒ approval_written=False（不得谎报 True）。"""
        from nucleus import audit_problem_pool_consumer as _apc
        _entry = {"file": "nucleus/_silent_except.py", "line": 1,
                  "method": "_noop", "issue_type": "silent_exception",
                  "severity": "低", "desc": "493.150 test",
                  "original_code": "def _noop():\n    return 1\n",
                  "modified_code": "def _noop():\n    return 2\n"}
        with mock.patch("nucleus.reasoning.PatchManager.PatchManager.save_pending_patch",
                        return_value=False):
            _rec = _apc._route_patch_candidate(_entry, None, 0.0)
        self.assertFalse(_rec.get("approval_written"), f"应报 False: {_rec.get('approval_written')}")

    # ---------- 刀2 ----------
    def test_04_read_json_no_resource_warning(self):
        from nucleus.evolution import effect_verify_health as _h
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            with tempfile.TemporaryDirectory() as _td:
                _p = os.path.join(_td, "x.json")
                with open(_p, "w", encoding="utf-8") as _f:
                    json.dump({"a": 1}, _f)
                self.assertEqual(_h._read_json(_p), {"a": 1})

    # ---------- 刀3 ----------
    def test_05_ghost_debounce_on(self):
        import config as _c
        self.assertIs(_c.M49390_GHOST_DEBOUNCE_ENABLED, True)

    # ---------- 刀4 ----------
    def test_06_migrate_idempotent(self):
        import migrate_task_ledger_legacy as _m
        with tempfile.TemporaryDirectory() as _td:
            _p = os.path.join(_td, "task_ledger.json")
            with open(_p, "w", encoding="utf-8") as _f:
                json.dump({"version": "old", "updated_at": "x",
                           "patches": [{"id": "a", "status": "activated"}]}, _f)
            _rc1 = _m.migrate(path=_p)
            self.assertEqual(_rc1, 0)
            with open(_p, encoding="utf-8") as _f:
                _after = json.load(_f)
            self.assertEqual(_after.get("tasks"), {})
            self.assertEqual(_after.get("version"), _m.NEW_VERSION)
            _baks = [x for x in os.listdir(_td) if ".bak_legacy_patches_" in x]
            self.assertEqual(len(_baks), 1, f"应恰 1 个归档: {_baks}")
            # 归档文件保留原 legacy 数据
            with open(os.path.join(_td, _baks[0]), encoding="utf-8") as _f:
                _old = json.load(_f)
            self.assertIn("patches", _old)
            # 第二次跑：幂等（exit 0 且不重复归档）
            _rc2 = _m.migrate(path=_p)
            self.assertEqual(_rc2, 0)
            _baks2 = [x for x in os.listdir(_td) if ".bak_legacy_patches_" in x]
            self.assertEqual(len(_baks2), 1, f"幂等失败，出现多个归档: {_baks2}")

    def test_07_migrate_rejects_unknown_shape(self):
        import migrate_task_ledger_legacy as _m
        with tempfile.TemporaryDirectory() as _td:
            _p = os.path.join(_td, "task_ledger.json")
            with open(_p, "w", encoding="utf-8") as _f:
                json.dump({"weird": 1}, _f)
            self.assertEqual(_m.migrate(path=_p), 4, "未知形态应拒绝迁移")


if __name__ == "__main__":
    unittest.main(verbosity=2)
