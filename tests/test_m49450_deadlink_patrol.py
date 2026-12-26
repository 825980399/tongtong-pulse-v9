# -*- coding: utf-8 -*-
"""493.450 GSB-4 死链巡检影子工具单测（纯夹具，不 import 生产模块）。"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "deadlink_patrol.py"
_SPEC = importlib.util.spec_from_file_location("deadlink_patrol_m49450", _TOOL)
DP = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(DP)


def _w(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _ledger() -> dict:
    return {
        "meta": {
            "schema_version": "493.447-gsb1-four-ledgers",
            "generated": "2026-12-26 08:34:06",
        },
        "events": {
            "event_consts": 5,
            "event_classes": 2,
            "dead_events": ["A.X", "B.Y"],
            "emit_zero_candidates": ["A.X", "B.Y", "A.Z"],
            "ref_zero_candidates": ["A.X", "B.Y", "A.W"],
            "emit_no_ref_events": ["A.W"],
            "ref_no_emit_events": ["A.Z"],
            "dead_by_class": {"A": 1, "B": 1},
        },
        "switches": {
            "total": 100,
            "true": 80,
            "false": 20,
            "dead_candidates": ["ENABLE_DEAD1", "ENABLE_DEAD2"],
            "switches": {
                "ENABLE_DEAD1": {"default": "True", "line": 10, "read_count": 0,
                                 "zero_read": True, "related_batch": None, "comment": ""},
                "ENABLE_DEAD2": {"default": "False", "line": 20, "read_count": 0,
                                 "zero_read": True, "related_batch": "493.446", "comment": "# x"},
                "ENABLE_ALIVE": {"default": "True", "line": 30, "read_count": 2,
                                 "zero_read": False, "comment": ""},
            },
            "d2_marks": [
                {"name": "QICA_D2", "line": 1, "category": "dead_switch",
                 "comment": "D2 死开关", "zero_read": True},
                {"name": "ENABLE_DEAD2", "line": 20, "category": "pending_implement",
                 "comment": "D2 待实装", "zero_read": True},
            ],
            "d2_dead_switches": ["QICA_D2"],
            "d2_pending_implement": ["ENABLE_DEAD2"],
        },
        "organs": {
            "file_count": 10,
            "counts_by_register": {
                "create_organ": 6, "dir:core": 2, "offline": 1, "unmapped": 1,
            },
            "registered_total": 8,
            "unregistered_total": 2,
            "organ_files": [
                {"rel": "organs/brain/PulseUnknown.py", "register": "unmapped"},
                {"rel": "organs/core/PulseInferenceEngine.py", "register": "offline"},
                {"rel": "organs/body/PulseHeart.py", "register": "create_organ"},
            ],
            "unregistered_files": [
                {"rel": "organs/brain/PulseUnknown.py", "file_key": "PulseUnknown",
                 "category": "pending_wiring", "reason": "待接线"},
                {"rel": "organs/core/PulseInferenceEngine.py", "file_key": "PulseInferenceEngine",
                 "category": "offline_blacklist", "reason": "离线黑名单"},
            ],
        },
        "data": {
            "dir_count": 3,
            "dirs": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
        },
        "modules": {"count": 12, "modules": [{"rel": "a"}, {"rel": "b"}]},
    }


def _doc(switch_total: int = 100, data_dirs_line: str = "| data 子目录 | 3 | 见 §六 |\n") -> str:
    return (
        "# 曈曈框架总台账 v3\n\n"
        "## 一、规模总览\n\n"
        "| 维度 | 数量 | 说明 |\n"
        "|---|---|---|\n"
        "| 器官文件 / 装配方式 | **10 文件** | 说明 |\n"
        f"| ENABLE_ 开关 | {switch_total}（True 80 / False 20） | 2 个零读取候选（tokenize 口径） |\n"
        "| 事件类型 | 5 常量 / 2 事件类 | 零发射 3（tokenize 口径）/ 死事件 2 |\n"
        "| 核心模块（organs/nucleus/functions） | 12 | 见 §七 |\n"
        f"{data_dirs_line}"
        "\n## 二、其它\n\n"
        "旧口径：零发射 999 个，开关 999 个（不应被误读为当前口径）。\n"
    )


def _setup(tmp_path: Path, switch_total: int = 100, data_dirs_line: str | None = None) -> tuple:
    root = tmp_path / "repo"
    ledger_path = _w(root / "data" / "reports" / "framework_ledger" / "ledger.json",
                     json.dumps(_ledger(), ensure_ascii=False, indent=2))
    line = "| data 子目录 | 3 | 见 §六 |\n" if data_dirs_line is None else data_dirs_line
    doc_path = _w(root / "docs" / "00_总索引" / "曈曈框架总台账_v1.md", _doc(switch_total, line))
    out_path = root / "data" / "reports" / "deadlink" / "patrol.json"
    return root, ledger_path, doc_path, out_path


def test_patrol_counts_and_categories_match_ledger(tmp_path):
    root, ledger_path, doc_path, out_path = _setup(tmp_path)
    before = (ledger_path.read_bytes(), doc_path.read_bytes())
    rc = DP.patrol(str(root), str(ledger_path), str(out_path))
    assert rc == 0
    assert out_path.is_file()
    # 只读边界：ledger/doc 不被改，且只新增 out 文件
    assert (ledger_path.read_bytes(), doc_path.read_bytes()) == before
    assert sorted(p.name for p in (root / "data" / "reports" / "deadlink").iterdir()) == ["patrol.json"]
    d = json.loads(out_path.read_text(encoding="utf-8"))
    assert d["schema_version"] == "493.450-gsb4-deadlink-patrol"
    assert d["ledger_generated"] == "2026-12-26 08:34:06"
    assert d["ledger_schema"] == "493.447-gsb1-four-ledgers"
    for key in ("generated", "counts", "categories", "warnings"):
        assert key in d
    assert d["warnings"] == []
    c = d["counts"]
    assert c["events"] == {
        "event_consts": 5, "event_classes": 2, "dead_events": 2,
        "emit_zero_candidates": 3, "ref_zero_candidates": 3,
        "emit_no_ref_events": 1, "ref_no_emit_events": 1,
    }
    assert c["switches"]["total"] == 100
    assert c["switches"]["dead_candidates"] == 2
    assert c["switches"]["d2_marks"] == 2
    assert c["switches"]["d2_dead_switch"] == 1
    assert c["switches"]["d2_pending_implement"] == 1
    assert c["organs"] == {
        "file_count": 10, "unmapped": 1, "offline": 1,
        "unregistered_total": 2, "registered_total": 8,
    }
    assert c["ledger_stale"] == {"items": 7, "stale_count": 0, "parse_failed": 0}
    cat = d["categories"]
    assert cat["events"]["dead_events"] == ["A.X", "B.Y"]
    assert cat["events"]["emit_zero_candidates"] == ["A.X", "B.Y", "A.Z"]
    assert cat["events"]["dead_by_class"] == {"A": 1, "B": 1}
    sw = cat["switches"]
    assert sw["dead_candidate_names"] == ["ENABLE_DEAD1", "ENABLE_DEAD2"]
    assert [(x["name"], x["default"], x["line"]) for x in sw["dead_candidates"]] == [
        ("ENABLE_DEAD1", "True", 10), ("ENABLE_DEAD2", "False", 20),
    ]
    assert sw["dead_candidates"][1]["related_batch"] == "493.446"
    assert sw["d2_dead_switch"] == ["QICA_D2"]
    assert sw["d2_pending_implement"] == ["ENABLE_DEAD2"]
    assert len(sw["d2_marks"]) == 2
    org = cat["organs"]
    assert org["unmapped_files"] == ["organs/brain/PulseUnknown.py"]
    assert org["offline_files"] == ["organs/core/PulseInferenceEngine.py"]
    assert org["unregistered_total"] == 2
    assert org["unregistered_categories"] == {"offline_blacklist": 1, "pending_wiring": 1}
    stale = cat["ledger_stale"]
    assert stale["stale_count"] == 0 and stale["parse_failed_count"] == 0
    assert [it["name"] for it in stale["items"]] == [
        "switches_total", "event_consts", "events_zero_emit",
        "switches_zero_read", "organ_files", "data_dirs", "modules_total",
    ]
    for it in stale["items"]:
        assert it["stale"] is False and it["doc_value"] == it["measured"]
        assert it["delta_pct"] == 0.0


def test_stale_detection_tampered_and_threshold(tmp_path):
    # 篡改开关总数 100→400（偏差 300% >10%）→ stale=True 并给出三项字段
    root, ledger_path, doc_path, out_path = _setup(tmp_path / "t1", switch_total=400)
    assert DP.patrol(str(root), str(ledger_path), str(out_path)) == 0
    d = json.loads(out_path.read_text(encoding="utf-8"))
    stale = d["categories"]["ledger_stale"]
    assert stale["stale_count"] == 1
    assert stale["stale_items"] == ["switches_total"]
    items = {it["name"]: it for it in stale["items"]}
    it = items["switches_total"]
    assert it["doc_value"] == 400 and it["measured"] == 100
    assert it["delta_pct"] == 300.0 and it["stale"] is True and it["parse_failed"] is False
    assert all(not x["stale"] for k, x in items.items() if k != "switches_total")
    # 阈值边界：+9% 不 stale；+12% stale
    for total, expect in ((109, False), (112, True)):
        r2, lp2, _dp2, op2 = _setup(tmp_path / f"b{total}", switch_total=total)
        assert DP.patrol(str(r2), str(lp2), str(op2)) == 0
        d2 = json.loads(op2.read_text(encoding="utf-8"))
        it2 = {x["name"]: x for x in d2["categories"]["ledger_stale"]["items"]}["switches_total"]
        assert it2["stale"] is expect
        assert d2["categories"]["ledger_stale"]["stale_count"] == (1 if expect else 0)


def test_doc_within_tolerance_no_false_stale(tmp_path):
    # 偏差 5%（105 vs 100）≤10%：不误报 stale
    root, ledger_path, _doc_path, out_path = _setup(tmp_path, switch_total=105)
    assert DP.patrol(str(root), str(ledger_path), str(out_path)) == 0
    d = json.loads(out_path.read_text(encoding="utf-8"))
    stale = d["categories"]["ledger_stale"]
    it = {x["name"]: x for x in stale["items"]}["switches_total"]
    assert it["doc_value"] == 105 and it["measured"] == 100
    assert it["delta_pct"] == 5.0 and it["stale"] is False
    assert stale["stale_count"] == 0
    assert d["warnings"] == []


def test_missing_and_bad_ledger_friendly_nonzero(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    out_path = root / "data" / "reports" / "deadlink" / "patrol.json"
    _w(root / "docs" / "00_总索引" / "曈曈框架总台账_v1.md", _doc())
    monkeypatch.setattr("sys.argv", [str(_TOOL), "--root", str(root)])
    rc = DP.main()
    err = capsys.readouterr().err
    assert rc != 0
    assert "先跑" in err and "framework_ledger.py" in err
    assert "Traceback" not in err
    assert not out_path.exists()
    # 坏 JSON
    bad = _w(root / "data" / "reports" / "framework_ledger" / "ledger.json", "{bad json")
    monkeypatch.setattr("sys.argv", [str(_TOOL), "--root", str(root), "--out", str(out_path)])
    rc2 = DP.main()
    err2 = capsys.readouterr().err
    assert rc2 != 0
    assert "先跑" in err2 and "framework_ledger.py" in err2 and "Traceback" not in err2
    assert not out_path.exists()
    assert bad.read_text(encoding="utf-8") == "{bad json"


def test_parse_failed_warns_not_silent(tmp_path):
    # 总台账删掉 data 子目录行 → 该指标 parse_failed，记 warning，不静默跳过
    root, ledger_path, doc_path, out_path = _setup(tmp_path, data_dirs_line="")
    assert DP.patrol(str(root), str(ledger_path), str(out_path)) == 0
    d = json.loads(out_path.read_text(encoding="utf-8"))
    stale = d["categories"]["ledger_stale"]
    it = {x["name"]: x for x in stale["items"]}["data_dirs"]
    assert it["parse_failed"] is True
    assert it["doc_value"] is None and it["delta_pct"] is None and it["stale"] is False
    assert stale["parse_failed_count"] == 1
    assert stale["parse_failed_items"] == ["data_dirs"]
    assert "parse_failed:data_dirs" in d["warnings"]
    assert d["counts"]["ledger_stale"]["parse_failed"] == 1
    assert d["counts"]["ledger_stale"]["items"] == 7


def test_tool_standalone_readonly_style():
    src = _TOOL.read_text(encoding="utf-8")
    tree = ast.parse(src)
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".", 1)[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    assert roots <= {"__future__", "argparse", "json", "os", "re", "sys", "time"}
    assert roots.isdisjoint({"config", "nucleus", "organs", "functions", "main", "tools"})
    assert re.search(r"^\s*print\(", src, re.M) is None
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            has_log = any(
                isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "_log"
                for x in ast.walk(node)
            )
            assert has_log, f"except at line {node.lineno} 缺少 _log"
    raw = _TOOL.read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n")
    assert DP.SCHEMA_VERSION == "493.450-gsb4-deadlink-patrol"
    assert DP.STALE_THRESHOLD_PCT == 10.0
