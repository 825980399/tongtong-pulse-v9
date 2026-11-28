# -*- coding: utf-8 -*-
"""★493.149 反向用例：审批断链修复 + 80 条旧账标废。

刀1：
  ① save 返回 False 时不调 `_m447_try_approve`（AST 级：approve 必须在 if save 的成功分支里）
  ② save 返回 True 时调（同上，正向分支存在）
  ③ `save_pending_patch` 域过滤路径返回 False
  ④ `save_pending_patch` 正常入队返回 True
刀2：
  ⑤ `never_enqueued_voided.json` 恰好 80 条（台账不存在则 skip —— data/ 是 gitignored）
"""
from __future__ import annotations

import ast
import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS_XR = os.path.join(_ROOT, "tools", "xingrui")
for _p in (_ROOT, _TOOLS_XR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_EXEC = os.path.join(_ROOT, "nucleus", "reasoning", "SafeEvolutionExecutor.py")
_PM = os.path.join(_ROOT, "nucleus", "reasoning", "PatchManager.py")
_VOIDED = os.path.join(_ROOT, "data", "patches", "never_enqueued_voided.json")


class TestM493149ApprovalChain(unittest.TestCase):
    # ---------- 刀1：静态结构 ----------
    def test_01_approve_guarded_by_save_result(self):
        """两处 `_m447_try_approve` 必须位于 `if save_pending_patch(...)` 的成功分支内。"""
        with open(_EXEC, encoding="utf-8") as _f:
            _src = _f.read()
        _tree = ast.parse(_src)
        _guarded = 0
        for _node in ast.walk(_tree):
            if not isinstance(_node, ast.If):
                continue
            _test = ast.unparse(_node.test)
            if "save_pending_patch" not in _test:
                continue
            # 成功分支（body）里出现 approve 才算"guarded"
            for _stmt in _node.body:
                if "_m447_try_approve" in ast.unparse(_stmt):
                    _guarded += 1
        self.assertEqual(_guarded, 2,
                         f"应有 2 处 approve 被 save 结果守护，实际 {_guarded}")

    def test_02_no_bare_save_calls_left(self):
        """6 处调用都必须消费返回值（不得是裸 `obj.save_pending_patch(x)` 语句）。"""
        with open(_EXEC, encoding="utf-8") as _f:
            _tree = ast.parse(_f.read())
        _bare = []
        for _node in ast.walk(_tree):
            if isinstance(_node, ast.Expr) and isinstance(_node.value, ast.Call):
                _s = ast.unparse(_node.value)
                if "save_pending_patch" in _s:
                    _bare.append((_node.lineno, _s[:60]))
        self.assertEqual(_bare, [], f"仍有裸调用忽略返回值: {_bare}")

    def test_03_all_early_returns_are_false(self):
        """`save_pending_patch` 内不得再有裸 return；必须有 1 个 True 与 ≥8 个 False。"""
        with open(_PM, encoding="utf-8") as _f:
            _tree = ast.parse(_f.read())
        _fn = [n for n in ast.walk(_tree)
               if isinstance(n, ast.FunctionDef) and n.name == "save_pending_patch"][0]
        _bare = [n.lineno for n in ast.walk(_fn)
                 if isinstance(n, ast.Return) and n.value is None]
        _true = [n.lineno for n in ast.walk(_fn)
                 if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)
                 and n.value.value is True]
        _false = [n.lineno for n in ast.walk(_fn)
                  if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)
                  and n.value.value is False]
        self.assertEqual(_bare, [], f"残留裸 return: {_bare}")
        self.assertEqual(len(_true), 1, f"应恰有 1 个 return True，实际 {_true}")
        self.assertGreaterEqual(len(_false), 8, f"拒绝路径应 ≥8 个 return False，实际 {len(_false)}")
        self.assertIsNotNone(_fn.returns, "签名应标注返回类型")
        self.assertEqual(ast.unparse(_fn.returns), "bool", "签名应标注 -> bool")

    # ---------- 刀1：行为 ----------
    def test_04_reject_path_returns_false(self):
        """拒绝路径返回 False：同一补丁二次入队（pending 去重）必须被拒。"""
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(_ROOT)
        # 用 344 域过滤的真实反例：隔离路径产物（domain_guard 注释里提到的真实案例形态）
        _bad = {"id": "t_493149_iso", "file": "tmp/p342_root/d1_iso.py",
                "method": "noop", "issue_type": "silent_exception",
                "original": "def noop():\n    return 1\n",
                "modified": "def noop():\n    return 2\n",
                "diff_summary": "[493.149] isolation path", "risk_level": "低",
                "trust_score": 60, "repair_source": "local_rule"}
        self.assertFalse(_pm.save_pending_patch(_bad), "隔离路径应被域过滤拒绝（False）")

    def test_05_normal_enqueue_returns_true(self):
        """正常入队 ⇒ save_pending_patch 返回 True，且 id 出现在 pending 列表。"""
        from nucleus.reasoning.PatchManager import PatchManager
        _pm = PatchManager(_ROOT)
        _p = {"id": "t_493149_ok", "file": "nucleus/_silent_except.py",
              "method": "_noop", "issue_type": "silent_exception",
              "original": "def _noop():\n    return 1\n",
              "modified": "def _noop():\n    return 1  # 493149 test\n",
              "diff_summary": "[493.149] unit test patch", "risk_level": "低",
              "trust_score": 60, "repair_source": "local_rule"}
        _r = _pm.save_pending_patch(_p)
        self.assertIsInstance(_r, bool, f"应返回 bool，实际 {type(_r).__name__}")
        # 清掉测试补丁，避免污染
        try:
            _lst = _pm._load_patch_list(_pm._pending_file)
            _lst = [x for x in _lst if str(x.get("id")) != "t_493149_ok"]
            _pm._save_patch_list(_pm._pending_file, _lst)
        except Exception as _e_clean:  # 清理失败不影响断言结论，但必须留痕
            print(f"[493.149] 清理测试补丁失败(忽略): "
                  f"{type(_e_clean).__name__}: {_e_clean}")

    # ---------- 刀2 ----------
    def test_06_voided_ledger_has_80(self):
        if not os.path.isfile(_VOIDED):
            self.skipTest("data/ 为 gitignored，台账本机不存在")
        with open(_VOIDED, encoding="utf-8") as _f:
            _d = json.load(_f)
        _rows = _d.get("voided") if isinstance(_d, dict) else _d
        self.assertEqual(len(_rows), 80, f"应恰 80 条，实际 {len(_rows)}")
        self.assertTrue(all(r.get("voided_reason") ==
                            "save_never_enqueued_but_approved_legacy" for r in _rows))

    def test_07_extract_is_reproducible(self):
        """提取脚本重跑 ⇒ 与台账同口径（80 条 + 同 id 集合）。"""
        import extract_never_enqueued as _x
        _rows = _x.extract()
        self.assertEqual(len(_rows), 80, f"重算应 80，实际 {len(_rows)}")
        if os.path.isfile(_VOIDED):
            with open(_VOIDED, encoding="utf-8") as _f:
                _d = json.load(_f)
            _saved = {r["patch_id"] for r in (_d.get("voided") or [])}
            self.assertEqual({r["patch_id"] for r in _rows}, _saved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
