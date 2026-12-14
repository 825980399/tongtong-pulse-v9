# -*- coding: utf-8 -*-
"""cw3 门禁 A 原型：推理核心文件「语义守恒」CI 门禁（文件作用域口径）。

设计目标（149批 T149-1-5 已证：拆分只改结构不改事件语义，故可硬门禁化）：
  - 锁定 try/except/emit/控制流 计数 与 emit priority 直方，防"顺手改逻辑"夹带在大重构提交里；
  - 与基准 JSON 比较，差异非 0 即红；
  - 允许受控变更：基准文件必须与代码同提交被修改，且带 delta_reason（误判豁免流程）。

用法：
  python cw3_consistency_gate.py --target worktree [--base HEAD] [--baseline FILE] [--update]
退出码：0=PASS / 2=FAIL(守恒量漂移) / 3=用法或解析错误
"""
import argparse
import ast
import collections
import datetime
import hashlib
import json
import os
import subprocess
import sys
import os as _os180
import sys as _sys180
_p = _os180.path.dirname(_os180.path.abspath(__file__))
while _p and not _os180.path.isfile(_os180.path.join(_p, "nucleus", "_silent_except.py")):
    _np = _os180.path.dirname(_p)
    if _np == _p:
        break
    _p = _np
if _p and _p not in _sys180.path:
    _sys180.path.insert(0, _p)
from nucleus._silent_except import silent_exc

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# 监控文件：精确路径 + 通配前缀（IW 拆分簇 pulse_inner_world_*.py，未来新增拆分自动纳入）
# 165批刀A4：164批B1 将情感增强/回答润色簇拆出 pulse_inner_world_emotion_aug.py，
# 原 WATCH 仅锁定主文件，拆分文件改动无法触发 cw3 语义守恒门禁 → 改为前缀通配。
WATCH = [
    'organs/brain/PulseInnerWorld.py',          # 主文件（精确）
    'organs/brain/pulse_inner_world_*',         # IW 拆分簇（通配，磁盘列表 / git ls-tree 展开）
]
METRICS = ['try', 'except', 'except_pass', 'if', 'for', 'while', 'return', 'raise', 'await',
           'emit_calls', 'methods']


def _expand_watch(root, rev):
    """将 WATCH 中的通配项展开为实际文件路径（精确项原样保留）。

    通配项（含 * 或尾斜杠）：worktree 用目录列表前缀匹配 .py；
    git 版本用 ls-tree 前缀匹配。"""
    _res = []
    for _p in WATCH:
        if '*' in _p or _p.endswith('/'):
            if rev in ('WORKTREE', 'worktree'):
                _d, _star = (_p.rsplit('/', 1) if '/' in _p else ('', _p))
                _prefix = _star.split('*', 1)[0]
                _dir = os.path.join(root, _d) if _d else root
                if os.path.isdir(_dir):
                    for _fn in sorted(os.listdir(_dir)):
                        if _fn.startswith(_prefix) and _fn.endswith('.py'):
                            _full = os.path.join(_dir, _fn)
                            if os.path.isfile(_full):
                                _res.append((_d + '/' + _fn) if _d else _fn)
            else:
                _r = subprocess.run(['git', 'ls-tree', '-r', '--name-only', rev],
                                    cwd=root, capture_output=True, text=True)
                if _r.returncode == 0:
                    for _line in _r.stdout.splitlines():
                        _base = _p.split('*', 1)[0].rstrip('/')
                        if _line.startswith(_base) and _line.endswith('.py'):
                            _res.append(_line)
        else:
            _res.append(_p)
    _seen = set(); _uniq = []
    for _p in _res:
        if _p not in _seen:
            _seen.add(_p); _uniq.append(_p)
    return _uniq

def read_blob(rev, path, root):
    if rev in ('WORKTREE', 'worktree'):
        return open(os.path.join(root, path), encoding='utf-8', errors='replace').read()
    r = subprocess.run(['git', 'show', f'{rev}:{path}'], cwd=root, capture_output=True)
    if r.returncode != 0:
        return None
    return r.stdout.decode('utf-8', errors='replace')


def metrics_of(src):
    tree = ast.parse(src)
    d = collections.Counter()
    pri = collections.Counter()
    ev = collections.Counter()
    for nd in ast.walk(tree):
        if isinstance(nd, ast.Try):
            d['try'] += 1
        elif isinstance(nd, ast.ExceptHandler):
            d['except'] += 1
            body = [x for x in nd.body
                    if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)
                            and isinstance(x.value.value, str))]
            if body and all(isinstance(x, ast.Pass) for x in body):
                d['except_pass'] += 1
        if isinstance(nd, ast.If):
            d['if'] += 1
        if isinstance(nd, ast.For):
            d['for'] += 1
        if isinstance(nd, ast.While):
            d['while'] += 1
        if isinstance(nd, ast.Return):
            d['return'] += 1
        if isinstance(nd, ast.Raise):
            d['raise'] += 1
        if isinstance(nd, ast.Await):
            d['await'] += 1
        if isinstance(nd, ast.FunctionDef):
            d['methods'] += 1
        if isinstance(nd, ast.Call):
            nm = getattr(nd.func, 'attr', None) or getattr(nd.func, 'id', None)
            if nm and 'emit' in nm:
                d['emit_calls'] += 1
                for kw in nd.keywords:
                    if kw.arg in ('priority',) and isinstance(kw.value, ast.Constant):
                        pri[str(kw.value.value)] += 1
                    if kw.arg == 'event' and isinstance(kw.value, ast.Constant):
                        ev[str(kw.value.value)] += 1
                if nd.args and isinstance(nd.args[0], ast.Constant) and isinstance(nd.args[0].value, str):
                    ev[nd.args[0].value] += 1
                for a in nd.args[1:]:
                    if isinstance(a, ast.Constant) and isinstance(a.value, int):
                        pri[f'pos-{a.value}'] += 1
    d['lines'] = len(src.splitlines())
    d['ast_sha256_12'] = hashlib.sha256(ast.dump(tree, annotate_fields=False).encode('utf-8')).hexdigest()[:12]
    return d, pri, ev


def collect(root, rev):
    out = {}
    for p in _expand_watch(root, rev):
        src = read_blob(rev, p, root)
        if src is None:
            return None
        d, pri, ev = metrics_of(src)
        out[p] = {'metrics': {k: d[k] for k in METRICS + ['lines', 'ast_sha256_12']},
                  'priority_hist': dict(sorted(pri.items())), 'event_hist': dict(sorted(ev.items()))}
    return out


def expected_delta_for(expected, path, metric):
    """★493.343 刀0(A60)：expected_delta 先按「文件路径→指标」查，再退回扁平「指标」。

    两种形式可共存；旧 baseline 扁平写法零回归。
    """
    if not isinstance(expected, dict):
        return None
    _p = str(path or "").replace("\\", "/")
    _per = expected.get(_p)
    if isinstance(_per, dict) and metric in _per:
        return _per[metric]
    _v = expected.get(metric)
    return _v if isinstance(_v, (int, float)) and not isinstance(_v, bool) else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=os.getcwd())
    ap.add_argument('--target', default='worktree')
    ap.add_argument('--base', default='HEAD')
    ap.add_argument('--baseline', default=None)
    ap.add_argument('--update', action='store_true', help='生成/刷新基准文件（仅在显式批准时）')
    a = ap.parse_args()
    bl = a.baseline or os.path.join(a.root, 'tools', 'ci', 'baselines', 'iw_consistency_baseline.json')

    cur = collect(a.root, a.target)
    if cur is None:
        print('CW3-A 用法错误：监控文件不可读')
        return 3
    if a.update or not os.path.exists(bl):
        _old = {}
        if os.path.exists(bl):
            try:
                _old = json.load(open(bl, encoding='utf-8-sig'))
            except Exception as _e180:
                silent_exc(_e180, where="tools/ci/cw3_consistency_gate.py::main.158", level="debug")
                _old = {}
        payload = {'schema': 'cw3-consistency/1', 'anchor_rev': a.base,
                   'anchor_sha': subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=a.root,
                                                capture_output=True, text=True).stdout.strip()[:40],
                   'observed_at': datetime.datetime.now().isoformat(timespec='seconds'),
                   'watch': WATCH, 'files': cur,
                   'delta_reason': _old.get('delta_reason', ''),
                   'expected_delta': _old.get('expected_delta', {})}
        os.makedirs(os.path.dirname(bl), exist_ok=True) if a.update else None
        if a.update:
            open(bl, 'w', encoding='utf-8', newline='\n').write(json.dumps(payload, ensure_ascii=False, indent=1))
            print(f'CW3-A 基准已写入 {bl}')
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0

    base = json.load(open(bl, encoding='utf-8-sig'))
    delta_reason = str(base.get('delta_reason', '')).strip()
    expected_delta = base.get('expected_delta') or {}
    watched = _expand_watch(a.root, a.target)
    fails = []
    for p in watched:
        b = base['files'].get(p)
        if b is None:
            fails.append(f'{p} 无基准（须先 --update）')
            continue
        for k in METRICS:                       # 硬门禁：11 个语义计数（lines / ast_sha 仅展示，不参与判定）
            bv, cv = b['metrics'].get(k, 0), cur[p]['metrics'].get(k, 0)
            if bv == cv:
                continue
            _delta = cv - bv
            # 精确白名单：仅当基准带 delta_reason（受控变更授权）且声明了本指标的预期增量时才放行
            _exp = (expected_delta_for(expected_delta, p, k)
                    if delta_reason else None)
            if _exp is not None and _delta == _exp:
                continue
            fails.append('{}: 指标 {} 基准 {} → 当前 {} (差 {:+d}{})'.format(
                p, k, bv, cv, _delta,
                f'，预期增量 {_exp} 不匹配' if _exp is not None else ''))
        for key, lbl in (('priority_hist', 'emit priority 直方'), ('event_hist', '事件名直方')):
            if b.get(key) != cur[p].get(key):
                bk, ck = b.get(key, {}), cur[p].get(key, {})
                diff = {x: (bk.get(x, 0), ck.get(x, 0)) for x in set(bk) | set(ck) if bk.get(x, 0) != ck.get(x, 0)}
                fails.append(f'{p}: {lbl} 漂移 {diff}')
    print('CW3-A 语义守恒门禁 @{}  target={}  基准锚={}({})'.format(datetime.datetime.now().strftime('%H:%M:%S'), a.target, base.get('anchor_rev'), base.get('anchor_sha', '')[:7]))
    if not fails:
        print('  [OK] 硬门禁指标全部一致（参考：行数 {} / AST 指纹 {}）'.format(cur[watched[0]]['metrics']['lines'], cur[watched[0]]['metrics']['ast_sha256_12']))
        return 0
    if not delta_reason:
        print(f'  [FAIL] {len(fails)} 项漂移且无 delta_reason（须与代码同提交更新 {os.path.relpath(bl, a.root)} 并填 delta_reason）')
        for f in fails[:12]:
            print('     - ' + f)
        return 2
    print(f'  [FAIL] {len(fails)} 项非预期漂移（expected_delta 未覆盖即视为夹带，须回退或补白名单）：')
    for f in fails[:12]:
        print('     - ' + f)
    print(f'  处方：① 若为误伤 ⇒ 在 {os.path.relpath(bl, a.root)} 的 expected_delta 补声明该增量；② 若为真漂移 ⇒ 回退该改动。')
    return 2


if __name__ == '__main__':
    sys.exit(main())
