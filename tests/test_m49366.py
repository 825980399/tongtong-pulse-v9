"""493.66 批 · WinError233 紧急热修（接班进程不挂 CONOUT$ + 裸 print safe 保护）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _src(rel: str) -> str:
    return open(os.path.join(_ROOT, rel), encoding="utf-8").read()


# ── 刀1：接班进程不再重绑 CONOUT$ ──

def test_m49366_knife1_no_stdout_rebind():
    _s = _src("main.py")
    # 不得再把 stdout/stderr 赋成 CONOUT$ 句柄
    assert "stdout = _con473" not in _s, "接班进程仍在重绑 stdout 到 CONOUT$"
    assert "stderr = _con473" not in _s, "接班进程仍在重绑 stderr 到 CONOUT$"
    # ★493.72 刀1：接线班进程「先验控制台归属（_m49372_console_is_own）再 open CONOUT$」，
    #   所以这里不能再断言「不打开 CONOUT$」，而是断言「打开前必须有归属判据」。
    assert "_m49372_console_is_own" in _s, "缺控制台归属判据（会重演 WinError 233）"
    _i_own = _s.find("_m49372_console_is_own()")
    _i_open = _s.find('open("CONOUT')
    assert _i_own != -1 and (_i_open == -1 or _i_own < _i_open), \
        "open(CONOUT$) 必须在归属判据之后"
    # 仍保留「非接班/非 Windows 直接 return」
    assert 'PULSE_SELF_RESTART_CHILD' in _s
    assert '!= "1"' in _s
    # 注释里写清取舍（文件横幅 → boot_crash.log）
    assert "boot_crash.log" in _s


# ── 刀2：config.py 4 处裸 print 已 safe ──

def test_m49366_knife2_config_safe_print():
    _s = _src("config.py")
    assert "def _m49366_safe_print" in _s
    # 4 处调用点
    assert _s.count("_m49366_safe_print(") >= 5, "应含定义 + 4 处调用"
    for _mark in ("watcher 线程启动中", "配置热重载监听已启动",
                  "配置热重载监听已停止", "watcher 启动耗时"):
        _i = _s.find(_mark)
        assert _i != -1, _mark
        _line_start = _s.rfind("\n", 0, _i) + 1
        _ctx = _s[max(0, _line_start - 80):_i + 40]   # 允许跨行写法（safe_print 在上一行）
        assert "_m49366_safe_print" in _ctx, f"{_mark} 未包 safe"


def test_m49366_knife2_safe_print_swallows(monkeypatch):
    import config
    # 把 print 换成会抛 OSError(WinError 233) 的桩，safe_print 必须不抛
    monkeypatch.setattr("builtins.print",
                        lambda *a, **k: (_ for _ in ()).throw(OSError(233, "pipe")))
    config._m49366_safe_print("[Config] test")   # 不抛即通过


# ── 刀3：main.py 启动期裸 print 已 safe ──

def test_m49366_knife3_main_safe_print():
    _s = _src("main.py")
    assert "def _m49366_safe_print" in _s
    # 横幅三段
    assert "_m49366_safe_print(f\"  {config.SYSTEM_NAME}" in _s
    # 其余点名处
    for _mark in ("[性能] orjson 可用", "[企业微信] 对话桥接器已启动",
                  "[Config] 热重载回调已注册"):
        _i = _s.find(_mark)
        assert _i != -1, _mark
        _line_start = _s.rfind("\n", 0, _i) + 1
        _ctx = _s[max(0, _line_start - 80):_i + 40]
        assert "_m49366_safe_print" in _ctx, f"{_mark} 未包 safe"
