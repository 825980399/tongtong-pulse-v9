# -*- coding: utf-8 -*-
"""★493.311 刀2：根文件进候选集（os.walk 扫不到，需逐个追加）。"""
from __future__ import annotations

import os

from organs.brain.PulseCodeLearner import PulseCodeLearner


def test_root_files_scanned(tmp_path):
    (tmp_path / "organs").mkdir()
    (tmp_path / "nucleus").mkdir()
    (tmp_path / "organs" / "x.py").write_text(
        "class X:\n    def foo(self):\n        \"\"\"doc\"\"\"\n        return 1\n",
        encoding="utf-8")
    (tmp_path / "main.py").write_text(
        "def bar():\n    \"\"\"doc\"\"\"\n    return 1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text("def cfg():\n    return 1\n", encoding="utf-8")
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    cands = l._m306_scan_candidates(str(tmp_path))
    roots = {os.path.basename(c["file_path"]) for c in cands}
    assert {"x.py", "main.py", "config.py"} <= roots
    assert sum(1 for c in cands if os.path.basename(c["file_path"]) in
               ("main.py", "config.py", "pulse_doctor.py")) == 2
