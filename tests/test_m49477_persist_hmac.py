# -*- coding: utf-8 -*-
"""★493.477 A199-WP5 持久化（免疫/羁绊脱敏/同意）+ WP6 Consent HMAC + 幂等（全部 tmp）。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.immune import PulseWhiteCell as wc_mod
from organs.immune.PulseWhiteCell import PulseWhiteCell
from organs.genetic import PulseBonding as bd_mod
from organs.genetic.PulseBonding import PulseBonding
from organs.genetic import PulseConsent as cs_mod
from organs.genetic.PulseConsent import (
    PulseConsent, issue_consent_hmac_key, sign_consent_decision,
    consent_details_digest,
)
from nucleus.const import ConsentEvent


def _setup_paths(tmp_path, monkeypatch):
    root = tmp_path / "root"
    data = root / "data"
    paths = {
        "immune": data / "immune" / "immune_memory.json",
        "bond": data / "genetic" / "bonds.json",
        "salt": data / "security" / "bond_salt.key",
        "consent": data / "genetic" / "consent_proposals.json",
        "corrupt": data / "corrupted",
        "sec": data / "security",
    }
    monkeypatch.setattr(wc_mod, "_M49477_IMMUNE_PATH", str(paths["immune"]))
    monkeypatch.setattr(wc_mod, "_M49477_CORRUPT_DIR", str(paths["corrupt"]))
    monkeypatch.setattr(bd_mod, "_M49477_BOND_PATH", str(paths["bond"]))
    monkeypatch.setattr(bd_mod, "_M49477_BOND_SALT_PATH", str(paths["salt"]))
    monkeypatch.setattr(bd_mod, "_M49477_CORRUPT_DIR", str(paths["corrupt"]))
    monkeypatch.setattr(cs_mod, "_M49477_CONSENT_PATH", str(paths["consent"]))
    monkeypatch.setattr(cs_mod, "_M49477_CORRUPT_DIR", str(paths["corrupt"]))
    monkeypatch.setattr(cs_mod, "_M49477_SECURITY_DIR", str(paths["sec"]))
    return paths


def test_wp5_roundtrip_and_switch_off_zero(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_IMMUNE_PERSIST", False)
    monkeypatch.setattr(config, "ENABLE_M49474_BOND_PERSIST", False)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_PERSIST", False)
    # 开关全关：旧行为零落盘
    w0 = PulseWhiteCell()
    w0._immune_memory["off_sig"] = {"strategy": "s", "fail_count": 1,
                                    "success_count": 2,
                                    "first_seen": 1.0, "last_seen": 2.0}
    w0.stop()
    b0 = PulseBonding()
    b0._on_record({"target": "小林", "event": "旧事件"})
    b0.stop()
    c0 = PulseConsent()
    c0._on_propose({"proposal_id": "offp", "details": "x"})
    c0._on_decide({"proposal_id": "offp", "decision": "accept"})
    c0.stop()
    assert not paths["immune"].exists() and not paths["bond"].exists()
    assert not paths["consent"].exists()
    # 开开关：三结构落盘→重建→恢复
    monkeypatch.setattr(config, "ENABLE_M49474_IMMUNE_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_BOND_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_PERSIST", True)
    paths["salt"].parent.mkdir(parents=True, exist_ok=True)
    paths["salt"].write_bytes(b"S" * 32)
    w = PulseWhiteCell()
    _now0 = time.time()
    w._immune_memory["sig1"] = {"strategy": "retry", "fail_count": 2,
                                "success_count": 5, "first_seen": _now0 - 100.0,
                                "last_seen": _now0 - 10.0}
    w.stop()
    b = PulseBonding()
    b._on_record({"target": "小林", "event": "拥抱"})
    b.stop()
    raw_bond = paths["bond"].read_bytes()
    assert "小林".encode("utf-8") not in raw_bond, "bonds 不得明文人名"
    assert "路灯".encode("utf-8") not in raw_bond
    bj = json.loads(raw_bond.decode("utf-8"))
    assert bj["version"] == 1 and bj["salt_key_id"]
    assert all("events" in v and "last_seen" in v for v in bj["entries"].values())
    c = PulseConsent()
    c._on_propose({"proposal_id": "p1", "details": {"secret": "细节原文"}})
    c._on_decide({"proposal_id": "p1", "decision": "accept", "decided_by": "human:a"})
    c.stop()
    raw_c = paths["consent"].read_text(encoding="utf-8")
    assert "细节原文" not in raw_c
    # 重启恢复
    w2 = PulseWhiteCell()
    w2.start()
    assert w2._immune_memory["sig1"] == {
        "strategy": "retry", "fail_count": 2, "success_count": 5,
        "first_seen": _now0 - 100.0, "last_seen": _now0 - 10.0}
    b2 = PulseBonding()
    b2.start()
    ev = b2._bonds["小林"]["events"]
    assert len(ev) == 1 and ev[0]["event"] == "拥抱" and ev[0]["time"] > 0
    c2 = PulseConsent()
    c2.start()
    p1 = c2._proposals["p1"]
    assert p1["status"] == "accept" and p1["decided_by"] == "human:a"
    assert p1["details_digest"] == consent_details_digest({"secret": "细节原文"})
    assert p1["details"] == "", "details 原文不应恢复/落盘"
    assert c2._accepted_count == 1
    # 删文件 ⇒ 空态不崩
    for k in ("immune", "bond", "consent"):
        os.remove(paths[k])
    w3 = PulseWhiteCell(); w3.start()
    b3 = PulseBonding(); b3.start()
    c3 = PulseConsent(); c3.start()
    assert w3._immune_memory == {}
    assert b3._bonds["小林"]["events"] == []
    assert c3._proposals == {}


def test_wp5_limits_and_eviction(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_IMMUNE_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_BOND_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_PERSIST", True)
    paths["salt"].parent.mkdir(parents=True, exist_ok=True)
    paths["salt"].write_bytes(b"B" * 32)
    # 免疫 201 → 200，保留 last_seen 最新，淘汰最旧
    w = PulseWhiteCell()
    _nowI = time.time()
    for i in range(201):
        w._immune_memory[f"s{i:03d}"] = {
            "strategy": "st", "fail_count": 0, "success_count": 1,
            "first_seen": _nowI - 5000.0 + i, "last_seen": _nowI + i}
    w.stop()
    d = json.loads(paths["immune"].read_text(encoding="utf-8"))
    assert len(d["entries"]) == 200 and "s000" not in d["entries"]
    assert "s200" in d["entries"]
    # bonds 单目标 201 → 200（保最新）；全局 2001 → 2000（最旧 last_seen 淘汰）
    b = PulseBonding()
    b._bonds["小林"]["events"] = [{"event": f"e{i}", "time": float(i)}
                                  for i in range(201)]
    b.stop()
    bj = json.loads(paths["bond"].read_text(encoding="utf-8"))
    tv = list(bj["entries"].values())[0]
    assert len(tv["events"]) == 200
    assert tv["events"][0]["event_code"] == "e1" and tv["events"][-1]["event_code"] == "e200"
    for i in range(2001):
        b._bonds[f"t{i:04d}"] = {"bond_level": 1, "affection": 1, "stage": "x",
                                 "events": [{"event": "ev", "time": float(i)}]}
    b.stop()
    bj2 = json.loads(paths["bond"].read_text(encoding="utf-8"))
    assert len(bj2["entries"]) == 2000
    # proposals 501 → 500，最旧 updated_at 淘汰
    c = PulseConsent()
    now = time.time()
    for i in range(501):
        c._proposals[f"p{i:03d}"] = {
            "status": "pending", "details": "", "details_digest": "d",
            "created_at": now - 10000 + i, "updated_at": now - 10000 + i,
            "decided_by": ""}
    c.stop()
    cj = json.loads(paths["consent"].read_text(encoding="utf-8"))
    assert len(cj["entries"]) == 500 and "p000" not in cj["entries"]
    assert "p500" in cj["entries"]


def test_wp5_corrupt_archive_warning_and_isolate(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_IMMUNE_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_BOND_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_PERSIST", True)
    paths["salt"].parent.mkdir(parents=True, exist_ok=True)
    paths["salt"].write_bytes(b"C" * 32)
    for p in (paths["immune"], paths["bond"], paths["consent"]):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{broken-json", encoding="utf-8")
    for obj_cls in (PulseWhiteCell, PulseBonding, PulseConsent):
        o = obj_cls()
        logs = []
        o._log = lambda lv, msg, _logs=logs: _logs.append(str(msg))
        o.start()
        assert logs and any("WARNING" in str(x) or "损坏" in str(x) or "归档" in str(x)
                            for x in logs), logs
    corrupt = [f for f in os.listdir(paths["corrupt"])] if paths["corrupt"].is_dir() else []
    assert len(corrupt) == 3
    assert all("corrupted" in f for f in corrupt)
    assert not paths["immune"].exists() and not paths["bond"].exists()
    assert not paths["consent"].exists()


def test_wp6_hmac_verify_rotation_key_recovery_and_replay(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_HMAC", True)
    monkeypatch.setattr(config, "REQUIRE_CONSENT_HMAC", False)
    sec = str(paths["sec"])
    kid = issue_consent_hmac_key(sec)
    c = PulseConsent()
    c._on_propose({"proposal_id": "p1", "details": "d1"})
    digest = c._proposals["p1"]["details_digest"]
    ts = time.time()
    sig, kid2 = sign_consent_decision("p1", "accept", ts, digest,
                                      security_dir=sec)
    assert kid2 == kid
    r = c._on_decide({"proposal_id": "p1", "decision": "accept",
                      "sig": sig, "key_id": kid2, "ts": ts,
                      "signer": "human:a"})
    assert r["status"] == "accept" and c._accepted_count == 1
    # 重放同 (pid, accept) 与改判 accept→reject 均拒且计数/状态不变
    r2 = c._on_decide({"proposal_id": "p1", "decision": "accept",
                       "sig": sig, "key_id": kid2, "ts": ts})
    assert r2["status"] == "rejected" and c._accepted_count == 1
    sig_rej, _ = sign_consent_decision("p1", "reject", ts, digest, security_dir=sec)
    r3 = c._on_decide({"proposal_id": "p1", "decision": "reject",
                       "sig": sig_rej, "key_id": kid2, "ts": ts})
    assert r3["status"] == "rejected"
    assert c._proposals["p1"]["status"] == "accept" and c._rejected_count == 0
    # 伪造摘要 / 错 key_id / ts 过期 301s 均拒且 status 不变、计数不增
    for pid in ("p_bad_digest", "p_bad_kid", "p_old_ts"):
        c._on_propose({"proposal_id": pid, "details": pid})
    d_bad = consent_details_digest("p_bad_digest")
    s_bad, _ = sign_consent_decision("p_bad_digest", "accept", ts,
                                     "0" * 64, security_dir=sec)
    rb = c._on_decide({"proposal_id": "p_bad_digest", "decision": "accept",
                       "sig": s_bad, "key_id": kid, "ts": ts})
    assert rb["status"] == "not_consented" and c._proposals["p_bad_digest"]["status"] == "pending"
    d_kid = c._proposals["p_bad_kid"]["details_digest"]
    s_kid, _ = sign_consent_decision("p_bad_kid", "accept", ts, d_kid,
                                     security_dir=sec)
    rk = c._on_decide({"proposal_id": "p_bad_kid", "decision": "accept",
                       "sig": s_kid, "key_id": "deadbeef", "ts": ts})
    assert rk["status"] == "not_consented" and c._proposals["p_bad_kid"]["status"] == "pending"
    d_old = c._proposals["p_old_ts"]["details_digest"]
    s_old, _ = sign_consent_decision("p_old_ts", "accept", ts - 301, d_old,
                                     security_dir=sec)
    ro = c._on_decide({"proposal_id": "p_old_ts", "decision": "accept",
                       "sig": s_old, "key_id": kid, "ts": ts - 301})
    assert ro["status"] == "not_consented" and c._proposals["p_old_ts"]["status"] == "pending"
    assert c._accepted_count == 1
    # 轮换：新增 key 后旧 key 签名仍可验（最多 2 代）
    kid_new = issue_consent_hmac_key(sec)
    assert kid_new != kid
    c._on_propose({"proposal_id": "p_oldkey", "details": "oldkey"})
    d_ok = c._proposals["p_oldkey"]["details_digest"]
    s_ok, _ = sign_consent_decision("p_oldkey", "accept", ts, d_ok,
                                    key_id=kid, security_dir=sec)
    rk2 = c._on_decide({"proposal_id": "p_oldkey", "decision": "accept",
                        "sig": s_ok, "key_id": kid, "ts": ts})
    assert rk2["status"] == "accept"
    # 密钥缺失 + 无备份 ⇒ fail-closed 不崩
    c._on_propose({"proposal_id": "p_nokey", "details": "nk"})
    d_nk = c._proposals["p_nokey"]["details_digest"]
    s_nk, _ = sign_consent_decision("p_nokey", "accept", ts, d_nk,
                                    security_dir=sec)
    _kp = os.path.join(sec, "consent_hmac.key")
    _bak = _kp + ".bak"
    os.remove(_kp)
    os.remove(_bak)
    rn = c._on_decide({"proposal_id": "p_nokey", "decision": "accept",
                       "sig": s_nk, "key_id": kid_new, "ts": ts})
    assert rn["status"] == "not_consented"
    assert c._proposals["p_nokey"]["status"] == "pending"
    # 备份存在时自动恢复 + WARNING 并可验签
    issue_consent_hmac_key(sec)
    kdir_path = os.path.join(sec, "consent_hmac.keys.json")
    ring = json.loads(open(kdir_path, encoding="utf-8").read())
    active = ring["active"]
    c._on_propose({"proposal_id": "p_recover", "details": "rec"})
    d_rec = c._proposals["p_recover"]["details_digest"]
    s_rec, _ = sign_consent_decision("p_recover", "accept", ts, d_rec,
                                     security_dir=sec)
    os.remove(os.path.join(sec, "consent_hmac.key"))
    logs = []
    c._log = lambda lv, msg: logs.append(str(msg))
    rr = c._on_decide({"proposal_id": "p_recover", "decision": "accept",
                       "sig": s_rec, "key_id": active, "ts": ts})
    assert rr["status"] == "accept", rr
    assert os.path.isfile(os.path.join(sec, "consent_hmac.key"))
    assert any("备份" in x or "恢复" in x for x in logs), logs


def test_wp6_two_level_switches_and_signed_when_gate_off(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    sec = str(paths["sec"])
    issue_consent_hmac_key(sec)
    c = PulseConsent()
    # REQUIRE=True 无 sig ⇒ 未同意
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_HMAC", False)
    monkeypatch.setattr(config, "REQUIRE_CONSENT_HMAC", True)
    c._on_propose({"proposal_id": "r1", "details": "x"})
    r = c._on_decide({"proposal_id": "r1", "decision": "accept"})
    assert r["status"] == "not_consented" and c._accepted_count == 0
    assert c._proposals["r1"]["status"] == "pending"
    # REQUIRE=False 无 sig ⇒ 旧行为 accept
    monkeypatch.setattr(config, "REQUIRE_CONSENT_HMAC", False)
    c._on_propose({"proposal_id": "r2", "details": "x"})
    r2 = c._on_decide({"proposal_id": "r2", "decision": "accept"})
    assert r2["status"] == "accept" and c._accepted_count == 1
    # 总门关但带 sig ⇒ 必须验签（错误签名拒绝，正确签名通过）
    c._on_propose({"proposal_id": "r3", "details": "x"})
    d3 = c._proposals["r3"]["details_digest"]
    ts = time.time()
    bad_sig, kid = sign_consent_decision("r3", "accept", ts, "wrong",
                                         security_dir=sec)
    rb = c._on_decide({"proposal_id": "r3", "decision": "accept",
                       "sig": bad_sig, "key_id": kid, "ts": ts})
    assert rb["status"] == "not_consented" and c._proposals["r3"]["status"] == "pending"
    good_sig, kid = sign_consent_decision("r3", "accept", ts, d3,
                                          security_dir=sec)
    rg = c._on_decide({"proposal_id": "r3", "decision": "accept",
                       "sig": good_sig, "key_id": kid, "ts": ts})
    assert rg["status"] == "accept" and c._accepted_count == 2


def test_wp5_bond_salt_lost_all_new_and_concurrent_save(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_BOND_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_IMMUNE_PERSIST", True)
    paths["salt"].parent.mkdir(parents=True, exist_ok=True)
    paths["salt"].write_bytes(b"Z" * 32)
    b = PulseBonding()
    b._on_record({"target": "小林", "event": "旧事件"})
    b.stop()
    assert paths["bond"].exists()
    before = paths["bond"].read_bytes()
    os.remove(paths["salt"])
    b2 = PulseBonding()
    logs = []
    b2._log = lambda lv, msg: logs.append(str(msg))
    b2.start()
    assert b2._bonds["小林"]["events"] == [], "salt 丢失应按新目标处理（不误配）"
    assert any("salt" in x or "缺失" in x for x in logs), logs
    # 盐缺失时不覆盖旧文件（不丢数据）
    b2.stop()
    assert paths["bond"].read_bytes() == before
    # 并发保存原子写不交叉（免疫）
    paths["salt"].write_bytes(b"Z" * 32)
    w = PulseWhiteCell()
    _nowC = time.time()
    w._immune_memory["c1"] = {"strategy": "s", "fail_count": 0,
                              "success_count": 1, "first_seen": _nowC - 10.0,
                              "last_seen": _nowC}
    errs = []

    def _do_save():
        try:
            for _ in range(10):
                assert w._m49477_save_persist() is True
        except Exception as _e:  # noqa: BLE001
            errs.append(_e)
    ts = [threading.Thread(target=_do_save) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    d = json.loads(paths["immune"].read_text(encoding="utf-8"))
    assert "c1" in d["entries"]
    assert paths["immune"].with_suffix(".json").exists()


def test_493477_fix_archived_counts_int_ts_gate_and_conftest_log(tmp_path, monkeypatch):
    paths = _setup_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_PERSIST", True)
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_HMAC", False)
    monkeypatch.setattr(config, "REQUIRE_CONSENT_HMAC", False)
    # P2-1：已结案 >7d 降级计数持久化（重启保留、重复 load/save 不翻倍）
    c = PulseConsent()
    c._on_propose({"proposal_id": "pa", "details": "a"})
    c._on_propose({"proposal_id": "pr", "details": "r"})
    c._on_decide({"proposal_id": "pa", "decision": "accept"})
    c._on_decide({"proposal_id": "pr", "decision": "reject"})
    _old = time.time() - 8 * 86400
    c._proposals["pa"]["updated_at"] = _old
    c._proposals["pr"]["updated_at"] = _old
    c.stop()
    d = json.loads(paths["consent"].read_text(encoding="utf-8"))
    assert d["entries"] == {}
    assert d["archived_counts"] == {"accept": 1, "reject": 1}
    c2 = PulseConsent()
    c2.start()
    assert c2._proposals == {}
    assert c2._accepted_count == 1 and c2._rejected_count == 1
    assert c2._m49477_archived_counts == {"accept": 1, "reject": 1}
    c2.stop()
    c3 = PulseConsent()
    c3.start()
    assert c3._accepted_count == 1 and c3._rejected_count == 1
    assert c3._m49477_archived_counts == {"accept": 1, "reject": 1}
    d3 = json.loads(paths["consent"].read_text(encoding="utf-8"))
    assert d3["archived_counts"] == {"accept": 1, "reject": 1}
    # P2-2：整型与浮点等值 ts 合法签名均可验过；篡改 ts 拒
    sec = str(paths["sec"])
    issue_consent_hmac_key(sec)
    c4 = PulseConsent()
    c4._on_propose({"proposal_id": "pint", "details": "int"})
    d_int = c4._proposals["pint"]["details_digest"]
    ts_int = int(time.time())
    sig_i, kid = sign_consent_decision("pint", "accept", ts_int, d_int,
                                       security_dir=sec)
    r_i = c4._on_decide({"proposal_id": "pint", "decision": "accept",
                         "sig": sig_i, "key_id": kid, "ts": ts_int})
    assert r_i["status"] == "accept", r_i
    c4._on_propose({"proposal_id": "pflt", "details": "flt"})
    d_flt = c4._proposals["pflt"]["details_digest"]
    ts_flt = float(int(time.time()))
    sig_f, kid = sign_consent_decision("pflt", "accept", ts_flt, d_flt,
                                       security_dir=sec)
    r_f = c4._on_decide({"proposal_id": "pflt", "decision": "accept",
                         "sig": sig_f, "key_id": kid, "ts": ts_flt})
    assert r_f["status"] == "accept", r_f
    c4._on_propose({"proposal_id": "ptamp", "details": "t"})
    d_t = c4._proposals["ptamp"]["details_digest"]
    sig_t, kid = sign_consent_decision("ptamp", "accept", ts_int, d_t,
                                       security_dir=sec)
    r_t = c4._on_decide({"proposal_id": "ptamp", "decision": "accept",
                         "sig": sig_t, "key_id": kid, "ts": ts_int + 1})
    assert r_t["status"] == "not_consented" and c4._proposals["ptamp"]["status"] == "pending"
    # P2-3：ENABLE 为预留可观测开关（stats 可见），不改变“带 sig 必验/REQUIRE 控无 sig”
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_HMAC", False)
    assert c4.get_stats()["hmac_gate"] is False
    c4._on_propose({"proposal_id": "pu0", "details": "u0"})
    assert c4._on_decide({"proposal_id": "pu0", "decision": "accept"})["status"] == "accept"
    monkeypatch.setattr(config, "ENABLE_M49474_CONSENT_HMAC", True)
    assert c4.get_stats()["hmac_gate"] is True
    c4._on_propose({"proposal_id": "pu1", "details": "u1"})
    assert c4._on_decide({"proposal_id": "pu1", "decision": "accept"})["status"] == "accept"
    c4._on_propose({"proposal_id": "pu2", "details": "u2"})
    d2 = c4._proposals["pu2"]["details_digest"]
    bad_sig, kid = sign_consent_decision("pu2", "accept", time.time(), "bad",
                                         security_dir=sec)
    assert c4._on_decide({"proposal_id": "pu2", "decision": "accept",
                          "sig": bad_sig, "key_id": kid, "ts": time.time()})["status"] == "not_consented"
    # P1-1：conftest 在未显式 PULSE_LOG_FILE 时默认落系统临时目录，不写生产 logs
    import subprocess
    import tempfile
    import hashlib
    prod_log = os.path.join(_ROOT, "logs", "pytest.log")
    def _stat(p):
        if not os.path.isfile(p):
            return None
        return (os.path.getsize(p), os.stat(p).st_mtime_ns,
                hashlib.sha256(open(p, "rb").read()).hexdigest())
    _before = _stat(prod_log)
    _env = dict(os.environ)
    _env.pop("PULSE_LOG_FILE", None)
    _env["PULSE_TEST_MODE"] = "1"
    _cf = os.path.join(_ROOT, "tests", "conftest.py")
    _code = (
        "import importlib.util, os; "
        "spec = importlib.util.spec_from_file_location('cf49477', r'%s'); "
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
        "print('OUT=' + str(os.environ.get('PULSE_LOG_FILE', '')))" % _cf
    )
    _r = subprocess.run([sys.executable, "-c", _code], cwd=_ROOT, env=_env,
                        capture_output=True, text=True, timeout=120)
    assert _r.returncode == 0, _r.stderr[-500:]
    _out = [x for x in _r.stdout.splitlines() if x.startswith("OUT=")]
    assert _out, _r.stdout[-500:]
    _lp = _out[-1].split("=", 1)[1]
    assert _lp and os.path.abspath(_lp).startswith(os.path.abspath(tempfile.gettempdir()))
    assert not os.path.abspath(_lp).startswith(os.path.abspath(os.path.join(_ROOT, "logs")))
    assert _stat(prod_log) == _before, "未设 PULSE_LOG_FILE 的测试入口不得写生产 logs/pytest.log"


def test_493477_fix2_windows_acl_and_fail_closed(tmp_path, monkeypatch):
    """★493.477 补正2 P2-4：Windows ACL 收紧（key/.bak/keys.json/临时文件先收紧）+ 失败 fail-closed。"""
    import subprocess
    from nucleus.data import secure_acl

    prod_sec = os.path.join(_ROOT, "data", "security")
    prod_before = sorted(os.listdir(prod_sec)) if os.path.isdir(prod_sec) else []

    # 负例：未收紧文件 inspect_acl 必判 False
    _raw_p = tmp_path / "unrestricted.key"
    _raw_p.write_bytes(b"x")
    assert secure_acl.inspect_acl(str(_raw_p))["ok"] is False

    sec = tmp_path / "sec_acl"
    seen_tmp = []
    restrict_order = []
    orig_commit = secure_acl.secure_commit_tmp
    orig_restrict = secure_acl.restrict_to_current_user

    def spy_commit(_tmp, _path, _old=None):
        _info = secure_acl.inspect_acl(_tmp)
        seen_tmp.append({"tmp": os.path.basename(_tmp),
                         "target": os.path.basename(_path),
                         "acl_ok": bool(_info.get("ok")),
                         "reason": _info.get("reason")})
        return orig_commit(_tmp, _path, _old)

    def spy_restrict(_path):
        try:
            _sz = os.path.getsize(_path) if os.path.exists(_path) else -1
        except OSError as _e_sz:
            from nucleus._silent_except import silent_exc as _se
            _se(_e_sz, where="test_m49477_persist_hmac.spy_restrict", level="debug")
            _sz = -1
        restrict_order.append((os.path.basename(_path), _sz))
        return orig_restrict(_path)

    monkeypatch.setattr(secure_acl, "secure_commit_tmp", spy_commit)
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", spy_restrict)
    kid = issue_consent_hmac_key(str(sec))
    assert kid and len(kid) == 8
    files = [str(sec / "consent_hmac.key"),
             str(sec / "consent_hmac.key.bak"),
             str(sec / "consent_hmac.keys.json")]
    for _p in files:
        assert os.path.isfile(_p), _p
        _info = secure_acl.inspect_acl(_p)
        assert _info["ok"] is True, (_p, _info.get("reason"))
        if sys.platform == "win32":
            _r = subprocess.run(["icacls", _p], capture_output=True, timeout=30)
            _out = _r.stdout.decode("mbcs", errors="replace")
            assert _r.returncode == 0, _out
            _low = _out.lower()
            assert "(I)" not in _out, _out
            assert "everyone" not in _low, _out
            assert "builtin\\users" not in _low, _out
            assert "authenticated users" not in _low, _out
            assert os.environ.get("USERNAME", "").lower() in _low, _out
    # 临时文件在 os.replace 前已收紧 ACL
    assert len(seen_tmp) == 3 and all(x["acl_ok"] for x in seen_tmp), seen_tmp
    # 每个临时文件首次收紧时 size==0（写敏感内容之前先收紧）
    first = {}
    for _name, _sz in restrict_order:
        first.setdefault(_name, _sz)
    _tmp_names = [n for n in first if ".tmp." in n]
    assert _tmp_names and all(first[n] == 0 for n in _tmp_names), restrict_order
    # POSIX 0600 语义常量保留
    assert secure_acl._M49477_POSIX_FILE_MODE == 0o600
    # 失败路径：收紧失败 ⇒ issue 抛 OSError；旧 key/.bak/ring 字节不变、无 tmp 残留
    _old_key = open(files[0], "rb").read()
    _old_bak = open(files[1], "rb").read()
    _old_ring = open(files[2], "rb").read()
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", lambda _p: False)
    with pytest.raises(OSError):
        issue_consent_hmac_key(str(sec))
    assert open(files[0], "rb").read() == _old_key
    assert open(files[1], "rb").read() == _old_bak
    assert open(files[2], "rb").read() == _old_ring
    assert not [x for x in os.listdir(str(sec)) if ".tmp." in x]
    # 首次创建即失败 ⇒ 目录无 key/ring 残留、无 tmp 残留
    sec2 = tmp_path / "sec_acl_fail"
    with pytest.raises(OSError):
        issue_consent_hmac_key(str(sec2))
    assert os.path.isdir(str(sec2))
    assert os.listdir(str(sec2)) == []
    # bond_salt 安全写 helper（仅 tmp）复用同一 ACL helper
    monkeypatch.setattr(secure_acl, "restrict_to_current_user", orig_restrict)
    salt_p = str(tmp_path / "sec_acl_salt" / "bond_salt.key")
    assert bd_mod._m49477_write_salt_secure(salt_p, b"S" * 32) is True
    assert secure_acl.inspect_acl(salt_p)["ok"] is True
    assert bd_mod._m49477_write_salt_secure(str(tmp_path / "x" / "bad.key"), b"short") is False
    # 测试全程生产 data/security 无新增文件
    prod_after = sorted(os.listdir(prod_sec)) if os.path.isdir(prod_sec) else []
    assert prod_after == prod_before, (prod_before, prod_after)
