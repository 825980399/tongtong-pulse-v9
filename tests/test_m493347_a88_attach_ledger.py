# -*- coding: utf-8 -*-
import pytest
import config as _cfg349


@pytest.fixture(autouse=True)
def _nodry349(monkeypatch):
    monkeypatch.setattr(_cfg349, "CONVERSATION_POOL_DRY_RUN", False)


import threading, time
from organs.brain.PulseCortex import PulseCortex


def _c(rows):
    c = PulseCortex.__new__(PulseCortex)
    c._m345_dialog_ctx = {"cid": {"question": "你的胃怎么消化", "user_name": "小林", "ts": time.time()}}
    c._m345_ledgered = {}; c._m345_lock = threading.Lock()
    c._log = lambda *a, **k: rows.append(str(a[-1]))
    c._log_ignored_exception = lambda *a, **k: None
    class IW:
        def _record_conversation(self, *a, **k): rows.append("REC")
    c.inner_world = IW()
    return c


def test_conf_missing_defaults_05_and_records():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "cid",
                           "content": "胃通过胃酸和蠕动消化食物。"}, {})
    assert "REC" in rows and any("confidence_source=default" in x for x in rows)


def test_conf_none_defaults_05():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "cid",
                           "confidence": None, "content": "胃通过胃酸和蠕动消化食物。"}, {})
    assert "REC" in rows


def test_no_cid_no_record():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "cortex", "content": "胃通过胃酸和蠕动消化食物。"}, {})
    assert "REC" not in rows


def test_text_only_no_record():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "crisis_referral", "correlation_id": "cid",
                           "text": "危机文案"}, {})
    assert "REC" not in rows


def test_short_content_no_record():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "cid",
                           "confidence": 0.9, "content": "八个字答案"}, {})
    assert "REC" not in rows


def test_content_key_crisis_records():
    rows = []; c = _c(rows)
    c._m345_ledger_dialog({"source": "cortex", "correlation_id": "cid",
                           "confidence": 0.9, "content": "胃通过胃酸和蠕动消化食物。"}, {})
    assert "REC" in rows
