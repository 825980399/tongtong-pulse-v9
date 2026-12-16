# -*- coding: utf-8 -*-
import importlib.util, json, os, sys, threading, time
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
_ap_spec = importlib.util.spec_from_file_location(
    "approve_patch_375", os.path.join(ROOT, "tools", "approve_patch.py"))
AP = importlib.util.module_from_spec(_ap_spec); _ap_spec.loader.exec_module(AP)


# ---------------- 刀1 T1-T4 ----------------
def test_t1_is_external_source():
    from organs.body.PulseLiver import PulseLiver as L
    assert L._m272_is_external_source({"source_organ": "控制器"}) is True
    assert L._m272_is_external_source({"source_organ": "PulseController"}) is True
    assert L._m272_is_external_source({"source_organ": "百科查询器"}) is True
    assert L._m272_is_external_source({"source_organ": "控制器", "untrusted": True}) is True
    assert L._m272_is_external_source({"source_organ": "肝", "source_url": "https://example.com/a"}) is True
    assert L._m272_is_external_source({"source_organ": "代码学习", "source": "llm"}) is False
    assert L._m272_is_external_source({"source_organ": "肝"}) is False


class _Kal:
    def __init__(self): self.nodes = []
    def add_node(self, n): self.nodes.append(n)


def _liver():
    from organs.body.PulseLiver import PulseLiver
    lv = PulseLiver.__new__(PulseLiver)
    lv.organ_name = "肝"
    lv.logs = []
    lv._log = lambda lvl, msg, *a, **k: lv.logs.append(str(msg))
    lv.node_pool = object(); lv._kal = _Kal()
    lv._m380_digest_seen = lambda *a, **k: False
    return lv


def test_t2_t3_external_routes():
    for payload in (
        {"content": "量子纠缠在低温测量中呈现出稳定的非局域关联。", "source_organ": "控制器"},
        {"content": "光合作用把太阳光能转化成有机物中的化学能。", "source_organ": "百科查询器",
         "untrusted": True, "source_url": "https://example.com/ref"},
        {"content": "胃通过胃酸和胃蛋白酶分解食物中的蛋白质。", "source_organ": "控制器", "untrusted": True},
    ):
        lv = _liver()
        lv._on_digest_knowledge(payload)
        assert len(lv._kal.nodes) == 1
        n = lv._kal.nodes[0]
        assert str(n.space_path) == "/外部参考/" and n.source == "llm_unverified" and n.promotion_count == 0
        assert any("[493.375 P0-1] 外脑来源分流" in x for x in lv.logs)


def test_t4_self_code_learning_keeps_self_path():
    for payload in (
        {"content": "奥氏体不锈钢在低温环境下仍保持较好韧性。", "source_organ": "代码学习", "source": "llm"},
        {"content": "动平衡实验用于检测旋转部件的质量分布偏差。", "source_organ": "肝"},
    ):
        lv = _liver()
        lv._on_digest_knowledge(payload)
        assert len(lv._kal.nodes) == 1
        n = lv._kal.nodes[0]
        assert str(n.space_path) == "/自我理解/消化知识" and n.source != "llm_unverified"


# ---------------- 刀2 T5-T12 ----------------
def _wait_until(cond, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_t5_bounded_reject(caplog):
    from nucleus.async_ops import BoundedAsyncExecutor
    ex = BoundedAsyncExecutor(max_workers=1, max_queue=1)
    gate = threading.Event(); started = threading.Event(); ran = []
    def _a():
        started.set(); gate.wait(2.0); ran.append("A")
    try:
        r1 = ex.submit("A", _a)
        assert r1["status"] == "accepted" and started.wait(2.0)
        r2 = ex.submit("B", lambda: ran.append("B"))
        assert r2["status"] == "accepted"
        with caplog.at_level("WARNING", logger="pulse"):
            r3 = ex.submit("C", lambda: ran.append("C"))
        assert r3["status"] == "rejected" and r3["reason"] == "queue_full"
        assert any("A127_ASYNC_REJECT" in r.message for r in caplog.records)
        gate.set()
        assert _wait_until(lambda: "B" in ran)
        assert "C" not in ran
    finally:
        ex.shutdown()


def test_t6_same_key_single_flight():
    from nucleus.async_ops import BoundedAsyncExecutor
    ex = BoundedAsyncExecutor(max_workers=1, max_queue=4)
    gate = threading.Event(); started = threading.Event(); ran = []
    def _a():
        started.set(); gate.wait(2.0); ran.append("A")
    try:
        ex.submit("cid-dup", _a)
        assert started.wait(2.0)
        assert ex.submit("cid-dup", lambda: ran.append("X"))["dedup"] is True
        assert ex.submit("cid-dup", lambda: ran.append("Y"))["dedup"] is True
        assert ran == []
        gate.set()
        assert _wait_until(lambda: ran.count("A") == 1 and "cid-dup" not in ex._pending)
        r = ex.submit("cid-dup", lambda: ran.append("A2"))
        assert r.get("dedup") is False
        assert _wait_until(lambda: "A2" in ran)
    finally:
        ex.shutdown()


def test_t7_exception_isolated(caplog):
    from nucleus.async_ops import BoundedAsyncExecutor
    ex = BoundedAsyncExecutor(max_workers=1, max_queue=2)
    done = []
    try:
        with caplog.at_level("ERROR", logger="pulse"):
            ex.submit("bad", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
            assert _wait_until(lambda: "bad" not in ex._pending)
        assert any("A127_ASYNC_ERROR" in r.message for r in caplog.records)
        ex.submit("ok", lambda: done.append(1))
        assert _wait_until(lambda: done == [1])
    finally:
        ex.shutdown()


def test_t8_deadline_discard(caplog):
    from nucleus.async_ops import BoundedAsyncExecutor
    ex = BoundedAsyncExecutor(max_workers=1, max_queue=2)
    done = []; tout = []; after = []
    try:
        with caplog.at_level("WARNING", logger="pulse"):
            ex.submit("slow", lambda: (time.sleep(0.4), "late")[1],
                      deadline_s=0.1, on_done=lambda r: done.append(r),
                      on_timeout=lambda: tout.append(1))
            assert _wait_until(lambda: tout == [1])
        assert done == [] and any("A127_ASYNC_TIMEOUT" in r.message for r in caplog.records)
        ex.submit("fast", lambda: after.append(1))
        assert _wait_until(lambda: after == [1])
    finally:
        ex.shutdown()


def _fake_ctl(monkeypatch, tmp_path, *, flag, browser=None, fetch=None, perm=None):
    import config
    from organs.motor.PulseController import PulseController
    monkeypatch.setattr(config, "A127_ASYNC_OPEN_URL", flag, raising=False)
    monkeypatch.setattr(config, "RUNTIME_PARAMS", {"search_cooldown_seconds": 0,
        "search_max_per_hour": 100}, raising=False)
    c = PulseController.__new__(PulseController)
    c._load_level_lock = threading.Lock(); c._load_level = "light"
    c._last_deep_search_time = 0.0
    c._permission_config = {"operation_cooldown_seconds": 0, "max_url_opens_per_hour": 100}
    c._url_open_hour_count = 0; c._url_open_hour_start = 0; c._last_url_open_time = 0
    c._operation_count = 0; c._url_open_count = 0
    c.audits = []; c.digests = []; c.logs = []
    c._log = lambda lvl, msg, *a, **k: c.logs.append(str(msg))
    c._get_config = lambda k, d=True: d
    c._m49394_redact_url = lambda u: u
    c._extract_web_time = lambda content, url: 123.0
    c._is_low_quality_direction = lambda t: (False, "")
    c._select_best_search_url = lambda url, reason: url
    c._write_audit = lambda *a, **k: c.audits.append((a, k))
    c._emit_digest = lambda *a, **k: c.digests.append((a, k))
    c._check_permission = perm or (lambda *a, **k: True)
    c._m49395_outbound_allowed = lambda *a, **k: (True, "")
    c._open_browser_url = browser or (lambda url: True)
    c._fetch_url_text = fetch or (lambda url: "这是真实中文网页正文内容，用于验证抓取与摘要。")
    return c


def test_t9_flag_off_sync_behavior(monkeypatch, tmp_path):
    def fetch(url):
        time.sleep(0.2)
        return "这是真实中文网页正文内容，用于验证开关关闭时同步抓取。"
    c = _fake_ctl(monkeypatch, tmp_path, flag=False, fetch=fetch)
    t0 = time.time()
    r = c._on_open_url({"url": "https://example.com/a", "reason": "测试"})
    dt = time.time() - t0
    assert dt >= 0.2 and r["status"] == "success"
    assert len(c.digests) == 1
    assert sum(1 for a, k in c.audits if a[2] == "success") == 1


def test_t10_flag_on_async_accept_and_worker_side_effects(monkeypatch, tmp_path):
    import nucleus.async_ops as AO
    AO.reset_default_executor_for_tests()
    def browser(url):
        time.sleep(0.3); return True
    c = _fake_ctl(monkeypatch, tmp_path, flag=True, browser=browser)
    try:
        t0 = time.time()
        r = c._on_open_url({"url": "https://example.com/b", "reason": "异步测试"})
        dt = time.time() - t0
        assert dt < 0.1 and r["status"] == "accepted" and r.get("async") is True
        assert _wait_until(lambda: len(c.digests) == 1 and len(c.audits) >= 1, 3.0)
        assert len(c.digests) == 1
        args, kw = c.digests[0]
        assert kw.get("source_url") == "https://example.com/b" and kw.get("untrusted") is True
        assert sum(1 for a, k in c.audits if a[2] == "success") == 1
        time.sleep(0.1)
        assert len(c.digests) == 1
    finally:
        AO.reset_default_executor_for_tests()


def test_t11_flag_on_precheck_rejects_and_recursion_single_submit(monkeypatch, tmp_path):
    import nucleus.async_ops as AO
    submitted = []
    class _Ex:
        def submit(self, key, fn, *a, **k):
            submitted.append(key); return {"status": "accepted", "dedup": False}
    monkeypatch.setattr(AO, "get_default_executor", lambda: _Ex())
    c = _fake_ctl(monkeypatch, tmp_path, flag=True, perm=lambda *a, **k: False)
    r = c._on_open_url({"url": "https://example.com/denied", "reason": "拒绝测试"})
    assert r["status"] == "blocked"
    assert sum(1 for a, k in c.audits if a[2] == "denied") == 1
    assert submitted == []
    # 引用自递归只提交一次
    c2 = _fake_ctl(monkeypatch, tmp_path, flag=True)
    called_deep = []
    c2._search_deep = lambda *a, **k: called_deep.append(1)
    r2 = c2._on_open_url({"url": "https://www.baidu.com/s?wd=test",
                          "reason": "测试", "deep_search": True, "search_topic": "的拼音"})
    assert r2["status"] == "accepted" and called_deep == [] and len(submitted) == 1


def test_t12_flag_on_queue_full_rejects(monkeypatch, tmp_path):
    import nucleus.async_ops as AO
    ex = AO.BoundedAsyncExecutor(max_workers=1, max_queue=1)
    gate = threading.Event(); started = threading.Event()
    def _blk():
        started.set(); gate.wait(3.0)
    monkeypatch.setattr(AO, "get_default_executor", lambda: ex)
    try:
        ex.submit("block", _blk)
        assert started.wait(2.0)
        assert ex.submit("filler", lambda: time.sleep(0.2))["status"] == "accepted"
        browser_called = []
        c = _fake_ctl(monkeypatch, tmp_path, flag=True,
                      browser=lambda url: browser_called.append(url) or True)
        r = c._on_open_url({"url": "https://example.com/full", "reason": "队列满测试"})
        assert r["status"] == "rejected" and r["reason"] == "async_queue_full"
        assert any(k.get("detail") == "async_queue_full" for a, k in c.audits)
        assert browser_called == []
    finally:
        gate.set()
        ex.shutdown()


# ---------------- 刀3 T13-T15 ----------------
def _approve_fixture(tmp_path, file_path):
    d = tmp_path / "data" / "patches"; d.mkdir(parents=True)
    pp = d / "pending_patches.json"; tp = d / "approval_trace.jsonl"
    rows = [{"id": "patch_llm_test_375", "file": file_path, "applied": False,
             "status": "verified", "original_code": "x = 1", "modified_code": "x = 2"}]
    pp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    tp.write_text("", encoding="utf-8")
    return pp, tp


def test_t13_core_without_ack_rejected(tmp_path, capsys):
    pp, tp = _approve_fixture(tmp_path, "main.py")
    b0, t0 = pp.read_bytes(), tp.read_bytes()
    with pytest.raises(ValueError) as ei:
        AP.approve(str(tmp_path), "patch_llm_test_375", "星轨", "人工裁定可批")
    msg = str(ei.value)
    assert "核心文件" in msg and "核心+人工" in msg and "--core-ack" in msg
    assert pp.read_bytes() == b0 and tp.read_bytes() == t0
    rc = AP.main(["patch_llm_test_375", "--operator", "星轨", "--reason", "人工裁定可批",
                  "--root", str(tmp_path)])
    assert rc == 2 and pp.read_bytes() == b0 and tp.read_bytes() == t0


def test_t14_core_with_ack_dual_tags(tmp_path, capsys):
    pp, tp = _approve_fixture(tmp_path, "main.py")
    rc = AP.main(["patch_llm_test_375", "--operator", "星轨", "--reason", "人工裁定可批",
                  "--core-ack", "--root", str(tmp_path)])
    assert rc == 0
    row = json.loads(pp.read_text(encoding="utf-8"))[0]
    assert row["core_manual"] is True and row["core_manual_tag"] == "核心+人工"
    assert row["strong_verify_required"] is True and row["core_ack_by"] == "星轨" and "core_ack_at" in row
    tr = json.loads(tp.read_text(encoding="utf-8").splitlines()[0])
    assert tr["core_file"] is True and tr["core_manual"] is True
    assert tr["strong_verify_required"] is True and tr["tag"] == "核心+人工" and tr["core_ack"] is True


def test_t15_noncore_unchanged(tmp_path):
    pp, tp = _approve_fixture(tmp_path, "organs/body/PulseMouth.py")
    r = AP.approve(str(tmp_path), "patch_llm_test_375", "星轨", "人工裁定可批")
    assert r["status"] == "approved"
    row = json.loads(pp.read_text(encoding="utf-8"))[0]
    tr = json.loads(tp.read_text(encoding="utf-8").splitlines()[0])
    for k in ("core_manual", "core_manual_tag", "strong_verify_required", "core_ack_by", "core_ack_at"):
        assert k not in row
    for k in ("core_file", "core_manual", "strong_verify_required", "tag", "core_ack"):
        assert k not in tr
    assert row["applied"] is True and row["status"] == "approved" and tr["approved"] is True
