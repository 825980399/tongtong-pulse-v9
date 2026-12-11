#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.312 零结论自动化拦截门禁。

只扫两类文件的**本次暂存 diff 新增行**：
  1. docs/路灯与星轨对话/任务书/*.md
  2. docs/第三方/第三方委托_*.md
理由（不可改）：这两类是"星轨把判断交给别人"的唯一出口；写错会派活，错误会变成施工指令。
其他文档（活账/清单/分析报告/历史文件）一律不拦。

命中 HIGH_RISK_PATTERNS 后，同一段落（命中行前后各 15 行）必须出现可校验证据：
  <!-- zero-claim: cmd=<命令简写> dirs=<扫描面,逗号分隔> hit=<命中数> positive=<对照命中数> -->
校验：cmd 非空、dirs 至少两项、hit 整数、positive 整数且 >0。三条同时满足才放行。

逃生阀：环境变量 ZERO_CLAIM_GATE=0 跳过；跳过必须 stderr 留痕并把时间/分支/文件清单
追加到 logs/zero_claim_gate_skip.log（允许逃跑，但要留脚印）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

_ROOT0 = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT0 not in sys.path:
    sys.path.insert(0, _ROOT0)
from nucleus._silent_except import silent_exc  # noqa: E402

HIGH_RISK_PATTERNS = [
    r"0\s*import", r"全库\s*0", r"零\s*import", r"未接入",
    r"不存在调用", r"装了空转", r"零调用", r"没有任何调用",
]
_TARGET_PREFIXES = ("docs/路灯与星轨对话/任务书/", "docs/第三方/第三方委托_")
_MARKER_RE = re.compile(r"<!--\s*zero-claim:\s*(.*?)-->")
_FIELD_RE = re.compile(r"(\w+)=([^\s>]+)")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/")


def is_target(path: str) -> bool:
    p = _norm(path)
    return any(p.startswith(x) for x in _TARGET_PREFIXES) and p.endswith(".md")


def _staged_files() -> list[str]:
    try:
        r = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
                           cwd=_root(), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except Exception as _e:
        silent_exc(_e, where="tools/ci/zero_claim_gate.py::_staged_files", level="debug")
        return []
    if r.returncode != 0:
        return []
    return [x.strip() for x in r.stdout.splitlines() if x.strip()]


def _staged_text(path: str) -> str:
    try:
        r = subprocess.run(["git", "show", f":{path}"], cwd=_root(),
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode == 0:
            return r.stdout
    except Exception as _e:
        silent_exc(_e, where="tools/ci/zero_claim_gate.py::_staged_text", level="debug")
    try:
        with open(os.path.join(_root(), path), encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError as _e:
        silent_exc(_e, where="tools/ci/zero_claim_gate.py::_staged_text[read]", level="debug")
        return ""


def _added_line_numbers(path: str) -> list[int]:
    try:
        r = subprocess.run(["git", "diff", "--cached", "-U0", "--", path], cwd=_root(),
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except Exception as _e:
        silent_exc(_e, where="tools/ci/zero_claim_gate.py::_added_line_numbers", level="debug")
        return []
    if r.returncode != 0:
        return []
    out: list[int] = []
    n = 0
    for line in r.stdout.splitlines():
        m = _HUNK_RE.match(line)
        if m:
            n = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            out.append(n)
            n += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
    return out


def _valid_marker(marker: str) -> bool:
    fields = dict(_FIELD_RE.findall(marker))
    _cmd = str(fields.get("cmd") or "").strip()
    _dirs = [x for x in str(fields.get("dirs") or "").split(",") if x.strip()]
    try:
        _hit = int(str(fields.get("hit") or ""))
        _pos = int(str(fields.get("positive") or ""))
    except ValueError as _e:
        silent_exc(_e, where="tools/ci/zero_claim_gate.py::_valid_marker", level="debug")
        return False
    return bool(_cmd) and len(_dirs) >= 2 and _hit >= 0 and _pos > 0


def evaluate(path: str, lines: list[str], added_lines: list[int]) -> list[dict]:
    """对一份文本的指定新增行做检查，返回违规列表。纯函数（单测直接喂临时文件）。"""
    if not is_target(path):
        return []
    out = []
    for _ln in added_lines:
        if _ln < 1 or _ln > len(lines):
            continue
        _text = lines[_ln - 1]
        _hit_pat = next((p for p in HIGH_RISK_PATTERNS if re.search(p, _text)), None)
        if not _hit_pat:
            continue
        _lo = max(0, _ln - 16)
        _hi = min(len(lines), _ln + 15)
        _win = "\n".join(lines[_lo:_hi])
        _markers = _MARKER_RE.findall(_win)
        _ok = any(_valid_marker(m) for m in _markers)
        if not _ok:
            out.append({"line": _ln, "pattern": _hit_pat, "text": _text.strip()})
    return out


def _skip_log(files: list[str]) -> None:
    p = os.path.join(_root(), "logs", "zero_claim_gate_skip.log")
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            _br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                                 cwd=_root(), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace").stdout.strip()
        except Exception as _e:
            silent_exc(_e, where="tools/ci/zero_claim_gate.py::_skip_log[branch]", level="debug")
            _br = "unknown"
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": __import__("time").time(), "branch": _br,
                                "files": files}, ensure_ascii=False) + "\n")
    except Exception as e:
        silent_exc(e, where="tools/ci/zero_claim_gate.py::_skip_log", level="debug")
        sys.stderr.write(f"[zero-claim-gate] skip 留痕失败: {type(e).__name__}: {e}\n")


def main() -> int:
    _rootdir = _root()
    os.chdir(_rootdir)
    _staged = _staged_files()
    _targets = [p for p in _staged if is_target(p)]
    if os.environ.get("ZERO_CLAIM_GATE", "1") == "0":
        sys.stderr.write("[zero-claim-gate] 已被 ZERO_CLAIM_GATE=0 跳过（星轨自担风险）\n")
        _skip_log(_targets)
        return 0
    _bad = 0
    for _p in _targets:
        _txt = _staged_text(_p).splitlines()
        _adds = _added_line_numbers(_p)
        for _v in evaluate(_p, _txt, _adds):
            _bad += 1
            sys.stderr.write("[zero-claim-gate] FAIL\n")
            sys.stderr.write(f"  文件: {_norm(_p)}:{_v['line']}\n")
            sys.stderr.write(f"  句式: \"{_v['text']}\"\n")
            sys.stderr.write("  原因: 同段落内无 zero-claim 证据标记（或字段不合格）\n")
            sys.stderr.write(
                "  修法: 跑 python tools\\xingrui\\zero_claim.py --ast-import X "
                "--dirs A,B --positive Y\n"
                "        然后把输出摘要写成 "
                "<!-- zero-claim: cmd=... dirs=A,B hit=0 positive=3 -->\n")
    if _bad:
        sys.stderr.write(f"[zero-claim-gate] 共 {_bad} 处零结论缺证据\n")
        return 1
    print(f"[zero-claim-gate] OK：暂存目标文档 {len(_targets)} 个，未发现缺证据的零结论")
    return 0


if __name__ == "__main__":
    sys.exit(main())
