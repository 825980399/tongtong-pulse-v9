# -*- coding: utf-8 -*-
"""第162批刀13 GATE_PATH_SPLIT 门禁自测（3 用例，计入 collect）。

通过子进程在真实仓库中调用已安装的 .git/hooks/pre-commit，
构造三类暂存场景验证路径分级：
  1) 纯文档提交 → 跳过代码/collect 门禁（打印「仅文档路径」），退出 0；
  2) 含 1 个 .py 提交 → 跑完整门禁（打印「5 静态门并发执行」），退出 0；
  3) 文档 + .py 混合提交 → 跑全套，退出 0。

注意：测试会临时 git add / git reset 临时探针文件，并在 finally 中清理，
不影响仓库既有暂存内容（仅复位本测试创建的探针）。

★372刀10 实测（取数丢失的真因，非红）：
  `test_py_commit_runs_full_gates` / `test_mixed_runs_full_gates` 各跑一次**真实**
  pre-commit 全链，单次实测 **85.6s / 84.8s**（docs-only 那条仅 8.4s）。
  134 基线那轮的分片器是「单项 60s 超时」，这两条必然被卡断、pytest 拿不到 summary
  ⇒ 归档只能记「取数丢失（U）」。**任何批量跑本文件的分片器，单项超时须 ≥120s**。
"""
import os
import shutil
import subprocess

import pytest

# ★493.188验收补：collect 期不依赖 PATH 里有 git。
#   根因实测 12-02：pre-commit hook 由 sh（MSYS）执行，其 PATH 不含 Windows Git cmd，
#   本文件模块级 `subprocess.check_output(["git", ...])` 会在 pytest collect 期抛
#   FileNotFoundError[WinError 2]，导致全量 collect 门禁 FAIL（与业务改动无关）。
_GIT = shutil.which("git")
if _GIT:
    ROOT = subprocess.check_output(
        [_GIT, "rev-parse", "--show-toplevel"], text=True
    ).strip()
else:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, ".git", "hooks", "pre-commit")

DOCS_PROBE = os.path.join(ROOT, "docs", "_probe_docs_m162.md")
PY_PROBE = os.path.join(ROOT, "tests", "_probe_py_m162.py")


def _write(path, content):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)


def _run_hook():
    """运行已安装 pre-commit hook，返回 (returncode, combined_output)。"""
    proc = subprocess.run(
        ["sh", HOOK],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return proc.returncode, proc.stdout


@pytest.fixture
def probes():
    created = []
    try:
        yield created
    finally:
        # 复位并删除本测试创建的所有探针
        for p in created:
            subprocess.run(
                ["git", "reset", "-q", "--", os.path.relpath(p, ROOT)],
                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if os.path.exists(p):
                os.remove(p)


def test_docs_only_skips_code_gates(probes):
    """纯文档提交：跳过代码/collect 门禁，退出 0，且打印分级提示。"""
    _write(DOCS_PROBE, "# 刀13 探针（文档专用）\n")
    probes.append(DOCS_PROBE)
    subprocess.run(["git", "add", "--", os.path.relpath(DOCS_PROBE, ROOT)],
                   cwd=ROOT, check=True)
    rc, out = _run_hook()
    assert rc == 0, f"纯文档提交应退出 0，实际 {rc}\n{out}"
    assert "GATE_PATH_SPLIT：仅文档路径" in out, f"应打印文档路径跳过提示\n{out}"


def test_py_commit_runs_full_gates(probes):
    """含 1 个 .py 提交：仍跑完整门禁（含 5 静态门并发），退出 0。"""
    _write(PY_PROBE,
           "def test_probe_speed_placeholder():\n"
           "    \"\"\"刀13 提速探针（提交后即删）。\"\"\"\n"
           "    assert True\n")
    probes.append(PY_PROBE)
    subprocess.run(["git", "add", "--", os.path.relpath(PY_PROBE, ROOT)],
                   cwd=ROOT, check=True)
    rc, out = _run_hook()
    assert rc == 0, f"含 .py 提交应退出 0，实际 {rc}\n{out}"
    assert "GATE_PARALLEL：5 静态门并发执行" in out, f"应打印静态门并发提示\n{out}"


def test_mixed_runs_full_gates(probes):
    """文档 + .py 混合提交：按就严跑全套，退出 0。"""
    _write(DOCS_PROBE, "# 刀13 混合探针（文档）\n")
    _write(PY_PROBE,
           "def test_probe_speed_placeholder_mixed():\n"
           "    assert True\n")
    probes.append(DOCS_PROBE)
    probes.append(PY_PROBE)
    subprocess.run(["git", "add", "--",
                    os.path.relpath(DOCS_PROBE, ROOT),
                    os.path.relpath(PY_PROBE, ROOT)],
                   cwd=ROOT, check=True)
    rc, out = _run_hook()
    assert rc == 0, f"混合提交应退出 0，实际 {rc}\n{out}"
    assert "GATE_PARALLEL：5 静态门并发执行" in out, f"混合提交应跑全套\n{out}"
