# -*- coding: utf-8 -*-
"""★493.223D：fallback 纯 HTTP（搜索链不再开有头窗口）。"""
from organs.motor.PulseController import PulseController


def _ctrl():
    c = PulseController.__new__(PulseController)
    c.LOGS = []
    c.DIGESTS = []
    c._log = lambda lv, msg, *a: c.LOGS.append(str(msg))
    c._fetch_url_text = lambda u: "<html>正文内容足够长用于测试</html>"
    c._extract_main_content = lambda h: "正文内容"
    c._emit_digest = lambda text, tag, **k: c.DIGESTS.append((text, tag))
    c._open_browser_url = lambda u: (_ for _ in ()).throw(AssertionError("不得开有头"))
    return c


def test_1_fallback_no_headed():
    c = _ctrl()
    r = c._fallback_single_search("https://example.com/a", "reason", {})
    assert r["status"] == "fallback_search_completed"
    assert any("[493.223D]" in m for m in c.LOGS), c.LOGS


def test_2_fallback_return_shape():
    c = _ctrl()
    r = c._fallback_single_search("https://example.com/b", "r2", {})
    assert {"status", "articles_digested", "total_chars", "search_topic"} <= set(r)
    assert r["total_chars"] == len("<html>正文内容足够长用于测试</html>")
    assert r["articles_digested"] == 1
