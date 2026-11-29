# -*- coding: utf-8 -*-
"""★493.153 刀2/刀3 单测。

刀2：save→approve 同 id 契约
  - 结构缺陷补丁（无 def）⇒ save 必须返回 **False**（旧实现返回 True 但条目被作废移走）
  - 正常补丁 ⇒ save True 且 pending 有该 id，approve 成功（不再 not_found）
刀3：77 条归档口径
  - select() 命中 77 / 4 个 dedup_key（47/22/7/1）
  - dry-run 不写盘
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_XR = os.path.join(_ROOT, "tools", "xingrui")
for _p in (_ROOT, _XR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nucleus.reasoning.PatchManager import PatchManager


class TestM493153SaveApproveContract(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.mkdtemp()
        self._pf = os.path.join(self._td, "pending.json")
        with open(self._pf, "w", encoding="utf-8") as _f:
            _f.write("[]")
        self._pm = PatchManager(_ROOT)
        self._pm._pending_file = self._pf

    def test_01_struct_defect_returns_false(self):
        """无 def 的片段会被 284刀5 作废 ⇒ save 必须返 False（刀2 A）。"""
        _bad = {"id": "t153_bad", "file": "nucleus/_silent_except.py",
                "method": "_noop", "issue_type": "silent_exception",
                "original": "x=1", "modified": "y=2",
                "diff_summary": "bad", "risk_level": "低",
                "trust_score": 60, "repair_source": "local_rule"}
        self.assertFalse(self._pm.save_pending_patch(_bad),
                         "被收敛清理的补丁不得返回 True")
        _ids = [x.get("id") for x in self._pm._load_patch_list(self._pf)]
        self.assertNotIn("t153_bad", _ids)

    def test_02_good_patch_save_then_approve(self):
        """正常补丁：save True → pending 有 → approve 成功（不 not_found）。"""
        _good = {"id": "t153_good", "file": "nucleus/_silent_except.py",
                 "method": "silent_exc", "issue_type": "silent_exception",
                 "original_code": "def silent_exc(e, where=None):\n    pass\n",
                 "modified_code": "def silent_exc(e, where=None):\n    pass  # probe\n",
                 "diff_summary": "good", "risk_level": "低",
                 "trust_score": 60, "repair_source": "local_rule"}
        self.assertTrue(self._pm.save_pending_patch(_good))
        _ids = [x.get("id") for x in self._pm._load_patch_list(self._pf)]
        self.assertIn("t153_good", _ids)
        _r = self._pm.approve_patch_by_id("t153_good", by="auto:bridge",
                                          reason="493.153 契约测试")
        self.assertTrue(_r.get("ok"), f"approve 应成功: {_r}")
        self.assertFalse(_r.get("not_found"), "不应再 not_found")


class TestM493153ArchiveSelect(unittest.TestCase):
    def test_03_select_hits_77(self):
        import archive_status_write_legacy as _a
        _rows = _a.select()
        self.assertEqual(len(_rows), 77, f"应命中 77，实际 {len(_rows)}")
        _by = {}
        for _r in _rows:
            _by[_r["_dedup_key"]] = _by.get(_r["_dedup_key"], 0) + 1
        self.assertEqual(_by, {"a35b011c58db656b": 47, "a64a2193b57e28f2": 22,
                               "3d421b047fcafe18": 7, "be64e7df3aae55dd": 1})

    def test_04_only_apply_and_not_applied(self):
        import archive_status_write_legacy as _a
        for _r in _a.select():
            self.assertEqual(_r.get("verdict"), "apply")
            self.assertIs(_r.get("applied"), False)

    def test_05_dry_run_writes_nothing(self):
        import archive_status_write_legacy as _a
        with tempfile.TemporaryDirectory() as _td:
            _target = os.path.join(_td, "arch.jsonl")
            with mock.patch.object(_a, "_ARCHIVE", _target), \
                    mock.patch.object(_a, "_ARCHIVE_DIR", _td):
                self.assertEqual(_a.main([]), 0)
            self.assertFalse(os.path.exists(_target), "dry-run 不得写文件")

    def test_06_apply_is_idempotent(self):
        import archive_status_write_legacy as _a
        with tempfile.TemporaryDirectory() as _td:
            _target = os.path.join(_td, "arch.jsonl")
            with mock.patch.object(_a, "_ARCHIVE", _target), \
                    mock.patch.object(_a, "_ARCHIVE_DIR", _td):
                self.assertEqual(_a.main(["--apply"]), 0)
                _n1 = sum(1 for _ in open(_target, encoding="utf-8"))
                self.assertEqual(_n1, 77, f"应写 77 行，实际 {_n1}")
                self.assertEqual(_a.main(["--apply"]), 0)   # 再跑
                _n2 = sum(1 for _ in open(_target, encoding="utf-8"))
                self.assertEqual(_n2, 77, f"幂等失败，二次后 {_n2} 行")


if __name__ == "__main__":
    unittest.main(verbosity=2)
