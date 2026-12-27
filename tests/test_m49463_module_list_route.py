# -*- coding: utf-8 -*-
"""493.463 ①：`系统里有哪些模块` 活体路由收口（模块清单/数量类自我查询放行）。

覆盖：7 条正向模块清单问句 skip=False + module.list；Cortex 内存桩路由返回
module.list 回答而非诚实兜底；不抢已有路由（事件订阅/模块位置/器官清单/模块计数）；
3 条技术/代码负向问句不误入 module.list；正/负样本逐条统计；不写生产 data/logs。
"""
from __future__ import annotations

import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.self_index import fastpath as FP
from nucleus.self_index.fastpath import fastpath_should_skip, self_query_fastpath_explain
from organs.brain.PulseCortex import PulseCortex

_POS_QUERIES = [
    "系统里有哪些模块",
    "系统有哪些模块？",
    "请列出所有模块",
    "当前系统模块清单",
    "模块列表",
    "模块目录",
    "列出模块",
]
_NEG_QUERIES = [
    "这个模块怎么设计",
    "模块加载失败怎么办",
    "如何设计模块系统",
]
_ROUTE_EXPECT = {
    "哪些器官监听脉冲批次": "event.subscribe",
    "哪个文件定义了 InfoField": "module.location",
    "哪个文件定义了InfoField": "module.location",
    "你有哪些器官": "organ.list",
    "系统里有哪些器官": "organ.list",
    "系统里有几个模块": "module.count",
    "系统有多少模块": "module.count",
}


def _cortex():
    c = PulseCortex.__new__(PulseCortex)
    c._m387_user_turn_open = {}
    c._pending_messages = {}
    c._pending_inner_world = {}
    c._delegate_pending = {}
    c._remediation_pending = set()
    c._m345_lock = threading.Lock()
    c._m345_dialog_ctx = {}
    c._max_pending = 20
    c._correlation_counter = 0
    c._decision_count = 0
    c.qica = object()
    c.inner_world = None
    c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._log_ignored_exception = lambda *a, **k: c.logs.append("ignored:" + str(a))
    c._m487_dialog_trace = lambda *a, **k: None
    c.emits = []
    c._emit = lambda et, payload=None, **k: c.emits.append((et, dict(payload or {}), k))
    c._cleanup_pending = lambda: None
    c._dialog_register_input = lambda cid: {"action": "dispatch"}
    c._m49313_context_organ = lambda user=None: None
    return c


# ================================================================ T01
def test_t01_positive_module_list_queries_skip_false_and_module_list():
    n_pos = 0
    hit = 0
    for q in _POS_QUERIES:
        n_pos += 1
        assert fastpath_should_skip(q) is False, q
        r = self_query_fastpath_explain(q)
        assert isinstance(r, dict), q
        assert r.get("action_id") == "module.list", (q, r.get("action_id"))
        ans = str(r.get("answer") or "")
        assert "模块" in ans and ("收录" in ans or "示例" in ans), (q, ans)
        assert "未收录" not in ans, (q, ans)
        hit += 1
    assert n_pos == 7 and hit == 7
    # 模块数量问句仍走 module.count（不被 module.list 抢走）
    for q in ("系统里有几个模块", "系统有多少模块"):
        assert fastpath_should_skip(q) is False, q
        r = self_query_fastpath_explain(q)
        assert r.get("action_id") == "module.count", (q, r.get("action_id"))


# ================================================================ T02
def test_t02_existing_routes_not_stolen_and_negatives_skip():
    for q, aid in _ROUTE_EXPECT.items():
        r = self_query_fastpath_explain(q)
        assert isinstance(r, dict), q
        assert r.get("action_id") == aid, (q, r.get("action_id"), aid)
    for q in _NEG_QUERIES:
        assert fastpath_should_skip(q) is True, q
        r = self_query_fastpath_explain(q)
        assert (r or {}).get("action_id") != "module.list", (q, r)


# ================================================================ T03
def test_t03_cortex_route_level_module_list_not_honest_fallback(monkeypatch):
    monkeypatch.setattr(FP, "record_self_query_shadow", lambda *a, **k: None)
    monkeypatch.setattr(FP, "fastpath_gray_hit", lambda *a, **k: True)
    seen = []
    _orig_explain = FP.self_query_fastpath_explain

    def _spy_explain(q, user_name=None):
        r = _orig_explain(q, user_name=user_name)
        seen.append((q, (r or {}).get("action_id")))
        return r

    monkeypatch.setattr(FP, "self_query_fastpath_explain", _spy_explain)
    c = _cortex()
    for i, q in enumerate(_POS_QUERIES):
        c.emits.clear()
        r = c._on_chat_message({
            "content": q, "user_name": "小林",
            "correlation_id": f"cid-463-pos-{i}", "session_id": "sid-463",
        })
        assert isinstance(r, dict) and r.get("status") == "self_index_fastpath", (q, r)
        spoke = [p for _et, p, _k in c.emits if p.get("reasoning_path") == "self_query_fastpath"]
        assert spoke, (q, c.emits)
        ans = str(spoke[-1].get("content") or "")
        assert "模块" in ans and "收录" in ans, (q, ans)
        assert "没有可靠的知识" not in ans, (q, ans)
    # 不误抢已有路由
    for q, expected_aid in _ROUTE_EXPECT.items():
        c.emits.clear()
        r = c._on_chat_message({
            "content": q, "user_name": "小林",
            "correlation_id": f"cid-463-route-{abs(hash(q)) % 100000}",
            "session_id": "sid-463",
        })
        assert isinstance(r, dict), (q, r)
        assert any(aid == expected_aid for _q, aid in seen if _q == q), (q, expected_aid, seen)
        spoke = [p for _et, p, _k in c.emits if p.get("reasoning_path") == "self_query_fastpath"]
        if spoke:
            assert "当前模块图收录" not in str(spoke[-1].get("content") or "") \
                or expected_aid == "module.count"
    # 技术负向句不得进入 fastpath explain / 不得出 module.list
    for i, q in enumerate(_NEG_QUERIES):
        c.emits.clear()
        r = c._on_chat_message({
            "content": q, "user_name": "小林",
            "correlation_id": f"cid-463-neg-{i}", "session_id": "sid-463",
        })
        assert not any(_q == q for _q, _aid in seen), (q, seen)
        assert isinstance(r, dict)
        assert all(p.get("reasoning_path") != "self_query_fastpath"
                   for _et, p, _k in c.emits), (q, c.emits)
        assert "当前模块图收录" not in " ".join(
            str(p.get("content") or "") for _et, p, _k in c.emits), q
    assert len(_POS_QUERIES) == 7 and len(_ROUTE_EXPECT) == 7 and len(_NEG_QUERIES) == 3
