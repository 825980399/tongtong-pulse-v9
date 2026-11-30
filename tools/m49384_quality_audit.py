#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""493.84 刀5/刀6/刀7：静态质量与安全面审计（**只读产出清单**）。

产出三份文档到 `docs/架构说明/`：
  RUF012分类治理清单_49384.md      （刀5）
  SIM115_PLW1510治理清单_49384.md  （刀6）
  安全面审计表_49384.md            （刀7，**不改代码**）

判定口径：
  * 生产路径 = `nucleus/ organs/ base/ functions/ hardware/ somatics/ utils/`
    （`tests/` `tools/` 单列「测试/工具路径」，只列不改）
  * 刀5 分类：`常量`（有 ClassVar 注解或全大写名）/ `可变注册表`（其余）
  * 刀6：SIM115 分「已带注释豁免（# noqa: SIM115）」与「未豁免」
  * 刀7：urlopen / subprocess / exec 三类，逐条给「是否经 ssrf_guard / shell=False /
    timeout / returncode 检查」的静态判据
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nucleus._silent_except import silent_exc  # noqa: E402

_DOCS = os.path.join(_ROOT, "docs", "架构说明")
_PROD = ["nucleus", "organs", "base", "functions", "hardware", "somatics", "utils"]
_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):(?P<col>\d+): (?P<code>[A-Z]+\d+) "
                   r"(?P<msg>.+)$")


def _ruff(_codes: str) -> list[dict]:
    try:
        _p = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "ruff", "check",
             "--select", _codes, *_PROD, "--output-format", "concise"],
            cwd=_ROOT, capture_output=True, text=True, timeout=300,
            encoding="utf-8", errors="replace", check=False)
    except (subprocess.SubprocessError, OSError) as _e:  # noqa: BLE001
        silent_exc(_e, where="m49384_quality_audit.ruff", level="warning")
        return []
    _out = []
    for _l in (_p.stdout or "").splitlines():
        _m = _LINE.match(_l.strip())
        if _m:
            _out.append(_m.groupdict())
    return _out


def _src_lines(_rel: str) -> list[str]:
    try:
        return io.open(os.path.join(_ROOT, _rel), encoding="utf-8",
                       errors="replace").read().splitlines()
    except OSError as _e:  # noqa: BLE001
        silent_exc(_e, where="m49384_quality_audit.read", level="debug")
        return []


# ══════════ 刀5：RUF012 ══════════

def doc_ruf012() -> tuple[str, dict]:
    _rows = _ruff("RUF012")
    _const, _reg = [], []
    for _r in _rows:
        _ln = int(_r["line"])
        _src = _src_lines(_r["file"])
        _text = _src[_ln - 1] if 0 < _ln <= len(_src) else ""
        _name = (_text.split("=")[0].strip().split(":")[0].strip()
                 if "=" in _text else _text.strip())
        _is_const = (("ClassVar" in _text) or (_name.isupper() and len(_name) > 1))
        (_const if _is_const else _reg).append({
            "file": _r["file"], "line": _ln, "name": _name,
            "text": _text.strip()[:110]})
    _md = [f"# RUF012 分类治理清单（493.84 刀5）\n",
           f"> 生产路径（{'/'.join(_PROD)}）共 **{len(_rows)}** 处 RUF012。",
           f"> 分类：常量类意图 **{len(_const)}** 处 / 可变注册表 **{len(_reg)}** 处。",
           f"> **本批只出清单，不批量改**——RUF012 的处置需按「是否被原地修改」逐个判断，",
           f"> 盲加 `ClassVar` 会改变共享语义（共享可变改类变量 → 各实例共享同一份，风险）。\n",
           "## 一、可变注册表（高危：多实例共享同一 dict/list，需确认是否原地改）\n",
           "| 文件:行 | 属性名 | 现状 | 处置建议 |",
           "|---|---|---|---|"]
    for _r in _reg:
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['name']}` | "
                   f"`{_r['text']}` | 确认是否原地改；被改则加锁或改初始化副本 |")
    _md += ["", "## 二、常量类（意图不可变，可加 `ClassVar` / 改 frozenset/tuple）\n",
            "| 文件:行 | 属性名 | 现状 |", "|---|---|---|"]
    for _r in _const:
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['name']}` | `{_r['text']}` |")
    _md.append(f"\n**统计**：{len(_rows)} 处（常量 {len(_const)} / 可变 {len(_reg)}）\n")
    return "\n".join(_md), {"total": len(_rows), "const": len(_const),
                            "registry": len(_reg)}


# ══════════ 刀6：SIM115 + PLW1510 ══════════

def doc_sim() -> tuple[str, dict]:
    _rows = _ruff("SIM115,PLW1510")
    _by = {"SIM115": [], "PLW1510": []}
    for _r in _rows:
        _code = _r["code"]
        _ln = int(_r["line"])
        _src = _src_lines(_r["file"])
        _text = _src[_ln - 1] if 0 < _ln <= len(_src) else ""
        _noqa = "noqa" in _text.lower()
        _by.setdefault(_code, []).append({
            "file": _r["file"], "line": _ln,
            "text": _text.strip()[:120], "exempt": _noqa})
    _md = ["# SIM115 / PLW1510 治理清单（493.84 刀6）\n",
           f"> 生产路径共 **{len(_rows)}** 处：SIM115 **{len(_by.get('SIM115', []))}** 处、"
           f"PLW1510 **{len(_by.get('PLW1510', []))}** 处。",
           "> **本批只出清单，不批量改**——补 `with` 会改变句柄生命周期（部分场景是"
           "「故意持有到进程结束」的日志/锁文件），盲改有回归风险；",
           "> 补 `check=True` 会让原本容忍非零退出的调用抛异常。逐条确认后再改。\n",
           "## 一、SIM115（文件句柄未用 `with`）\n",
           "| 文件:行 | 代码 | 已 noqa 豁免 |", "|---|---|---|"]
    for _r in _by.get("SIM115", []):
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['text']}` | "
                   f"{'是' if _r['exempt'] else '否'} |")
    _md += ["", "## 二、PLW1510（`subprocess.run` 无 `check=`）\n",
            "| 文件:行 | 代码 | 建议 |", "|---|---|---|"]
    for _r in _by.get("PLW1510", []):
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['text']}` | "
                   f"补 `check=True` 或显式检查 `returncode` |")
    _n_ex = sum(1 for _v in _by.values() for _r in _v if _r["exempt"])
    _md.append(f"\n**统计**：{len(_rows)} 处（已 noqa 豁免 {_n_ex} 处）\n")
    return "\n".join(_md), {"total": len(_rows),
                            "sim115": len(_by.get("SIM115", [])),
                            "plw1510": len(_by.get("PLW1510", [])),
                            "exempt": _n_ex}


# ══════════ 刀7：安全面（只读） ══════════

def doc_security() -> tuple[str, dict]:
    _files = []
    for _d in _PROD:
        for _dp, _dn, _fns in os.walk(os.path.join(_ROOT, _d)):
            if "__pycache__" in _dp:
                continue
            for _f in _fns:
                if _f.endswith(".py"):
                    _files.append(os.path.relpath(os.path.join(_dp, _f), _ROOT))
    _urlopen, _subp, _exec = [], [], []
    for _rel in _files:
        _src = _src_lines(_rel)
        for _i, _l in enumerate(_src, 1):
            _s = _l.strip()
            if _s.startswith("#"):
                continue
            if re.search(r"\burlopen\s*\(", _s) or "urllib.request.urlopen" in _s:
                _ctx = "\n".join(_src[max(0, _i - 12):_i])
                _guard = ("ssrf_guard" in _ctx or "is_safe_http_url" in _ctx
                          or "safe_http_json" in _ctx or "_m480_get_opener" in _ctx)
                _urlopen.append({"file": _rel, "line": _i,
                                 "text": _s[:110],
                                 "guarded": _guard})
            if re.search(r"subprocess\.(run|Popen|call|check_output)\s*\(", _s):
                _blk = "\n".join(_src[max(0, _i - 6):min(len(_src), _i + 8)])
                _shell = "shell=True" in _blk
                _to = "timeout=" in _blk
                _chk = ("check=True" in _blk) or ("returncode" in _blk)
                _subp.append({"file": _rel, "line": _i, "text": _s[:110],
                              "shell_true": _shell, "timeout": _to,
                              "returncode_checked": _chk})
            if re.search(r"(?<![\w.])exec\s*\(", _s):
                _exec.append({"file": _rel, "line": _i, "text": _s[:110]})
    _md = ["# 安全面审计表（493.84 刀7，**只读不改代码**）\n",
           f"> 扫描生产路径 {len(_files)} 个 .py。", "",
           f"## 一、`urlopen`（共 {len(_urlopen)} 处）\n",
           "| 文件:行 | 调用 | 经 ssrf_guard/白名单 | 结论 |", "|---|---|---|---|"]
    for _r in _urlopen:
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['text']}` | "
                   f"{'是' if _r['guarded'] else '**否**'} | "
                   f"{'安全' if _r['guarded'] else '需加固（加 ssrf_guard）'} |")
    _ung = sum(1 for _r in _urlopen if not _r["guarded"])
    _md += ["", f"> 未过白名单 **{_ung}** 处；过白名单 {len(_urlopen) - _ung} 处。", "",
            f"## 二、`subprocess`（共 {len(_subp)} 处）\n",
            "| 文件:行 | 调用 | shell=True | timeout | 检查 returncode | 结论 |",
            "|---|---|---|---|---|---|"]
    for _r in _subp:
        _bad = _r["shell_true"] or not _r["timeout"] or not _r["returncode_checked"]
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['text']}` | "
                   f"{'**是**' if _r['shell_true'] else '否'} | "
                   f"{'有' if _r['timeout'] else '**无**'} | "
                   f"{'有' if _r['returncode_checked'] else '**无**'} | "
                   f"{'需加固' if _bad else '安全'} |")
    _shell_n = sum(1 for _r in _subp if _r["shell_true"])
    _md += ["", f"> `shell=True` **{_shell_n}** 处；无 timeout "
                f"**{sum(1 for _r in _subp if not _r['timeout'])}** 处；"
                f"未检查 returncode **{sum(1 for _r in _subp if not _r['returncode_checked'])}** 处。", "",
            f"## 三、`exec`（共 {len(_exec)} 处）\n",
            "| 文件:行 | 调用 | 结论 |", "|---|---|---|"]
    for _r in _exec:
        _md.append(f"| `{_r['file']}:{_r['line']}` | `{_r['text']}` | 需人工确认调用边界 |")
    _md += ["", "**结论口径**：`PerformanceProfiler.profile_code` 是公开执行面"
                "（须确认调用方是否有外部输入直连）；`PatchManager` 2 处是受控等价性探针；"
                "`PulseInnerWorld` 的算术 `eval` 走 AST 白名单。", ""]
    return "\n".join(_md), {"urlopen": len(_urlopen), "urlopen_unguarded": _ung,
                            "subprocess": len(_subp), "shell_true": _shell_n,
                            "exec": len(_exec)}


def main() -> int:
    os.makedirs(_DOCS, exist_ok=True)
    _stat = {}
    for _fn, _name in ((doc_ruf012, "RUF012分类治理清单_49384.md"),
                       (doc_sim, "SIM115_PLW1510治理清单_49384.md"),
                       (doc_security, "安全面审计表_49384.md")):
        _md, _s = _fn()
        with open(os.path.join(_DOCS, _name), "w", encoding="utf-8") as _f:
            _f.write(_md)
        _stat[_name] = _s
        print(f"[493.84] {_name} -> {_s}")
    with open(os.path.join(_ROOT, "data", "monitor",
                           "quality_audit_49384.json"), "w", encoding="utf-8") as _f:
        json.dump(_stat, _f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
