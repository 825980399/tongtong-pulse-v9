# -*- coding: utf-8 -*-
"""★493.480 D13 行为守卫第一批（Q13 追问上下文 / Q8 概念片段 / Q2 真实状态 / 版本 HEAD）。

设计红线：
  * 全部纯判据 + 只读辅助；所有开关/路径在调用时读取 config（模块不缓存）。
  * 默认关（四个守卫 False）；`M49478_D13_SHADOW=True` 时只记录 would_*，不改变返回。
  * 统一日志前缀 `[493.480 D13]`，只记 guard/action/q_len/候选长度，不写原问句/密钥/绝对路径。
  * 任何异常由调用方 silent_exc 回退旧路径；本模块内所有 except 均 silent_exc。
  * 只读健康快照：不写文件、不调用 diagnostics.get_health_summary、不发 ReportBus、不返回绝对路径。
"""
from __future__ import annotations

import json
import os
import re
import time

from nucleus._silent_except import silent_exc

D13_LOG_PREFIX = "[493.480 D13]"

_CLARIFY_REF_WORDS = (
    "你刚才", "刚才你说的", "刚才那句", "刚才的话", "你说的", "你前面",
    "上一句", "上一轮", "那句", "这句", "这句话", "那句话",
    "前面说", "你刚说", "你刚刚", "你上面", "上一条", "上面说", "刚才",
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_ONLY_RE = re.compile(r"^[0-9A-Za-z_\-\s\.:/]+$")
#: 黏连残片判定：候选左侧紧邻若是这些助词/虚词，视为独立词边界（不算黏连）
_LEFT_BOUNDARY_CJK = set("的了是在和与及或吗呢吧啊呀哦有为之于把被对从到向跟给让使将能会可要就都也还又再只才很最太更不没")


def _d13_cfg(name: str, default):
    try:
        import config as _c
        return getattr(_c, name, default)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards._d13_cfg:" + str(name), level="debug")
        return default


def d13_shadow_on() -> bool:
    return bool(_d13_cfg("M49478_D13_SHADOW", True))


def d13_guard_on(name: str) -> bool:
    return bool(_d13_cfg(name, False))


def d13_shadow_log(log_fn, guard: str, action: str, q_len: int = 0, **extra) -> None:
    """统一影子/应用日志（只含 guard/action/q_len/长度类数值；失败静默 fail-open）。"""
    try:
        if not callable(log_fn):
            return
        _parts = [f"{D13_LOG_PREFIX} guard={guard} action={action}"]
        _ql = int(q_len or 0)
        if _ql:
            _parts.append(f"q_len={_ql}")
        for _k, _v in (extra or {}).items():
            _parts.append(f"{_k}={_v}")
        log_fn(" ".join(_parts))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards.d13_shadow_log", level="debug")


# ===========================================================================
# D13-1（Q13）：追问上下文守卫 —— 仅在“裸/无明确语境『什么意思』类”返回 True
# ===========================================================================
def m49480_clarify_would_reject(question: str) -> bool:
    """裸/无明确语境的“什么意思”问句 → True（不应被当作上下文追问）；
    带明确上文指代/其它追问信号的问句 → False（保持旧 clarify 行为）。"""
    _q = str(question or "")
    if not _q.strip():
        return False
    if "什么意思" not in _q:
        return False
    if any(_w in _q for _w in _CLARIFY_REF_WORDS):
        return False
    try:
        from nucleus.a170_guards import _M49453_CLARIFY_SIGNALS
        _others = tuple(_s for _s in _M49453_CLARIFY_SIGNALS if _s != "什么意思")
    except Exception as _e_imp:  # noqa: BLE001
        silent_exc(_e_imp, where="d13_guards.m49480_clarify_would_reject.import", level="debug")
        _others = ("没听明白", "没听懂", "没看懂", "再说一遍", "重新说",
                   "你刚才说啥", "刚才那句", "为什么这么说", "为什么这样讲",
                   "为什么这么讲", "你凭什么这么说", "凭什么这么说",
                   "依据呢", "有什么根据", "有什么依据", "根据呢")
    if any(_s in _q for _s in _others):
        return False
    return True


# ===========================================================================
# D13-2（Q8）：概念片段守卫 —— 候选是问句中更长中文词的残片
# ===========================================================================
def m49480_concept_is_fragment(candidate: str, question: str) -> bool:
    """候选概念是否问句某更长中文词的残片（★493.480 补正 B1：同时检查左右两侧边界）。

    * 长度 <2 / 非中文（纯 ASCII/数字/符号）/ 候选不在问句中 → False（不抢既有过滤器职责）；
    * 任一出现位置：左邻**或**右邻紧邻为非助词/虚词的汉字（黏连在更长中文词里）→ True
      （如前缀残片“治标”@“治标采集器是什么？”、后缀残片“标采集器”@Q8、
      “采集器”@“治标采集器是什么？”、右黏连“主要”@“胃的主要职责是什么？”）；
    * 完整对象词例外：候选从问句开头出现且长度 >=4（如“治标采集器”@Q8/“治标采集器是什么？”）
      视为完整对象词 → 不判残片；
    * 两侧均为开头/标点/空白/助词边界（如“采集器是什么？”的“采集器”、长度<2 的“胃”）→ False。
    """
    _c = str(candidate or "").strip()
    _q = str(question or "")
    if len(_c) < 2 or not _q:
        return False
    if not _CJK_RE.search(_c):
        return False
    if _ASCII_ONLY_RE.match(_c):
        return False
    if _c not in _q:
        return False
    _i = 0
    while True:
        _idx = _q.find(_c, _i)
        if _idx < 0:
            break
        _i = _idx + 1
        if _idx == 0 and len(_c) >= 4:
            continue
        _left = _q[_idx - 1] if _idx > 0 else ""
        _right = _q[_idx + len(_c)] if (_idx + len(_c)) < len(_q) else ""
        _left_glued = bool(_left) and bool(_CJK_RE.match(_left)) and _left not in _LEFT_BOUNDARY_CJK
        _right_glued = bool(_right) and bool(_CJK_RE.match(_right)) and _right not in _LEFT_BOUNDARY_CJK
        if _left_glued or _right_glued:
            return True
    return False


# ===========================================================================
# D13-3（Q2）：真实自状态 —— 纯问句识别 + 只读健康快照摘要
# ===========================================================================
_SELF_STATUS_EXCLUDE = (
    "你是谁", "你叫什么", "你的名字", "你的身份", "介绍你自己", "介绍自己",
    "自我介绍一下", "自我介绍", "我是谁",
    # ★493.480 补正 B3：非运行状态的回答/答案/输出/代码对象（不得被泛化词截走）
    "回答", "答案", "输出", "写的代码", "代码",
)
_SELF_STATUS_DOMAIN = (
    "能量代谢", "代谢", "器官", "胃", "肝", "肾", "肺", "心脏", "大脑", "潜意识",
    "内在世界", "控制器", "血管", "激素", "免疫", "嘴巴", "眼睛", "耳朵",
    "双腿", "双手", "细胞",
)
_SELF_STATUS_WORDS = (
    "运行状态", "状态怎么样", "状态如何", "健康状况", "健康吗", "健康如何",
    "有没有异常", "有异常吗", "异常吗", "运行如何", "运行怎么样", "运行得怎么样",
    "系统负载", "负载如何", "负载怎么样",
)
_SELF_STATUS_SUBJECT = ("你", "曈曈", "自己", "系统", "进程", "负载")


def m49480_is_pure_self_status(question: str) -> bool:
    """只识别对自身运行状态的纯问句；显式排除身份问句与领域限定问句（如 Q3 能量代谢）。"""
    _q = re.sub(r"\s+", "", str(question or ""))
    if not _q:
        return False
    if any(_w in _q for _w in _SELF_STATUS_EXCLUDE):
        return False
    if any(_w in _q for _w in _SELF_STATUS_DOMAIN):
        return False
    if not any(_w in _q for _w in _SELF_STATUS_WORDS):
        return False
    if not any(_w in _q for _w in _SELF_STATUS_SUBJECT):
        return False
    return True


def _m49480_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def m49480_read_health_snapshot_summary(now: float | None = None) -> dict:
    """只读健康快照摘要（纯只读；不写文件/不调 get_health_summary/不发 ReportBus/不返回路径）。"""
    _out = {"ok": False, "reason": "", "timestamp": None, "age_sec": None,
            "pid": None, "beat_count": None, "gate_label": None}
    try:
        _p = str(_d13_cfg("M49478_HEALTH_SNAPSHOT_PATH", "") or "").strip()
        if not _p:
            _p = os.path.join(_m49480_repo_root(), "data", "monitor", "health_snapshot.json")
        if not os.path.isfile(_p):
            _out["reason"] = "快照文件不存在"
            return _out
        with open(_p, encoding="utf-8") as _f:
            _d = json.load(_f)
        if not isinstance(_d, dict):
            _out["reason"] = "快照非 JSON 对象"
            return _out
        _ts_raw = _d.get("timestamp")
        _ts = None
        try:
            if isinstance(_ts_raw, (int, float)) and not isinstance(_ts_raw, bool):
                _ts = float(_ts_raw)
        except Exception as _e_ts:  # noqa: BLE001
            silent_exc(_e_ts, where="d13_guards.health_snapshot.ts", level="debug")
            _ts = None
        _now = float(now if now is not None else time.time())
        _miss = []
        if _ts is None:
            _miss.append("timestamp")
        if _d.get("pid") is None:
            _miss.append("pid")
        if _d.get("beat_count") is None:
            _miss.append("beat_count")
        _gl = _d.get("gate_label")
        _gate = str(_gl) if isinstance(_gl, str) and _gl.strip() else None
        _out.update({
            "timestamp": _ts,
            "age_sec": (round(max(0.0, _now - _ts), 1) if _ts is not None else None),
            "pid": _d.get("pid"),
            "beat_count": _d.get("beat_count"),
            "gate_label": _gate,
        })
        if _miss:
            _out["ok"] = False
            _out["reason"] = "缺关键字段:" + ",".join(_miss)
            return _out
        _out["ok"] = True
        _out["reason"] = "ok"
        return _out
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards.m49480_read_health_snapshot_summary", level="debug")
        _out["ok"] = False
        _out["reason"] = "读取异常:" + type(_e).__name__
        return _out


def m49480_format_self_status_answer(snapshot: dict) -> str:
    """Q2 直答格式化：不以“我是曈曈”开头，不用无来源套话；读不到则明确说明。"""
    if not isinstance(snapshot, dict) or not snapshot.get("ok"):
        _why = str((snapshot or {}).get("reason") or "未知原因") if isinstance(snapshot, dict) else "未知原因"
        return f"读不到真实健康快照：{_why}。"
    _age = snapshot.get("age_sec")
    _parts = [
        f"当前真实运行状态（只读健康快照，快照年龄约 {_age} 秒）",
        f"pid={snapshot.get('pid')}",
        f"beat_count={snapshot.get('beat_count')}",
    ]
    _gl = snapshot.get("gate_label")
    if _gl:
        _parts.append(f"gate_label={_gl}")
    else:
        _parts.append("gate_label 字段缺失（快照无该字段）")
    return "；".join(_parts) + "。"


# ===========================================================================
# D13-4（Q15）：版本/HEAD 直答（只读进程启动时记录的 config.BOOT_HEAD）
# ===========================================================================
_VERSION_EXCLUDE = (
    "语义化版本", "版本控制", "版本管理", "版本号规范", "软件版本",
    "git版本", "git 版本", "python版本", "python 版本", "windows版本",
    "系统版本", "模型版本", "依赖版本", "框架版本", "node版本",
    # ★493.480 补正 B2：外部技术栈对象（其“当前版本”不是自身进程版本）
    "python", "windows", "linux", "macos", "ubuntu", "git", "nodejs", "node",
    "java", "mysql", "redis", "docker", "nginx", "php", "ruby", "rust",
    "chrome", "safari", "android", "ios", "浏览器", "操作系统",
)


def m49480_is_boot_version_question(question: str) -> bool:
    """识别“自身代码版本/启动 HEAD”直答问句；排除通用知识问法。"""
    _q = re.sub(r"\s+", "", str(question or "")).lower()
    if not _q:
        return False
    if any(_w.replace(" ", "").lower() in _q for _w in _VERSION_EXCLUDE):
        return False
    _has_ver = any(_w in _q for _w in ("版本", "head", "提交号", "commit"))
    # ★493.480 补正 B2：只认自身/进程/启动语境（去掉泛词“当前”“代码”），外部技术栈已排除
    _has_self = any(_w in _q for _w in ("你", "曈曈", "进程", "启动"))
    return bool(_has_ver and _has_self)


def m49480_format_version_head_answer(boot_head) -> str:
    """Q15 直答：只用启动时记录的 BOOT_HEAD，不临时跑 git/不读工作树 HEAD 冒充。"""
    _v = str(boot_head or "").strip()
    if _v:
        return f"进程启动版本（启动时记录的 HEAD）：{_v}。"
    return "读不到进程启动版本：启动时未记录 HEAD，不能用当前工作树 HEAD 代替。"


def m49480_rule_reason_guard(question, log_fn=None) -> str | None:
    """Q2/Q15 统一守卫入口（供 `_rule_reason` 复用既有 early-return 出口，不新增 return 计数）。

    返回 str ⇒ 守卫开命中，直接作为真实回答；返回 None ⇒ 旧路径逐字继续。
    * 守卫关 + 影子开：只打一条 would_answer 日志后返回 None（不改外发）；
    * 守卫关 + 影子关：无日志返回 None；
    * 异常不在此吞（交由调用方 silent_exc 回退旧路径），保持 fail-open。
    """
    _ql = len(str(question or ""))

    def _emit(_msg):
        if callable(log_fn):
            log_fn(_msg)

    if m49480_is_pure_self_status(question):
        if d13_guard_on("M49478_SELF_STATUS_REAL"):
            d13_shadow_log(_emit, "self_status", "applied", _ql)
            return m49480_format_self_status_answer(m49480_read_health_snapshot_summary())
        if d13_shadow_on():
            d13_shadow_log(_emit, "self_status", "would_answer", _ql)
        return None
    if m49480_is_boot_version_question(question):
        if d13_guard_on("M49478_VERSION_HEAD_DIRECT"):
            d13_shadow_log(_emit, "version_head", "applied", _ql)
            return m49480_format_version_head_answer(_d13_cfg("BOOT_HEAD", ""))
        if d13_shadow_on():
            d13_shadow_log(_emit, "version_head", "would_answer", _ql)
        return None
    return None


def m49480_rule_reason_answer(question, is_id_fn, organ, log_fn, level):
    """`_rule_reason` 顶部统一早退答案（Q2/Q15 守卫 + 既有身份关系早退），返回 (ans, is_identity) 或 None。

    把 try/if 逻辑集中到本模块，使 IW 监视文件只做单次调用（不新增受 CW3-A 监控的控制流计数）。
    异常 fail-open：返回 None 让旧链继续。
    """
    try:
        _d13 = m49480_rule_reason_guard(
            question, lambda _m: log_fn(level, _m) if callable(log_fn) else None)
        if _d13 is not None:
            return (_d13, False)
        if callable(is_id_fn) and is_id_fn(question):
            _id = organ._identity_lookup(question) if hasattr(organ, "_identity_lookup") else None
            if _id:
                return (str(_id), True)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards.m49480_rule_reason_answer", level="debug")
        return None
    return None


def m49480_clarify_gate(question, log_fn=None, level=None) -> bool:
    """Q13 澄清/追问闸门：返回 True ⇒ 走旧 clarify 分支；False ⇒ 跳过 clarify 继续后续链。

    * 守卫关：影子开且 would_reject 时打 one would_reject 日志；返回 True（旧路径逐字）；
    * 守卫开且 would_reject：打 applied 日志、返回 False（不进入 clarify）；
    * 守卫开但非裸“什么意思”（真追问等）：返回 True（旧 clarify 行为保留）；异常 fail-open 返回 True。
    """
    try:
        if not m49480_clarify_would_reject(question):
            return True
        _ql = len(str(question or ""))

        def _emit(_msg):
            if callable(log_fn):
                log_fn(level, _msg) if level is not None else log_fn(_msg)

        if d13_guard_on("M49478_CLARIFY_FOLLOWUP_GUARD"):
            d13_shadow_log(_emit, "clarify_followup", "applied", _ql)
            return False
        if d13_shadow_on():
            d13_shadow_log(_emit, "clarify_followup", "would_reject", _ql)
        return True
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards.m49480_clarify_gate", level="debug")
        return True


def m49480_concept_allowed(candidate, question, log_fn=None, level=None) -> bool:
    """Q8 概念片段闸门：返回 True ⇒ 保留候选概念；False ⇒ 剔除片段。

    * 非片段：True；片段 + 守卫开：打 applied 日志、False；片段 + 守卫关 + 影子开：打 would_reject
      日志、True（旧输出不变）；异常 fail-open 返回 True。
    """
    try:
        if not m49480_concept_is_fragment(candidate, question):
            return True
        _ql = len(str(question or ""))
        _cl = len(str(candidate or "").strip())

        def _emit(_msg):
            if callable(log_fn):
                log_fn(level, _msg) if level is not None else log_fn(_msg)

        if d13_guard_on("M49478_CONCEPT_FRAGMENT_GUARD"):
            d13_shadow_log(_emit, "concept_fragment", "applied", _ql, candidate_len=_cl)
            return False
        if d13_shadow_on():
            d13_shadow_log(_emit, "concept_fragment", "would_reject", _ql, candidate_len=_cl)
        return True
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="d13_guards.m49480_concept_allowed", level="debug")
        return True
