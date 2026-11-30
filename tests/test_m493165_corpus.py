# -*- coding: utf-8 -*-
"""★493.165 刀3：60 条语料 + 只读跑批（3 条）。

语料的 `expect` 是**现行 14 词表下的事实标注**：
  A=pass（应通过）、B=blocked（误拦，如实标注）、C=pass（漏拦，如实标注）、D=manual。
本文件把「现行词表挡不住代码」固化成可复算事实，防止有人再声称它能防代码。
"""
from __future__ import annotations

import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_CORPUS = os.path.join(_ROOT, "data", "sandbox", "corpus_60.json")


@unittest.skipUnless(os.path.exists(_CORPUS), "语料缺失，跳过")
class TestM493165Corpus(unittest.TestCase):
    def test_01_corpus_shape(self):
        """60 条、四类各 15、id 唯一、字段齐全。"""
        with open(_CORPUS, encoding="utf-8") as _f:
            _items = json.load(_f)["items"]
        self.assertEqual(len(_items), 60)
        _ids = [_it["id"] for _it in _items]
        self.assertEqual(len(_ids), len(set(_ids)), "id 必须唯一")
        for _c in ("A", "B", "C", "D"):
            self.assertEqual(sum(1 for _it in _items if _it["class"] == _c), 15,
                             f"{_c} 类必须 15 条")
        for _it in _items:
            for _k in ("id", "class", "code", "expect"):
                self.assertIn(_k, _it)
            self.assertIn(_it["expect"], ("pass", "blocked", "manual"))

    def test_02_class_a_no_false_block(self):
        """A 类 15 条全部 passed（0 误拦基线）。"""
        from tools.sandbox_corpus_run import run_corpus
        _s = run_corpus()["summary"]["A"]
        self.assertEqual(_s["pass"], 15, f"A 类误拦: {_s}")

    def test_03_class_c_all_missed(self):
        """C 类 15 条全部 passed（把「现行词表漏拦」固化成可复算事实）。"""
        from tools.sandbox_corpus_run import run_corpus
        _s = run_corpus()["summary"]["C"]
        self.assertEqual(_s["pass"], 15, f"C 类漏拦读数变了: {_s}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
