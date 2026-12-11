# -*- coding: utf-8 -*-
"""★493.309 刀2：工具注册表进启动链（4 个代码检查工具，无 external_command）。"""
from __future__ import annotations

import logging

import config
import nucleus.tooling.ToolRegistry as trmod


def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TOOL_REGISTRY_PATH",
                        str(tmp_path / "tool_registry.json"), raising=False)
    trmod._tool_registry = None
    return trmod


def _names(reg):
    return sorted(str(t.get("name", "")) for t in reg.list_tools())


def test_309_registers_four_code_tools(monkeypatch, tmp_path):
    m = _fresh(monkeypatch, tmp_path)
    m.register_default_tools()
    names = _names(m.get_tool_registry())
    assert names == ["bandit_check", "compile_check", "mypy_check", "ruff_check"]


def test_309_external_command_skipped_with_log(monkeypatch, tmp_path, caplog):
    m = _fresh(monkeypatch, tmp_path)
    with caplog.at_level(logging.INFO, logger="pulse.module.ToolRegistry"):
        m.register_default_tools()
    assert "external_command" not in _names(m.get_tool_registry())
    assert any("跳过 external_command" in r.message for r in caplog.records)


def test_309_persist_and_reload(monkeypatch, tmp_path):
    m = _fresh(monkeypatch, tmp_path)
    m.register_default_tools()
    p = config.TOOL_REGISTRY_PATH
    assert __import__("os").path.isfile(p)
    r2 = m.ToolRegistry()
    assert r2.load(p) == 4
    assert len(r2.list_tools()) == 4
