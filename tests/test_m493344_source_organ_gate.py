# -*- coding: utf-8 -*-
import json, os, subprocess, sys, textwrap
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(tmp, name, code, wl=None):
    d = tmp / name
    d.mkdir()
    (d / "x.py").write_text(textwrap.dedent(code), encoding="utf-8")
    bl = tmp / f"{name}.json"
    bl.write_text(json.dumps({"whitelist": wl or []}), encoding="utf-8")
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools/ci/pulse_source_organ_gate.py"),
                           "--root", str(d), "--baseline", str(bl), "--fail-on-hit"],
                          capture_output=True, text=True)


def test_has_source_pass(tmp_path):
    r = _run(tmp_path, "ok", 'f.publish({"event_type":"x","source_organ":"胃"})')
    assert r.returncode == 0


def test_missing_source_fail(tmp_path):
    r = _run(tmp_path, "bad", 'f.publish({"event_type":"x"})')
    assert r.returncode == 2 and "新增=1" in r.stdout


def test_whitelist_pass(tmp_path):
    r = _run(tmp_path, "wl", 'f.publish({"event_type":"x"})',
             [{"file": "x.py", "line": 1}])
    assert r.returncode == 0


def test_emit_missing_kw_fail(tmp_path):
    r = _run(tmp_path, "emit", 'f.emit({"event_type":"x"})')
    assert r.returncode == 2
