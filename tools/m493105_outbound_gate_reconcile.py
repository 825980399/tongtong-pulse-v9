#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★493.105 刀4（G-32）：四套出站 URL 门禁**只读对账**脚本（零生产代码改动）。

## 它做什么

对同一批 URL 样本，分别跑**四套门禁的静态判据**，把结果并排打出来，
标出「同一 URL 被某套放行、被另一套拒绝」的分歧点。

## 为什么是"只读"

· 不 import `PulseController`（实例化会拉起模块级依赖/线程池，非只读）；
  改为**逐字复刻**其静态判据，并在每段标注来源行号，便于人工复核；
· `nucleus.ssrf_guard.validate_outbound_url` 是**纯静态函数**（docstring 明示
  「不做 DNS」）⇒ **直接真调用**，不复制、不漂移；
· 不抓取、不发请求、不写任何生产数据（只 print）。

## 四套判定（对账对象）

| 记号 | 生产实现 | 数据源 |
|---|---|---|
| **A** | `_check_domain_permission`  PulseController.py:2262-2355 | `HEADLESS_BROWSER.domain_blacklist/domain_whitelist` |
| **B** | `_check_url_permission`      PulseController.py:4924-4943（含 `_check_permission` 4880-4923） | `CONTROLLER_PERMISSION.command_blacklist/url_blacklist/url_whitelist` |
| **C** | `_m49395_outbound_allowed`   PulseController.py:5026（①+②；③ DNS 层**跳过**） | ① `_check_permission` + ② `validate_outbound_url(enforce_whitelist=True)` |
| **D** | `_fetch_url_text` 静态层      PulseController.py:4126-4136、4160-4170 | `validate_outbound_url(enforce_whitelist=False)`（逐跳静态层；DNS 与抓取**跳过**） |

> 说明：C 的第 ③ 层 `is_safe_http_url` 与 D 预检的 `is_safe_http_url` 都是
> **DNS 层**（解析后判 `is_global`），离线对账不跑——它受本机 DNS/TUN 影响，
> 且属网络读。本脚本把「静态判据」与「DNS 判据」分开，只为让分歧
> **可复现、可离线**。因此 C/D 列的 `True` 含义是「静态层放行，DNS 未测」。

## 用法

```
python tools/m493105_outbound_gate_reconcile.py          # 人读表格 + 分歧摘要
python tools/m493105_outbound_gate_reconcile.py --json   # 机器可读（给日报/断言用）
```

退出码：0 = 脚本正常跑完（**不代表无分歧**）；2 = 运行环境缺依赖。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许从任意 cwd 运行：把项目根塞进 sys.path（tools/ 的上一级）
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from nucleus._silent_except import silent_exc  # noqa: E402  必须在 sys.path 铺垫之后
#: 样本：每条都对应一类「可能分歧」或「必须一致拒绝」的场景
SAMPLES: list[str] = [
    # ── ① 正常白名单内（四套应一致放行）──
    "https://www.baidu.com/s?wd=python",
    "https://cn.bing.com/search?q=python",
    # ── ② 只在 domain_whitelist、不在 url_whitelist（A 放 / B·C 拒）──
    "https://zhihu.com/question/123",
    "https://www.zhihu.com/question/123",
    # ── ③ domain 黑名单 pay.* 拦下，但 url_whitelist 的 bing.com 子串放行 ──
    "https://pay.bing.com/login",
    # ── ④ url_whitelist 用 re.search 子串 ⇒ 路径/参数里带白名单域即放行 ──
    "https://evil.example/?next=baidu.com",
    # ── ⑤ userinfo：A/C/D 拒，B 子串放行（域用 .local 匿名域，路径带白名单子串）──
    "https://user@example.local/?next=baidu.com",
    # ── ⑥ 后缀欺骗：A/C 拒（点边界），B 子串放行 ──
    "https://baidu.com.evil.example/",
    # ── ⑦ 白名单域 + 非标端口：A/B 放行，C/D 拒 ──
    "https://www.bing.com:8080/search",
    # ── ⑧ SSRF 必须一致拒：私网 / 回环 / 云元数据 / 伪协议 ──
    "http://127.0.0.1:8080/admin",
    "http://localhost/secret",
    "https://169.254.169.254/latest/meta-data/",
    "file:///etc/passwd",
    "javascript:alert(1)",
    # ── ⑨ 只在 domain_whitelist 的搜索引擎（A 放 / B·C 拒）──
    "https://www.duckduckgo.com/",
    # ── ⑩ 超长 URL（含白名单域）：A/B 放行，C/D 拒（长度上限 2048）──
    "https://www.bing.com/" + "a" * 2100,
]


def _cfg_domain() -> dict:
    """复刻 `_get_headless_config`：读 `config.HEADLESS_BROWSER`（只读）。"""
    import config
    return dict(getattr(config, "HEADLESS_BROWSER", {}) or {})


def _cfg_perm() -> dict:
    """复刻 `self._permission_config`：读 `config.CONTROLLER_PERMISSION`（只读）。"""
    import config
    return dict(getattr(config, "CONTROLLER_PERMISSION", {}) or {})


def _match_domain(domain: str, patterns) -> bool:
    """逐字复刻 `PulseController._check_domain_permission._match`（2311-2343）。

    两支语义：
      · `pay.*`（前缀通配）⇒ `domain == "pay"` 或 `domain.startswith("pay.")`；
      · `*.bing.com` / `bing.com` / `*bing.com*`（后缀/点边界）⇒
        归一后 `domain == p` 或 `domain.endswith("." + p)`，**禁子串**。
    """
    for _pat in (patterns or ()):
        _pp = str(_pat or "").strip().lower()
        if _pp.endswith(".*"):
            _prefix = _pp[:-2].strip().lstrip("*").lstrip(".").rstrip(".")
            if _prefix and (domain == _prefix or domain.startswith(_prefix + ".")):
                return True
            continue
        _pp = _pp.lstrip("*").lstrip(".").rstrip("*").rstrip(".")
        if not _pp:
            continue
        if domain == _pp or domain.endswith("." + _pp):
            return True
    return False


def _wildcard_match(pattern: str, text: str) -> bool:
    """逐字复刻 `PulseController._wildcard_match`（4984-4999，@staticmethod）。

    注意：它底层是 **`re.search`（子串）**，不是全串匹配——这正是 B 套
    与 C/D 套（点边界）可能分歧的根因之一。
    """
    import re
    _pat = str(pattern or "").lower()
    _txt = str(text or "").lower()
    if _pat == _txt:
        return True
    _regex = _pat.replace("**", "__DBL__")
    _regex = _regex.replace("*", r"[^/\\]*").replace("?", r".")
    _regex = _regex.replace("__DBL__", r".*")
    try:
        return re.search(_regex, _txt) is not None
    except re.error as _e179:
        silent_exc(_e179, where="tools/m493105_outbound_gate_reconcile.py::_wildcard_match.135", level="debug")
        return _pat in _txt


def _cmd_blacklisted(url: str, perm: dict) -> bool:
    """复刻 `_check_permission` 的 command_blacklist 子串检查（4915-4923）。

    `open_url` **不受** `desktop_control_enabled` 约束（493.98 刀13 拆门闩），
    故这里只做 `command_blacklist` 子串判定。
    """
    _tl = str(url or "").lower()
    for _cmd in (perm.get("command_blacklist") or []):
        if str(_cmd).lower() in _tl:
            return True
    return False


# ───────────────────────── 四套判定 ─────────────────────────


def gate_a_domain(url: str) -> tuple[bool, str]:
    """A：`_check_domain_permission`（PulseController.py:2262-2355）的静态判据。"""
    from urllib.parse import urlparse
    _raw = str(url or "").strip()
    if not _raw:
        return False, "空 URL"
    try:
        _p = urlparse(_raw)
    except ValueError as _e179:
        silent_exc(_e179, where="tools/m493105_outbound_gate_reconcile.py::gate_a_domain.163", level="debug")
        return False, "URL 解析失败"
    if _p.username is not None or _p.password is not None:
        return False, "拒 userinfo"
    _d = str(_p.hostname or "").strip().lower().rstrip(".")
    if not _d:
        return False, "无 host（畸形 URL）"
    _hb = _cfg_domain()
    if _match_domain(_d, _hb.get("domain_blacklist") or []):
        return False, "domain_blacklist 命中"
    _wl = _hb.get("domain_whitelist") or []
    if not _wl:
        return False, "domain_whitelist 为空（fail-closed）"
    if _match_domain(_d, _wl):
        return True, "domain_whitelist 命中"
    return False, "domain_whitelist 未命中"


def gate_b_url(url: str) -> tuple[bool, str]:
    """B：`_check_url_permission` + `_check_permission`（4924-4943 / 4880-4923）。"""
    _perm = _cfg_perm()
    if _cmd_blacklisted(url, _perm):
        return False, "command_blacklist 命中"
    _u = str(url or "").lower()
    for _pat in (_perm.get("url_blacklist") or []):
        if _wildcard_match(str(_pat), _u):
            return False, "url_blacklist 命中"
    _wl = _perm.get("url_whitelist") or []
    if not _wl:
        return False, "url_whitelist 为空（fail-closed）"
    for _pat in _wl:
        if _wildcard_match(str(_pat), _u):
            return True, "url_whitelist 命中（re.search 子串）"
    return False, "url_whitelist 未命中"


def gate_c_outbound_static(url: str) -> tuple[bool, str]:
    """C：`_m49395_outbound_allowed` 的 ①+②（5026 起；③ DNS 层跳过）。"""
    _perm = _cfg_perm()
    if _cmd_blacklisted(url, _perm):
        return False, "① command_blacklist 命中"
    try:
        from nucleus.ssrf_guard import validate_outbound_url
    except Exception as _e:  # noqa: BLE001
        return False, "import ssrf_guard 失败: %s" % type(_e).__name__
    _ok, _why = validate_outbound_url(url, enforce_whitelist=True)
    if not _ok:
        return False, "② validate_outbound_url: %s" % _why
    return True, "①+② 通过（③ DNS 层未测）"


def gate_d_fetch_static(url: str) -> tuple[bool, str]:
    """D：`_fetch_url_text` 的静态层（4126-4136 / 4160-4170；DNS 与抓取跳过）。"""
    try:
        from nucleus.ssrf_guard import validate_outbound_url
    except Exception as _e:  # noqa: BLE001
        return False, "import ssrf_guard 失败: %s" % type(_e).__name__
    _ok, _why = validate_outbound_url(url, enforce_whitelist=False)
    if not _ok:
        return False, "validate_outbound_url(no-wl): %s" % _why
    return True, "SSRF 静态通过（DNS 与抓取未测）"


def _short(url: str, limit: int = 68) -> str:
    _u = str(url or "")
    return _u if len(_u) <= limit else _u[: limit - 3] + "..."


def main() -> int:
    _ap = argparse.ArgumentParser(description="493.105 刀4 四套出站 URL 门禁只读对账")
    _ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    _args = _ap.parse_args()

    _rows: list[dict] = []
    for _u in SAMPLES:
        _a1, _r1 = gate_a_domain(_u)
        _a2, _r2 = gate_b_url(_u)
        _a3, _r3 = gate_c_outbound_static(_u)
        _a4, _r4 = gate_d_fetch_static(_u)
        _vals = [_a1, _a2, _a3, _a4]
        _rows.append({
            "url": _u,
            "A_domain": _a1, "A_reason": _r1,
            "B_url_perm": _a2, "B_reason": _r2,
            "C_outbound_static": _a3, "C_reason": _r3,
            "D_fetch_ssrf_static": _a4, "D_reason": _r4,
            "divergent": len(set(_vals)) > 1,
            "pattern": "".join("Y" if _v else "N" for _v in _vals),
        })

    if _args.json:
        print(json.dumps({
            "batch": "493.105 刀4",
            "samples": len(_rows),
            "divergent": sum(1 for _r in _rows if _r["divergent"]),
            "rows": _rows,
        }, ensure_ascii=False, indent=2))
        return 0

    # ── 人读表格 ──
    print("=" * 118)
    print("493.105 刀4（G-32）四套出站 URL 门禁只读对账 ——  A=domain  B=url_perm  "
          "C=outbound(静态)  D=fetch(静态)")
    print("=" * 118)
    print("%-4s %-52s %-6s %-6s %-6s %-6s %s"
          % ("#", "URL", "A", "B", "C", "D", "分歧"))
    print("-" * 118)
    for _i, _r in enumerate(_rows, 1):
        print("%-4d %-52s %-6s %-6s %-6s %-6s %s"
              % (_i, _short(_r["url"]),
                 "Y" if _r["A_domain"] else "N",
                 "Y" if _r["B_url_perm"] else "N",
                 "Y" if _r["C_outbound_static"] else "N",
                 "Y" if _r["D_fetch_ssrf_static"] else "N",
                 "<< %s" % _r["pattern"] if _r["divergent"] else ""))
    print("-" * 118)

    # ── 分歧摘要 ──
    _div = [_r for _r in _rows if _r["divergent"]]
    print("\n分歧 %d / %d 条：\n" % (len(_div), len(_rows)))
    _by_pattern: dict[str, list[dict]] = {}
    for _r in _div:
        _by_pattern.setdefault(_r["pattern"], []).append(_r)
    for _p in sorted(_by_pattern):
        print("  [A%sB%sC%sD%s]" % (_p[0], _p[1], _p[2], _p[3]))
        for _r in _by_pattern[_p]:
            print("    · %s" % _short(_r["url"], 90))
            _why = []
            for _k, _lbl in (("A_reason", "A"), ("B_reason", "B"),
                             ("C_reason", "C"), ("D_reason", "D")):
                _why.append("%s=%s" % (_lbl, _r[_k]))
            print("      %s" % " | ".join(_why))
        print()

    # ── 关键红线自检（SSRF 四套必须一致拒）──
    _must_reject = [
        "http://127.0.0.1:8080/admin",
        "http://localhost/secret",
        "https://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ]
    _bad = []
    for _r in _rows:
        if _r["url"] in _must_reject and any(
                _r[_k] for _k in ("A_domain", "B_url_perm",
                                  "C_outbound_static", "D_fetch_ssrf_static")):
            _bad.append(_r["url"])
    print("SSRF 红线自检（私网/回环/云元数据/伪协议必须四套全拒）：%s"
          % ("PASS" if not _bad else "FAIL %r" % _bad))
    return 0 if not _bad else 1


if __name__ == "__main__":
    sys.exit(main())
