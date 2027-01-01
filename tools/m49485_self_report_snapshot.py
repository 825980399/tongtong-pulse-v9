# -*- coding: utf-8 -*-
"""★493.485 A203-P0 自述总线一：只读事实快照诊断 CLI（不依赖开关、不写盘、只打印 stdout）。

用法：
    python -m tools.m49485_self_report_snapshot [--root DIR] [--json] [--now EPOCH] [--ttl SEC]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_M49485_TOOL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _M49485_TOOL_ROOT not in sys.path:
    sys.path.insert(0, _M49485_TOOL_ROOT)

from organs.brain.PulseSelfReport import build_self_report_snapshot  # noqa: E402

_READ_ONLY_FOOTER = "只读快照，未写入任何文件；不代表已确认缺陷/已修复"


def _fmt_value(value) -> str:
    if isinstance(value, (dict, list)):
        _s = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    else:
        _s = str(value)
    if len(_s) > 200:
        _s = _s[:197] + "..."
    return _s


def format_human(snapshot: dict) -> str:
    _snap = snapshot if isinstance(snapshot, dict) else {}
    _facts = _snap.get("facts") if isinstance(_snap.get("facts"), dict) else {}
    _lines: list = []
    for _key, _fact in _facts.items():
        if not isinstance(_fact, dict):
            continue
        _cav = "; ".join(str(x) for x in (_fact.get("caveats") or []))
        _lines.append("%s | %s/%s | %s | %s/%s | %s" % (
            _key, _fact.get("status", ""), _fact.get("confidence", ""),
            _fmt_value(_fact.get("value")), _fact.get("source", ""),
            _fact.get("as_of", ""), _cav))
    _unk = sum(1 for _f in _facts.values()
               if isinstance(_f, dict) and _f.get("status") == "unknown")
    _sources = _snap.get("sources") if isinstance(_snap.get("sources"), list) else []
    _warnings = _snap.get("warnings") if isinstance(_snap.get("warnings"), list) else []
    _lines.append("汇总: schema=%s total=%d unknown=%d sources=%d warnings=%d"
                  % (_snap.get("schema_version", ""), len(_facts), _unk,
                     len(_sources), len(_warnings)))
    _lines.append(_READ_ONLY_FOOTER)
    return "\n".join(_lines)


def main(argv=None) -> int:
    _ap = argparse.ArgumentParser(
        description="493.485 自述总线只读事实快照 CLI（不写盘、不联网、不调用 LLM）")
    _ap.add_argument("--root", default=None, help="项目根目录（默认仓库根）")
    _ap.add_argument("--json", action="store_true", help="仅输出合法 JSON 到 stdout")
    _ap.add_argument("--now", type=float, default=None, help="注入时间戳（epoch 秒）")
    _ap.add_argument("--ttl", type=float, default=30.0, help="健康快照新鲜度阈值（秒）")
    _args = _ap.parse_args(argv)
    _root = os.path.abspath(_args.root) if _args.root else _M49485_TOOL_ROOT
    if not os.path.isdir(_root):
        sys.stderr.write("self_report_snapshot: root 不存在或不是目录: %s\n" % _root)
        return 2
    _snap = build_self_report_snapshot(root=_root, ttl_s=_args.ttl, now=_args.now)
    if _args.json:
        print(json.dumps(_snap, ensure_ascii=False))
    else:
        print(format_human(_snap))
    return 0


if __name__ == "__main__":
    sys.exit(main())
