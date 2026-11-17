# -*- coding: utf-8 -*-
"""484 试验批门控：pre_commit_selfcheck 清 shim 后趋势门禁必须仍可运行。

背景（482-B1 遗留交接项）：tools/pre_commit_selfcheck.py 为清 IDE/CLI 的
sitecustomize shim 而主动剥掉 PYTHONPATH/PYTHONHOME/PYTHONSTARTUP（有意设计，
不得整段删除）；但 `python tools/check_code_issue_trend_302.py` 的
sys.path[0] 是 tools/，趋势门禁 `from nucleus.self_inspector import ...`
需要仓库根在 sys.path ⇒ 附项稳定假红（exit 2 / ModuleNotFoundError）。

修复约定（最小改动）：剥 shim 变量后覆写 `ENV['PYTHONPATH'] = ROOT`
（覆写不继承，不会把 shim 路径带回来）。本文件三条门控在修复前必红
（先红证据见 484 试验批结果报告 F 节），修复后全绿。
"""
import importlib.util
import os
import subprocess
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SELF = os.path.join(_ROOT, "tools", "pre_commit_selfcheck.py")
_TREND = os.path.join(_ROOT, "tools", "check_code_issue_trend_302.py")

_spec = importlib.util.spec_from_file_location("_m484b_selfcheck_mod", _SELF)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)  # 模块级会 os.chdir(ROOT)，本文件独立进程运行


class TestSelfcheckTrendEnv(unittest.TestCase):
    def test_01_env_keeps_repo_root_on_pythonpath(self):
        """剥 shim 后 ENV 必须把仓库根放回 PYTHONPATH（修复前：无此键 ⇒ 红）。"""
        self.assertEqual(os.path.normcase(os.path.normpath(_mod.ENV.get("PYTHONPATH") or "")),
                         os.path.normcase(_ROOT),
                         "pre_commit_selfcheck.ENV 缺 PYTHONPATH=ROOT ⇒ 趋势门禁子进程找不到 nucleus")

    def test_02_shim_vars_still_cleared(self):
        """清 shim 的原设计必须保持：PYTHONHOME/PYTHONSTARTUP 剥除 + NOUSERSITE。"""
        self.assertNotIn("PYTHONHOME", _mod.ENV)
        self.assertNotIn("PYTHONSTARTUP", _mod.ENV)
        self.assertEqual(_mod.ENV.get("PYTHONNOUSERSITE"), "1")

    def test_03_trend_gate_passes_in_selfcheck_env(self):
        """用 selfcheck 同款 ENV 跑趋势门禁，退出码必须为 0（修复前：2 ⇒ 红）。"""
        r = subprocess.run(
            [sys.executable, _TREND, "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=_mod.ENV, cwd=_ROOT, timeout=900)
        self.assertEqual(
            r.returncode, 0,
            "selfcheck ENV 下趋势门禁失败（rc=%d）：%s"
            % (r.returncode, ((r.stdout or "") + (r.stderr or ""))[-300:]))


if __name__ == "__main__":
    unittest.main()
