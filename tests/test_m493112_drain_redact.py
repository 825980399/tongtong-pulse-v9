# -*- coding: utf-8 -*-
"""★493.112 刀1/刀2：drain 脱敏 / 限流 / 计数（7 用例）+ E-1 显式括号（1 用例）。

覆盖：四条脱敏规则各 1 / 每秒限流 1 / 关开关 1 / `get_drain_stats` 字段齐 1 /
      刀2 的 AST 括号结构 1。
"""
import ast
import io
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from nucleus import subprocess_drain as SD  # noqa: E402
from nucleus.mnemosyne import ReasoningExperience as _RE  # noqa: E402


def _run(tmp_path, name, lines, max_bytes=16 * 1024 * 1024):
    SD.reset_for_tests()
    _p = str(tmp_path / (name + ".log"))
    _t = SD.start_drain(io.StringIO("".join(lines)), name, _p, max_bytes=max_bytes)
    if _t is not None:
        _t.join(timeout=10)
    _txt = ""
    if os.path.isfile(_p):
        with open(_p, encoding="utf-8") as _f:
            _txt = _f.read()
    return _txt, SD.get_drain_stats()


def _body(txt: str) -> list:
    _i = txt.find("=====")
    if _i < 0:
        return txt.splitlines()
    _nl = txt.find("\n", _i)
    return txt[_nl + 1:].splitlines() if _nl >= 0 else []


def test_redact_url_query(tmp_path):
    """URL query 值被抹掉、键名保留。"""
    _txt, _st = _run(tmp_path, "url", ["https://x.com/p?a=1&token=abc123\n"])
    assert _body(_txt)[0] == "https://x.com/p?a=***&token=***"
    assert _st["pipes"]["url"]["redacted"] == 2


def test_redact_sk_key(tmp_path):
    """`sk-` 密钥整体抹成 `sk-***`。"""
    _txt, _st = _run(tmp_path, "sk", ["key=sk-ABCDEFGH12345678\n"])
    assert _body(_txt)[0] == "key=sk-***"
    assert _st["pipes"]["sk"]["redacted"] == 1


def test_redact_bearer(tmp_path):
    """`Bearer <token>` 保留前缀、抹 token。"""
    _txt, _st = _run(tmp_path, "bearer",
                     ["Authorization: Bearer eyJhbGciOiJIUzI1\n"])
    assert _body(_txt)[0] == "Authorization: Bearer ***"
    assert _st["pipes"]["bearer"]["redacted"] == 1


def test_redact_win_user(tmp_path):
    """`X:\\Users\\<name>` 抹用户名、保留后半段。"""
    _txt, _st = _run(tmp_path, "win",
                     ["C:\\Users\\Administrator\\AppData\\Roaming\n"])
    assert _body(_txt)[0] == "C:\\Users\\***\\AppData\\Roaming"
    assert _st["pipes"]["win"]["redacted"] == 1


def test_rate_limit_drops_beyond_cap(tmp_path):
    """一秒 201 行 ⇒ 落盘 200、`dropped=1`（上限默认 200/秒）。"""
    _t = time.time()
    _frac = _t - int(_t)
    if _frac > 0.7:
        time.sleep(1.02 - _frac)      # 等到下一整秒，避免跨秒
    _txt, _st = _run(tmp_path, "rate", ["row-%03d\n" % _i for _i in range(201)])
    assert len(_body(_txt)) == 200
    assert _st["pipes"]["rate"]["dropped"] == 1


def test_switch_off_keeps_raw(tmp_path, monkeypatch):
    """`M493112_DRAIN_REDACT=False` ⇒ 原样落盘、`redacted=0`。"""
    monkeypatch.setattr(config, "M493112_DRAIN_REDACT", False)
    _txt, _st = _run(tmp_path, "off",
                     ["https://x.com/p?a=1&token=abc123\n"])
    assert _body(_txt)[0] == "https://x.com/p?a=1&token=abc123"
    assert _st["pipes"]["off"]["redacted"] == 0


def test_stats_fields_complete(tmp_path):
    """`get_drain_stats()["pipes"][*]` 必须有 `dropped`/`redacted`，且旧字段不丢。"""
    _run(tmp_path, "fields", ["hello\n"])
    _pipes = SD.get_drain_stats()["pipes"]
    assert _pipes, "pipes 为空"
    for _v in _pipes.values():
        assert {"lines", "bytes", "errors", "dropped", "redacted"} <= set(_v)
        assert all(isinstance(_v[_k], int) for _k in _v)


def test_e1_explicit_parens_ast():
    """★493.112 刀2（E-1）：`If.test` 为 `BoolOp(Or)` 且左操作数是 `BoolOp(And)`。"""
    with open(_RE.__file__, encoding="utf-8") as _f:
        _tree = ast.parse(_f.read())
    _cls = next(n for n in _tree.body
                if isinstance(n, ast.ClassDef)
                and n.name == "ReasoningExperience")
    _fn = next(n for n in _cls.body
               if isinstance(n, ast.FunctionDef) and n.name == "record")
    _hits = [
        n for n in ast.walk(_fn)
        if isinstance(n, ast.If)
        and isinstance(n.test, ast.BoolOp)
        and isinstance(n.test.op, ast.Or)
        and isinstance(n.test.values[0], ast.BoolOp)
        and isinstance(n.test.values[0].op, ast.And)
    ]
    assert _hits, "没找到 (A and B) or C 结构的 if —— 显式括号丢了？"
    assert any(
        any(isinstance(_x, ast.Constant) and _x.value == "remote_api_confirmed"
            for _x in ast.walk(_t.test))
        for _t in _hits
    ), "该 if 里没有 remote_api_confirmed 分支"
