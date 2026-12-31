# -*- coding: utf-8 -*-
"""★335批刀6（小林拍板③）：进化费用预算熔断。

问题：T-进化费用追踪-1 只落了「估算开关」（`config.ENABLE_EVOLUTION_COST_ESTIMATE`
＋ 单价表），**没有预算、没有熔断** —— `llm_call_total=11980` 里进化占 48%
（5738 次），账能算出来，却没有任何机制在"花超了"时把进化动作按下来。

本模块只做三件事（**额度本身不由本批裁定**）：
  ① **记侧账**：把每次 LLM 调用的 `cost_estimate` 累进「日 / 周」两档；
  ② **判熔断**：日或周任一超限 ⇒ `tripped=True`；
  ③ **给开关**：`tripped` 时进化通道降级（只发现不修复 / 不派单）。

边界（任务书明令，写死在此处防止被"优化"掉）：
  * **熔断不影响只读巡检 / 心跳 / W1** —— 只拦"花钱的进化动作"；
  * 阈值**不自行定**：`config.EVOLUTION_BUDGET_DAILY_CNY` /
    `EVOLUTION_BUDGET_WEEKLY_CNY` 默认 `None` = **未配置 ⇒ 不熔断**。
    **绝不写 0** —— 0 会被读成"预算零元"，一上线就把进化全拦死；
  * 路径可注入（`path`）—— 隔离验证不得写生产账（铁律158）；
  * 侧账坏了只降级不抛：读不到就记 unavailable，**不填 0**、不阻断主流程。
"""
import json
import os
import time

from nucleus._silent_except import silent_exc
from nucleus.logger import get_module_logger
from nucleus.proc_gen import proc_gen_str as _m335_pg

_module_logger = get_module_logger("EvolutionBudget")

_M335_BUDGET_REL = os.path.join("data", "evolution", "evolution_budget.json")
_M335_BUDGET_VERSION = "335.1"

# ★493.470 A200 WP1：未定价占比告警（>80%，总调用>0）+ 同内容限频/聚合
_M49470_UNPRICED_RATIO_ALERT = 0.8
_M49470_UNPRICED_WARN_INTERVAL_S = 60.0
_M49470_UNPRICED_WARN_STATE: dict = {}


def _m49470_warn_unpriced(day_key: str, calls: int, calls_unpriced: int,
                          unpriced_models, path_key: str = "") -> bool:
    """★493.470 WP1：某日 calls_unpriced/calls > 80% 打 WARNING（同内容限频/聚合）。"""
    try:
        _ratio = (float(calls_unpriced) / float(calls)) if calls > 0 else 0.0
        if calls <= 0 or _ratio <= _M49470_UNPRICED_RATIO_ALERT:
            return False
        _key = f"{path_key}|{day_key}"
        _now = time.time()
        _st = _M49470_UNPRICED_WARN_STATE.get(_key)
        if _st is not None and (_now - float(_st.get("last_ts") or 0.0)) < _M49470_UNPRICED_WARN_INTERVAL_S:
            _st["suppressed"] = int(_st.get("suppressed") or 0) + 1
            return False
        _sup = int((_st or {}).get("suppressed") or 0)
        _models = unpriced_models if isinstance(unpriced_models, dict) else {}
        _top = sorted(_models.items(), key=lambda kv: (-int(kv[1] or 0), str(kv[0])))[:5]
        _top_txt = ",".join(f"{k}:{v}" for k, v in _top) if _top else "-"
        _module_logger.warning(
            "[493.470][WP1][UNPRICED] 未定价占比 %.1f%%（%d/%d > %.0f%%）"
            " day=%s models_top5=%s suppressed=%d proc_gen=%s",
            _ratio * 100.0, calls_unpriced, calls, _M49470_UNPRICED_RATIO_ALERT * 100.0,
            day_key, _top_txt, _sup, _m335_pg())
        _M49470_UNPRICED_WARN_STATE[_key] = {"last_ts": _now, "suppressed": 0,
                                             "last_ratio": round(_ratio, 4),
                                             "last_models": sorted(_models.keys())}
        return True
    except Exception as _e:
        silent_exc(_e, where="evolution_budget::_m49470_warn_unpriced", level="debug")
        return False


def m49470_unpriced_alert_stats() -> dict:
    """★493.470 WP1：未定价告警限频状态（只读拷贝，供测试/健康观测）。"""
    return {
        "threshold": _M49470_UNPRICED_RATIO_ALERT,
        "interval_s": _M49470_UNPRICED_WARN_INTERVAL_S,
        "states": {k: dict(v) for k, v in _M49470_UNPRICED_WARN_STATE.items()},
    }


def _m335_budget_path(path: str | None = None,
                      project_root: str | None = None) -> str:
    """侧账路径：注入优先 → project_root → 项目根默认。"""
    if path:
        return path
    _root = project_root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, _M335_BUDGET_REL)


def _m335_day_key(ts: float) -> str:
    return time.strftime("%Y%m%d", time.localtime(ts))


def _m335_week_key(ts: float) -> str:
    """ISO 周键（%G 是 ISO 年，%V 是 ISO 周号；跨年周不会错位到旧年）。"""
    return time.strftime("%G-W%V", time.localtime(ts))


def _m335_limits() -> dict:
    """读预算额度（`None` = 未配置 ⇒ 不熔断）。非法值按未配置处理并留痕。"""
    _day = None
    _week = None
    try:
        import config as _cfg
        _day = getattr(_cfg, "EVOLUTION_BUDGET_DAILY_CNY", None)
        _week = getattr(_cfg, "EVOLUTION_BUDGET_WEEKLY_CNY", None)
        _day_c = getattr(_cfg, "EVOLUTION_BUDGET_DAILY_CALLS", None)
        _week_c = getattr(_cfg, "EVOLUTION_BUDGET_WEEKLY_CALLS", None)
    except Exception as _e:
        silent_exc(_e, where="evolution_budget::_m335_limits", level="debug")
        _module_logger.warning("[335刀6][费用熔断] 配置读取失败（%s: %s）"
                               " ⇒ 按未配置处理（**不熔断**，不猜额度）",
                               type(_e).__name__, _e)
    def _num(v):
        if v is None:
            return None
        try:
            _f = float(v)
        except (TypeError, ValueError) as _e:
            silent_exc(_e, where="evolution_budget::_m335_limits.num",
                       level="debug")
            return None
        return _f if _f > 0 else None

    return {"day": _num(_day), "week": _num(_week),
            "day_calls": _num(_day_c), "week_calls": _num(_week_c)}


def load_budget(path: str | None = None,
                project_root: str | None = None) -> dict:
    """读侧账；缺失/损坏 ⇒ 空账（**不抛、不填 0 以外的假结构**）。"""
    _p = _m335_budget_path(path, project_root)
    _empty = {"version": _M335_BUDGET_VERSION, "updated_at": 0.0,
              "day": {"key": "", "used": 0.0, "calls": 0},
              "week": {"key": "", "used": 0.0, "calls": 0}}
    try:
        if not os.path.isfile(_p):
            return _empty
        with open(_p, encoding="utf-8") as _f:
            _d = json.load(_f)
    except (OSError, ValueError) as _e:
        silent_exc(_e, where="evolution_budget::load_budget", level="warning")
        _module_logger.warning("[335刀6][费用熔断] 侧账不可读 %s：%s: %s"
                               " ⇒ 本轮从空账起步（不覆盖原文件）",
                               _p, type(_e).__name__, _e)
        return _empty
    if not isinstance(_d, dict):
        return _empty
    for _k in ("day", "week"):
        if not isinstance(_d.get(_k), dict):
            _d[_k] = dict(_empty[_k])
    _d.setdefault("version", _M335_BUDGET_VERSION)
    _d.setdefault("updated_at", 0.0)
    return _d


def save_budget(data: dict, path: str | None = None,
                project_root: str | None = None) -> str:
    """原子写（tmp + os.replace）：半个 JSON 比不写更糟。

    ★493.472 WP6：ENABLE_M49470_OBS_ATOMIC 开时走 atomic_io（唯一 tmp+锁+replace 重试，
    账本类 fsync=True）；关时旧 .tmp335 路径逐字保留。
    """
    _p = _m335_budget_path(path, project_root)
    try:
        from nucleus.data.m49472_utils import switch_on as _m49472_on6
        if _m49472_on6("ENABLE_M49470_OBS_ATOMIC", True):
            from nucleus.data.atomic_io import atomic_write_json as _m49472_aw6
            _wr = _m49472_aw6(_p, data, indent=2, ensure_ascii=False,
                              fsync=True, explicit=True,
                              component="evolution_budget.save_budget")
            if not _wr.ok:
                raise OSError(str(_wr.error or "atomic_write_failed"))
            return _p
    except OSError:
        raise
    except Exception as _e_sw:
        silent_exc(_e_sw, where="evolution_budget::save_budget.switch", level="debug")
    _dir = os.path.dirname(os.path.abspath(_p))
    if not os.path.isdir(_dir):
        os.makedirs(_dir, exist_ok=True)
    _tmp = _p + ".tmp335"
    with open(_tmp, "w", encoding="utf-8") as _f:
        json.dump(data, _f, ensure_ascii=False, indent=2)
    # ★403刀4：Windows 上多进程同时写同一文件会撞 WinError 5（拒绝访问）——
    #   原来单次 os.replace，撞上就整笔预算写失败。改 3 次重试、间隔 100ms。
    _last_exc = None
    for _i in range(3):
        try:
            os.replace(_tmp, _p)
            _last_exc = None
            break
        except OSError as _e:
            _last_exc = _e
            if _i < 2:
                time.sleep(0.1)
            else:
                # ★493.161 刀2 批1-D：预算写回重试用尽仍失败（有副作用）⇒ warning
                silent_exc(_e, where="evolution_budget::save_budget.replace",
                           level="warning")
    if _last_exc is not None:
        # 保留 tmp 供取证（不删——删了现场就没了），异常交调用方
        raise _last_exc
    return _p


#: ★343刀5：三本分账（source 维度）——进化 / 对话 / 工具。
#   为什么按 origin 分：`call_recorder` 的 `origin` 是"这笔钱是谁花的"的**唯一**
#   显式字段（user_query=对话 / evolution_task=进化 / system_internal=工具类自检）。
#   改前只有日/周两档合计，回答不了"进化用了多少"。
#   ★与熔断的关系：熔断**只看"进化"这一本**（只拦花钱的进化动作，
#   不影响对话与只读巡检）——所以分账不是报表装饰，是熔断口径的前提。
_M343_BOOKS_VERSION = "343.1"
_M343_BOOKS = {"evolution": "evolution_task", "dialog": "user_query",
               "tool": "system_internal"}


def _m343_book_of(origin: str) -> str:
    """origin ⇒ 三本分账之一（未知 origin 记 `other`，不硬塞进工具本）。"""
    _o = str(origin or "")
    for _bk, _org in _M343_BOOKS.items():
        if _o == _org:
            return _bk
    if _o == "digestion":
        return "tool"      # 知识消化属后台任务（非进化、非对话），归工具本
    return "other"


def _m343_blank_coverage(day_key: str = "") -> dict:
    """coverage 空结构（**不填假数**：全 0 表示"还没统计"，由 calls 判别）。

    ★343刀3（任务书更新版）：核心字段是 `calls_unpriced`
      = `free_zero` + `unpriced`（0 单价 + 未定价，两类都"没有金额可记"）。
    `rate_paid` 与 `rate_known` 双口径：
      · `rate_paid`  = priced / calls        ← 现有熔断真正约束到的比例
      · `rate_known` = (priced+free_zero+no_tokens) / calls  ← 有单价键的比例
    两者之差就是"知道价但不计费"的那部分（免费档），**必须可见**。
    """
    return {"day_key": day_key, "calls": 0, "priced": 0, "free_zero": 0,
            "unpriced": 0, "no_model": 0, "no_tokens": 0, "table_missing": 0,
            "calls_unpriced": 0, "unpriced_models": {},
            "calls_unpriced_ratio": None, "calls_unpriced_alert": False,
            "unpriced_model_list": []}


def _m343_touch_books(d: dict, day_key: str, origin: str, amount) -> tuple:
    """把一次调用记进三本分账（`amount` 可为 0.0；**条数一律 +1**）。

    ★为什么金额允许缺、条数不许缺：熔断看金额，运营看条数。
      未定价渠道没有金额可累（不猜价），但它**确实发生了一次调用**——
      条数漏记会让"每本调用量"系统性偏低，进而让 coverage 的分母失真。
    """
    _book = _m343_book_of(origin) if origin else "other"
    _books = d.get("books")
    if not isinstance(_books, dict) or str(_books.get("day_key") or "") != day_key:
        _books = {"version": _M343_BOOKS_VERSION, "day_key": day_key,
                  "evolution": {"used": 0.0, "calls": 0},
                  "dialog": {"used": 0.0, "calls": 0},
                  "tool": {"used": 0.0, "calls": 0},
                  "other": {"used": 0.0, "calls": 0}}
    _b = _books.get(_book)
    if not isinstance(_b, dict):
        _b = {"used": 0.0, "calls": 0}
    _b["used"] = round(float(_b.get("used") or 0.0) + float(amount or 0.0), 6)
    _b["calls"] = int(_b.get("calls") or 0) + 1
    _books[_book] = _b
    _books["version"] = _M343_BOOKS_VERSION
    _books["day_key"] = day_key
    d["books"] = _books
    _module_logger.info(
        "[343分账] book=%s day_used=%.6f calls=%d origin=%s proc_gen=%s",
        _book, _b["used"], _b["calls"], origin or "-", _m335_pg())
    return _book, _b


def _m343_touch_coverage(d: dict, day_key: str, cost, basis: str, model: str,
                         path=None, project_root=None) -> dict:
    """更新侧账里的 `coverage`（只改内存 `d`，落盘由 record_cost 统一做）。

    口径（与 343刀3 同源）：`rate = (priced + free) / calls`
      —— **free 计入"有价"**：0.0 元是确定的花费，不是缺口。
    未定价渠道**不参与跳闸计算**（没有金额可累），但必须进这里，
    否则"熔断器读不到花费"这件事在账上永远看不见（缺口要可见）。
    """
    _cov = d.get("coverage")
    if not isinstance(_cov, dict) or str(_cov.get("day_key") or "") != day_key:
        _cov = _m343_blank_coverage(day_key)
    _cov["calls"] = int(_cov.get("calls") or 0) + 1
    _b = str(basis or "")
    _bump = {
        "priced": "priced", "no_tokens": "no_tokens", "free_zero": "free_zero",
        "unpriced": "unpriced", "no_model": "no_model",
        "table_missing": "table_missing",
    }.get(_b)
    if _bump is None:
        # basis 缺失（老调用方）⇒ 按 cost 是否可判补一次
        _bump = "priced" if cost is not None else "unpriced"
    _cov[_bump] = int(_cov.get(_bump) or 0) + 1
    if _m49478_gate_or_shadow():
        _bm = _cov.get("by_model")
        if not isinstance(_bm, dict):
            _bm = {}
        _bm[str(model or "<empty>")] = int(_bm.get(str(model or "<empty>")) or 0) + 1
        _cov["by_model"] = _bm
    # ★343刀3 核心口径：0 单价与未定价**都**进 calls_unpriced（计数不计费）
    if _bump in ("free_zero", "unpriced"):
        _cov["calls_unpriced"] = int(_cov.get("calls_unpriced") or 0) + 1
        _um = _cov.get("unpriced_models")
        if not isinstance(_um, dict):
            _um = {}
        _mid = str(model or "<empty>")
        _um[_mid] = int(_um.get(_mid) or 0) + 1
        _cov["unpriced_models"] = _um
        _n_now = int(_um[_mid])
        # 留痕：首次 + 每 100 次一条（避免每拍刷屏，但计数始终在涨）
        if _n_now == 1 or _n_now % 100 == 0:
            _tag = "0单价" if _bump == "free_zero" else "未定价"
            _module_logger.warning(
                "[343单价] 未定价: %s 计数=%d 档=%s（0 单价/未定价 ⇒ 不计费、"
                "不进跳闸金额；须看 calls_unpriced/全量口径） proc_gen=%s",
                _mid, _n_now, _tag, _m335_pg())
    _n = int(_cov["calls"])
    _cov["rate_paid"] = round(int(_cov["priced"]) / _n, 4) if _n else None
    _cov["rate_known"] = round(
        (int(_cov["priced"]) + int(_cov["free_zero"]) + int(_cov["no_tokens"])) / _n,
        4) if _n else None
    # 兼容旧键（342/343 早版报表读 `rate`）：语义 = 有金额覆盖率
    _cov["rate"] = _cov["rate_paid"]
    # ★493.470 WP1：未定价占比/告警以 additive 字段暴露（不改 calls_unpriced 口径）
    _m49470_um = _cov.get("unpriced_models")
    if not isinstance(_m49470_um, dict):
        _m49470_um = {}
    _m49470_unp = int(_cov.get("calls_unpriced") or 0)
    _m49470_ratio = round(_m49470_unp / _n, 4) if _n > 0 else None
    _m49470_alert = bool(_n > 0 and (_m49470_unp / _n) > _M49470_UNPRICED_RATIO_ALERT)
    _cov["calls_unpriced_ratio"] = _m49470_ratio
    _cov["calls_unpriced_alert"] = _m49470_alert
    _cov["unpriced_model_list"] = sorted(_m49470_um.keys())
    if _m49470_alert:
        _m49470_warn_unpriced(day_key, _n, _m49470_unp, _m49470_um, str(path or ""))
    d["coverage"] = _cov
    return _cov


def record_cost(cost, ts: float | None = None, path: str | None = None,
                project_root: str | None = None, *, model: str = "",
                basis: str = "", origin: str = "") -> dict:
    """★493.472 WP6：并发 day/week 更新在路径锁内读-改-写（防丢更新）。"""
    try:
        from nucleus.data.m49472_utils import switch_on as _m49472_on7
        if _m49472_on7("ENABLE_M49470_OBS_ATOMIC", True):
            from nucleus.data.atomic_io import lock_for as _m49472_lf7
            _bp = _m335_budget_path(path, project_root)
            os.makedirs(os.path.dirname(os.path.abspath(_bp)) or ".", exist_ok=True)
            with _m49472_lf7(_bp):
                return _m49472_record_cost_locked(
                    cost, ts, path, project_root, model=model, basis=basis,
                    origin=origin)
    except Exception as _e_lk:
        silent_exc(_e_lk, where="evolution_budget::record_cost.lock", level="warning")
        return {"ok": False,
                "reason": ("lock_timeout" if type(_e_lk).__name__ == "LockTimeoutError"
                           else f"lock_failed:{type(_e_lk).__name__}")}
    return _m49472_record_cost_locked(
        cost, ts, path, project_root, model=model, basis=basis, origin=origin)


def _m49472_record_cost_locked(cost, ts: float | None = None,
                               path: str | None = None,
                               project_root: str | None = None, *, model: str = "",
                               basis: str = "", origin: str = "") -> dict:
    """把一次调用费用累进日/周两档（`cost` 为 None ⇒ **不累金额，但记缺口**）。

    ★343刀3：`cost is None` 不再"直接返回"——那样侧账只看得见金额、看不见
    **为什么没金额**。现在无论有没有价都先记一条 coverage（按 basis 分档）：
      · `priced` / `free` ⇒ 累金额（free 的金额就是 0.0）
      · `unpriced`        ⇒ 不累 + 首次出现留痕 `[343单价] 未定价: <model>`
      · `no_model`        ⇒ 不累 + 计入 no_model（model 未透传）
      · `no_tokens`       ⇒ 不累 + 计入 no_tokens（有单价没用量）
    """
    if cost is None:
        # 缺口记账：金额累不了，但**为什么累不了**必须落盘（否则 coverage 永远空）
        _d0 = load_budget(path, project_root)
        _dk0 = _m335_day_key(float(ts if ts is not None else time.time()))
        _m49478_settle_prev(_d0, _dk0, path, project_root)
        try:
            _cov0 = _m343_touch_coverage(_d0, _dk0, None, basis, model,
                                         path, project_root)
            # ★343刀3：没钱可累也要进分账（条数不能漏，金额记 0.0）
            _m343_touch_books(_d0, _dk0, origin, 0.0)
            _m49478_note_day_calls(_d0, _dk0, _cov0)
            _d0["version"] = _M335_BUDGET_VERSION
            _d0["updated_at"] = float(ts if ts is not None else time.time())
            save_budget(_d0, path, project_root)
        except OSError as _e0:
            silent_exc(_e0, where="evolution_budget::record_cost.coverage",
                       level="warning")
            return {"ok": False, "reason": "cost_unavailable"}
        return {"ok": False, "reason": "cost_unavailable",
                "coverage": _cov0}
    try:
        _c = float(cost)
    except (TypeError, ValueError) as _e:
        silent_exc(_e, where="evolution_budget::record_cost.cast", level="debug")
        return {"ok": False, "reason": "cost_not_numeric"}
    _t = float(ts if ts is not None else time.time())
    _d = load_budget(path, project_root)
    _dk = _m335_day_key(_t)
    _wk = _m335_week_key(_t)
    _m49478_settle_prev(_d, _dk, path, project_root)
    # ★343刀5：三本分账（source 维度）——每本独立 used/calls，互不污染。
    #   结构：{"version": "343.1", "day_key": "...", "evolution": {...},
    #          "dialog": {...}, "tool": {...}, "other": {...}}
    _m343_touch_books(_d, _dk, origin, _c)
    # ★340刀7：日切/周切必须留痕。原实现是**静默重置** —— 钱花完了账自己归零，
    #   日志里一个字没有，读方无法区分「本期没花钱」与「本期花完了被切走」。
    _lim340 = _m335_limits()
    _old_day_key = str(_d["day"].get("key") or "")
    _old_day_used = float(_d["day"].get("used") or 0.0)
    _old_week_key = str(_d["week"].get("key") or "")
    _old_week_used = float(_d["week"].get("used") or 0.0)
    if _old_day_key != _dk:
        _d["day"] = {"key": _dk, "used": 0.0, "calls": 0}
        _module_logger.info(
            "[335刀6] 预算日切 used=%.4f limit=%s 上期=%s 上期used=%.4f proc_gen=%s",
            0.0, ("%.2f" % _lim340["day"]) if _lim340["day"] is not None else "None",
            _old_day_key or "-", _old_day_used, _m335_pg())
    if _old_week_key != _wk:
        _d["week"] = {"key": _wk, "used": 0.0, "calls": 0}
        _module_logger.info(
            "[335刀6] 预算周切 used=%.4f limit=%s 上期=%s 上期used=%.4f proc_gen=%s",
            0.0, ("%.2f" % _lim340["week"]) if _lim340["week"] is not None else "None",
            _old_week_key or "-", _old_week_used, _m335_pg())
    _cov = _m343_touch_coverage(_d, _dk, cost, basis, model, path, project_root)
    _m49478_note_day_calls(_d, _dk, _cov)
    _d["day"]["used"] = round(float(_d["day"].get("used") or 0.0) + _c, 6)
    _d["day"]["calls"] = int(_d["day"].get("calls") or 0) + 1
    _d["week"]["used"] = round(float(_d["week"].get("used") or 0.0) + _c, 6)
    _d["week"]["calls"] = int(_d["week"].get("calls") or 0) + 1
    _d["version"] = _M335_BUDGET_VERSION
    _d["updated_at"] = _t
    try:
        _p = save_budget(_d, path, project_root)
    except OSError as _e:
        silent_exc(_e, where="evolution_budget::record_cost.save", level="warning")
        _module_logger.warning("[335刀6][费用熔断] 侧账写失败 %s: %s"
                               " ⇒ 本轮费用只在内存（下次成功写盘时补齐）",
                               type(_e).__name__, _e)
        return {"ok": False, "reason": "write_failed", "cost": _c}
    return {"ok": True, "cost": _c, "day_used": _d["day"]["used"],
            "week_used": _d["week"]["used"], "path": _p}


def budget_state(now: float | None = None, path: str | None = None,
                 project_root: str | None = None) -> dict:
    """当前预算状态（**三态**：ok / tripped / unavailable，不填 0 冒充 ok）。

    `tripped=True` 的唯一条件：某档**已配置额度**且 `used >= limit`。
    额度未配置（None）⇒ 该档永不熔断（还没裁额度，本模块不替人裁）。
    """
    _t = float(now if now is not None else time.time())
    _lim = _m335_limits()
    _d = load_budget(path, project_root)
    _dk = _m335_day_key(_t)
    _wk = _m335_week_key(_t)
    _day_used = float(_d["day"].get("used") or 0.0) if str(
        _d["day"].get("key") or "") == _dk else 0.0
    _week_used = float(_d["week"].get("used") or 0.0) if str(
        _d["week"].get("key") or "") == _wk else 0.0
    _r = {"now": _t, "day_key": _dk, "week_key": _wk,
          "day_used": round(_day_used, 6), "week_used": round(_week_used, 6),
          "day_limit": _lim["day"], "week_limit": _lim["week"],
          "day_calls": int(_d["day"].get("calls") or 0),
          "week_calls": int(_d["week"].get("calls") or 0),
          "configured": bool(_lim["day"] is not None or _lim["week"] is not None),
          # ★343刀3：缺口可见 —— 覆盖率与未定价渠道随状态一起出，
          #   避免"熔断没跳"被读成"没花钱"（可能是压根没记上）。
          "cost_coverage": (_d.get("coverage") if isinstance(_d.get("coverage"), dict)
                            else _m343_blank_coverage()),
          "books": (_d.get("books") if isinstance(_d.get("books"), dict) else {}),
          # ★343刀3 跳闸双写：付费口径（金额）与全量口径（调用次数）各出两值。
          #   `tripped_*` 用 None 表示"该口径未配置额度 ⇒ 不可判"，
          #   绝不填 False（False 会被读成"判过了、没超"，铁律166）。
          "tripped": False, "tripped_paid": False, "tripped_all": None,
          "tripped_basis": "", "calls_paid": 0, "calls_all": 0,
          "calls_unpriced": 0,
          # ★493.470 WP1：未定价占比/告警/模型清单 additive 健康字段
          "calls_unpriced_ratio": None, "calls_unpriced_alert": False,
          "unpriced_models": {}, "unpriced_model_list": [],
          "reason": "", "state": "ok",
          "note": "额度未配置 ⇒ 不熔断（阈值由小林/星轨裁，本模块不代定）"}
    # ---- 量口径读数（全量：含免费/未定价调用；金额口径看不到这些）----
    _cov_d = _d.get("coverage") if isinstance(_d.get("coverage"), dict) else {}
    _cov_ok = str(_cov_d.get("day_key") or "") == _dk
    _calls_all = int(_cov_d.get("calls") or 0) if _cov_ok else 0
    _calls_unp = int(_cov_d.get("calls_unpriced") or 0) if _cov_ok else 0
    _calls_paid = int(_d["day"].get("calls") or 0) if str(
        _d["day"].get("key") or "") == _dk else 0
    _why = []
    _why_all = []
    if _lim["day"] is not None and _day_used >= _lim["day"]:
        _why.append("日预算超限（%.4f ≥ %.4f 元）" % (_day_used, _lim["day"]))
    if _lim["week"] is not None and _week_used >= _lim["week"]:
        _why.append("周预算超限（%.4f ≥ %.4f 元）" % (_week_used, _lim["week"]))
    if _lim["day_calls"] is not None and _calls_all >= _lim["day_calls"]:
        _why_all.append("日调用量超限（%d ≥ %d 次·全量口径）"
                        % (_calls_all, int(_lim["day_calls"])))
    if _lim["week_calls"] is not None and _calls_all >= _lim["week_calls"]:
        _why_all.append("周调用量超限（%d ≥ %d 次·全量口径）"
                        % (_calls_all, int(_lim["week_calls"])))
    _tripped_paid = bool(_why)
    _tripped_all = (None if (_lim["day_calls"] is None
                             and _lim["week_calls"] is None)
                    else bool(_why_all))
    _r.update({"tripped_paid": _tripped_paid, "tripped_all": _tripped_all,
               "calls_paid": _calls_paid, "calls_all": _calls_all,
               "calls_unpriced": _calls_unp})
    # ★493.470 WP1：占比/未定价模型列表以 additive 字段供健康指标/快照读取
    _m49470_ratio = (round(_calls_unp / _calls_all, 4)
                     if _calls_all > 0 else None)
    _m49470_alert = bool(_calls_all > 0
                         and (_calls_unp / _calls_all) > _M49470_UNPRICED_RATIO_ALERT)
    _m49470_um = (_cov_d.get("unpriced_models")
                  if (_cov_ok and isinstance(_cov_d.get("unpriced_models"), dict))
                  else {})
    _r.update({"calls_unpriced_ratio": _m49470_ratio,
               "calls_unpriced_alert": _m49470_alert,
               "unpriced_models": dict(_m49470_um),
               "unpriced_model_list": sorted(_m49470_um.keys())})
    _basis = []
    if _tripped_paid:
        _basis.append("paid")
    if _tripped_all is True:
        _basis.append("all")
    _r["tripped_basis"] = "+".join(_basis)
    if _basis:
        _r.update({"tripped": True, "state": "tripped",
                   "reason": "、".join(_why + _why_all)})
    elif _tripped_all is None and not _tripped_paid:
        _r["note"] = ("金额口径未超限；**量口径未配置额度 ⇒ 不可判**"
                      "（免费/未定价调用 %d 次不进金额账，见 cost_coverage）"
                      % _calls_unp)
    return _r


def is_tripped(now: float | None = None, path: str | None = None,
               project_root: str | None = None) -> bool:
    """熔断开关（**纯读**，给进化动作入口调用）。"""
    return bool(budget_state(now, path, project_root).get("tripped"))


def note_tripped(reason: str, where: str = "") -> None:
    """熔断留痕（固定一行、可 grep；带 proc_gen —— A-11）。"""
    _module_logger.warning(
        "[335刀6][费用熔断] %s ⇒ 进化通道降级：**只发现不修复 / 不派单**"
        "（只读巡检 / 心跳 / W1 不受影响）｜where=%s proc_gen=%s",
        reason or "预算超限", where or "-", _m335_pg())


# ===========================================================================
# ★493.478 D3/A200-WP2：调用前次数闸（影子优先，默认不拦）+ 影子观测/报表
# ===========================================================================
_M49478_SHADOW_SCHEMA = "evolution_call_gate_shadow_v1"
_M49478_CALL_GATE_SCHEMA = "evolution_call_gate_state_v1"
_M49478_GATE_ERROR_MEM = {"n": 0}
_M49478_TOOL_EXIT_OUTLETS = (
    {"path": "tools/ci/live_gold9_148.py", "bucket": "tool_exit", "counted_in_coverage": False},
    {"path": "tools/m49333_*", "bucket": "tool_exit", "counted_in_coverage": False},
    {"path": "tools/m49379_channel_smoke.py", "bucket": "tool_exit", "counted_in_coverage": False},
    {"path": "tools/m49380_channel_smoke.py", "bucket": "tool_exit", "counted_in_coverage": False},
    {"path": "tools/probe_free_channels.py", "bucket": "tool_exit", "counted_in_coverage": False},
)


def _m49478_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_cfg:" + str(name), level="debug")
        return default


def _m49478_gate_on() -> bool:
    try:
        return bool(_m49478_cfg("ENABLE_M49476_CALL_GATE", False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_gate_on", level="debug")
        return False


def _m49478_shadow_on() -> bool:
    try:
        return bool(_m49478_cfg("ENABLE_M49476_CALL_GATE_SHADOW", True))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_shadow_on", level="debug")
        return True


def _m49478_gate_or_shadow() -> bool:
    return bool(_m49478_gate_on() or _m49478_shadow_on())


def _m49478_day_limit() -> int:
    try:
        return int(_m49478_cfg("M49476_CALL_GATE_DAY_LIMIT", 500) or 500)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_day_limit", level="debug")
        return 500


def _m49478_week_limit() -> int:
    try:
        return int(_m49478_cfg("M49476_CALL_GATE_WEEK_LIMIT", 2000) or 2000)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_week_limit", level="debug")
        return 2000


def _m49478_in_test_env() -> bool:
    try:
        import sys as _sys
        return bool("pytest" in _sys.modules
                    or os.environ.get("PYTEST_CURRENT_TEST")
                    or os.environ.get("PULSE_TEST_MODE") not in (None, "", "0"))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_in_test_env", level="debug")
        return False


def _m49478_is_prod_data_path(_path: str) -> bool:
    try:
        _root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        _p = os.path.abspath(str(_path)).replace("\\", "/").lower()
        _r = _root.replace("\\", "/").lower() + "/data/"
        return _p.startswith(_r)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_is_prod_data_path", level="debug")
        return True


def tool_exit_buckets() -> list:
    """★493.478 D3a：工具/CI/探针出口清单（显式排除，不接闸、不计入 coverage.calls 全量分母）。"""
    return [dict(_x) for _x in _M49478_TOOL_EXIT_OUTLETS]


def _m49478_blank_call_gate(day_key: str = "") -> dict:
    return {"schema": _M49478_CALL_GATE_SCHEMA, "day_key": str(day_key or ""),
            "would_block": 0, "blocked_calls": 0, "gate_errors": 0, "days": {}}


def _m49478_day_agg(_d: dict, day_key: str) -> dict:
    _cg = _d.get("call_gate") if isinstance(_d.get("call_gate"), dict) else None
    if _cg is None:
        return {"calls": 0, "would_block": 0, "blocked_calls": 0}
    _days = _cg.get("days") if isinstance(_cg.get("days"), dict) else {}
    _it = _days.get(day_key) if isinstance(_days.get(day_key), dict) else {}
    return {"calls": int(_it.get("calls") or 0),
            "would_block": int(_it.get("would_block") or 0),
            "blocked_calls": int(_it.get("blocked_calls") or 0)}


def _m49478_note_day_calls(_d: dict, day_key: str, _cov: dict) -> None:
    """调用后记账（record_cost 内）：更新 call_gate.days[day].calls（仅闸/影子任一开时埋点）。"""
    try:
        if not _m49478_gate_or_shadow():
            return
        _cg = _d.get("call_gate")
        if not isinstance(_cg, dict):
            _cg = _m49478_blank_call_gate(day_key)
        if not isinstance(_cg.get("days"), dict):
            _cg["days"] = {}
        _day = _cg["days"].get(day_key)
        if not isinstance(_day, dict):
            _day = {"calls": 0, "would_block": 0, "blocked_calls": 0}
        _day["calls"] = int((_cov or {}).get("calls") or 0)
        _day.setdefault("would_block", 0)
        _day.setdefault("blocked_calls", 0)
        _cg["days"][day_key] = _day
        if str(_cg.get("day_key") or "") != day_key:
            _cg["day_key"] = day_key
            _cg.setdefault("would_block", 0)
            _cg.setdefault("blocked_calls", 0)
            _cg.setdefault("gate_errors", 0)
        _cg["days"] = dict(sorted(_cg["days"].items())[-14:])
        _d["call_gate"] = _cg
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_note_day_calls", level="debug")


def check_call_gate(model: str | None = None, *, path: str | None = None,
                    project_root: str | None = None,
                    now: float | None = None,
                    origin: str = "") -> dict:
    """★493.478 D3b：调用前次数闸（全量口径 coverage.calls vs 日/周阈值）。

    开关矩阵（出厂默认：总闸 False + SHADOW True）：
      * 总闸 False + shadow True ：不拦；超阈只记 would_block（影子观测）；
      * 总闸 False + shadow False：立即返回 disabled（零埋点零写盘，旧行为逐字）；
      * 总闸 True  + shadow False：超阈 allowed=False 拦截（blocked_calls 单列，不计入
        coverage.calls，不扣费；写 gate_blocked 日志 trace）；
      * 总闸 True  + shadow True ：影子优先不拦；超阈只记 would_block。
    闸自身异常：fail-open（allowed=True）+ gate_errors 计数 + WARNING。
    被拦/影子计数在路径锁内读-改-写（复用 atomic_io.lock_for），不丢账不双计。
    """
    _gate = _m49478_gate_on()
    _shadow = _m49478_shadow_on()
    _resp = {"allowed": True, "reason": "disabled", "would_block": False,
             "shadow": bool(_shadow), "gate_error": False}
    if not _gate and not _shadow:
        return _resp
    try:
        _now = float(now if now is not None else time.time())
        _dk = _m335_day_key(_now)
        _wk = _m335_week_key(_now)
        _dlim = max(0, int(_m49478_day_limit()))
        _wlim = max(0, int(_m49478_week_limit()))
        _bp = _m335_budget_path(path, project_root)
        _d = load_budget(path, project_root)
        _cov = _d.get("coverage") if isinstance(_d.get("coverage"), dict) else {}
        _cov_ok = str(_cov.get("day_key") or "") == _dk
        _day_calls = int(_cov.get("calls") or 0) if _cov_ok else 0
        _wkd = _d.get("week") if isinstance(_d.get("week"), dict) else {}
        _week_calls = int(_wkd.get("calls") or 0) if str(_wkd.get("key") or "") == _wk else 0
        _over_day = bool(_dlim > 0 and _day_calls >= _dlim)
        _over_week = bool(_wlim > 0 and _week_calls >= _wlim)
        _would = bool(_over_day or _over_week)
        _block = bool(_gate and not _shadow and _would)
        _why = "day_limit" if _over_day else ("week_limit" if _over_week else "ok")
        _reason = ("blocked:" + _why) if _block else (("would_block:" + _why) if _would else "ok")
        _resp.update({"allowed": not _block, "reason": _reason,
                      "would_block": _would, "shadow": bool(_shadow),
                      "day_key": _dk, "day_calls": _day_calls, "day_limit": _dlim,
                      "week_calls": _week_calls, "week_limit": _wlim,
                      "model": str(model or "")})
        if _would or _block:
            _prod_guard = (path is None and project_root is None
                           and _m49478_in_test_env() and _m49478_is_prod_data_path(_bp))
            if not _prod_guard:
                from nucleus.data.atomic_io import lock_for as _m49478_lf
                with _m49478_lf(_bp):
                    _d2 = load_budget(path, project_root)
                    _cg = _d2.get("call_gate")
                    if not isinstance(_cg, dict):
                        _cg = _m49478_blank_call_gate(_dk)
                    if not isinstance(_cg.get("days"), dict):
                        _cg["days"] = {}
                    if str(_cg.get("day_key") or "") != _dk:
                        _cg["day_key"] = _dk
                        _cg["would_block"] = 0
                        _cg["blocked_calls"] = 0
                        _cg["gate_errors"] = int(_cg.get("gate_errors") or 0)
                    _day = _cg["days"].get(_dk)
                    if not isinstance(_day, dict):
                        _day = {"calls": 0, "would_block": 0, "blocked_calls": 0}
                    _day.setdefault("calls", 0)
                    _day.setdefault("would_block", 0)
                    _day.setdefault("blocked_calls", 0)
                    if _block:
                        _cg["blocked_calls"] = int(_cg.get("blocked_calls") or 0) + 1
                        _day["blocked_calls"] = int(_day.get("blocked_calls") or 0) + 1
                    else:
                        _cg["would_block"] = int(_cg.get("would_block") or 0) + 1
                        _day["would_block"] = int(_day.get("would_block") or 0) + 1
                    _cg["days"][_dk] = _day
                    _cg["days"] = dict(sorted(_cg["days"].items())[-14:])
                    _d2["call_gate"] = _cg
                    _d2.setdefault("version", _M335_BUDGET_VERSION)
                    _d2["updated_at"] = _now
                    save_budget(_d2, path, project_root)
            if _block:
                _module_logger.warning(
                    "[493.478][D3b] gate_blocked model=%s day_key=%s week_key=%s "
                    "day_calls=%d day_limit=%d week_calls=%d week_limit=%d "
                    "reason=%s proc_gen=%s",
                    str(model or "")[:64], _dk, _wk, _day_calls, _dlim,
                    _week_calls, _wlim, _why, _m335_pg())
        return _resp
    except Exception as _e:  # noqa: BLE001
        try:
            _M49478_GATE_ERROR_MEM["n"] = int(_M49478_GATE_ERROR_MEM.get("n") or 0) + 1
        except Exception as _e2:  # noqa: BLE001
            silent_exc(_e2, where="evolution_budget::check_call_gate.err_mem", level="debug")
        silent_exc(_e, where="evolution_budget::check_call_gate", level="warning")
        _module_logger.warning(
            "[493.478][D3b] gate_error fail-open: model=%s err=%s proc_gen=%s",
            str(model or "")[:64], type(_e).__name__, _m335_pg())
        try:
            _bp_e = _m335_budget_path(path, project_root)
            _guard_e = (path is None and project_root is None
                        and _m49478_in_test_env() and _m49478_is_prod_data_path(_bp_e))
            if not _guard_e:
                from nucleus.data.atomic_io import lock_for as _m49478_lf2
                with _m49478_lf2(_bp_e):
                    _de = load_budget(path, project_root)
                    _cge = _de.get("call_gate")
                    if not isinstance(_cge, dict):
                        _cge = _m49478_blank_call_gate(_m335_day_key(time.time()))
                    _cge["gate_errors"] = int(_cge.get("gate_errors") or 0) + 1
                    _de["call_gate"] = _cge
                    _de.setdefault("version", _M335_BUDGET_VERSION)
                    save_budget(_de, path, project_root)
        except Exception as _e3:  # noqa: BLE001
            silent_exc(_e3, where="evolution_budget::check_call_gate.gate_error_record", level="debug")
        _resp.update({"allowed": True, "reason": "gate_error", "would_block": False,
                      "shadow": bool(_shadow), "gate_error": True})
        return _resp


def call_gate_stats(path: str | None = None,
                    project_root: str | None = None) -> dict:
    """只读：账本 call_gate 段 + 模块级 gate_errors 内存计数。"""
    _d = load_budget(path, project_root)
    _cg = _d.get("call_gate") if isinstance(_d.get("call_gate"), dict) else {}
    _out = dict(_cg) if _cg else {}
    _out.setdefault("would_block", 0)
    _out.setdefault("blocked_calls", 0)
    _out.setdefault("gate_errors", 0)
    _out.setdefault("days", {})
    _out["gate_errors_mem"] = int(_M49478_GATE_ERROR_MEM.get("n") or 0)
    return _out


def call_gate_shadow_path(day_key: str | None = None, *,
                          project_root: str | None = None) -> str:
    """影子报表路径：<root>/data/evolution/call_gate_shadow_<YYYYMMDD>.json。"""
    _day = str(day_key or _m335_day_key(time.time()))
    _root = project_root or os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(_root, "data", "evolution",
                        f"call_gate_shadow_{_day}.json")


def _m49478_p95(_vals: list):
    _xs = sorted(float(x) for x in _vals if isinstance(x, (int, float)))
    if not _xs:
        return None
    import math as _math
    _k = max(0, min(len(_xs) - 1, int(_math.ceil(0.95 * len(_xs))) - 1))
    return _xs[_k]


def build_call_gate_shadow_report(day_key: str | None = None, *,
                                  path: str | None = None,
                                  project_root: str | None = None,
                                  now: float | None = None,
                                  shadow_mode: bool | None = None) -> dict:
    """构造 evolution_call_gate_shadow_v1 影子报表（纯读，不写盘）。"""
    _now = float(now if now is not None else time.time())
    _day = str(day_key or _m335_day_key(_now))
    _d = load_budget(path, project_root)
    _cov = _d.get("coverage") if isinstance(_d.get("coverage"), dict) else {}
    _detail = bool(str(_cov.get("day_key") or "") == _day)
    _agg = _m49478_day_agg(_d, _day)
    _cg = _d.get("call_gate") if isinstance(_d.get("call_gate"), dict) else {}
    _cg_day = _cg.get("days") if isinstance(_cg.get("days"), dict) else {}
    if _detail:
        _calls = int(_cov.get("calls") or 0)
        _priced = int(_cov.get("priced") or 0)
        _unpriced = int(_cov.get("unpriced") or 0)
        _free_zero = int(_cov.get("free_zero") or 0)
        _no_model = int(_cov.get("no_model") or 0)
        _no_tokens = int(_cov.get("no_tokens") or 0)
        _table_missing = int(_cov.get("table_missing") or 0)
        _calls_unp = int(_cov.get("calls_unpriced") or 0)
        _ratio = _cov.get("calls_unpriced_ratio")
        _bm_raw = _cov.get("by_model") if isinstance(_cov.get("by_model"), dict) else {}
        _day_used = float(_d["day"].get("used") or 0.0) if isinstance(_d.get("day"), dict) else None
    else:
        _calls = int(_agg.get("calls") or 0)
        _priced = _unpriced = _free_zero = _no_model = None
        _no_tokens = _table_missing = _calls_unp = None
        _ratio = None
        _bm_raw = {}
        _day_used = None
    _by_model = []
    for _m, _n in sorted(_bm_raw.items(), key=lambda kv: (-int(kv[1] or 0), str(kv[0])))[:10]:
        _st = "unknown"
        try:
            from nucleus.llm.call_recorder import _m343_price_state as _ps
            _st = str((_ps(str(_m)) or {}).get("state") or "unknown")
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="evolution_budget::shadow_report.price_state", level="debug")
        _by_model.append({"model": str(_m), "calls": int(_n or 0), "state": _st})
    _days_calls = []
    for _dk7 in sorted(_cg_day.keys())[-7:]:
        _it7 = _cg_day.get(_dk7)
        if isinstance(_it7, dict) and int(_it7.get("calls") or 0) > 0:
            _days_calls.append(int(_it7.get("calls") or 0))
    _p95 = _m49478_p95(_days_calls) if len(_days_calls) >= 7 else None
    _dlim = _m49478_day_limit()
    _wlim = _m49478_week_limit()
    _lim = _m335_limits()
    _wb = int(_agg.get("would_block") or 0)
    _bc = int(_agg.get("blocked_calls") or 0)
    _ge = int((_cg.get("gate_errors") or 0) if isinstance(_cg, dict) else 0)
    _rep = {
        "schema_version": _M49478_SHADOW_SCHEMA,
        "day": _day,
        "interval": (f"{_day[:4]}-{_day[4:6]}-{_day[6:8]}T00:00:00+08:00/"
                     f"{_day[:4]}-{_day[4:6]}-{_day[6:8]}T23:59:59+08:00"),
        "coverage_calls": _calls,
        "priced": _priced,
        "unpriced": _unpriced,
        "free_zero": _free_zero,
        "no_model": _no_model,
        "no_tokens": _no_tokens,
        "table_missing": _table_missing,
        "calls_unpriced": _calls_unp,
        "calls_unpriced_ratio": _ratio,
        "unpriced_ratio": _ratio,
        "would_block": _wb,
        "blocked_calls": _bc,
        "gate_errors": _ge,
        "by_model": _by_model,
        "by_model_top10": _by_model,
        "day_used": _day_used,
        "day_used_cny": _day_used,
        "day_used_calls": _calls,
        "day_limit": _dlim,
        "week_limit": _wlim,
        "day_limit_cny": _lim.get("day"),
        "daily_budget_cny": _lim.get("day"),
        "weekly_budget_cny": _lim.get("week"),
        "daily_calls_gate": _dlim,
        "weekly_calls_gate": _wlim,
        "p95_daily_calls": _p95,
        "p95_daily_calls_7d": _p95,
        "shadow_mode": bool(_m49478_shadow_on() if shadow_mode is None else shadow_mode),
        "detail_available": bool(_detail),
        "gate_errors_mem": int(_M49478_GATE_ERROR_MEM.get("n") or 0),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(_now)),
    }
    return _rep


def write_call_gate_shadow_report(day_key: str | None = None, *,
                                  path: str | None = None,
                                  project_root: str | None = None,
                                  out_path: str | None = None,
                                  now: float | None = None) -> str | None:
    """生成并原子写影子报表（同日幂等覆盖；失败保留旧文件返回 None）。"""
    try:
        _now = float(now if now is not None else time.time())
        _day = str(day_key or _m335_day_key(_now))
        if out_path:
            _out = str(out_path)
        elif project_root:
            _out = call_gate_shadow_path(_day, project_root=project_root)
        elif path:
            _out = os.path.join(os.path.dirname(os.path.abspath(path)),
                                f"call_gate_shadow_{_day}.json")
        else:
            _out = call_gate_shadow_path(_day)
        _guard = (path is None and project_root is None and out_path is None
                  and _m49478_in_test_env() and _m49478_is_prod_data_path(_out))
        if _guard:
            return None
        _rep = build_call_gate_shadow_report(_day, path=path, project_root=project_root,
                                            now=_now)
        from nucleus.data.atomic_io import atomic_write_json as _m49478_awj
        _wr = _m49478_awj(_out, _rep, indent=2, ensure_ascii=False,
                          fsync=True, explicit=True,
                          component="evolution_budget.call_gate_shadow")
        if not getattr(_wr, "ok", False):
            _module_logger.warning(
                "[493.478][D3b] 影子报表写失败（保留旧文件）: day=%s err=%s proc_gen=%s",
                _day, getattr(_wr, "error", "unknown"), _m335_pg())
            return None
        return _out
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::write_call_gate_shadow_report", level="warning")
        return None


def _m49478_settle_prev(_d: dict, day_key: str, path: str | None = None,
                        project_root: str | None = None) -> None:
    """record_cost 日切前：为上一日生成影子报表（best-effort）。"""
    try:
        if not _m49478_gate_or_shadow():
            return
        _old = ""
        _cov = _d.get("coverage") if isinstance(_d.get("coverage"), dict) else {}
        if isinstance(_cov, dict) and _cov.get("day_key"):
            _old = str(_cov.get("day_key") or "")
        if not _old and isinstance(_d.get("day"), dict):
            _old = str(_d["day"].get("key") or "")
        if not _old or _old == day_key:
            return
        write_call_gate_shadow_report(_old, path=path, project_root=project_root)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="evolution_budget::_m49478_settle_prev", level="debug")
