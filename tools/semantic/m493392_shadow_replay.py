#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""493.392 MVP-2 离线影子回放 CLI（B1；始终不联网，adapter=None）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus.semantic.M493392ShadowReplay import (  # noqa: E402
    assert_safe_input_path,
    assert_safe_output_dir,
    run_offline_replay,
)


def _positive_int(v: str) -> int:
    try:
        _n = int(v)
    except (TypeError, ValueError) as _e:
        raise argparse.ArgumentTypeError("必须是正整数") from _e
    if _n <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return _n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="493.392 MVP-2 离线影子回放（B1，只读输入副本，不联网）")
    p.add_argument("--input", required=True, help="输入 JSONL 副本路径（禁止仓库 data/logs）")
    p.add_argument("--out-dir", default=str(Path("tmp") / "v392" / "shadow_replay"),
                   help="输出目录（禁止仓库 data/logs）")
    p.add_argument("--limit", type=_positive_int, default=None, help="最大输出条数（正整数）")
    p.add_argument("--source", default="dialogue",
                   choices=("memory", "dialogue", "console", "web"), help="记录来源")
    # 不提供 --enable/--api-key/--model 等任何网络参数
    return p


def main(argv: list[str] | None = None) -> int:
    _parser = build_parser()
    _args = _parser.parse_args(argv)
    try:
        _inp = assert_safe_input_path(_args.input)
        _out = assert_safe_output_dir(_args.out_dir)
        if not Path(_inp).is_file():
            print(f"error: 输入文件不存在: {_inp}", file=sys.stderr)
            return 2
    except ValueError as _ve:
        print(f"error: 路径护栏拒绝: {_ve}", file=sys.stderr)
        return 2
    try:
        _manifest = run_offline_replay(
            _inp, _out, adapter=None, source=_args.source, max_records=_args.limit)
    except ValueError as _ve:
        print(f"error: {_ve}", file=sys.stderr)
        return 2
    except OSError as _oe:
        print(f"error: 输出失败: {_oe}", file=sys.stderr)
        return 2
    print(json.dumps(_manifest, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
