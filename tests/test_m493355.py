# -*- coding: utf-8 -*-
import json, os
import pytest
from nucleus.evolution.patch_risk_downgrade import can_downgrade_patch, _is_test_file
from organs.brain.PulseSemanticComprehension import PulseSemanticComprehension as P
import nucleus.audit_problem_pool as apool

ORIG = '''def test_real_load(tmp_path):
    p = tmp_path / "data.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    assert json.load(open(p, encoding="utf-8"))["a"] == 1
'''
WITH = '''def test_real_load(tmp_path):
    p = tmp_path / "data.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    assert d["a"] == 1
'''


def test_j1_a122_files_override_attack():
    p = {"file": "tests/a.py", "files": ["organs/body/PulseHeart.py"],
         "original_code": ORIG, "modified_code": WITH}
    ok, why = can_downgrade_patch(p)
    assert ok is False and "PulseHeart.py" in why


def test_j2_a123_path_traversal():
    for bad in ("../tests/x.py", "../../tests/x.py"):
        assert _is_test_file(bad) is False
    assert _is_test_file("./tests/x.py") is True
    assert _is_test_file("tests_old/x.py") is False


def test_j3_assert_changed_outside():
    mod = WITH.replace('d["a"] == 1', 'd["a"] == 2')
    assert can_downgrade_patch({"file": "tests/x.py", "original_code": ORIG, "modified_code": mod})[0] is False


def test_j4_assert_deleted():
    mod = WITH.replace('    assert d["a"] == 1\n', '')
    assert can_downgrade_patch({"file": "tests/x.py", "original_code": ORIG, "modified_code": mod})[0] is False


def test_j5_second_stmt_in_with():
    mod = WITH.replace('        d = json.load(f)\n', '        d = json.load(f)\n        evil = 1\n')
    assert can_downgrade_patch({"file": "tests/x.py", "original_code": ORIG, "modified_code": mod})[0] is False


def test_j6_syntax_error():
    ok, why = can_downgrade_patch({"file": "tests/x.py", "original_code": ORIG,
                                   "modified_code": WITH + "\ndef broken(:\n"})
    assert ok is False and why.startswith("syntax_error")


def test_j7_encoding_changed():
    mod = WITH.replace('encoding="utf-8"', 'encoding="gbk"')
    ok, why = can_downgrade_patch({"file": "tests/x.py", "original_code": ORIG, "modified_code": mod})
    assert ok is False and why == "string_token_changed"


def test_j8_original_has_with():
    ok, why = can_downgrade_patch({"file": "tests/x.py", "original_code": WITH, "modified_code": WITH})
    assert ok is False and why == "original_has_with"


def test_a79_self_eval_guard():
    assert P._m355_is_self_eval("你能不能感受到自己的变化？") is True
    assert P._m355_is_self_eval("评价一下你自己的回答") is True
    assert P._m355_is_self_eval("你现在感觉如何") is False


def test_a66_load_normalizes_file(tmp_path):
    snap = tmp_path / "snap.json"
    _abs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nucleus", "x.py")
    snap.write_text(json.dumps({"generated_at": 1, "entries": [
        {"dedup_key": "k1", "file": _abs, "file_raw": _abs},
        {"dedup_key": "k2", "file": "nucleus/ok.py"},
    ]}), encoding="utf-8")
    r = apool.read_snapshot(str(snap))
    assert r["state"] == "ok" and len(r["entries"]) == 2
    assert not r["entries"][0]["file"].startswith("D:////")
    assert r["entries"][0]["file_raw"] == _abs
