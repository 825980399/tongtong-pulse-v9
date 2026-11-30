"""493.33 批 · 复核独立化与 L2 背压治理 — 单测。

覆盖：
- 刀1 复核独立化：抽样轮转、human_label 留空、reviewed_by 独立、盲评工具、
        summary 只认独立人工复核（不再拿机器标签冒充）
- 刀2 L2 背压：IO 预算纯判据、持锁 handler 限时接线、2h 探针防造假校验
- 刀3 影子增量：is_synthetic 字段/透传/硬标记、真实 live 行 ≥10、回填可审计
- 刀4 主账截断：_save 合并后 ≤2000、pin applied/sidecar、最新不丢、启动钩子

★纪律：写面全部 tmp 隔离；只读生产文件用显式路径。
"""
import json
import re
import os
import time

import pytest


# ───────────────────── 刀1 复核独立化 ─────────────────────
def _fake_eval(tmp_path, n=100):
    _p = str(tmp_path / "eval.jsonl")
    with open(_p, "w", encoding="utf-8") as _f:
        for _i in range(n):
            _f.write(json.dumps({
                "id": f"g{_i:04d}", "query": f"问{_i}",
                "category": f"cat{_i % 20:02d}",
                # 493.34 刀1：抽样框改为非 gold；测试数据需同时含 gold 与非 gold，
                # 否则非 gold 池为空 ⇒ build_review_rows 抽不出行。约 80% gold。
                "gold": (_i % 5 != 0),
                "expected_organ": "胃", "expected_action": "organ.location",
                "expect_answer_contains": None,
                "actual_answer": f"胃位于左上腹，答{_i}",
                "labeled_correct": True}, ensure_ascii=False) + "\n")
    return _p


def test_dao1_rotation_three_days_disjoint(tmp_path):
    """★任务书：每天 id 不同，连续 3 天 id 集合不完全相同。"""
    import tools.m49331_daily_review as dr
    _ev = _fake_eval(tmp_path)
    _sets = []
    for _d in ("20261113", "20261114", "20261115"):
        _r = dr.create_daily(_d, 10, str(tmp_path / "mon"), _ev,
                             today="20261115")
        assert _r["after"] >= 10
        _rows = dr._load_review(_r["path"])
        _ids = {str(x["id"]) for x in _rows}
        assert len(_ids) >= 10, f"{_d} 覆盖 ≥10 个不同 id"
        _sets.append(_ids)
    assert _sets[0] != _sets[1] and _sets[1] != _sets[2]
    assert not (_sets[0] & _sets[1]), "相邻两天抽样应互不相交"


def test_dao1_script_never_fills_human_label(tmp_path):
    """★任务书：脚本只抽样+留空，不得自动填 human_label / 不得自报工具名。"""
    import tools.m49331_daily_review as dr
    _r = dr.create_daily("20261114", 10, str(tmp_path / "mon"),
                         _fake_eval(tmp_path), today="20261114")
    _rows = dr._load_review(_r["path"])
    assert _rows and len(_rows) >= 10
    for _r0 in _rows:
        assert _r0["human_label"] == "", "human_label 必须由人工填"
        assert _r0["reviewed"] is False
        assert _r0["review_state"] == "pending"
        assert "m49331" not in str(_r0["reviewed_by"])
        assert "daily_review" not in str(_r0["reviewed_by"])
        assert isinstance(_r0["rotation_index"], int)


def test_dao1_blind_review_tool(tmp_path):
    """★盲评工具：题面隐藏机器标签、独立身份回填、工具名拒写、refresh 不覆写。"""
    import tools.m49331_daily_review as dr
    import tools.m49333_blind_review as br
    _mon = str(tmp_path / "mon")
    _ev = _fake_eval(tmp_path)
    _r = dr.create_daily("20261114", 10, _mon, _ev, today="20261114")
    _rows = dr._load_review(_r["path"])
    # 题面不得泄漏机器标签/期望答案
    _sheet = br.show_sheet(_rows)
    assert "machine_labeled_correct" not in _sheet
    assert "expect_answer_contains" not in _sheet
    assert "问：" in _sheet and "答：" in _sheet
    # 工具名 reviewer 必须被拒
    assert br.apply_labels(_rows, ["对"] * 10, "m49331_daily_review",
                           "20261114")[0] is None
    assert br.apply_labels(_rows, ["对"] * 9, "manual_20261114",
                           "20261114")[0] is None
    # 独立身份回填
    _out, _res = br.apply_labels(_rows, ["对", "错"] + ["对"] * 8,
                                 "manual_20261114", "20261114")
    assert _out is not None and _res["rows"] == 10
    assert _res["human_error_rate"] == 0.1
    assert all(x["reviewed_by"] == "manual_20261114" for x in _out)
    assert all(x["reviewed"] is True for x in _out)
    br.write_back(_r["path"], _out)
    # refresh 不得覆写人工产物
    _rr = dr.create_daily("20261114", 10, _mon, _ev, refresh=True,
                          today="20261114")
    _after = dr._load_review(_rr["path"])
    assert all(x["human_label"] for x in _after)
    assert {str(x["reviewed_by"]) for x in _after} == {"manual_20261114"}


def test_dao1_summary_requires_independent_review(tmp_path):
    """summary 不得再拿机器标签冒充人工复核日。"""
    import tools.m49331_daily_review as dr
    import tools.m49333_blind_review as br
    _mon, _ev = str(tmp_path / "mon"), _fake_eval(tmp_path)
    dr.create_daily("20261113", 10, _mon, _ev, today="20261113")
    _s = dr.summary(_mon, today="20261113")
    assert _s["days"]["20261113"]["independent_review"] is False
    assert _s["consecutive_under_5pct"] == 0, "未盲评的日子不得计入连续天数"
    _p = dr.review_path("20261113", _mon)
    _rows = dr._load_review(_p)
    _out, _ = br.apply_labels(_rows, ["对"] * 10, "manual_20261113", "20261113")
    br.write_back(_p, _out)
    _s2 = dr.summary(_mon, today="20261113")
    assert _s2["days"]["20261113"]["independent_review"] is True
    assert _s2["consecutive_under_5pct"] == 1


def test_dao1_real_two_days_id_sets_differ():
    """真实 data/ 只读：两天 id 集合不同；当日 reviewed_by 非脚本名。"""
    import tools.m49331_daily_review as dr
    _s = dr.summary()
    _13 = {str(r["id"]) for r in dr._load_review(dr.review_path("20261113"))}
    _14 = {str(r["id"]) for r in dr._load_review(dr.review_path(_s["today"]))}
    assert _13 != _14 and not (_13 & _14)
    _rows = dr._load_review(dr.review_path(_s["today"]))
    assert len(_rows) >= 10
    assert all("m49331" not in str(r.get("reviewed_by", "")) for r in _rows)
    assert all(r.get("human_label") == "" for r in _rows), "不得伪造人工标签"


# ───────────────────── 刀2 L2 背压 ─────────────────────
def test_dao2_io_budget_bounds_lock_hold():
    from nucleus.observability.lock_budget import (
        bounded_timeout, io_budget, slow_handler_verdict)
    _b = io_budget(45.0, 45.0)
    assert _b["channel_permit_sec"] == 5.0 and _b["http_sec"] == 10.0
    assert _b["max_lock_hold_sec"] == 15.0 < 90.0
    assert _b["channel_saved_sec"] == 40.0 and _b["http_saved_sec"] == 35.0
    assert bounded_timeout(45.0, 0) == 45.0, "cap<=0 应不启用限时"
    assert slow_handler_verdict(999.0)["slow"] is False
    assert slow_handler_verdict(1001.0)["slow"] is True


def test_dao2_handler_uses_budget_not_raw_timeout():
    _src = open("organs/brain/PulseInnerWorld.py", encoding="utf-8").read()
    assert "lock_budget import io_budget" in _src
    assert 'timeout=_budget["http_sec"]' in _src
    assert 'timeout=_budget["channel_permit_sec"]' in _src
    assert "slow_handler_verdict" in _src
    _info = open("nucleus/field/InfoField.py", encoding="utf-8").read()
    assert "493.33" not in _info, "InfoField 派发/节流核心本批不得改动"


def test_dao2_l2_probe_guards(tmp_path):
    """探针必须拒绝「无流量」「窗口内重启」「拒绝后清零」的假零增量。"""
    import tools.m49333_l2_probe as lp
    _p = str(tmp_path / "l2.jsonl")
    _t0 = time.time() - 7300
    _rows = []
    for _i in range(121):
        _rows.append({"ts": _t0 + _i * 60, "proc_gen": "pidA",
                      "l2_rejected": 0, "l2_overflow_allowed": 0,
                      "published": 100 + _i * 10,
                      "lock_wait_avg_ms": 0.002})
    with open(_p, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r) + "\n")
    _ok = lp.analyze(_p, 2.0)
    assert _ok["checks"]["real_traffic_in_window"] is True
    assert _ok["checks"]["zero_l2_rejections"] is True
    assert _ok["PASS"] is True
    # 窗口内重启 → FAIL
    _rows[60]["proc_gen"] = "pidB"
    with open(_p, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r) + "\n")
    assert lp.analyze(_p, 2.0)["checks"]["no_restart_in_window"] is False
    # 拒绝数曾上升又归零 → max_step 抓到 → FAIL
    _rows[60]["proc_gen"] = "pidA"
    _rows[30]["l2_rejected"] = 5
    with open(_p, "w", encoding="utf-8") as _f:
        for _r in _rows:
            _f.write(json.dumps(_r) + "\n")
    assert lp.analyze(_p, 2.0)["checks"]["zero_l2_rejections"] is False


def test_dao2_real_l2_probe():
    """2h 探针必须**如实**反映窗口，不得把有拒绝的窗口报成 PASS。

    ★493.33 实测：17:46:50→19:45:50 窗口内 19:07 发生知识融合风暴，
    产生 4 次 L2 拒绝 + 307 次超限放行 ⇒ **刀2 门禁未达标**。
    本用例只断言探针的测量完整性（时长/无重启/有流量/不谎报 PASS），
    不伪称 delta=0；门禁失败在交付报告第八节如实列示。
    """
    _p = os.path.join("tmp", "m49333_l2_2h.jsonl")
    if not os.path.isfile(_p):
        pytest.skip("2h 探针尚未产出")
    import tools.m49333_l2_probe as lp
    _r = lp.analyze(_p, 2.0)
    assert _r["checks"]["span_ge_2h"] is True
    assert _r["checks"]["no_restart_in_window"] is True
    assert _r["checks"]["real_traffic_in_window"] is True
    assert _r["checks"]["zero_l2_rejections"] == (_r["l2_rejected_delta"] == 0
                                                   and _r["l2_rejected_max_step"] <= 0)
    assert _r["PASS"] == (_r["checks"]["span_ge_2h"]
                          and _r["checks"]["no_restart_in_window"]
                          and _r["checks"]["real_traffic_in_window"]
                          and _r["checks"]["zero_l2_rejections"]
                          and _r["checks"]["lock_wait_under_1s"])
    assert _r["organ_lock_wait_status"] in ("measured",
                                            "unavailable_pre_fix_live_process")


# ───────────────────── 刀3 影子增量 ─────────────────────
def test_dao3_writer_writes_is_synthetic(tmp_path, monkeypatch):
    from nucleus.self_index import fastpath as fp
    _p = str(tmp_path / "shadow.jsonl")
    monkeypatch.setattr(fp, "_SHADOW_PATH_OVERRIDE", _p, raising=False)
    fp.record_self_query_shadow("胃在哪", {"answer": "胃在左上腹"},
                                source_path="cortex", is_synthetic=False)
    fp.record_self_query_shadow("测试桩", {"answer": "x"},
                                source_path="cortex", origin="synthetic",
                                is_synthetic=True)
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    assert _rows[0]["is_synthetic"] is False
    assert _rows[1]["is_synthetic"] is True
    from nucleus.self_index import shadow_reinit as sr
    assert sr.classify_origin(_rows[0]) == "live"
    assert sr.classify_origin(_rows[1]) == "synthetic"


def test_dao3_is_synthetic_hard_marker_overrides_origin():
    """即便 origin 被误写成 live，is_synthetic=True 也必须是 synthetic。"""
    from nucleus.self_index import shadow_reinit as sr
    _r = {"origin": "live", "source_path": "cortex", "is_synthetic": True}
    assert sr.classify_origin(_r) == "synthetic"
    assert sr.is_production_shadow(_r) is False


def test_dao3_call_sites_propagate():
    _c = open("organs/brain/PulseCortex.py", encoding="utf-8").read()
    assert _c.count("is_synthetic=_m49333_is_synthetic") == 2
    _o = open("nucleus/self_index/offline_local.py", encoding="utf-8").read()
    assert "is_synthetic=False" in _o
    _s = open("nucleus/self_index/shadow_reinit.py", encoding="utf-8").read()
    assert "is_synthetic=True" in _s


def test_dao3_real_live_rows_ge10(tmp_path):
    """当天 live 行 ≥10；且经可审计回填后全部为 is_synthetic=False。

    活体跑修复前代码会持续追加不带该键的新行（实测 15→23），故不要求生产文件
    瞬时全带键；改为把真实文件复制到 tmp 跑一次回填后验证，**不写生产**。
    """
    import shutil
    from nucleus.self_index import shadow_reinit as sr
    import tools.m49333_backfill_synthetic as bf
    _p = os.path.join("data", "monitor", "self_query_shadow.jsonl")
    _start = time.mktime(time.strptime(time.strftime("%Y%m%d"), "%Y%m%d"))
    _rows = sr.read_rows(_p)
    _live = [r for r in _rows if float(r.get("ts") or 0) >= _start
             and r.get("origin") == "live"]
    assert len(_live) >= 10, f"当天 live 影子行仅 {len(_live)} 条"
    assert all(r.get("is_synthetic") is not True for r in _live), \
        "live 行不得被标成合成"
    _tmp = str(tmp_path / "shadow.jsonl")
    shutil.copyfile(_p, _tmp)
    bf.backfill(_tmp, verbose=False)
    _after = sr.read_rows(_tmp)
    _today = [r for r in _after if float(r.get("ts") or 0) >= _start
              and r.get("origin") == "live"]
    assert len(_today) == len(_live), "回填不得增删行"
    assert all(r.get("is_synthetic") is False for r in _today)


def test_dao3_backfill_has_provenance():
    _p = os.path.join("data", "monitor", "self_query_shadow.jsonl")
    _rows = [json.loads(l) for l in open(_p, encoding="utf-8") if l.strip()]
    _bf = [r for r in _rows
           if r.get("is_synthetic_source") == "backfill_from_origin_49333"]
    assert _bf, "回填行应带可审计来源标记"
    assert all(r["is_synthetic"] is False for r in _bf)


# ───────────────────── 刀4 主账截断 ─────────────────────
def test_dao4_cap_pins_applied_and_keeps_newest(tmp_path):
    """3000 条 → ≤2000，applied 与最新条目必须保留。"""
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _p = str(tmp_path / "vl.json")
    _now = time.time()
    _entries = [{"id": f"vl_{i}", "timestamp": _now - 3000 + i,
                 "applied": False, "absorb_trace_id": None} for i in range(3000)]
    _entries[5]["applied"] = True          # 老的 applied 也必须 pin 住
    _entries[-1]["timestamp"] = _now + 10  # 最新
    _entries[1]["id"] = "vl_5"             # 重复 id，应被去重
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump({"version": "v1.0", "entries": _entries}, _f)
    _h = VerificationLearningHub(file_path=_p)
    _h._save()
    _d = json.load(open(_p, encoding="utf-8"))
    _es = _d["entries"]
    assert len(_es) <= 2000, len(_es)
    _ids = {e["id"] for e in _es}
    assert "vl_5" in _ids, "applied 条目不得被截断"
    assert "vl_2999" in _ids, "最新条目不得被截断"
    assert len(_ids) == len(_es), "id 必须去重"


def test_dao4_startup_hook_wired():
    _src = open("main.py", encoding="utf-8").read()
    assert "主账启动截断" in _src
    assert "get_verification_learning_hub" in _src


def test_dao4_real_ledger_cap_invariant(tmp_path):
    """真实 data 的**截断判据**必须成立。

    活体 pid17348 于 17:34 启动、跑的是修复前代码，会持续追加条目（实测
    cap 后 2000→2002）；本批不重启活体（会打断同时在跑的 2h L2 探针）。
    故这里把真实主账复制到 tmp 后跑新代码的 _save()，断言截断判据与
    pin 保全；真实文件的交付时刻数值由 tools/m49333_cap_ledger.py --check
    在验收那一步读取（cap + check 同一步执行，避免漂移）。
    """
    import shutil
    import tools.m49333_cap_ledger as cap
    from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub
    _src = os.path.join("data", "verification_learning.json")
    _dst = str(tmp_path / "vl.json")
    shutil.copyfile(_src, _dst)
    _src_rows = json.load(open(_dst, encoding="utf-8")).get("entries", [])
    _before = len(_src_rows)
    _newest_ts = max(float(e.get("timestamp") or 0) for e in _src_rows)
    _h = VerificationLearningHub(file_path=_dst)
    _h._save()
    _d = json.load(open(_dst, encoding="utf-8"))
    _es = _d["entries"]
    assert _before >= 1
    assert len(_es) <= 2000, len(_es)
    _ids = {e.get("id") for e in _es}
    _rec = json.load(open(os.path.join("data", "self_index",
                                       "ledger_recovery_links.json"),
                          encoding="utf-8"))
    assert all(c.get("vl_id") in _ids for c in _rec.get("chains", {}).values())
    assert sum(1 for e in _es if e.get("applied")) >= 1
    # 最新条目不丢：截断后仍存在截断前的最大 timestamp
    assert any(float(e.get("timestamp") or 0) == _newest_ts for e in _es)


# ───────────────────── 刀5 百炼渠道替换 ─────────────────────
def _channels():
    import config
    return {c["name"]: c for c in config.REMOTE_API_CHANNELS["default_channels"]}


def test_dao5_bailian_swaps_keep_name_priority_enable():
    """刀5：4 个失效百炼渠道只换 model，渠道名/priority 不变且恢复启用。"""
    _chs = _channels()
    _expect = {
        "bailian-deepseek-v41-flash": ("qwen3.7-max-2026-06-08", 3),
        "bailian-glm53": ("glm-5.1", 4),
        "bailian-deepseek-v4-pro": ("qwen-max", 9),
        "bailian-qwen35-flash": ("qwen3.5-plus-2026-02-15", 3),
    }
    for _n, (_m, _p) in _expect.items():
        assert _n in _chs, f"渠道名被改：{_n}"
        assert _chs[_n]["model"] == _m, f"{_n} model 未换：{_chs[_n]['model']}"
        assert _chs[_n]["priority"] == _p, f"{_n} priority 被改：{_chs[_n]['priority']}"
        assert _chs[_n]["enabled"] is True, f"{_n} 未恢复启用"


def test_dao5_new_models_priced_free():
    """刀5：替换后的 4 个模型在单价表为 0.0（免费档）。"""
    import config
    for _m in ("qwen3.7-max-2026-06-08", "glm-5.1", "qwen-max",
               "qwen3.5-plus-2026-02-15"):
        assert _m in config.EVOLUTION_LLM_PRICE_TABLE, f"单价表缺 {_m}"
        assert config.EVOLUTION_LLM_PRICE_TABLE[_m] == 0.0, f"{_m} 单价非 0"


# ───────────────────── 刀6 火山引擎接入 ─────────────────────
def test_dao6_volcengine_channels_present():
    """刀6：新增火山豆包 pro/lite 两渠道，配置齐全且排序合理。"""
    _chs = _channels()
    for _n, _m, _pri in (("volcengine-doubao-pro",
                          "doubao-seed-2-1-pro-260915", 11),
                         ("volcengine-doubao-lite",
                          "doubao-seed-2-1-lite-260915", 12)):
        assert _n in _chs, f"缺少渠道 {_n}"
        _c = _chs[_n]
        assert _c["model"] == _m, f"{_n} model={_c['model']}"
        assert _c["api_url"] == ("https://ark.cn-beijing.volces.com"
                                 "/api/v3/chat/completions")
        # 493.34 刀6：Key 已改回环境变量读取（未设时为 ""，不再硬编码明文）
        import os
        assert _c["api_key"] == os.environ.get("ARK_API_KEY_NEW", ""), \
            "volcengine 渠道应读取 ARK_API_KEY_NEW 环境变量"
        _cfg = open(os.path.join(os.path.dirname(__file__), "..", "config.py"),
                    encoding="utf-8").read()
        assert "ark-d2daf5cb" not in _cfg, "config.py 仍含硬编码 ark Key"
        assert _c["enabled"] is True
        assert _c["priority"] == _pri
    # 排序：> 百炼最大 priority(10)，< 付费官方 deepseek(13)
    _bailian_max = max(c["priority"] for c in _chs.values()
                       if str(c["name"]).startswith("bailian-"))
    _paid_deepseek = _chs["deepseek"]["priority"]
    for _n in ("volcengine-doubao-pro", "volcengine-doubao-lite"):
        _p = _chs[_n]["priority"]
        assert _p > _bailian_max, f"{_n} priority 应在百炼之后"
        assert _p < _paid_deepseek, f"{_n} priority 应在付费 deepseek 之前"


def test_dao6_volcengine_models_priced_free():
    """刀6：两个豆包模型单价 0.0（200万token/日永久免费档）。"""
    import config
    for _m in ("doubao-seed-2-1-pro-260915", "doubao-seed-2-1-lite-260915"):
        assert _m in config.EVOLUTION_LLM_PRICE_TABLE
        assert config.EVOLUTION_LLM_PRICE_TABLE[_m] == 0.0


def test_dao6_probe_targets_all_enabled():
    """刀6：探针目标渠道在 config 中均 enabled（探针不会跳过）。"""
    import tools.m49333_channel_probe as cp
    _chs = _channels()
    for _n in cp.TARGETS:
        assert _n in _chs, f"探针目标 {_n} 不在 REMOTE_API_CHANNELS"
        assert _chs[_n]["enabled"] is True


# ───────────── 刀6(real) 火山 ark-seed-evolving-new 换 Key ─────────────
def test_dao6b_ark_seed_new_key():
    """刀6(real)：既有 ark-seed-evolving-new 换上新 Key 并保留 endpoint。"""
    import os
    _chs = _channels()
    assert "ark-seed-evolving-new" in _chs, "ark-seed-evolving-new 渠道丢失"
    _c = _chs["ark-seed-evolving-new"]
    # 模型即原 endpoint ID（任务书要求 endpoint 不失效就继续用）
    assert _c["model"] == "ep-20261110031549-h59hv", f"model={_c['model']}"
    # 493.34 刀6：Key 已改回环境变量读取（不再硬编码明文）
    assert _c["api_key"] == os.environ.get("ARK_API_KEY_NEW", ""), \
        "ark-seed-evolving-new 应读取 ARK_API_KEY_NEW 环境变量"
    _cfg = open(os.path.join(os.path.dirname(__file__), "..", "config.py"),
                encoding="utf-8").read()
    assert "ark-d2daf5cb" not in _cfg, "config.py 仍含硬编码 ark Key（刀6 未改回环境变量）"
    assert _c["priority"] == 1 and _c["enabled"] is True
    assert "ark.cn-beijing.volces.com" in _c["api_url"]


# ───────────────────── 刀7 魔搭社区接入 ─────────────────────
def test_dao7_modelscope_channels():
    """刀7：既有 modelscope 换 Key + 新增 modelscope-qwen-plus。"""
    import os
    _chs = _channels()
    # 既有渠道换上新 Key
    assert "modelscope" in _chs
    _old = _chs["modelscope"]
    # 493.34 刀6：Key 已改回环境变量读取（不再硬编码明文）
    assert _old["api_key"] == os.environ.get("MODELSCOPE_API_KEY", ""), \
        "既有 modelscope 应读取 MODELSCOPE_API_KEY 环境变量"
    assert _old["model"] == "Qwen/Qwen3.8-Flash-Next" and _old["enabled"] is True
    # 新增渠道
    assert "modelscope-qwen-plus" in _chs, "缺少 modelscope-qwen-plus"
    _c = _chs["modelscope-qwen-plus"]
    assert _c["model"] == "Qwen/Qwen3.5-27B", f"model={_c['model']}"
    assert _c["api_key"] == os.environ.get("MODELSCOPE_API_KEY", ""), \
        "modelscope-qwen-plus 应读取 MODELSCOPE_API_KEY 环境变量"
    _cfg = open(os.path.join(os.path.dirname(__file__), "..", "config.py"),
                encoding="utf-8").read()
    # 仅检查完整明文值缺失（注释里 `ms-ccd9cbd3-...` 带省略号不误伤）
    assert not re.search(r'"ms-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-', _cfg), \
        "config.py 仍含硬编码 modelscope Key 明文值（刀6 未改回环境变量）"
    assert _c["api_url"] == "https://api-inference.modelscope.cn/v1/chat/completions"
    assert _c["enabled"] is True
    # 排序：在火山 ark(p1) 之后、付费 deepseek 之前
    _ark = _chs["ark-seed-evolving-new"]["priority"]
    _paid = _chs["deepseek"]["priority"]
    _p = _c["priority"]
    assert _ark < _p < _paid, f"modelscope-qwen-plus priority={_p} 不在 ark 与付费 deepseek 之间"


def test_dao7_modelscope_priced_free():
    """刀7：魔搭两个模型单价 0.0。"""
    import config
    for _m in ("Qwen/Qwen3.5-27B", "Qwen/Qwen3.8-Flash-Next"):
        assert _m in config.EVOLUTION_LLM_PRICE_TABLE, f"单价表缺 {_m}"
        assert config.EVOLUTION_LLM_PRICE_TABLE[_m] == 0.0


# ───────────────────── 刀8 智谱 GLM-4.7 / GLM-4.5-Air ─────────────────────
def test_dao8_zhipu_channels():
    """刀8：新增 zhipu-glm-47 / zhipu-glm-45-air，配置齐全且优先级正确。"""
    import os
    _zk = os.environ.get("ZHIPU_API_KEY", "")
    _chs = _channels()
    _g47 = _chs.get("zhipu-glm-47")
    _g45 = _chs.get("zhipu-glm-45-air")
    assert _g47 and _g45, "刀8 两个智谱渠道缺失"
    assert _g47["model"] == "glm-4.7" and _g47["quota_limit"] == 5000000
    assert _g45["model"] == "glm-4.5-air" and _g45["quota_limit"] == 12000000
    for _c in (_g47, _g45):
        assert "open.bigmodel.cn" in _c["api_url"]
        # 从 ZHIPU_API_KEY 读取：env 存在时与 env 一致，不存在时为空串（部署配置）
        if _zk:
            assert _c["api_key"] == _zk, "智谱渠道应读取 ZHIPU_API_KEY"
        else:
            assert _c["api_key"] == "", "ZHIPU_API_KEY 未设时应为空串"
        assert _c["enabled"] is True
    # 优先级：glm-47 在 glm-4-flash 之前，glm-45-air 在 glm-4-flash 之后
    # （glm-4-flash 模型挂在名为 `zhipu` 的渠道上，priority 8）
    _flash = _chs["zhipu"]["priority"]
    assert _g47["priority"] < _flash < _g45["priority"], \
        f"优先级顺序错误：glm47={_g47['priority']} flash={_flash} glm45air={_g45['priority']}"


def test_dao8_zhipu_models_priced_free():
    """刀8：两个智谱新模型单价 0.0。"""
    import config
    for _m in ("glm-4.7", "glm-4.5-air"):
        assert _m in config.EVOLUTION_LLM_PRICE_TABLE, f"单价表缺 {_m}"
        assert config.EVOLUTION_LLM_PRICE_TABLE[_m] == 0.0
