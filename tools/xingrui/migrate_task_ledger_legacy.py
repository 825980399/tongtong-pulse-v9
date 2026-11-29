"""★493.150 刀4：task_ledger legacy（`patches` 键）归档迁移脚本。

## 背景（烛微 149 Q-B1）

`data/evolution/task_ledger.json` 历史上是 legacy 结构（顶层 `patches`），
新版结构是 `{"version", "updated_at", "tasks": {}}`。
`three-write` API 当前 **0 生产调用**，运行中无人写该文件 ⇒ 迁移窗口安全。

**铁律：先归档勿直删** —— 保留 1 条 activated 历史，原始数据一个字都不丢。

## 逻辑（幂等）

1. 读 `data/evolution/task_ledger.json`
2. 含 `tasks` 键 ⇒ 已是新结构 ⇒ 打印「无需迁移」+ exit 0
3. 含 `patches` 键（legacy）⇒ 复制到 `task_ledger.json.bak_legacy_patches_<yyyymmdd>`
   （目标已存在则不覆盖 —— 重复跑不会重复归档）
4. 原子写空账：`{"version": "158A-OA1-1", "updated_at": <now>, "tasks": {}}`
   （先写 `.tmp` 再 `os.replace`）
5. 打印归档前后摘要（path / size / keys / 归档目标）

## 用法

    python tools/xingrui/migrate_task_ledger_legacy.py --dry-run   # 只看会做什么
    python tools/xingrui/migrate_task_ledger_legacy.py             # 真迁移

**本脚本不会被自动执行** —— 归档时机由星轨手工决定。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LEDGER = os.path.join(_ROOT, "data", "evolution", "task_ledger.json")
NEW_VERSION = "158A-OA1-1"


def _brief(path: str, obj) -> str:
    try:
        _sz = os.path.getsize(path)
    except OSError as _e:
        print(f"[493.150] 获取账本大小失败（按 -1 处理）: {type(_e).__name__}: {_e}",
              file=sys.stderr)
        _sz = -1
    _keys = sorted(obj.keys()) if isinstance(obj, dict) else type(obj).__name__
    return f"path={path} size={_sz}B keys={_keys}"


def migrate(path: str | None = None, dry_run: bool = False) -> int:
    _p = path or _LEDGER
    if not os.path.isfile(_p):
        print(f"[493.150] 账本不存在，无需迁移: {_p}")
        return 0
    with open(_p, encoding="utf-8") as _f:
        try:
            _d = json.load(_f)
        except Exception as _e:
            print(f"[493.150] 账本不可解析，拒绝迁移: {type(_e).__name__}: {_e}")
            return 3
    print("[493.150] 迁移前: " + _brief(_p, _d))
    if isinstance(_d, dict) and "tasks" in _d:
        print("[493.150] 已是新结构（含 tasks），无需迁移")
        return 0
    if not (isinstance(_d, dict) and "patches" in _d):
        print("[493.150] 既无 tasks 也无 patches —— 不认识的形态，拒绝迁移")
        return 4

    _bak = _p + ".bak_legacy_patches_" + time.strftime("%Y%m%d")
    if os.path.exists(_bak):
        print(f"[493.150] 归档目标已存在（幂等跳过复制）: {_bak}")
    else:
        if dry_run:
            print(f"[dry-run] 将归档到: {_bak}")
        else:
            shutil.copy2(_p, _bak)
            print(f"[493.150] 已归档: {_bak}（{os.path.getsize(_bak)}B）")

    _new = {"version": NEW_VERSION,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tasks": {}}
    if dry_run:
        print(f"[dry-run] 将写入空账: {json.dumps(_new, ensure_ascii=False)}")
        return 0
    _tmp = _p + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(_new, _f, ensure_ascii=False, indent=1)
    os.replace(_tmp, _p)          # 原子替换
    with open(_p, encoding="utf-8") as _f:
        _chk = json.load(_f)
    print("[493.150] 迁移后: " + _brief(_p, _chk))
    print(f"[493.150] tasks={_chk.get('tasks')} version={_chk.get('version')}")
    return 0


def main(argv: list[str]) -> int:
    return migrate(dry_run="--dry-run" in argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
