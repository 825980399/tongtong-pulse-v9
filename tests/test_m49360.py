"""493.60 批 · gate5 双栏 + 90 条生成 + 7 类 fastpath + L2 账本 + manifest v2 + tracemalloc。"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.state_committer import StateCommitter  # noqa: E402
from tools import m49353_cutover_gate as gate  # noqa: E402
from tools import m49360_gate3_sample_gen as gen  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as _f:
        for _r in rows:
            _f.write(json.dumps(_r, ensure_ascii=False) + "\n")


# ── 刀1：gate5 双栏（历史 8.79× 不再当当前阻塞） ──

def test_m49360_knife1_gate5_dual_columns(tmp_path, monkeypatch):
    _mon = os.path.join(str(tmp_path), "monitor")
    os.makedirs(_mon, exist_ok=True)
    with open(os.path.join(str(tmp_path), "m49356_replay_eval.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"latency_p95_ms": 33.0}, _f)
    with open(os.path.join(str(tmp_path), "m49359_gate5_bench.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"verdict": "historic_tail", "replay_now_p95_ms": 46.7,
                   "ratio_now_vs_offline": 1.05, "today_live_rows": 0}, _f)
    _write_jsonl(os.path.join(_mon, "self_query_shadow.jsonl"),
                 [{"origin": "live", "source_path": "cortex", "elapsed_ms": 291}
                  for _ in range(6)])
    monkeypatch.setattr(gate, "_TMP", str(tmp_path))
    monkeypatch.setattr(gate, "_DATA", str(tmp_path))
    _ok, _detail = gate._gate5()
    assert "当前 replay" in _detail and "历史 live" in _detail, _detail
    assert "1.05" in _detail and "8.8" in _detail
    # ★493.65 刀2：新口径去掉 live 硬卡——今天 live=0 但当前 replay bench 达标（1.05×）
    #   即 PASS，today live 只展示不卡。
    assert _ok is True, _detail
    assert "仅记录，不卡" in _detail


# ── 刀2：90 条生成（不碰 split） ──

def test_m49360_knife2_gen_90_rows(tmp_path):
    _p = str(tmp_path / "eval_review_test.jsonl")
    _r = gen.gen(_p, "20261118")
    assert _r["replay_rows"] == 60 and _r["constructed_rows"] == 30
    assert _r["total"] == 90
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    assert len(_rows) == 90
    assert {r["answer_source"] for r in _rows} == {"replay", "constructed"}
    assert all(r.get("ts") and r.get("proc_gen") for r in _rows)
    assert all(not str(r.get("human_label") or "").strip() for r in _rows)
    assert all("auto_label" not in r for r in _rows)


def test_m49360_knife2_split_untouched():
    _p = os.path.join(_ROOT, "tmp", "m49357_replay_17_split.jsonl")
    if not os.path.isfile(_p):
        import pytest
        pytest.skip("split 文件缺失")
    _rows = [json.loads(_l) for _l in open(_p, encoding="utf-8") if _l.strip()]
    assert len(_rows) == 17
    assert sum(1 for r in _rows if str(r.get("human_label") or "").strip()) == 17


# ── 刀3：7 类 fastpath ──

def test_m49360_knife3_seven_classes():
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    _expect = {
        "叫我什么": "self.identity",
        "A跟B有关系吗": "out_of_scope",   # ★493.61 刀3：占位符问法明确超边界
        "关掉C有什么后果": "module.effect",
        # ★493.72 刀3：订阅类统一走 event.subscribe（带发出方事实），不再 .list
        "谁监听mouth": "event.subscribe",
        # 「订阅了哪些事件」没有具体事件名 → 走 not_found 分支（诚实说明）
        "订阅了哪些事件": "event.subscribe.not_found",
        "用户B的它": "coref.ambiguous",
        "Cortex连肝": "module.relation",
    }
    for _q, _aid in _expect.items():
        _r = f(_q)
        assert _r.get("action_id") == _aid, f"{_q} -> {_r.get('action_id')}（应 {_aid}）"
        # 关键：不得再兜底答代码路径
        assert ".py" not in str(_r.get("answer") or ""), f"{_q} 仍在答代码路径"


def test_m49360_knife3_no_blank_answer():
    from nucleus.self_index.fastpath import self_query_fastpath_explain as f
    for _q in ("叫我什么", "订阅了哪些事件", "用户B的它"):
        assert f(_q).get("answer"), f"{_q} 应有答案"


# ── 刀4：L2 普通拒绝补账本 ──

def test_m49360_knife4_l2_reject_records_ledger():
    _p = os.path.join(_ROOT, "nucleus", "field", "InfoField.py")
    _src = open(_p, encoding="utf-8").read()
    assert '_m488_record_drop(event_type, "reject_layer")' in _src, \
        "普通拒绝分支必须写事件账本"
    assert "legacy_unattributed" in _src, "历史 784 次必须如实暴露"
    assert "_m49361_read_legacy_rejected" in _src   # ★493.61 刀2：改读启动快照


# ── 刀5：manifest v2 多对象 + emotion ──

def test_m49360_knife5_manifest_v2_multi_object(tmp_path):
    _life = StateCommitter(str(tmp_path / "life.json"),
                           wal_path=str(tmp_path / "life.wal"),
                           manifest_path=str(tmp_path / "manifest.json"))
    _life.commit({"state": "静默"})
    _mf = json.load(open(tmp_path / "manifest.json", encoding="utf-8"))
    assert _mf["schema"] == "state_manifest/2"
    assert "life_state" in _mf["states"]
    assert _mf["version"] == 1, "v1 兼容字段必须保留"

    _emo = StateCommitter(str(tmp_path / "emo.json"), object_name="emotion_state",
                          wal_path=str(tmp_path / "emo.wal"),
                          manifest_path=str(tmp_path / "manifest.json"))
    _emo.commit({"emotion": "满足", "intensity": 0.4})
    _mf2 = json.load(open(tmp_path / "manifest.json", encoding="utf-8"))
    assert set(_mf2["states"]) == {"life_state", "emotion_state"}, _mf2["states"]
    # 各自读回只拿自己的对象
    assert _life.read_manifest()["version"] == 1
    assert _emo.read_manifest()["version"] == 1


def test_m49360_knife5_v1_manifest_compatible(tmp_path):
    """v1 manifest 仍可读（归一化不炸）。"""
    _p = tmp_path / "manifest.json"
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump({"schema": "state_manifest/1", "object": "life_state",
                   "version": 3, "last_seq": 3, "sha256": "abc", "ts": 1.0}, _f)
    _c = StateCommitter(str(tmp_path / "life.json"),
                        wal_path=str(tmp_path / "life.wal"),
                        manifest_path=str(_p))
    _mf = _c.read_manifest()
    assert _mf.get("version") == 3 and _mf.get("sha256") == "abc"


# ── 刀6：tracemalloc 常驻 ──

def test_m49360_knife6_tracemalloc_method():
    _p = os.path.join(_ROOT, "organs", "core", "PulseMetricsCollector.py")
    _src = open(_p, encoding="utf-8").read()
    assert "_m49360_tracemalloc_sample" in _src
    assert "_out[\"tracemalloc\"]" in _src
    assert "600.0" in _src, "★493.61 刀5：降频到 10min"
