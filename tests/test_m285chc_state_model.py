# -*- coding: utf-8 -*-
"""★493.285-ch-c 刀4：model 变更自动作废旧状态。"""
from __future__ import annotations

import nucleus.llm.channel_state_store as S


def test_model_change_resets_state(monkeypatch):
    S._LOADED = True
    S._STATES["x"] = {"state": "auth_failed", "fail_count": 9,
                      "model": "glm-5.3", "next_revive_at": 0.0,
                      "last_error": "x"}
    monkeypatch.setattr(S, "_current_model", lambda _n: "deepseek-v4-pro")
    monkeypatch.setattr(S, "_save_locked", lambda: True)
    assert S.state_of("x") == "ok"
    row = S._STATES["x"]
    assert row["fail_count"] == 0 and row["last_error"] == ""
    assert row["model"] == "deepseek-v4-pro"


def test_retired_not_auto_reset(monkeypatch):
    S._LOADED = True
    S._STATES["y"] = {"state": "retired", "fail_count": 3,
                      "model": "old", "next_revive_at": 0.0,
                      "last_error": "retired"}
    monkeypatch.setattr(S, "_current_model", lambda _n: "new")
    monkeypatch.setattr(S, "_save_locked", lambda: True)
    assert S.state_of("y") == "retired"
