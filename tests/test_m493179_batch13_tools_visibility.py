# -*- coding: utf-8 -*-
"""★493.179：tools 侧非 CI 40 条静默可见化 + 12 文件 import 引导（4 条验证）。

本批特殊性：脚本不在包内 ⇒ 需 sys.path 引导模板才能 import nucleus._silent_except。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_SEL = os.path.join(_ROOT, "data", "reports", "m493179_sel.json")
_TPL_FILES = [
    "tools/audit/criteria_hardcode_scan.py",
    "tools/check_config_unused_keys.py",
    "tools/classify_unverifiable_300.py",
    "tools/count_match_frequency.py",
    "tools/measure_baseline.py",
    "tools/pytest_shard.py",
    "tools/scan_config_access.py",
    "tools/scan_except_pass.py",
    "tools/scan_main_blocks.py",
    "tools/scan_style_phantoms.py",
]
_DIRECT_FILES = [
    "tools/dedup_patch_history.py",
    "tools/m493105_outbound_gate_reconcile.py",
]


def _read(rel):
    with open(os.path.join(_ROOT, rel.replace("/", os.sep)), encoding="utf-8") as fh:
        return fh.read()


class TestM493179Batch13ToolsVisibility(unittest.TestCase):
    def test_01_all_40_where_present(self):
        """40 条 where 字面量必须逐条出现在源文件里。"""
        rows = json.load(open(_SEL, encoding="utf-8"))
        self.assertEqual(len(rows), 40)
        miss = []
        for r in rows:
            seg = 'where="%s"' % r["where"]
            if seg not in _read(r["path"]):
                miss.append(r["where"])
        self.assertEqual(miss, [], "缺 where 字面量: %s" % miss)

    def test_02_all_12_files_have_bootstrap(self):
        """10 个模板文件须有向上查找模板；2 个已铺垫文件须有 import。"""
        bad = []
        for p in _TPL_FILES:
            src = _read(p)
            if '"_silent_except.py"' not in src or "from nucleus._silent_except import silent_exc" not in src:
                bad.append(p)
        for p in _DIRECT_FILES:
            if "from nucleus._silent_except import silent_exc" not in _read(p):
                bad.append(p)
        self.assertEqual(bad, [], "缺引导模板: %s" % bad)

    def test_03_representative_scripts_help_ok(self):
        """3 个代表脚本 --help 必须返回 0（证明 import 引导在真实运行时生效）。"""
        for p in ("tools/scan_except_pass.py", "tools/scan_main_blocks.py", "tools/measure_baseline.py"):
            r = subprocess.run([sys.executable, os.path.join(_ROOT, p.replace("/", os.sep)), "--help"],
                               cwd=_ROOT, capture_output=True, text=True, timeout=90)
            self.assertEqual(r.returncode, 0, "%s --help rc=%s\n%s" % (p, r.returncode, r.stderr[-500:]))

    def test_04_silent_exc_callable(self):
        """silent_exc 对真实异常可调用且不抛。"""
        from nucleus._silent_except import silent_exc
        silent_exc(ValueError("m493179 probe"), where="tests/test_m493179::probe.0", level="debug")


if __name__ == "__main__":
    unittest.main()
