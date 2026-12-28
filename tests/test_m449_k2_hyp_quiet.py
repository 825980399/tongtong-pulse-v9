# -*- coding: utf-8 -*-
"""449 刀2 + 493.464 A188-1：假设缺判据——首次 WARNING，老条目不再逐条 DEBUG（聚合汇总）。"""
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config
from nucleus.mnemosyne.verification_learning_hub import VerificationLearningHub


def _hub(tmp_path, monkeypatch, quiet=True):
    monkeypatch.setattr(config, "ENABLE_M449_HYP_QUIET", quiet, raising=True)
    _h = VerificationLearningHub(
        file_path=str(tmp_path / "vl.json"),
        strategies_path=str(tmp_path / "ls.json"))
    _rec = []

    def _fake_log(level, message, exc_info=False):
        _rec.append((str(getattr(level, "name", level)), message))

    _h._log = _fake_log
    return _h, _rec


def _entry(**kw):
    _e = {"rule": "code_issue_lesson::silent_exception", "organ": "x", "tag": "t",
          "applied_total": 1, "first_seen": time.time(), "last_seen": time.time()}
    _e.update(kw)
    return _e


def test_first_time_warns_then_quiets(tmp_path, monkeypatch):
    """★核心：同一条老条目连扫三轮 —— 首次 1 次 WARNING，之后不再逐条 DEBUG。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = _entry()
    for _ in range(3):
        _h._m409_annotate_entry(_e, _e["rule"], False)
    assert [r[0] for r in _rec] == ["WARNING"], _rec
    assert _e.get("missing_criterion") is True, _e
    assert getattr(_h, "_m449_suppressed", 0) == 2


def test_counter_records_suppressed(tmp_path, monkeypatch):
    _h, _ = _hub(tmp_path, monkeypatch)
    _e = _entry()
    for _ in range(3):
        _h._m409_annotate_entry(_e, _e["rule"], False)
    assert getattr(_h, "_m449_suppressed", 0) == 2, getattr(_h, "_m449_suppressed", None)


def test_already_marked_entry_is_debug_from_the_start(tmp_path, monkeypatch):
    """盘账里本来就带标记的老条目（生产 40/40 条都是）⇒ 不逐条打印，仅累计压掉计数。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = _entry(missing_criterion=True)
    _h._m409_annotate_entry(_e, _e["rule"], False)
    assert _rec == [], _rec
    assert getattr(_h, "_m449_suppressed", 0) == 1


def test_new_entry_still_warns(tmp_path, monkeypatch):
    """新条目第一次发现必须 WARNING（降噪不能把新问题也压掉）。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = {"rule": "brand_new", "organ": "x", "tag": "t"}
    _h._m409_annotate_entry(_e, "brand_new", True)
    assert _rec[-1][0] == "WARNING", _rec[-1]
    assert _e.get("missing_criterion") is True, _e
    # 第二轮同一新条目（已带标记）⇒ 不再逐条 DEBUG，只累计计数
    _h._m409_annotate_entry(_e, "brand_new", True)
    assert len(_rec) == 1 and _rec[0][0] == "WARNING", _rec
    assert getattr(_h, "_m449_suppressed", 0) == 1


def test_complete_entry_logs_nothing(tmp_path, monkeypatch):
    """判据齐全的条目不告警、也不计数（别把正常件算进"压掉"里）。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = _entry(observable_criterion={"kind": "recurrence", "name": "x"},
                observation_window="24h", due_at=time.time() + 86400)
    _h._m409_annotate_entry(_e, _e["rule"], True)
    assert _rec == [], _rec
    assert getattr(_h, "_m449_suppressed", 0) == 0


def test_switch_off_restores_warning_every_round(tmp_path, monkeypatch):
    _h, _rec = _hub(tmp_path, monkeypatch, quiet=False)
    _e = _entry()
    for _ in range(3):
        _h._m409_annotate_entry(_e, _e["rule"], False)
        assert _rec[-1][0] == "WARNING", _rec[-1]
    assert getattr(_h, "_m449_suppressed", 0) == 0


def test_debug_message_carries_key_and_count(tmp_path, monkeypatch):
    """每满 100 条老条目汇总 1 行 DEBUG，含累计压掉条数与示例 key。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = _entry(missing_criterion=True)
    for _ in range(100):
        _h._m409_annotate_entry(_e, _e["rule"], False)
    assert len(_rec) == 1, _rec
    _msg = _rec[-1][1]
    assert _rec[-1][0] == "DEBUG", _rec[-1]
    assert "[449刀2]" in _msg, _msg
    assert "已标过" in _msg, _msg
    assert "累计压掉 100 条" in _msg, _msg
    assert _e["rule"][:20] in _msg, _msg


def test_old_entries_batch_aggregate_at_most_one_debug(tmp_path, monkeypatch):
    """连续/批量老条目 N 条：≤1 行 DEBUG，`_m449_suppressed` 精确累加。"""
    _h, _rec = _hub(tmp_path, monkeypatch)
    _e = _entry(missing_criterion=True)
    for _ in range(99):
        _h._m409_annotate_entry(_e, _e["rule"], False)
    assert _rec == [] and _h._m449_suppressed == 99
    _h._m409_annotate_entry(_e, _e["rule"], False)
    assert len(_rec) == 1 and _rec[-1][0] == "DEBUG"
    assert _h._m449_suppressed == 100
    # 同瞬再扫 100 条（60s 冷却窗内）：不产生第二行；计数继续精确累加
    for _ in range(100):
        _h._m409_annotate_entry(_e, _e["rule"], False)
    assert len([r for r in _rec if r[0] == "DEBUG"]) == 1, _rec
    assert _h._m449_suppressed == 200
