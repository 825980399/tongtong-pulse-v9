"""导出静默失败三类候选清单（烛微 493.125 前置输入）。

数据源：data/reports/m493122_silent_fail_scan.json（gitignored）
口径：只取 no_feedback（真裸吞）+ debug_only（仅 debug）两池，按文件名关键词粗筛三类。
用法：python tools/xingrui/gen_silent_candidates.py
"""

import collections
import json
import os
import re

SRC = "data/reports/m493122_silent_fail_scan.json"
OUT = "docs/烛微与星轨对话/输入/静默候选清单_493.125前置_20261127.md"

KW = {
    "安全类": r"secur|sandbox|ethic|guard|ssrf|auth|permission|immune|skin|white_cell|token|secret",
    "数据类": r"store|persist|save|dump|ledger|backup|patch|db|jsonl|archive|snapshot",
    "进程类": r"proc|thread|signal|shutdown|startup|boot|kernel|daemon|lifecycle",
}


def main() -> None:
    data = json.load(open(SRC, encoding="utf-8"))
    details = data["details"]
    lines = [
        "# 静默失败候选清单（烛微 493.125 前置输入）",
        "",
        "> 来源：`tools/xingrui/silent_fail_scan.py` AST 扫描 830 个生产 `.py`（2026-11-26）",
        "> 口径：只取 `no_feedback`（真裸吞，无任何机制，875 条）＋ "
        "`debug_only`（只能写 debug 日志，738 条）两池，再按文件名关键词粗筛三类",
        "> 全量明细 5,699 条；本清单筛出 176 条。"
        "**关键词粗筛只是缩小范围，不等于已定性——逐条判定是烛微的活。**",
        "> 字段：`行` / 捕获类型 / kind（`no_feedback`=完全无反馈；`debug_only`=只写 debug 日志）",
        "",
    ]
    total = 0
    for cat, pat in KW.items():
        p = re.compile(pat, re.I)
        rows = [
            x for x in details
            if x["kind"] in ("no_feedback", "debug_only") and p.search(x["file"])
        ]
        rows.sort(key=lambda x: (x["file"], x["line"]))
        by_file = collections.Counter(x["file"] for x in rows)
        total += len(rows)
        lines.append("## %s（%d 条 / %d 文件）" % (cat, len(rows), len(by_file)))
        lines.append("")
        lines.append("| 文件 | 条数 |")
        lines.append("|---|---:|")
        for f, c in by_file.most_common():
            lines.append("| `%s` | %d |" % (f, c))
        lines.append("")
        for f in sorted(by_file):
            lines.append("### `%s`" % f)
            lines.append("")
            lines.append("| 行 | 捕获类型 | kind |")
            lines.append("|---:|---|---|")
            for r in [x for x in rows if x["file"] == f]:
                lines.append("| %d | `%s` | %s |" % (r["line"], r["except_type"], r["kind"]))
            lines.append("")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    print("已写：%s" % OUT)
    print("总条数：%d / 输出行数：%d" % (total, len(lines)))


if __name__ == "__main__":
    main()
