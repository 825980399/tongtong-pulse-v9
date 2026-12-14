# -*- coding: utf-8 -*-
import pytest
from organs.brain.PulseInnerWorld import PulseInnerWorld, _m346_clean_keywords
from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot


def _iw(capture):
    o = PulseInnerWorld.__new__(PulseInnerWorld)
    o._sanitize_answer = lambda x: x
    o._m269b_strict = lambda: True
    o._m269_should_write_experience = lambda *a, **k: True
    o._m269_norm = lambda x: str(x)
    o._M269_EXP_PATH = "/tmp/exp"
    o._M269_GENERIC = set()
    o._m269_nodes = lambda p: []
    class Pool:
        def add(self, n): capture.append(n)
    o.node_pool = Pool()
    return o


def test_write_experience_real_keywords_clean():
    cap = []
    o = _iw(cap)
    _id = o._m269_write_experience("胃怎么消化", "胃消化通过胃酸与蠕动",
                                   ["胃消化", "胃酸", "蠕动", "正常词"])
    assert _id and cap and cap[0].keywords == ["胃消化", "胃酸", "蠕动", "正常词"]


def test_write_experience_drops_answer_fragment():
    cap = []
    o = _iw(cap)
    o._m269_write_experience("q", "胃消化通过胃酸与蠕动",
                             ["胃通过胃酸与蠕动", "正常词"])
    assert cap[0].keywords == ["正常词"]


def test_tech_words_kept():
    assert _m346_clean_keywords("q", "a", ["AI 智能", "机器学习"]) == ["AI 智能", "机器学习"]
    assert _m346_clean_keywords("q", "a", ["C++", "Python3.12", "A_B-C"]) == [
        "C++", "Python3.12", "A_B-C"]


def test_partner_filter_removes_emotion():
    cs = ContextSnapshot(base_dir="tmp")
    f = cs._filter_memory_by_privacy({"emotion": "委屈", "emotional_tone": "negative",
                                      "answer_preview": "x" * 200}, "partner")
    assert f.get("emotion") in (None, "neutral") and len(f["answer_preview"]) == 80


def test_blood_kept():
    cs = ContextSnapshot(base_dir="tmp")
    m = {"emotion": "委屈", "emotional_tone": "negative", "answer_preview": "x" * 200}
    assert cs._filter_memory_by_privacy(m, "blood") == m


def test_append_partner_filters_in_realtime(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    cs._should_persist_conversation = lambda *a, **k: True
    cs._get_relationship_type = lambda *a, **k: "partner"
    e = {"user_name": "星轨", "question": "q", "answer_preview": "x" * 200,
         "emotion": "委屈", "emotional_tone": "negative", "timestamp": 1}
    assert cs.append_conversation_memory(e) is True
    d = __import__("json").load(open(tmp_path / "conversation_memory.json", encoding="utf-8"))
    m = d["users"]["星轨"]["memories"][0]
    assert m.get("emotion") in (None, "neutral") and len(m["answer_preview"]) == 80


def test_append_blood_keeps_emotion(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    cs._should_persist_conversation = lambda *a, **k: True
    cs._get_relationship_type = lambda *a, **k: "blood"
    e = {"user_name": "小林", "question": "q", "answer_preview": "x" * 200,
         "emotion": "委屈", "emotional_tone": "negative", "timestamp": 1}
    cs.append_conversation_memory(e)
    d = __import__("json").load(open(tmp_path / "conversation_memory.json", encoding="utf-8"))
    assert d["users"]["小林"]["memories"][0]["emotion"] == "委屈"
