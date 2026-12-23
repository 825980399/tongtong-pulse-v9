# -*- coding: utf-8 -*-
import ast, json, os, subprocess, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_a141_main_loop_top_level_touch():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.While) and isinstance(n.test, ast.UnaryOp):
            t = n.test
            if isinstance(t.op, ast.Not) and isinstance(t.operand, ast.Name) and t.operand.id == "exit_requested":
                for st in n.body:
                    if (isinstance(st, ast.Expr) and isinstance(st.value, ast.Call)
                            and isinstance(st.value.func, ast.Name) and st.value.func.id == "_fh350_touch"):
                        found.append(st.lineno)
    assert found, "主循环顶层缺少无条件 _fh350_touch()"


def test_a141_touch_suppresses_dump(tmp_path):
    script = tmp_path / "touch_probe.py"
    logp = tmp_path / "fh.log"
    script.write_text(
        f"import sys,time\nsys.path.insert(0, r'{ROOT}')\n"
        "from nucleus import faulthandler_watch as fw\n"
        f"assert fw.enable(r'{logp}', heartbeat_sec=2) is True\n"
        "t0=time.time()\nwhile time.time()-t0 < 5.0:\n    fw.touch(); time.sleep(0.2)\n",
        encoding="utf-8")
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=40)
    assert r.returncode == 0, r.stderr
    txt = logp.read_text(encoding="utf-8")
    assert "[A67] faulthandler 已启用" in txt and "心跳>2s 未动" not in txt


def _organ():
    from organs.brain import pulse_inner_world_support as SUP
    o = object.__new__(SUP.PulseInnerWorldSupportMixin)
    o._inference_trace = []
    o._max_trace = 50
    logs = []
    o._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    o._attribute_meaning = lambda *a, **k: None
    rec = []
    o._record_conversation = lambda *a, **k: rec.append((a, k))
    return o, logs, rec


BAD_Q, BAD_A = "你的胃怎么消化食物的？", "今天天气不错，适合出门散步。"


def test_a86_case_a_and_c_no_borrow_other(monkeypatch):
    import config
    from nucleus.observation import output_quality as oq
    monkeypatch.setattr(config, "CONVERSATION_POOL_DRY_RUN", False)
    oq.clear(); oq.record("other_cid", 0.95, "other")
    o, logs, rec = _organ()
    o._trace_inference(BAD_Q, BAD_A, "rule", 0.96, "小林", correlation_id="cur_cid")
    assert rec == []
    assert any("[493.344][入池闸]" in x and "src=local" in x for x in logs)
    assert any("本轮是否入池=False" in x for x in logs)
    # Case C 无 cid 不读 latest
    oq.clear(); oq.record("any_cid", 0.95, "x")
    o2, logs2, rec2 = _organ()
    o2._trace_inference(BAD_Q, BAD_A, "rule", 0.9, "小林")
    assert rec2 == []
    oq.clear()


def test_a86_case_b_same_cid_uses_own(monkeypatch):
    import config
    from nucleus.observation import output_quality as oq
    monkeypatch.setattr(config, "CONVERSATION_POOL_DRY_RUN", False)
    oq.clear(); oq.record("cur_cid", 0.95, "ok")
    o, logs, rec = _organ()
    o._trace_inference(BAD_Q, BAD_A, "rule", 0.96, "小林", correlation_id="cur_cid")
    assert len(rec) == 1
    assert any("本轮是否入池=True" in x for x in logs)
    oq.clear()


def _run_print(tmp_path, extra=""):
    (tmp_path / "nucleus").mkdir(exist_ok=True)
    (tmp_path / "nucleus" / "a.py").write_text(
        'print("x")\n# print("comment")\n_s = "print(\'str\')"\nimport sys\nsys.print("attr")\n'
        'if __name__ == "__main__":\n    print("z")\n' + extra, encoding="utf-8")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"total": 1, "per_file": {"nucleus/a.py": 1}}), encoding="utf-8")
    return base


def test_a51_print_check(tmp_path):
    base = _run_print(tmp_path)
    script = os.path.join(ROOT, "tools", "ci", "count_print_ast.py")
    r = subprocess.run([sys.executable, script, "--root", str(tmp_path), "--baseline", str(base), "--check"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "OK total=1 baseline=1" in r.stdout, (r.returncode, r.stdout, r.stderr)
    with open(tmp_path / "nucleus" / "a.py", "a", encoding="utf-8") as f:
        f.write('\nprint("w")\n')
    r2 = subprocess.run([sys.executable, script, "--root", str(tmp_path), "--baseline", str(base), "--check"],
                        capture_output=True, text=True, timeout=30)
    assert r2.returncode != 0 and "nucleus/a.py" in r2.stdout, (r2.returncode, r2.stdout)
    # 恢复
    (tmp_path / "nucleus" / "a.py").write_text(
        'print("x")\n# print("comment")\n_s = "print(\'str\')"\nimport sys\nsys.print("attr")\n'
        'if __name__ == "__main__":\n    print("z")\n', encoding="utf-8")
    r3 = subprocess.run([sys.executable, script, "--root", str(tmp_path), "--baseline", str(base), "--check"],
                        capture_output=True, text=True, timeout=30)
    assert r3.returncode == 0
    # 真仓库
    r4 = subprocess.run([sys.executable, script, "--check"], capture_output=True, text=True, timeout=120)
    assert r4.returncode == 0 and "OK total=" in r4.stdout, (r4.returncode, r4.stdout, r4.stderr)


def test_a51_reanchored_baseline_blocks_increment(tmp_path):
    """★493.426：基线重锚(113→114, web_chat 1→2)后 --check 仍能拦住新增 print（tmp 隔离树）。"""
    script = os.path.join(ROOT, "tools", "ci", "count_print_ast.py")
    real_base = os.path.join(ROOT, "tools", "ci", "baselines", "print_baseline_20261214.json")
    with open(real_base, encoding="utf-8") as _f:
        data = json.load(_f)
    assert data["total"] == 114, data.get("total")
    assert data["per_file"].get("functions/web_chat.py") == 2, data.get("per_file", {}).get("functions/web_chat.py")
    (tmp_path / "functions").mkdir()
    wc = tmp_path / "functions" / "web_chat.py"
    wc.write_text('print("a")\nprint("b")\n', encoding="utf-8")
    tmp_base = tmp_path / "print_baseline.json"
    tmp_base.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r1 = subprocess.run([sys.executable, script, "--root", str(tmp_path),
                         "--baseline", str(tmp_base), "--check"],
                        capture_output=True, text=True, timeout=30)
    assert r1.returncode == 0 and "OK total=2 baseline=114" in r1.stdout, (r1.returncode, r1.stdout, r1.stderr)
    with open(wc, "a", encoding="utf-8") as _f:
        _f.write('print("x")\n')
    r2 = subprocess.run([sys.executable, script, "--root", str(tmp_path),
                         "--baseline", str(tmp_base), "--check"],
                        capture_output=True, text=True, timeout=30)
    assert r2.returncode != 0 and "functions/web_chat.py: 当前 3 > 基线 2" in r2.stdout, (
        r2.returncode, r2.stdout, r2.stderr)
    wc.write_text('print("a")\nprint("b")\n', encoding="utf-8")
    r3 = subprocess.run([sys.executable, script, "--root", str(tmp_path),
                         "--baseline", str(tmp_base), "--check"],
                        capture_output=True, text=True, timeout=30)
    assert r3.returncode == 0 and "OK total=2 baseline=114" in r3.stdout, (r3.returncode, r3.stdout, r3.stderr)
