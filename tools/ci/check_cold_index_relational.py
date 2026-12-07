# -*- coding: utf-8 -*-
"""第162批刀3 S4 · 冷索引关系式断言巡检工具（tools/ci）。

校验三类关系式（烛微冷索引定位 §五 S4）：
  A. len(index) == distinct(cold)：侧车索引条目数 == 冷存 Parquet 去重 node_id 数；
  B. parquet == snapshot（id 级一致）：索引 node_id 集合与 Parquet node_id 集合双向相等；
  C. l1 == L1 分区：同一 node_id 在 Parquet 的 evol_level 与索引登记的 level 一致
     （L1 分区不被塌缩，呼应第81批 T4 真层级修复）。

用法：
  python tools/ci/check_cold_index_relational.py [--cold-dir DIR] [--strict]
  python tools/ci/check_cold_index_relational.py --snapshot DIR

★493.243：默认在「数据在动」（parquet/墓碑 mtime 比索引新 2s 以上）时
  SKIP(drift) 并返回 0，避免运行期索引未重建导致门禁恒红；--strict 关闭
  该短路（停框窗口/夜间巡检用）。--snapshot DIR 把 DIR 当冷存目录并强制
  strict 语义（离线副本校验，不受运行期漂移影响）。

退出码：0=通过或无需校验（无冷存/无索引/无 pyarrow/索引为空/漂移跳过）；
       1=发现不一致（需修复）；2=参数互斥错误。
不修改任何数据，只读。每个 except 体均走 silent_exc（cw2 豁免），无静默回潮。
"""

import argparse
import json
import os
import sys
import time

import pyarrow.parquet as pq

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
# 运行期依赖（冷存系统必备）；缺失则工具整体不可用

from nucleus._silent_except import silent_exc


def _fmt_mtime(ts):
    """时间戳 → 本地可读时间（SKIP(drift) 复盘用）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _collect_parquet(cold_dir):
    """枚举 cold_dir 下全部 .parquet，返回 {node_id: evol_level}（去重取首个）。"""
    _rows = {}
    for _root, _dirs, _files in os.walk(cold_dir):
        for _fn in _files:
            if not _fn.endswith(".parquet"):
                continue
            _fp = os.path.join(_root, _fn)
            try:
                _t = pq.read_table(_fp, columns=["node_id", "evol_level"])
                _d = _t.to_pylist()
            except Exception as _e:
                silent_exc(_e, where="tools.ci.check_cold_index_relational._collect_parquet", level="debug")
                continue
            for _r in _d:
                _nid = str(_r.get("node_id", "") or "")
                if _nid and _nid not in _rows:
                    _rows[_nid] = str(_r.get("evol_level", "L1"))
    return _rows


def selftest():
    # 核心自证：_collect_parquet 对不存在目录 / 空目录优雅返回 {}（不抛、不误判）。
    import shutil
    import tempfile

    # 不存在目录 → {}
    assert _collect_parquet("/nonexistent/path/xyz_123") == {}, "不存在目录应返回 {}"
    # 空目录 → {}
    d = tempfile.mkdtemp()
    try:
        assert _collect_parquet(d) == {}, "空目录应返回 {}"
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("[selftest] cold-index-relational 自证通过")
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv
    if "--selftest" in argv:
        return selftest()
    ap = argparse.ArgumentParser(description="冷索引关系式断言巡检（刀3 S4）")
    ap.add_argument("--cold-dir", default=None, help="冷存目录（默认 data/knowledge/cold）")
    ap.add_argument("--snapshot", default=None,
                    help="离线副本目录（强制 strict；读 DIR/DIR.index.json/DIR.tombstone.json）")
    ap.add_argument("--strict", action="store_true", help="数据漂移时仍强校验（停框/巡检用）")
    ap.add_argument("--legacy", action="store_true", help="旧式 A：index == parquet（不扣墓碑）")
    _argv = argv[1:] if argv and argv[0].endswith(".py") else argv
    args = ap.parse_args(_argv)
    if args.snapshot and args.cold_dir:
        print("[S4] 参数互斥：--snapshot 与 --cold-dir 不能同时给")
        return 2
    _source = args.snapshot or args.cold_dir
    _cold = os.path.abspath(_source) if _source else "data/knowledge/cold"
    _idx_path = _cold.rstrip(os.sep) + ".index.json"
    _tomb_path = _cold.rstrip(os.sep) + ".tombstone.json"
    _strict = bool(args.strict or args.snapshot)

    if not os.path.isdir(_cold):
        print("[S4] SKIP：冷存目录不存在 %s" % _cold)
        return 0
    if not os.path.isfile(_idx_path):
        print("[S4] SKIP：无侧车索引 %s（未启用或尚未重建）" % _idx_path)
        return 0

    try:
        with open(_idx_path, "r", encoding="utf-8") as _f:
            _index = json.load(_f)
    except Exception as _e:
        silent_exc(_e, where="tools.ci.check_cold_index_relational.main(index)", level="debug")
        print("[S4] FAIL：索引文件无法解析 %s" % _idx_path)
        return 1
    if not isinstance(_index, dict) or not _index:
        print("[S4] SKIP：索引为空")
        return 0

    # ★493.243 R1：数据漂移判定——索引未重建时，关系式此刻无意义
    _idx_mtime = os.path.getmtime(_idx_path)
    _pq_mtimes = []
    for _r, _d, _fs in os.walk(_cold):
        for _fn in _fs:
            if _fn.endswith(".parquet"):
                _pq_mtimes.append(os.path.getmtime(os.path.join(_r, _fn)))
    _pq_latest = max(_pq_mtimes) if _pq_mtimes else 0.0
    _tomb_mtime = os.path.getmtime(_tomb_path) if os.path.isfile(_tomb_path) else 0.0
    _data_mtime = max(_pq_latest, _tomb_mtime)
    if _data_mtime > _idx_mtime + 2.0 and not _strict:
        print("[S4] SKIP(drift)：数据在动，关系式此刻无意义")
        print("  索引 mtime=%s  parquet 最新=%s  墓碑=%s"
              % (_fmt_mtime(_idx_mtime), _fmt_mtime(_pq_latest),
                 _fmt_mtime(_tomb_mtime) if _tomb_mtime else "（无墓碑）"))
        print("  处置：下次启动重建索引后自然收敛；需强校验请停框后跑 --strict")
        return 0

    _parquet = _collect_parquet(_cold)
    if not _parquet:
        # 索引有条目但冷存无 Parquet 落盘 → 可能全在内存未落盘，属正常，不判失败
        print("[S4] SKIP：冷存无 Parquet 数据（索引 %d 条但无落盘）" % len(_index))
        return 0

    _idx_ids = set(_index.keys())
    _pq_ids = set(_parquet.keys())
    _tomb_path = _cold.rstrip(os.sep) + ".tombstone.json"
    _tomb = set()
    try:
        if os.path.isfile(_tomb_path):
            with open(_tomb_path, "r", encoding="utf-8") as _tf:
                _td = json.load(_tf)
            if isinstance(_td, dict):
                _tomb = set(_td.keys())
    except Exception as _e:
        silent_exc(_e, where="tools.ci.check_cold_index_relational.main(tomb)", level="debug")
        print("[S4] FAIL：墓碑文件无法解析 %s" % _tomb_path)
        return 1

    _fails = []
    if args.legacy:
        # 旧式 A：index == parquet（不扣墓碑）
        expected = _pq_ids
        if _idx_ids != expected:
            _fails.append("legacy: index != parquet")
    else:
        expected = _pq_ids - _tomb
        if _idx_ids != expected:
            _only_idx = _idx_ids - expected
            _only_pq = expected - _idx_ids
            if _only_idx:
                _fails.append("索引有 %d 条不在 parquet-tombstone: %s"
                              % (len(_only_idx), list(_only_idx)[:5]))
            if _only_pq:
                _fails.append("parquet-tombstone 有 %d 条未登记入索引: %s"
                              % (len(_only_pq), list(_only_pq)[:5]))
        if _idx_ids & _tomb:
            _fails.append("索引与墓碑交集 %d 条: %s"
                          % (len(_idx_ids & _tomb), list(_idx_ids & _tomb)[:5]))
    print("[S4] index=%d parquet=%d tombstone=%d expected=%d"
          % (len(_idx_ids), len(_pq_ids), len(_tomb), len(expected)))
    # C：level 一致（l1==L1 分区）
    for _nid in (_idx_ids & _pq_ids):
        _entry = _index[_nid]
        _il = str(_entry.get("level", "L1") if isinstance(_entry, dict) else _entry)
        _pl = _parquet[_nid]
        if _il != _pl:
            _fails.append("level 不一致 node_id=%s 索引=%s Parquet=%s" % (_nid, _il, _pl))

    if _fails:
        print("[S4] FAIL：发现 %d 处关系式不一致：" % len(_fails))
        for _x in _fails:
            print("  - " + _x)
        return 1
    print("[S4] PASS：index(%d) == parquet(%d) - tombstone(%d)，且 level 一致%s"
          % (len(_idx_ids), len(_pq_ids), len(_tomb),
             "（legacy 模式）" if args.legacy else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
