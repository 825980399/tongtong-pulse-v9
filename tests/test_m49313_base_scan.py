# -*- coding: utf-8 -*-
"""★493.313：base/ 纳入候选集（骨架基类），缺 base 目录不得崩。"""
from __future__ import annotations

import os

from organs.brain.PulseCodeLearner import PulseCodeLearner

_SRC = '''class C:
    def m(self):
        """doc"""
        return 1
'''


def _l():
    l = PulseCodeLearner.__new__(PulseCodeLearner)
    l._log = lambda *a, **k: None
    return l


def test_base_scanned(tmp_path):
    for d in ("organs", "nucleus", "base"):
        (tmp_path / d).mkdir()
        (tmp_path / d / f"{d}_x.py").write_text(_SRC, encoding="utf-8")
    cands = _l()._m306_scan_candidates(str(tmp_path))
    files = {os.path.basename(c["file_path"]) for c in cands}
    assert {"organs_x.py", "nucleus_x.py", "base_x.py"} <= files


def test_missing_base_does_not_crash(tmp_path):
    for d in ("organs", "nucleus"):
        (tmp_path / d).mkdir()
        (tmp_path / d / f"{d}_x.py").write_text(_SRC, encoding="utf-8")
    cands = _l()._m306_scan_candidates(str(tmp_path))
    files = {os.path.basename(c["file_path"]) for c in cands}
    assert {"organs_x.py", "nucleus_x.py"} <= files
