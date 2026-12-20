# -*- coding: utf-8 -*-
import ast
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nucleus.semantic import M493392ShadowReplay as R  # noqa: E402
from nucleus.semantic import M493392ShadowMetrics as M  # noqa: E402


def _rec(**over):
    d = {
        "user_question": "小林 请解释 /var/log/x 里的报错",
        "user_name": "小林",
        "correlation_id": "cid-raw-123",
        "ts": 1797744000.0,
        "answer_preview": "RAW_ANSWER_SHOULD_NOT_LEAK",
        "semantic_mapping_version": "v1_20261219",
        "qica_intent_raw": "概念解释",
        "qica_intent_mapped": "知识",
        "mapping_fallback": False,
        "reject_shadow": True,
        "reject_reasons": ["low_conf", "low_conf", "llm_no_valid_support"],
        "llm_used": True,
        "llm_gate_reason": "conf_gap",
        "llm_shadow_intent": "概念解释",
        "self_index_path": "",
        "intent_confidence": 0.22,
        "knowledge_paths": ["/知识/RAW_PATH"],
        "context_summary": "RAW_CONTEXT_SHOULD_NOT_LEAK",
    }
    d.update(over)
    return d


# ---------------- T1 脱敏/归一化 ----------------
def test_t1_mask_and_normalize():
    raw = (
        "小林 你好 https://example.com/a?b=1 www.foo.com user@example.com "
        "192.168.1.10 D:\\a\\b.txt /var/log/x 13800138000 "
        "sk-abcdefghijk12345 Bearer tok123456 AKIAABCDEFGHIJKLMNOP 光合作用")
    m = R.mask_question(raw, "小林")
    assert isinstance(m, str)
    assert "小林" not in m and "<user_name>" in m
    for ph in ("<url>", "<email>", "<ip>", "<path>", "<phone>", "<secret>"):
        assert ph in m, (ph, m)
    for bad in ("example.com", "user@example.com", "192.168.1.10", "D:\\a\\b.txt",
                "/var/log/x", "13800138000", "sk-abcdefghijk12345", "tok123456",
                "AKIAABCDEFGHIJKLMNOP"):
        assert bad not in m, (bad, m)
    assert "光合作用" in m
    # 幂等
    m2 = R.mask_question(m, "小林")
    assert m2 == m
    assert "  " not in m and m == m.strip()
    # normalize: NFKC / 去开头曈曈+标点 / 去标点空白 / casefold
    n1 = R.normalize_question("曈曈， 光合 作用！Hello")
    assert n1 == "光合作用hello", n1
    assert R.normalize_question("光合作用") == "光合作用"
    assert R.normalize_question("曈曈： 你好　世界。") == "你好世界"
    # q_hash 对空白/标点同值且不同原文
    h1 = hashlib.sha256(R.normalize_question("曈曈，光合 作用！").encode()).hexdigest()
    h2 = hashlib.sha256(R.normalize_question("光合作用").encode()).hexdigest()
    assert h1 == h2
    assert R.normalize_question("A B") == "ab"


# ---------------- T2 schema 映射/缺失/隐私 ----------------
def test_t2_schema_missing_and_privacy(tmp_path):
    out = R.build_shadow_record(_rec(), source="dialogue")
    assert out and out["schema_version"] == R.SCHEMA_VERSION and out["shadow_mode"] == R.SHADOW_MODE
    for k in ("record_id", "cid_hash", "q_hash", "q_masked", "ts", "source",
              "semantic_mapping_version", "qica_intent_raw", "qica_intent_mapped",
              "mapping_fallback", "reject_shadow", "reject_reasons", "llm_used",
              "llm_gate_reason", "llm_shadow_intent", "self_index_path"):
        assert k in out, k
    assert isinstance(out["mapping_fallback"], bool) and isinstance(out["reject_shadow"], bool)
    assert isinstance(out["llm_used"], bool) and isinstance(out["reject_reasons"], list)
    assert out["reject_reasons"] == ["low_conf", "llm_no_valid_support"]
    assert out["record_id"].startswith("r_") and len(out["record_id"]) == 18
    assert out["cid_hash"] == hashlib.sha256("cid-raw-123".encode()).hexdigest()
    # 稳定
    out2 = R.build_shadow_record(_rec(), source="dialogue")
    assert (out2["record_id"], out2["cid_hash"], out2["q_hash"]) == (
        out["record_id"], out["cid_hash"], out["q_hash"])
    # 可选字段
    assert out["qica_confidence"] == 0.22
    assert "context_hash" in out and len(out["context_hash"]) == 64
    assert "turn_index" not in out
    out_t = R.build_shadow_record(_rec(), turn_index=3)
    assert out_t["turn_index"] == 3
    out_noc = R.build_shadow_record({k: v for k, v in _rec().items() if k != "intent_confidence"})
    assert "qica_confidence" not in out_noc
    out_noctx = R.build_shadow_record({k: v for k, v in _rec().items() if k != "context_summary"})
    assert "context_hash" not in out_noctx
    # 隐私红线
    txt = json.dumps(out, ensure_ascii=False)
    for bad in ("小林", "RAW_ANSWER_SHOULD_NOT_LEAK", "RAW_CONTEXT_SHOULD_NOT_LEAK",
                "cid-raw-123", "RAW_PATH", '"user_question":', '"user_name":',
                '"answer_preview":', '"correlation_id":', '"knowledge_paths":', '"context_summary":'):
        assert bad not in txt, (bad, txt)
    # 必填缺失/类型错 → None
    required = ("user_question", "correlation_id", "ts", "semantic_mapping_version",
                "qica_intent_raw", "qica_intent_mapped", "mapping_fallback",
                "reject_shadow", "reject_reasons", "llm_used", "llm_gate_reason",
                "llm_shadow_intent", "self_index_path")
    for k in required:
        _r = _rec(); _r.pop(k)
        assert R.build_shadow_record(_r) is None, k
    assert R.build_shadow_record(_rec(ts=float("nan"))) is None
    assert R.build_shadow_record(_rec(mapping_fallback=1)) is None
    assert R.build_shadow_record(_rec(reject_reasons="x")) is None
    assert R.build_shadow_record(_rec(llm_gate_reason="")) is None
    assert R.build_shadow_record(_rec(user_question="")) is None
    assert R.build_shadow_record(_rec(correlation_id="")) is None
    assert R.build_shadow_record("notdict") is None
    with pytest.raises(ValueError):
        R.build_shadow_record(_rec(), source="bad_source")


# ---------------- T3 候选条件 ----------------
def test_t3_candidate_rules():
    assert R.is_shadow_candidate({"intent_confidence": 0.49}) is True
    assert R.is_shadow_candidate({"intent_confidence": 0.50}) is False
    assert R.is_shadow_candidate({"intent_confidence": 0.90, "reject_shadow": False,
                                  "llm_used": False, "llm_gate_reason": "not_called"}) is False
    assert R.is_shadow_candidate({"intent_confidence": 0.90, "reject_shadow": True}) is True
    assert R.is_shadow_candidate({"intent_confidence": 0.90, "reject_shadow": False,
                                  "llm_used": True, "llm_gate_reason": "conf_gap"}) is True
    assert R.is_shadow_candidate({"intent_confidence": 0.90, "reject_shadow": False,
                                  "llm_used": True, "llm_gate_reason": "ok"}) is False
    assert R.is_shadow_candidate({"intent_confidence": True}) is False
    assert R.is_shadow_candidate({"intent_confidence": "0.2"}) is False
    assert R.is_shadow_candidate({}) is False


# ---------------- T4 回放/去重/manifest ----------------
def test_t4_replay_counts_duplicate_manifest_and_maxrecords(tmp_path):
    # 非候选高置信
    rec_high = _rec(user_question="高置信普通问题", correlation_id="c-high",
                    reject_shadow=False, reject_reasons=[], llm_used=False,
                    llm_gate_reason="not_called", llm_shadow_intent="",
                    intent_confidence=0.90)
    # 候选：低置信，adapter None -> disabled
    rec_low = _rec(user_question="重复问题 Alpha", correlation_id="c-low1",
                   reject_shadow=False, reject_reasons=[], llm_used=False,
                   llm_gate_reason="not_called", llm_shadow_intent="",
                   intent_confidence=0.20)
    rec_dup = _rec(user_question="重复问题，Alpha！", correlation_id="c-low2",
                   reject_shadow=False, reject_reasons=[], llm_used=False,
                   llm_gate_reason="not_called", llm_shadow_intent="",
                   intent_confidence=0.10)
    # 候选：复用已有 LLM intent
    rec_reuse = _rec(user_question="复用问题 Beta", correlation_id="c-reuse",
                     reject_shadow=False, reject_reasons=[], llm_used=True,
                     llm_gate_reason="conf_gap", llm_shadow_intent="概念解释",
                     intent_confidence=0.90)
    # 候选但缺字段
    rec_missing = _rec(user_question="缺字段问题")
    rec_missing.pop("qica_intent_mapped")
    lines = [json.dumps(rec_high, ensure_ascii=False),
             json.dumps(rec_low, ensure_ascii=False),
             json.dumps(rec_dup, ensure_ascii=False),
             json.dumps(rec_reuse, ensure_ascii=False),
             json.dumps(rec_missing, ensure_ascii=False),
             "{bad json", "not a dict", ""]
    inp = tmp_path / "in.jsonl"
    inp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    outdir = tmp_path / "out"
    man = R.run_offline_replay(inp, outdir, adapter=None, now=1797744000.0)
    assert man["network_enabled"] is False and man["adapter_enabled"] is False
    assert man["emitted"] == 2  # low + reuse
    assert man["candidate_lines"] == 4  # low, dup, reuse, missing
    assert man["skipped_non_candidate"] == 1
    assert man["skipped_malformed"] == 2
    assert man["skipped_missing_fields"] == 1
    assert man["skipped_duplicate_q"] == 1
    assert man["reused_existing"] == 1
    assert man["adapter_called"] == 0 and man["adapter_ok"] == 0 and man["adapter_failed"] == 0
    assert man["input_name"] == "in.jsonl"
    assert man["input_sha256"] == hashlib.sha256(inp.read_bytes()).hexdigest()
    assert man["output_bytes"] > 0 and man["output_sha256"]
    out_file = outdir / man["output_file"]
    out_bytes = out_file.read_bytes()
    assert not out_bytes.startswith(b"\xef\xbb\xbf") and b"\r\n" not in out_bytes
    assert hashlib.sha256(out_bytes).hexdigest() == man["output_sha256"]
    assert len(out_bytes) == man["output_bytes"]
    rows = [json.loads(x) for x in out_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(rows) == 2
    for r in rows:
        assert r["llm_shadow_status"] in ("reused_existing", "call_failed")
        assert "llm_shadow_failure" in r
    low_row = [r for r in rows if r["llm_shadow_status"] == "call_failed"][0]
    assert low_row["llm_shadow_failure"] == "disabled" and low_row["llm_shadow_intent"] == ""
    reuse_row = [r for r in rows if r["llm_shadow_status"] == "reused_existing"][0]
    assert reuse_row["llm_shadow_intent"] == "概念解释" and reuse_row["llm_shadow_failure"] == ""
    outdir2 = tmp_path / "out_limit"
    man2 = R.run_offline_replay(inp, outdir2, adapter=None, now=1797744000.0, max_records=1)
    assert man2["emitted"] == 1
    # 输出/manifest 不泄露原文或密钥
    all_txt = out_bytes.decode("utf-8") + (outdir / man["output_file"].replace("shadow_records", "shadow_manifest").replace(".jsonl", ".json")).read_text(encoding="utf-8")
    for bad in ("小林", "RAW_ANSWER", "RAW_CONTEXT", "cid-low", "RAW_PATH"):
        assert bad not in all_txt, bad
    # manifest 文件与返回同内容
    mp = outdir / ("shadow_manifest_" + time.strftime("%Y%m%d", time.localtime(1797744000.0)) + ".json")
    assert json.loads(mp.read_text(encoding="utf-8")) == man


# ---------------- T5 路径护栏 ----------------
def test_t5_path_guards(tmp_path):
    allow = R.assert_safe_input_path(tmp_path / "x.jsonl")
    assert allow
    for bad in (ROOT / "data" / "experience" / "x.jsonl",
                ROOT / "logs" / "x.log",
                ROOT / "tmp" / ".." / "data" / "x.jsonl",
                ROOT / "logs" / ".." / "logs" / "sub" / "x"):
        with pytest.raises(ValueError):
            R.assert_safe_input_path(bad)
        with pytest.raises(ValueError):
            R.assert_safe_output_dir(bad)
    od = R.assert_safe_output_dir(tmp_path / "out")
    assert od
    # symlink 指向仓库 data（无权限平台跳过）
    try:
        link = tmp_path / "link_data"
        os.symlink(str(ROOT / "data"), str(link), target_is_directory=True)
    except (OSError, NotImplementedError) as _e_sym:
        pytest.skip(f"symlink unavailable: {type(_e_sym).__name__}")
    with pytest.raises(ValueError):
        R.assert_safe_input_path(link / "x.jsonl")
    # 护栏违规不应创建输出目录
    out = tmp_path / "should_not_exist"
    with pytest.raises(ValueError):
        R.run_offline_replay(ROOT / "data" / "nope.jsonl", out)
    assert not out.exists()


# ---------------- T6 适配器禁用/无 backend/复用/无网络 ----------------
def test_t6_adapter_disabled_nobackend_existing_and_no_network():
    called = []
    def backend(t, e):
        called.append((t, e))
        return {"intent": e[0], "confidence": 0.8}
    a0 = R.LLMShadowAdapter(backend)
    assert a0.enabled is False
    r = a0.call_semantic_shadow("问题", ["知识查询", "概念解释"])
    assert r["call_failed"] is True and r["failure_reason"] == "disabled"
    assert r["intent"] == "" and r["confidence"] is None and called == []
    a1 = R.LLMShadowAdapter(None, enabled=True)
    r1 = a1.call_semantic_shadow("问题", ["知识查询"])
    assert r1["call_failed"] is True and r1["failure_reason"] == "no_backend"
    a2 = R.LLMShadowAdapter(backend, enabled=True)
    ex = {"intent": "概念解释", "confidence": 0.77, "provider": "p", "model": "m", "tokens": 12}
    r2 = a2.call_semantic_shadow("问题", ["知识查询", "概念解释"], existing_llm_result=ex)
    assert r2["call_failed"] is False and r2["intent"] == "概念解释" and r2["confidence"] == 0.77
    assert r2["failure_reason"] == "" and r2["provider"] == "p" and r2["model"] == "m" and r2["tokens"] == 12
    assert called == []
    r3 = a2.call_semantic_shadow("问题", ["知识查询"], existing_llm_result={"intent": "未知", "confidence": 0.8})
    assert r3["call_failed"] is True and r3["failure_reason"] == "invalid_request" and r3["intent"] == ""
    # 源级无网络模块/线程
    src = Path(R.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for x in n.names:
                mods.add(x.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module.split(".")[0])
    assert not (mods & {"urllib", "requests", "httpx", "aiohttp", "socket", "http", "ssl", "threading"})
    assert R.ENABLED_BY_DEFAULT is False and R.DAILY_CALL_BUDGET_DEFAULT == 500


# ---------------- T7 适配器预算/缓存/失败 ----------------
def test_t7_adapter_cache_budget_and_failures():
    cur = [1_797_744_000.0]
    calls = []
    def ok_backend(t, e):
        calls.append((t, tuple(e)))
        return {"intent": e[0], "confidence": 0.8, "provider": "fake", "model": "fake-m", "tokens": 5}
    a = R.LLMShadowAdapter(ok_backend, enabled=True, daily_budget=2, cache_size=4, now_fn=lambda: cur[0])
    enum = ["知识查询", "概念解释"]
    r1 = a.call_semantic_shadow("文本A", enum)
    assert r1["call_failed"] is False and r1["intent"] == "知识查询" and r1["cache_hit"] is False
    r2 = a.call_semantic_shadow("文本A", enum)
    assert r2["call_failed"] is False and r2["cache_hit"] is True and len(calls) == 1
    r3 = a.call_semantic_shadow("文本B", enum)
    assert r3["call_failed"] is False and len(calls) == 2
    r4 = a.call_semantic_shadow("文本C", enum)
    assert r4["call_failed"] is True and r4["failure_reason"] == "budget_exhausted" and len(calls) == 2
    # 次日预算重置
    cur[0] += 86400.0
    r5 = a.call_semantic_shadow("文本C", enum)
    assert r5["call_failed"] is False and len(calls) == 3
    # 超时/异常/非法返回
    def timeout_b(t, e): raise TimeoutError("x")
    def err_b(t, e): raise RuntimeError("x")
    def bad_b(t, e): return "notdict"
    def bad_intent_b(t, e): return {"intent": "枚举外", "confidence": 0.9}
    def bad_conf_b(t, e): return {"intent": e[0], "confidence": 2.0}
    for be, why in ((timeout_b, "timeout"), (err_b, "backend_error"), (bad_b, "invalid_response"),
                    (bad_intent_b, "invalid_response"), (bad_conf_b, "invalid_response")):
        ad = R.LLMShadowAdapter(be, enabled=True, daily_budget=10)
        rr = ad.call_semantic_shadow("文本", enum)
        assert rr["call_failed"] is True and rr["failure_reason"] == why, (why, rr)
        assert rr["intent"] == "" and rr["confidence"] is None
        assert ad._cache == {}


# ---------------- T8 回放与适配器联动 ----------------
def test_t8_replay_with_fake_adapter_reuse_call_failure(tmp_path):
    seen = []
    class FakeAdapter:
        enabled = True
        def call_semantic_shadow(self, text, intent_enum):
            seen.append((text, list(intent_enum)))
            if "失败触发词" in text:
                return {"call_failed": True, "failure_reason": "timeout", "intent": "",
                        "confidence": None, "provider": "", "model": "", "tokens": None,
                        "elapsed_ms": 1.0, "call_ts": 1.0, "cache_hit": False}
            return {"call_failed": False, "failure_reason": "", "intent": "概念解释",
                    "confidence": 0.88, "provider": "fake", "model": "fm", "tokens": 3,
                    "elapsed_ms": 2.0, "call_ts": 10.0, "cache_hit": False}
    rec_need = _rec(user_question="小林 的问题需要调用", correlation_id="c1",
                    llm_used=False, llm_gate_reason="not_called",
                    llm_shadow_intent="", intent_confidence=0.20, reject_shadow=True,
                    reject_reasons=["low_conf"])
    rec_fail = _rec(user_question="失败触发词 的问题", correlation_id="c2",
                    llm_used=False, llm_gate_reason="not_called",
                    llm_shadow_intent="", intent_confidence=0.20, reject_shadow=True,
                    reject_reasons=["low_conf"])
    rec_reuse = _rec(user_question="已有影子结果的问题", correlation_id="c3",
                     llm_used=True, llm_gate_reason="conf_gap",
                     llm_shadow_intent="已有意图", intent_confidence=0.90,
                     reject_shadow=False, reject_reasons=[])
    inp = tmp_path / "in.jsonl"
    inp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (rec_need, rec_fail, rec_reuse)) + "\n", encoding="utf-8")
    outdir = tmp_path / "out"
    man = R.run_offline_replay(inp, outdir, adapter=FakeAdapter(), now=1797744000.0)
    assert man["emitted"] == 3 and man["adapter_called"] == 2
    assert man["adapter_ok"] == 1 and man["adapter_failed"] == 1
    assert man["reused_existing"] == 1 and man["adapter_enabled"] is True
    assert len(seen) == 2
    from nucleus.qica.IntentChannels import ALL_INTENTS
    for text, enum in seen:
        assert "小林" not in text
        if "需要调用" in text:
            assert "<user_name>" in text
        assert "RAW" not in text and "cid-" not in text and "answer" not in text.lower()
        assert enum == list(ALL_INTENTS) and len(enum) == 26
    rows = [json.loads(x) for x in (outdir / man["output_file"]).read_text(encoding="utf-8").splitlines()]
    by_q = {r["q_hash"]: r for r in rows}
    ok_rows = [r for r in rows if r["llm_shadow_status"] == "ok"]
    fail_rows = [r for r in rows if r["llm_shadow_status"] == "call_failed"]
    reuse_rows = [r for r in rows if r["llm_shadow_status"] == "reused_existing"]
    assert len(ok_rows) == 1 and ok_rows[0]["llm_shadow_intent"] == "概念解释"
    assert ok_rows[0]["llm_shadow_confidence"] == 0.88 and ok_rows[0]["llm_shadow_provider"] == "fake"
    assert ok_rows[0]["llm_shadow_model"] == "fm" and ok_rows[0]["llm_tokens"] == 3
    assert ok_rows[0]["llm_latency_ms"] == 2.0 and ok_rows[0]["llm_shadow_call_ts"] == 10.0
    assert len(fail_rows) == 1 and fail_rows[0]["llm_shadow_intent"] == ""
    assert fail_rows[0]["llm_shadow_failure"] == "timeout"
    assert len(reuse_rows) == 1 and reuse_rows[0]["llm_shadow_intent"] == "已有意图"


# ---------------- T9 统计纯函数 ----------------
def test_t9_stats_and_g2():
    assert M.top1_accuracy([1, 2, 3], [1, 0, 3]) == 2 / 3
    for bad in (([], []), ([1], [1, 2])):
        with pytest.raises(ValueError):
            M.top1_accuracy(*bad)
    lo0, hi0 = M.wilson_ci(0, 10)
    assert lo0 == 0.0 and 0 < hi0 < 1
    lo1, hi1 = M.wilson_ci(10, 10)
    assert hi1 == 1.0 and 0 < lo1 < 1
    lo, hi = M.wilson_ci(5, 10)
    assert 0 <= lo < 0.5 < hi <= 1
    for k, n in ((-1, 10), (11, 10), (1, 0), (0.5, 1)):
        with pytest.raises(ValueError):
            M.wilson_ci(k, n)
    g_good = M.evaluate_g2([0] * 30, [1] * 30)
    assert g_good["n"] == 30 and g_good["point_diff_pp"] == 100.0
    assert g_good["ci_low_pp"] > 0 and g_good["pass_g2"] is True
    g_same = M.evaluate_g2([1, 0, 1, 0], [1, 0, 1, 0])
    assert g_same["point_diff_pp"] == 0.0 and g_same["pass_g2"] is False
    g_worse = M.evaluate_g2([1] * 10, [0] * 10)
    assert g_worse["point_diff_pp"] == -100.0 and g_worse["pass_g2"] is False
    # 点估计≥+10pp 但 CI 下界≤0 → False（小样本混合）
    g_mix = M.evaluate_g2([0, 0, 0, 0, 0, 0], [1, 0, 0, 0, 0, 0])
    assert g_mix["point_diff_pp"] >= 10.0 and g_mix["ci_low_pp"] <= 0.0 and g_mix["pass_g2"] is False
    # 同 seed 确定
    assert M.evaluate_g2([0, 1, 0, 1] * 5, [1, 1, 0, 0] * 5, n_boot=500, seed=7) == \
        M.evaluate_g2([0, 1, 0, 1] * 5, [1, 1, 0, 0] * 5, n_boot=500, seed=7)
    for badq, badl in (([], []), ([2], [0]), ([0.5], [1])):
        with pytest.raises(ValueError):
            M.evaluate_g2(badq, badl)


# ---------------- T10 CLI ----------------
def test_t10_cli_ok_violation_help(tmp_path):
    cli = ROOT / "tools" / "semantic" / "m493392_shadow_replay.py"
    rec = _rec(user_question="小林 的离线测试问题", correlation_id="cid-cli")
    inp = tmp_path / "copy.jsonl"
    inp.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    outdir = tmp_path / "cli_out"
    r = subprocess.run([sys.executable, str(cli), "--input", str(inp), "--out-dir", str(outdir)],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    man = json.loads(r.stdout.strip().splitlines()[-1])
    assert man["emitted"] == 1 and man["network_enabled"] is False
    assert (outdir / man["output_file"]).is_file()
    assert (outdir / man["output_file"].replace("shadow_records", "shadow_manifest").replace(".jsonl", ".json")).is_file()
    assert "小林" not in r.stdout and "cid-cli" not in r.stdout
    # 违规输入（生产 data 路径）→ exit2 且不创建输出
    bad_out = tmp_path / "bad_should_not_exist"
    r2 = subprocess.run([sys.executable, str(cli), "--input", str(ROOT / "data" / "nope.jsonl"),
                         "--out-dir", str(bad_out)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r2.returncode == 2 and not bad_out.exists() and "error:" in r2.stderr
    # 违规输出（仓库 logs）→ exit2
    r3 = subprocess.run([sys.executable, str(cli), "--input", str(inp),
                         "--out-dir", str(ROOT / "logs" / "nope_out")],
                        cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r3.returncode == 2 and "error:" in r3.stderr
    assert not (ROOT / "logs" / "nope_out").exists()
    # --help
    rh = subprocess.run([sys.executable, str(cli), "--help"], cwd=str(ROOT),
                        capture_output=True, text=True, timeout=60)
    assert rh.returncode == 0 and "--input" in rh.stdout
    assert "--api-key" not in rh.stdout and "--enable" not in rh.stdout and "--model" not in rh.stdout


def test_t11_url_query_username_conflict_and_idempotence():
    # P2-1 URL query/fragment/www/多 URL/中文标点/括号不吞
    q = "登录 https://api.x.com/v1?token=abc123secret&user=小林#frag 以及 www.b.com/p?q=2，谢谢"
    m = R.mask_question(q, "小林")
    assert "token" not in m and "abc123secret" not in m and "小林" not in m, m
    assert "q=2" not in m and "#frag" not in m, m
    assert m == "登录 <url> 以及 <url>，谢谢", m
    assert R.mask_question(m, "小林") == m
    assert R.mask_question("https://a.com/p?token=abc12345，谢谢", "小林") == "<url>，谢谢"
    assert R.mask_question("看(https://a.com/p?x=1)好", "小林") == "看(<url>)好"
    assert R.mask_question("https://a.com/x?k=1。", "小林") == "<url>。"
    # P2-2 用户名与占位符冲突：占位符外替换、不动占位符、幂等
    cases = [
        ("我的名字是name", "name", "我的名字是<user_name>"),
        ("user 提问", "user", "<user_name> 提问"),
        ("访问 /var/log/x", "path", "访问 <path>"),
        ("https://a.com/x", "url", "<url>"),
        ("访问 /var/log/x 的 path", "path", "访问 <path> 的 <user_name>"),
    ]
    for q0, u0, expect in cases:
        m1 = R.mask_question(q0, u0)
        assert m1 == expect, (q0, u0, m1, expect)
        assert R.mask_question(m1, u0) == m1, (q0, u0, m1)
        assert "<<user_name>>" not in m1 and "<user_<user_name>>" not in m1
    # 属性式循环：任意组合二次 mask 不变
    samples = ["小林 问 /var/log/x 和 https://a.com/p?u=小林&t=sk-1234567",
               "名字 name path url 和 /etc/hosts 以及 13800138000",
               "外链 www.a.com/p?x=1#y 后面", "Bearer tok 和 sk-1234567"]
    for u0 in ("name", "user", "path", "url", "小林", "https"):
        for q0 in samples:
            m1 = R.mask_question(q0, u0)
            assert R.mask_question(m1, u0) == m1, (u0, q0, m1)
    # 短密钥 P3-F9
    assert R.mask_question("密钥sk-1234567", "小林") == "密钥<secret>"
    assert R.mask_question("Bearer tok", "小林") == "<secret>"


def test_t12_adapter_contract_malformed_empty_optional_and_strict_enum(tmp_path):
    # F5 严格枚举：非 str/空串/bytes/单 str 拒绝
    assert R.LLMShadowAdapter._valid_enum([123, "知识查询"]) is None
    assert R.LLMShadowAdapter._valid_enum([""]) is None
    assert R.LLMShadowAdapter._valid_enum([True]) is None
    assert R.LLMShadowAdapter._valid_enum("知识查询") is None
    assert R.LLMShadowAdapter._valid_enum(b"abc") is None
    assert R.LLMShadowAdapter._valid_enum([]) is None
    ad_strict = R.LLMShadowAdapter(lambda t, e: {"intent": e[0], "confidence": 0.8}, enabled=True)
    r_bad_enum = ad_strict.call_semantic_shadow("x", [123, "知识查询"])
    assert r_bad_enum["call_failed"] is True and r_bad_enum["failure_reason"] == "invalid_request"
    # F3 runner 严格契约：无 call_failed / intent None / 枚举外 / confidence 越界 → invalid_response
    class BadAdapter:
        enabled = True
        def __init__(self, res): self.res = res
        def call_semantic_shadow(self, text, enum): return self.res
    rec_n = _rec(user_question="契约测试问题", correlation_id="cid-good",
                 llm_used=False, llm_gate_reason="not_called",
                 llm_shadow_intent="", reject_shadow=True, reject_reasons=["low_conf"])
    inp = tmp_path / "in.jsonl"
    inp.write_text(json.dumps(rec_n, ensure_ascii=False) + "\n", encoding="utf-8")
    for i, bad_res in enumerate([
            {"intent": None, "confidence": 0.9},
            {"call_failed": "no", "intent": "概念解释", "confidence": 0.9},
            {"call_failed": False, "intent": "枚举外", "confidence": 0.9},
            {"call_failed": False, "intent": "概念解释", "confidence": 1.2},
            {"call_failed": False, "intent": "概念解释", "confidence": True},
            {}]):
        od = tmp_path / f"bad_{i}"
        man = R.run_offline_replay(inp, od, adapter=BadAdapter(bad_res), now=1797744000.0)
        row = json.loads((od / man["output_file"]).read_text(encoding="utf-8"))
        assert man["adapter_ok"] == 0 and man["adapter_failed"] == 1, (bad_res, man)
        assert row["llm_shadow_status"] == "call_failed" and row["llm_shadow_intent"] == ""
        assert row["llm_shadow_failure"] == "invalid_response", (bad_res, row)
    # F4 成功但 provider/model 空串/缺失 → 省略；非空才写
    empty_ad = R.LLMShadowAdapter(lambda t, e: {"intent": e[0], "confidence": 0.8}, enabled=True)
    od2 = tmp_path / "empty_optional"
    man2 = R.run_offline_replay(inp, od2, adapter=empty_ad, now=1797744000.0)
    row2 = json.loads((od2 / man2["output_file"]).read_text(encoding="utf-8"))
    assert row2["llm_shadow_status"] == "ok"
    assert "llm_shadow_provider" not in row2 and "llm_shadow_model" not in row2
    assert "llm_tokens" not in row2  # tokens=None 不填
    class FullAdapter:
        enabled = True
        def call_semantic_shadow(self, text, enum):
            return {"call_failed": False, "intent": enum[0], "confidence": 0.7,
                    "provider": "p", "model": "m", "tokens": 7,
                    "elapsed_ms": 1.5, "call_ts": 2.0, "cache_hit": False}
    od3 = tmp_path / "full_optional"
    man3 = R.run_offline_replay(inp, od3, adapter=FullAdapter(), now=1797744000.0)
    row3 = json.loads((od3 / man3["output_file"]).read_text(encoding="utf-8"))
    assert row3["llm_shadow_provider"] == "p" and row3["llm_shadow_model"] == "m"
    assert row3["llm_tokens"] == 7 and row3["llm_latency_ms"] == 1.5


def test_t13_normalize_record_id_short_secret_and_t1_real_assert():
    # F7 前导空白/全角空白
    assert R.normalize_question("  曈曈，你好") == "你好"
    assert R.normalize_question("\u3000曈曈：你好") == "你好"
    assert R.normalize_question("曈曈，你好") == "你好"
    assert R.normalize_question("光合作用") == "光合作用"
    # F8 ts=100 vs 100.0 同 record_id
    r_int = R.build_shadow_record(_rec(ts=100))
    r_float = R.build_shadow_record(_rec(ts=100.0))
    assert r_int["record_id"] == r_float["record_id"] and r_int["ts"] == r_float["ts"] == 100.0
    # F9 短密钥
    m = R.mask_question("密钥sk-1234567 和 Bearer tok 以及普通单词 task-name", "小林")
    assert "sk-1234567" not in m and "Bearer tok" not in m, m
    assert m.count("<secret>") == 2 and "task-name" in m
