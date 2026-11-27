# -*- coding: utf-8 -*-
"""★493.131 刀1：VectorStore 容量制改造 —— 7 条不变式/自锁/等价单测。

★ 全部用 tmp 路径（patch `_load_config`），**绝不碰 data/knowledge/vectors.npz 生产库**。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np

from nucleus.semantic import VectorStore as _VS_MOD
from nucleus.semantic.VectorStore import VectorStore

_DIM = 512   # 与 VectorEncoder 的 expected_dim 一致（verify_vector 会校验）


def _mk_vs(tmpdir):
    _cfg = {"expected_dim": _DIM,
            "vector_file": os.path.join(tmpdir, "v.npz"),
            "vector_meta_file": os.path.join(tmpdir, "m.json"),
            "model_name": ""}
    with mock.patch.object(_VS_MOD, "_load_config", return_value=_cfg):
        return VectorStore()


def _vec(seed: int) -> np.ndarray:
    _rng = np.random.default_rng(seed)
    _v = _rng.random(_DIM).astype(np.float32)
    return _v / (np.linalg.norm(_v) + 1e-9)


class TestM493131Capacity(unittest.TestCase):
    def test_T1_put_1000_keeps_invariant(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(1000):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
            self.assertEqual(_vs._n, 1000)
            self.assertEqual(len(_vs._ids), 1000)
            self.assertEqual(_vs._matrix.shape, (_vs._cap, _DIM))
            self.assertGreaterEqual(_vs._cap, 1000)
            _vs._assert_capacity_invariant(force=True)

    def test_T2_grow_count_bounded(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(1000):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
            self.assertLessEqual(_vs._grow_count, 12,
                                 f"扩容 {_vs._grow_count} 次 > 12（1.5 倍策略异常）")

    def test_T3_flush_then_reload_no_self_lock(self):
        """§1.4 自锁陷阱：落盘必须截断，否则下次加载拒绝。"""
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(37):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
            self.assertTrue(_vs.flush(force=True))
            _vs2 = _mk_vs(_td)
            _vs2._ensure_loaded()
            self.assertEqual(_vs2._matrix.shape[0], len(_vs2._ids),
                             "磁盘 matrix 行数 ≠ node_ids 条数 ⇒ 下次启动会拒绝加载")
            self.assertEqual(_vs2._ids, _vs._ids)
            self.assertEqual(_vs2._n, _vs._n)

    def test_T4_search_equivalent_on_small_fixture(self):
        """小规模等价：正交向量 ⇒ top-1 必须是自己。"""
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            _base = np.zeros((6, _DIM), dtype=np.float32)
            for _i in range(6):
                _base[_i, _i % _DIM] = 1.0
            for _i in range(6):
                _vs.put(f"e{_i}", f"t{_i}", _base[_i])
            _res = _vs.search_by_vector(_base[3], top_k=3, apply_gate=False)
            self.assertTrue(_res)
            self.assertEqual(_res[0][0], "e3", _res)
            self.assertAlmostEqual(float(_res[0][1]), 1.0, places=5)

    def test_T5_remove_then_compact_shrinks(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(200):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
            for _i in range(100):
                _vs.remove(f"n{_i}")
            _cap_before = _vs._cap
            # ★flush 内部的「物理压缩」就是任务书说的 compact（该方法名不存在）
            _vs.flush(force=True)
            self.assertEqual(_vs._n, len(_vs._ids))
            self.assertEqual(_vs._cap, _vs._n)
            self.assertLessEqual(_vs._cap, _cap_before)
            _vs._assert_capacity_invariant(force=True)

    def test_T6_inplace_update_keeps_capacity(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(50):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
            _cap, _n = _vs._cap, _vs._n
            _new = _vec(999)
            _vs.put("n7", "t7", _new)
            self.assertEqual(_vs._n, _n, "原地更新不得改 _n")
            self.assertEqual(_vs._cap, _cap, "原地更新不得扩容")
            np.testing.assert_allclose(_vs._matrix[7], _new, rtol=1e-5)
            _vs._assert_capacity_invariant(force=True)

    def test_T7_invariant_after_each_stage(self):
        with tempfile.TemporaryDirectory() as _td:
            _vs = _mk_vs(_td)
            for _i in range(300):
                _vs.put(f"n{_i}", f"t{_i}", _vec(_i))
                if _i % 50 == 0:
                    _vs._assert_capacity_invariant(force=True)
            for _i in range(0, 300, 3):
                _vs.remove(f"n{_i}")
                if _i % 60 == 0:
                    _vs._assert_capacity_invariant(force=True)
            _vs.flush(force=True)
            _vs._assert_capacity_invariant(force=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
