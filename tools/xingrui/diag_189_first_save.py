# -*- coding: utf-8 -*-
"""493.189A 诊断：首存冷召回覆盖（只读；曈曈运行时会拒绝执行）。

用法（停框后）：
    python tools/xingrui/diag_189_first_save.py
输出：
    len(get_all_including_evicted) / len(get_all) / blanked 数 /
    cold_index 长度 / 差集长度（旧口径 vs 新口径）/ 召回命中数
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

import os as _os189
import sys as _sys189
_p189 = _os189.path.dirname(_os189.path.abspath(__file__))
while _p189 and not _os189.path.isfile(_os189.path.join(_p189, "nucleus", "_silent_except.py")):
    _np189 = _os189.path.dirname(_p189)
    if _np189 == _p189:
        break
    _p189 = _np189
if _p189 and _p189 not in _sys189.path:
    _sys189.path.insert(0, _p189)
from nucleus._silent_except import silent_exc

ROOT = r"d:\xinrenlei\tongtong-pulse-v9"
K = os.path.join(ROOT, "data", "knowledge")


def _python_running() -> list:
    try:
        _o = subprocess.run(["tasklist", "/FO", "CSV"], capture_output=True, text=True,
                            encoding="gbk", errors="replace", timeout=30).stdout or ""
    except Exception as _e189:
        silent_exc(_e189, where="diag_189_first_save._python_running", level="debug")
        return []
    _self_pid = str(os.getpid())
    _out = []
    for _l in _o.splitlines():
        if "python.exe" not in _l.lower():
            continue
        _parts = [p.strip('"') for p in _l.replace('","', '\u0001').split('\u0001')]
        if len(_parts) >= 2 and _parts[1] == _self_pid:
            continue
        _out.append(_l)
    return _out


def main() -> int:
    _procs = _python_running()
    if _procs:
        print(f"[189diag] 检测到 {len(_procs)} 个 python.exe，拒绝执行（避免干扰运行中的曈曈）。")
        return 2

    sys.path.insert(0, ROOT)
    import pyarrow.parquet as pq  # noqa: F401
    from nucleus.mnemosyne.PulseNode import PulseNode  # noqa: F401
    from nucleus.mnemosyne.PulseNodePool import PulseNodePool  # noqa: F401

    _nodes = []
    for _lv in ("L1", "L2", "L3"):
        for _f in glob.glob(os.path.join(K, "parquet", f"evol_level={_lv}", "*.parquet")):
            _t = pq.read_table(_f)
            for _row in _t.to_pylist():
                _row["evol_level"] = _lv
                _nodes.append(PulseNode.from_dict(_row))
    print(f"[189diag] 现库节点={len(_nodes)}")

    _index = json.load(open(os.path.join(K, "cold.index.json"), encoding="utf-8"))
    print(f"[189diag] cold.index={len(_index)}")

    # 模拟启动态：按生产比例标 blanked（20% 抽样，仅用于口径对比，不写任何东西）
    _blank_n = 0
    for _n in _nodes[: max(1, len(_nodes) // 5)]:
        _n._m70_blanked = True
        _n.value = ""
        _blank_n += 1
    _mem_ids_old = {n.node_id for n in _nodes}
    _mem_ids_new = {n.node_id for n in _nodes if not getattr(n, "_m70_blanked", False)}
    _diff_old = [i for i in _index if i not in _mem_ids_old]
    _diff_new = [i for i in _index if i not in _mem_ids_new]
    print(f"[189diag] 模拟 blanked={_blank_n} | 差集(旧)={len(_diff_old)} | 差集(新)={len(_diff_new)}"
          f" | 新增覆盖={len(_diff_new) - len(_diff_old)}")

    _p = object.__new__(PulseNodePool)
    _p._cold_storage_enabled = True
    _p._cold_dir = os.path.join(K, "cold")
    _p._cold_evicted = set()
    _p._hot = {}
    _p._warm = {}
    _p._cold = {}
    _got = _p.recall_cold_nodes_batch(_diff_new, consume=False)
    print(f"[189diag] 新口径差集召回={len(_got)}/{len(_diff_new)}")
    _miss = [i for i in _diff_new if i not in {getattr(n, 'node_id', '') for n in _got}]
    print(f"[189diag] miss={len(_miss)} 样例={_miss[:3]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
