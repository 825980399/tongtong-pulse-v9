#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""曈曈自主补丁自动收口（防止工作区长期堆积未提交改动）。

背景：曈曈自主进化补丁链（nucleus/evolution）在 apply 补丁后直接改写工作区文件，
但 git 提交由人工/助手按批进行 ⇒ 长期运行会堆积未提交改动，且易与人工/助手改动
混淆，造成"上一窗口遗留未提交改动"这类情况（2026-11-15 实测：PulseHeart.py 等 4
个文件 503 行改动散落在 11-09~11-15 多个运行日，未走 git 提交）。

本工具扫描工作区「未提交、且确由曈曈自主补丁产生」的代码改动，按文件走 git
提交（自动触发 pre-commit 门禁）。判定曈曈产出：文件 basename 命中
``data/patches/patch_history.json`` 中 ``applied=True`` 的补丁所涉及的 ``.py`` 文件。

安全边界（务必守住）：
  * 绝不提交 untracked 文件（可能是新文件/文档/IDE 产物，交人工）；
  * 绝不提交 patch_history 无匹配的改动（视为人工/助手未提交，跳过并告警）；
  * 主动跳过 CI 基线文件（tools/ci/baselines/*）：门禁禁止与业务代码同批暂存，
    此类交人工单独提交；
  * 单文件提交若被门禁拦截：``git reset HEAD <file>`` 回滚暂存、保留工作区，
    记录失败交人工，绝不强推或 bypass；

基线（data/evolution/own_patch_commit_baseline.json，gitignored）记录最近一次
收口的运行时间、HEAD commit、已提交文件、跳过的人工/CI 文件、失败项，便于对账。

用法：``python tools/evolution/auto_commit_own_patches.py [--dry-run]``
也可被 tools/daily_rebuild.py 的每日钩子在重建前 best-effort 调用。
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

PATCH_HISTORY_REL = os.path.join("data", "patches", "patch_history.json")
BASELINE_REL = os.path.join("data", "evolution", "own_patch_commit_baseline.json")
CI_BASELINE_DIR = os.path.join("tools", "ci", "baselines").replace(os.sep, "/")
_PY_RE = re.compile(r"[\w./\\-]+\.py")


def _run_git(args, cwd=_ROOT):
    return subprocess.run(
        ["git"] + args, cwd=cwd, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_applied_basenames():
    """返回 ``{basename: [patch_id, ...]}``：仅 ``applied=True`` 补丁涉及的 .py。"""
    p = os.path.join(_ROOT, PATCH_HISTORY_REL)
    if not os.path.exists(p):
        return {}
    try:
        data = json.load(open(p, encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        silent_exc(e, where="auto_commit_own_patches.load_history", level="warning")
        return {}
    if not isinstance(data, list):
        return {}
    m = {}
    for it in data:
        if not isinstance(it, dict):
            continue
        applied = str(it.get("applied", it.get("applied_flag"))).lower() in ("true", "1")
        if not applied:
            continue
        pid = str(it.get("id") or it.get("patch_id") or "?")
        files = it.get("files") or it.get("target_files") or it.get("modified_files")
        basenames = set()
        if isinstance(files, list):
            for f in files:
                if isinstance(f, str) and f.endswith(".py"):
                    basenames.add(os.path.basename(f))
        else:
            # 回退：从整条补丁 JSON 文本提取 .py 路径 token
            for tok in _PY_RE.findall(json.dumps(it, ensure_ascii=False)):
                basenames.add(os.path.basename(tok))
        for b in basenames:
            m.setdefault(b, []).append(pid)
    return m


def get_modified_tracked_files():
    """相对 HEAD 的 tracked 修改（含 staged+unstaged），不含 untracked。"""
    r = _run_git(["diff", "--name-only", "HEAD"])
    if r.returncode != 0:
        return []
    return [l.strip().replace("\\", "/") for l in r.stdout.splitlines() if l.strip()]


def is_ci_baseline(path: str) -> bool:
    norm = path.replace("\\", "/")
    return norm.startswith(CI_BASELINE_DIR + "/") or norm == CI_BASELINE_DIR


def commit_file(path: str, patch_ids, dry_run: bool = False):
    """提交单个文件；失败则 unstage 保留工作区。返回 (ok, note)。"""
    if dry_run:
        return True, "dry-run"
    if is_ci_baseline(path):
        return False, "SKIP_CI_BASELINE"
    _run_git(["add", path])
    ids = sorted(set(patch_ids))
    ids_str = ",".join(ids[:3]) + ("...(%d)" % len(ids) if len(ids) > 3 else "")
    msg = "auto: 曈曈自主补丁收口 %s（来源补丁: %s）" % (path, ids_str)
    r = _run_git(["commit", "-m", msg])
    if r.returncode != 0:
        # 回滚暂存、保留工作区，交人工处理门禁拦截原因
        _run_git(["reset", "HEAD", path])
        return False, (r.stderr or r.stdout).strip()[:300]
    return True, (r.stdout or "").strip()[:200]


def load_baseline():
    p = os.path.join(_ROOT, BASELINE_REL)
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            silent_exc(e, where="auto_commit_own_patches.load_baseline", level="debug")
    return {}


def save_baseline(b):
    p = os.path.join(_ROOT, BASELINE_REL)
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    json.dump(b, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def auto_commit_own_patches(dry_run: bool = False) -> dict:
    applied_map = load_applied_basenames()
    modified = get_modified_tracked_files()
    ci_skip = [f for f in modified if is_ci_baseline(f)]
    own, manual = [], []
    for f in modified:
        if f in ci_skip:
            continue
        if os.path.basename(f) in applied_map:
            own.append(f)
        else:
            manual.append(f)
    result = {
        "dry_run": dry_run,
        "own_committed": [],
        "manual_skipped": manual,       # 交人工：非曈曈产出
        "ci_baseline_skipped": ci_skip,  # 交人工：需单独提交
        "failures": [],                 # 门禁拦截等
    }
    for f in own:
        ok, note = commit_file(f, applied_map[os.path.basename(f)], dry_run=dry_run)
        if ok:
            result["own_committed"].append({"file": f, "note": note})
        else:
            result["failures"].append({"file": f, "note": note})
    # 写入基线（便于对账；dry-run 不落盘）
    base = load_baseline()
    base["last_run"] = _now()
    base["last_commit"] = _run_git(["rev-parse", "HEAD"]).stdout.strip()
    base["last_own_committed"] = [x["file"] for x in result["own_committed"]]
    base["last_manual_skipped"] = result["manual_skipped"]
    base["last_ci_skipped"] = result["ci_baseline_skipped"]
    base["last_failures"] = result["failures"]
    if not dry_run:
        save_baseline(base)
    return result


def main() -> int:
    dry = "--dry-run" in sys.argv
    r = auto_commit_own_patches(dry_run=dry)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
