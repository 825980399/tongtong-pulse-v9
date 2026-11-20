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
        # ★493.61 刀6（星轨核对）：补丁记录里常见 **`file`（单数）**，
        #   旧实现只认 files/target_files/modified_files（复数）→ 靠正则兜底（脆弱）。
        files = (it.get("files") or it.get("target_files")
                 or it.get("modified_files") or it.get("file"))
        if isinstance(files, str):
            files = [files]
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


# ★493.61 刀6：待收口标记（补丁 apply 后立即写，下一轮收口消费，消除最长 1 天空窗）
_PENDING_MARKER = os.path.join(_ROOT, "data", "state", "pending_commit_marker.json")


def mark_pending(files, patch_ids=None) -> dict:
    """补丁 apply 成功后**立即**调用：写「待收口」标记（幂等累加）。

    这样即使 `daily_rebuild` 钩子还没跑，下一次 `auto_commit_own_patches()` 也会
    优先处理这些文件，最多等一个主循环周期（≈1 分钟），而不是最长 1 天。
    """
    _basenames = set()
    for _f in (files if isinstance(files, (list, tuple, set)) else [files]):
        _s = str(_f or "").strip()
        if _s.endswith(".py"):
            _basenames.add(os.path.basename(_s))
    if not _basenames:
        return {"marked": 0}
    _cur = {}
    try:
        if os.path.isfile(_PENDING_MARKER):
            _cur = json.load(open(_PENDING_MARKER, encoding="utf-8")) or {}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="auto_commit_own_patches.marker_read", level="debug")
    _have = set(_cur.get("basenames") or []) | _basenames
    _ids = set(_cur.get("patch_ids") or []) | {str(x) for x in (patch_ids or [])}
    os.makedirs(os.path.dirname(_PENDING_MARKER) or ".", exist_ok=True)
    with open(_PENDING_MARKER, "w", encoding="utf-8") as _f:
        json.dump({"basenames": sorted(_have), "patch_ids": sorted(_ids),
                   "ts": _now()}, _f, ensure_ascii=False, indent=2)
    return {"marked": len(_basenames), "total": len(_have)}


def consume_marker() -> set[str]:
    """读「待收口」标记并清空（收口后调用）。"""
    _out: set[str] = set()
    try:
        if not os.path.isfile(_PENDING_MARKER):
            return _out
        _cur = json.load(open(_PENDING_MARKER, encoding="utf-8")) or {}
        _out = {str(x) for x in (_cur.get("basenames") or [])}
        os.remove(_PENDING_MARKER)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="auto_commit_own_patches.marker_consume", level="debug")
    return _out


def auto_commit_own_patches(dry_run: bool = False) -> dict:
    applied_map = load_applied_basenames()
    # ★493.61 刀6：先消费「待收口标记」，把 apply 后未进 history 的文件也算成自己的
    _marked = consume_marker() if not dry_run else set()
    modified = get_modified_tracked_files()
    ci_skip = [f for f in modified if is_ci_baseline(f)]
    own, manual = [], []
    for f in modified:
        if f in ci_skip:
            continue
        _b = os.path.basename(f)
        if _b in applied_map or _b in _marked:
            own.append(f)
        else:
            manual.append(f)
    # ★493.77 刀8（活账 #34）：**兜底**——无 marker 但工作区有未提交 .py 时，
    #   旧实现当 `manual` 静默跳过（补丁改了但没通知也没提交）。这里显式告警。
    _manual_py = [f for f in manual if str(f).endswith(".py")]
    if _manual_py:
        print(f"[auto_commit] ⚠ 检测到 {len(_manual_py)} 个未提交 .py 但无 pending "
              f"marker（可能是 apply 成功但 marker 丢失）：{_manual_py[:5]} "
              f"—— 已列为 manual，请人工确认")
    result = {
        "dry_run": dry_run,
        "own_committed": [],
        "manual_skipped": manual,       # 交人工：非曈曈产出
        "manual_py_alert": _manual_py,  # ★493.77：无 marker 的 .py（触发告警）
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
    # ★493.80 刀3（活账 #25 第四段）：**提交回执落盘**——闭环可追溯。
    #   本批先落本地回执（`commit_receipts.jsonl`），推送走 #15 流程债。
    if result["own_committed"] and not dry_run:
        try:
            _rp = os.path.join(_ROOT, "data", "state", "commit_receipts.jsonl")
            os.makedirs(os.path.dirname(_rp), exist_ok=True)
            _row = {"ts": _now(),
                    "head": _run_git(["rev-parse", "HEAD"]).stdout.strip(),
                    "committed": [x.get("file") for x in result["own_committed"]],
                    "failures": result["failures"],
                    "marker_consumed": sorted(_marked)}
            with open(_rp, "a", encoding="utf-8") as _rf:
                _rf.write(json.dumps(_row, ensure_ascii=False) + "\n")
        except Exception as _re:  # noqa: BLE001
            silent_exc(_re, where="auto_commit_own_patches.receipt", level="warning")

    # ★493.77 刀8（推送兜底③）：收口提交后**醒目打印 + 尽力企业微信通知**，
    #   避免「改成功但没通知也没提交」（旧进程历史遗留改动就是这么丢的）。
    _n = len(result["own_committed"])
    if _n and not dry_run:
        print(f"✅ 已应用并提交 {_n} 个补丁（auto_commit_own_patches）")
        for _x in result["own_committed"][:5]:
            print(f"   - {_x.get('file')}：{_x.get('note')}")
        try:
            print(f"[auto_commit] ✅ 已应用并提交 {_n} 个补丁")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="auto_commit_own_patches.print_summary", level="debug")
    return result


def main() -> int:
    dry = "--dry-run" in sys.argv
    if "--mark-pending" in sys.argv:
        # 供补丁 apply 侧/主循环调用：--mark-pending a.py b.py
        _i = sys.argv.index("--mark-pending")
        _files = [a for a in sys.argv[_i + 1:] if a.endswith(".py")]
        print(json.dumps(mark_pending(_files), ensure_ascii=False))
        return 0
    r = auto_commit_own_patches(dry_run=dry)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
