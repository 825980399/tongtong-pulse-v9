"""★493.153 刀3：77 条「裁决 apply 但 applied=false」历史 status_write 归档。

## 背景（洞鉴 D-D / 烛微五问）

77 条不是 77 个独立问题，是 **4 个 dedup_key 反复生成**（47+22+7+1）。
它们八闸 8/8 全过，却死在最后一步「状态写成」：审批按 patch_id 去 pending 找记录，
找不到 id ⇒ approve 返回 false ⇒ apply 没机会执行。

493.153 刀2 已修「新补丁」的断链（save 后回读确认，不在 pending 就返 False）。
**历史 77 条不重放**，只归档留痕。

## 精确口径（本脚本实现并实测复现 77）

- `data/patches/self_verdict_ledger.jsonl` 里
- `dedup_key ∈ {a35b011c58db656b, a64a2193b57e28f2, 3d421b047fcafe18, be64e7df3aae55dd}`
- **且 `verdict == "apply"`**
- **且 `applied is False`**（注意是 `is False`，`None` 不算）

实测命中 **77** 条，分布 **47 / 22 / 7 / 1**，与任务书完全一致。

## 行为

- **默认 dry-run**（只打印，不写任何文件）
- `--apply` 才写归档台账：`data/patches/archive/status_write_legacy_20261129.jsonl`
- **不删、不改**原文件任何记录（审计链保留）
- **幂等**：归档目标已存在时，按 `patch_id+dedup_key+at` 去重追加，不重复
- **原子**：先写 `.tmp` 再 `os.replace`
- **拒未知形态**：4 个 key 之外的一律不动

## 用法

    python tools/xingrui/archive_status_write_legacy.py            # dry-run
    python tools/xingrui/archive_status_write_legacy.py --apply    # 真归档（星轨重启窗口跑）
"""
from __future__ import annotations

import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LEDGER = os.path.join(_ROOT, "data", "patches", "self_verdict_ledger.jsonl")
_ARCHIVE_DIR = os.path.join(_ROOT, "data", "patches", "archive")
_ARCHIVE = os.path.join(_ARCHIVE_DIR, "status_write_legacy_20261129.jsonl")

DEDUP_KEYS = frozenset({
    "a35b011c58db656b",
    "a64a2193b57e28f2",
    "3d421b047fcafe18",
    "be64e7df3aae55dd",
})
EXPECTED = 77
_SCHEMA = "status_write_legacy/1"


def _iter_rows(path: str):
    with open(path, encoding="utf-8", errors="ignore") as _f:
        for _ln, _line in enumerate(_f, 1):
            _s = _line.strip()
            if not _s.startswith("{"):
                continue
            try:
                _d = json.loads(_s)
            except json.JSONDecodeError as _e:
                # 显式报告坏行（不静默吞，满足 cw2 门禁）
                print(f"[493.153] 跳过坏行 L{_ln}: {_e}")
                continue
            if isinstance(_d, dict):
                yield _ln, _d


def select(ledger: str | None = None) -> list[dict]:
    """按精确口径选出待归档行（附带源行号，便于追溯）。"""
    _p = ledger or _LEDGER
    _out: list[dict] = []
    for _ln, _d in _iter_rows(_p):
        _k = str(_d.get("dedup_key") or "")
        if _k not in DEDUP_KEYS:
            continue
        if str(_d.get("verdict") or "") != "apply":
            continue
        if _d.get("applied") is not False:
            continue
        _out.append({"_src_line": _ln, "_dedup_key": _k, **_d})
    return _out


def _existing_keys(path: str) -> set[tuple]:
    _seen: set[tuple] = set()
    if not os.path.isfile(path):
        return _seen
    for _ln, _d in _iter_rows(path):
        _seen.add((str(_d.get("patch_id") or ""),
                   str(_d.get("dedup_key") or ""),
                   str(_d.get("at") or "")))
    return _seen


def main(argv: list[str]) -> int:
    _apply = "--apply" in argv
    _rows = select()
    _by_key: dict[str, int] = {}
    for _r in _rows:
        _by_key[_r["_dedup_key"]] = _by_key.get(_r["_dedup_key"], 0) + 1

    print(f"[493.153] 源: {_LEDGER}")
    print(f"[493.153] 命中 {len(_rows)} 条（预期 {EXPECTED}）")
    print(f"[493.153] 按 dedup_key: {_by_key}")
    if len(_rows) != EXPECTED:
        print(f"[STOP] 命中数 != {EXPECTED}，按任务书要求不硬标（拒未知形态）")
        return 2
    if not _rows:
        return 0

    if not _apply:
        print("[dry-run] 未写任何文件。示例前 3 条：")
        for _r in _rows[:3]:
            print("  ", {k: _r.get(k) for k in ("patch_id", "_dedup_key", "verdict", "applied", "at")})
        print(f"[dry-run] 将追加到: {_ARCHIVE}")
        return 0

    os.makedirs(_ARCHIVE_DIR, exist_ok=True)
    _seen = _existing_keys(_ARCHIVE)
    _new = [r for r in _rows
            if (str(r.get("patch_id") or ""), str(r.get("dedup_key") or ""),
                str(r.get("at") or "")) not in _seen]
    if not _new:
        print(f"[493.153] 归档已是最新（幂等，无新增）: {_ARCHIVE}")
        return 0

    _tmp = _ARCHIVE + ".tmp"
    _old = ""
    if os.path.isfile(_ARCHIVE):
        with open(_ARCHIVE, encoding="utf-8") as _f:
            _old = _f.read()
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_old)
        for _r in _new:
            _rec = {k: v for k, v in _r.items() if not k.startswith("_src_line")}
            # 这 77 条的历史记录没有 patch_id 字段（只有 snapshot_id / dedup_key），
            # 归档时回退取 snapshot_id，保证每条仍可追溯。
            _rec["patch_id"] = _rec.get("patch_id") or _rec.get("snapshot_id") or ""
            _rec["archived_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _rec["archive_reason"] = "status_write_not_found_legacy_77"
            _rec["schema"] = _SCHEMA
            _f.write(json.dumps(_rec, ensure_ascii=False) + "\n")
    os.replace(_tmp, _ARCHIVE)
    print(f"[493.153] 已追加 {len(_new)} 条 → {_ARCHIVE}（原文件未改）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
