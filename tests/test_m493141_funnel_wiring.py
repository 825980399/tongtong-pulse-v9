# -*- coding: utf-8 -*-
"""★493.141 反向用例（6 条）—— 甲组记账接线 + 乙组 139 尾巴。

1. note() 五键落盘非 0（不是"没记"）
2. record_evolution_round(eligible_found=0) 记 0（不退化成 found）
3. record_evolution_round(eligible_found=None) 退化 found（旧兼容）
4. _M493141_EXTRA_CODE_FIXABLE == {"periodic_task_no_reentry"} 且不在 13 类里
5. PeriodicTestScheduler：0xC0000005 + "失败 0 项" ⇒ passed；无该串 ⇒ failed
6. PulseController 超时文案取 inline_wait(8) 而非 total_timeout(60)
"""
from __future__ import annotations

import glob
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus.evolution import PatchAutoApprover as _pa
_pts_mod = sys.modules["nucleus.evolution.PeriodicTestScheduler"]  # 真模块（包级同名导出的是类）
from nucleus.evolution import repair_funnel as _rf
from nucleus.evolution.PeriodicTestScheduler import PeriodicTestScheduler
from nucleus.reasoning import SafeEvolutionExecutor as _see


class TestM493141FunnelWiring(unittest.TestCase):
    # ---------- 1. note 五键落盘 ----------
    def test_01_note_writes_five_keys(self):
        with tempfile.TemporaryDirectory() as _td:
            _ok = _rf.note({
                "candidate": 9, "cooldown_skipped": 0, "forced_recheck": 0,
                "admitted": 9, "planned": 9, "processed": 9, "submitted": 3,
                "cool_skipped_by_policy": 0, "cooldown_registered": 0,
                "cooled_detail": [],
                "local_eligible": 3, "local_generated": 2, "local_verified": 1,
                "submitted_to_approval": 4, "eligible_found": 3,
            }, root=_td)
            self.assertTrue(_ok, "note() 返回 False（未落盘）")
            _files = glob.glob(os.path.join(_td, "**", "*.jsonl"), recursive=True)
            self.assertTrue(_files, f"没找到落盘文件: {os.listdir(_td)}")
            _last = json.loads(open(_files[0], encoding="utf-8").read().strip().splitlines()[-1])
            for _k, _v in (("local_eligible", 3), ("local_generated", 2),
                           ("local_verified", 1), ("submitted_to_approval", 4),
                           ("eligible_found", 3)):
                self.assertEqual(_last.get(_k), _v, f"{_k} 落盘 {_last.get(_k)} != {_v}")

    # ---------- 2/3. eligible_found 透传 ----------
    def test_02_eligible_found_zero_not_degraded(self):
        _mon = mock.MagicMock()
        with mock.patch.object(_pa, "get_evolution_monitor", return_value=_mon):
            _pa.record_evolution_round(9, 2, {"a": 1}, eligible_found=0)
        _args, _kw = _mon.record_round.call_args
        self.assertEqual(_kw.get("eligible_found"), 0,
                         f"0 被退化掉了: {_mon.record_round.call_args}")

    def test_03_eligible_found_none_degrades(self):
        _mon = mock.MagicMock()
        with mock.patch.object(_pa, "get_evolution_monitor", return_value=_mon):
            _pa.record_evolution_round(9, 2, {"a": 1})
        _args, _kw = _mon.record_round.call_args
        self.assertIsNone(_kw.get("eligible_found"), "旧调用应传 None 由下层退化")

    # ---------- 4. 新集合 ----------
    def test_04_extra_set_isolated(self):
        self.assertEqual(set(_see._M493141_EXTRA_CODE_FIXABLE),
                         {"periodic_task_no_reentry"})
        self.assertNotIn("periodic_task_no_reentry", _see._LOCAL_FIXABLE_TYPES)
        self.assertEqual(len(_see._LOCAL_FIXABLE_TYPES), 13, "13 类被动了")
        self.assertEqual(len(_see._M49398_NON_CODE_FIXABLE), 4, "4 类被动了")

    # ---------- 5. 0xC0000005 容错 ----------
    def test_05_exit_crash_tolerated_only_with_self_report(self):
        _sched = PeriodicTestScheduler(_ROOT)
        _fake_ok = mock.Mock(returncode=3221225477,
                             stdout="结果：通过 43 项，失败 0 项\n", stderr="")
        with mock.patch.object(_pts_mod.subprocess, "run", return_value=_fake_ok):
            _r1 = _sched._run_scripts(["verify_phase17_1_5.py"], timeout=60)
        self.assertTrue(_r1.get("passed"), f"应判通过: {_r1}")

        _fake_bad = mock.Mock(returncode=3221225477,
                              stdout="结果：通过 40 项，失败 3 项\n", stderr="")
        with mock.patch.object(_pts_mod.subprocess, "run", return_value=_fake_bad):
            _r2 = _sched._run_scripts(["verify_phase17_1_5.py"], timeout=60)
        self.assertFalse(_r2.get("passed"), f"不应判通过: {_r2}")

    # ---------- 6. 文案取 8 秒 ----------
    def test_06_controller_timeout_text_uses_inline_wait(self):
        _p = os.path.join(_ROOT, "organs", "motor", "PulseController.py")
        with open(_p, encoding="utf-8") as _f:
            _s = _f.read()
        self.assertIn("Playwright搜索超时({self._get_config('deep_search_inline_wait', 8)}s)",
                      _s)
        self.assertNotIn("Playwright搜索超时({self._get_config('deep_search_total_timeout'",
                         _s)
        # :3359 附近的 total_timeout 仍在
        self.assertIn("deep_search_total_timeout", _s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
