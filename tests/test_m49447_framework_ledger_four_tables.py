# -*- coding: utf-8 -*-
"""493.447 GSB-1：机器账四表（framework_ledger 扩展）单测——纯夹具/mock，不 import 生产模块。"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "framework_ledger.py"
_SPEC = importlib.util.spec_from_file_location("framework_ledger_49447", _TOOL)
FL = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(FL)


def _w(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def _organs_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _w(root, "main.py", (
        "class Framework:\n"
        "    def _init_organs(self):\n"
        "        self.foo = self._create_organ(PulseFoo, \"测试器官\")\n"
        "        self.organ_loader.load_organs_from_dir(\"core\")\n"
    ))
    _w(root, "organs/brain/PulseFoo.py", (
        '"""PulseFoo —— 测试器官\n\n职责: 负责测试职责一句话。\n"""\n'
        "class PulseFoo:\n"
        "    def on_pulse(self, event_type):\n"
        "        if event_type == SystemEvent.BOOT:\n"
        "            return None\n"
        "    def go(self):\n"
        "        self._emit(Event.SEARCH_TERMINATED, {})\n"
    ))
    _w(root, "organs/brain/PulseExpression.py", '"""表达器"""\nclass PulseExpression:\n    pass\n')
    _w(root, "organs/brain/pulse_inner_world_x.py", '"""Mixin"""\nclass MixinX:\n    pass\n')
    _w(root, "organs/brain/PulseUnknown.py", '"""未知组件"""\nclass PulseUnknown:\n    pass\n')
    _w(root, "organs/core/PulseBar.py", '"""动态装配器官\n职责: 动态目录器官职责。\n"""\nclass PulseBar:\n    pass\n')
    _w(root, "organs/core/PulseInferenceEngine.py", (
        '"""离线器官"""\nclass PulseInferenceCache:\n    pass\n'
    ))
    _w(root, "organs/senses/visual_engines/haar_engine.py", '"""视觉引擎"""\nclass HaarEngine:\n    pass\n')
    _w(root, "nucleus/const.py", (
        "class SystemEvent:\n"
        "    BOOT = \"sys.boot\"\n"
        "    STOP = \"sys.stop\"\n"
        "class Event:\n"
        "    SEARCH_TERMINATED = \"search.terminated\"\n"
        "    NEVER = \"never\"\n"
    ))
    return root


def test_organ_table_register_reason_docstring_events(tmp_path):
    root = _organs_root(tmp_path)
    o = FL.scan_organs(str(root))
    by_rel = {f["rel"]: f for f in o["organ_files"]}
    assert o["file_count"] == 7
    assert by_rel["organs/brain/PulseFoo.py"]["register"] == "create_organ"
    inst = by_rel["organs/brain/PulseFoo.py"]["main_register"]["instances"]
    assert inst and inst[0]["var"] == "foo" and inst[0]["name"] == "测试器官"
    assert "测试职责一句话" in by_rel["organs/brain/PulseFoo.py"]["docstring"]
    assert "SystemEvent.BOOT" in by_rel["organs/brain/PulseFoo.py"]["subscribes"]
    assert "Event.SEARCH_TERMINATED" in by_rel["organs/brain/PulseFoo.py"]["emits"]
    assert by_rel["organs/core/PulseBar.py"]["register"] == "dir:core"
    assert by_rel["organs/core/PulseBar.py"]["main_register"]["via"].startswith("load_organs_from_dir")
    assert by_rel["organs/core/PulseInferenceEngine.py"]["register"] == "offline"
    assert by_rel["organs/senses/visual_engines/haar_engine.py"]["register"] == "unmapped"
    # 每个未独立注册文件必有非空判定（类别 + 理由）
    unreg = o["unregistered_files"]
    assert o["unregistered_total"] == len(unreg) == 5
    for u in unreg:
        assert u["category"] and u["reason"]
    cats = {u["rel"]: u["category"] for u in unreg}
    assert cats["organs/core/PulseInferenceEngine.py"] == "offline_blacklist"
    assert cats["organs/brain/PulseExpression.py"] == "support_component"
    assert cats["organs/brain/pulse_inner_world_x.py"] == "support_component_mixin"
    assert cats["organs/senses/visual_engines/haar_engine.py"] == "visual_engine"
    assert cats["organs/brain/PulseUnknown.py"] == "pending_wiring"
    # 41/31 旧口径对照字段存在且带机器快照
    assert o["legacy_claim_reconciliation"]["claim"]["unregistered"] == 31
    assert o["registered_total"] == 2


def test_event_matrix_dead_events_and_alias(tmp_path):
    root = tmp_path / "repo"
    _w(root, "nucleus/const.py", (
        "class SystemEvent:\n"
        "    BOOT = \"sys.boot\"\n"
        "    STOP = \"sys.stop\"\n"
        "class Event:\n"
        "    SEARCH_TERMINATED = \"search.terminated\"\n"
        "    ALIAS_EMIT = \"a.e\"\n"
        "    NEVER = \"never\"\n"
    ))
    _w(root, "organs/x.py", (
        "from nucleus.const import Event as _EV\n"
        "from nucleus.const import SystemEvent as _SE\n"
        "def on_pulse(event_type):\n"
        "    if event_type == SystemEvent.BOOT:\n"
        "        return None\n"
        "    if event_type == _SE.STOP:\n"
        "        return None\n"
        "def go(self):\n"
        "    self._emit(Event.SEARCH_TERMINATED, {})\n"
        "    self._emit(_EV.ALIAS_EMIT, {})\n"
        "    # _emit(Event.NEVER, {}) 仅在注释里，不算发射\n"
        "    doc = \"_emit(Event.NEVER, {})\"\n"
    ))
    e = FL.scan_events(str(root))
    m = e["matrix"]
    assert m["SystemEvent.BOOT"]["emit_count"] == 0 and m["SystemEvent.BOOT"]["ref_count"] == 1
    assert m["SystemEvent.STOP"]["emit_count"] == 0 and m["SystemEvent.STOP"]["ref_count"] == 1
    assert m["Event.SEARCH_TERMINATED"]["emit_count"] == 1 and m["Event.SEARCH_TERMINATED"]["ref_count"] == 0
    assert m["Event.ALIAS_EMIT"]["emit_count"] == 1
    assert m["Event.NEVER"]["emit_count"] == 0 and m["Event.NEVER"]["ref_count"] == 0
    assert e["dead_events"] == ["Event.NEVER"]
    assert "Event.NEVER" in e["emit_zero_candidates"]
    assert "Event.SEARCH_TERMINATED" in e["emit_no_ref_events"]
    assert "SystemEvent.BOOT" in e["ref_no_emit_events"]
    assert set(e["ref_zero_candidates"]) == {"Event.SEARCH_TERMINATED", "Event.ALIAS_EMIT", "Event.NEVER"}


def test_switch_table_zero_read_d2_mark_and_batch(tmp_path):
    root = tmp_path / "repo"
    _w(root, "config.py", (
        "ENABLE_ALIVE = True   # ★493.446 测试开关\n"
        "# ★493.445 测试批次\n"
        "ENABLE_DYNAMIC = False\n"
        "ENABLE_COMMENT_ONLY = True\n"
        "ENABLE_DEAD = False\n"
        "QICA_USE_TUNED_WEIGHTS = False          # D2归档[L398] 生产 0 引用（仅 tools/ci 门禁表引用）⇒ **死开关**，勿误开\n"
        "STOMACH_USE_JSON5 = False               # D2归档[L398] 仅 tools/archive 与 ci 豁免文本引用⇒ **死开关**\n"
        "ENABLE_PENDING = False  # D2归档[L398] 生产 0 引用 ⇒ **待实装**\n"
    ))
    _w(root, "organs/a.py", (
        "import config\n"
        "def f():\n"
        "    if config.ENABLE_ALIVE:\n"
        "        return True\n"
        "    if getattr(config, \"ENABLE_DYNAMIC\", False):\n"
        "        return True\n"
        "    # ENABLE_COMMENT_ONLY 只在注释里\n"
        "    return False\n"
    ))
    s = FL.scan_switches(str(root))
    sw = s["switches"]
    assert s["total"] == 5 and s["true"] == 2 and s["false"] == 3
    assert sw["ENABLE_ALIVE"]["read_count"] >= 1 and not sw["ENABLE_ALIVE"]["zero_read"]
    assert sw["ENABLE_DYNAMIC"]["read_count"] >= 1 and not sw["ENABLE_DYNAMIC"]["zero_read"]
    assert set(s["dead_candidates"]) == {"ENABLE_COMMENT_ONLY", "ENABLE_DEAD", "ENABLE_PENDING"}
    assert set(s["legacy_regex_zero_read"]) == {"ENABLE_DEAD", "ENABLE_PENDING"}
    assert sw["ENABLE_ALIVE"]["related_batch"] == "493.446"
    assert sw["ENABLE_DYNAMIC"]["related_batch"] == "493.445"
    marks = {r["name"]: r for r in s["d2_marks"]}
    assert set(marks) == {"QICA_USE_TUNED_WEIGHTS", "STOMACH_USE_JSON5", "ENABLE_PENDING"}
    assert marks["QICA_USE_TUNED_WEIGHTS"]["category"] == "dead_switch"
    assert marks["STOMACH_USE_JSON5"]["category"] == "dead_switch"
    assert marks["ENABLE_PENDING"]["category"] == "pending_implement"
    assert marks["QICA_USE_TUNED_WEIGHTS"]["read_count"] == 0 and marks["QICA_USE_TUNED_WEIGHTS"]["zero_read"]
    assert s["d2_dead_switches"] == ["QICA_USE_TUNED_WEIGHTS", "STOMACH_USE_JSON5"]
    assert s["d2_pending_implement"] == ["ENABLE_PENDING"]
    assert sw["ENABLE_PENDING"]["d2_mark"]["category"] == "pending_implement"


def test_data_table_writers_readers_and_purpose(tmp_path):
    root = tmp_path / "repo"
    (root / "data" / "knowledge").mkdir(parents=True)
    (root / "data" / "monitor").mkdir(parents=True)
    (root / "data" / "knowledge" / "x.json").write_text("{}", encoding="utf-8")
    _w(root, "nucleus/w.py", (
        'W_PATH = "data/knowledge/x.json"\n'
        "def write_it():\n"
        '    with open("data/knowledge/x.json", "w", encoding="utf-8") as f:\n'
        '        f.write("{}")\n'
        "def read_it():\n"
        '    with open("data/knowledge/x.json", "r", encoding="utf-8") as f:\n'
        "        return f.read()\n"
        "    # data/knowledge 注释引用不计入写读\n"
    ))
    d = FL.scan_data(str(root))
    by = {x["name"]: x for x in d["dirs"]}
    assert d["dir_count"] == 2
    k = by["knowledge"]
    assert k["writers"] == ["nucleus/w.py"] and k["readers"] == ["nucleus/w.py"]
    assert k["write_count"] >= 1 and k["read_count"] >= 1
    assert k["writer_sites"] and k["writer_sites"][0]["site"].startswith("nucleus/w.py:")
    assert "知识" in k["purpose"]
    assert by["monitor"]["purpose"] and not by["monitor"]["purpose"].startswith("未登记")
    assert d["purpose_covered"] == 2
    assert "monitor" in d["no_direct_ref_dirs"]


def test_main_writes_json_and_four_md(tmp_path, monkeypatch):
    root = _organs_root(tmp_path)
    out = tmp_path / "out" / "ledger.json"
    md_dir = tmp_path / "md"
    monkeypatch.setattr(
        "sys.argv",
        [str(_TOOL), "--root", str(root), "--out", str(out), "--md-dir", str(md_dir)],
    )
    rc = FL.main()
    assert rc == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    for key in ("meta", "organs", "switches", "events", "data", "modules"):
        assert key in data
    assert data["meta"]["schema_version"].startswith("493.447")
    names = sorted(p.name for p in md_dir.iterdir())
    assert names == sorted([
        "机器账_器官表_v1.md", "机器账_事件表_v1.md", "机器账_开关表_v1.md", "机器账_数据表_v1.md",
    ])
    organ_md = (md_dir / "机器账_器官表_v1.md").read_text(encoding="utf-8")
    assert "未独立注册文件判定" in organ_md and "PulseUnknown.py" in organ_md
    event_md = (md_dir / "机器账_事件表_v1.md").read_text(encoding="utf-8")
    assert "死事件清单" in event_md
    switch_md = (md_dir / "机器账_开关表_v1.md").read_text(encoding="utf-8")
    assert "D2 死标记" in switch_md
    data_md = (md_dir / "机器账_数据表_v1.md").read_text(encoding="utf-8")
    assert "谁写谁读" in data_md


def test_tool_is_standalone_readonly_style():
    src = _TOOL.read_text(encoding="utf-8")
    tree = ast.parse(src)
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".", 1)[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    assert roots.isdisjoint({"config", "nucleus", "organs", "functions", "main", "tools"})
    assert re.search(r"^\s*print\(", src, re.M) is None
    # 每个 except handler 体内必须含 _log(...) 记录，禁止静默吞异常
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            has_log = any(
                isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "_log"
                for x in ast.walk(node)
            )
            assert has_log, f"except at line {node.lineno} 缺少 _log"
    raw = _TOOL.read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n")
