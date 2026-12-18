# -*- coding: utf-8 -*-
import json, os, subprocess, sys
from organs.body.PulseLiver import PulseLiver


def test_liver_source_counts_and_duplicate_entry_count():
    o = PulseLiver.__new__(PulseLiver)
    logs = []
    o._log = lambda lvl, msg, *a, **k: logs.append(str(msg))
    o.node_pool = None
    o._on_digest_knowledge({"content": "量子纠缠在测试环境下表现为确定性关联", "source_organ": "代码学习"})
    o._on_digest_knowledge({"content": "光合作用把光能转成化学能储存起来", "source_organ": "肺"})
    o._on_digest_knowledge({"content": "奥氏体不锈钢在低温下韧性良好", "source_organ": ""})
    assert o._m369_src_counts == {"代码学习": 1, "肺": 1, "(empty)": 1, "unknown": 1}
    assert any("来源=" in x for x in logs)
    # 同正文重复：入口计数 +1（代码学习 1→2），不重复建节点（node_pool None，吸收计数不增）
    ab = int(getattr(o, "_m343_absorbed", 0))
    o._on_digest_knowledge({"content": "量子纠缠在测试环境下表现为确定性关联", "source_organ": "代码学习"})
    assert o._m369_src_counts["代码学习"] == 2
    assert int(getattr(o, "_m343_absorbed", 0)) == ab


def test_spawn_child_does_not_enable_faulthandler(tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logp = tmp_path / "child_fh.log"
    script = tmp_path / "spawn_probe.py"
    script.write_text(
        "import json,multiprocessing,sys,threading\n"
        f"sys.path.insert(0, r'{root}')\n"
        "def child(q, logp):\n"
        "    from nucleus import faulthandler_watch as fw\n"
        "    r = fw.enable(logp)\n"
        "    q.put((r, [t.name for t in threading.enumerate()]))\n"
        "if __name__ == '__main__':\n"
        f"    logp = r'{str(logp)}'\n"
        "    ctx = multiprocessing.get_context('spawn')\n"
        "    q = ctx.Queue(); p = ctx.Process(target=child, args=(q, logp)); p.start()\n"
        "    r, names = q.get(timeout=30); p.join(10)\n"
        "    print(json.dumps({'ret': r, 'names': names}))\n",
        encoding="utf-8")
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["ret"] is False
    assert "faulthandler-hb" not in data["names"]
    if logp.exists():
        assert "[A67] faulthandler 已启用" not in logp.read_text(encoding="utf-8")
