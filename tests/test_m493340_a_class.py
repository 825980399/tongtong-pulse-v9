# -*- coding: utf-8 -*-
"""493.340 黑匣子/身份时序/口径基线离线证据。"""
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def test_j1_ctrl_close_handler_registered():
    s = _src("main.py")
    assert "SetConsoleCtrlHandler" in s
    assert "[终局] 收到" in s


def test_j2_startup_fingerprint_first():
    s = _src("main.py")
    i_main = s.index("def main():")
    i_fp = s.index("_m340_startup_fingerprint()", i_main)
    assert i_fp - i_main < 400


def test_j3_alive_file_every_10_beats():
    s = _src("organs/body/PulseHeart.py")
    assert "_m340_write_alive" in s and "% 10 == 0" in s
    assert "clean_exit" in s


def test_j4_register_rejects_missing_organ_name():
    s = _src("nucleus/field/InfoField.py")
    assert "[注册拒收]" in s and 'return ""' in s


def test_j5_inject_after_load_all():
    s = _src("main.py")
    assert s.index("framework.function_loader.load_all()") < s.index("framework._inject_default_user()")


def test_j6_chat_service_default_user():
    s = _src("functions/chat/chat_service.py")
    assert "PULSE_DEFAULT_USER" in s and "[ChatService] 身份切换" in s


def test_j7_print_ast_script_stable():
    r1 = subprocess.run(["python", os.path.join(ROOT, "tools/ci/count_print_ast.py"), "--json"],
                        cwd=ROOT, capture_output=True, text=True)
    r2 = subprocess.run(["python", os.path.join(ROOT, "tools/ci/count_print_ast.py"), "--json"],
                        cwd=ROOT, capture_output=True, text=True)
    assert r1.returncode == 0 and r1.stdout == r2.stdout


def test_j8_runtime_skip_is_pass():
    s = _src("tools/m404_layer_health_check.py")
    assert "_runtime_layers" in s and '"PARTIAL"' in s


def test_j10_print_count_down():
    import json
    # 收口前同口径 224；收口后应显著下降（当前 128）
    r = subprocess.run(["python", os.path.join(ROOT, "tools/ci/count_print_ast.py"), "--json"],
                       cwd=ROOT, capture_output=True, text=True)
    now = json.loads(r.stdout)
    assert now["total"] < 224
