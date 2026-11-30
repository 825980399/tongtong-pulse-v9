"""8 小时长窗日志扫描（星轨自用）。

用途：统计 pulse.log* 的 ERROR/CRITICAL/Traceback/静默异常分布，给出模块 top。
用法：python tools/xingrui/_log_scan_8h.py
"""

import collections
import os
import re

FILES = ["logs/pulse.log.5", "logs/pulse.log.1", "logs/pulse.log"]
LVL = re.compile(r"\[([^\]]+)\]\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL):")
MOD = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[([^\]]+)\]")


def main() -> None:
    total = collections.Counter()
    err_mod = collections.Counter()
    err_line = collections.Counter()
    silent_mod = collections.Counter()
    silent_msg = collections.Counter()
    tb = 0
    soft = 0
    for path in FILES:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                m = MOD.match(ln)
                mod = m.group(1) if m else "?"
                if " DEBUG:" in ln:
                    total["DEBUG"] += 1
                elif " INFO:" in ln:
                    total["INFO"] += 1
                elif " WARNING:" in ln:
                    total["WARNING"] += 1
                elif " ERROR:" in ln or " CRITICAL:" in ln:
                    total["ERROR"] += 1
                    err_mod[mod] += 1
                    # 取消息前 60 字做指纹（去掉 pid/gen）
                    msg = ln.split(":", 2)[-1].strip()[:70]
                    err_line[re.sub(r"\d+", "#", msg)] += 1
                if "Traceback (most recent call last)" in ln:
                    tb += 1
                if "[静默异常]" in ln:
                    silent_mod[mod] += 1
                    body = ln.split("[静默异常]", 1)[1].strip()[:90]
                    silent_msg[re.sub(r"\d+", "#", body)] += 1
                if "[软伤" in ln or "SOFT_REPORT" in ln:
                    soft += 1
    print("== 级别统计 ==")
    for k in ("DEBUG", "INFO", "WARNING", "ERROR"):
        print("  %-8s %d" % (k, total[k]))
    print("Traceback 块:", tb, "| 软伤相关行:", soft)
    print("\n== ERROR 模块 top10 ==")
    for k, v in err_mod.most_common(10):
        print("  %-24s %d" % (k, v))
    print("\n== ERROR 消息指纹 top10 ==")
    for k, v in err_line.most_common(10):
        print("  %3d x %s" % (v, k))
    print("\n== 静默异常 模块 top10 ==")
    for k, v in silent_mod.most_common(10):
        print("  %-24s %d" % (k, v))
    print("\n== 静默异常 消息指纹 top10 ==")
    for k, v in silent_msg.most_common(10):
        print("  %3d x %s" % (v, k))


if __name__ == "__main__":
    main()
