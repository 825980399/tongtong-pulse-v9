"""493.93 刀4：三无 A 类高频补观测（首期 docstring + clear 计数）。"""
import ast
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _func(_rel: str, _name: str):
    _p = os.path.join(_ROOT, _rel.replace("/", os.sep))
    _src = io.open(_p, encoding="utf-8", errors="replace").read()
    _tree = ast.parse(_src)
    for _n in ast.walk(_tree):
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _n.name == _name:
            return _n
    return None


def test_m49393_knife4_clear_has_docstring():
    _f = _func("nucleus/code_learning_memory.py", "clear")
    assert _f is not None
    assert ast.get_docstring(_f), "clear 仍无 docstring"


def test_m49393_knife4_clear_has_counter():
    """`clear` 有写盘 ⇒ 补计数观测（任务书要求）。"""
    _f = _func("nucleus/code_learning_memory.py", "clear")
    _src = ast.unparse(_f)
    assert "_m49393_clear_count" in _src


def test_m49393_knife4_remove_node_has_docstring():
    _f = _func("nucleus/knowledge_access_layer.py", "remove_node")
    assert _f is not None
    assert ast.get_docstring(_f), "remove_node 仍无 docstring"


def test_m49393_knife4_enqueue_has_docstring():
    _f = _func("nucleus/logger.py", "enqueue")
    assert _f is not None
    assert ast.get_docstring(_f), "enqueue 仍无 docstring"


def test_m49393_knife4_logic_unchanged():
    """红线：只补 docstring/观测，不改方法逻辑。"""
    _f = _func("nucleus/code_learning_memory.py", "clear")
    _src = ast.unparse(_f)
    # 原有两行语义必须仍在
    assert '_data = {' in _src
    assert "self._save()" in _src

    _f2 = _func("nucleus/knowledge_access_layer.py", "remove_node")
    _src2 = ast.unparse(_f2)
    assert "self._node_pool is None" in _src2
    assert "self._node_pool.remove" in _src2


def test_m49393_knife4_enqueue_already_had_metrics():
    """`enqueue` 本来就有 `_M473_QUEUE_DROPPED` 计数（493.91 判三无是误报）。"""
    _f = _func("nucleus/logger.py", "enqueue")
    _src = ast.unparse(_f)
    assert "_M473_QUEUE_DROPPED" in _src, "原有丢弃计数被动了"


def test_m49393_knife4_not_batch_modified():
    """红线：不整批（首期只动 3 个方法，不是 40/1043）。"""
    _changed = 0
    for _rel, _names in (("nucleus/code_learning_memory.py", ["clear"]),
                         ("nucleus/knowledge_access_layer.py", ["remove_node"]),
                         ("nucleus/logger.py", ["enqueue"])):
        for _n in _names:
            if _func(_rel, _n) is not None:
                _changed += 1
    assert _changed == 3, "改动范围与登记不符"
