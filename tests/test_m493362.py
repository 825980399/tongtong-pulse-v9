# -*- coding: utf-8 -*-
import json, os, sys, pytest
from organs.identity.PulseSelfAwareness import PulseSelfAwareness
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import importlib.util
_spec = importlib.util.spec_from_file_location("approve_patch", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "approve_patch.py"))
ap = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(ap)


def test_a106_preset_star_locked():
    o = PulseSelfAwareness.__new__(PulseSelfAwareness)
    dims = {"closeness": 0.4, "trust": 0.6, "understanding": 0.35,
            "respect": 0.7, "shared_experience": 0.3, "emotional_bond": 0.2}
    assert o._infer_relation_type(dims, "partner", user_name="星轨") == "partner"
    dims_low = {"closeness": 0.1, "trust": 0.1, "understanding": 0.2,
                "respect": 0.1, "shared_experience": 0.0, "emotional_bond": 0.0}
    assert o._infer_relation_type(dims_low, "partner", user_name="星轨") == "partner"


def test_a106_nonpreset_growth_unaffected():
    o = PulseSelfAwareness.__new__(PulseSelfAwareness)
    dims = {"closeness": 0.1, "trust": 0.1, "understanding": 0.2,
            "respect": 0.1, "shared_experience": 0.0, "emotional_bond": 0.0}
    assert o._infer_relation_type(dims, "partner", user_name="测试路人") == "acquaintance"


def _fixture(tmp_path):
    d = tmp_path / "data" / "patches"; d.mkdir(parents=True)
    rows = [{"id": "patch_llm_1797267317_1d59", "file": "tests/test_x.py",
             "applied": False, "status": "verified",
             "modified_code": 'assert d["intent_to_l1"]["\\u81ea\\u6211"] == "\\u81ea\\u8ba4"'},
            {"id": "keep_1", "file": "organs/body/PulseHeart.py", "applied": False, "status": "verified"}]
    (d / "pending_patches.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (d / "approval_trace.jsonl").write_text("", encoding="utf-8")
    return tmp_path


def test_manual_channel_writes_trace_and_unescapes(tmp_path):
    root = _fixture(tmp_path)
    r = ap.approve(str(root), "patch_llm_1797267317_1d59", "星轨", "人工裁定可批")
    assert r["status"] == "approved"
    tr = [json.loads(l) for l in open(root / "data/patches/approval_trace.jsonl", encoding="utf-8")]
    assert len(tr) == 1 and tr[0]["approved"] is True and tr[0]["operator"] == "星轨" and tr[0]["reason"]
    assert "ts" in tr[0] and "\\u" not in tr[0].get("modified_code", "")
    rows = {x["id"]: x for x in json.load(open(root / "data/patches/pending_patches.json", encoding="utf-8"))}
    row = rows["patch_llm_1797267317_1d59"]
    assert row["applied"] is True and "\\u" not in row["modified_code"] and "自我" in row["modified_code"]
    assert rows["keep_1"]["applied"] is False


def test_manual_channel_rejects_bad_operator_and_missing(tmp_path):
    root = _fixture(tmp_path)
    with pytest.raises(ValueError):
        ap.approve(str(root), "patch_llm_1797267317_1d59", "坏人", "x")
    with pytest.raises(KeyError):
        ap.approve(str(root), "not_exist", "星轨", "x")
    assert (root / "data/patches/approval_trace.jsonl").read_text(encoding="utf-8") == ""
