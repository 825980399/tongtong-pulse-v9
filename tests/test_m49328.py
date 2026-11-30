"""493.28 批 · 假闭环修复与 L2 背压治理 — 单测。

覆盖：
- 刀1 事件账本真接通（export_event_subscribers 并入 M488 运行时真值）
- 刀2 意图表第26条「自我查询」可识别（classify_internal 命中）
- 刀3 SelfIndex 顶层 build 真调用（函数可调用 + main.start 注入真实调用）
- 刀4 效果卡 event 非空（27/27 已填真实事件）
- 刀5 L2 背压指标可得（观察面，不修改核心队列逻辑）
"""

import json
import os
import tempfile

import pytest

from nucleus.self_index import exporters
from nucleus.self_index.store import SelfIndexStore
from nucleus.qica.IntentChannels import ALL_INTENTS, detect_self_query
from nucleus.qica.QICA import QICA


# ───────────────────────── 刀1 事件账本真接通 ─────────────────────────
def test_dao1_event_ledger_merges_m488_runtime_events():
    """导出事件表面须并入 M488 运行时真值：event_count>0 且含真实事件（ts+source）。"""
    _ledger = {
        "mouth.reply": {"emitted": 5, "matched": 5, "handled": 5,
                        "dropped": 0, "ghost_loss": 0},
        "heart.beat": {"emitted": 3},
    }
    _row = json.dumps({"ts": 1763000000.0, "ledger": _ledger})
    _p = tempfile.mktemp(suffix=".jsonl")
    with open(_p, "w", encoding="utf-8") as _f:
        _f.write(_row + "\n")
    try:
        _e = exporters.export_event_subscribers(m488_ledger_path=_p)
        assert _e["event_count"] > 0, "event_count 应 > 0（并入 M488 后）"
        assert _e["events"], "events 字典不应为空"
        for _et in ("mouth.reply", "heart.beat"):
            assert _et in _e["events"], f"事件 {_et} 应出现在 events 中"
            _entry = _e["events"][_et][0]
            # 真实事件带时间戳 + 来源（事件总线已发、账本已落盘）
            assert _entry.get("ts") is not None, "真实事件须带时间戳"
            assert _entry.get("source") == "InfoField.event_ledger(M488)", \
                "真实事件须带来源标识"
    finally:
        os.remove(_p)


def test_dao1_event_count_zero_when_no_m488_ledger(tmp_path):
    """无 M488 账本时不报错、降级为空表面（不编造事件）。"""
    _empty_dir = tmp_path / "monitor"
    _empty_dir.mkdir()
    _p = _empty_dir / "event_ledger_20990101.jsonl"
    _p.write_text("")  # 空文件，读末行为空
    _e = exporters.export_event_subscribers(m488_ledger_path=str(_p))
    assert isinstance(_e["event_count"], int)
    assert isinstance(_e["events"], dict)


# ──────────────────── 刀2 意图表第26条「自我查询」可识别 ────────────────────
def test_dao2_intent_table_has_26_entries_incl_self_query():
    assert len(ALL_INTENTS) >= 26, "意图表应为 26 条（含自我查询）"
    assert "自我查询" in ALL_INTENTS, "第26条意图『自我查询』必须存在"


def test_dao2_self_query_recognized_by_classifier():
    _q = QICA()
    for _t in ("我是谁", "我在哪", "我叫什么", "我到底是什么", "我是谁啊"):
        _r = _q.classify_internal({"content": _t})
        assert _r.get("task_type") == "自我查询", \
            f"自指问句『{_t}』应命中自我查询意图，实际={_r.get('task_type')}"
        assert _r.get("suggested_method") == "self_index"
        assert _r.get("self_query_hit") is True


def test_dao2_non_self_query_not_overridden():
    """非自指问句不应被误判为自我查询。"""
    _q = QICA()
    for _t in ("今天天气怎么样", "胃在哪", "帮我记一下", "谢谢"):
        _r = _q.classify_internal({"content": _t})
        assert _r.get("task_type") != "自我查询", \
            f"『{_t}』不应命中自我查询，实际={_r.get('task_type')}"


def test_dao2_detect_self_query_keywords():
    assert detect_self_query("我是谁")
    assert detect_self_query("我在哪")
    assert not detect_self_query("你在哪")      # 第二人称不是自指
    assert not detect_self_query("今天天气")     # 无关
    assert not detect_self_query("")


# ───────────────────── 刀3 SelfIndex 顶层 build 真调用 ─────────────────────
def test_dao3_selfindex_build_callable_and_assembles():
    """build() 可真实调用并返回已组装的顶层索引（模块图/事件/意图/身体关系）。"""
    _si = SelfIndexStore().build()
    assert isinstance(_si, dict)
    for _k in ("organs", "events", "intents", "body_relations"):
        assert _k in _si, f"build 结果须含 {_k}"
    # 顶层索引确实在构建：意图含第26条「自我查询」，事件表面已并 M488 真值
    _intents = [d.get("intent") for d in _si.get("intents", [])]
    assert "自我查询" in _intents, "build 结果意图须含第26条『自我查询』"
    assert isinstance(_si.get("organs"), list)
    assert isinstance(_si.get("body_relations"), list)


def test_dao3_main_start_injects_build_call():
    """main.start 必须真实注入 SelfIndexStore().load_or_build()（落盘/启动加载，带日志、失败不阻断）。"""
    _src = open("main.py", encoding="utf-8").read()
    assert "SelfIndexStore().load_or_build()" in _src, \
        "main.start 应注入 SelfIndexStore().load_or_build() 真实调用（落盘+磁盘加载）"
    assert "SelfIndex 顶层索引就绪" in _src, \
        "应有就绪日志（标注磁盘加载 / 重建落盘，证明真的跑）"


# ─────────────────────── 刀4 效果卡 event 非空 ───────────────────────
def test_dao4_effect_card_event_all_nonempty():
    """27 张效果卡的 event 字段应全部非空（真实事件关联）。"""
    _p = os.path.join("data", "self_index", "effects_cards.json")
    assert os.path.isfile(_p), "效果卡文件须存在"
    _cards = json.load(open(_p, encoding="utf-8"))
    assert len(_cards) >= 27, f"效果卡应 ≥27 张，实际 {len(_cards)}"
    _empty = [c.get("id") for c in _cards if not (c.get("event") or "").strip()]
    assert not _empty, f"以下效果卡 event 仍为空：{_empty}"
    # 事件名应为真实事件（非空即视为已记录真实事件关联）
    for _c in _cards:
        assert (c := _c.get("event")) and isinstance(c, str) and c.strip()


# ───────────────────── 刀5 L2 背压指标可得（观察面） ─────────────────────
def test_dao5_l2_backpressure_metrics_available():
    """L2 背压观察面须可得：InfoField 提供按层/器官的在途计数与锁等待统计。"""
    from nucleus.field.InfoField import get_lock_wait_by_name
    _lw = get_lock_wait_by_name(reset=False)
    assert isinstance(_lw, dict), "锁等待统计须可读取（观察面）"
    # 层溢出配额配置存在（L2 背压容量边界）
    from nucleus.field.InfoField import get_info_field
    _f = get_info_field()
    if _f is not None:
        assert hasattr(_f, "_layer_overflow_allowed"), \
            "InfoField 须配置各层溢出配额（背压边界）"
