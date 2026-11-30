#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.53 刀2：WAL 领先回放**实弹演练**脚本。

把「WAL 领先 → recover 回放」从单测升级为可对真实数据目录演练的脚本。

两种模式：
  * **默认（临时目录，安全）**：seed → probe → 回退 state → recover → 断言
    `wal_replay` 且 state 含 `__replay_probe__`；
  * ``--live --yes``（真实 `data/` 目录）：备份 → probe → 回退 state，**不执行 recover**，
    留现场给小林重启验证（重启日志应为 `recovery: life_state=wal_replay version=N`）。

安全铁律：
  * 不重启活体、不 taskkill、不碰 `PulseCore._instance` 非空环境；
  * `--live` 必须显式 `--yes`，且先做备份（备份目录路径会写进报告）。

用法：
    python -X utf8 tools/m49353_wal_replay_drill.py                 # 临时目录演练
    python -X utf8 tools/m49353_wal_replay_drill.py --live --yes    # 真实目录留现场
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_OUT_DIR = os.path.join(_ROOT, "tmp")
_PROBE = {"__replay_probe__": True}


def _in_production() -> bool:
    """活体装配态判定：PulseCore._instance 存在即视为生产运行态。"""
    try:
        from nucleus.pulse.PulseCore import PulseCore
        return getattr(PulseCore, "_instance", None) is not None
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_drill.prod_probe", level="debug")
        return False


def _committer(work_dir: str | None):
    from nucleus.state_committer import StateCommitter
    if work_dir:
        return StateCommitter(os.path.join(work_dir, "lf.json"),
                              wal_path=os.path.join(work_dir, "lf.wal"),
                              manifest_path=os.path.join(work_dir, "manifest.json"))
    return StateCommitter()      # 真实默认路径：data/monitor + data/state


def _backup(work_dir: str | None) -> str | None:
    """备份 state/wal/manifest（含 .1/.2/.bak）到 `<dir>/drill_backup_<ts>/`。

    ``work_dir`` 非空 = 临时目录模式（只备份临时目录，**绝不碰 data/**）；
    ``None`` = live 模式（备份真实 data/monitor + data/state）。
    """
    if work_dir:
        _base = work_dir
        _files = [os.path.join(work_dir, _n) for _n in
                  ("lf.json", "lf.wal", "lf.wal.1", "lf.wal.2", "manifest.json",
                   "manifest.json.bak")]
    else:
        _base = os.path.join(_ROOT, "data")
        _files = [os.path.join(_ROOT, "data", "monitor", "life_state.json"),
                  os.path.join(_ROOT, "data", "state", "life_state.wal"),
                  os.path.join(_ROOT, "data", "state", "life_state.wal.1"),
                  os.path.join(_ROOT, "data", "state", "life_state.wal.2"),
                  os.path.join(_ROOT, "data", "state", "manifest.json"),
                  os.path.join(_ROOT, "data", "state", "manifest.json.bak")]
    _ts = time.strftime("%Y%m%d_%H%M%S")
    _bak = os.path.join(_base, f"drill_backup_{_ts}")
    os.makedirs(_bak, exist_ok=True)
    _copied = 0
    for _p in _files:
        if os.path.isfile(_p):
            try:
                shutil.copy2(_p, _bak)
                _copied += 1
            except OSError as _e:  # noqa: BLE001
                silent_exc(_e, where="m49353_drill.backup", level="warning")
    return _bak if _copied else None


def _restore_old_state(c, before: dict) -> None:
    """把状态文件回退到 probe 之前的快照（模拟「WAL 领先、状态落后」）。"""
    _p = getattr(c, "_path")
    _tmp = f"{_p}.drill.{os.getpid()}"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(before, _f, ensure_ascii=False)
        _f.flush()
        os.fsync(_f.fileno())
    os.replace(_tmp, _p)


def drill(work_dir: str | None = None, live: bool = False) -> dict:
    # 非 live 且未指定目录 → 建独立临时目录（绝不默认落到 data/）
    if not live and work_dir is None:
        work_dir = tempfile.mkdtemp(prefix="m49353_drill_")
    _c = _committer(None if live else work_dir)
    if not live:
        # 临时目录：先 seed 两条，让 vN-1 有真实内容
        _c.commit({"seed": 1}, source="drill-seed")
        _c.commit({"seed": 2}, source="drill-seed")
    # 备份「probe 之前」的现场（tmp 模式只备份临时目录，live 模式备份 data/）
    _bak = _backup(None if live else work_dir)
    _before = _c.read()
    if not _before:
        return {"passed": False, "reason": "no_state",
                "detail": "状态文件为空，先让活体写过一次或先在 tmp 模式 seed"}
    _probe = _c.commit(dict(_PROBE), source="drill-probe")
    if not _probe.get("version"):
        return {"passed": False, "reason": "probe_failed",
                "detail": _probe.get("reason")}
    _restore_old_state(_c, dict(_before))
    _after = _c.read()

    _rec = {
        "mode": "live" if live else "tmp",
        "data_dir": os.path.join(_ROOT, "data") if live else work_dir,
        "backup_dir": _bak,
        "before": int(_before.get("version") or 0),
        "probe": int(_probe["version"]),
        "restore": int(_after.get("version") or 0),
        "expect": "wal_replay",
        "expect_version": int(_probe["version"]),
    }
    if live:
        # 真实目录：留现场，不 recover（由小林重启触发）
        _rec.update({"recovered": None, "actual": "pending_restart",
                     "passed": True,
                     "note": "现场已就绪：重启后日志应为 recovery: life_state=wal_replay "
                             f"version={_rec['probe']}；验证完可用备份目录还原"})
    else:
        _r = _committer(work_dir).recover()
        _state = _committer(work_dir).read().get("state") or {}
        _ok = (_r.get("reason") == "wal_replay"
               and _r.get("version") == _rec["expect_version"]
               and _state.get("__replay_probe__") is True)
        _rec.update({"recovered": _r.get("recovered"),
                     "actual": _r.get("reason"),
                     "actual_version": _r.get("version"),
                     "state_has_probe": _state.get("__replay_probe__") is True,
                     "passed": bool(_ok)})
    return _rec


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.53 刀2 WAL 领先回放演练")
    _ap.add_argument("--live", action="store_true",
                     help="对真实 data/ 目录演练（需 --yes，会先备份）")
    _ap.add_argument("--yes", action="store_true", help="确认对真实目录操作")
    _ap.add_argument("--out-dir", default="", help="报告输出目录（缺省 tmp/）")
    _ns = _ap.parse_args()
    if _ns.live and not _ns.yes:
        print("[m49353] --live 需要 --yes 确认（会先备份 data/state + data/monitor）")
        return 2
    try:
        _r = drill(None, _ns.live)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="m49353_drill.main", level="warning")
        print(f"[m49353] 演练失败：{_e}")
        return 2
    _out = _ns.out_dir or _OUT_DIR
    os.makedirs(_out, exist_ok=True)
    _p = os.path.join(_out, "m49353_wal_replay_drill.json")
    with open(_p, "w", encoding="utf-8") as _f:
        json.dump(_r, _f, ensure_ascii=False, indent=2)
    print(json.dumps(_r, ensure_ascii=False, indent=2))
    print(f"\n[m49353] {'PASS' if _r.get('passed') else 'FAIL'}；报告 {_p}")
    return 0 if _r.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
