# -*- coding: utf-8 -*-
"""★493.475 WP-A/B/C/D：D1/D4 清理安全底座、专属盐、三档保留期/白名单/聚合测试（全 tmp_path）。"""
from __future__ import annotations

import gzip
import hashlib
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
from nucleus.data.atomic_io import lock_for
from tools import m447_disk_cleanup as cleanup


def _now_20261230():
    return time.mktime((2026, 12, 30, 12, 0, 0, 0, 0, -1))


def _pair_line(i=0, with_unknown=True):
    row = {
        "pulse_id": f"pulse:p{i}", "type": "emit" if i % 2 == 0 else "receive",
        "organ": "心脏", "event_type": "heart.beat", "ts": 1798473603.0 + i,
        "seq": i, "target_organ": "大脑皮层", "amplitude": 1.0,
        "correlation_id": f"cid-join-{i}", "from": "heart",
        "matched_organs": ["心脏"], "layer": "L3", "ttl_ns": 1000,
        "publish_ms": 1.5, "lock_wait_ms": 0.2, "queue_depth": 3,
    }
    if with_unknown:
        row["user_question"] = "我的手机号是多少 13800138000"
        row["secret_payload"] = "SENSITIVE_BODY_MARKER_493475"
    return json.dumps(row, ensure_ascii=False)


def _write_pairs(root, day, lines):
    d = os.path.join(str(root), "data", "monitor")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"pulse_pairs_{day}.jsonl")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for ln in lines:
            f.write(ln + "\n")
    return p


def _salt_file(tmp_path, name="pairs_salt.bin", byte=b"S"):
    p = tmp_path / name
    _b = byte if isinstance(byte, (bytes, bytearray)) else bytes([byte])
    _raw = (bytes(_b) * 32)[:32]
    p.write_bytes(_raw)
    return p


def _set_salt(monkeypatch, tmp_path, template=False, name="pairs_salt.bin",
              byte=b"S"):
    if template:
        p = tmp_path / "pairs_salt_{version}.bin"
        (tmp_path / "pairs_salt_v1.bin").write_bytes(b"1" * 32)
        (tmp_path / "pairs_salt_v2.bin").write_bytes(b"2" * 32)
        monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(p))
    else:
        p = _salt_file(tmp_path, name=name, byte=byte)
        monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(p))
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_VERSION", "v1")
    return p


def test_wp_a_cli_fail_closed_pairs_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cleanup, "_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", False)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    now = _now_20261230()
    p_old = _write_pairs(tmp_path, "20261102", [_pair_line(1)])
    p_old2 = _write_pairs(tmp_path, "20261220", [_pair_line(2)])
    before = {p: open(p, "rb").read() for p in (p_old, p_old2)}
    # 非 pairs 清理项（其他能力不受影响）
    _mem = tmp_path / "data" / "reports" / "memory"
    _mem.mkdir(parents=True, exist_ok=True)
    _other = _mem / "_tm_baseline.snap.tmp"
    _other.write_text("tmp", encoding="utf-8")
    _old_ts = now - 7200
    os.utime(_other, (_old_ts, _old_ts))
    # 默认 --apply（未传 --apply-pairs）：0 个 pairs 被删/改
    rc = cleanup.main(["--apply", "--min-age-sec", "0"])
    assert rc == 0
    assert all(os.path.isfile(p) and open(p, "rb").read() == before[p]
               for p in before)
    assert not _other.exists(), "其他清理能力应保持可用"
    _out1 = capsys.readouterr().out
    assert "pulse_pairs 跳过" in _out1 and "--apply-pairs" in _out1
    # 总门关时即使传 --apply-pairs 也拒绝并说明原因
    rc2 = cleanup.main(["--apply", "--apply-pairs", "--min-age-sec", "0"])
    assert rc2 == 0
    assert all(os.path.isfile(p) and open(p, "rb").read() == before[p]
               for p in before)
    _out2 = capsys.readouterr().out
    assert "gate_off" in _out2 and "M49471_PULSE_PAIRS_CLEANUP=False" in _out2
    # 总门开但未传 --apply-pairs：仍不删/不改 pairs
    _set_salt(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    rc3 = cleanup.main(["--apply", "--min-age-sec", "0"])
    assert rc3 == 0
    assert all(os.path.isfile(p) and open(p, "rb").read() == before[p]
               for p in before)
    assert "requires_--apply-pairs" in capsys.readouterr().out
    # 显式 --apply-pairs + 总门开 + APPLY 开：仅 tmp pairs 走清理路径（旧单档 gzip）
    rc4 = cleanup.main(["--apply", "--apply-pairs", "--min-age-sec", "0"])
    assert rc4 == 0
    gz_old = p_old + ".gz"
    assert not os.path.exists(p_old) and os.path.isfile(gz_old)
    assert os.path.exists(p_old2)
    with gzip.open(gz_old, "rt", encoding="utf-8") as f:
        assert len([x for x in f if x.strip()]) == 1


def test_wp_b_salt_fail_closed_and_version_hash(tmp_path, monkeypatch, caplog):
    assert getattr(config, "M49474_PAIRS_SALT_FILE") == ""
    assert getattr(config, "M49474_PAIRS_SALT_VERSION") == "v1"
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "PULSE_PAIRS_RETENTION_DAYS", 14)
    monkeypatch.setattr(config, "M49474_PAIRS_TIERING", False)
    now = _now_20261230()
    p = _write_pairs(tmp_path, "20261201", [_pair_line(1)])
    before = open(p, "rb").read()
    # ★493.475补正 P1-2：CLEANUP=True / APPLY=False / TIERING=False 直接 run apply 拒绝
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    _r_ref_legacy = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert _r_ref_legacy.get("error") == "apply_disabled"
    assert _r_ref_legacy.get("apply") is False and _r_ref_legacy.get("disabled") is True
    assert open(p, "rb").read() == before and not os.path.exists(p + ".gz")
    # CLEANUP=False / APPLY=True 同样拒绝
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", False)
    _r_ref_gate = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert _r_ref_gate.get("disabled") is True and open(p, "rb").read() == before
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    # 无盐配置：脱敏/归档/APPLY 全部 fail-closed，源文件字节不变
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", "")
    with pytest.raises(cleanup.SaltUnavailableError):
        cleanup.m49471_hash_text("hello")
    r = cleanup.m49471_archive_and_sanitize_file(
        p, root=str(tmp_path), apply=True, now=now)
    assert r["status"] == "failed" and "salt_unavailable" in r["error"]
    assert open(p, "rb").read() == before and not os.path.exists(p + ".gz")
    rr = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert rr.get("error") == "salt_unavailable" and rr.get("archived") == 0
    assert open(p, "rb").read() == before
    # 配置了路径但文件缺失 / 非 32B / 不可读目录 ⇒ fail-closed
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(tmp_path / "missing.bin"))
    with pytest.raises(cleanup.SaltUnavailableError):
        cleanup.m49471_hash_text("hello")
    _bad = tmp_path / "short.bin"
    _bad.write_bytes(b"x" * 31)
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(_bad))
    with pytest.raises(cleanup.SaltUnavailableError):
        cleanup.m49471_hash_text("hello")
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_FILE", str(tmp_path))
    with pytest.raises(cleanup.SaltUnavailableError):
        cleanup.m49471_hash_text("hello")
    # 有效 32B 盐：版本前缀/等价/换盐不等
    _salt1 = _salt_file(tmp_path, "s1.bin", b"A")
    _salt2 = _salt_file(tmp_path, "s2.bin", b"B")
    h1a = cleanup.m49471_hash_text("same-text", salt_file=str(_salt1))
    h1b = cleanup.m49471_hash_text("same-text", salt_file=str(_salt1))
    h2 = cleanup.m49471_hash_text("same-text", salt_file=str(_salt2))
    assert h1a == h1b and h1a != h2
    assert h1a.startswith("m49471_sha256:v1:")
    assert len(h1a.split(":")[-1]) == 32
    assert cleanup.m49471_parse_hash(h1a)[0] == "v1"
    assert cleanup.m49471_verify_hash_text("same-text", h1a, salt_file=str(_salt1)) is True
    assert cleanup.m49471_verify_hash_text("other", h1a, salt_file=str(_salt1)) is False
    # 模板盐路径 + 版本轮换：v1 串在 v2 配置下仍可验；v0 旧无版本串兼容
    _set_salt(monkeypatch, tmp_path, template=True)
    assert str(cleanup.m49474_salt_path_for_version("v2")).endswith("pairs_salt_v2.bin")
    assert config.M49474_PAIRS_SALT_VERSION == "v1"
    hv1 = cleanup.m49471_hash_text("rot-text")
    assert hv1.startswith("m49471_sha256:v1:")
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_VERSION", "v2")
    hv2 = cleanup.m49471_hash_text("rot-text")
    assert hv2.startswith("m49471_sha256:v2:") and hv2 != hv1
    assert cleanup.m49471_verify_hash_text("rot-text", hv1) is True, "旧 v1 串应可验"
    assert cleanup.m49471_verify_hash_text("rot-text", hv2) is True
    _legacy_hex = hashlib.sha256(b"2" * 32 + b"\x00" + b"rot-text").hexdigest()[:32]
    legacy = "m49471_sha256:" + _legacy_hex
    assert cleanup.m49471_parse_hash(legacy) == ("v0", _legacy_hex)
    assert cleanup.m49471_verify_hash_text("rot-text", legacy) is True
    # 盐值不进入日志/清单/报告；归档成功但清单不含盐 hex
    monkeypatch.setattr(config, "M49474_PAIRS_SALT_VERSION", "v1")
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    caplog.clear()
    with caplog.at_level("DEBUG"):
        r_ok = cleanup.m49471_archive_and_sanitize_file(
            p, root=str(tmp_path), apply=True, now=now)
    assert r_ok["status"] == "archived"
    _salt_hex = (tmp_path / "pairs_salt_v1.bin").read_bytes().hex()
    assert _salt_hex not in caplog.text
    with open(r_ok.get("archive", ""), "rb") as _gf:
        _gz_raw = _gf.read()
    assert _salt_hex.encode() not in _gz_raw
    _rep = tmp_path / "rep.json"
    _rep.write_text(json.dumps({"salt_version": r_ok.get("salt_version")}),
                    encoding="utf-8")
    assert _salt_hex not in _rep.read_text(encoding="utf-8")


def test_wp_cd_tier_boundaries_gates_whitelist_aggregate(tmp_path, monkeypatch):
    now = _now_20261230()
    _set_salt(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    monkeypatch.setattr(config, "M49474_PAIRS_TIERING", True)
    monkeypatch.setattr(config, "M49474_PAIRS_TIER1_DAYS", 7)
    monkeypatch.setattr(config, "M49474_PAIRS_TIER2_DAYS", 14)
    # 边界：0(当日)/7/8/14/15 天
    days = ["20261230", "20261223", "20261222", "20261216", "20261215"]
    paths = {d: _write_pairs(tmp_path, d, [_pair_line(i) for i in range(3)])
             for i, d in enumerate(days)}
    before = {d: open(paths[d], "rb").read() for d in days}
    plan = cleanup.m49471_pairs_plan(now=now, root=str(tmp_path))
    by_day = {it["day"]: it for it in plan}
    assert by_day["20261230"]["tier"] == "tier1" and by_day["20261230"]["skip_today"]
    assert by_day["20261223"]["tier"] == "tier1" and by_day["20261223"]["age_days"] == 7
    assert by_day["20261222"]["tier"] == "tier2" and by_day["20261222"]["age_days"] == 8
    assert by_day["20261216"]["tier"] == "tier2" and by_day["20261216"]["age_days"] == 14
    assert by_day["20261215"]["tier"] == "tier3" and by_day["20261215"]["age_days"] == 15
    # dry-run 默认：不写不删
    r_dry = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=False, dry_run=True, root=str(tmp_path))
    assert r_dry["apply"] is False and r_dry["archived"] == 0
    assert all(os.path.isfile(paths[d]) and open(paths[d], "rb").read() == before[d]
               for d in days)
    assert not list(tmp_path.rglob("*.m49474.state.json"))
    # 三档总门缺一（APPLY 总门关）拒绝 APPLY 写路径（run 入口 + archive 直接入口）
    r_ref = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r_ref.get("error") == "apply_disabled"
    _r_dir_ref = cleanup.m49471_archive_and_sanitize_file(
        paths["20261222"], root=str(tmp_path), apply=True, now=now)
    assert _r_dir_ref["status"] == "disabled"
    assert _r_dir_ref["error"] == "apply_disabled"
    assert open(paths["20261222"], "rb").read() == before["20261222"]
    assert not list(tmp_path.rglob("*.m49474.state.json"))
    assert not list(tmp_path.rglob("*.gz"))
    # CLEANUP=False / APPLY=True 同样拒绝（run + archive 直接入口）
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", False)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    _r_ref_cl = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert _r_ref_cl.get("disabled") is True and _r_ref_cl.get("apply") is False
    _r_dir_cl = cleanup.m49471_archive_and_sanitize_file(
        paths["20261222"], root=str(tmp_path), apply=True, now=now)
    assert _r_dir_cl["status"] == "disabled" and _r_dir_cl["error"] == "gate_off"
    assert all(os.path.isfile(paths[d]) and open(paths[d], "rb").read() == before[d]
               for d in days)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", False)
    # 开 APPLY + TIERING：当日/tier1 不删，tier2 归档，tier3 聚合后删明文
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    r = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r["gate"] is True and r["apply"] is True and r["failed"] == 0
    for d in ("20261230", "20261223"):
        assert os.path.isfile(paths[d]), f"当日/7天文件必保留: {d}"
        assert open(paths[d], "rb").read() == before[d]
    # tier2: 8天/14天 → gzip+白名单+侧车sha256+状态文件
    for d in ("20261222", "20261216"):
        src = paths[d]
        assert not os.path.exists(src)
        gz = os.path.join(str(tmp_path), "data", "_archive",
                          "m49474_pairs", d, f"pulse_pairs_{d}.jsonl.gz")
        assert os.path.isfile(gz), gz
        assert os.path.isfile(gz + ".sha256")
        _side_sha = open(gz + ".sha256", encoding="utf-8").read().split()[0]
        assert _side_sha == hashlib.sha256(open(gz, "rb").read()).hexdigest()
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
        assert len(rows) == 3
        for row in rows:
            assert row["pulse_id"].startswith("pulse:p")
            assert row["type"] in ("emit", "receive")
            assert "SENSITIVE_BODY_MARKER" not in json.dumps(row)
            assert "13800138000" not in json.dumps(row)
            if "secret_payload" in row:
                assert row["secret_payload"].startswith("m49471_sha256:v1:")
            if "user_question" in row:
                assert row["user_question"].startswith("m49471_sha256:v1:")
        assert "SENSITIVE_BODY_MARKER" not in gzip.open(gz, "rt", encoding="utf-8").read()
        st = json.load(open(str(src) + ".m49474.state.json", encoding="utf-8"))
        for k in ("src_sha256", "src_bytes", "lines", "tier", "salt_version",
                  "target", "phase"):
            assert k in st
        assert st["tier"] == "tier2" and st["phase"] == "deleted"
        assert st["src_sha256"] == hashlib.sha256(before[d]).hexdigest()
        assert st["target"].replace("\\", "/").endswith(f"pulse_pairs_{d}.jsonl.gz")
    # tier3: 15天 → 按日聚合 + 校验后删明文
    src3 = paths["20261215"]
    assert not os.path.exists(src3)
    agg_path = os.path.join(str(tmp_path), "data", "reports",
                            "m49474_pairs_agg", "20261215.json")
    assert os.path.isfile(agg_path)
    assert os.path.isfile(agg_path + ".sha256")
    agg = json.load(open(agg_path, encoding="utf-8"))
    for k in ("day", "lines", "sha256_src", "emit_count", "receive_count",
              "by_event_type_topN", "by_organ_topN", "first_ts", "last_ts"):
        assert k in agg, k
    rows = [json.loads(x) for x in before["20261215"].decode("utf-8").splitlines() if x.strip()]
    assert agg["day"] == "20261215"
    assert agg["lines"] == len(rows)
    assert agg["sha256_src"] == hashlib.sha256(before["20261215"]).hexdigest()
    assert agg["emit_count"] == sum(1 for x in rows if x.get("type") == "emit")
    assert agg["receive_count"] == sum(1 for x in rows if x.get("type") == "receive")
    assert agg["by_event_type_topN"] == {"heart.beat": len(rows)}
    assert agg["by_organ_topN"] == {"心脏": len(rows)}
    assert agg["first_ts"] == min(x["ts"] for x in rows)
    assert agg["last_ts"] == max(x["ts"] for x in rows)
    st3 = json.load(open(str(src3) + ".m49474.state.json", encoding="utf-8"))
    assert st3["tier"] == "tier3" and st3["phase"] == "deleted"
    # 清单 required 结构 + 每项字段 + 盐值不出现
    assert r["report"] and os.path.isfile(r["report"])
    rep_txt = open(r["report"], encoding="utf-8").read()
    doc = json.loads(rep_txt)
    for k in ("at", "gate", "apply", "retention_days", "salt_version",
              "planned", "results"):
        assert k in doc, k
    assert isinstance(doc["planned"], list) and len(doc["planned"]) == 5
    for _it in doc["results"]:
        for k in ("src_rel", "tier", "age_days", "bytes_before", "bytes_after",
                  "lines", "sha256", "archive_rel", "status", "error"):
            assert k in _it, k
    _salt_hex = (tmp_path / "pairs_salt.bin").read_bytes().hex()
    assert _salt_hex not in rep_txt
    # 二次 APPLY 零动作（已清理文件不再入计划/不再生成副本）
    _arch_dir = os.path.join(str(tmp_path), "data", "_archive", "m49474_pairs")
    _before_files = sorted(os.path.relpath(os.path.join(dp, f), _arch_dir)
                           for dp, _dn, fns in os.walk(_arch_dir) for f in fns)
    r2 = cleanup.m49471_run_pairs_cleanup(
        now=now, apply=True, dry_run=False, root=str(tmp_path))
    assert r2["archived"] == 0 and r2["failed"] == 0
    _after_files = sorted(os.path.relpath(os.path.join(dp, f), _arch_dir)
                          for dp, _dn, fns in os.walk(_arch_dir) for f in fns)
    assert _after_files == _before_files


def test_wp_cd_aggregate_failure_keeps_plaintext_and_idempotent_resume(
        tmp_path, monkeypatch):
    now = _now_20261230()
    _set_salt(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    monkeypatch.setattr(config, "M49474_PAIRS_TIERING", True)
    # 聚合失败 ⇒ 拒绝删明文
    src3 = _write_pairs(tmp_path, "20261215", [_pair_line(1), _pair_line(2)])
    before3 = open(src3, "rb").read()
    def _boom(*a, **k):
        raise OSError("aggregate boom")
    monkeypatch.setattr(cleanup, "m49474_pairs_daily_aggregate", _boom)
    r = cleanup.m49471_archive_and_sanitize_file(
        src3, root=str(tmp_path), apply=True, now=now)
    assert r["status"] == "failed"
    assert os.path.isfile(src3) and open(src3, "rb").read() == before3
    st = json.load(open(src3 + ".m49474.state.json", encoding="utf-8"))
    assert st["phase"] == "failed"
    monkeypatch.undo()
    # 重设 salt/config（undo 会回滚 monkeypatch）
    _set_salt(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_CLEANUP", True)
    monkeypatch.setattr(config, "M49471_PULSE_PAIRS_APPLY", True)
    monkeypatch.setattr(config, "M49474_PAIRS_TIERING", True)
    # 中断恢复：已有 verified 状态 + 合法归档副本 ⇒ 不重复生成副本，仅完成删明文
    src2 = _write_pairs(tmp_path, "20261222", [_pair_line(1), _pair_line(2)])
    src_bytes = open(src2, "rb").read()
    src_sha = hashlib.sha256(src_bytes).hexdigest()
    gz = os.path.join(str(tmp_path), "data", "_archive", "m49474_pairs",
                      "20261222", "pulse_pairs_20261222.jsonl.gz")
    os.makedirs(os.path.dirname(gz), exist_ok=True)
    with gzip.open(gz, "wt", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"pulse_id": "p1"}) + "\n")
        f.write(json.dumps({"pulse_id": "p2"}) + "\n")
    gz_sha = hashlib.sha256(open(gz, "rb").read()).hexdigest()
    open(gz + ".sha256", "w", encoding="utf-8").write(
        f"{gz_sha}  {os.path.basename(gz)}\n")
    _gz_mtime = os.path.getmtime(gz)
    state = {"src_sha256": src_sha, "src_bytes": len(src_bytes), "lines": 2,
             "tier": "tier2", "salt_version": "v1",
             "target": "data/_archive/m49474_pairs/20261222/pulse_pairs_20261222.jsonl.gz",
             "phase": "verified", "day": "20261222", "age_days": 8}
    open(src2 + ".m49474.state.json", "w", encoding="utf-8").write(
        json.dumps(state, ensure_ascii=False))
    r_res = cleanup.m49471_archive_and_sanitize_file(
        src2, root=str(tmp_path), apply=True, now=now)
    assert r_res["status"] == "archived"
    assert not os.path.exists(src2)
    assert os.path.getmtime(gz) == _gz_mtime, "不应重复生成归档副本"
    st2 = json.load(open(src2 + ".m49474.state.json", encoding="utf-8"))
    assert st2["phase"] == "deleted"
    # 并发 append vs 归档：同源路径锁串行，行不丢、档不破
    src_c = _write_pairs(tmp_path, "20261221", [_pair_line(1), _pair_line(2)])
    lines_final = {"n": 3}
    def _appender():
        with lock_for(src_c):
            with open(src_c, "a", encoding="utf-8", newline="\n") as f:
                f.write(_pair_line(3) + "\n")
            time.sleep(0.15)
    th = threading.Thread(target=_appender)
    th.start()
    time.sleep(0.03)
    r_c = cleanup.m49471_archive_and_sanitize_file(
        src_c, root=str(tmp_path), apply=True, now=now)
    th.join()
    assert r_c["status"] == "archived" and r_c["lines"] == lines_final["n"]
    assert not os.path.exists(src_c)
    gz_c = os.path.join(str(tmp_path), "data", "_archive", "m49474_pairs",
                        "20261221", "pulse_pairs_20261221.jsonl.gz")
    with gzip.open(gz_c, "rt", encoding="utf-8") as f:
        rows = [json.loads(x) for x in f if x.strip()]
    assert len(rows) == lines_final["n"]
