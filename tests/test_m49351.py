"""493.51 批 · 闭环可靠性第二批（WAL + 门禁 + 盲评修复）—— 回归测试。"""
import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_index.fastpath import self_query_fastpath_explain  # noqa: E402
from nucleus.state_committer import StateCommitter  # noqa: E402

_MG = os.path.join(_ROOT, "data", "self_index", "module_graph.json")
_PATCHES = os.path.join(_ROOT, "data", "patches", "pending_patches.json")


def _mk(tmp_path):
    return StateCommitter(str(tmp_path / "lf.json"),
                          wal_path=str(tmp_path / "lf.wal"),
                          manifest_path=str(tmp_path / "manifest.json"))


# ── 刀1：CI 门禁（事件字符串枚举化） ──

def test_m49351_knife1_drill_uses_event_enum():
    from nucleus.const import HeartEvent
    from tools.m49350_action_drill import _ACTIONS
    _ev = dict(_ACTIONS)["event.subscribers"]["event"]
    assert _ev == HeartEvent.BEAT, "drill 必须用 HeartEvent.BEAT 常量，不得裸字符串"


def test_m49351_knife1_state_committer_excepts_logged():
    """state_committer 的 except 必须带 silent_exc 或落在白名单（源码级）。"""
    _p = os.path.join(_ROOT, "nucleus", "state_committer.py")
    with open(_p, encoding="utf-8") as _f:
        _src = _f.read()
    # 不允许「except Exception: pass」这类纯静默
    assert "except Exception:\n            pass" not in _src


# ── 刀2：WAL 写 + 崩溃回放 + 幂等 + 坏行 ──

def test_m49351_knife2_wal_write_and_replay(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(20):
        _c.commit({"i": _i}, source="t")
    _st = json.load(open(tmp_path / "lf.json", encoding="utf-8"))
    assert _st["version"] == 20
    _rows = [json.loads(l) for l in open(tmp_path / "lf.wal", encoding="utf-8") if l.strip()]
    assert len(_rows) == 20
    assert all(_r.get("checksum") for _r in _rows), "每行必须带 checksum"
    # 模拟「WAL 领先状态文件」→ recover 回放
    _st["version"] = 10
    with open(tmp_path / "lf.json", "w", encoding="utf-8") as _f:
        json.dump(_st, _f)
    _r = _mk(tmp_path).recover()
    assert _r["reason"] == "wal_replay" and _r["version"] == 20
    assert json.load(open(tmp_path / "lf.json", encoding="utf-8"))["version"] == 20


def test_m49351_knife2_recover_idempotent(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    assert _c.recover()["recovered"] is False


def test_m49351_knife2_bad_wal_line_counted(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    with open(tmp_path / "lf.wal", "a", encoding="utf-8") as _f:
        _f.write('{"broken": \n')
    _r = _mk(tmp_path).recover()
    assert _r["bad_wal_lines"] == 1, "坏行必须被计数（截断告警）"
    assert _r["version"] == 1


def test_m49351_knife2_version_no_regress(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(5):
        _c.commit({"i": _i})
    _st = json.load(open(tmp_path / "lf.json", encoding="utf-8"))
    _st["version"] = 1
    with open(tmp_path / "lf.json", "w", encoding="utf-8") as _f:
        json.dump(_st, _f)
    _r = _mk(tmp_path).commit({"i": 99})
    assert _r["version"] > 5, "WAL 领先时新版本必须取 max+1，不得回退"


# ── 刀3：manifest + 截断/滚动 ──

def test_m49351_knife3_manifest_sha_and_bak(tmp_path):
    _c = _mk(tmp_path)
    _c.commit({"a": 1})
    _c.commit({"a": 2})          # 第二次提交才产生 .bak
    _mf = json.load(open(tmp_path / "manifest.json", encoding="utf-8"))
    assert _mf["schema"] == "state_manifest/2"   # ★493.60 刀5
    assert _mf["version"] == 2 and _mf["sha256"]
    assert os.path.isfile(tmp_path / "manifest.json.bak")
    os.remove(tmp_path / "manifest.json")
    _r = _mk(tmp_path).recover()
    # .bak 只在「sha 与当前状态一致」时采用；否则诚实重建（不用过期 manifest 掩盖不一致）
    assert _r["reason"] in ("manifest_from_bak", "manifest_rebuilt")
    assert os.path.isfile(tmp_path / "manifest.json")
    _mf2 = json.load(open(tmp_path / "manifest.json", encoding="utf-8"))
    assert _mf2["version"] == 2 and _mf2["sha256"]


def test_m49351_knife3_wal_truncate_keep_100(tmp_path):
    _c = _mk(tmp_path)
    for _i in range(105):
        _c.commit({"i": _i})
    _rows = [json.loads(l) for l in open(tmp_path / "lf.wal", encoding="utf-8") if l.strip()]
    assert len(_rows) == 100, f"WAL 应截断到最近 100 条，实得 {len(_rows)}"
    assert _rows[-1]["version"] == 105


# ── 刀4：故障注入（快场景） ──

def test_m49351_knife4_disk_full(tmp_path):
    from tools.m49351_fault_inject import _scenario_disk_full
    _r = _scenario_disk_full(str(tmp_path), 0)
    assert _r["passed"] is True, _r


def test_m49351_knife4_disk_readonly(tmp_path):
    from tools.m49351_fault_inject import _scenario_disk_readonly
    _r = _scenario_disk_readonly(str(tmp_path), 0)
    assert _r["passed"] is True, _r


def test_m49351_knife4_organ_death(tmp_path):
    from tools.m49351_fault_inject import _scenario_organ_death
    _r = _scenario_organ_death(str(tmp_path), 0)
    assert _r["passed"] is True, _r


# ── 刀5：D1 三条「部分」修复 ──

def test_m49351_knife5_d1_status_verdict():
    _a = self_query_fastpath_explain("肝负载高不高").get("answer") or ""
    assert "结论：负载" in _a, f"状态回答缺高/不高结论: {_a}"


def test_m49351_knife5_d1_module_path_guidance():
    if not os.path.isfile(_MG):
        pytest.skip("module_graph.json 缺失（data gitignored）")
    _a = self_query_fastpath_explain("查模块路径").get("answer") or ""
    assert "模块名" in _a and "已收录" in _a, f"模块路径应反问模块名: {_a}"


def test_m49351_knife5_d1_bloodvessel_subscriber():
    _a = self_query_fastpath_explain("哪个器官订阅heart.beat").get("answer") or ""
    assert "PulseBloodVessel" in _a, f"订阅者缺器官级 PulseBloodVessel: {_a}"


# ── 刀6：o3 裁决 ──

def test_m49351_knife6_o3_removed_and_audited():
    if not os.path.isfile(_PATCHES):
        pytest.skip("pending_patches.json 缺失（data gitignored）")
    _rows = json.load(open(_PATCHES, encoding="utf-8"))
    # ★493.55 收窄：只断言「493.51 裁定的那条」已删。
    #   活体运行中 o3 开闸会**持续产生新的**死代码候选（如 15:17 的
    #   o3_8e68d1dee8982068），拿「无任何 o3_」当回归会被活体动态数据打挂。
    assert not any(str(r.get("id", "")) == "o3_26fcf0a3c2e49964" for r in _rows), \
        "o3_26fcf0a3c2e49964（493.51 裁定删除）不应再出现"
    _a = os.path.join(_ROOT, "data", "patches", "o3_audit_49351.json")
    assert os.path.isfile(_a), "四项审核证据必须落账"
    _d = json.load(open(_a, encoding="utf-8"))
    assert _d["ruling"] == "delete"
    for _k in ("evidence_tier", "probe_out_of_graph", "misjudge_sample", "god_file"):
        assert _k in _d["four_checks"]
