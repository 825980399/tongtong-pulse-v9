# -*- coding: utf-8 -*-
"""星轨验收工具包 —— 把四类复发错误的正确口径固化成代码，不靠记忆。

为什么有这个文件：2026-12-07~12-10 的验收里，同一类错误反复出现
（见 docs/分析报告/星轨_失误归因与防复发_20261210.md）：
  1) 日志统计不分大小写 => 把 IndentationError 里的 "Error" 算成 ERROR
  2) pid 过滤写成子串匹配 => pid=4608 命中 pid=46088
  3) 脚本放 tmp 下执行 => sys.path[0] 是脚本目录，import main 失败
  4) 拿生产 data/ 直接跑 => 违反只读铁律

用法：
  python tools\\xingrui\\verify_kit.py selfcheck
  python tools\\xingrui\\verify_kit.py snapshot --tag v302
  python tools\\xingrui\\verify_kit.py log 46088 --grep "493.301" --limit 20
  python tools\\xingrui\\verify_kit.py log 46088 --grep "\\] ERROR:" --ignore-case
  python tools\\xingrui\\verify_kit.py run tmp\\v300_gate1.py
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time


def find_root(start=None):
    """从脚本位置向上找项目根（含 main.py + organs 的目录）。"""
    cur = os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    for _ in range(8):
        if os.path.isfile(os.path.join(cur, "main.py")) and os.path.isdir(os.path.join(cur, "organs")):
            return cur
        cur = os.path.dirname(cur)
    raise RuntimeError("找不到项目根（需要 main.py + organs/）")


ROOT = find_root()
PY312 = r"D:\Program Files\Python312\python.exe"
LOG = os.path.join(ROOT, "logs", "pulse.log")
SNAPSHOT = os.path.join(ROOT, "data", "knowledge", "snapshot_meta_state.json")


def _sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def cmd_snapshot(tag):
    """安全复制生产快照到 tmp/<tag>/，回显大小/mtime/短 sha1，便于复算留痕。"""
    if not os.path.isfile(SNAPSHOT):
        print("[FAIL] 找不到生产快照: %s" % SNAPSHOT)
        return 2
    out_dir = os.path.join(ROOT, "tmp", tag)
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "snapshot_meta_state.json")
    shutil.copy2(SNAPSHOT, dst)
    st = os.stat(dst)
    print("[OK] 快照已复制（只读原件未被改动）")
    print("  源  : %s" % SNAPSHOT)
    print("  目标: %s" % dst)
    print("  字节: %d" % st.st_size)
    print("  mtime: %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)))
    print("  sha1 : %s" % _sha1(dst))
    return 0


def cmd_log(pid, pattern, limit, ignore_case):
    """按 pid 精确过滤 + 默认区分大小写。（这两条是历史踩过的坑）"""
    if not os.path.isfile(LOG):
        print("[FAIL] 找不到日志: %s" % LOG)
        return 2
    pid_re = re.compile(r"pid=%s(?=\s|$)" % re.escape(str(pid)))
    flags = re.IGNORECASE if ignore_case else 0
    try:
        pat = re.compile(pattern, flags)
    except re.error as e:
        print("[FAIL] 正则无效: %s (%s)" % (pattern, e))
        return 2

    hits = []
    total_pid = 0
    with open(LOG, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if not pid_re.search(line):
                continue
            total_pid += 1
            if pat.search(line):
                hits.append(line.rstrip("\n"))
    print("[OK] pid=%s 行数=%d 命中=%d（大小写%s）" % (
        pid, total_pid, len(hits), "不敏感" if ignore_case else "敏感"))
    for ln in hits[-limit:]:
        print(ln)
    return 0


def cmd_run(script):
    """在项目根 + PYTHONPATH=ROOT 下跑脚本，避免 sys.path[0] 陷阱。"""
    path = script if os.path.isabs(script) else os.path.join(ROOT, script)
    if not os.path.isfile(path):
        print("[FAIL] 脚本不存在: %s" % path)
        return 2
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    t0 = time.time()
    r = subprocess.run([PY312, "-X", "utf8", path], cwd=ROOT, env=env)
    print("[OK] exit=%d 耗时=%.1fs" % (r.returncode, time.time() - t0))
    return r.returncode


def cmd_branch(pid, keys, expect, limit):
    """证明「这批改动在生产真的执行了没有」——针对根因二（只验 helper 不验真实分支）。

    输出每个关键词的命中数、首次与末次时间。给了 --expect 且一次都没命中，exit 1。
    用法：
      verify_kit.py branch 46088 --keys "493.301,493.300" --expect "新增理解=[1-9]"
    """
    if not os.path.isfile(LOG):
        print("[FAIL] 找不到日志: %s" % LOG)
        return 2
    pid_re = re.compile(r"pid=%s(?=\s|$)" % re.escape(str(pid)))
    ts_re = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
    key_list = [k.strip() for k in keys.split(",") if k.strip()]
    stat = {k: [] for k in key_list}
    expect_lines = []
    exp_re = re.compile(expect) if expect else None

    with open(LOG, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if not pid_re.search(line):
                continue
            for k in key_list:
                if k in line:
                    m = ts_re.match(line)
                    stat[k].append((m.group(1) if m else "?", line.rstrip("\n")))
            if exp_re and exp_re.search(line):
                expect_lines.append(line.rstrip("\n"))

    print("[branch] pid=%s 关键词=%d 个" % (pid, len(key_list)))
    miss = []
    for k in key_list:
        v = stat[k]
        if not v:
            miss.append(k)
            print("  [MISS] %-22s 0 次 —— 该路径在本进程未执行" % k)
        else:
            print("  [HIT ] %-22s %d 次  首=%s  末=%s" % (k, len(v), v[0][0], v[-1][0]))
            for _ts, ln in v[-limit:]:
                print("         %s" % ln)

    rc = 0
    if exp_re:
        if expect_lines:
            print("\n  [PASS] --expect 命中 %d 次：" % len(expect_lines))
            for ln in expect_lines[-limit:]:
                print("         %s" % ln)
        else:
            print("\n  [FAIL] --expect %r 一次都没命中" % expect)
            rc = 1
    if miss:
        print("\n  ⚠ %d 个关键词完全未出现：判 PASS 前必须解释为什么" % len(miss))
    return rc


def cmd_stale(tag):
    """检查 tmp 副本是否已过期——针对「我拿旧副本当生产」这类错（第 23 条）。

    生产快照在副本之后被改写过，就没有资格用副本去预判生产。
    """
    dst = os.path.join(ROOT, "tmp", tag, "snapshot_meta_state.json")
    if not os.path.isfile(dst):
        print("[FAIL] 副本不存在: %s（先跑 snapshot --tag %s）" % (dst, tag))
        return 2
    if not os.path.isfile(SNAPSHOT):
        print("[FAIL] 找不到生产快照")
        return 2
    src_m = os.path.getmtime(SNAPSHOT)
    dst_m = os.path.getmtime(dst)
    fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    print("  生产快照 mtime: %s" % fmt(src_m))
    print("  我的副本 mtime: %s" % fmt(dst_m))
    if src_m > dst_m + 1:
        print("  [STALE] 副本已过期 %.0f 秒 —— 生产在复制之后被改写过" % (src_m - dst_m))
        print("  => 该副本只能用于逻辑复算，不能用来预判生产会打出什么数")
        return 1
    print("  [OK] 副本与生产一致（差值 ≤1s）")
    return 0


def cmd_selfcheck():
    """用已知答案校准尺子：三项都必须 PASS，否则本轮所有统计不可信。"""
    fails = []

    # 1) 大小写：DEBUG 行里的 "IndentationError" 不该被 ERROR 命中
    line = "2026-12-10 10:00:00 [x] DEBUG: 捕获 IndentationError  pid=1"
    if re.search(r"ERROR", line):
        fails.append("大小写：'ERROR' 命中了 'IndentationError'（应默认区分大小写）")
    if not re.search(r"\] ERROR:", "2026-12-10 [x] ERROR: boom  pid=1"):
        fails.append("大小写：'\\] ERROR:' 没命中真 ERROR 行")

    # 2) pid 精确：pid=4608 不得命中 pid=46088
    pid_re = re.compile(r"pid=4608(?=\s|$)")
    if pid_re.search("... pid=46088 gen=x"):
        fails.append("pid：pid=4608 误命中 pid=46088（子串匹配）")
    if not pid_re.search("... pid=4608 gen=x"):
        fails.append("pid：pid=4608 漏命中真行")

    # 3) 路径/编码：项目根可定位、中文可读
    if not (os.path.isfile(os.path.join(ROOT, "main.py")) and os.path.isdir(os.path.join(ROOT, "organs"))):
        fails.append("路径：项目根定位失败")
    try:
        with open(os.path.join(ROOT, "config.py"), "r", encoding="utf-8") as f:
            f.read(2048)
    except Exception as e:
        fails.append("编码：config.py 按 utf-8 读失败（%s）" % type(e).__name__)

    # 4) 只读纪律：确认没有把生产 data 当输出目录
    if not os.path.abspath(ROOT).lower().startswith("d:\\xinrenlei\\tongtong-pulse-v9"):
        fails.append("路径：ROOT 不在项目目录（%s）" % ROOT)

    print("[selfcheck] ROOT = %s" % ROOT)
    if fails:
        for f in fails:
            print("  [FAIL] %s" % f)
        print("=== 自检未通过：本轮所有统计都不可信，先修工具 ===")
        return 1
    print("  [PASS] 大小写敏感")
    print("  [PASS] pid 精确匹配")
    print("  [PASS] 路径与编码")
    print("=== 自检通过：尺子可用 ===")
    return 0


def main():
    p = argparse.ArgumentParser(prog="verify_kit")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("selfcheck", help="工具自校准（每轮验收第一步）")

    s1 = sub.add_parser("snapshot", help="安全复制生产快照到 tmp")
    s1.add_argument("--tag", required=True, help="如 v302")

    s2 = sub.add_parser("log", help="按 pid 精确抓日志")
    s2.add_argument("pid")
    s2.add_argument("--grep", required=True)
    s2.add_argument("--limit", type=int, default=20)
    s2.add_argument("--ignore-case", action="store_true")

    s3 = sub.add_parser("run", help="在项目根跑脚本（自动 PYTHONPATH）")
    s3.add_argument("script")

    s4 = sub.add_parser("branch", help="证明改动在生产执行了没有（路径证据）")
    s4.add_argument("pid")
    s4.add_argument("--keys", required=True, help="逗号分隔的关键词")
    s4.add_argument("--expect", default=None, help="期望命中的正则，0 命中则 exit 1")
    s4.add_argument("--limit", type=int, default=3)

    s5 = sub.add_parser("stale", help="检查 tmp 快照副本是否已过期")
    s5.add_argument("--tag", required=True)

    a = p.parse_args()
    if a.cmd == "selfcheck":
        return cmd_selfcheck()
    if a.cmd == "snapshot":
        return cmd_snapshot(a.tag)
    if a.cmd == "log":
        return cmd_log(a.pid, a.grep, a.limit, a.ignore_case)
    if a.cmd == "run":
        return cmd_run(a.script)
    if a.cmd == "branch":
        return cmd_branch(a.pid, a.keys, a.expect, a.limit)
    if a.cmd == "stale":
        return cmd_stale(a.tag)
    return 2


if __name__ == "__main__":
    sys.exit(main())
