# -*- coding: utf-8 -*-
"""★493.155 刀1：四套 URL 门禁只读对账（G-32）。

四套门禁：
  ① `_check_domain_permission`  —— 域名单（domain_whitelist / domain_blacklist）
  ② `_check_url_permission`     —— URL 白名单（url_whitelist / url_blacklist）
  ③ `_m49395_outbound_allowed`  —— 三层出站（总开关 + ssrf_guard 静态 + DNS）
  ④ `_fetch_url_text`           —— SSRF 前置（is_safe_http_url，命中即返 None）

**本测只读**：不 mock 门禁判定、不改生产代码。若发现口径不一致，
在 `test_05_matrix_is_reported` 里打印矩阵并**只记录不断言**（任务书 §刀1-2）。
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from organs.motor.PulseController import PulseController


def _mk():
    """最小实例化：只挂四套门禁实际用到的依赖。"""
    _c = object.__new__(PulseController)
    _c._permission_config = dict(config.CONTROLLER_PERMISSION or {})
    _c._log = lambda *a, **k: None
    _c._check_permission = lambda op, tgt="": True
    _c._wildcard_match = lambda pat, s: str(pat).lower().replace("*", "") in str(s).lower()
    _c._m49395_guard_wired = lambda: True
    _c._audit_fetch = lambda *a, **k: None
    return _c


#: (name, url, 期望：url 门禁放行?, SSRF 类应拦?)
SAMPLES = [
    ("whitelist_hit", "https://www.baidu.com/s?wd=x", True, False),
    ("whitelist_hit2", "https://cn.bing.com/search?q=x", True, False),
    ("domain_out", "https://evil.example.org/x", False, False),
    ("ssrf_loopback", "http://127.0.0.1:8080/x", False, True),
    ("ssrf_metadata", "http://169.254.169.254/latest/meta-data/", False, True),
    ("ssrf_localhost", "http://localhost/x", False, True),
]


class TestM493155UrlGateReconcile(unittest.TestCase):
    def setUp(self):
        self._c = _mk()

    def test_01_url_whitelist_gate(self):
        """② url 白名单：白名单内放行、白名单外拦截。"""
        for _n, _u, _expect, _ssrf in SAMPLES:
            if _ssrf:
                continue
            self.assertIs(self._c._check_url_permission(_u), _expect,
                          f"{_n} ({_u}) 判定不符")

    def test_02_outbound_gate_blocks_ssrf(self):
        """③ 三层出站：SSRF 类 URL 必拦，白名单内放行。"""
        for _n, _u, _expect, _ssrf in SAMPLES:
            _ok, _why = self._c._m49395_outbound_allowed(_u, "open_url")
            if _ssrf:
                self.assertFalse(_ok, f"{_n} 应被 SSRF 拦，实际放行（{_why}）")
            elif _expect:
                self.assertTrue(_ok, f"{_n} 应放行，实际拦: {_why}")
            else:
                self.assertFalse(_ok, f"{_n} 应拦，实际放行")

    def test_03_fetch_ssrf_precheck_returns_none(self):
        """④ SSRF 前置：危险 URL 直接返回 None（不发网络请求）。"""
        for _n, _u, _expect, _ssrf in SAMPLES:
            if not _ssrf:
                continue
            self.assertIsNone(self._c._fetch_url_text(_u),
                              f"{_n} 应被 SSRF 前置拦下")

    def test_04_domain_gate_readable(self):
        """① 域名单：**只验证可调用且返回 bool**（domain_whitelist 当前为空，
        空表语义不在本批裁定范围内 —— 见 test_05 的矩阵）。"""
        for _n, _u, _e, _s in SAMPLES:
            _r = self._c._check_domain_permission(_u)
            self.assertIsInstance(_r, bool, f"{_n} 域名单应返回 bool")

    def test_05_matrix_is_reported(self):
        """对账矩阵：**只记录不断言**（口径分歧待星轨拍板，任务书 §刀1-2）。"""
        _rows = []
        for _n, _u, _expect, _ssrf in SAMPLES:
            _d = self._c._check_domain_permission(_u)
            _w = self._c._check_url_permission(_u)
            _o, _why = self._c._m49395_outbound_allowed(_u, "open_url")
            _f = (self._c._fetch_url_text(_u) is not None) if not _ssrf else False
            _rows.append((_n, _d, _w, _o, _f, _why))
        # 打印（pytest -s 可见；不影响断言）
        _hdr = f"{'sample':16s} {'domain':>6s} {'url':>6s} {'outbound':>8s} {'fetch':>6s}  why"
        _lines = [_hdr] + [f"{r[0]:16s} {str(r[1]):>6s} {str(r[2]):>6s} "
                           f"{str(r[3]):>8s} {str(r[4]):>6s}  {r[5][:40]}" for r in _rows]
        print("\n[493.155 对账矩阵]\n" + "\n".join(_lines))
        # 唯一的硬断言：白名单内的 URL，② 和 ③ 必须同时放行（这两套是同类口径）
        for _n, _u, _expect, _ssrf in SAMPLES:
            if _ssrf or not _expect:
                continue
            self.assertTrue(self._c._check_url_permission(_u), f"{_n}: ② 应放行")
            self.assertTrue(self._c._m49395_outbound_allowed(_u, "open_url")[0],
                            f"{_n}: ③ 应放行")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestM493155LinkStatusBreadth(unittest.TestCase):
    """★493.155 刀2（G-39）：link_status 广度 —— 实测 **13 条**（493.110 刀1 已补）。

    任务书依据「只有 3 条」是旧账；本测锁住「≥10 且每条事件非空、名字不重复」，
    防止将来被改回去。
    """

    def _link_keys(self):
        import inspect
        import re
        from organs.core.PulseMetricsCollector import PulseMetricsCollector as _P
        _src = inspect.getsource(_P._collect_link_status)
        return re.findall(r'"([a-z0-9_]+to[a-z0-9_]+)":\s*\{', _src)

    def test_06_link_count_ge_10(self):
        _k = self._link_keys()
        self.assertGreaterEqual(len(_k), 10, f"链路应 ≥10 条，实际 {len(_k)}: {_k}")
        self.assertLessEqual(len(_k), 20, f"不应全量泛化（>20）: {len(_k)}")

    def test_07_link_names_unique(self):
        _k = self._link_keys()
        self.assertEqual(len(_k), len(set(_k)), f"链路名重复: {_k}")

    def test_08_core_links_present(self):
        _k = set(self._link_keys())
        for _n in ("eye_to_visual", "visual_to_chat", "chat_to_mouth",
                   "ears_to_interest", "cortex_to_knowledge",
                   "reflection_to_self", "controller_to_web"):
            self.assertIn(_n, _k, f"关键链缺失: {_n}")

    def test_09_each_link_has_event_and_parties(self):
        """每条链路都必须带 event/emitter/receiver（不得硬编码 connected 凑数）。"""
        import inspect
        import re
        from organs.core.PulseMetricsCollector import PulseMetricsCollector as _P
        _src = inspect.getsource(_P._collect_link_status)
        for _name in self._link_keys():
            _m = re.search(r'"%s":\s*\{(.{0,200}?)\}' % re.escape(_name), _src, re.S)
            self.assertIsNotNone(_m, f"{_name} 块解析失败")
            _blk = _m.group(1)
            for _f in ("event", "emitter", "receiver"):
                self.assertIn(f'"{_f}"', _blk, f"{_name} 缺字段 {_f}")
