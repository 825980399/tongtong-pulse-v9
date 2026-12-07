import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime

ROOT = r"D:\xinrenlei\tongtong-pulse-v9"
PY = r"D:\Program Files\Python314t\python3.14t.exe"
STATE_DIR = os.path.join(ROOT, "temp")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from nucleus._silent_except import silent_exc  # noqa: E402


def _state_path(tag):
    return os.path.join(STATE_DIR, f"r4c_{tag}.json")


def _load(tag):
    with open(_state_path(tag), "r", encoding="utf-8") as f:
        return json.load(f)


def _save(tag, data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(_state_path(tag), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _alive(pid):
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            text=True, encoding="mbcs", errors="ignore")
        return str(pid) in out and "python" in out.lower()
    except Exception as _e:
        silent_exc(_e, where="temp.r4c_control._alive", level="debug")
        return False


def _tail(path, n=30):
    try:
        with open(path, "rb") as f:
            data = f.read()
        text = data.decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-n:])
    except Exception as e:
        silent_exc(e, where="temp.r4c_control._tail", level="debug")
        return f"<tail failed: {e}>"


def cmd_start(args):
    if os.path.exists(_state_path(args.tag)):
        old = _load(args.tag)
        if _alive(int(old.get("pid", -1))):
            print(json.dumps({"ok": False, "error": "already_alive", "state": old}, ensure_ascii=False))
            return 2

    log_path = os.path.join(ROOT, "logs", "pulse.log")
    offset = os.path.getsize(log_path) if os.path.exists(log_path) else 0
    out_path = os.path.join(ROOT, "logs", f"r4c_{args.tag}.out.log")
    err_path = os.path.join(ROOT, "logs", f"r4c_{args.tag}.err.log")

    env = os.environ.copy()
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PIP_CACHE_DIR": r"D:\PythonEnv\pip-cache",
        "PLAYWRIGHT_BROWSERS_PATH": r"D:\PythonEnv\playwright",
        "TEMP": r"D:\PythonEnv\tmp",
        "TMP": r"D:\PythonEnv\tmp",
    })

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    creationflags = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP

    out_f = open(out_path, "ab", buffering=0)
    err_f = open(err_path, "ab", buffering=0)
    p = subprocess.Popen(
        [PY, "main.py"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=out_f,
        stderr=err_f,
        startupinfo=startupinfo,
        creationflags=creationflags,
    )
    state = {
        "tag": args.tag,
        "pid": p.pid,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "log_offset": offset,
        "out": out_path,
        "err": err_path,
    }
    _save(args.tag, state)
    print(json.dumps({"ok": True, "state": state}, ensure_ascii=False))


def cmd_status(args):
    st = _load(args.tag)
    pid = int(st["pid"])
    print(json.dumps({
        "ok": True,
        "pid": pid,
        "alive": _alive(pid),
        "started_at": st.get("started_at"),
        "out_tail": _tail(st["out"], 15),
        "err_tail": _tail(st["err"], 15),
    }, ensure_ascii=False, indent=2))


def cmd_wait_ready(args):
    st = _load(args.tag)
    pid = int(st["pid"])
    offset = int(st.get("log_offset", 0))
    log_path = os.path.join(ROOT, "logs", "pulse.log")
    deadline = time.time() + args.timeout
    buf = b""
    last_size = offset
    markers = ("startup=ready", "启动完成", "器官并行启动完成")
    while time.time() < deadline:
        if not _alive(pid):
            print(json.dumps({"ok": False, "error": "process_exited", "pid": pid,
                              "out_tail": _tail(st["out"], 20),
                              "err_tail": _tail(st["err"], 20)}, ensure_ascii=False, indent=2))
            return 3
        try:
            with open(log_path, "rb") as f:
                f.seek(offset)
                buf += f.read()
        except Exception as _e:
            silent_exc(_e, where="temp.r4c_control.wait_ready", level="debug")
        text = buf.decode("utf-8", errors="replace")
        hits = [ln for ln in text.splitlines() if any(m in ln for m in markers)]
        if hits:
            print(json.dumps({"ok": True, "pid": pid, "marker_lines": hits[-8:]},
                             ensure_ascii=False, indent=2))
            return 0
        time.sleep(2)
    print(json.dumps({"ok": False, "error": "timeout", "pid": pid,
                      "out_tail": _tail(st["out"], 20),
                      "err_tail": _tail(st["err"], 20)}, ensure_ascii=False, indent=2))
    return 4


def cmd_stop(args):
    st = _load(args.tag)
    pid = int(st["pid"])
    if not _alive(pid):
        print(json.dumps({"ok": True, "already_stopped": True, "pid": pid}, ensure_ascii=False))
        return 0
    # 首选：框架自带的 shutdown_request.json 优雅退出通道（每拍检测）
    shutdown_path = os.path.join(ROOT, "data", "shutdown_request.json")
    try:
        os.makedirs(os.path.dirname(shutdown_path), exist_ok=True)
        with open(shutdown_path, "w", encoding="utf-8") as f:
            json.dump({
                "requested_at": time.time(),
                "reason": "xingrui_r4c_verify",
                "requester": "xingrui",
                "consumed": False,
                "timeout": args.timeout,
            }, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"shutdown_request_write_failed:{e}", "pid": pid}, ensure_ascii=False))
        return 5
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        if not _alive(pid):
            try:
                os.remove(shutdown_path)
            except Exception as _e:
                silent_exc(_e, where="temp.r4c_control.stop_remove", level="debug")
            print(json.dumps({"ok": True, "stopped": True, "pid": pid, "method": "shutdown_request",
                              "out_tail": _tail(st["out"], 20),
                              "err_tail": _tail(st["err"], 20)}, ensure_ascii=False, indent=2))
            return 0
        time.sleep(2)
    print(json.dumps({"ok": False, "error": "shutdown_request_timeout", "pid": pid,
                      "out_tail": _tail(st["out"], 20),
                      "err_tail": _tail(st["err"], 20)}, ensure_ascii=False, indent=2))
    return 6


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start"); p.add_argument("--tag", required=True); p.set_defaults(func=cmd_start)
    p = sub.add_parser("status"); p.add_argument("--tag", required=True); p.set_defaults(func=cmd_status)
    p = sub.add_parser("wait-ready"); p.add_argument("--tag", required=True); p.add_argument("--timeout", type=int, default=180); p.set_defaults(func=cmd_wait_ready)
    p = sub.add_parser("stop"); p.add_argument("--tag", required=True); p.add_argument("--timeout", type=int, default=120); p.set_defaults(func=cmd_stop)
    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
