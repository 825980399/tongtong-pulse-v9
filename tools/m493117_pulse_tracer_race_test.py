#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.117 刀5：`pulse_tracer` 并发压测（4 写线程 + 1 刷线程）。

跑法（正式）::

    python tools/m493117_pulse_tracer_race_test.py
    python tools/m493117_pulse_tracer_race_test.py --target-emits 500000 --min-sec 60

跑法（快速自检）::

    python tools/m493117_pulse_tracer_race_test.py --target-emits 20000 --min-sec 5 --max-sec 20

压测模型（对齐任务书 §六）：
- **4 个写线程**：每轮 `log_emit` 一次 + 紧邻 7 次 `log_receive`（7 个不同 organ 名），
  每次 receive 都在 `_lock` 内对**同一个** `matched_organs` list 做 `.append()`
  ⇒ 最大化与后台 flush 的「一个在念、一个在改」冲突面；
- **1 个刷线程**：每 `--flush-interval`（默认 0.1s）`flush_to_file(force=True)`
  ⇒ 生产是 60s，这里放大约 600 倍；
- 先到为准：`emit >= --target-emits` **且** 已跑满 `--min-sec`，或 `elapsed >= --max-sec`。

校验：进程不崩（退出码 0）/ 每行 `json.loads` 合法 / 无重复 `seq`。

★数据隔离：`_ISO_BASE_DIR` 指向系统临时目录，**不写** `data/monitor/pulse_pairs_*`
（生产观测文件有 20 万行 trim 上限，30 分钟压测会把今日真实观测冲掉）。
唯一落盘是 `data/reports/m493117_race_test_<YYYYMMDD>.json`（审计报告）。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
except (AttributeError, ValueError, OSError) as _e_out:  # noqa: BLE001
    silent_exc(_e_out, where="m493117_race_test:stdout", level="debug")

#: 每个 emit 配几次 receive（receive 用不同 organ 名 ⇒ matched_organs 长度 = 该值）
_RECV_PER_EMIT = 7


def _parse_args(argv=None):
    _ap = argparse.ArgumentParser(description="pulse_tracer 并发压测")
    _ap.add_argument("--workers", type=int, default=4)
    _ap.add_argument("--target-emits", type=int, default=500000)
    _ap.add_argument("--min-sec", type=float, default=60.0)
    _ap.add_argument("--max-sec", type=float, default=1800.0)
    _ap.add_argument("--flush-interval", type=float, default=0.1)
    _ap.add_argument("--out-dir", default="", help="临时数据目录（默认系统 temp）")
    _ap.add_argument("--report-dir", default=os.path.join("data", "reports"))
    return _ap.parse_args(argv)


def main(argv=None) -> int:
    _args = _parse_args(argv)

    import utils.pulse_tracer as PT  # noqa: E402  延迟导入（避免脚本顶部就拉重依赖）

    _data_dir = _args.out_dir or tempfile.mkdtemp(prefix="m493117_race_")
    PT._ISO_BASE_DIR = _data_dir
    PT._output_path = None
    PT._orphan_path = None
    PT._LAST_PAIR_SEQ = 0
    PT._LAST_PAIR_FLUSH_TS = 0.0

    _lock = threading.Lock()
    _stop = threading.Event()
    _c = {"emit": 0, "receive": 0, "flush": 0, "write_errors": 0,
          "flush_errors": 0, "max_matched": 0}

    def _writer(wid: int) -> None:
        _i = 0
        while not _stop.is_set():
            _pid = "race-%d-%d" % (wid, _i)
            try:
                PT.log_emit("w%d" % wid, "m493117.race", "L0", pulse_id=_pid)
                for _k in range(_RECV_PER_EMIT):
                    PT.log_receive("r%d_%d" % (wid, _k), "m493117.race",
                                   "w%d" % wid, pulse_id=_pid)
            except Exception as _e_w:  # noqa: BLE001
                with _lock:
                    _c["write_errors"] += 1
                silent_exc(_e_w, where="m493117_race_test::writer", level="warning")
            with _lock:
                _c["emit"] += 1
                _c["receive"] += _RECV_PER_EMIT
            _i += 1

    def _flusher() -> None:
        while not _stop.is_set():
            try:
                PT.flush_to_file(force=True)
                with _lock:
                    _c["flush"] += 1
                # 顺带观测环内 matched_organs 的最大长度（拿同一把锁，不影响被测逻辑）
                try:
                    with PT._lock:
                        _mx = max((len(_e.get("matched_organs") or [])
                                   for _e in PT._events), default=0)
                    with _lock:
                        if _mx > _c["max_matched"]:
                            _c["max_matched"] = _mx
                except Exception as _e_mx:  # noqa: BLE001
                    silent_exc(_e_mx, where="m493117_race_test::max_matched",
                               level="debug")
            except Exception as _e_f:  # noqa: BLE001
                with _lock:
                    _c["flush_errors"] += 1
                silent_exc(_e_f, where="m493117_race_test::flusher", level="warning")
            time.sleep(float(_args.flush_interval))

    _writers = [threading.Thread(target=_writer, args=(_w,),
                                 name="race-w%d" % _w, daemon=True)
                for _w in range(max(1, int(_args.workers)))]
    _fl = threading.Thread(target=_flusher, name="race-flush", daemon=True)

    _t0 = time.time()
    for _t in _writers:
        _t.start()
    _fl.start()

    while not _stop.is_set():
        time.sleep(0.2)
        _el = time.time() - _t0
        with _lock:
            _emit_n = _c["emit"]
        if _emit_n >= int(_args.target_emits) and _el >= float(_args.min_sec):
            _stop.set()
        elif _el >= float(_args.max_sec):
            _stop.set()

    _stop.set()
    for _t in _writers:
        _t.join(timeout=30)
    _fl.join(timeout=30)
    _elapsed = time.time() - _t0

    # 收尾：再刷一次，确保尾部事件落盘
    try:
        PT._LAST_PAIR_FLUSH_TS = 0.0
        PT.flush_to_file(force=True)
        PT._dump_pairs()
    except Exception as _e_final:  # noqa: BLE001
        silent_exc(_e_final, where="m493117_race_test::final_flush", level="warning")

    # 校验落盘文件
    _path = PT._get_pair_path()
    _total = 0
    _bad = 0
    _dup = 0
    _seqs: set = set()
    _bad_samples: list = []
    try:
        if os.path.isfile(_path):
            with io.open(_path, encoding="utf-8", errors="replace") as _f:
                for _line in _f:
                    _s = _line.rstrip("\n")
                    if not _s.strip():
                        continue
                    _total += 1
                    try:
                        _o = json.loads(_s)
                    except ValueError as _e_js:  # noqa: BLE001
                        _bad += 1
                        if len(_bad_samples) < 3:
                            _bad_samples.append(_s[:160])
                        silent_exc(_e_js, where="m493117_race_test::json_line",
                                   level="debug")
                        continue
                    _sq = _o.get("seq")
                    if _sq in _seqs:
                        _dup += 1
                    else:
                        _seqs.add(_sq)
    except OSError as _e_rd:  # noqa: BLE001
        silent_exc(_e_rd, where="m493117_race_test::read_pairs", level="warning")

    _verdict = "PASS"
    if (_c["write_errors"] or _c["flush_errors"] or _bad or _dup
            or _total <= 0 or not _seqs):
        _verdict = "FAIL"

    _out = {
        "runs": 1,
        "crashes": 0,                       # 本进程正常退出 = 0（崩了就到不了这里）
        "bad_json_lines": int(_bad),
        "dup_lines": int(_dup),
        "elapsed_sec": round(_elapsed, 2),
        "verdict": _verdict,
        "emits": int(_c["emit"]),
        "receives": int(_c["receive"]),
        "flushes": int(_c["flush"]),
        "write_errors": int(_c["write_errors"]),
        "flush_errors": int(_c["flush_errors"]),
        "max_matched": int(_c["max_matched"]),
        "recv_per_emit": _RECV_PER_EMIT,
        "workers": int(_args.workers),
        "flush_interval_sec": float(_args.flush_interval),
        "target_emits": int(_args.target_emits),
        "max_sec": float(_args.max_sec),
        "pair_lines": int(_total),
        "unique_seqs": int(len(_seqs)),
        "pair_path": _path,
        "data_dir": _data_dir,
        "bad_samples": _bad_samples,
        "note": ("压测产物落系统临时目录（不写 data/monitor/，避免 20 万行 trim 冲掉"
                 "当日真实观测）；校验逻辑与生产路径同源（同一 `_get_pair_path` 替换点）"),
    }

    _rdir = _ROOT / _args.report_dir
    _rdir.mkdir(parents=True, exist_ok=True)
    _rpath = _rdir / ("m493117_race_test_%s.json" % time.strftime("%Y%m%d"))
    with io.open(_rpath, "w", encoding="utf-8") as _rf:
        json.dump(_out, _rf, ensure_ascii=False, indent=1)

    print(json.dumps(_out, ensure_ascii=False, indent=1))
    print("report=", str(_rpath))
    return 0 if _verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
