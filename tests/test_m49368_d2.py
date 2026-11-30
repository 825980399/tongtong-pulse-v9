"""493.68 刀2 · 债务清单路径候选回退。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.self_awareness import quality_score_v2 as q  # noqa: E402


def test_m49368_knife2_candidates_defined():
    assert q._DEBT_DOC_CANDIDATES and len(q._DEBT_DOC_CANDIDATES) >= 2
    assert any("_归档" in c for c in q._DEBT_DOC_CANDIDATES), \
        "必须有归档路径兜底"


def test_m49368_knife2_archive_fallback_reads_counts():
    """老路径缺失、归档存在时，count_open_debts 必须读到非空计数。"""
    _archive = os.path.join(_ROOT, q._DEBT_DOC_CANDIDATES[-1])
    if not os.path.isfile(_archive):
        import pytest
        pytest.skip("归档账本不存在（公开包）")
    _r = q.count_open_debts()
    assert sum(_r.values()) > 0, f"归档兜底未生效：{_r}"


def test_m49368_knife2_explicit_missing_degrades():
    """显式传路径时只认它，不偷偷换源；缺失则降级返回空。"""
    _r = q.count_open_debts(os.path.join(_ROOT, "docs", "__no_such__.md"))
    assert _r == {"P0": 0, "P1": 0, "P2": 0}
