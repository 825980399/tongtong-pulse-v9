# -*- coding: utf-8 -*-
"""★493.176：B 类续 57 条 debug 可见化的代表点验证（5 条）。

B 类判据：无安全副作用，只加 `level="debug"`。含 6 个补 import 文件中的 3 个验证点。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nucleus.llm.data_quality_evaluator as DQ  # noqa: E402
import nucleus.search_scheduler as SS  # noqa: E402
import organs.body.PulseKidney as PK  # noqa: E402
import organs.senses.PulseVisualCortex as PVC  # noqa: E402
import organs.senses.visual_engines.ocr_engine as OCR  # noqa: E402


def _assert_debug(case, m, func_hint):
    case.assertTrue(m.called, "silent_exc 未被调用")
    _kw = m.call_args.kwargs
    case.assertEqual(_kw.get("level"), "debug", f"B 类必须 debug，实际 {_kw}")
    case.assertIn(func_hint, str(_kw.get("where") or ""), f"where 未含函数名: {_kw}")


class TestM493176Batch10Visibility(unittest.TestCase):
    def test_01_visual_cortex_capabilities(self):
        """cv2 不可用 ⇒ 能力降级为 False 且发 debug（ImportError 分支）。"""
        _vc = object.__new__(PVC.PulseVisualCortex)
        _vc._logger = mock.Mock()      # 后续 mediapipe 兜底会走 self._log
        with mock.patch.dict(sys.modules, {"cv2": None}), \
                mock.patch.object(PVC, "silent_exc") as _se:
            _vc._detect_capabilities()
        self.assertFalse(_vc._has_opencv)
        _assert_debug(self, _se, "_detect_capabilities")

    def test_02_kidney_config_fallback(self):
        """config 不可用 ⇒ 落默认值且发 debug。"""
        _k = object.__new__(PK.PulseKidney)
        with mock.patch.dict(sys.modules, {"config": None}), \
                mock.patch.object(PK, "silent_exc") as _se:
            _k._load_kidney_config()
        _assert_debug(self, _se, "_load_kidney_config")
        self.assertTrue(hasattr(_k, "_forget_score_threshold"))

    def test_03_data_quality_bad_line(self):
        """坏 JSON 行 ⇒ 跳过且发 debug（continue_only，ValueError 分支）。"""
        _td = tempfile.mkdtemp(prefix="m493176_")
        _p = os.path.join(_td, "recs.jsonl")
        with open(_p, "w", encoding="utf-8") as _f:
            _f.write("{bad json}\n")
            _f.write(json.dumps({"ok": 1}) + "\n")
        with mock.patch.object(DQ, "silent_exc") as _se:
            _rows = DQ.load_records(_p)
        self.assertEqual(len(_rows), 1)
        _assert_debug(self, _se, "load_records")

    def test_04_ocr_process_debug(self):
        """OCR 依赖缺失/识别异常 ⇒ 降级且发 debug（本批补 import 的文件）。"""
        _td = tempfile.mkdtemp(prefix="m493176o_")
        _p = os.path.join(_td, "x.png")
        with open(_p, "wb") as _f:
            _f.write(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        with mock.patch.dict(sys.modules, {"pytesseract": None}), \
                mock.patch.object(OCR, "silent_exc") as _se:
            _r = OCR.process(_p)
        self.assertIn("text", _r)
        _assert_debug(self, _se, "process")

    def test_05_search_scheduler_downgrade(self):
        """主/降级均失败 ⇒ 状态回落且发 debug（复用原 `e` / `e2` 变量）。"""
        _s = SS.SearchScheduler()
        _s._mark_searched = mock.Mock()
        _s._should_downgrade = mock.Mock(return_value=True)
        _boom = mock.Mock(side_effect=RuntimeError("boom"))
        with mock.patch.object(SS, "silent_exc") as _se:
            _r = _s.try_schedule("测试主题_493176", fallback_func=_boom)
        self.assertEqual(_r["status"], "downgraded_failed")
        _assert_debug(self, _se, "try_schedule")


if __name__ == "__main__":
    unittest.main(verbosity=2)
