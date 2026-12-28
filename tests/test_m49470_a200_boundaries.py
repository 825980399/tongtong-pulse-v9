# -*- coding: utf-8 -*-
"""★493.470 A200 WP1（价格表+UNPRICED 告警）与 WP5/WP5b（入口/重定向/审批边界）测试。"""
from __future__ import annotations

import http.client
import io
import logging
import os
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
import functions.chat.chat_service as CS
import functions.health_ui as HU
import nucleus.evolution.evolution_budget as EB
import nucleus.ssrf_guard as SG
from nucleus.llm.call_recorder import (
    _compute_cost_estimate,
    _m340_price_of,
    _m343_basis_of,
    _m343_price_state,
)


# ================================================================ WP1
def test_wp1_price_table_completed_unpriced_none_and_existing_unchanged():
    _tbl = config.EVOLUTION_LLM_PRICE_TABLE
    assert "glm-4.7-flash" in _tbl and _tbl["glm-4.7-flash"] is None
    for _m in ("glm-4.7-flash", "glm-z1-flash", "qwen-flash", "glm-5.4",
               "kimi-k2.7-code", "glm-5.3-flash"):
        assert _m in _tbl, _m
        assert _tbl[_m] is None, (_m, _tbl[_m])
    # 已有价格键不擅自改
    assert _tbl["deepseek-v4-flash"] == 0.0011
    assert _tbl["glm-4-flash"] == 0.0
    # 未定价模型：不猜价 + 四态/标签
    assert _m340_price_of("glm-4.7-flash") is None
    assert _compute_cost_estimate("glm-4.7-flash", 1000) is None
    assert _m343_basis_of("glm-4.7-flash", 1000) == "unpriced"
    _st = _m343_price_state("glm-4.7-flash")
    assert _st.get("state") == "unpriced" and _st.get("price") is None
    assert _st.get("label") == "UNPRICED"
    # 有价模型仍正常计价
    _cost = _compute_cost_estimate("deepseek-v4-flash", 1000)
    assert _cost is not None and abs(_cost - 0.0011) < 1e-9


class _CapLogger:
    def __init__(self):
        self.rows = []

    def warning(self, msg, *args):
        try:
            self.rows.append(("WARNING", msg % args if args else str(msg)))
        except Exception:
            self.rows.append(("WARNING", str(msg)))

    def info(self, msg, *args):
        try:
            self.rows.append(("INFO", msg % args if args else str(msg)))
        except Exception:
            self.rows.append(("INFO", str(msg)))

    def debug(self, msg, *args):
        try:
            self.rows.append(("DEBUG", msg % args if args else str(msg)))
        except Exception:
            self.rows.append(("DEBUG", str(msg)))


def test_wp1_unpriced_ratio_alert_and_health_fields(tmp_path, monkeypatch):
    _ts = 1798456517.0
    _cap = _CapLogger()
    monkeypatch.setattr(EB, "_module_logger", _cap)
    monkeypatch.setattr(EB, "_M49470_UNPRICED_WARN_STATE", {})
    _p = str(tmp_path / "b1.json")
    EB.record_cost(0.002, _ts, path=_p, model="deepseek-v4-flash",
                   basis="priced", origin="evolution_task")
    EB.record_cost(None, _ts, path=_p, model="glm-4-flash",
                   basis="free_zero", origin="user_query")
    EB.record_cost(None, _ts, path=_p, model="glm-4.7-flash",
                   basis="unpriced", origin="system_internal")
    _st = EB.budget_state(now=_ts, path=_p)
    assert _st["calls_all"] == 3 and _st["calls_unpriced"] == 2
    assert abs(_st["calls_unpriced_ratio"] - round(2 / 3, 4)) < 1e-4
    assert _st["calls_unpriced_alert"] is False
    assert "glm-4.7-flash" in _st["unpriced_model_list"]
    assert _st["unpriced_models"].get("glm-4.7-flash") == 1
    assert not any("UNPRICED" in m for _lv, m in _cap.rows)

    # 追加到 >80%：3/5 → 继续 2 次 unpriced = 5/7? 这里直接加到 6 次总调用里 5 次 unpriced (>80%)
    EB.record_cost(None, _ts, path=_p, model="glm-4.7-flash",
                   basis="unpriced", origin="system_internal")
    EB.record_cost(None, _ts, path=_p, model="glm-4.7-flash",
                   basis="unpriced", origin="system_internal")
    EB.record_cost(None, _ts, path=_p, model="glm-4.7-flash",
                   basis="unpriced", origin="system_internal")
    _st2 = EB.budget_state(now=_ts, path=_p)
    assert _st2["calls_all"] == 6 and _st2["calls_unpriced"] == 5
    assert _st2["calls_unpriced_ratio"] > 0.8
    assert _st2["calls_unpriced_alert"] is True
    _warns = [m for lv, m in _cap.rows if lv == "WARNING" and "UNPRICED" in m]
    assert _warns, _cap.rows
    # 同内容限频：再次调用不重复刷屏（suppressed 计数）
    EB.record_cost(None, _ts, path=_p, model="glm-4.7-flash",
                   basis="unpriced", origin="system_internal")
    _warns2 = [m for lv, m in _cap.rows if lv == "WARNING" and "UNPRICED" in m]
    assert len(_warns2) == len(_warns) == 1, _warns2
    # 健康快照 additive 字段存在（接线到快照构建方）
    from nucleus.llm import call_recorder as _CR
    _bh = _CR.m49470_budget_health()
    assert "calls_unpriced_ratio" in _bh and "calls_unpriced_alert" in _bh
    assert "unpriced_model_list" in _bh
    _src = open(os.path.join(_ROOT, "organs", "core", "PulseMetricsCollector.py"),
                encoding="utf-8").read()
    assert 'snapshot["evolution_budget"]' in _src


# ================================================================ WP5 HealthUI GET
def _http_get(port, path, headers=None):
    _conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        _conn.request("GET", path, headers=headers or {})
        _resp = _conn.getresponse()
        _body = _resp.read().decode("utf-8", "ignore")
        return _resp.status, _body
    finally:
        _conn.close()


def test_wp5_health_ui_get_same_origin_and_host_whitelist():
    _srv = ThreadingHTTPServer(("127.0.0.1", 0), HU.HealthHandler)
    _port = _srv.server_address[1]
    _th = threading.Thread(target=_srv.serve_forever, daemon=True)
    _th.start()
    try:
        _local_host = f"127.0.0.1:{_port}"
        _st_ok, _body_ok = _http_get(_port, "/", {"Host": _local_host})
        assert _st_ok == 200 and "html" in _body_ok.lower(), _st_ok
        _st_404, _ = _http_get(_port, "/params/apply_preset?key=x", {"Host": _local_host})
        assert _st_404 == 404, _st_404
        _st_badhost, _ = _http_get(_port, "/", {"Host": "evil.example.com"})
        assert _st_badhost == 403, _st_badhost
        _st_xorigin, _ = _http_get(
            _port, "/", {"Host": _local_host, "Origin": "http://evil.example.com"})
        assert _st_xorigin == 403, _st_xorigin
    finally:
        _srv.shutdown()
        _srv.server_close()


# ================================================================ WP5b PulseLung strict
class _FakeResp:
    def __init__(self, status=200, headers=None, body=b"{}"):
        self.status = status
        self.code = status
        self.headers = headers or {}
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_wp5b_strict_urlopen_rejects_metadata_and_loopback_redirect(monkeypatch):
    monkeypatch.setattr(SG, "is_safe_http_url", lambda url: (True, ""))
    for _loc in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8080/admin"):
        monkeypatch.setattr(
            urllib.request, "urlopen",
            lambda req, timeout=None, _loc=_loc: _FakeResp(
                status=302, headers={"Location": _loc}))
        _req = urllib.request.Request("https://example.com/api", data=b"{}", method="POST")
        with pytest.raises(ValueError) as _ei:
            SG.m49470_strict_urlopen(_req, timeout=1)
        assert "SSRF" in str(_ei.value) or "strict" in str(_ei.value)
    # 直连正常 URL 不回归
    _fake = _FakeResp(status=200, body=b'{"ok": true}')
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _fake)
    _req2 = urllib.request.Request("https://example.com/api", data=b"{}", method="POST")
    assert SG.m49470_strict_urlopen(_req2, timeout=1) is _fake
    # PulseLung 两处已接线 strict 收口（静态+运行兜底）
    _pl_src = open(os.path.join(_ROOT, "organs", "body", "PulseLung.py"),
                   encoding="utf-8").read()
    assert _pl_src.count("m49470_strict_urlopen") >= 2
    assert "_m49470_open(" in _pl_src and "_m49470_open2(" in _pl_src


# ================================================================ WP5b CLI 审批 TTY 守卫
def _mk_chat():
    return CS.ChatService.__new__(CS.ChatService)


def test_wp5b_approve_requires_local_tty(monkeypatch):
    _prints = []
    monkeypatch.setattr(CS, "_m188_safe_print", lambda msg="", **k: _prints.append(str(msg)))
    _calls = []

    class _FakePM:
        def __init__(self, root):
            self.root = root

        def approve_all_patches(self):
            _calls.append("approve_all")
            return {"ok": True, "approved": 1}

        def approve_patch(self, idx):
            _calls.append(("approve_patch", idx))
            return {"ok": True, "file": "x.py"}

    monkeypatch.setattr("nucleus.reasoning.PatchManager.PatchManager", _FakePM)
    # 1) 非 TTY（管道 StringIO）直接拒绝，状态不变（不实例化/不调用审批）
    monkeypatch.setattr(sys, "stdin", io.StringIO("approve all\n"))
    c = _mk_chat()
    c._approve_patch("approve all")
    assert _calls == [], _calls
    assert any("拒绝" in m for m in _prints), _prints
    _prints.clear()
    c._approve_o3_patch("approve_o3 0")
    assert _calls == [], _calls
    assert any("拒绝" in m for m in _prints), _prints

    # 2) 显式非交互（mock local_interactive=False）拒绝 approve all
    c2 = _mk_chat()
    monkeypatch.setattr(c2, "_m49466_local_interactive", lambda: False)
    _prints.clear()
    c2._approve_patch("approve all")
    assert _calls == [], _calls
    assert any("拒绝" in m for m in _prints), _prints

    # 3) 本地 TTY mock 正例仍可审批
    c3 = _mk_chat()
    monkeypatch.setattr(c3, "_m49466_local_interactive", lambda: True)
    _prints.clear()
    c3._approve_patch("approve all")
    assert _calls == ["approve_all"], _calls
    assert any("已批准" in m for m in _prints), _prints
    _prints.clear()
    _calls.clear()
    c3._approve_patch("approve 2")
    assert _calls == [("approve_patch", 2)], _calls
