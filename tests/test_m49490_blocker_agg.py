# -*- coding: utf-8 -*-
"""★493.490 C组 LOG-09：挡因聚合告警 + 只读处置队列聚合视图（默认关）。

全部 tmp_path 隔离 pending 文件，不触碰生产 data/logs。
覆盖 T1–T7：默认关/回滚、快照三态/脱敏、1800s 聚合窗口、只读报告与对平、
main 周期 apply 追加挡因分布、审批红线/无副作用、兼容与结构。
"""
import ast
import copy
import hashlib
import importlib
import json
import os

import config
import main as M
from nucleus import alert_dedup as AD
from nucleus.reasoning import PatchManager as _pm_mod
from nucleus.reasoning.PatchManager import PatchManager
from tools import m49482_pending_report as _rep_mod

_DAY0 = 1793600000.0
_SECRETS = ("SECRET_ORIG", "SECRET_MOD", "SECRET_DESC")


class _FakeFramework:
    def __init__(self, forbid_until=0.0):
        self._self_modify_forbidden_until = forbid_until
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class _FakeTime:
    def __init__(self, value):
        self.value = value

    def time(self):
        return float(self.value)


def _fixture():
    return [
        {"id": "p1", "file": "a.py", "method": "m1", "risk_level": "高",
         "source": "llm", "status": "verified", "trust_score": 0,
         "baseline_errors": None,
         "original_code": "SECRET_ORIG_1", "modified_code": "SECRET_MOD_1",
         "description": "SECRET_DESC_1", "desc": "SECRET_DESC_2"},
        {"id": "p2", "file": "b.py", "method": "m2", "risk_level": "低",
         "source": "rule", "status": "pending", "trust_score": 80,
         "baseline_errors": 0,
         "original_code": "SECRET_ORIG_2", "modified_code": "SECRET_MOD_2",
         "description": "SECRET_DESC_3", "desc": "SECRET_DESC_4"},
        {"id": "p3", "file": "c.py", "method": "m3", "risk_level": "低",
         "source": "rule", "status": "approved", "trust_score": 80,
         "baseline_errors": 1,
         "original_code": "", "modified_code": "",
         "description": "SECRET_DESC_5", "desc": "SECRET_DESC_6"},
        {"id": "p4", "file": "d.py", "method": "m4", "risk_level": "极低",
         "source": "rule", "status": "verified", "trust_score": 10,
         "original_code": "SECRET_ORIG_4", "modified_code": "SECRET_MOD_4",
         "description": "SECRET_DESC_7", "desc": "SECRET_DESC_8"},
    ]


def _expected_by_gate():
    return {"baseline": 3, "channel": 1, "risk": 1,
            "source_llm": 1, "status_verified": 2, "trust": 2}


def _expected_by_patch():
    return {
        "p1": [
            "risk=4/<=2",
            "source_llm=llm/!=llm",
            "status_verified=verified/!=verified",
            "trust=0.0/>=40",
            "baseline=基线缺失/>0",
            "channel=4/rank<=2",
        ],
        "p2": ["baseline=0/>0"],
        "p3": [],
        "p4": [
            "status_verified=verified/!=verified",
            "trust=10.0/>=40",
            "baseline=基线缺失/>0",
        ],
    }


def _write_pending(root, rows):
    pdir = os.path.join(str(root), "data", "patches")
    os.makedirs(pdir, exist_ok=True)
    pfile = os.path.join(pdir, "pending_patches.json")
    with open(pfile, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    return pfile


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _tree(root):
    out = {}
    for base, dirs, files in os.walk(str(root)):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(base, name)
            rel = os.path.relpath(full, str(root))
            out[rel] = _sha(full)
    return out


def _cap_pm_info(monkeypatch):
    calls = []
    monkeypatch.setattr(
        _pm_mod._module_logger, "info",
        lambda *a, **k: calls.append(a))
    return calls


def _fmt(a):
    return a[0] % tuple(a[1:])


def _fresh_tick():
    saved = (dict(M._M422_APPLY_TICK),
             dict(M._M422_APPLY_TICK.get("skipped") or {}))
    M._M422_APPLY_TICK.clear()
    M._M422_APPLY_TICK.update({
        "boot_ts": 0.0, "last_tick_ts": 0.0, "ticks": 0, "fired": 0,
        "skipped": {}, "last_reason": "", "last_count": {}, "last_result": None,
    })
    AD.reset_all()
    return saved


def _restore_tick(saved):
    M._M422_APPLY_TICK.clear()
    M._M422_APPLY_TICK.update(saved[0])
    M._M422_APPLY_TICK["skipped"] = saved[1]
    AD.reset_all()


def _cap_main_logs(monkeypatch):
    logs = []

    def _mk(level):
        def _f(*a, **k):
            logs.append((level, a))
        return _f

    monkeypatch.setattr(M._logger, "warning", _mk("warning"))
    monkeypatch.setattr(M._logger, "debug", _mk("debug"))
    return logs


def _prep_tick(monkeypatch, logs, pending=4, approved=0):
    monkeypatch.setattr(M, "_m422_apply_guard", lambda fw, now=None: (True, ""))
    monkeypatch.setattr(
        M, "_m422_count_approved_pending",
        lambda: {"approved": approved, "dead": 0, "live": 0,
                 "pending": pending, "last_approved_at": 0})
    monkeypatch.setattr(M, "_apply_pending_patches_and_restart",
                        lambda fw, **kw: False)
    monkeypatch.setattr(M, "_spawn_self_restart",
                        lambda reason="self_restart": True)
    logs.clear()


def _boom(*a, **k):
    raise AssertionError("forbidden approval call")


# ============================================================ T1 默认关/回滚
def test_t1_default_off_and_legacy_rollback(tmp_path, monkeypatch):
    assert config.M49490_BLOCKER_AGG_LOG is False
    assert config.ENABLE_M49474_PATCH_AUTO_APPLY is False
    assert config.M49474_REQUIRE_CONFIRMATION_TOKEN is True

    root = tmp_path / "proj"
    _write_pending(root, _fixture())
    pm = PatchManager(str(root))
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0))
    calls = _cap_pm_info(monkeypatch)
    assert pm.m332_log_pending_blockers() == 10
    assert len(calls) == 10
    for a in calls:
        text = _fmt(a)
        assert text.startswith("[332刀3][挡因] id=")
        assert " gate=" in text and " actual=" in text
        assert " threshold=" in text and " blocked=True" in text
        assert "[332刀3][挡因汇总]" not in text
    joined = "\n".join(_fmt(a) for a in calls)
    assert "id=p1 gate=baseline actual=基线缺失 threshold=>0 blocked=True" in joined
    assert "id=p2 gate=baseline actual=0 threshold=>0 blocked=True" in joined
    # 300s 节流原样
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 299))
    assert pm.m332_log_pending_blockers() == 0
    assert len(calls) == 10
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 300))
    assert pm.m332_log_pending_blockers() == 10
    assert len(calls) == 20

    # 开关关的 main：无「挡因分布」且不新增 PatchManager 调用
    saved = _fresh_tick()
    try:
        logs = _cap_main_logs(monkeypatch)
        _prep_tick(monkeypatch, logs, pending=4, approved=0)
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)

        def _no_summary(self):
            raise AssertionError("开关关时不得调用挡因摘要")

        monkeypatch.setattr(PatchManager, "m332_blocker_summary_text", _no_summary)
        monkeypatch.setattr(PatchManager, "__init__", _boom)
        fw = _FakeFramework()
        r0 = M._m422_periodic_apply_tick(fw, now=_DAY0)
        assert r0["status"] == "armed"
        r = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700)
        assert r["status"] == "idle"
        assert len(logs) == 1
        text = _fmt(logs[0][1])
        assert "approved=0 ⇒ 本轮不应用" in text
        assert "挡因分布" not in text
    finally:
        _restore_tick(saved)


# ============================================================ T2 快照三态/脱敏
def test_t2_snapshot_three_states_and_redaction(tmp_path, monkeypatch):
    assert config.M49490_BLOCKER_AGG_LOG is False
    root = tmp_path / "proj"
    pfile = _write_pending(root, _fixture())
    before_bytes = open(pfile, "rb").read()
    before_mtime = os.stat(pfile).st_mtime_ns
    pm = PatchManager(str(root))
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
    snap = pm.m332_blocker_snapshot()
    assert snap["pending"] == 4
    assert snap["gates"] == 6
    assert snap["by_gate"] == _expected_by_gate()
    assert list(snap["by_gate"]) == sorted(snap["by_gate"])
    assert snap["baseline"] == {"缺失": 2, "0": 1, "达线": 1}
    assert sum(snap["baseline"].values()) == snap["pending"]
    assert snap["by_patch"] == _expected_by_patch()
    dumped = json.dumps(snap, ensure_ascii=False)
    for sec in _SECRETS:
        assert sec not in dumped
    for key in ("original_code", "modified_code", "description", "desc"):
        assert key not in dumped
    assert "None" not in dumped
    assert open(pfile, "rb").read() == before_bytes
    assert os.stat(pfile).st_mtime_ns == before_mtime
    # 非法/缺键/bool/负数/字符串 baseline 一律归"缺失"
    assert PatchManager._m49490_baseline_state(True) == "缺失"
    assert PatchManager._m49490_baseline_state(-1) == "缺失"
    assert PatchManager._m49490_baseline_state("1") == "缺失"
    assert PatchManager._m49490_baseline_state(0) == "0"
    assert PatchManager._m49490_baseline_state(0.5) == "达线"
    assert PatchManager._m49490_baseline_state(None) == "缺失"


# ============================================================ T3 聚合窗口/节流
def test_t3_aggregate_window_and_throttle(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    pfile = _write_pending(root, _fixture())
    before = open(pfile, "rb").read()
    before_mtime = os.stat(pfile).st_mtime_ns
    pm = PatchManager(str(root))
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
    clock = {"v": _DAY0}
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(clock["v"]))
    calls = _cap_pm_info(monkeypatch)

    assert pm.m332_log_pending_blockers() == 1
    assert len(calls) == 1
    text = _fmt(calls[0])
    assert text.startswith("[332刀3][挡因汇总] pending=4 gates=6 ")
    head, rest = text.split(" by_gate=", 1)
    g_s, rest = rest.split(" by_patch=", 1)
    p_s, b_s = rest.split(" baseline=", 1)
    assert "by_patch=" not in head
    assert json.loads(g_s) == _expected_by_gate()
    assert json.loads(p_s) == _expected_by_patch()
    assert json.loads(b_s) == {"缺失": 2, "0": 1, "达线": 1}
    assert "None" not in text and "基线缺失" in text
    for pid in ("p1", "p2", "p3", "p4"):
        assert pid in p_s
    for gate in ("risk", "source_llm", "status_verified",
                 "trust", "baseline", "channel"):
        assert gate in p_s and gate in g_s
    assert "[332刀3][挡因] " not in text

    # 300s 后：通过基础节流但未满 1800s ⇒ 0 且不打
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 300))
    assert pm.m332_log_pending_blockers() == 0
    assert len(calls) == 1
    # 满 1800s ⇒ 1 新行
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 1800))
    assert pm.m332_log_pending_blockers() == 1
    assert len(calls) == 2
    assert "[332刀3][挡因汇总]" in _fmt(calls[1])
    # 30s 后 ⇒ 0
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 1830))
    assert pm.m332_log_pending_blockers() == 0
    assert len(calls) == 2
    # 窗口内每 1799/1800 周期最多 1 行
    agg_lines = sum(1 for a in calls if "[332刀3][挡因汇总]" in _fmt(a))
    per_lines = sum(1 for a in calls if "[332刀3][挡因]" in _fmt(a)
                    and "[332刀3][挡因汇总]" not in _fmt(a))
    assert agg_lines == 2 and per_lines == 0

    # 摘要文本与快照 by_gate 一致
    snap = pm.m332_blocker_snapshot()
    stext = pm.m332_blocker_summary_text()
    assert stext.startswith("pending=4 blocked=3 by_gate=")
    assert "by_patch" not in stext
    for sec in _SECRETS:
        assert sec not in stext
    g_txt = stext.split(" by_gate=", 1)[1].split(" baseline=", 1)[0]
    b_txt = stext.split(" baseline=", 1)[1]
    assert json.loads(g_txt) == snap["by_gate"]
    assert json.loads(b_txt) == snap["baseline"]
    assert open(pfile, "rb").read() == before
    assert os.stat(pfile).st_mtime_ns == before_mtime


# ============================================================ T4 只读报告与对平
def test_t4_pending_report_aggregates_and_parity(tmp_path, monkeypatch, capsys):
    now = 1793700000.0
    rows = copy.deepcopy(_fixture())
    for rec, days in zip(rows, (1, 2, 5, 10)):
        rec["created_at"] = now - days * 86400
    rows.append({
        "id": "p5", "file": "e.py", "method": "m5", "risk_level": "低",
        "source": "rule", "status": "approved", "trust_score": 80,
        "baseline_errors": 1,
    })
    root = tmp_path / "proj"
    pfile = _write_pending(root, rows)
    before_tree = _tree(root)
    before_sha = _sha(pfile)
    before_mtime = os.stat(pfile).st_mtime_ns

    rep = _rep_mod.build_pending_report(str(root), now=now)
    assert rep["state"] == "ok" and rep["read_only"] is True
    assert rep["path"] == pfile
    s = rep["summary"]
    assert s["total"] == 5
    assert s["by_status"] == {"verified": 2, "pending": 1, "approved": 2}
    assert s["by_verdict"] == {"manual_approval_required": 4,
                               "pending_verification": 1}
    assert s["auto_approve_allowed"] == 0
    assert s["by_gate"] == _expected_by_gate()
    assert list(s["by_gate"]) == sorted(s["by_gate"])
    assert s["by_blocker"] == {
        "awaiting_human_approval": 5,
        "source_llm_hard_redline": 1,
        "status_pending": 1,
    }
    assert list(s["by_blocker"]) == sorted(s["by_blocker"])
    assert s["waiting_days"] == {
        "count": 4, "missing": 1, "min": 1.0, "p50": 2.0,
        "p95": 10.0, "max": 10.0,
    }

    # 与快照 by_gate 逐项相等
    pm = PatchManager(str(root))
    snap = pm.m332_blocker_snapshot()
    assert snap["pending"] == 5
    assert rep["summary"]["by_gate"] == snap["by_gate"]

    # items 与旧字段完全不变
    by_id = {it["id"]: it for it in rep["items"]}
    assert len(by_id) == 5
    legacy_keys = {
        "id", "file", "method", "status", "source", "risk_level",
        "approved_field_present", "approved", "approved_source",
        "requires_confirmation", "verdict", "auto_approve_allowed",
        "what_is_missing", "blocked_by", "note",
    }
    for it in rep["items"]:
        assert set(it) == legacy_keys
    assert by_id["p1"]["verdict"] == "manual_approval_required"
    assert by_id["p1"]["blocked_by"] == [
        "awaiting_human_approval", "source_llm_hard_redline"]
    assert by_id["p2"]["verdict"] == "pending_verification"
    assert by_id["p2"]["blocked_by"] == [
        "status_pending", "awaiting_human_approval"]
    assert by_id["p2"]["what_is_missing"] == [
        "runtime_verification", "human_approval"]
    assert by_id["p3"]["verdict"] == "manual_approval_required"
    assert by_id["p4"]["verdict"] == "manual_approval_required"

    # 文件树 / 哈希 / mtime 不变
    assert _tree(root) == before_tree
    assert _sha(pfile) == before_sha
    assert os.stat(pfile).st_mtime_ns == before_mtime

    # --json 合法 + 人类输出含新增挡因汇总行
    rc = _rep_mod.main(["--root", str(root), "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    rep_json = json.loads(out)
    assert rep_json["summary"]["by_gate"] == _expected_by_gate()
    assert "by_blocker" in rep_json["summary"]
    assert "waiting_days" in rep_json["summary"]

    rc_h = _rep_mod.main(["--root", str(root)])
    human = capsys.readouterr().out
    assert rc_h == 0
    assert "挡因汇总: by_gate=" in human
    assert "by_blocker=" in human and "waiting_days=" in human
    assert "只读边界" in human and "汇总" in human
    assert "缺什么" in human and "谁拦的" in human
    for pid in ("p1", "p2", "p3", "p4", "p5"):
        assert pid in human
    assert _sha(pfile) == before_sha
    assert os.stat(pfile).st_mtime_ns == before_mtime

    # 全缺省 + 边界：count=0 时四值为 null
    root2 = tmp_path / "proj2"
    _write_pending(root2, [{"id": "x1", "status": "approved",
                            "risk_level": "低", "source": "rule",
                            "trust_score": 80, "baseline_errors": 1,
                            "created_at": "bad"}])
    rep2 = _rep_mod.build_pending_report(str(root2), now=now)
    assert rep2["summary"]["waiting_days"] == {
        "count": 0, "missing": 1, "min": None,
        "p50": None, "p95": None, "max": None,
    }
    assert rep2["summary"]["by_gate"] == {}


# ============================================================ T5 main 汇总追加
def test_t5_main_summary_append_and_guards(tmp_path, monkeypatch):
    saved = _fresh_tick()
    try:
        logs = _cap_main_logs(monkeypatch)
        _prep_tick(monkeypatch, logs, pending=4, approved=0)
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
        scalls = []

        def _fake_summary(self):
            scalls.append(1)
            return "pending=4 blocked=3 by_gate={\"baseline\":3} baseline={\"0\":1}"

        monkeypatch.setattr(PatchManager, "m332_blocker_summary_text",
                            _fake_summary)
        fw = _FakeFramework()
        assert M._m422_periodic_apply_tick(fw, now=_DAY0)["status"] == "armed"
        r = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700)
        assert r["status"] == "idle"
        assert r["count"]["pending"] == 4
        assert len(scalls) == 1
        assert len(logs) == 1
        text = _fmt(logs[0][1])
        assert "approved=0 ⇒ 本轮不应用" in text
        assert "｜挡因分布=pending=4 blocked=3 by_gate={\"baseline\":3}" in text
        assert text.endswith("baseline={\"0\":1}")

        # 级别/连击判定不变：前三拍 2 debug + 1 warning（开关开）
        _fresh_tick()
        logs.clear()
        scalls.clear()
        fw = _FakeFramework()
        M._m422_periodic_apply_tick(fw, now=_DAY0)
        for i in range(3):
            res = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700 + i * 301)
            assert res["status"] == "idle"
        levels_on = [lv for lv, _ in logs]
        assert levels_on.count("warning") == 1
        assert levels_on == ["debug", "debug", "warning"]

        # 开关关同序列：级别相同，但无追加、零摘要调用
        _fresh_tick()
        logs.clear()
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)
        monkeypatch.setattr(PatchManager, "m332_blocker_summary_text", _boom)
        fw = _FakeFramework()
        M._m422_periodic_apply_tick(fw, now=_DAY0)
        for i in range(3):
            res = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700 + i * 301)
            assert res["status"] == "idle"
        levels_off = [lv for lv, _ in logs]
        assert levels_off == levels_on
        for _, a in logs:
            assert "挡因分布" not in _fmt(a)

        # 开关开 + pending=0：不追加且不构建快照
        _fresh_tick()
        logs.clear()
        _prep_tick(monkeypatch, logs, pending=0, approved=0)
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
        monkeypatch.setattr(PatchManager, "m332_blocker_summary_text", _boom)
        fw = _FakeFramework()
        M._m422_periodic_apply_tick(fw, now=_DAY0)
        r = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700)
        assert r["status"] == "idle"
        assert len(logs) == 1
        text = _fmt(logs[0][1])
        assert "pending=0" in text and "挡因分布" not in text

        # 摘要失败 ⇒ unavailable 兜底、不抛
        _fresh_tick()
        logs.clear()
        _prep_tick(monkeypatch, logs, pending=4, approved=0)
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)

        def _broken(self):
            raise RuntimeError("summary boom")

        monkeypatch.setattr(PatchManager, "m332_blocker_summary_text", _broken)
        fw = _FakeFramework()
        M._m422_periodic_apply_tick(fw, now=_DAY0)
        r = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700)
        assert r["status"] == "idle"
        assert len(logs) == 1
        assert _fmt(logs[0][1]).endswith("｜挡因分布=unavailable")
    finally:
        _restore_tick(saved)


# ============================================================ T6 审批红线/无副作用
def _calls_of(node):
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def test_t6_redline_and_no_side_effects(tmp_path, monkeypatch):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pm_path = os.path.join(here, "nucleus", "reasoning", "PatchManager.py")
    main_path = os.path.join(here, "main.py")
    rep_path = os.path.join(here, "tools", "m49482_pending_report.py")
    forbid = {"maybe_approve_scoped", "approve_patch_by_id",
              "apply_all_pending"}

    with open(pm_path, encoding="utf-8") as fh:
        pm_tree = ast.parse(fh.read())
    pm_cls = next(n for n in pm_tree.body
                  if isinstance(n, ast.ClassDef) and n.name == "PatchManager")
    new_methods = {
        "_m49490_baseline_state", "_m49490_disp_val",
        "_m49490_stable_json", "m332_blocker_snapshot",
        "m332_blocker_summary_text", "m332_log_pending_blockers",
    }
    found = set()
    for fn in pm_cls.body:
        if isinstance(fn, ast.FunctionDef) and fn.name in new_methods:
            found.add(fn.name)
            calls = _calls_of(fn)
            assert not (calls & forbid), (fn.name, calls & forbid)
            assert not (calls & {"_save_patch_list", "save_pending_patch",
                                 "_write_json", "open"}), (fn.name, calls)
    assert found == new_methods

    with open(rep_path, encoding="utf-8") as fh:
        rep_src = fh.read()
    rep_tree = ast.parse(rep_src)
    allowed_imports = {"__future__", "argparse", "json", "os", "sys", "nucleus"}
    banned_calls = {
        "remove", "unlink", "rmdir", "removedirs", "makedirs", "mkdir",
        "rename", "replace", "write", "writelines", "dump",
        "save_pending_patch", "apply_patch", "approve", "apply",
        "append_patch", "dump_json", "write_json", "touch",
        "maybe_approve_scoped", "approve_patch_by_id", "apply_all_pending",
        "_save_patch_list",
    }
    for node in ast.walk(rep_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed_imports, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in allowed_imports, node.module
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else (
                fn.attr if isinstance(fn, ast.Attribute) else "")
            assert name not in banned_calls, name
            if name == "open":
                assert len(node.args) <= 1
                for kw in node.keywords:
                    assert kw.arg != "mode"

    with open(main_path, encoding="utf-8") as fh:
        main_src = fh.read()
    main_tree = ast.parse(main_src)
    tick_fn = None
    for node in ast.walk(main_tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_m422_periodic_apply_tick":
            tick_fn = node
            break
    assert tick_fn is not None
    t_calls = _calls_of(tick_fn)
    assert not (t_calls & forbid), t_calls & forbid
    assert "_b422_tail_fmt" in main_src

    # monkeypatch 所有审批/写口为爆炸，验证新路径不触发
    monkeypatch.setattr(PatchManager, "approve_patch_by_id", _boom)
    monkeypatch.setattr(PatchManager, "apply_all_pending", _boom)
    monkeypatch.setattr(PatchManager, "_save_patch_list", _boom)
    bridge = importlib.import_module("nucleus.evolution.approval_bridge")
    monkeypatch.setattr(bridge, "maybe_approve_scoped", _boom)

    root = tmp_path / "proj"
    pfile = _write_pending(root, _fixture())
    before = open(pfile, "rb").read()
    before_mtime = os.stat(pfile).st_mtime_ns
    pm = PatchManager(str(root))
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0))
    _cap_pm_info(monkeypatch)
    snap = pm.m332_blocker_snapshot()
    assert snap["by_patch"]["p1"] == _expected_by_patch()["p1"]
    assert "source_llm=llm/!=llm" in snap["by_patch"]["p1"]
    _summary_t6 = pm.m332_blocker_summary_text()
    assert _summary_t6.startswith("pending=4 blocked=3")
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
    assert pm.m332_log_pending_blockers() == 1
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 300))
    assert pm.m332_log_pending_blockers() == 10

    rep = _rep_mod.build_pending_report(str(root), now=_DAY0)
    assert rep["summary"]["by_gate"] == snap["by_gate"]
    p1_item = next(it for it in rep["items"] if it["id"] == "p1")
    assert "source_llm_hard_redline" in p1_item["blocked_by"]
    assert "绝不自动批" in p1_item["note"]

    # _m332_block_reasons 既有夹具结果不变（硬红线仍在）
    assert PatchManager._m332_block_reasons(_fixture()[0]) == [
        ("risk", 4, "<=2"),
        ("source_llm", "llm", "!=llm"),
        ("status_verified", "verified", "!=verified"),
        ("trust", 0.0, ">=40"),
        ("baseline", None, ">0"),
        ("channel", 4, "rank<=2"),
    ]
    assert PatchManager._m332_block_reasons(_fixture()[1]) == [
        ("baseline", 0, ">0")]
    assert PatchManager._m332_block_reasons(_fixture()[2]) == []

    # main 汇总路径（摘要方法打桩，绝不读生产）
    saved = _fresh_tick()
    try:
        logs = _cap_main_logs(monkeypatch)
        _prep_tick(monkeypatch, logs, pending=4, approved=0)
        monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
        monkeypatch.setattr(
            PatchManager, "m332_blocker_summary_text",
            lambda self: _summary_t6)
        fw = _FakeFramework()
        M._m422_periodic_apply_tick(fw, now=_DAY0)
        r = M._m422_periodic_apply_tick(fw, now=_DAY0 + 700)
        assert r["status"] == "idle"
        assert "｜挡因分布=pending=4 blocked=3" in _fmt(logs[0][1])
    finally:
        _restore_tick(saved)

    assert open(pfile, "rb").read() == before
    assert os.stat(pfile).st_mtime_ns == before_mtime


# ============================================================ T7 兼容/结构
def test_t7_compat_missing_bad_and_switch_isolation(tmp_path, monkeypatch,
                                                   capsys):
    root = tmp_path / "proj"
    pfile = _write_pending(root, _fixture())
    before = open(pfile, "rb").read()
    before_mtime = os.stat(pfile).st_mtime_ns
    old = _rep_mod.build_pending_report(str(root), now=_DAY0)
    s = old["summary"]
    assert s["total"] == 4
    assert s["by_status"] == {"verified": 2, "pending": 1, "approved": 1}
    assert s["by_verdict"] == {"manual_approval_required": 3,
                               "pending_verification": 1}
    assert s["auto_approve_allowed"] == 0
    legacy_keys = {
        "id", "file", "method", "status", "source", "risk_level",
        "approved_field_present", "approved", "approved_source",
        "requires_confirmation", "verdict", "auto_approve_allowed",
        "what_is_missing", "blocked_by", "note",
    }
    for it in old["items"]:
        assert set(it) == legacy_keys
        assert it["auto_approve_allowed"] is False

    # 缺文件 / 坏 JSON：unavailable + rc=2 + 无 Traceback
    root_m = tmp_path / "missing_proj"
    root_m.mkdir()
    rep_m = _rep_mod.build_pending_report(str(root_m), now=_DAY0)
    assert rep_m["state"] == "unavailable"
    assert rep_m["reason"] == "file_not_found"
    assert rep_m["summary"]["total"] == 0
    assert rep_m["summary"]["by_gate"] == {}
    assert rep_m["items"] == []
    rc_m = _rep_mod.main(["--root", str(root_m), "--json"])
    out_m = capsys.readouterr().out
    assert rc_m == 2 and "Traceback" not in out_m
    assert list(root_m.iterdir()) == []

    root_b = tmp_path / "bad_proj"
    bad_file = root_b / "data" / "patches" / "pending_patches.json"
    os.makedirs(os.path.dirname(str(bad_file)), exist_ok=True)
    with open(str(bad_file), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    bad_sha = _sha(str(bad_file))
    rc_b = _rep_mod.main(["--root", str(root_b), "--json"])
    out_b = capsys.readouterr().out
    assert rc_b == 2
    rep_b = json.loads(out_b)
    assert rep_b["state"] == "unavailable"
    assert "Traceback" not in out_b
    rc_bh = _rep_mod.main(["--root", str(root_b)])
    out_bh = capsys.readouterr().out
    assert rc_bh == 2 and "Traceback" not in out_bh
    assert "只读边界" in out_bh
    assert _sha(str(bad_file)) == bad_sha

    # 开关开/关跨实例：无残留，关时逐门照常
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0))
    calls = _cap_pm_info(monkeypatch)

    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)
    pm_off1 = PatchManager(str(root))
    assert pm_off1.m332_log_pending_blockers() == 10
    assert len(calls) == 10

    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
    calls.clear()
    pm_on = PatchManager(str(root))
    assert pm_on.m332_log_pending_blockers() == 1
    assert "[332刀3][挡因汇总]" in _fmt(calls[0])

    # 开关关后的全新实例在同一时刻仍有逐门日志（无跨实例残留）
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)
    calls.clear()
    pm_off2 = PatchManager(str(root))
    assert pm_off2.m332_log_pending_blockers() == 10
    assert all("[332刀3][挡因] " in _fmt(a) for a in calls)
    assert len(calls) == 10

    # 同实例先开后关：关时回到逐门
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", True)
    calls.clear()
    pm_mix = PatchManager(str(root))
    assert pm_mix.m332_log_pending_blockers() == 1
    monkeypatch.setattr(config, "M49490_BLOCKER_AGG_LOG", False)
    monkeypatch.setattr(_pm_mod, "time", _FakeTime(_DAY0 + 300))
    calls.clear()
    assert pm_mix.m332_log_pending_blockers() == 10
    assert all("[332刀3][挡因] " in _fmt(a) for a in calls)

    # 生产 4 条 pending 不自动处置：夹具文件全程字节/mtime 未变
    assert open(pfile, "rb").read() == before
    assert os.stat(pfile).st_mtime_ns == before_mtime
    assert config.ENABLE_M49474_PATCH_AUTO_APPLY is False
    assert config.M49474_REQUIRE_CONFIRMATION_TOKEN is True
