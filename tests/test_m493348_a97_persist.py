# -*- coding: utf-8 -*-
import json, os
from nucleus.mnemosyne.ContextSnapshot import ContextSnapshot
from organs.identity.PulseSelfAwareness import PulseSelfAwareness


def _entry(user, emotion="委屈"):
    return {"user_name": user, "question": "q", "answer_preview": "x" * 200,
            "emotion": emotion, "emotional_tone": "negative", "timestamp": 1}


def test_awareness_none_star_persists_filtered(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    assert cs.append_conversation_memory(_entry("星轨"), None) is True
    d = json.load(open(tmp_path / "conversation_memory.json", encoding="utf-8"))
    m = d["users"]["星轨"]["memories"][0]
    assert m.get("emotion") in (None, "neutral") and len(m["answer_preview"]) == 80


def test_awareness_none_daughter_kept(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    assert cs.append_conversation_memory(_entry("<CREATOR_DAUGHTER>"), None) is True
    d = json.load(open(tmp_path / "conversation_memory.json", encoding="utf-8"))
    m = d["users"]["<CREATOR_DAUGHTER>"]["memories"][0]
    assert m["emotion"] == "委屈"


def test_awareness_none_stranger_not_persist(tmp_path):
    cs = ContextSnapshot(base_dir=str(tmp_path))
    assert cs.append_conversation_memory(_entry("陌生人甲"), None) is False


def _sa(tmp_path):
    o = PulseSelfAwareness.__new__(PulseSelfAwareness)
    o._personas = {}; o._persona_path = str(tmp_path / "personas.json")
    o._log = lambda *a, **k: None
    o._init_preset_personas()
    return o


def test_persona_roundtrip_and_core_lock(tmp_path):
    p = tmp_path / "personas.json"
    p.write_text(json.dumps({
        "星轨": {"relationship_type": "friend", "interactions": 7},
        "小林": {"relationship_type": "stranger"},
        "测试用户X": {"relationship_type": "acquaintance", "interactions": 1},
    }, ensure_ascii=False), encoding="utf-8")
    o = _sa(tmp_path); o._load_personas_from_disk()
    assert o._personas["星轨"]["relationship_type"] == "friend"
    assert o._personas["小林"]["relationship_type"] == "blood"
    assert o._personas["测试用户X"]["relationship_type"] == "acquaintance"


def test_persona_save_fields_only(tmp_path):
    o = _sa(tmp_path); o._save_personas_to_disk()
    with open(tmp_path / "personas.json", encoding="utf-8") as f:
        d = json.load(f)
    row = d["小林"]
    assert set(row) <= {"relationship_type", "dimensions", "interactions", "last_seen"}
