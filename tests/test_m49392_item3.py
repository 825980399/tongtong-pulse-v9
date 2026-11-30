"""493.92 项3：main.py:4980 半接线补 files（补烛微 S25）。"""
import io
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _read(_rel: str) -> str:
    return io.open(os.path.join(_ROOT, _rel), encoding="utf-8").read()


def test_m49392_item3_files_passed_to_mark_pending():
    """`main.py` 必须把 files 传给 mark_pending（不再只传 applied）。"""
    _s = _read("main.py")
    assert "files=_m49392_files or None" in _s
    assert '_patch_result.get("details")' in _s


def test_m49392_item3_files_triggers_marker(monkeypatch, tmp_path):
    """传 files ⇒ auto_commit.mark_pending 被调用；不传 ⇒ 不调用（半接线表现）。"""
    import tools.evolution.auto_commit_own_patches as _A
    from nucleus.reasoning.SelfVerifier import SelfVerifier
    _calls = []

    def _fake(files=None, **kw):
        _calls.append(files)
        return {"ok": True}

    monkeypatch.setattr(_A, "mark_pending", _fake)
    _v = SelfVerifier(str(tmp_path))
    _v.mark_pending(2, files=["a.py", "b.py"])
    assert _calls == [["a.py", "b.py"]], _calls
    _calls.clear()
    _v.mark_pending(2)
    assert _calls == [], "不传 files 时不应调用 marker"


def test_m49392_item3_only_applied_files_collected():
    """只收集 status 含 applied/success 的文件（跳过 skipped/failed）。"""
    _s = _read("main.py")
    assert '"applied" in _st92 or "success" in _st92' in _s


def test_m49392_item3_mark_pending_signature_has_files():
    """`mark_pending` 必须支持 files 参数（原签名已有，此处防回退）。"""
    import inspect
    from nucleus.reasoning.SelfVerifier import SelfVerifier
    _sig = inspect.signature(SelfVerifier.mark_pending)
    assert "files" in _sig.parameters, list(_sig.parameters)
