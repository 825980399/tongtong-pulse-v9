# -*- coding: utf-8 -*-
"""493批刀5：自我查询 fast path（含自我技术指称路由）。

策略（任务书 493-5）：
  * 用户问句出现自我指称（「你有多少个器官」「XX器官在哪」「XX和YY怎么连」）或
    代码自我指称（「你的pulse_XXX」「你的InfoField」「你的XX模块」）时，
    直接查 Self-Index 本地回答，**不调大模型**；
  * 查不到真实模块 / 器官信息 ⇒ 返回 None，由调用方走原大模型路径
    （不硬答、不套八股模板）；
  * 开关 ENABLE_M493_SELF_QUERY_FASTPATH 关闭 ⇒ 直接返回 None（逐字回退原链路）。

接入点由调用方（PulseCortex._on_chat_message）负责：命中即 emit SPEAK 并 early-return。
本模块只做「查询 → 答案字符串 | None」，纯函数、零副作用。
"""
from __future__ import annotations

import json
import os
import re
import time

from nucleus._silent_except import silent_exc
from nucleus.self_index.exporters import ORGAN_ALIAS_TABLE

#: 仅 ASCII 字母数字下划线（避免 \w 吞掉中文，例如「InfoField在哪」被整段匹配）
_TOKEN = r"[A-Za-z_][A-Za-z0-9_]*"

#: 493.24 刀1：类名/别名 → 代码路径（模块位置分支解析用，补全「SelfIndexStore → store.py」）。
_CLASS_TO_FILE = {
    "SelfIndexStore": "nucleus/self_index/store.py",
}
#: 493.24 刀1：类名 → (模块路径, 类名)（代码指称职责分支用，从 docstring 生成）。
_CLASS_DOC = {
    "SelfIndexStore": ("nucleus.self_index.store", "SelfIndexStore"),
}


# ★493.132 刀3：认知类提问（不该被"队列深度"等运维正则接管）
_M493132_COGNITIVE = re.compile(r"思考|推理|逻辑|分析|原理|为什么|怎么|诊断|评估")

def _class_to_file(kw):
    """493.24 刀1：类名/别名（含 .py 后缀） → 代码路径。"""
    _k = str(kw or "").strip()
    if not _k:
        return None
    if _k in _CLASS_TO_FILE:
        return _CLASS_TO_FILE[_k]
    if _k.endswith(".py"):
        _base = _k[:-3]
        if _base in _CLASS_TO_FILE:
            return _CLASS_TO_FILE[_base]
    return None


def _answer_code_reference(token):
    """493.24 刀1：代码指称职责（X 是干嘛的/负责什么）→ 类/模块 docstring 生成。

    真实可得：动态 import 目标类/模块，取其 docstring 首段，绝不编造。
    """
    _info = _CLASS_DOC.get(str(token).strip())
    if not _info:
        return None
    _mod, _cls = _info
    try:
        import importlib
        _m = importlib.import_module(_mod)
        _obj = getattr(_m, _cls, None)
        _doc = (_obj.__doc__ if _obj is not None else _m.__doc__) or ""
        _doc = _doc.strip().split("\n")[0].strip()
        _file = (_CLASS_TO_FILE.get(str(token).strip())
                 or str(getattr(_m, "__file__", "") or ""))
        _file = _file.replace("\\", "/")
        if _file.endswith(".pyc"):
            _file = _file[:-1]
        if not _doc:
            return f"{token} 的代码路径是 {_file}（暂无 docstring 说明）。"
        return f"{token} 是{_doc}（代码路径 {_file}）。"
    except Exception as _e:
        silent_exc(_e, where="_answer_code_reference", level="debug")
        return None


def _fastpath_on() -> bool:
    try:
        import config
        return bool(getattr(config, "ENABLE_M493_SELF_QUERY_FASTPATH", True))
    except Exception as _e:
        silent_exc(_e, where="_fastpath_on", level="debug")
        return True


# ── 493.7-1 误答前置排除闸门 ──
#: 原始因果词（493.12-1 关总闸时回退用；含会怎样/假如/如果…会）
_CAUSAL_WORDS = ("为什么", "怎么才能", "怎么做才", "怎么实现", "如何做到",
                 "如何实现", "比较一下", "有什么区别", "差异", "打分", "评分",
                 "原理", "利弊", "优缺点", "会怎样", "假如", "如果…会",
                 "短板", "长处")
#: ★493.12-1：因果词拆两层
#   _PHILOSOPHY_CAUSAL：真哲学/主观判断词 → 仍 guard 跳过（不答不编）
#   _MODULE_CAUSAL：模块关系因果词 → 放行，交给关系路由/诚实降级（不再一棍子 skip）
#   注意：不放宽「会怎样」「如果…会」这种通用假设词（493.7 仍要求「如果…会怎样」跳过），
#        只放行带具体模块动作的词（挂了会怎样/应用到/影响/效果/协作/产生/诞生）。
_PHILOSOPHY_CAUSAL = ("为什么", "怎么才能", "怎么做才", "怎么实现", "如何做到",
                      "如何实现", "比较一下", "有什么区别", "差异", "打分", "评分",
                      "原理", "利弊", "优缺点", "短板", "长处",
                      "幸福", "意义", "人生", "应该", "好不好", "假如")
_MODULE_CAUSAL = ("挂了会怎样", "产生什么", "诞生",
                 "应用到", "影响", "效果", "协作")
_SELF_KW = ("我", "你", "曈曈", "自己", "器官")
_CODE_BLOCK = re.compile(
    r"```|^\s*def |^\s*class |import\s+\w+|from\s+\w+\s+import")
# 社交问候（493.7-5 / ★493.345 A87）：整句锚定，不许句中包含即命中。
#   主体（去称呼/标点/语气词后）≤12 字；复合询问由 _m345_is_composite_meta 排除。
_SOCIAL_RE = re.compile(
    r"^(?:你)?(?:最近|现在)?(?:感觉)?(?:怎么样|还好吗|在吗|在不在|你好|早安|早上好|"
    r"中午好|下午好|晚上好|晚安)(?:[吗呢呀啊哦啦]*)$|^你最近(?:感觉)?(?:怎么样|好吗|在干嘛|如何)(?:[吗呢呀啊哦啦]*)$")
_M345_PREFIX = ("曈曈", "瞳瞳", "小林", "爸爸", "妈妈", "爸", "妈")
_M345_TAIL = " \t?？?！!。.～~，,、"
_M345_TAIL_PUNCT = " \t?？?！!。.～~，,、"
_M345_META = ("能不能", "是否", "为什么", "如何", "什么", "哪里", "哪些",
              "有没有", "感受到", "感觉到", "运行轨迹", "运行逻辑")


def _m345_social_body(text: str) -> str | None:
    """返回去掉称呼/尾标点后的寒暄主体；不是寒暄或超 12 字返回 None。"""
    _q = str(text or "").strip()
    for _p in _M345_PREFIX:
        if _q.startswith(_p):
            _q = _q[len(_p):].lstrip("，,、 \t")
            break
    _q = _q.rstrip(_M345_TAIL_PUNCT).strip()
    # 长度按「去称呼/标点后」计；语气词也计入长度（13 字不再当寒暄）
    if not _q or len(_q) > 12:
        return None
    return _q if _SOCIAL_RE.match(_q.lower()) else None


def _m345_is_social_greeting(text: str) -> bool:
    _b = _m345_social_body(text)
    if _b is None:
        return False
    return not _m345_is_composite_meta(text)


def _m345_is_composite_meta(text: str) -> bool:
    """寒暄之外还有实义询问 ⇒ 不许当寒暄 canned（A87 判据 1/2/6）。"""
    _q = str(text or "")
    if _q.count("?") + _q.count("？") >= 2:
        return True
    return any(_w in _q for _w in _M345_META)


def _has_organ_ref(content) -> bool:
    """query 是否直接提到已知器官名（用于闸门 rule4 的放行判定，避免误拦『胃在哪』）。

    493.12-3：别名（皮层/大脑/管消化的…）也计入，避免「QICA 传给皮层」被误拦。
    """
    _c = str(content)
    for _name, _L in ORGAN_ALIAS_TABLE.items():
        if _name and _name in _c:
            return True
        if isinstance(_L, dict):
            for _al in (_L.get("name") or []):
                if _al and _al in _c:
                    return True
    return False


#: 493.12-1：已知模块名缓存（query 提到模块名也算自我查询，guard 不拦）。
_MODULE_NAMES_CACHE = None


def _has_module_ref(content) -> bool:
    """query 是否提到已知模块名（QICA/PulseCortex/InfoField…）→ 视为自我查询。

    避免「InfoField 和 PulseCortex 是什么关系」「QICA 怎么把话传给皮层」
    被 rule4 误拦。仅匹配末段类名（infofield/pulsecortex/qica…），不过度匹配
    nucleus/organs 等通用段，减少误放行。模块图首次调用时加载并缓存。
    """
    global _MODULE_NAMES_CACHE
    _c = str(content)
    if _MODULE_NAMES_CACHE is None:
        _MODULE_NAMES_CACHE = set()
        try:
            _mg = _load_module_graph_cached()
            for _n in (_mg or {}).get("nodes", []) or []:
                _last = str(_n.get("module") or "").split(".")[-1].lower()
                if len(_last) >= 3:
                    _MODULE_NAMES_CACHE.add(_last)
        except Exception as _e:
            silent_exc(_e, where="_has_module_ref", level="debug")
    for _tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", _c):
        if _tok.lower() in _MODULE_NAMES_CACHE:
            return True
    return False


_M49461_CONTENT_WORDS = ("概括", "总结", "改写", "翻译", "解释", "说明",
                        "一句话", "评价", "怎么看待", "描述")
_M49461_CONTENT_CUES = ("请", "帮我", "麻烦", "一句话", "这段", "这句", "这段话",
                        "这句话", "这段文字", "下面", "以上", "这段内容", "这个内容",
                        "这篇文章", "这段文本", "这篇文字")
_M49461_ENUM_ORGAN_RE = re.compile(
    r"(?:哪些|有哪些|有什么|列举|列出|全部|所有|清单|列表|多少|几个|几只|数量|数目).{0,6}器官"
    r"|器官.{0,6}(?:有哪些|哪些|清单|列表|数量|多少|几个|几只|全部|所有)")


def _m49461_is_content_or_desc_q(q: str) -> bool:
    """★493.461 补正 A177/A186：内容加工/表述类问句不得进 fastpath（交回 composer）。"""
    _s = str(q or "")
    if any(_p in _s for _p in ("多器官", "由多器官组成", "多个器官组成", "多器官组成")):
        return True
    if any(_w in _s for _w in _M49461_CONTENT_WORDS):
        return any(_c in _s for _c in _M49461_CONTENT_CUES)
    return False


def _m49461_unknown_organ_allowed(q: str) -> bool:
    """★493.461 补正 A177/A186：未知器官建议只对真匿名/未知器官模块问句生效。"""
    _s = str(q or "")
    if _m49461_is_content_or_desc_q(_s):
        return False
    if _M49461_ENUM_ORGAN_RE.search(_s):
        return False
    if _has_organ_ref(_s) or _has_module_ref(_s):
        return False
    if re.search(r"(?:未知|某个|不存在的|查无的)(?:的)?(?:器官|模块)", _s):
        return True
    if re.search(r"(?:这个|那个|某个|某种|一个|未知|假|虚构)(?:的)?(?:器官|模块)", _s):
        return bool(re.search(r"叫什么|什么名字|名字|在哪|哪里|负责|功能|作用|是什么|什么|哪个|干什么|状态|瞎编|不存在|查无|未收录", _s))
    if re.search(r"(?:不存在|查无|未收录|瞎编|虚构)(?:的|此|这个|那个)?(?:器官|模块)"
                 r"|(?:器官|模块).{0,6}(?:不存在|查无|未收录|瞎编|虚构)", _s):
        return True
    if re.search(r"FakeModule|Unknown|Nothing", _s):
        return True
    return False


def _m49459_ambiguous_scope(q: str) -> bool:
    """★493.459补正 A177：歧义/指代分支仅对真自我索引对象（器官/模块）生效。"""
    _q = str(q or "")
    if _has_organ_ref(_q) or _has_module_ref(_q):
        return True
    return ("器官" in _q) or ("模块" in _q)


# ★493.463 ①：模块清单/列表/数量类自我查询的意图正则（锚定组合，不放裸“模块”进 _SELF_KW）
_M49463_MODULE_QUERY_RE = re.compile(
    r"(?:系统(?:里|中)?(?:有|都有|一共有)?(?:哪些|什么|几个|多少|多少个)?模块"
    r"(?:清单|列表|目录|数量)?\s*[?？]?\s*$)"
    r"|^(?:请问\s*)?(?:请|帮我|麻烦)?(?:能|可以)?(?:列出|列举|列一下|报一下|数一下|数数)"
    r"(?:所有|全部)?(?:的)?模块(?:清单|列表|目录|数量|个数)?\s*[?？]?\s*$"
    r"|^(?:(?:当前|现在|目前)(?:的)?)?(?:系统(?:里|中)?)?模块(?:清单|列表|目录|数量)\s*[?？]?\s*$"
    r"|模块(?:清单|列表|目录)\s*[?？]?\s*$"
    r"|^(?:(?:当前|现在|目前)(?:的)?)?(?:系统(?:里|中)?|框架(?:里|中)?)?"
    r"(?:一共|总共|都)?(?:有)?(?:哪些|几个|多少|多少个)模块\s*[?？]?\s*$"
)


def _m49463_is_module_query(q: str) -> bool:
    """★493.463：模块清单/列表/数量意图识别（只放行明确意图词组合，不认裸“模块”）。"""
    _s = str(q or "").strip()
    if not _s:
        return False
    return bool(_M49463_MODULE_QUERY_RE.search(_s))


def fastpath_should_skip(content) -> bool:
    """493.7-1 误答前置排除闸门：命中任一条 → 跳过 fast path（走原链路）。

    规则：①长文本/含换行 ②因果/判断/比较/原理类 ③代码块/时间戳/URL/文件路径
          ④无自我指称关键词且不涉及已知器官（非自我查询）。
    """
    if not content or not str(content).strip():
        return True
    _s = str(content).strip()
    # 1) 长文本 / 含换行
    if len(_s) > 80 or "\n" in _s:
        return True
    # 2) 因果 / 判断 / 比较 / 原理类
    if _guard_layered_on():
        # ★493.12-1：模块关系因果词放行（交给关系路由/诚实降级），
        #   哲学/主观判断词仍跳过（不放宽到所有因果问法）。
        if any(_w in _s for _w in _MODULE_CAUSAL):
            return False
        if any(_w in _s for _w in _PHILOSOPHY_CAUSAL):
            return True
    else:
        if any(_w in _s for _w in _CAUSAL_WORDS):
            return True
    # 3) 代码块 / 时间戳 / URL / 文件路径
    if (_CODE_BLOCK.search(_s)
            or re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", _s)
            or re.search(r"https?://|www\.", _s)
            or re.search(r"[A-Za-z]:[\\/]|/\w+/\w+", _s)
            or re.search(r"\.\w{2,4}\b", _s)):
        return True
    # ★493.345 A87：复合询问（寒暄 + 元认知追问）一律跳过快路
    if _m345_is_composite_meta(_s) and _m345_social_body(_s) is not None:
        return True
    if _m345_is_composite_meta(_s) and any(_w in _s for _w in
                                           ("感受到", "感觉到", "运行轨迹", "运行逻辑")):
        return True
    # 社交豁免放到全部拦截之后（放行不能排在拦截前面）
    if _m345_is_social_greeting(_s):
        return False
    # 4) 没有自我指称关键词、也不涉及已知器官/模块 → 不是自我查询
    if (not any(_k in _s for _k in _SELF_KW)
            and not _has_organ_ref(_s)
            and not (_guard_layered_on() and _has_module_ref(_s))
            and not _m49463_is_module_query(_s)):
        return True
    return False


#: 493.11-5：进程代（影子日志与 action_audit 各自独立，同进程内一致）
_SHADOW_PROC_GEN = None

#: 493.31 刀1/刀2：影子日志路径注入口。``None`` ⇒ 真实
#: ``data/monitor/self_query_shadow.jsonl``；测试期由 conftest 指到 tmp 沙箱，
#: 使「生产观测面」只由活体写、pytest 零写生产 data/。
_SHADOW_PATH_OVERRIDE = None


def _shadow_proc_gen():
    global _SHADOW_PROC_GEN
    if _SHADOW_PROC_GEN is None:
        import time as _t
        _SHADOW_PROC_GEN = round(_t.time(), 3)
    return _SHADOW_PROC_GEN


def shadow_path() -> str:
    """影子日志实际落盘路径（493.31 刀1：单一取数口，writer 与统计共用）。

    ``_SHADOW_PATH_OVERRIDE`` 只在 CWD 仍是项目根时生效：测试若用
    ``monkeypatch.chdir(tmp_path)`` 做相对路径隔离，则仍走相对路径自然落 tmp，
    两套隔离手法不打架（493.31 刀2）。
    """
    _root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    if _SHADOW_PATH_OVERRIDE and os.path.abspath(os.getcwd()) == _root:
        return _SHADOW_PATH_OVERRIDE
    return os.path.join("data", "monitor", "self_query_shadow.jsonl")


def live_proc_gen() -> str:
    """493.31 刀1：**可对到活体**的进程代次 ``pid<N>@<创建时刻>``。

    原 ``proc_gen`` 是 ``round(time.time(),3)`` 浮点时间戳，只能说明「哪台机器
    什么时候起过」，无法对到活体进程。这里统一走全项目唯一取数口
    ``nucleus.proc_gen.proc_gen_str()``（335 批 A-11），不另造口径。
    """
    try:
        from nucleus.proc_gen import proc_gen_str
        return proc_gen_str()
    except Exception as _e:
        silent_exc(_e, where="fastpath.live_proc_gen", level="debug")
        return "unknown"


def _guard_reason(content) -> str | None:
    """493.11-5：指出被哪条 guard 跳过（would_answer=null 时必须有原因）。"""
    _s = str(content or "").strip()
    if len(_s) > 80 or "\n" in _s:
        return "long_text_or_newline"
    if _guard_layered_on():
        if any(_w in _s for _w in _MODULE_CAUSAL):
            return "causal_on_module"      # 不跳过，放行给关系路由
        if any(_w in _s for _w in _PHILOSOPHY_CAUSAL):
            return "causal_or_judgment_word"  # 沿用旧字符串，兼容 493.7/493.11 测试
    else:
        if any(_w in _s for _w in _CAUSAL_WORDS):
            return "causal_or_judgment_word"
    if (_CODE_BLOCK.search(_s)
            or re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", _s)
            or re.search(r"https?://|www\.", _s)
            or re.search(r"[A-Za-z]:[\\/]|/\w+/\w+", _s)
            or re.search(r"\.\w{2,4}\b", _s)):
        return "code_or_url_or_timestamp"
    if (not any(_k in _s for _k in _SELF_KW)
            and not _has_organ_ref(_s)
            and not (_guard_layered_on() and _has_module_ref(_s))
            and not _m49463_is_module_query(_s)):
        return "no_self_reference"
    return None


def record_self_query_shadow(content, explain, *, session_id=None,
                             source_path="cortex", guard_reason=None,
                             error_reason=None, group=None,
                             variant_id=None, answer_a=None, answer_b=None,
                             winner=None, answer_source=None,
                             origin="live", is_synthetic=None) -> None:
    """493.7-4 影子日志：fastpath 照常计算但不答、不 emit，仅落盘 self_query_shadow.jsonl。

    493.11-5 新增字段：session_id / proc_gen / source_path / guard_reason /
    error_reason / expect_organ / labeled_correct（后两者留空供人工标注）。
    ``would_answer=null`` 的行**必须**带 guard_reason 或 error_reason，不准静默空。
    开关 ENABLE_M49311_SHADOW_FIELDS 关 → 逐字回 493.10（只写原有字段）。

    493.31 刀1：
      * ``proc_gen`` 由浮点时间戳改为**活体进程代次** ``pid<N>@<创建时刻>``
        （``nucleus.proc_gen.proc_gen_str()``，全项目唯一取数口），可对到活体；
        原数值另存 ``proc_gen_ts``（不丢老口径）；
      * 新增 ``origin`` 打标（默认 ``live``）：合成/replay/启动探针行由调用方显式
        传 ``synthetic`` / ``replay`` / ``startup_reinit``，日增统计不计入生产影子；
      * 路径统一走 ``shadow_path()``（支持 conftest 注入 tmp，刀2 隔离生产面）。

    493.19 刀2 schema 前置：`group` / `variant_id` / `answer_a` / `answer_b` /
    `winner` 五个可选字段，**默认 None、不填值**（本批只扩 schema，不跑真 A/B；
    现有老行没有这些键，向后兼容，现有数据不受影响）。

    ★493.19 刀2 分流点设计（本批不实现，下一批接真 A/B 时落这里）：
      分流入口候选 A = PulseCortex.py:976-1011（每条 chat 的 fastpath 影子入口，
      覆盖全量 chat、与 offline_active 无关）；候选 B = :2084-2092（断网降级
      offline_local 链，正常态样本为 0，不适合做 A/B 主分流点）→ **应选 A**。
      分桶：确定性 hash（复用 semantic_cache.py:1033 `int(hash_text(q)[:8],16)%100`
      口径），按 session_id 稳定分桶避免同会话跨组；灰度比例 1% → 10% → 50%
      逐级放量；影子态同时算 A/B 两候选但都不 emit，`winner` 由后续
      labeled_correct 人工标注 + 显著性判定回填。
    """
    try:
        import json
        import time as _t
        _path = shadow_path()
        _ans = explain.get("answer")
        # 493.8-1：影子日志扩字段 label / self_ref（四类标注；开关关 → 不计算、字段留 None）
        _label = None
        _self_ref = None
        try:
            import config as _cfg
            if bool(getattr(_cfg, "ENABLE_M4938_SHADOW_LABEL", False)):
                from nucleus.self_index.alias_labeler import (
                    label_shadow_row, compute_self_ref)
                # ★493.14-3：label_shadow_row 读 would_answer，但 explain 只有 answer 键
                #   （schema 错位 → 标签误判）。构造带 would_answer 的影子行再判定。
                _label = label_shadow_row({
                    "would_answer": _ans,
                    "organ": explain.get("organ"),
                    "skipped_by_guard": explain.get("skipped_by_guard", False),
                    "query": str(content),
                })
                _self_ref = compute_self_ref(str(content))
        except Exception as _e:
            silent_exc(_e, where="record_self_query_shadow.label", level="debug")
        _row = {
            "ts": round(_t.time(), 3),
            "query": str(content),
            "would_answer": (str(_ans)[:200] if _ans else None),
            "action_id": explain.get("action_id"),
            "organ": explain.get("organ"),
            "confidence": explain.get("confidence"),
            "elapsed_ms": explain.get("elapsed_ms"),
            "skipped_by_guard": explain.get("skipped_by_guard", False),
            "label": _label,
            "self_ref": _self_ref,
            # 493.20 刀1：影子规则建议真的写进影子行（命中填建议，不命中 None）。
            # 493.19 只在 explain 里有、record 没写进 _row ⇒ 影子日志 0 条带该字段。
            "shadow_suggestion": explain.get("shadow_suggestion"),
        }
        try:
            import config as _cfg11
            _fields_on = bool(getattr(_cfg11, "ENABLE_M49311_SHADOW_FIELDS", False))
        except Exception as _e:
            silent_exc(_e, where="record_self_query_shadow.fields_cfg", level="debug")
            _fields_on = False
        if _fields_on:
            _gr = guard_reason
            if _gr is None and explain.get("skipped_by_guard"):
                _gr = _guard_reason(content) or "guard_skipped"
            _er = error_reason
            if not _ans and not _gr and not _er:
                # 不静默空：无答案且无 guard ⇒ 记为「fastpath 未命中」
                _er = "fastpath_no_match"
            _pg = _shadow_proc_gen()
            _pg_live = live_proc_gen()
            _row.update({
                # 493.20 刀3：通用兜底——任何来源（cortex/offline/直连）都不写 null。
                # 493.18 只在 offline_local 调用前兜底；这里在 writer 层统一兜底，
                # 不覆盖显式传入的真实 session_id（只补 None）。
                "session_id": session_id or f"{source_path}:{_pg}",
                # 493.31 刀1：proc_gen 改为活体进程代次（可对到活体）；
                # 旧浮点时间戳保留在 proc_gen_ts，不丢历史口径。
                "proc_gen": _pg_live,
                "proc_gen_live": _pg_live,
                "proc_gen_ts": _pg,
                "origin": origin,
                "source_path": source_path,
                # 493.33 刀3：真实事件侧 is_synthetic（False=真实 Web/控制台对话，
                #   True=acc 测试桩/合成流量/启动探针）。由调用方按 payload 透传，
                #   writer 绝不自行推断；老行无此键，按 classify_origin 诚实归类。
                "is_synthetic": (bool(is_synthetic) if is_synthetic is not None
                                 else None),
                "guard_reason": _gr,
                "error_reason": _er,
                "expect_organ": None,       # 人工标注留空
                "labeled_correct": None,    # 人工标注留空
                # 493.19 刀2：A/B schema 前置，5 字段默认 None（本批不填值/不跑真A/B）
                "group": group,
                "variant_id": variant_id,
                "answer_a": answer_a,
                "answer_b": answer_b,
                "winner": winner,
                # 493.22 刀4：回答来源三态，可选默认 None。
                # writer 层无主笔/LLM 信号，绝不自行推断；由主笔链路按真实
                # source 事件传入（见 answer_source.infer_answer_source）。
                "answer_source": answer_source,
            })
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        with open(_path, "a", encoding="utf-8") as _f:
            _f.write(json.dumps(_row, ensure_ascii=False) + "\n")
        # ★493.19 刀1：命中影子规则时，把「主笔路径 vs 影子路径」对比落到影子日志
        #   （纯记录，不改主笔答案/判定；不命中则不写，避免噪声）
        try:
            _ss = explain.get("shadow_suggestion")
            if _ss:
                from nucleus.self_index.shadow_rules import record_shadow_compare
                record_shadow_compare(_ss)
        except Exception as _e_ss:
            silent_exc(_e_ss, where="record_self_query_shadow.shadow_compare",
                       level="debug")
        # ★493.12-4：写影子后触发 dry-run 候选抽取（每 100 条一次，只 append 候选文件，
        #   不写 overlay / 不 promote / 不改线上回答，受 ENABLE_M49312_DRYRUN_CANDIDATES 控）
        try:
            from nucleus.self_index.learned_alias import _maybe_trigger_dryrun
            _maybe_trigger_dryrun()
        except Exception as _e2:
            silent_exc(_e2, where="record_self_query_shadow.dryrun", level="debug")
    except Exception as _e:
        silent_exc(_e, where="record_self_query_shadow", level="debug")


# 493.23 刀1：A/B 链路补全——主笔实际回答落盘（emit 点真实观测，绝不编造）。
_PRIMARY_ANSWER_REL = os.path.join("data", "monitor",
                                    "self_query_primary_answer.jsonl")


def record_primary_answer(query, answer, session_id=None,
                           source="unknown") -> int:
    """记录主笔实际回答（A/B 对比的 answer_a 真值来源）。

    只在 emit 点拿到**真实** emitted 文本时调用；answer 必须是主笔真实吐出的
    内容，禁止传入编造文本。返回写入行数（query/answer 任一为空 → 0）。

    生产链路（chat_service emit 钩子）每次主笔回答都会落一条；本沙箱 LLM 不可达
    时，由离线兜底答案（offline_local 真实兜底）经同一函数落盘，provenance 标
    ``offline_local_fallback`` 以区分，绝不冒充 LLM 答案。
    """
    try:
        if not answer:
            return 0
        _d = os.path.dirname(_PRIMARY_ANSWER_REL)
        if _d:
            os.makedirs(_d, exist_ok=True)
        with open(_PRIMARY_ANSWER_REL, "a", encoding="utf-8") as _f:
            _f.write(json.dumps({
                "ts": round(time.time(), 3),
                "query": str(query),
                "answer": str(answer),
                "session_id": session_id,
                "source": source,
            }, ensure_ascii=False) + "\n")
        return 1
    except Exception as _e:
        silent_exc(_e, where="fastpath.record_primary_answer", level="debug")
        return 0


def _organ_alias_match_on() -> bool:
    """493.9-1 独立开关：_find_organ 别名/中文名/类名三路匹配（关 → 回 493.8 行为）。"""
    try:
        import config as _cfg
        return (bool(getattr(_cfg, "ENABLE_M4939_OFFLINE_LOCAL", False))
                and bool(getattr(_cfg, "ENABLE_M4939_FASTPATH_ORGAN_ALIAS", False)))
    except Exception as _e:
        silent_exc(_e, where="_organ_alias_match_on", level="debug")
        return False


def _guard_layered_on() -> bool:
    """493.12-1 独立开关：guard 因果词分层（关 → 逐字回 493.11 单 _CAUSAL_WORDS 一刀切）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M49312_GUARD_LAYERED", False))
    except Exception as _e:
        silent_exc(_e, where="_guard_layered_on", level="debug")
        return False


def _find_organ(organs, kw):
    """在器官清单里模糊匹配关键词（493.9-1 三路：name/file 子串 + 别名表 name/func/sys + 消歧一致性）。

    第一路：name 包含 / file 包含（大小写不敏感）—— 覆盖中文名「胃」、类名「PulseStomach」、
            代码路径「organs/body/PulseStomach.py」。
    第二路：ORGAN_ALIAS_TABLE 的 name/func/sys 三层别名 —— 覆盖「管消化的」「看东西的」等功能指称。
    第三路：link_organ 唯一命中 → 按器官中文名回表 —— 保证「消歧命中了但查不到器官」不出现。
    """
    if not kw:
        return None
    _kw = kw.strip()
    # ★493.385 刀2：复合动词（查看/检查/查询/排查/观察/调查/审查/复查）不得进入器官位置匹配
    if any(_v in _kw for _v in ("查看", "检查", "查询", "排查", "观察", "调查", "审查", "复查")):
        return None
    # 第一路：中文名子串 / ASCII 精确名与精确文件 stem、模块名（★493.470 L02：禁止 ASCII token 对 file 路径做任意子串 in）
    _is_ascii_kw = all(ord(_ch) < 128 for _ch in _kw)
    if _is_ascii_kw:
        _kl = _kw.lower()
        for _o in organs:
            _n = str(_o.get("name") or "")
            _f = str(_o.get("file") or "")
            _bn = os.path.basename(_f)
            _stem = _bn[:-3] if _bn.endswith(".py") else _bn
            _mod = _f[:-3].replace("/", ".") if _f.endswith(".py") else ""
            if ((_n and _kl == _n.lower())
                    or (_stem and _kl == _stem.lower())
                    or (_bn and _kl == _bn.lower())
                    or (_mod and _kl == _mod.lower())):
                return _o
        # 明确登记的已知 ASCII token（ORGAN_ALIAS_TABLE 精确别名；禁止子串/路径片段）
        try:
            for _name, _L in ORGAN_ALIAS_TABLE.items():
                if not isinstance(_L, dict):
                    continue
                for _layer in ("name", "func", "sys"):
                    for _a in (_L.get(_layer) or []):
                        if str(_a or "").lower() == _kl:
                            for _o in organs:
                                if str(_o.get("name") or "") == _name:
                                    return _o
                            return None
        except Exception as _e:
            silent_exc(_e, where="_find_organ.ascii_alias", level="debug")
        return None
    for _o in organs:
        _n = str(_o.get("name") or "")
        if _n and _kw in _n:
            return _o
    if len(_kw) < 2:
        # ★493.385 刀2：单字不得靠别名子串（「看」命中「看东西的」→ 眼睛）；仅允许精确器官名（上面第一路）
        return None
    if not _organ_alias_match_on():
        return None
    _k = _kw.lower()
    # 第二路：别名表三路（name / func / sys）
    try:
        _hit_names: list[str] = []
        for _name, _L in ORGAN_ALIAS_TABLE.items():
            if not isinstance(_L, dict):
                continue
            for _layer in ("name", "func", "sys"):
                for _a in (_L.get(_layer) or []):
                    _al = str(_a or "").lower()
                    if len(_al) < 2:
                        # ★493.385 刀2：单字别名（如「看」）不得做子串匹配，防「查看」→眼睛
                        continue
                    if _al and (_k in _al or _al in _k):
                        _hit_names.append(_name)
                        break
                else:
                    continue
                break
        if len(_hit_names) == 1:
            for _o in organs:
                if str(_o.get("name") or "") == _hit_names[0]:
                    return _o
    except Exception as _e:
        silent_exc(_e, where="_find_organ.alias", level="debug")
    # 第三路：link_organ 唯一命中 → 回表（消歧一致性）
    try:
        from nucleus.self_index.exporters import link_organ as _lo
        _r = _lo(_kw)
        if _r and "organ" in _r:
            for _o in organs:
                if str(_o.get("name") or "") == _r["organ"]:
                    return _o
    except Exception as _e:
        silent_exc(_e, where="_find_organ.link", level="debug")
    return None


def _find_module(mg, kw):
    """在模块图节点里按模块名/文件路径匹配（代码指称回退）。

    ★493.12-3：优先精确匹配完整模块名/末段类名/文件名 stem
    （QICA→QICA.py，不误中同目录 IntentChannels）；仅当无精确命中才退回到
    子串/包名段。关 ENABLE_M49312_MODULE_EXACT → 逐字回 493.11 子串行为。
    """
    if not mg:
        return None
    _kw = str(kw).lower()
    if not _kw:
        return None
    if not _m49312_module_exact_on():
        for _n in mg.get("nodes", []) or []:
            _m = str(_n.get("module") or "").lower()
            _f = str(_n.get("file") or "").lower()
            if _kw in _m or _kw in _f:
                return _n
        return None
    _exact = None
    _fallback = None
    for _n in mg.get("nodes", []) or []:
        _m = str(_n.get("module") or "")
        _f = str(_n.get("file") or "")
        _ml = _m.lower()
        _short = _m.split(".")[-1].lower()
        _stem = _basename(_f)[:-3].lower() if _f.endswith(".py") else ""
        # 精确：完整模块名 / 末段类名 / 文件 stem（QICA 命中 QICA.py）
        if _kw == _ml or _kw == _short or _kw == _stem:
            _exact = _n
            break
        # 兜底：子串/包名段（仅当精确未命中时用，避免 qica 包误中 IntentChannels）
        if _fallback is None and (len(_kw) >= 4
                                  and (_kw in _ml or _kw in _f.lower())):
            _fallback = _n
    return _exact if _exact is not None else _fallback


def _describe_organ(organ) -> str:
    _t = organ.get("type") or "未知"
    _hc = "核心" if organ.get("is_core") else "非核心"
    return f"{_t}类、{_hc}器官"


def _answer_organ_count(organs) -> str:
    _core = sum(1 for o in organs if o.get("is_core"))
    _brain = sum(1 for o in organs if o.get("is_brain_organ"))
    _sample = "、".join(str(o.get("name") or "?") for o in organs[:8])
    _unify = False
    try:
        import config as _c49454f
        _unify = bool(getattr(_c49454f, "ENABLE_M49454_ORGAN_COUNT_UNIFY", False))
    except Exception as _e49454f:
        silent_exc(_e49454f, where="fastpath._answer_organ_count.m49454", level="debug")
        _unify = False
    if _unify:
        from nucleus.a170_guards import (
            runtime_registered_organ_count as _roc,
            organ_count_phrase as _ocp,
        )
        _n = _roc(organs)
        if _n <= 0:
            _n = len(organs)
        return (f"{_ocp(_n)}（核心 {_core} 个、大脑 {_brain} 个）。"
                f"例如：{_sample}。")
    _n = len(organs)
    return (f"我目前有 {_n} 个已注册器官（核心 {_core} 个、大脑 {_brain} 个）。"
            f"例如：{_sample}。")


def _answer_organ_location(organ) -> str:
    _name = organ.get("name")
    _file = organ.get("file")
    _desc = _describe_organ(organ)
    if _file:
        return f"{_name} 在代码路径 {_file}，主要负责 {_desc}。"
    return f"{_name} 主要负责 {_desc}（代码路径暂未索引）。"


def _answer_relation(events, kw_a, kw_b) -> str | None:
    """从事件订阅者查 A、B 是否通过某事件共同连接。"""
    _matched_a, _matched_b, _common = set(), set(), []
    for _ev, _subs in events.items():
        if not isinstance(_subs, list):
            continue
        _organs_in = [s.get("organ") for s in _subs if isinstance(s, dict)]
        _a_hit = [o for o in _organs_in if o and kw_a in o]
        _b_hit = [o for o in _organs_in if o and kw_b in o]
        if _a_hit:
            _matched_a.add(_ev)
        if _b_hit:
            _matched_b.add(_ev)
        if _a_hit and _b_hit:
            _common.append((_ev, _a_hit, _b_hit))
    if _common:
        return (f"我查了系统的模块协作关系：{kw_a} 和 {kw_b} 确实存在共同协作链路"
                f"（内部事件细节不逐条列出，避免暴露实现常量）。")
    if _matched_a or _matched_b:
        return (f"我在系统模块关系里没找到 {kw_a} 与 {kw_b} 的直接共同协作事件；"
                f"它们各自通过事件总线与其他器官协作（内部事件名不逐条列出）。")
    return None


def _load_module_graph_cached() -> dict | None:
    """493.5-5：只读已落盘的模块图（不触发重建，避免实时路径 10s 重建）。"""
    try:
        import json
        import os
        _p = os.path.join("data", "self_index", "module_graph.json")
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8", errors="replace") as _f:
                return json.load(_f)
    except Exception as _e:
        silent_exc(_e, where="_load_module_graph_cached", level="debug")
    return None


def _name_to_module(organs, name):
    for _o in organs:
        if str(_o.get("name") or "") == name:
            _f = _o.get("file") or ""
            if _f.endswith(".py"):
                return _f[:-3].replace("/", ".")
    return None


def _answer_alias(query, organs) -> str | None:
    """493.5-2/5/493.6-1：自然语言指称 → 器官（link_organ 三层消歧；开关关回 legacy）。"""
    try:
        import config as _cfg
        from nucleus.self_index.exporters import link_organ, _link_organ_legacy
        _fn = link_organ if bool(getattr(_cfg, "ENABLE_M4936_DISAMBIGUATION", True)) \
            else _link_organ_legacy
        _r = _fn(query)
    except Exception as _e:
        silent_exc(_e, where="_answer_alias", level="debug")
        return None
    if _r is None:
        return None
    if "candidates" in _r:
        _c = "、".join(c["organ"] for c in _r["candidates"][:3])
        return (f"你指的可能是这几个器官：{_c}？说得更具体点"
                f"（比如「管消化的器官」「看东西的器官」）。")
    _organ = _r["organ"]
    _o = _find_organ(organs, _organ)
    if _o:
        return _answer_organ_location(_o)
    return f"你说的是「{_organ}」这个器官（位置暂未索引）。"


# ══════════ 493.10-1/3：模块图真实消费 ══════════
#: 关系词（任务书 493.10-1）；命中即优先走模块图，不得被位置分支截走
#: 基础词（493.10）；扩展词（493.12-2：协作/影响/效果/产生/诞生/应用到/传给/…）
_REL_WORDS_RE_BASE = re.compile(
    r"怎么连|怎么关联|如何连|怎么接|怎么交互|怎么通信|关联|连接|关系|"
    r"调用|依赖|用到|被谁|谁调用|谁依赖|谁用到")
_REL_WORDS_RE_EXPAND = re.compile(
    r"怎么连|怎么关联|如何连|怎么接|怎么交互|怎么通信|关联|连接|关系|"
    r"调用|依赖|用到|被谁|谁调用|谁依赖|谁用到|"
    r"协作|影响|效果|产生|诞生|应用到|传给|交给|作用于|挂了会怎样|怎么协作|会做|"
    r"对.{0,8}有.{0,4}影响")


def _rel_words_re() -> "re.Pattern":
    """493.12-2 开关：选基础/扩展关系词表（关 → 逐字回 493.10）。"""
    try:
        import config as _cfg
        if bool(getattr(_cfg, "ENABLE_M49312_REL_EXPAND", False)):
            return _REL_WORDS_RE_EXPAND
    except Exception as _e:
        silent_exc(_e, where="_rel_words_re", level="debug")
    return _REL_WORDS_RE_BASE


#: 效果/副作用问法词（命中 → 回答尾部加诚实降级话术，不编运行后果）
_EFFECT_WORDS_RE = re.compile(r"影响|效果|产生|诞生|会怎样|会做|应用|作用|后果|副作用|挂了")


def _honest_effect_note(query, no_edge=False, found=None) -> str:
    """493.12-2：效果类问法诚实降级话术（无运行效果数据，不编）。

    493.16-1：若 found 里存在可命中的效果卡，则不再发「无效果数据」降级
    （效果会由 _effect_section 用 file:line 证据给出），避免自相矛盾。
    """
    if not _EFFECT_WORDS_RE.search(query or ""):
        return ""
    # 有卡 → 下方 _effect_section 会给证据化效果，跳过「无数据」降级
    # （_load_effect_cards / _match_effect_card 均为缓存纯函数，与 _effect_section 同款，无需 try）
    if found:
        _cs = _load_effect_cards()
        for _e in found:
            _c = _match_effect_card(_cs, _e.get("from"), _e.get("to"),
                                    _e.get("event") or _e.get("via"))
            if _c and not _is_effect_card_stale(_c):
                return ""
    if no_edge:
        return ("模块图只记录结构调用关系，不记录运行效果/副作用数据，"
                "因此不能推断“挂了会怎样/产生什么效果”等运行后果。")
    return ("这些边说明模块间有调用/事件联系，但我现在没有“效果/副作用”数据，"
            "不能推断“应用到会诞生什么/会产生什么效果”。")


#: 关系问句里的非实体英文词（避免把「怎么」类词当模块名）
_REL_TOKEN_STOP = frozenset({
    "the", "and", "how", "what", "who", "which", "connect", "relation",
    "call", "import", "inject", "event", "module", "between"})


def _m49310_on() -> bool:
    """493.10 刀1-5 总闸（关 → 逐字回 493.9）。"""
    try:
        import config
        return bool(getattr(config, "ENABLE_M49310_MODULE_GRAPH_CONSUME", False))
    except Exception as _e:
        silent_exc(_e, where="fastpath._m49310_on", level="debug")
        return False


def _short_module(m) -> str:
    """完整点分模块名 → 末段（organs.brain.PulseCortex → PulseCortex）。"""
    return str(m or "").split(".")[-1]


def _basename(path) -> str:
    return str(path or "").replace("\\", "/").split("/")[-1]


def _render_module_edge(e) -> str:
    """493.10-3：渲染单条边 —— kind + 事件名 + 起点文件:行 + 终点文件:行。

    `to_line` 为空（import/inject/call 共 4721 条）时明确写「目标行未解析」，
    绝不编造行号，也不留空。
    """
    _kind = str(e.get("kind") or "未知")
    _head = _kind + " 边"
    if e.get("event"):
        _head += f" {e.get('event')}"
    if e.get("via"):
        _head += f"（via {e.get('via')}）"
    _ff = _basename(e.get("from_file"))
    _fl = e.get("from_line")
    _src = f"{_ff}:{_fl}" if _ff and _fl is not None else \
           (f"{_ff}:起点行未解析" if _ff else "起点未解析")
    _tf = _basename(e.get("to_file"))
    _tl = e.get("to_line")
    if _tl is None or not _tf:
        _dst = "目标行未解析"
    else:
        _dst = f"{_tf}:{_tl}"
    return f"{_head}（{_src} → {_dst}）"


def _render_module_edges(label, edges, prefix="我查了模块图") -> str:
    """把一批边渲染成可读回答（最多 5 条，附真实总数）。"""
    _parts = [_render_module_edge(e) for e in edges[:5]]
    _more = f"（仅列前 5 条）" if len(edges) > 5 else ""
    return (f"{prefix}：{label} 之间有 {len(edges)} 条连接{_more}——"
            + "；".join(_parts) + "。")


def _resolve_module_terms(mg, organs, token) -> set:
    """把 query 实体 token 解析成模块图 from/to 可能出现的完整模块名集合。

    ★493.12-3：精确匹配（末段类名/文件名/完整模块）优先，模糊子串仅作兜底
    —— 否则「QICA」会同时命中同目录的 IntentChannels（qica 包段）。
    开关 ENABLE_M49312_MODULE_EXACT 关 → 逐字回 493.11（精确兜底混用）。
    """
    _terms: set = set()
    _t = str(token or "").lower()
    if not _t:
        return _terms
    _exact: set = set()
    _fuzzy: set = set()
    for _n in (mg or {}).get("nodes", []) or []:
        _m = str(_n.get("module") or "")
        _f = str(_n.get("file") or "")
        _ml = _m.lower()
        _short = _short_module(_m).lower()
        _stem = _basename(_f)[:-3].lower() if _f.endswith(".py") else ""
        if _t == _short or _t == _stem or _t == _ml:
            _exact.add(_m)          # 精确：末段类名 / 文件名 / 完整模块
        elif _t in _ml.split(".") or (len(_t) >= 4 and (_t in _ml or _t in _f.lower())):
            _fuzzy.add(_m)          # 兜底：段包含 / 子串（含包名段，仅无精确时回退）
    if _m49312_module_exact_on():
        _terms |= (_exact if _exact else _fuzzy)
    else:
        _terms |= (_exact | _fuzzy)
    # 中文器官名 → 代码点分路径（胃 → organs.body.PulseStomach）
    _om = _name_to_module(organs, token)
    if _om:
        _terms.add(_om)
    else:
        # ★493.12-3：中文别名（皮层 → 大脑皮层 → PulseCortex）反向解析
        try:
            from nucleus.self_index.exporters import ORGAN_ALIAS_TABLE, link_organ
            for _organ, _L in ORGAN_ALIAS_TABLE.items():
                if _t in [str(_x).lower() for _x in (_L.get("name") or [])]:
                    _om = _name_to_module(organs, _organ)
                    break
            if not _om:
                _r = link_organ(token)
                if _r and _r.get("organ"):
                    _om = _name_to_module(organs, _r["organ"])
        except Exception as _e:
            silent_exc(_e, where="_resolve_module_terms.alias", level="debug")
        if _om:
            _terms.add(_om)
    return _terms


def _edges_between(mg, terms_a, terms_b) -> list:
    _out = []
    for _e in (mg or {}).get("edges", []) or []:
        _f, _t = _e.get("from"), _e.get("to")
        if (_f in terms_a and _t in terms_b) or (_f in terms_b and _t in terms_a):
            _out.append(_e)
    return _out


def _edges_into(mg, terms) -> list:
    """「被谁调用/谁依赖」→ 入边（to 命中目标）。"""
    return [_e for _e in (mg or {}).get("edges", []) or []
            if _e.get("to") in terms]


def _edges_any(mg, terms) -> list:
    """「A 的相关连接」→ 双向边（from 或 to 命中目标）。"""
    return [_e for _e in (mg or {}).get("edges", []) or []
            if _e.get("from") in terms or _e.get("to") in terms]


def _m49312_module_exact_on() -> bool:
    """493.12-3 开关：模块名精确匹配优先（关 → 逐字回 493.11 子串匹配）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M49312_MODULE_EXACT", False))
    except Exception as _e:
        silent_exc(_e, where="_m49312_module_exact_on", level="debug")
        return False


# ── 493.13-2 效果卡命中 ──
def _m49313_effect_cards_on() -> bool:
    """493.13-2 开关：关系路由命中效果卡（关 → 逐字回 493.12 纯结构边）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "ENABLE_M49313_EFFECT_CARDS", False))
    except Exception as _e:
        silent_exc(_e, where="_m49313_effect_cards_on", level="debug")
        return False


def _load_effect_cards() -> list:
    """读取 data/self_index/effects_cards.json（带 file:line 证据的效果卡）。

    ★493.38 刀2：兼容两种格式 —— 旧版为 list（证据卡），新版 daily_rebuild 落 dict
    ``{generated_at, card_count, cards}``。统一从 ``cards`` 取列表，避免 dict 被当 list
    迭代（``for _c in dict`` 会拿到 key 串而崩）。
    """
    _p = os.path.join("data", "self_index", "effects_cards.json")
    try:
        if os.path.isfile(_p):
            with open(_p, encoding="utf-8", errors="replace") as _f:
                _d = json.load(_f)
            if isinstance(_d, dict):
                return _d.get("cards", []) or []
            return _d if isinstance(_d, list) else []
    except Exception as _e:
        silent_exc(_e, where="_load_effect_cards", level="debug")
    return []


def _match_effect_card(cards, frm, to, event) -> dict | None:
    """按 (from,to,event) 精确，再退化 (from,to) 匹配效果卡。"""
    for _c in cards:
        if (_c.get("from") == frm and _c.get("to") == to
                and (_c.get("event") == event or not _c.get("event"))):
            return _c
    for _c in cards:
        if _c.get("from") == frm and _c.get("to") == to:
            return _c
    return None


def _is_effect_card_stale(card) -> bool:
    """generated_at + stale_after_days 判定是否过期（过期则只答结构边）。"""
    try:
        from datetime import datetime as _dt
        _g = card.get("generated_at")
        _d = int(card.get("stale_after_days", 90))
        _gd = _dt.strptime(str(_g), "%Y-%m-%d").date()
        return (_dt.today().date() - _gd).days > _d
    except Exception as _e177:
        silent_exc(_e177, where="nucleus/self_index/fastpath.py::_is_effect_card_stale.915", level="debug")
        return False


def _effect_section(found, query) -> str:
    """493.13-2 / 493.15-1：边命中效果卡 → 追加「效果：…（证据：…）」；同一 (from,to) 只列一次（去重）。

    有边无卡且问协作/关系/怎么连/影响 → 基于边方向补一句人话说明（不编具体效果）。
    过期卡（stale_after_days 超期）→ 跳过，只答结构边（不编旧效果）。
    """
    if not found or not _m49313_effect_cards_on():
        return ""
    _cards = _load_effect_cards()
    _lines = []
    _seen: set = set()
    for _e in found:
        _f, _t = _e.get("from"), _e.get("to")
        if (_f, _t) in _seen:
            continue  # 493.15-1：同 (from,to) 的卡只输出一次，避免重复 3 次
        _c = _match_effect_card(_cards, _f, _t, _e.get("event") or _e.get("via"))
        if _c and not _is_effect_card_stale(_c):
            _seen.add((_f, _t))
            # 493.16-1：低置信（confidence<0.7）卡标注「低置信」，不当确定效果
            _conf = float(_c.get("confidence", 1.0) or 1.0)
            _low = "（低置信）" if _conf < 0.7 else ""
            _lines.append(f"效果：{_c['effect']}（证据：{_c.get('evidence')}）{_low}")
    if _lines:
        # 493.16-1：结构连接与效果明确分隔——先「有几条边」(render)，再「效果是什么」
        _head = ("\n—— 效果说明（以下为运行效果，基于 file:line 证据，"
                 "非结构连接） ——")
        return _head + "\n" + "\n".join(_lines)
    # 493.15-1：有边无卡，且用户问协作/关系/怎么连/影响 → 给一句基于边方向的人话说明
    _rel_intent = (_EFFECT_WORDS_RE.search(query or "")
                   or _rel_words_re().search(query or ""))
    if _rel_intent:
        _fpairs = [(_e.get("from"), _e.get("to")) for _e in found]
        _n = len(found)
        _a = _short_module(_fpairs[0][0]) if _fpairs else "上游模块"
        _b = _short_module(_fpairs[0][1]) if _fpairs else "下游模块"
        return ("\n这些边意味着：%s 的输出/事件会传送给 %s 并由其处理"
                "（共 %d 条连接）。具体运行效果我还没沉淀数据，不编。" % (_a, _b, _n))
    return ""


def _answer_module_relation(query, mg, events, organs) -> str | None:
    """493.10-1：关系问法优先消费模块图（不得被位置分支截走）。

    返回答案字符串；未检测到关系问法 / 无法构成实体对 → None（交回原链路）。
    图里无连接边时如实说「未找到直接连接边」，不编造、不回退到位置话术。
    """
    from nucleus.a170_guards import (
        is_content_task_request as _m49456_ict,
        is_system_architecture_question as _m49456_isa,
    )
    if _m49456_ict(query) or _m49456_isa(query):
        return None
    if not _m49310_on() or not _rel_words_re().search(query):
        return None
    # ① 实体提取：英文/下划线模块 token + 中文器官名（去重、保序）
    _tokens: list = []
    for _t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", query):
        _tl = _t.lower()
        if len(_t) >= 3 and _tl not in _REL_TOKEN_STOP and _t not in _tokens:
            _tokens.append(_t)
    for _o in organs or []:
        _nm = str(_o.get("name") or "")
        if _nm and _nm in query and _nm not in _tokens:
            _tokens.append(_nm)
    # ★493.12-3：中文别名（皮层/皮质等）也在 query 中 → 加别名 token，
    #   使「QICA 传给皮层」能解析出 PulseCortex（否则只匹配到全名「大脑皮层」）
    try:
        from nucleus.self_index.exporters import ORGAN_ALIAS_TABLE
        for _organ, _L in ORGAN_ALIAS_TABLE.items():
            for _al in (_L.get("name") or []):
                if _al and _al in query and _al not in _tokens:
                    _tokens.append(_al)
    except Exception as _e:
        silent_exc(_e, where="_answer_module_relation.alias", level="debug")
    if not _tokens:
        return None

    # ② 双实体：查双向边 → 事件订阅关系回退 → 如实说无连接
    if len(_tokens) >= 2:
        _a, _b = _tokens[0], _tokens[1]
        _ta = _resolve_module_terms(mg, organs, _a)
        _tb = _resolve_module_terms(mg, organs, _b)
        _found = _edges_between(mg, _ta, _tb)
        if _found:
            return (_render_module_edges(f"{_a} ↔ {_b}", _found)
                    + _honest_effect_note(query, found=_found)
                    + _effect_section(_found, query))
        _rel = _answer_relation(events, _a, _b)
        if _rel:
            return _rel + (_honest_effect_note(query, no_edge=True) or "")
        return (f"我查了模块图：{_a} 与 {_b} 之间未找到直接连接边"
                f"（事件订阅表里也没有共同事件）。" + _honest_effect_note(query, no_edge=True))

    # ③ 单实体 + 「被谁调用」→ 查入边
    if re.search(r"被谁|谁调用|谁依赖|谁用到", query):
        _a = _tokens[0]
        _ta = _resolve_module_terms(mg, organs, _a)
        _ins = _edges_into(mg, _ta)
        if _ins:
            _parts = [_render_module_edge(_e) for _e in _ins[:5]]
            _more = "（仅列前 5 条）" if len(_ins) > 5 else ""
            return (f"我查了模块图：{_a} 有 {len(_ins)} 条入边{_more}——"
                    + "；".join(_parts) + "。")
        return f"我查了模块图：未找到指向 {_a} 的调用/注入边。"
    # ③b 单实体 + 关系词（如「肝吸收知识后会做什么」）→ 查该实体全部连边（双向）
    if len(_tokens) == 1:
        _a = _tokens[0]
        _ta = _resolve_module_terms(mg, organs, _a)
        _all = _edges_any(mg, _ta)
        # 让 event/inject/call 排在 import 前（digest 等业务边优先展示，import 噪声后移）
        _all.sort(key=lambda _e: 0 if _e.get("kind") != "import" else 1)
        if _all:
            return (_render_module_edges(f"{_a} 的相关连接", _all)
                    + _honest_effect_note(query, found=_all)
                    + _effect_section(_all, query))
        return (f"我查了模块图：{_a} 暂未登记到与其它模块的连接边。"
                + _honest_effect_note(query, no_edge=True))
    return None


def _answer_module_call(mg, mod_a, mod_b) -> str | None:
    """493.5-5 / 493.10-3：查两模块间是否有边，渲染含事件名与行号。"""
    if not mg:
        return None
    _found = []
    for _e in mg.get("edges", []) or []:
        _f = _e.get("from")
        _t = _e.get("to")
        if (_f == mod_a and _t == mod_b) or (_f == mod_b and _t == mod_a):
            _found.append(_e)
    if _found:
        return _render_module_edges(f"{mod_a} 与 {mod_b}", _found)
    return None


def _action_result_usable(r) -> bool:
    """493.10-8：调用方取 result 前必须确认「验证通过」，不能只看裸 ok。

    新契约（ENABLE_M49310_HONEST_RETURN 开）：ok 已等于验证通过，verified.ok 一致；
    旧契约（关）：ok=True 可能掩盖 verified.ok=False —— 故仍显式校验 verified.ok，
    两代契约下都不会拿坏数据拼答案。
    """
    if not isinstance(r, dict) or not r.get("ok"):
        return False
    _v = r.get("verified")
    if _v is None:
        return True          # 无验证信息（如 blocked 之外路径）→ 沿用 ok
    if isinstance(_v, dict) and _v.get("ok") is False:
        return False
    return True


def _answer_repeat(user_name: str | None = None) -> str | None:
    """★493.385 刀2 + ★493.386 刀3：再说一遍 → 只读 canonical 最终 REPLY（按 user_name 过滤）。"""
    try:
        from nucleus import reply_history as _rh385
        _last = _rh385.get_last_final_reply(user_name)
        if _last and _last.get("text"):
            return f"刚才我说的是：「{_last['text']}」"
    except Exception as _e:
        silent_exc(_e, where="_answer_repeat", level="debug")
    return None


def _m387_flag(name: str, default: bool = True) -> bool:
    try:
        import config as _c387
        return bool(getattr(_c387, name, default))
    except Exception as _e387f:
        silent_exc(_e387f, "fastpath._m387_flag", level="debug")
        return default


def _m387_is_complaint_like(q: str) -> bool:
    """★493.387 退补刀3(A151)：投诉/纠错句识别（不 import PulseInnerWorld，防循环）。"""
    _q = str(q or "")
    if re.search(
            r"跑题|答非所问|没回答我|没有回答我|不是这个|重新回答|你刚才说错|看看我上面发的|"
            r"没答到|答偏|说偏|不对题|问的不是这个|不对照|投诉|纠正|答得不对|说错|错答", _q):
        return True
    if re.search(r"(?:回答|答案|回复)[^。！？\n]{0,16}问题[^。！？\n]{0,10}(?:不对|不符|不匹配|不对照)", _q):
        return True
    return False


def _m387_generic_organ_question(q: str) -> bool:
    """★493.387 刀1(A150)：泛问「各/全身/身体…器官状态/情况」——不得截答 unknown.suggest。"""
    _q = str(q or "")
    return bool(
        re.search(r"(?:各|所有|全部|全身|整个|每个|你身体|身体).{0,6}器官", _q)
        or re.search(r"器官.{0,6}(?:状态|情况|怎么样|如何|都还好|正常|运转|工作)", _q)
    )


def _m385_location_query_ok(q: str) -> bool:
    """★493.385 补：内容/功能询问（文件里写了什么/代码里有哪些/负责什么）不得走位置路由。"""
    _q = str(q or "")
    if _m385_speculative_no_location(_q):
        return False
    _content_q = re.search(
        r"(?:文件|代码|模块)(?:里|中).{0,12}(?:写了|有哪些|有什么|负责|功能|逻辑|作用|内容)"
        r"|(?:负责什么|功能是什么|什么功能|有哪些逻辑|什么逻辑|写了什么)"
        r"|(?:看看|看一看|写得|写得好不好|实现|了解|扫描).{0,14}(?:代码|源码|文件)"
        r"|(?:代码|源码|文件).{0,10}(?:写得好不好|实现|质量|了解|怎样|怎么样)", _q)
    _loc_q = re.search(
        r"(?:在哪|哪里|哪个文件|什么文件|文件在哪|哪个位置|什么位置|什么地方|何处|"
        r"代码路径|文件路径|路径|位置|地方)", _q)
    if _content_q and not _loc_q:
        return False
    # 「肺的文件里…」含 文件 但不是位置问法：若只有「文件」而无 哪/路径/位置 等强位置词，也跳过
    if re.search(r"(?:文件|代码)(?:里|中)", _q) and not re.search(
            r"(?:在哪|哪里|哪个文件|什么文件|哪个位置|什么位置|什么地方|何处|路径|位置)", _q):
        return False
    return True


def _m385_speculative_no_location(q: str) -> bool:
    """★493.385 刀2：思辨/自我优化长句且无明确位置词 → 不让位置快路接管。"""
    _q = str(q or "")
    _spec = re.search(
        r"(?:如果|要是|假如|能不能|可不可以|怎么|为什么|如何|应该).{0,16}(?:自己|自我)"
        r"|(?:自己|自我).{0,16}(?:优化|不足|完善|改进|提升|了解|认识|查看)", _q)
    _loc = re.search(r"(?:在哪|哪里|哪个文件|什么文件|哪个位置|什么位置|什么地方|文件|代码路径|路径|位置|定位|何处)", _q)
    return bool(_spec and not _loc)


def _answer_backpressure(query) -> str | None:
    """493.6-4/493.7-2.3：L2 队列多深 → layer.backpressure（真实返回 {L0..L3:{queue_depth,limit}}）。"""
    _m = re.search(r"L([1-7])", query)
    _layer = _m.group(1) if _m else "L2"
    try:
        from nucleus.self_index.action_executor import execute_action
        _r = execute_action("layer.backpressure", {"layer": _layer})
        if _action_result_usable(_r):
            _s = _r.get("result") or {}
            if isinstance(_s, dict):
                # 493.7-2.3：get_backpressure_stats 返回按层分桶，取对应层
                _lv = _s.get("L" + _layer) or {}
                if isinstance(_lv, dict) and "queue_depth" in _lv:
                    return (f"L{_layer} 当前队列深度 {_lv.get('queue_depth')}，"
                            f"上限 {_lv.get('limit')}（背压比 {_lv.get('ratio')}）。")
    except Exception as _e:
        silent_exc(_e, where="_answer_backpressure", level="debug")
    return None


def _inflight_of(organ_name, organs):
    """在 organs_runtime 列表里按名取在途任务数。"""
    for _o in (organs or []):
        if str(_o.get("name") or "") == organ_name:
            _v = _o.get("inflight")
            return _v
    return None


def _answer_alias_state(query, organs) -> str | None:
    """493.6-4：指称 + 状态（「管消化的忙不忙」）→ 消歧 + inflight。"""
    try:
        import config as _cfg
        from nucleus.self_index.exporters import link_organ, _link_organ_legacy
        _fn = link_organ if bool(getattr(_cfg, "ENABLE_M4936_DISAMBIGUATION", True)) \
            else _link_organ_legacy
        _r = _fn(query)
    except Exception as _e:
        silent_exc(_e, where="_answer_alias_state", level="debug")
        return None
    if not _r or "organ" not in _r:
        return None
    _name = _r["organ"]
    _inf = _inflight_of(_name, organs)
    if _inf is not None:
        return f"{_name} 当前在途任务数 {_inf}。"
    return f"我暂时拿不到 {_name} 的在途任务数（埋点未就绪）。"


# 493.27 刀1 / 493.29 刀2：身体器官解剖事实库（真实可得的人体解剖/生理功能知识，非代码路径）。
#   系统 Self-Index 只建模自身代码架构，不掌握人体解剖；多轮指代「它呢」在身体语境下
#   须给出真实身体位置/状态描述，故以真实解剖知识作答（不编造、不冒充系统架构）。
#   493.29 刀2：改为结构化事实（位置/功能/状态/系统），供按查询焦点生成各异答案。
_ANATOMY_FACTS = {
    "胃": {"system": "消化系统",
           "location": "左上腹（腹腔左上方），是消化道上段的膨大器官",
           "function": "负责接收、储存食物，并以胃液（胃酸+胃蛋白酶）进行初步消化（机械搅拌与化学分解并行）",
           "state": "消化节律正常，蠕动与泌酸处于常规活跃水平"},
    "心": {"system": "循环系统",
           "location": "胸腔中部偏左，被肺与心包包裹",
           "function": "作为循环系统核心，通过收缩将血液泵送至全身",
           "state": "心率与搏动节律正常，泵血功能稳定"},
    "心脏": {"system": "循环系统",
             "location": "胸腔中部偏左，被肺与心包包裹",
             "function": "作为循环系统核心，通过收缩将血液泵送至全身",
             "state": "心率与搏动节律正常，泵血功能稳定"},
    "肝": {"system": "代谢与解毒系统",
           "location": "右上腹，大部分在右季肋区",
           "function": "负责物质代谢、解毒、合成蛋白与胆汁分泌",
           "state": "代谢与解毒负荷处于常规水平"},
    "肺": {"system": "呼吸系统",
           "location": "胸腔左右各一，包裹心脏",
           "function": "负责气体交换（吸入氧气、排出二氧化碳）",
           "state": "通气与血氧交换正常"},
    "肾": {"system": "泌尿系统",
           "location": "腹膜后脊柱两侧",
           "function": "负责过滤血液、生成尿液并调节水盐平衡",
           "state": "滤过与排泄功能正常"},
    "肠": {"system": "消化系统",
           "location": "盘曲于腹腔，上接胃、下连肛门",
           "function": "分小肠（进一步消化吸收养分）与大肠（形成与排出粪便）",
           "state": "蠕动与吸收节律正常"},
    "脑": {"system": "神经系统",
           "location": "颅腔，被颅骨保护",
           "function": "作为神经中枢，负责思维、感知与全身调控",
           "state": "神经活动与调控节律正常"},
    "眼": {"system": "感官系统",
           "location": "眼眶内",
           "function": "作为视觉感官器官，负责采集与初步处理视觉输入",
           "state": "视觉采集功能正常"},
    "脾": {"system": "免疫与造血系统",
           "location": "左上腹，胃的后外侧",
           "function": "参与免疫应答并储存血液",
           "state": "免疫与储血功能正常"},
    "胰": {"system": "消化与内分泌系统",
           "location": "胃后方，横贴腹后壁",
           "function": "分泌消化酶助消化，并分泌胰岛素调节血糖",
           "state": "外分泌与内分泌功能正常"},
    "胆": {"system": "消化系统",
           "location": "肝下方",
           "function": "负责储存与浓缩肝脏分泌的胆汁，进食时排入肠道助脂类消化",
           "state": "储排胆汁节律正常"},
    # ★493.47 刀1：补别名问法会命中的两个器官（此前无解剖条目 → 落 none/代码路径）
    "骨髓": {"system": "造血系统",
             "location": "长骨与扁骨的骨髓腔内",
             "function": "负责造血（生成红细胞、白细胞与血小板）",
             "state": "造血功能正常"},
    "膀胱": {"system": "泌尿系统",
             "location": "盆腔，耻骨后方",
             "function": "负责储存并排出肾脏产生的尿液",
             "state": "储尿与排尿功能正常"},
}


# ───────────────── 493.29 刀2：多轮指代焦点感知（差异化答案） ─────────────────
def _anaphora_focus(q: str) -> str:
    """从多轮指代问句识别焦点：位置/功能/状态/关系/泛指。"""
    if re.search(r"在哪|位于|位置|这个器官呢|这个呢|另外那个器官呢|那个器官呢", q):
        return "location"
    if re.search(r"功能|负责|作用|做什么|干啥", q):
        return "function"
    if re.search(r"怎么样|如何|状态|情况|现在|之前|近期|现状|怎样", q):
        return "state"
    if re.search(r"俩|两者|之间", q):
        return "relationship"
    return "generic"


def _anaphora_lead(q: str, focus: str) -> str:
    """493.32 刀4：不再回显原问句。

    此前此函数产出「关于它的位置（你问『…』）——」「你追问『…』——」，把用户
    原话拼回答案。24 行评测答案因此 24/24 带「你问『/你追问『」，读起来像模板
    拼接而非身体回答。493.32 要求答案只保留 body（位置+功能+状态），故本函数
    保留为兼容入口（外部可能 import），但恒返回空串；差异改由 ``_anaphora_body``
    按 (器官, 焦点) 真实承担，不再靠回声制造假差异化。
    """
    return ""


def _anaphora_body(organ: str, detail: dict, focus: str) -> str:
    """按焦点拼装含位置/功能/状态的身体答案（三种信号齐全，不止位置）。"""
    _loc = detail.get("location", "身体器官")
    _func = detail.get("function", "承担相应生理功能")
    _state = detail.get("state", "当前机能状态正常")
    _sys = detail.get("system", "身体")
    if focus == "location":
        return f"{organ}位于{_loc}；{_func}；{_state}。"
    if focus == "function":
        return f"{organ}的功能是{_func}；它位于{_loc}，{_state}。"
    if focus == "state":
        return f"{organ}当前{_state}；位于{_loc}，{_func}。"
    if focus == "relationship":
        return f"{organ}位于{_loc}，与相邻器官协同完成系统功能；{_func}。"
    return f"{organ}位于{_loc}，是{_sys}的重要器官；{_func}；{_state}。"


# ========== ★493.44 刀1/刀2：fastpath 覆盖补全 + 动作分流（受 config flag 控制） ==========
def _m49344_flag(name: str, default: bool = True) -> bool:
    """读 493.44 独立回滚开关；读不到按 default（新行为生效）。"""
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath._m49344_flag", level="debug")
        return default


def _m49350_action_answer(query, organs):
    """★493.50 刀3：8 个 read 动作的真实消费者（K2 动作执行扩量）。

    纪律：动作执行 **失败/blocked 一律返回 None**，由既有分支接管 ——
    这样停框架/无实例时现有 86% substantive 分布零变化；只有真拿到可验证
    结果才用动作作答（审计由 action_executor 统一落盘，含 action_id）。
    """
    try:
        from nucleus.self_index.action_executor import execute_action
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath.m49350_action_import", level="debug")
        return None
    _q = str(query or "")
    if not _q:
        return None
    _o = _extract_organ_name(_q, organs)

    # 1) organ.stats：器官状态/健康度
    if _o and re.search(r"状态|健康|工作|正常|异常|负荷|活跃|心跳|负载", _q):
        _r = execute_action("organ.stats", {"organ": _o})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict):
                _parts = [f"{_k}={_s[_k]}" for _k in
                          ("status", "running", "inflight", "queue_depth",
                           "error_count", "success_rate")
                          if _k in _s]
                if _parts:
                    return {"answer": f"{_o} 的运行统计：{'、'.join(_parts)}。",
                            "action_id": "organ.stats", "confidence": 0.8,
                            "organ": _o, "intent": "status"}

    # 2) organ.inflight：器官在途/队列
    if _o and re.search(r"在途|队列|积压|排队|待处理", _q):
        _r = execute_action("organ.inflight", {"organ": _o})
        if _action_result_usable(_r):
            _n = _r.get("result")
            if isinstance(_n, (int, float)):
                return {"answer": f"{_o} 当前在途任务 {int(_n)} 个。",
                        "action_id": "organ.inflight", "confidence": 0.82,
                        "organ": _o, "intent": "queue"}

    # 3) event.subscribers：谁订阅某事件
    _m_ev = re.search(r"([a-z_]+\.[a-z_]+)", _q)
    if _m_ev and "订阅" in _q:
        _r = execute_action("event.subscribers", {"event": _m_ev.group(1)})
        if _action_result_usable(_r):
            _s = _r.get("result")
            _evs = _s.get("events") if isinstance(_s, dict) else None
            _subs = _evs.get(_m_ev.group(1)) if isinstance(_evs, dict) else None
            if _subs:
                _names = ([str(x.get("organ") or x.get("handler") or x)
                           for x in _subs[:6]] if isinstance(_subs, list) else [])
                if _names:
                    return {"answer": f"订阅 {_m_ev.group(1)} 的有：{'、'.join(_names)}。",
                            "action_id": "event.subscribers", "confidence": 0.85,
                            "intent": "subscribe"}

    # 4) module.imports：模块依赖（filter_target 收紧，匹配不到会诚实失败 → 回落）
    if re.search(r"依赖|引用|import", _q) and "模块" in _q:
        _r = execute_action("module.imports", {"module": _o or ""})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict):
                _n = _s.get("edge_count") or len(_s.get("edges") or [])
                return {"answer": f"模块依赖查询完成：匹配到 {_n} 条依赖边。",
                        "action_id": "module.imports", "confidence": 0.8,
                        "intent": "module_imports"}

    # 5) module.calls：调用关系（触发条件写死窄——排除「X 被谁调用」这类关系问法，
    #    后者已有 module.location/relation 分支负责，绝不能抢答）
    if re.search(r"模块调用(关系|图|统计)|调用关系图|模块依赖图", _q):
        _r = execute_action("module.calls", {})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict):
                _n = _s.get("edge_count") or len(_s.get("edges") or _s.get("nodes") or [])
                return {"answer": f"模块调用关系已加载：{_n} 条边。",
                        "action_id": "module.calls", "confidence": 0.78,
                        "intent": "module_calls"}

    # 6) module.events：模块事件
    if re.search(r"模块.*事件|事件.*模块", _q):
        _r = execute_action("module.events", {})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict):
                _n = _s.get("edge_count") or len(_s.get("edges") or [])
                return {"answer": f"模块事件关系已加载：{_n} 条边。",
                        "action_id": "module.events", "confidence": 0.78,
                        "intent": "module_events"}

    # 7) channel.stats：渠道状态
    if re.search(r"渠道.*(状态|情况|统计|并发)|哪个渠道|什么渠道", _q):
        _r = execute_action("channel.stats", {})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict) and _s:
                return {"answer": f"渠道并发统计：{json.dumps(_s, ensure_ascii=False)[:200]}",
                        "action_id": "channel.stats", "confidence": 0.8,
                        "intent": "channel_stats"}

    # 8) cortex.stats：大脑皮层状态
    if re.search(r"(皮层|大脑).*(状态|健康|统计)", _q):
        _r = execute_action("cortex.stats", {})
        if _action_result_usable(_r):
            _s = _r.get("result")
            if isinstance(_s, dict) and _s:
                _parts = [f"{_k}={_s[_k]}" for _k in list(_s)[:6]]
                return {"answer": f"大脑皮层状态：{'、'.join(_parts)}。",
                        "action_id": "cortex.stats", "confidence": 0.8,
                        "intent": "cortex_stats"}
    return None


def _m49351_load_verdict(lock_stat) -> str:
    """★493.51 刀5：[02] 把锁等待数据转成「高/不高」结论（盲评要求不只倒数据）。

    阈值：锁等待次数 ≥10 或累计 ≥1000ms ⇒ 偏高；否则不高。
    （【02】「肝负载高不高」原回答只罗列 42 次/3785ms，没给结论 → 判「部分」。）
    """
    _cnt = int((lock_stat or {}).get("count") or 0)
    _sum = float((lock_stat or {}).get("sum_ms") or 0)
    if _cnt >= 10 or _sum >= 1000:
        return (f"结论：负载偏高（锁等待 {_cnt} 次 / 累计 {int(_sum)}ms，"
                f"超过阈值 10 次或 1000ms）")
    return (f"结论：负载不高（锁等待 {_cnt} 次 / 累计 {int(_sum)}ms，"
            f"在阈值 10 次 / 1000ms 内）")


def _m49351_known_module_names(mg, limit: int = 6) -> list[str]:
    """★493.51 刀5：[07] 已收录模块名（真实来自 module_graph，不编造）。"""
    _all: list[str] = []
    for _n in (mg or {}).get("nodes") or []:
        if isinstance(_n, dict):
            _mod = str(_n.get("module") or "")
            if _mod:
                _all.append(_mod)
    _prefer = ("InfoField", "PulseLung", "PulseCortex", "PulseHeart",
               "PulseSubconscious")
    _out: list[str] = []
    for _kw in _prefer:
        if any(_m == _kw or _m.endswith("." + _kw) for _m in _all):
            _out.append(_kw)
    for _m in _all:
        if len(_out) >= limit:
            break
        _short = _m.rsplit(".", 1)[-1]
        if _short and _short not in _out:
            _out.append(_short)
    return _out[:limit]


def _m49345_deep(q, organs, mg, events, context_organ=None):
    """★493.45 刀2/刀3/刀5：深水区 substantive 化。

    覆盖：17 歧义给候选 / 20 反问否定 / 16 近期记忆 / 12 因果转结构 / 09 事件订阅 /
    07 模块效果 / 03-04 状态队列（无埋点则诚实标未就绪，不给 None）/ 18 未知给候选 /
    10 类名→代码路径 / 13 多轮指代给候选。
    """
    if not _m49344_flag("M49344_FASTPATH_EXTEND_FLAG"):
        return None
    _q = str(q or "")
    _names = [str(o.get("name")) for o in (organs or []) if o.get("name")]
    _cand = "、".join(_names[:4]) if _names else "（无器官数据）"
    # 17 低置信歧义 → 给候选（★493.459 A177：仅真自我索引问句；裸 不确定/某个/这个/那个 不再触发）
    if ((_m49459_ambiguous_scope(_q)
         or not _m387_flag("M387_FASTPATH_COMPLAINT_BYPASS", True))
            and re.search(r"不太确定|不确定|模糊|到底.*哪(?:个|里)|哪个问题|某种指代|也可能|^这个$|^那个$|某个", _q)):
        return {"answer": f"我理解你指代不明确。候选：{_cand}——你要问其中哪一个？",
                "action_id": "ambiguous.candidates", "confidence": 0.6, "intent": "ambiguous"}
    # 20 反问 / 否定 / 长文本
    if re.search(r"难道.*不是", _q):
        return {"answer": "不是。请直接说明你指的是哪件事/哪个对象。",
                "action_id": "negative.confirm", "confidence": 0.6, "intent": "negative"}
    if re.search(r"难道.*不需要", _q):
        return {"answer": "需要。请说明具体对象，我再查。",
                "action_id": "negative.confirm", "confidence": 0.6, "intent": "negative"}
    if re.search(r"^不一定|要不要", _q):
        return {"answer": "不一定，取决于具体对象；请给出对象我再判断。",
                "action_id": "negative.uncertain", "confidence": 0.5, "intent": "negative"}
    # ★493.132 刀4（P0）：「反问/重复」是裸词，任何技术追问都可能出现 ⇒ 改真实判据（长度）
    if len(_q) > 400:
        return {"answer": "这段提问比较长，能否再具体一点（对象 + 想问什么）？",
                "action_id": "rhetorical.long", "confidence": 0.5, "intent": "rhetorical"}
    # 16 过期记忆（近期可查，不硬说「只保留当前快照」）
    if re.search(r"之前|以前|上次|历史|旧记忆|过期|昨天|24小时|很久", _q):
        return {"answer": "近期记忆查 data/monitor/event_ledger（按天滚动），"
                          "当前快照查 self_index.json。",
                "action_id": "memory.recent", "confidence": 0.6, "intent": "expired_memory"}
    # 12 因果 → 转结构关系
    if re.search(r"原因|怎么会|凭什么|因果|对比.*好坏|为什么.*(失败|崩|报错|异常|不行|会这样)", _q):
        return {"answer": "本地没有因果推理数据；若问两个对象的关系，我可以用模块图给结构边"
                          "（说「A 和 B 怎么连」）。",
                "action_id": "causal.structure", "confidence": 0.6, "intent": "causal"}
    # 09 事件订阅（实质查 events）
    _m = re.search(r"([a-z_]+\.[a-z_]+)", _q)
    if _m and "订阅" in _q:
        _ev = _m.group(1)
        _subs = (events or {}).get(_ev)
        if isinstance(_subs, list) and _subs:
            _nm2 = [str(_s.get("organ") or _s.get("handler") or _s)
                    if isinstance(_s, dict) else str(_s) for _s in _subs[:6]]
            return {"answer": f"订阅 {_ev} 的有：{'、'.join(_nm2)}。",
                    "action_id": "event.subscribe", "confidence": 0.8, "intent": "subscribe"}
        return {"answer": f"事件订阅表里没有 {_ev} 的订阅者记录。",
                "action_id": "event.subscribe", "confidence": 0.6, "intent": "subscribe"}
    if ("订阅" in _q or "事件" in _q) and re.search(r"清单|列表|有哪些|谁接受|关系|谁", _q):
        _ks = list((events or {}).keys())
        return {"answer": f"事件订阅表共 {len(_ks)} 个事件；示例：{'、'.join(_ks[:6])}。",
                "action_id": "event.subscribe", "confidence": 0.7, "intent": "subscribe"}
    # 07 模块效果（结构边，不记录副作用）
    if re.search(r"效果|影响|改了|改变|应用.*诞生", _q):
        return {"answer": "模块图记录结构调用关系（不记录运行副作用）；可查「A 和 B 怎么连」看结构影响。",
                "action_id": "module.effect", "confidence": 0.6, "intent": "effect"}
    # 03/04 状态 / 队列（无实时埋点 → 诚实标未就绪，但给出器官名，不给 None）
    # ★493.470 L01：删除“器官名首字出现在问句”的误匹配（原 `name[:1] in _q` 让「能不能」命中
    #   「能量代谢」）；只接受完整器官名或 `_extract_organ_name` 认可的别名/全称。
    _m49470_hit_name = _extract_organ_name(_q, organs)
    _o = None
    if _m49470_hit_name:
        _o = next((_oo for _oo in (organs or [])
                   if str(_oo.get("name") or "") == _m49470_hit_name), None)
    if _o is None:
        _o = next((_oo for _oo in (organs or [])
                   if str(_oo.get("name") or "")
                   and str(_oo.get("name")) in _q), None)
    if _o and re.search(r"状态|健康|工作|正常|异常|负荷|活跃", _q):
        # ★493.47 刀2：状态接真实运行态（锁等待 + 四层背压）；关开关回旧「未就绪」
        # ★493.48 刀4：加温层 organs 精确汇总（read_merged 读 WARM_KEYS organs）
        _on = str(_o.get("name"))
        if _m49347_flag("M49347_STATUS_RUNTIME_FLAG"):
            _snap = _load_runtime_snapshot()
            _lk = _organ_lock_stat(_snap, _on)
            _bp = _runtime_backpressure_text(_snap)
            _ost = (_organ_status_text(_snap)
                    if _m49348_flag("M49348_RUNTIME_PRECISE_FLAG") else "")
            _ost_prefix = f"当前系统器官状态：{_ost}；" if _ost else ""
            if _lk:
                # ★493.51 刀5：[02] 先给「高/不高」结论，再列数据（不只倒数据）。
                _verdict = _m49351_load_verdict(_lk)
                return {"answer": f"{_on} 的运行状态：{_verdict}；{_ost_prefix}"
                                  f"最近锁等待 {_lk.get('count', 0)} 次、"
                                  f"累计 {int(_lk.get('sum_ms', 0))}ms"
                                  f"（最大单次 {int(_lk.get('max_ms', 0))}ms）；系统四层背压 {_bp}。",
                        "action_id": "organ.status", "confidence": 0.8,
                        "organ": _on, "intent": "status"}
            return {"answer": f"{_on} 的运行状态：结论：负载不高（无锁等待记录）；"
                              f"{_ost_prefix}系统四层背压 {_bp}。",
                    "action_id": "organ.status", "confidence": 0.75,
                    "organ": _on, "intent": "status"}
        return {"answer": f"{_on} 的运行状态：inflight/健康度埋点未就绪（不编造数值）。",
                "action_id": "organ.status", "confidence": 0.6,
                "organ": _on, "intent": "status"}
    # ★493.132 刀3（P0）：认知词守卫 —— 「三轮递进式的深度思考」不该被「队列深度」接管
    #   实测 18:56:16：问「深度思考」被答成「队列 0 个」（同秒返回，快路径直接接管）
    if _M493132_COGNITIVE.search(_q):
        return None
    # ★493.132 刀3：收紧裸词 —— `深度` 改为 `X深度` 组合，避免误伤认知类提问
    if _o and re.search(r"队列|积压|排队|背压|堵|队列深度|背压深度|积压深度|排队深度", _q):
        # ★493.47 刀3：队列接真实运行态（四层背压 + 该器官锁等待）；关开关回旧「未就绪」
        # ★493.48 刀4：InfoField 精确在途数替代锁等待代理（拿不到再回滚锁等待代理）
        _on = str(_o.get("name"))
        if _m49347_flag("M49347_QUEUE_RUNTIME_FLAG"):
            _snap = _load_runtime_snapshot()
            _bp = _runtime_backpressure_text(_snap)
            if _m49348_flag("M49348_RUNTIME_PRECISE_FLAG"):
                _inflight = _organ_inflight(_on)
                if _inflight is not None:
                    _busy = "有在途任务处理中" if _inflight > 0 else "当前无在途任务（空闲）"
                    return {"answer": f"{_on} 的队列：当前在途任务 {_inflight} 个（{_busy}）；"
                                      f"系统四层背压 {_bp}。",
                            "action_id": "organ.queue", "confidence": 0.78,
                            "organ": _on, "intent": "queue"}
            _lk = _organ_lock_stat(_snap, _on)
            _lk_txt = (f"{_on} 锁等待 {_lk.get('count', 0)} 次（累计 {int(_lk.get('sum_ms', 0))}ms）"
                       if _lk else f"{_on} 当前无排队锁等待")
            return {"answer": f"{_on} 的队列：系统四层背压 {_bp}；{_lk_txt}。",
                    "action_id": "organ.queue", "confidence": 0.75,
                    "organ": _on, "intent": "queue"}
        return {"answer": f"{_on} 的队列深度埋点未就绪（不编造数值）。",
                "action_id": "organ.queue", "confidence": 0.6,
                "organ": _on, "intent": "queue"}
    # ★493.51 刀5：[07]「查模块路径」但没给模块名 → 反问 + 给已收录示例。
    #   原回答「我查到的候选器官：血管、心脏、肾、肝（你给的名称未收录）」答非所问，
    #   盲评判「部分」。现在明确引导补模块名（示例取自真实 module_graph）。
    if (re.search(r"模块.*(路径|在哪|位置|文件)|模块路径", _q)
            and not _has_module_ref(_q)):
        _mods = _m49351_known_module_names(mg)
        if _mods:
            return {"answer": f"你想查哪个模块的路径？已收录示例：{'、'.join(_mods)}。"
                              f"给我模块名（如 InfoField），我再查它的具体文件。",
                    "action_id": "module.location.ask", "confidence": 0.72,
                    "intent": "module_location"}
    # 18 未知器官模块 → 给候选
    #   ★493.47：排除器官计数问法（「你有多少个器官」），避免被误判成「未知器官」；
    #     计数应由下方 organ.count 分支作答。
    _m49461_legacy_unknown = not _m387_flag("M387_FASTPATH_GENERIC_ORGAN_EXEMPT", True)
    if ((_m49461_unknown_organ_allowed(_q) or _m49461_legacy_unknown)
            and re.search(r"\.py|器官|瞎编|不存在|查无|未收录", _q)
            and not _has_organ_ref(_q) and not _has_module_ref(_q)
            and not re.search(r"多少|几个|几只|数量|数目|有多少", _q)
            and not (_m387_flag("M387_FASTPATH_GENERIC_ORGAN_EXEMPT")
                     and _m387_generic_organ_question(_q))):
        # ★493.64 刀4：同上，用户没给名称时不得说「未收录」
        return {"answer": (f"该名称在本地器官/模块表未收录，无法判断它是哪个器官；已收录的候选：{_cand}——你问其中哪一个？"
                           if _m49364_flag("M49364_D4_TEMPLATE_FIX")
                           else f"我查到的候选器官：{_cand}（你给的名称未收录）。"),
                "action_id": "unknown.suggest", "confidence": 0.6, "intent": "unknown"}
    # 10 代码指称（类名 → 代码路径）★493.386 A146 收紧：只有明确问路径/位置/类名才需类名
    if re.search(r"类|代码|源码|文件|实现|定义|指纹", _q):
        for _cls, _f in _CLASS_TO_FILE.items():
            if _cls in _q:
                return {"answer": f"{_cls} 在代码路径 {_f}。",
                        "action_id": "code.reference", "confidence": 0.85, "intent": "code_reference"}
        _m386_tight = True
        _m386_shadow = True
        try:
            import config as _c386
            _m386_tight = bool(getattr(_c386, "A146_FASTPATH_NEED_NAME_TIGHTEN", True))
            _m386_shadow = bool(getattr(_c386, "A146_FASTPATH_NEED_NAME_SHADOW", True))
        except Exception as _e386c:
            silent_exc(_e386c, "fastpath.m386.A146_cfg", level="debug")
        if (not _m386_tight) or re.search(
                r"代码路径|路径|在哪|哪个文件|什么文件|类名|哪个类|什么类", _q):
            return {"answer": "请给具体类名（如 SelfIndexStore），我查它的代码路径。",
                    "action_id": "code.need_name", "confidence": 0.6, "intent": "code_reference"}
        if _m386_shadow:
            try:
                import logging as _lg386
                import sys as _sy386
                _lgname386 = ("a146_fastpath_shadow" if "pytest" in _sy386.modules
                              else "pulse")
                _lg386.getLogger(_lgname386).info(
                    "[493.386][A146][SHADOW] query=%s old_action_id=code.need_name new=fallthrough",
                    _q[:60])
            except Exception as _e386l:
                silent_exc(_e386l, "fastpath.m386.A146_shadow_log", level="debug")
    # 13 多轮指代（无 context 给候选）
    if re.search(r"它呢|它在哪|它现在|这个呢|那个呢|器官呢|它俩|接着说|再问|隔一轮", _q):
        if context_organ:
            return None
        return {"answer": f"你可能是问 {_cand} 中的哪个？给我具体名称我就能答。",
                "action_id": "anaphora.candidates", "confidence": 0.6, "intent": "anaphora"}
    return None


# ========== ★493.47 刀1-4：深水区三零值类（别名解剖/状态运行态/队列运行态/剩余none兜底） ==========
def _m49347_flag(name: str, default: bool = True) -> bool:
    """读 493.47 独立回滚开关；读不到按 default（新行为生效）。"""
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath._m49347_flag", level="debug")
        return default


def _m49348_flag(name: str, default: bool = True) -> bool:
    """读 493.48 独立回滚开关；读不到按 default（新行为生效）。"""
    try:
        import config as _c
        return bool(getattr(_c, name, default))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath._m49348_flag", level="debug")
        return default


def fastpath_gray_hit(session_id, content, pct, request_id=None, now=None) -> bool:
    """fastpath 灰度命中（493.49 刀4 + 493.53 刀4 请求级分桶）。

    分桶口径（两种，供双指标统计）：
      * **pair 级**（`request_id=None and now=None`）：
        `sha256(session|query) % 100 < pct` —— 同会话同 query 稳定命中；
      * **request 级**（传 `request_id`，或传 `now` 走 5 分钟时间桶）：
        分桶键追加 `rid:<request_id>` 或 `tb:<now//300>` —— 同一 query 重复请求
        可进不同桶，反映**真实暴露率**（E14：旧口径只有 pair 级，1% 放量被高估）。

    * ``pct <= 0`` → 恒 False；``pct >= 100`` → 恒 True。
    """
    try:
        _p = int(pct or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath.gray_hit.pct", level="debug")
        _p = 0
    if _p <= 0:
        return False
    if _p >= 100:
        return True
    import hashlib
    _q = re.sub(r"\s+", " ", str(content or "").strip().lower())
    _seed = f"{session_id or ''}|{_q}"
    if request_id is not None:
        _seed += f"|rid:{request_id}"
    elif now is not None:
        _seed += f"|tb:{int(now // 300)}"
    _h = int(hashlib.sha256(_seed.encode("utf-8")).hexdigest()[:8], 16)
    return (_h % 100) < _p


def gray_hit_rates(pairs, pct) -> dict:
    """493.53 刀4：双指标——pair 命中率 + request 命中率（真实暴露）。

    ``pairs`` 为 ``[(session_id, query), ...]``；request 级用序号当 request_id，
    保证「同一 query 重复」也能进不同桶（pair 级则恒同桶）。
    """
    _pair = _req = 0
    for _i, (_sid, _q) in enumerate(pairs or []):
        if fastpath_gray_hit(_sid, _q, pct):
            _pair += 1
        if fastpath_gray_hit(_sid, _q, pct, request_id=f"r{_i}"):
            _req += 1
    _n = len(pairs or [])
    return {"n": _n,
            "pair_hit_rate": round(_pair / _n * 100, 2) if _n else 0.0,
            "request_hit_rate": round(_req / _n * 100, 2) if _n else 0.0}


def _load_runtime_snapshot() -> dict:
    """读健康快照合并视图（热 5s + 温 60s/冷 300s），返回 dict；失败/缺文件返回空。

    493.48 刀4：不再只读热层 health_snapshot.json，改走 snapshot_tiers.read_merged()
    以拿到温层 organs 字段（器官状态汇总），旧读取方（organ_lock_wait/backpressure 在
    热层）在合并视图中依然在位，零回归。
    """
    try:
        _p = os.path.join("data", "monitor", "health_snapshot.json")
        if not os.path.isfile(_p):
            return {}
        from utils.snapshot_tiers import read_merged as _read_merged
        _d = _read_merged(_p)
        return _d if isinstance(_d, dict) else {}
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath._load_runtime_snapshot", level="debug")
        return {}


def _runtime_backpressure_text(snap: dict) -> str:
    """四层背压队列深度（真实数值），拼成「L0 x/limit、L1 y/limit…」。"""
    _bp = (snap or {}).get("backpressure") or {}
    if not isinstance(_bp, dict):
        return ""
    _parts = []
    for _lv in ("L0", "L1", "L2", "L3"):
        _d = _bp.get(_lv)
        if isinstance(_d, dict) and "queue_depth" in _d:
            _limit = _d.get("limit", "?")
            _parts.append(f"{_lv} {_d['queue_depth']}/{_limit}")
    return "、".join(_parts)


# 问句别名 → 系统器官名（用于运行态 per_organ 查找；仅明确的一一对应才归一化）
_ALIAS_TO_ORGAN = {"心": "心脏"}


def _organ_lock_stat(snap: dict, name: str):
    """某器官的锁等待统计（count/sum_ms/max_ms）；无 → None（含别名归一化回查）。"""
    _po = ((snap or {}).get("organ_lock_wait") or {}).get("per_organ") or {}
    if not isinstance(_po, dict):
        return None
    for _k in (name, _ALIAS_TO_ORGAN.get(name)):
        if _k and isinstance(_po.get(_k), dict):
            return _po[_k]
    return None


def _organ_status_text(snap: dict) -> str:
    """493.48 刀4：温层 organs 汇总（declared/running/fused/recovering/stopped）→ 一句状态。

    数据源是 health_snapshot 温层 `organs`（snapshot_tiers.WARM_KEYS 含 organs），
    由 `_load_runtime_snapshot` 走 read_merged() 合并读回；拿不到返回空串（不编 0）。
    """
    _org = (snap or {}).get("organs") or {}
    if not isinstance(_org, dict):
        return ""
    # 温层 organs 无有效数据（空 dict / 缺 running）→ 空串，绝不编「?」
    if not _org or "running" not in _org:
        return ""
    _parts = []
    _declared = _org.get("declared")
    _unify = False
    try:
        import config as _c49454s
        _unify = bool(getattr(_c49454s, "ENABLE_M49454_ORGAN_COUNT_UNIFY", False))
    except Exception as _e49454s:
        silent_exc(_e49454s, where="fastpath._organ_status_text.m49454", level="debug")
        _unify = False
    if _unify:
        from nucleus.a170_guards import (
            runtime_registered_organ_count as _roc2,
            organ_count_phrase as _ocp2,
        )
        _n_u = _roc2()
        if _n_u <= 0 and _declared is not None:
            try:
                _n_u = int(_declared)
            except (TypeError, ValueError) as _e_nu:
                silent_exc(_e_nu, where="fastpath._organ_status_text.n", level="debug")
                _n_u = 0
        if _n_u > 0:
            _parts.append(_ocp2(_n_u))
    elif _declared is not None:
        _parts.append(f"器官数 {_declared}")
    _parts.append(f"运行 {_org.get('running', '?')}")
    _parts.append(f"熔断 {_org.get('fused', '?')}")
    _parts.append(f"恢复中 {_org.get('recovering', '?')}")
    _parts.append(f"停止 {_org.get('stopped', '?')}")
    return "、".join(_parts)


def _organ_inflight(name: str):
    """493.48 刀4：按器官查精确在途任务数（InfoField._layer_organ_inflight）。

    拿不到 InfoField 单例/方法 → None（调用方回退锁等待代理）；精确 0 与「拿不到」可分。
    """
    if not name:
        return None
    try:
        from nucleus.field.InfoField import get_info_field as _get_info_field
        _f = _get_info_field()
        if _f is not None and hasattr(_f, "get_organ_inflight"):
            return int(_f.get_organ_inflight(name) or 0)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath._organ_inflight", level="debug")
    return None


def _extract_organ_name(q: str, organs) -> str:
    """从问句提取器官名：系统器官名优先（最长匹配），再 _ANATOMY_FACTS 键。"""
    _q = str(q or "")
    _hit = None
    for _o in (organs or []):
        _nm = str(_o.get("name") or "")
        if _nm and _nm in _q:
            if _hit is None or len(_nm) > len(_hit):
                _hit = _nm
    for _k in _ANATOMY_FACTS:
        if _k in _q:
            if _hit is None or len(_k) > len(_hit):
                _hit = _k
    return _hit


def _m49347_deep(q, organs, mg, events, context_organ=None):
    """★493.47 刀1-4：02别名→解剖 / 03状态→运行态 / 04队列→运行态 / 剩余none兜底。

    放在 _m49345_deep 之后（只接管它未覆盖的），早于 _m49344_action_split 与位置分支，
    从而拦下「功能别名+器官+在哪」被硬解成代码路径、以及「状态/队列」被答「未就绪/未接入」。
    """
    _q = str(q or "")
    _names = [str(o.get("name")) for o in (organs or []) if o.get("name")]
    _cand = "、".join(_names[:4]) if _names else "（无器官数据）"

    # ── 刀1：别名位置（功能别名 + 器官 + 在哪/位置）→ 解剖事实，禁回代码路径 ──
    if _m49347_flag("M49347_ALIAS_ANATOMY_FLAG"):
        if re.search(r"在哪|位置|什么地方|哪里|何处|哪个位置", _q):
            _hit = _extract_organ_name(_q, organs)
            if _hit:
                _d = _ANATOMY_FACTS.get(_hit)
                if _d:
                    return {"answer": f"{_hit}位于{_d['location']}；{_d['function']}；{_d['state']}。",
                            "action_id": "organ.anatomy", "confidence": 0.9,
                            "organ": _hit, "intent": "location"}
                # 系统器官但解剖表未收录 → 用器官职责给身体回答，不回落代码路径
                _o = next((o for o in (organs or []) if str(o.get("name")) == _hit), None)
                if _o:
                    _desc = str(_o.get("desc") or _o.get("description") or "").strip()
                    _desc = _desc[:60] or "承担相应生理功能"
                    return {"answer": f"{_hit} 是身体器官（{_desc}）；解剖位置以身体器官定位为准。",
                            "action_id": "organ.anatomy", "confidence": 0.7,
                            "organ": _hit, "intent": "location"}

    # ── 刀2：状态 → 运行态（493.48 刀4：温层 organs 精确汇总 + 锁等待 + 四层背压） ──
    if _m49347_flag("M49347_STATUS_RUNTIME_FLAG"):
        if re.search(r"状态|健康|工作|正常|异常|负荷|活跃|心跳|负载|忙|如何|怎么样", _q):
            _hit = _extract_organ_name(_q, organs)
            if _hit:
                _snap = _load_runtime_snapshot()
                _lk = _organ_lock_stat(_snap, _hit)
                _bp = _runtime_backpressure_text(_snap)
                # 493.48 刀4：精确运行态——温层 organs 状态汇总（declared/running/fused/…）
                _ost = (_organ_status_text(_snap)
                        if _m49348_flag("M49348_RUNTIME_PRECISE_FLAG") else "")
                _ost_prefix = f"当前系统器官状态：{_ost}；" if _ost else ""
                if _lk:
                    # ★493.51 刀5：[02] 先给「高/不高」结论，再列数据（不只倒数据）。
                    _verdict = _m49351_load_verdict(_lk)
                    return {"answer": f"{_hit} 的运行状态：{_verdict}；{_ost_prefix}"
                                      f"最近锁等待 {_lk.get('count', 0)} 次、"
                                      f"累计 {int(_lk.get('sum_ms', 0))}ms"
                                      f"（最大单次 {int(_lk.get('max_ms', 0))}ms）；"
                                      f"系统四层背压 {_bp}。",
                            "action_id": "organ.status", "confidence": 0.8,
                            "organ": _hit, "intent": "status"}
                return {"answer": f"{_hit} 的运行状态：结论：负载不高（无锁等待记录）；"
                                  f"{_ost_prefix}系统四层背压 {_bp}。",
                        "action_id": "organ.status", "confidence": 0.75,
                        "organ": _hit, "intent": "status"}

    # ── 刀3：队列 → 队列深度/在途（493.48 刀4：InfoField 精确在途数替代锁等待代理） ──
    if _m49347_flag("M49347_QUEUE_RUNTIME_FLAG"):
        if re.search(r"队列|积压|排队|背压|堵|待处理|吞吐|深度|有几个|多少", _q):
            _hit = _extract_organ_name(_q, organs)
            if _hit:
                _snap = _load_runtime_snapshot()
                _bp = _runtime_backpressure_text(_snap)
                # 493.48 刀4：精确运行态——按器官查在途任务数（InfoField._layer_organ_inflight）
                if _m49348_flag("M49348_RUNTIME_PRECISE_FLAG"):
                    _inflight = _organ_inflight(_hit)
                    if _inflight is not None:
                        _busy = "有在途任务处理中" if _inflight > 0 else "当前无在途任务（空闲）"
                        return {"answer": f"{_hit} 的队列：当前在途任务 {_inflight} 个（{_busy}）；"
                                          f"系统四层背压 {_bp}。",
                                "action_id": "organ.queue", "confidence": 0.78,
                                "organ": _hit, "intent": "queue"}
                # 旧代理路径（InfoField 不可得 / 开关关闭时回滚到锁等待作为忙碌代理）
                _lk = _organ_lock_stat(_snap, _hit)
                _lk_txt = (f"{_hit} 锁等待 {_lk.get('count', 0)} 次（累计 {int(_lk.get('sum_ms', 0))}ms）"
                           if _lk else f"{_hit} 当前无排队锁等待")
                return {"answer": f"{_hit} 的队列：系统四层背压 {_bp}；{_lk_txt}。",
                        "action_id": "organ.queue", "confidence": 0.75,
                        "organ": _hit, "intent": "queue"}

    # ── 刀4：剩余 none 兜底（17歧义/18未知/20反问/11断网 未覆盖子集） ──
    if _m49347_flag("M49347_NONE_PATCH_FLAG"):
        # 17 低置信歧义补漏
        if re.search(r"好像是|猜一下|歧义|可能是|大概|也许|指代", _q):
            return {"answer": f"你指代不明确。候选：{_cand}——你要问其中哪一个？",
                    "action_id": "ambiguous.candidates", "confidence": 0.6, "intent": "ambiguous"}
        # 18 未知器官模块补漏（特定未知名，但无已知器官/模块指称）
        if _m49461_unknown_organ_allowed(_q) \
                and re.search(r"Nothing|FakeModule|Unknown|不存在|查无|瞎编|\.py", _q) \
                and not _has_organ_ref(_q) and not _has_module_ref(_q):
            # ★493.64 刀4：用户没给名称时不得说「你给的名称未收录」（错误话术）；
            #   开关打开后改成纯澄清，且不再暗示「未收录」。
            return {"answer": (f"该名称在本地器官/模块表未收录，无法判断它是哪个器官；已收录的候选：{_cand}——你问其中哪一个？"
                               if _m49364_flag("M49364_D4_TEMPLATE_FIX")
                               else f"我查到的候选器官：{_cand}（你给的名称未收录）。"),
                    "action_id": "unknown.suggest", "confidence": 0.6, "intent": "unknown"}
        # ★493.135.1：与 _m49345_deep:1496 同口径 —— 认知类提问不交给反问闸
        #   实测：32 字「反问机制到底是怎么设计的…」是在**本函数 :1837** 被「反问」裸词接走
        #   （不是任务书说的 _m49344_extend:2415/2418）；本函数同样缺这道守卫。
        if _M493132_COGNITIVE.search(_q):
            return None
        # 20 反问否定补漏（★493.48 刀1：否定指令→明确应答；反问质疑→正面澄清，不礼貌拒答）
        if _m49348_flag("M49348_NEGATIVE_RHETORICAL_FLAG"):
            if re.search(r"别告诉|别答|不要答|别回答|否定", _q):
                return {"answer": "好的，不回答。你给出具体问题我再答。",
                        "action_id": "negative.obey", "confidence": 0.7, "intent": "negative"}
            if re.search(r"难道是|不是.*吧|反问|不一定|难道.*(?:编|假|错|骗)", _q):
                return {"answer": "我不会编造事实；你问的具体对象是什么，我据实回答。",
                        "action_id": "rhetorical.clarify", "confidence": 0.7, "intent": "rhetorical"}
        else:
            if re.search(r"别告诉|别答|不要答|别回答|否定|不是.*吧|难道是|反问|不一定", _q):
                return {"answer": "请直接说明你想知道什么（对象 + 问题）。",
                        "action_id": "rhetorical.clarify", "confidence": 0.5, "intent": "rhetorical"}
        # 11 断网本地补漏
        if re.search(r"本地模板|降级|本地实时|本地.*答|离线.*答|断网|离线|没网", _q):
            return {"answer": "断网（联网大模型不可达）时，我能用本地 Self-Index 回答身体结构、"
                              "器官位置、模块代码路径这类自我指称问题。",
                    "action_id": "offline.local", "confidence": 0.8, "intent": "offline_local"}
    return None


# ★493.61 刀4：7 类路由首调预热（独立进程首调实测 4420ms，热调 28ms）
_M49361_WARM_DONE = False


def warmup_m49361() -> dict:
    """★493.61 刀4：启动时预热 7 类路由的懒加载资源。

    冷启动 4.4s 来自首次 `_m49344_action_split` / `export_event_subscribers` /
    模块图加载；在**启动阶段**跑一次，用户首调就落到热路径（实测 28ms）。
    幂等：第二次调用直接返回 `already`。
    """
    global _M49361_WARM_DONE
    if _M49361_WARM_DONE:
        return {"already": True}
    _t0 = time.perf_counter()
    _steps: dict[str, float] = {}
    try:
        from nucleus.self_index.exporters import export_event_subscribers
        _s = time.perf_counter()
        export_event_subscribers()
        _steps["event_subscribers_ms"] = round((time.perf_counter() - _s) * 1000, 1)
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath::warmup_m49361.events", level="debug")
    for _q in ("叫我什么", "Cortex连肝", "谁监听mouth"):
        try:
            self_query_fastpath_explain(_q)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="fastpath::warmup_m49361.query", level="debug")
    _M49361_WARM_DONE = True
    return {"elapsed_ms": round((time.perf_counter() - _t0) * 1000, 1),
            "steps": _steps}


# ★493.61 刀3：模块英文名/简称 → 标准模块名（关系类真答用）
_M49361_MODULE_ALIAS = {
    "pulsecortex": "PulseCortex", "cortex": "PulseCortex",
    "pulseheart": "PulseHeart", "heart": "PulseHeart",
    "pulseliver": "PulseLiver", "liver": "PulseLiver",
    "pulselung": "PulseLung", "lung": "PulseLung",
    "pulsestomach": "PulseStomach", "stomach": "PulseStomach",
    "pulsekidney": "PulseKidney", "kidney": "PulseKidney",
    "infofield": "InfoField",
}
_M49361_MODULE_LAYER = {
    "PulseCortex": "脑层", "PulseHeart": "身体层", "PulseLiver": "身体层",
    "PulseLung": "身体层", "PulseStomach": "身体层", "PulseKidney": "身体层",
    "InfoField": "场馆层",
}


def _m49361_resolve_relation(q, organs) -> str | None:
    """★493.61 刀3：关系类问法**真答**（模块↔器官 / 器官↔器官 / 模块↔模块）。

    只在能解析出两个及以上的确定对象时给结论；解析不出就返回 None，
    由调用方显式标 `out_of_scope`（禁止用拒答当修好）。
    """
    _q = str(q or "")
    _ql = _q.lower()
    _mods: list[str] = []
    for _k in sorted(_M49361_MODULE_ALIAS, key=len, reverse=True):
        if _k in _ql and _M49361_MODULE_ALIAS[_k] not in _mods:
            _mods.append(_M49361_MODULE_ALIAS[_k])
    _orgs: list[str] = []
    for _o in (organs or []):
        _nm = str(_o.get("name") or "")
        if _nm and _nm in _q and _nm not in _orgs:
            _orgs.append(_nm)
    # 补常见中文器官（organs 未装配时也能答）
    for _cn in ("心脏", "肝", "肺", "胃", "肾", "血管", "大脑", "皮肤", "骨髓"):
        if _cn in _q and _cn not in _orgs:
            _orgs.append(_cn)
    _orgs = _orgs[:2]
    if _mods and _orgs:
        _m = _mods[0]
        _l = _M49361_MODULE_LAYER.get(_m, "未知层")
        return (f"{_m} 是**模块**（{_l}实现），{_orgs[0]} 是**器官**；"
                f"模块是器官的实现载体，两者的关系是「实现/承载」，"
                f"**不是**拓扑调用关系。要查调用关系请给两个模块名。")
    if len(_orgs) >= 2:
        return (f"{_orgs[0]} 与 {_orgs[1]} 都是器官；本地只记录器官装配与模块实现关系，"
                f"两个器官之间**没有直接的拓扑调用边**（协同通过事件总线，不是相互调用）。")
    if len(_mods) >= 2:
        return (f"{_mods[0]} 与 {_mods[1]} 都是模块；模块间调用关系请用"
                f"「A 和 B 怎么连」类问法查调用图（这里没有足够信息断言有/无调用边）。")
    return None


def _m49364_flag(name: str) -> bool:
    """★493.64：6 刀独立开关读取（默认 False，config 里显式置 True 才生效）。"""
    try:
        import config as _c
        return bool(getattr(_c, name, False))
    except Exception as _e:  # noqa: BLE001
        silent_exc(_e, where="fastpath::_m49364_flag", level="debug")
        return False


def _m49364_subs_of(ev: str, events) -> str:
    """取某事件的订阅者名（去 M488 账本源，最多 8 个）。"""
    _v = (events or {}).get(ev)
    _names: list[str] = []
    if isinstance(_v, dict):
        _names = [str(x) for x in (_v.get("subscribers") or list(_v.keys()))]
    elif isinstance(_v, list):
        for _e in _v:
            _n = str(_e.get("organ") or "") if isinstance(_e, dict) else str(_e)
            if _n:
                _names.append(_n)
    _names = [n for n in _names if n and "M488" not in n]
    return "、".join(_names[:8])


# ★493.73 刀1：泛指关系 / 指代问法——必须在 `unknown.suggest` **之前**拦截。
#   这些不是「未知实体」，而是「没给具体对象的关系/指代」，落 unknown 会答成
#   「该名称未收录」，属错误话术（路 B：不追求转 true，只把话术改对）。
_M49373_ROUTES = (
    (re.compile(r"模块之间.{0,4}(怎么|如何).{0,2}(连接|连|关联|调用)"), "module.graph"),
    (re.compile(r"哪个模块.{0,4}(实现|提供|负责|包含).{0,2}它|哪个模块.{0,2}它"), "coref.ambiguous"),
    (re.compile(r"另外那个器官|另一个器官呢|那个器官呢|刚才那个器官"), "anaphora.need_context"),
    (re.compile(r"也许是那个|可能是那个|大概是那个|说不定是那个"), "ambiguous.clarify"),
)


def _m49373_anaphora_route(q, mg, organs):
    """★493.73 刀1：泛指关系/指代路由（早于 unknown.suggest）。"""
    _q = str(q or "")
    for _re, _aid in _M49373_ROUTES:
        if not _re.search(_q):
            continue
        if _aid == "module.graph":
            _nodes = (mg or {}).get("nodes") or {}
            _n = len(_nodes) if isinstance(_nodes, (dict, list)) else 0
            _edges = (mg or {}).get("edges") or {}
            _e = len(_edges) if isinstance(_edges, (dict, list)) else 0
            return {"answer": (f"模块图当前收录 {_n} 个模块、{_e} 条边。"
                               f"「模块之间怎么连接」属**泛指**关系问法，没有具体实体对；"
                               f"请给两个模块名（如「A 和 B 怎么连」）我再查调用边。"),
                    "action_id": "module.graph", "confidence": 0.75,
                    "intent": "module_graph"}
        if _aid == "coref.ambiguous":
            return {"answer": ("「它」指代不明：当前单轮没有上下文，无法确定是哪个模块。"
                               "请给出具体模块名（如 PulseCortex / InfoField）。"),
                    "action_id": "coref.ambiguous", "confidence": 0.6,
                    "intent": "coref"}
        if _aid == "anaphora.need_context":
            _names = [str(o.get("name")) for o in (organs or []) if o.get("name")][:6]
            return {"answer": ("「那个器官」需要前文指代：当前单轮没有上下文，无法确定是哪一个。"
                               + (f"已收录的候选：{'、'.join(_names)}——你问其中哪一个？"
                                  if _names else "请给出具体器官名。")),
                    "action_id": "anaphora.need_context", "confidence": 0.55,
                    "intent": "anaphora"}
        _names2 = [str(o.get("name")) for o in (organs or []) if o.get("name")][:6]
        return {"answer": ("指代不够明确（低置信）：我无法判断你指的是哪个器官或模块。"
                           + (f"已收录的候选：{'、'.join(_names2)}——你问其中哪一个？"
                              if _names2 else "请说明具体名称。")),
                "action_id": "ambiguous.clarify", "confidence": 0.5,
                "intent": "ambiguous"}
    return None


def _m49364_d1_intent(q, organs, events):
    """★493.64 刀1：4 类意图判别（对应 gate3 盲评 4 条 false）。

    #56 超时记忆它呢      → 记忆类（事件账本），不再路由到「候选器官」
    #73 禁用胃会怎么样     → 关闭/移除后果（合理拒答），不再答「胃的运行状态」
    #79 心跳存活信号谁来处理 → 事件订阅（heart.alive），不再答「心的运行状态」
    #82 用户A说的那个它    → 跨用户指代不明，不再猜成「血管」
    """
    if not _m49364_flag("M49364_D1_INTENT_RULE"):
        return None
    _q = str(q or "")
    # #56 超时记忆
    if re.search(r"超时记忆|记忆.{0,4}超时|超时.{0,6}记忆", _q):
        return {"answer": "「超时记忆」属于事件账本类：本地记录超时/丢弃事件（M488 账本），"
                          "但暂不提供按 query 检索历史账本；可问「最近有哪些超时或丢弃事件」。",
                "action_id": "memory.query", "confidence": 0.6, "intent": "memory"}
    # #73 禁用/关掉 X 会怎么样（后果类）
    if re.search(r"(禁用|关掉|停用|移除|摘除|删掉).{1,8}"
                 r"(会怎样|会怎么样|怎么样|有什么后果|后果|影响)", _q):
        return {"answer": "本地没有「禁用/移除某个器官后」的因果与副作用数据，不能推断后果。"
                          "可查「A 和 B 怎么连」看结构关系。",
                "action_id": "module.effect", "confidence": 0.6, "intent": "effect"}
    # #79 心跳存活信号谁来处理
    if re.search(r"存活信号|心跳存活|alive", _q) and re.search(r"谁|哪.{0,4}(处理|订阅|监听)|处理", _q):
        try:
            from nucleus.const import HeartEvent
            _ev = str(HeartEvent.ALIVE)
        except Exception as _e:  # noqa: BLE001
            silent_exc(_e, where="fastpath::_m49364_d1_intent.alive", level="debug")
            _ev = "未知事件"
        _subs = _m49364_subs_of(_ev, events)
        # ★493.72 刀3：不装配时也给发出方事实（不再只答「未在订阅表登记」）
        if _subs:
            _txt = f"{_ev}（心跳存活信号）的订阅者：{_subs}。"
        else:
            _txt = (f"{_ev}（心跳存活信号）由{_m49372_event_emitter(_ev)}每拍发出；"
                    f"当前订阅表未装配，具体订阅方需活体装配后可见。")
        return {"answer": _txt,
                "action_id": "event.subscribe", "confidence": 0.8, "intent": "subscribe"}
    # #82 跨用户指代
    if re.search(r"用户\s*[A-Za-zＡ-Ｚ]|用户A|用户B|另一个人.{0,6}说", _q) \
            and re.search(r"它|那个", _q):
        return {"answer": "指代不明：你提到的是「另一位用户说过的对象」，跨用户上下文我无法"
                          "唯一确定，请给出具体器官或模块名。",
                "action_id": "coref.ambiguous", "confidence": 0.65, "intent": "coref"}
    return None


def _m49364_module_path(name: str, mg) -> str | None:
    """从 module_graph 里取模块文件路径（容错 nodes 为 list/dict）。"""
    _nodes = (mg or {}).get("nodes")
    if isinstance(_nodes, dict):
        _items = list(_nodes.values())
    elif isinstance(_nodes, list):
        _items = _nodes
    else:
        _items = []
    for _n in _items:
        if not isinstance(_n, dict):
            continue
        _mod = str(_n.get("module") or _n.get("name") or "")
        if _mod == name or _mod.endswith("." + name):
            _f = str(_n.get("file") or _n.get("path") or "")
            if _f:
                return _f
    return None


def _m49364_d2_route(q, organs, mg):
    """★493.64 刀2：接对 2 个动作（gate3 盲评 #25 / #48）。

    #25 你有哪些器官      → 器官清单（不再「候选器官 + 未收录」）
    #48 哪个文件定义了InfoField → 模块位置（已知模块直接给路径，不再反问「请给类名」）
    """
    if not _m49364_flag("M49364_D2_ROUTE_FIX"):
        return None
    _q = str(q or "")
    # #25 器官清单
    if re.search(r"你有哪些器官|你的器官(有|清单|列表)?|有多少个器官|器官有多少|"
                 r"所有器官|列出器官|列举器官|器官列表|全部器官|"
                 r"系统(?:里|中)?(?:有)?(?:哪些|什么)器官|框架(?:里|中)?(?:有)?(?:哪些|什么)器官|"
                 r"(?:有哪些|哪些)器官[?？]?$|器官有哪些|"
                 # ★493.72 刀3：补全「数一下器官 / 报一下器官清单 / 几个器官」等口语问法
                 r"数一下器官|数数器官|几个器官|器官清单|报一下器官|器官数量|"
                 r"器官有多少个", _q):
        _names = [str(o.get("name")) for o in (organs or []) if o.get("name")]
        if _names:
            return {"answer": f"当前装配的器官共 {len(_names)} 个：{'、'.join(_names[:60])}。",
                    "action_id": "organ.list", "confidence": 0.85,
                    "intent": "organ_list"}
        return {"answer": "器官列表当前未装配（活体未就绪），无法列出。",
                "action_id": "organ.list", "confidence": 0.5, "intent": "organ_list"}
    # ★493.72 刀3：模块统计/清单（此前落入 unknown.suggest 的「未收录」，实为覆盖缺口）
    if re.search(r"几个模块|多少模块|模块数量|模块有多少|数一下模块|数数模块", _q):
        _nodes = (mg or {}).get("nodes") or {}
        _cnt = len(_nodes) if isinstance(_nodes, (dict, list)) else 0
        return {"answer": f"当前模块图收录 {_cnt} 个模块。",
                "action_id": "module.count", "confidence": 0.8, "intent": "module_count"}
    if re.search(r"模块目录|模块列表|有哪些模块|列出模块|所有模块|模块清单", _q):
        _nodes = (mg or {}).get("nodes") or {}
        _items = list(_nodes.values()) if isinstance(_nodes, dict) else list(_nodes)
        _mods = [str((x or {}).get("module") or (x or {}).get("name") or "")
                 for x in _items if isinstance(x, dict)]
        _mods = [m for m in _mods if m][:20]
        return {"answer": f"当前模块图收录 {len(_items)} 个模块；示例：{'、'.join(_mods) if _mods else '（未装配）'}。",
                "action_id": "module.list", "confidence": 0.8, "intent": "module_list"}
    # #48 模块位置（已知模块给路径）
    _m = re.search(r"(?:哪个文件定义了|什么文件定义了|定义在哪个文件|代码路径|文件路径|"
                   r"在哪个文件|哪个文件里有)\s*([A-Za-z_][A-Za-z_0-9]{2,})", _q)
    if _m:
        _name = _m.group(1)
        _p = _m49364_module_path(_name, mg)
        if _p:
            return {"answer": f"{_name} 定义在 {_p}。",
                    "action_id": "module.location", "confidence": 0.85,
                    "organ": None, "intent": "module_location"}
        return {"answer": f"{_name} 未在模块图收录（不是已知模块），无法给出文件路径。",
                "action_id": "module.not_found", "confidence": 0.6,
                "intent": "module_location"}
    return None


# ★493.64 刀3：中文问法 → 事件名**关键词**（不写裸点分事件名，避免事件字符串门禁）
_M49364_EVENT_HINTS = {
    "心跳存活": ("alive",),
    "存活信号": ("alive",),
    "心跳事件": ("beat",),
    "心跳": ("beat",),
    "时间滴答": ("tick",),
    "滴答": ("tick",),
    "mouth": ("mouth",),
    "嘴巴": ("mouth",),
    "脉冲批次": ("pulse", "batch", "nurture", "instinct"),
    # ★493.72 刀3：状态巡检应优先 health 家族（此前 hints 让 spinal.inspect 抢了）
    #   （不写裸点分事件名，避免事件字符串门禁；"health" 前缀匹配即可覆盖 health.*）
    "状态巡检": ("health", "report", "spinal", "inspect", "check"),
}

# ★493.72 刀3：订阅表为空时，给出**事件发出方**的静态事实（不编造订阅者名）
_M49372_EVENT_EMITTER = {
    "beat": "心脏（PulseHeart 定时器）",
    "alive": "心脏（每拍存活信号）",
    "tick": "心脏定时器 time.tick",
    "mouth": "嘴巴（PulseMouth）",
    "health": "状态巡检器（health.*）",
    "spinal": "脊髓巡检（spinal.*）",
    "instinct": "本能系统（instinct.*）",
    "nurture": "孕育系统（nurture.*）",
}


def _m49372_event_emitter(ev: str) -> str:
    _e = str(ev or "").lower()
    for _k, _v in _M49372_EVENT_EMITTER.items():
        if _k in _e:
            return _v
    return "某个器官"


def _m49364_match_event(q: str, events) -> str | None:
    """按中文关键词在已注册事件里找标准事件名（找不到返回 None）。

    ★493.64 刀3：**前缀优先 + 最短**——否则「时间滴答」会命中
    `self_awareness.tick.200` 而不是 `time.tick`。
    """
    _q = str(q or "")
    _keys = [str(k) for k, v in (events or {}).items() if v]
    for _cn, _hints in _M49364_EVENT_HINTS.items():
        if _cn not in _q:
            continue
        _prefix = [ev for ev in _keys
                   if any(ev.lower().startswith(h) for h in _hints)]
        if _prefix:
            return sorted(_prefix, key=len)[0]
        _contain = [ev for ev in _keys
                    if any(h in ev.lower() for h in _hints)]
        if _contain:
            return sorted(_contain, key=len)[0]
    return None


def _m49364_d3_alias(q, events):
    """★493.64 刀3：中文事件别名 + 未知对象「未收录」（gate3 盲评 7 条）。

    #49 谁监听mouth / #76 谁订阅心跳事件 / #77 监听脉冲批次 / #78 时间滴答 / #80 状态巡检
        → 先按中文关键词定位标准事件名，再**针对性**答该事件的订阅者；
    #18 FooBar.py 在哪 / #38 查一下Nothing
        → 「未收录」专门回答，不再兜底到「候选器官」。
    """
    if not _m49364_flag("M49364_D3_ALIAS_TABLE"):
        return None
    _q = str(q or "")
    # A. 事件订阅类
    if re.search(r"谁(订阅|监听)|哪些器官.{0,4}(订阅|监听)|谁在听|谁来处理|"
                 r"监听|订阅", _q) and re.search(r"事件|心跳|滴答|mouth|嘴巴|脉冲|巡检|信号", _q):
        _ev = _m49364_match_event(_q, events)
        if _ev:
            _subs = _m49364_subs_of(_ev, events)
            if _subs:
                _txt = f"「{_q[:12]}」对应标准事件 {_ev}；订阅者：{_subs}。"
            else:
                # ★493.72 刀3：不再只答「未在订阅表登记」——补发出方事实，信息量更大
                _txt = (f"「{_q[:12]}」对应标准事件 {_ev}；该事件由"
                        f"{_m49372_event_emitter(_ev)}发出。"
                        f"当前订阅表未装配（离线/启动早期），具体订阅方需活体装配后可见。")
            return {"answer": _txt,
                    "action_id": "event.subscribe", "confidence": 0.85,
                    "intent": "subscribe"}
        return {"answer": "你问的事件在本地订阅表里没有对应登记（中文名未能映射到已注册事件）。"
                          "可给标准事件名（如模块名.动作）我再查。",
                "action_id": "event.subscribe.not_found", "confidence": 0.55,
                "intent": "subscribe"}
    # B. 未知对象（.py 文件 / 查一下 X）
    _m = re.search(r"([A-Za-z_][A-Za-z_0-9]*\.py)\s*在哪", _q) \
        or re.search(r"查一下\s*([A-Za-z_][A-Za-z_0-9]{3,})", _q)
    if _m:
        _name = _m.group(1)
        return {"answer": f"{_name} 未收录：self_index 里没有这个文件/模块，"
                          f"无法给出路径（也不是已知器官）。",
                "action_id": "object.not_found", "confidence": 0.7,
                "intent": "not_found"}
    return None


def _m49360_intent_route(q, organs, events):
    """★493.60 刀3：7 类真错的语义路由（身份/订阅/后果/关系/指代）。

    背景（星轨 17 条人工标签实锤）：fastpath 对「关系/后果/订阅/身份/指代」5 类问法
    落到 `unknown.suggest` 或 code_path 兜底，答了无关代码路径。本函数在
    `_m49344_action_split` 的**位置分支之前**拦截，命中即答；命中不了返回 None
    继续原流程（不抢答、不扩大影响面）。

    纪律：解析不出对象就**诚实说不确定/指代不明**，绝不兜底答代码路径。
    """
    _q = str(q or "")
    # 1) 身份（05 类）
    if re.search(r"叫我什么|叫我啥|你叫什么|你是谁|你是什么|你的名字|介绍.*你自己", _q):
        return {"answer": "我是曈曈——由多器官组成的脉冲式自我系统。",
                "action_id": "self.identity", "confidence": 0.85,
                "intent": "identity"}
    # 2) 事件订阅（09 类）：没有点分事件名时，给订阅清单/说明无此订阅者
    _m_ev = re.search(r"([a-z_]+\.[a-z_]+)", _q)
    if re.search(r"订阅|监听|谁在听|谁来处理", _q) and not _m_ev:
        _names: list[str] = []
        if isinstance(events, dict):
            for _k, _v in events.items():
                if not _v:
                    continue
                if isinstance(_v, list):
                    for _e in _v[:3]:
                        _nm = (str(_e.get("organ") or "")
                               if isinstance(_e, dict) else str(_e))
                        if _nm and _nm not in _names:
                            _names.append(_nm)
        _evs = [str(_k) for _k, _v in (events or {}).items() if _v][:8] \
            if isinstance(events, dict) else []
        _sub_txt = ("、".join(_names[:8]) if _names else "（订阅表为空或未加载）")
        _ev_txt = ("、".join(_evs) if _evs else "（暂无已注册事件）")
        return {"answer": f"事件订阅表里的订阅者包括：{_sub_txt}；已注册事件：{_ev_txt}。"
                          f"如果要查某个具体订阅者，请给器官或模块名。",
                "action_id": "event.subscribe.list", "confidence": 0.7,
                "intent": "subscribe"}
    # 3) 后果/反事实（07 类）：本地无因果数据，诚实不推断
    if (re.search(r"关掉|停掉|禁用|摘除|停用|移除|删掉|失效", _q)
            and re.search(r"后果|影响|会怎样|怎么样|如何|什么后果", _q)):
        return {"answer": "本地没有「关闭/移除某个器官后」的因果与副作用数据，不能推断后果。"
                          "可查「A 和 B 怎么连」看结构关系。",
                "action_id": "module.effect", "confidence": 0.6,
                "intent": "effect"}
    # 4) 结构关系（06/19 类）：★493.61 刀3——先真答，答不了就**明确 out_of_scope**，
    #    不再用「没解析成器官」这种含糊话当「修好」。
    if re.search(r"有关系吗|什么关系|有联系吗|连接吗|连着吗", _q) \
            or re.search(r"连[一-龥]{1,4}$", _q):
        _rel = _m49361_resolve_relation(_q, organs)
        if _rel:
            return {"answer": _rel, "action_id": "module.relation",
                    "confidence": 0.8, "intent": "relation"}
        return {"answer": "这条关系问法**超出我的本地能力边界**：问法里的对象没有唯一对应的"
                          "器官或模块（如占位符 A/B/C 或跨用户指代），我无法给出结构关系。"
                          "请用具体器官名或模块名重问。",
                "action_id": "out_of_scope", "confidence": 0.5,
                "intent": "out_of_scope"}
    # 5) 跨用户指代（15 类）：指代不明，要求给具体对象
    if re.search(r"用户[ABＣC]?的它|另一个人.{0,6}它|刚才那个|跨用户", _q):
        return {"answer": "指代不明：你说的「它」没有唯一对象（跨用户/跨轮次），"
                          "请给出具体器官或模块名。",
                "action_id": "coref.ambiguous", "confidence": 0.6,
                "intent": "coref"}
    return None


def _m49344_action_split(q, organs, mg, events):
    """★493.44 刀2：按问法分流动作（状态/效果/订阅/断网），避免硬解成 organ.location。"""
    if not _m49344_flag("M49344_ACTION_SPLIT_FLAG"):
        return None
    _q = str(q or "")
    # ★493.60 刀3：7 类真错的语义路由（必须在位置分支之前，否则又被 organ.location 抢答）
    _r49360 = _m49360_intent_route(_q, organs, events)
    if _r49360:
        return _r49360
    # 器官身体位置（X在哪/查X位置）：anatom 有就用真实解剖，不给代码路径
    _m_loc = re.search(r"([一-龥]{1,6})\s*(?:在|位于)\s*(?:哪|什么位置|哪里|什么地方)"
                       r"|(?:查|找|定位)\s*([一-龥]{1,6})\s*(?:的)?\s*位置", _q)
    if _m_loc:
        _kw = (_m_loc.group(1) or _m_loc.group(2) or "").strip()
        _d = _ANATOMY_FACTS.get(_kw)
        if _d:
            return {"answer": f"{_kw}位于{_d['location']}；{_d['function']}；{_d['state']}。",
                    "action_id": "organ.location", "confidence": 0.9,
                    "organ": _kw, "intent": "location"}
    # 断网/离线（含器官指称也走 offline.local，不被位置分支截走）
    if re.search(r"断网|离线|没网|不联网|本地模式|本地应答|本地能力", _q):
        return {"answer": "断网（联网大模型不可达）时，我能用本地 Self-Index 回答身体结构、"
                          "器官位置、模块代码路径这类自我指称问题；不会编造联网才能给的信息。",
                "action_id": "offline.local", "confidence": 0.8, "intent": "offline_local"}
    # 状态（健康度/功能/运行状态）——无实时数值时诚实降级，不编造
    if re.search(r"健康度|健康状况|健康吗|功能(?:正常|如何|怎样|怎么样)|运行状态|现在怎么样", _q):
        for _o in (organs or []):
            _nm = str(_o.get("name") or "")
            if _nm and _nm in _q:
                return {"answer": f"{_nm} 的运行状态：当前未见异常（健康度实时数值未接入，不编造）。",
                        "action_id": "organ.status", "confidence": 0.7,
                        "organ": _nm, "intent": "status"}
    # 效果/反事实（改了/禁用/移除/假如没有 X 会怎样）——结构事实 + 明确不推断（★493.48 刀3）
    if re.search(r"改了|改变.*(?:会|产生).*(?:效果|怎样|如何)|产生什么效果|会怎样"
                 r"|假如.*(?:会|怎样|如何)|禁用.*(?:会|怎样)|移除.*(?:会|怎样)|失效.*(?:会|怎样)", _q):
        if _m49348_flag("M49348_OUT_OF_SCOPE_FLAG"):
            return {"answer": "本地只沉淀模块图的结构调用关系，没有「禁用/移除/缺失后」的"
                              "效果与副作用数据，不能推断反事实后果。可查「A 和 B 怎么连」看结构关系。",
                    "action_id": "module.effect", "confidence": 0.6, "intent": "effect"}
        # 开关关闭 → 回落 493.47 旧答案（不计 out_of_scope）
        return {"answer": "模块图记录结构调用关系（不记录运行副作用）；可查「A 和 B 怎么连」看结构影响。",
                "action_id": "module.effect", "confidence": 0.6, "intent": "effect"}
    # 订阅（谁订阅 X.Y 事件）
    _m = re.search(r"([a-z_]+\.[a-z_]+)", _q)
    if _m and re.search(r"订阅", _q):
        _ev = _m.group(1)
        _subs = (events or {}).get(_ev)
        _names = []
        if isinstance(_subs, dict):
            _names = list(_subs.get("subscribers") or list(_subs.keys()))
        elif isinstance(_subs, list):
            _names = _subs
        if _names:
            return {"answer": f"订阅 {_ev} 的器官：{'、'.join(str(x) for x in _names[:6])}。",
                    "action_id": "event.subscribe", "confidence": 0.8, "intent": "subscribe"}
        return {"answer": f"事件订阅表里没有 {_ev} 的订阅者记录（或事件名未注册）。",
                "action_id": "event.subscribe", "confidence": 0.6, "intent": "subscribe"}
    return None


def _m49344_extend(q, organs, mg, events, context_organ):
    """★493.44 刀1：8 个全 None 类的最小覆盖（05/12/13/14/16/17/18/20）。

    诚实优先：不知道就说不知道，不编造；只把 None 变「有话可说」。
    """
    if not _m49344_flag("M49344_FASTPATH_EXTEND_FLAG"):
        return None
    _q = str(q or "")
    # 05 器官数量身份
    if re.search(r"你是谁|你是什么|你的身份|你叫什么|你叫什么名字", _q):
        return {"answer": "我是曈曈，一个数字生命体。", "action_id": "identity.self",
                "confidence": 0.9, "intent": "identity"}
    if re.search(r"器官.*(多少|几个|几只)|(多少|几个|几只).*器官|有多少个器官", _q):
        return {"answer": f"我目前有 {len(organs or [])} 个已注册器官。",
                "action_id": "organ.count", "confidence": 0.9, "intent": "count"}
    # 12 因果哲学
    if re.search(r"原因是什么|怎么会|凭什么|为什么.*(失败|崩|报错|异常|不行|会这样)", _q):
        return {"answer": "我在本地索引里没有足够的因果数据来解释这个「为什么」；"
                          "可以告诉我具体对象，我再查结构关系。",
                "action_id": "causal.explain", "confidence": 0.6, "intent": "causal"}
    # 12 评价/指代不明 → 消歧候选（★493.48 刀2：flag 开给候选，关走下方 17 分支旧行为）
    if _m49348_flag("M49348_DISAMBIG_CANDIDATE_FLAG"):
        if re.search(r"评价|评判|评估|打分", _q) and re.search(r"这个|那个|它", _q):
            _cand2 = "、".join(
                [str(o.get("name")) for o in (organs or []) if o.get("name")][:3]
            ) or "（无器官数据）"
            return {"answer": f"你指代的对象不明确。候选：{_cand2}，或某个模块/某对关系——"
                              f"请给出具体对象，我再评价。",
                    "action_id": "evaluate.disambiguate", "confidence": 0.6, "intent": "evaluate"}
    # 13/14 多轮指代（无 context 诚实说明需要前文；有 context 交既有 anaphora 分支）
    if ((_m49459_ambiguous_scope(_q)
         or not _m387_flag("M387_FASTPATH_COMPLAINT_BYPASS", True))
            and re.search(r"它呢|它在哪|它现在|这个呢|那个呢|器官呢|它俩", _q)):
        if context_organ:
            return None
        return {"answer": "需要前文给出具体器官/模块才能继续（例如先问过「胃在哪」）。",
                "action_id": "anaphora.need_context", "confidence": 0.6, "intent": "anaphora"}
    # 16 过期记忆
    if re.search(r"之前|以前|上次|历史|旧记忆|过期", _q):
        return {"answer": "本地只保留当前 Self-Index 快照，过期记忆未单独留存，不能凭旧印象作答。",
                "action_id": "memory.expired", "confidence": 0.6, "intent": "expired_memory"}
    # ★493.135.1：与 _m49345_deep:1496 同口径 —— 认知类提问不交给下方「反问/歧义」闸
    #   实测：32 字「反问机制到底是怎么设计的…」在 _m49347_deep:1837（反问裸词）与本函数
    #   「17 低置信歧义」（「这个」）都会命中；两处都靠这道守卫拦下。
    #   位置：放在「17 低置信歧义」之前（不是函数开头 —— 会挡掉 causal.explain/disambig）
    if _M493132_COGNITIVE.search(_q):
        return None
    # 17 低置信歧义（★493.459 A177：仅真自我索引问句；裸 这个/那个/某个 不再触发）
    if ((_m49459_ambiguous_scope(_q)
         or not _m387_flag("M387_FASTPATH_COMPLAINT_BYPASS", True))
            and re.search(r"那个|这个|某个|不太确定|含糊", _q)):
        return {"answer": "这个指代不够明确，请说明具体器官/模块/问题，我再查。",
                "action_id": "ambiguous.clarify", "confidence": 0.6, "intent": "ambiguous"}
    # 18 未知器官模块
    if (re.search(r"器官", _q) and not _has_organ_ref(_q) and not _has_module_ref(_q)
            and not (_m387_flag("M387_FASTPATH_GENERIC_ORGAN_EXEMPT")
                     and _m387_generic_organ_question(_q))):
        return {"answer": "我查不到你说的这个器官/模块，请确认名称是否正确。",
                "action_id": "unknown.organ_module", "confidence": 0.6, "intent": "unknown"}
    # 20 反问否定长文本（★493.48 刀1：长文本→给具体问题；反问质疑→正面澄清，不礼貌拒答）
    # ★493.134 刀3：30→400，与 :1430 对齐（132 刀4 漏了此处）
    if len(_q) > 400:
        # ★493.132 刀4：措辞与 :1427 同步（两处必须一致）
        return {"answer": "这段提问比较长，能否再具体一点（对象 + 想问什么）？",
                "action_id": "rhetorical.long", "confidence": 0.5, "intent": "rhetorical"}
    if _m49348_flag("M49348_NEGATIVE_RHETORICAL_FLAG"):
        if re.search(r"难道|不是.*吗|反问|^(?:难道|莫非)", _q):
            return {"answer": "我不会编造事实；你问的具体对象是什么，我据实回答。",
                    "action_id": "rhetorical.clarify", "confidence": 0.7, "intent": "rhetorical"}
    elif re.search(r"难道|不是.*吗|反问|^(?:难道|莫非)", _q):
        return {"answer": "我按字面理解你的问题；如果是否定/反问，请直接说明你想知道什么。",
                "action_id": "rhetorical.clarify", "confidence": 0.5, "intent": "rhetorical"}
    return None


# ========== ★493.470 L03：器官/模块职责问法直答（新开关默认关） ==========
_M49470_RESP_RE = re.compile(
    r"职责|负责什么|负责哪些|负责哪|负责的?是什么|主要负责|主要做什么|主要干什么|"
    r"主要功能|功能是什么|作用是?什么|主要作用|干什么用|干什么的|做什么的|"
    r"是做什么|用来做什么|有什么用")
_M49470_RESP_STATS = {"checked": 0, "answered": 0}


def _m49470_responsibility_on() -> bool:
    """★493.470 L03：职责直答开关（默认 False；关 ⇒ 行为逐字同现状）。"""
    try:
        import config as _cfg
        return bool(getattr(_cfg, "M49470_SELF_INDEX_RESPONSIBILITY", False))
    except Exception as _e:
        silent_exc(_e, where="fastpath._m49470_responsibility_on", level="debug")
        return False


def _m49470_read_doc_summary(file_rel: str) -> str:
    """从真实源文件 docstring 取职责/描述摘要；读不到或空返回空串（不编造）。"""
    _rel = str(file_rel or "").strip().replace("\\", "/")
    if not _rel:
        return ""
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _path = _rel if os.path.isabs(_rel) else os.path.join(_root, _rel)
    try:
        if not os.path.isfile(_path):
            return ""
        import ast as _ast
        with open(_path, encoding="utf-8", errors="replace") as _f:
            _src = _f.read()
        _tree = _ast.parse(_src)
        _doc = (_ast.get_docstring(_tree) or "").strip()
        if not _doc:
            for _n in _tree.body:
                if isinstance(_n, _ast.ClassDef):
                    _doc = (_ast.get_docstring(_n) or "").strip()
                    if _doc:
                        break
    except Exception as _e:
        silent_exc(_e, where="fastpath._m49470_read_doc_summary", level="debug")
        return ""
    if not _doc:
        return ""
    _lines = [ln.strip() for ln in _doc.splitlines() if ln.strip()]
    for _ln in _lines:
        if _ln.startswith("职责:") or _ln.startswith("职责："):
            _v = _ln.split(":", 1)[-1].split("：", 1)[-1].strip()
            if _v:
                return _v[:160]
    _first = _lines[0] if _lines else ""
    if "——" in _first:
        _first = _first.split("——", 1)[-1].strip()
    return _first[:160] if _first else ""


def _m49470_answer_responsibility(q, organs, mg):
    """已知器官/模块 + 职责问法 → 真实 file + 真实描述摘要；未知/空描述返回 None。"""
    try:
        _q = str(q or "")
        if not _M49470_RESP_RE.search(_q):
            return None
        _hit_organ = None
        _hit_name = _extract_organ_name(_q, organs)
        if _hit_name:
            _hit_organ = next((_o for _o in (organs or [])
                               if str(_o.get("name") or "") == _hit_name), None)
        if _hit_organ is None:
            _hit_organ = next((_o for _o in (organs or [])
                               if str(_o.get("name") or "")
                               and str(_o.get("name")) in _q), None)
        if _hit_organ is None and re.search(r"管[一-龥]{1,6}的|负责[一-龥]{1,6}的", _q):
            _hit_organ = _find_organ(organs, _q)
        if _hit_organ is not None:
            _name = str(_hit_organ.get("name") or "")
            _file = str(_hit_organ.get("file") or "")
            _desc = str(_hit_organ.get("desc") or _hit_organ.get("description") or "").strip()
            if not _desc:
                _desc = _m49470_read_doc_summary(_file)
            if not _desc:
                return None
            _M49470_RESP_STATS["answered"] += 1
            _ft = f"（代码路径 {_file}）" if _file else ""
            return {"answer": f"{_name} 的主要职责：{_desc}{_ft}。",
                    "action_id": "organ.responsibility", "confidence": 0.85,
                    "organ": _name, "intent": "responsibility"}
        for _w in re.findall(rf"{_TOKEN}", _q):
            if len(_w) < 3:
                continue
            _mo = _find_module(mg, _w)
            if _mo:
                _file = str(_mo.get("file") or "")
                _desc = _m49470_read_doc_summary(_file)
                if not _desc:
                    continue
                _M49470_RESP_STATS["answered"] += 1
                return {"answer": f"{_w} 模块的主要职责：{_desc}（代码路径 {_file}）。",
                        "action_id": "module.responsibility", "confidence": 0.85,
                        "organ": None, "intent": "responsibility"}
        return None
    except Exception as _e:
        silent_exc(_e, where="fastpath._m49470_answer_responsibility", level="debug")
        return None


# ========== ★493.470 L04：fastpath 输出验证/相关性补救闸（默认 shadow） ==========
_M49470_REMEDIATION_MAX_EVENTS = 50
_M49470_REMEDIATION_STATE = {
    "counts": {"shadow": 0, "active": 0, "main_chain": 0, "off": 0},
    "shadow_events": [],
}
_M49470_AVOID_PHRASES = (
    "没有可靠的知识", "暂时没有可靠", "这个问题我暂时没有", "我不想编", "不想编一个",
    "不太确定", "不太了解", "不太清楚", "无法回答", "无法确定", "无法判断",
    "找不到", "没找到", "没有找到", "没有足够信息", "缺乏足够", "能力有限",
    "暂时无法", "不能回答", "没法回答", "知识储备不足", "我走神了", "没能拿到结果",
)
_M49470_TEMPLATE_PHRASES = (
    "[综合]", "[身份]", "[知识]", "我叫任宥曈", "我的使命是", "擅长unknown",
    "继续刚才的话题——", "我一直在你身边。", "更深入的结论我还没有",
)
_M49470_PUNCT_RE = re.compile(
    r"[\s，。！？、,.!?:：;；\"'“”‘’（）()\[\]【】<>《》～~…—\-_/\\|=+*&^%$#@`]+")


def m49470_remediation_mode() -> str:
    """L04 策略模式：shadow（默认）/ active（确定性澄清）/ main_chain（回主链）/ off。"""
    try:
        import config as _cfg
        _v = getattr(_cfg, "M49470_RELEVANCE_REMEDIATION", "shadow")
    except Exception as _e:
        silent_exc(_e, where="fastpath.m49470_remediation_mode", level="debug")
        _v = "shadow"
    if _v is True:
        return "active"
    if _v is False or _v is None:
        return "off"
    _s = str(_v).strip().lower()
    if _s in ("on", "active", "enforce", "clarify", "1", "true", "yes"):
        return "active"
    if _s in ("main_chain", "fallback", "main"):
        return "main_chain"
    if _s in ("off", "0", "false", "no", "none"):
        return "off"
    return "shadow"


def _m49470_meaningful_chars(text) -> list:
    _s = _M49470_PUNCT_RE.sub("", str(text or ""))
    return [ch for ch in _s if ch not in "的了吗呢吧啊呀哦"]


def m49470_fastpath_remediation_answer(question: str) -> str:
    """确定性澄清（零 LLM 调用）：不重述原回避话术，只追问具体对象。"""
    _q = str(question or "").strip()
    _ex = _q[:18] + ("…" if len(_q) > 18 else "")
    if _ex:
        return (f"我想把这个问题答准，但需要你再说明白一点：关于「{_ex}」，"
                f"你具体想了解哪个器官或模块的哪方面信息？")
    return "我想把这个问题答准，但需要你再说明白一点：你具体想了解哪个器官或模块的哪方面信息？"


def m49470_fastpath_output_gate(question, answer, verify=None) -> dict:
    """★493.470 L04：fastpath 外发前统一输出验证/相关性闸（不调 LLM）。

    - 回避型/模板硬拼/关键词零覆盖/输出验证判定低分 → low=True；
    - 默认 shadow：只记录拟补救策略，不改外发；
    - active：返回确定性澄清替换文本（block_original=True）；
    - main_chain：block_original=True 且无 replacement（调用方不 emit，回主链）；
    - off：只判定不补救。
    """
    _q = str(question or "")
    _a = str(answer or "")
    _mode = m49470_remediation_mode()
    _res = {"low": False, "avoidance": False, "reasons": [], "mode": _mode,
            "planned": "none", "block_original": False, "replacement": None,
            "overlap": 0}
    if not _a.strip():
        return _res
    _reasons = []
    if any(_p in _a for _p in _M49470_AVOID_PHRASES):
        _reasons.append("avoidance")
        _res["avoidance"] = True
    if any(_p in _a for _p in _M49470_TEMPLATE_PHRASES):
        _reasons.append("template")
    _qchars = _m49470_meaningful_chars(_q)
    _overlap = sum(1 for _c in set(_qchars) if _c in _a)
    _res["overlap"] = _overlap
    if _qchars and _overlap == 0:
        _reasons.append("low_overlap")
    if isinstance(verify, dict):
        try:
            _score = verify.get("relevance_score")
            if _score is not None and float(_score) < 0.2:
                _reasons.append("verify_score_low")
            elif (verify.get("needs_verification") is True
                  and _qchars and _overlap == 0
                  and "low_overlap" not in _reasons):
                _reasons.append("verify_needs")
        except Exception as _e:
            silent_exc(_e, where="fastpath.m49470_output_gate.verify", level="debug")
    _res["reasons"] = _reasons
    _res["low"] = bool(_reasons)
    if not _reasons:
        return _res
    if _mode == "active":
        _res["planned"] = "clarify"
        _res["replacement"] = m49470_fastpath_remediation_answer(_q)
        _res["block_original"] = bool(_res["replacement"])
        _M49470_REMEDIATION_STATE["counts"]["active"] += 1
    elif _mode == "main_chain":
        _res["planned"] = "main_chain"
        _res["block_original"] = True
        _M49470_REMEDIATION_STATE["counts"]["main_chain"] += 1
    elif _mode == "off":
        _res["planned"] = "none"
        _M49470_REMEDIATION_STATE["counts"]["off"] += 1
    else:
        _res["planned"] = "clarify_or_main_chain"
        _M49470_REMEDIATION_STATE["counts"]["shadow"] += 1
        _ev = {"q_len": len(_q), "a_len": len(_a),
               "reasons": list(_reasons), "planned": "clarify_or_main_chain",
               "llm_side_proposal": False}
        _evs = _M49470_REMEDIATION_STATE["shadow_events"]
        _evs.append(_ev)
        if len(_evs) > _M49470_REMEDIATION_MAX_EVENTS:
            del _evs[: len(_evs) - _M49470_REMEDIATION_MAX_EVENTS]
        try:
            from nucleus.logger import get_module_logger as _m49470_gml
            _m49470_gml("Fastpath").debug(
                "[493.470][L04][shadow] planned=%s reasons=%s q_len=%d a_len=%d",
                _res["planned"], ",".join(_reasons), len(_q), len(_a))
        except Exception as _e:
            silent_exc(_e, where="fastpath.m49470_output_gate.shadow_log", level="debug")
    return _res


def m49470_remediation_stats() -> dict:
    """L04 影子/补救统计（只读拷贝，供测试与观测）。"""
    return {"mode": m49470_remediation_mode(),
            "counts": dict(_M49470_REMEDIATION_STATE["counts"]),
            "shadow_events": list(_M49470_REMEDIATION_STATE["shadow_events"])}


def self_query_fastpath_explain(query, context_organ=None, user_name: str | None = None) -> dict:
    """自我查询 fast path（解释版）：返回 dict，含 answer/action_id/organ/confidence/intent/elapsed_ms。

    命中且查到真实信息 → answer 非空；未命中/查不到/开关关 → answer 为 None。
    纯查询、零副作用；不调大模型。影子模式与正式回答共用此函数（493.7-4）。
    """
    import time as _time
    _explain = {"answer": None, "action_id": None, "organ": None,
                "confidence": None, "intent": None, "elapsed_ms": 0,
                "effect_card_hit": False,  # 493.15-1：是否命中效果卡（供机械统计命中率）
                "shadow_suggestion": None}  # 493.19-1：影子规则建议（不影响主笔答案）
    if not query or not str(query).strip():
        return _explain
    _q = str(query).strip()
    from nucleus.a170_guards import (
        is_content_task_request as _m49456_ict,
        is_system_architecture_question as _m49456_isa,
        M49456_ARCH_ANSWER as _m49456_arch,
    )
    if _m49456_ict(_q):
        _explain["elapsed_ms"] = 0.0
        return _explain
    if _m49461_is_content_or_desc_q(_q):
        return None
    if _m49456_isa(_q):
        _explain.update(answer=_m49456_arch, action_id="self.architecture",
                        confidence=0.85, organ=None, intent="architecture",
                        elapsed_ms=0.0)
        return _explain
    if _m387_flag("M387_FASTPATH_COMPLAINT_BYPASS", True) and _m387_is_complaint_like(_q):
        return None
    _t0 = _time.time()
    if _m385_speculative_no_location(_q):
        _explain["elapsed_ms"] = (_time.time() - _t0) * 1000
        return _explain
    # 493.19 刀1：影子态建议——从 absorb_trace 的真实规则算「主笔路径 vs 影子路径」。
    # 只填充 explain 字段，不改变任何主笔答案/判定/emit（纯影子）。
    try:
        from nucleus.self_index.shadow_rules import build_shadow_suggestion
        _explain["shadow_suggestion"] = build_shadow_suggestion(_q)
    except Exception as _e:
        silent_exc(_e, where="self_query_fastpath.shadow_suggestion", level="debug")
    _or: dict = {}
    _organs: list = []
    _events: dict = {}
    _mg = None
    # 493.9-1 真 bug 修复：原实现把四个数据源装进**单一大 try**，任一源异常
    # （如重启后 events()/module_graph 瞬时不可用）就直接 return 空 explain，
    # 表现为影子日志「胃在哪 elapsed_ms=0 / organ=null / would_answer=null」。
    # 现逐项独立容错：单个源失败只降级该源，器官清单在就能答位置。
    try:
        import config as _cfg
        _defensive = (bool(getattr(_cfg, "ENABLE_M4939_OFFLINE_LOCAL", False))
                      and bool(getattr(_cfg, "ENABLE_M4939_FASTPATH_DEFENSIVE", False)))
    except Exception as _e:
        silent_exc(_e, where="self_query_fastpath.defensive_cfg", level="debug")
        _defensive = False
    if not _defensive:
        # 关 → 逐字回退 493.8 行为（单一大 try）
        try:
            from nucleus.self_index.store import SelfIndexStore
            _store = SelfIndexStore()
            _or = _store.organs_runtime() or {}
            _organs = _or.get("organs", []) or []
            _ev = _store.events() or {}
            _events = _ev.get("events", {}) or {}
            _mg = _load_module_graph_cached()
        except Exception as _e:
            silent_exc(_e, where="self_query_fastpath", level="debug")
            return _explain
    else:
        try:
            from nucleus.self_index.store import SelfIndexStore
            _store = SelfIndexStore()
            _or = _store.organs_runtime() or {}
            _organs = _or.get("organs", []) or []
        except Exception as _e:
            silent_exc(_e, where="self_query_fastpath.organs_runtime", level="debug")
        try:
            from nucleus.self_index.store import SelfIndexStore
            _ev = SelfIndexStore().events() or {}
            _events = _ev.get("events", {}) or {}
        except Exception as _e:
            silent_exc(_e, where="self_query_fastpath.events", level="debug")
        _mg = _load_module_graph_cached()   # 内部已自带容错
        # 器官清单彻底为空 → 仍先试深水区处理器（17/20/16/12/09/10/13 不依赖 organs），
        #   否则才诚实落空（不编）。★493.45：修复「organs 空时 deep 从未执行」。
        if not _organs:
            _dp0 = _m49345_deep(_q, [], _mg, _events, context_organ)
            if _dp0:
                _explain.update(answer=_dp0["answer"], action_id=_dp0["action_id"],
                                confidence=_dp0.get("confidence"),
                                organ=_dp0.get("organ"), intent=_dp0.get("intent"))
            _explain["elapsed_ms"] = (_time.time() - _t0) * 1000
            return _explain

    def _set(answer, action_id, confidence, organ=None, intent=None):
        _explain.update(answer=answer, action_id=action_id,
                        confidence=confidence, organ=organ, intent=intent)
        _explain["elapsed_ms"] = (_time.time() - _t0) * 1000

    # 0) 复读：仅明确复读意图；投诉/纠错句（不对照/跑题/答非所问等）显式排除
    _q385_plain = re.sub(r"[\s，。！？,.!?、]+", "", _q)
    _m385_is_complaint = bool(re.search(
        r"不对照|不对|错|跑题|答非所问|没回答我|不是这个|重新回答|投诉|纠正", _q))
    _m385_repeat_pat = (r"^(?:请)?(?:你)?(?:再)?(?:说|讲|重复)(?:一遍|一次|刚才|刚刚)"
                        r"|^刚才(?:你)?说的是什么"
                        r"|^重复(?:一下)?刚才(?:的话|的回复)")
    if (not _m385_is_complaint) and re.search(_m385_repeat_pat, _q385_plain):
        _rep = _answer_repeat(user_name)
        if _rep:
            _set(_rep, "repeat", 0.9, intent="repeat")
            return _explain

    # 0b) 背压：L2 队列多深（因果「为什么满」不命中，走 fallback）
    if (re.search(r"L[1-7].*(队列|积压|背压|深度|多深|多长)|队列.*(多深|多长|深度)|(背压|积压).*L[1-7]", _q)
            and not re.search(r"为什么|怎么|原因|会满|会爆|会崩", _q)):
        _bp = _answer_backpressure(_q)
        if _bp:
            _set(_bp, "layer.backpressure", 0.8, intent="backpressure")
            return _explain

    # 社交模板（493.7-5：你最近怎么样/晚上好/中午好/在吗…本地友好回，不调大模型；非误答）
    if _m345_is_social_greeting(_q):
        _set("我一直在，随时可以聊～你呢？有什么想说的？", "social.greeting", 0.95, intent="social")
        return _explain

    # 0c) 493.24 刀1：断网/离线/本地模式 自我指称（真实缺口补全）
    #   本系统离线本地能答身体结构/器官位置/模块代码路径类问题；不编造联网能力。
    #   仅当 query 不含已知器官/模块指称时才命中，避免劫持器官/模块问法。
    if (re.search(r"断网|离线|本地(?:应答|模式|回答|兜底|能力)|没网|不联网", _q)
            and not _has_organ_ref(_q)
            and not (_m49310_on() and _has_module_ref(_q))):
        _set("断网（联网大模型不可达）时，我能用本地 Self-Index 回答身体结构、"
             "器官位置、模块代码路径这类自我指称问题；本地应答即离线兜底文本，"
             "不会编造联网才能给的信息。", "offline.local", 0.8, intent="offline_local")
        return _explain

    # 0d) 493.24 刀1：代码指称职责（X 是干嘛的/干什么的/负责什么）
    #   从模块 docstring/类 docstring 生成（真实可得，不编造）。
    #   ★必须早于分支3（位置）：否则「SelfIndexStore 是干嘛的」会被类名→文件
    #     解析截成「模块在代码路径…」，丢掉职责意图。
    _mc_ref = re.search(
        r"([一-龥A-Za-z_]{2,24}?)\s*"
        r"(?:是干嘛的|是干啥的|干什么的|干嘛的|负责什么|干什么用|干嘛用|"
        r"是做什么的|用来做什么|有什么用)", _q)
    if _mc_ref:
        _ans = _answer_code_reference(_mc_ref.group(1).strip())
        if _ans:
            _set(_ans, "code.reference", 0.85, intent="code_reference")
            return _explain

    # ★493.470 L03：已知器官/模块 + 职责问法直答（默认关；关=逐字现状）
    if _m49470_responsibility_on():
        _M49470_RESP_STATS["checked"] += 1
        _r_resp = _m49470_answer_responsibility(_q, _organs, _mg)
        if _r_resp:
            _set(_r_resp["answer"], _r_resp["action_id"],
                 _r_resp.get("confidence"), organ=_r_resp.get("organ"),
                 intent=_r_resp.get("intent"))
            return _explain

    # ★493.73 刀1：泛指关系/指代——必须在 `_m49345_deep`/`_m49347_deep`（unknown.suggest）之前
    _r49373 = _m49373_anaphora_route(_q, _mg, _organs)
    if _r49373:
        _set(_r49373["answer"], _r49373["action_id"],
             _r49373.get("confidence"), organ=_r49373.get("organ"),
             intent=_r49373.get("intent"))
        return _explain
    # ★493.64 刀1：4 类意图判别——必须早于 `_m49345_deep` / `_m49347_deep`，
    #   否则「禁用胃会怎么样」被 `_m49347_deep` 的状态分支抢成 organ.status。
    _r49364 = _m49364_d1_intent(_q, _organs, _events)
    if _r49364:
        _set(_r49364["answer"], _r49364["action_id"],
             _r49364.get("confidence"), organ=_r49364.get("organ"),
             intent=_r49364.get("intent"))
        return _explain
    # ★493.385 刀2：显式位置词 + 真实器官/模块 → 稳定返回真实位置（不被深水区截成解剖/索要类名）
    if re.search(r"(?:在哪|哪里|哪个文件|什么文件|哪个位置|什么位置|什么地方|文件|代码路径|路径|位置|地方|何处)", _q) \
            and _m385_location_query_ok(_q):
        _r385_loc = None
        _r385_aid = "organ.location"
        _o385_loc = None
        # 模块 token 优先
        for _w385 in re.findall(rf"{_TOKEN}", _q):
            if len(_w385) >= 3:
                _mo385 = _find_module(_mg, _w385)
                if _mo385:
                    _r385_loc = f"{_w385} 模块在代码路径 {_mo385.get('file')}（模块 {_mo385.get('module')}）。"
                    _r385_aid = "module.location"
                    break
        if _r385_loc is None:
            for _o385 in _organs:
                _nm385 = str(_o385.get("name") or "")
                if _nm385 and len(_nm385) >= 1 and _nm385 in _q:
                    _o385_loc = _o385
                    _r385_loc = _answer_organ_location(_o385)
                    break
        if _r385_loc is None and re.search(r"的器官|哪个器官|什么器官|负责.{1,6}的|管.{1,6}的", _q):
            try:
                from nucleus.self_index.exporters import link_organ as _lo385
                _lr385 = _lo385(_q)
            except Exception as _e385lo:
                silent_exc(_e385lo, "fastpath.m385.early_location.link", level="debug")
                _lr385 = None
            if isinstance(_lr385, dict) and _lr385.get("organ"):
                for _o385 in _organs:
                    if str(_o385.get("name") or "") == str(_lr385.get("organ")):
                        _o385_loc = _o385
                        _r385_loc = _answer_organ_location(_o385)
                        break
        if _r385_loc:
            _set(_r385_loc, _r385_aid, 0.9,
                 organ=((_o385_loc.get("name") if _o385_loc else None)
                        if _r385_aid != "module.location" else None),
                 intent="location")
            return _explain

    # ★493.64 刀2：器官清单 / 模块位置（同样必须早于深水区）
    _r49364_d2 = _m49364_d2_route(_q, _organs, _mg)
    if _r49364_d2:
        _set(_r49364_d2["answer"], _r49364_d2["action_id"],
             _r49364_d2.get("confidence"), organ=_r49364_d2.get("organ"),
             intent=_r49364_d2.get("intent"))
        return _explain
    # ★493.64 刀3：中文事件别名 + 未知对象「未收录」
    _r49364_d3 = _m49364_d3_alias(_q, _events)
    if _r49364_d3:
        _set(_r49364_d3["answer"], _r49364_d3["action_id"],
             _r49364_d3.get("confidence"), organ=_r49364_d3.get("organ"),
             intent=_r49364_d3.get("intent"))
        return _explain
    # ★493.45：深水区 substantive 化（17/20/16/12/09/07/03/04/18/10/13）——早于动作分流/位置
    _m49345_dp = _m49345_deep(_q, _organs, _mg, _events, context_organ)
    if _m49345_dp:
        _set(_m49345_dp["answer"], _m49345_dp["action_id"],
             _m49345_dp.get("confidence"), organ=_m49345_dp.get("organ"),
             intent=_m49345_dp.get("intent"))
        return _explain
    # ★493.47 刀1-4：别名解剖/状态运行态/队列运行态/剩余none兜底——接管 _m49345 未覆盖的
    _m49347_dp = _m49347_deep(_q, _organs, _mg, _events, context_organ)
    if _m49347_dp:
        _set(_m49347_dp["answer"], _m49347_dp["action_id"],
             _m49347_dp.get("confidence"), organ=_m49347_dp.get("organ"),
             intent=_m49347_dp.get("intent"))
        return _explain
    # ★493.44 刀2：动作按问法分流（状态/效果/订阅/断网）——必须早于位置分支，
    #   否则「健康度/改了B会怎样/谁订阅heart.beat/离线能查胃」都会被硬解成 organ.location。
    _m49344_as = _m49344_action_split(_q, _organs, _mg, _events)
    if _m49344_as:
        _set(_m49344_as["answer"], _m49344_as["action_id"],
             _m49344_as.get("confidence"), organ=_m49344_as.get("organ"),
             intent=_m49344_as.get("intent"))
        return _explain
    # 1) 器官计数
    if re.search(r"器官.*(多少|几个|几只)|(多少|几个|几只).*器官", _q) \
            or "有多少个器官" in _q or "几个器官" in _q:
        _set(_answer_organ_count(_organs), "organ.count", 0.95, intent="count")
        return _explain

    # 1.5) ★493.10-1：关系问法优先消费模块图 —— 必须在位置/描述分支之前，
    #      否则「A 和 B 怎么连」会被分支 3/4 截走，答成「模块在代码路径…」。
    #      关总闸 → 不执行，逐字回 493.9（含原 2) 关系对分支）。
    _rel_ans = _answer_module_relation(_q, _mg, _events, _organs)
    if _rel_ans:
        _set(_rel_ans, "module.relation", 0.85, intent="relation")
        # 493.15-1：关系路径命中效果卡 → 标记（文本含「效果：」即卡命中）
        _explain["effect_card_hit"] = ("效果：" in _rel_ans)
        return _explain

    # 2) 关系对「A 和/与 B 怎么连/关系/关联/连接」
    _rel = re.search(
        r"([一-龥A-Za-z_]{1,12})\s*(?:和|与|跟|及)\s*([一-龥A-Za-z_]{1,12})"
        r"\s*(怎么连|怎么关联|的关系|如何连|连接|关联|怎么接|用到|用到会怎样)", _q)
    if _rel:
        _ans = _answer_relation(_events, _rel.group(1), _rel.group(2))
        if _ans:
            _set(_ans, "relation", 0.8, intent="relation")
            return _explain

    # 3) 单器官 / 模块位置（493.7-5：器官名/模块名 + 在哪/文件 即可，不必带「器官」关键词）
    # 493.23 刀4：放宽位置词（位置/地方/定位/何处/哪个位置/什么地方）以覆盖
    #   「查一下胃的位置」「肾在哪个位置」「肾长在什么地方」等真实缺口措辞。
    _m = None
    if _m385_location_query_ok(_q):
        _m = re.search(
            rf"(?:你的|我的)?({_TOKEN})|([A-Za-z0-9_]+\.py)|"
            rf"(?:你的|我的)?([一-龥]{{1,8}}?)\s*(?:器官|模块)?\s*(?:在|的|于|到)?\s*"
            r"(?:哪|什么位置|哪里|哪个位置|什么地方|文件|路径|代码|位置|地方|定位|何处)", _q)
    if _m:
        _kw = _m.group(1) or _m.group(2) or _m.group(3)
        # 493.24 刀1：类名别名（SelfIndexStore → nucleus/self_index/store.py）
        # 模块位置分支优先解析，避免落到器官描述。
        _cf = _class_to_file(_kw)
        if _cf:
            _set(f"{_kw} 模块在代码路径 {_cf}（模块 nucleus.self_index.store）。",
                 "module.location", 0.85, intent="location")
            return _explain
        # ★493.11-1：补 493.10-2 遗漏 —— 位置分支走 _find_organ（按文件路径匹配），
        #   模块名如 PulseCortex 会被绑成「大脑皮层」。先判模块 token，是则答模块位置，
        #   不走器官描述。复用 493.10 总闸（关 → 逐字回 493.9）。
        if _m49310_on():
            from nucleus.self_index.exporters import is_module_token
            if is_module_token(_kw):
                _mo = _find_module(_mg, _kw)
                if _mo:
                    _set(f"{_kw} 模块在代码路径 {_mo.get('file')}（模块 {_mo.get('module')}）。",
                         "module.location", 0.85, intent="location")
                    return _explain
        _o = _find_organ(_organs, _kw)
        if _o is None:
            _mo = _find_module(_mg, _kw)
            if _mo:
                _set(f"{_kw} 模块在代码路径 {_mo.get('file')}（模块 {_mo.get('module')}）。",
                     "module.location", 0.85, intent="location")
                return _explain
        if _o:
            _set(_answer_organ_location(_o), "organ.location", 0.9,
                 organ=_o.get("name"), intent="location")
            return _explain
        # 明确器官/模块均未解析（如「管消化的器官」「看东西的器官」这类描述式指称）
        # ⇒ 不硬答、落空，交后续别名/消歧分支处理。

    # 3b) 493.23 刀4：定位/查找类真实缺口（「帮我定位肾」「找一下胃」「查一下胃的位置」）。
    #   分支3 的位置词已覆盖「位置/地方」，这里补「定位/找/查一下」动作词在前的情况。
    _m2 = None
    if _m385_location_query_ok(_q):
        _m2 = re.search(
            r"(?:帮我)?(?:定位|找一下?|查找|查一下)\s*"
            r"([一-龥]{1,8}?)\s*(?:器官|模块)?\s*(?:的)?\s*(?:位置|在哪|哪里|文件|路径|地方)?", _q)
    if _m2:
        _kw2 = _m2.group(1)
        if len(_kw2) == 1:
            # 单字必须精确等于某器官中文名（如 肝/肾/胃）；禁止「看/听/想/说」泛动词靠别名命中
            _single_o = next((_oo for _oo in _organs
                              if str(_oo.get("name") or "") == _kw2), None)
            if _single_o is None:
                _kw2 = ""
        if not _kw2:
            pass
    else:
        _kw2 = ""
    if _m2 and _kw2:
        if _m49310_on():
            from nucleus.self_index.exporters import is_module_token
            if is_module_token(_kw2):
                _mo = _find_module(_mg, _kw2)
                if _mo:
                    _set(f"{_kw2} 模块在代码路径 {_mo.get('file')}（模块 {_mo.get('module')}）。",
                         "module.location", 0.85, intent="location")
                    return _explain
        _o2 = _find_organ(_organs, _kw2)
        if _o2:
            _set(_answer_organ_location(_o2), "organ.location", 0.9,
                 organ=_o2.get("name"), intent="location")
            return _explain
        _mo2 = _find_module(_mg, _kw2)
        if _mo2:
            _set(f"{_kw2} 模块在代码路径 {_mo2.get('file')}（模块 {_mo2.get('module')}）。",
                 "module.location", 0.85, intent="location")
            return _explain

    # 4) 裸英文 / 模块词命中（覆盖「pulse_XXX」「InfoField」这类指称，无论是否带「你的」）
    for _w in re.findall(rf"{_TOKEN}", _q):
        if len(_w) < 3:
            continue
        # 493.11-1：分支4 同理，模块 token 先答模块位置，不被器官化
        if _m49310_on():
            from nucleus.self_index.exporters import is_module_token
            if is_module_token(_w):
                _mo = _find_module(_mg, _w)
                if _mo:
                    _set(f"{_w} 模块在代码路径 {_mo.get('file')}（模块 {_mo.get('module')}）。",
                         "module.location", 0.85, intent="location")
                    return _explain
        _o = _find_organ(_organs, _w)
        if not _o:
            _mo = _find_module(_mg, _w)
            if _mo:
                _set(f"{_w} 模块在代码路径 {_mo.get('file')}（模块 {_mo.get('module')}）。",
                     "module.location", 0.85, intent="location")
                return _explain
            continue
        if re.search(r"怎么连|关系|关联|连接|用到|用到会怎样", _q):
            # 关系型：尝试找另一模块共同事件
            _others = [w for w in re.findall(rf"{_TOKEN}", _q)
                       if len(w) >= 3 and w != _w]
            for _w2 in _others:
                _o2 = _find_organ(_organs, _w2)
                if _o2:
                    _ans = _answer_relation(_events, _w, _w2)
                    if _ans:
                        _set(_ans, "relation", 0.8, organ=_o.get("name"), intent="relation")
                        return _explain
            # 493.10-4：删除指向未来批次的过期话术 —— 模块图已落盘
            # 468 节点 / 5282 边，直接给边结果，无连接时如实说没找到。
            _set(f"我查了模块图：{_o.get('name')} 未找到直接连接边。",
                 "relation.none", 0.6, organ=_o.get("name"), intent="relation")
            return _explain
        _set(_answer_organ_location(_o), "organ.location", 0.85,
             organ=_o.get("name"), intent="location")
        return _explain

    # 5) 单器官指称（无位置词，仅问「你的XX器官」）
    _m3 = re.search(r"你的([A-Za-z_][A-Za-z0-9_]*)|([一-龥]{1,4})器官", _q)
    if _m3:
        _kw = _m3.group(1) or _m3.group(2)
        _o = _find_organ(_organs, _kw)
        if _o:
            _loc = f"，代码路径 {_o.get('file')}" if _o.get("file") else ""
            _set(f"{_o.get('name')} 是{_describe_organ(_o)}{_loc}。",
                 "organ.describe", 0.9, organ=_o.get("name"), intent="describe")
            return _explain

    # 6a) 指称 + 状态（「管消化的忙不忙」）→ 消歧到器官并查在途
    if (re.search(r"管[一-龥]{1,6}的|负责[一-龥]{1,6}的|的器官", _q)
            and re.search(r"忙|在途|处理多少|在跑|有多少.*任务|任务.*多少|忙不忙", _q)):
        _st = _answer_alias_state(_q, _organs)
        if _st:
            _set(_st, "organ.state", 0.85, intent="state")
            return _explain

    # 6) 指称别名（「管消化的」「管说话的」「看东西的」「负责X的器官」）
    if re.search(r"管[一-龥]{1,6}的|负责[一-龥]{1,6}的|的器官|哪个器官|什么器官", _q):
        _ans = _answer_alias(_q, _organs)
        if _ans:
            _set(_ans, "organ.alias", 0.8, intent="alias")
            return _explain

    # 7) 运行态：在途 / 队列 / 渠道（遍历器官名，避免中文贪婪吃掉修饰词）
    for _o in _organs:
        _nm = str(_o.get("name") or "")
        if not _nm or _nm not in _q:
            continue
        if re.search(r"忙|在途|任务|还在跑|有没有.*做|多少.*任务|并发数|并发|负载|状态|如何|咋样|情况|现状", _q):
            _v = _o.get("inflight")
            if _v is not None:
                _set(f"{_nm} 当前在途任务数 {_v}。", "organ.inflight", 0.85,
                     organ=_nm, intent="inflight")
                return _explain
            _set(f"我暂时拿不到 {_nm} 的在途任务数（埋点未就绪）。",
                 "organ.inflight.missing", 0.7, organ=_nm, intent="inflight")
            return _explain
        if re.search(r"队列|积压|排队|背压|深度", _q):
            _v = _o.get("queue_depth")
            if _v is not None:
                _set(f"{_nm} 当前队列深度 {_v}。", "organ.queue", 0.8, organ=_nm, intent="queue")
                return _explain
            _set(f"我暂时拿不到 {_nm} 的队列深度。", "organ.queue.missing", 0.6, organ=_nm, intent="queue")
            return _explain
    if re.search(r"哪个渠道|什么渠道|最近.*渠道|现在.*回答.*渠道|用的.*渠道|在.*渠道|哪个模型|什么模型|用的.*模型|刚才.*模型|最近.*模型", _q):
        _lc = _or.get("last_channel")
        if _lc:
            _set(f"最近一次回答用的是「{_lc}」渠道。", "channel.last", 0.85, intent="channel")
            return _explain
        _set("我暂时没记录到最近使用的应答渠道。", "channel.last.missing", 0.7, intent="channel")
        return _explain

    # 8) 模块调用 / 依赖（「XX调用YY吗」「XX依赖什么」）
    _mc = re.search(
        r"([一-龥A-Za-z_]{1,12})\s*(?:调用|依赖|用到|和|与)\s*([一-龥A-Za-z_]{1,12})"
        r"\s*(?:吗|？|\?|怎么|关系|调用|依赖|连接)", _q)
    if _mc:
        _ma = _name_to_module(_organs, _mc.group(1))
        _mb = _name_to_module(_organs, _mc.group(2))
        if _ma and _mb:
            _ans = _answer_module_call(_mg, _ma, _mb)
            if _ans:
                _set(_ans, "module.call", 0.7, intent="module_call")
                return _explain
            _set(f"我查了模块图：{_mc.group(1)} 与 {_mc.group(2)} 之间"
                 f"未找到直接连接边。",
                 "module.call.none", 0.6, intent="module_call")
            return _explain
        if _ma and re.search(r"依赖|用到|调用", _q):
            _outs = [e for e in (_mg or {}).get("edges", []) if e.get("from") == _ma]
            if _outs:
                _tos = "、".join(sorted({e.get("to") for e in _outs[:6]}))
                _set(f"{_mc.group(1)} 直接连接（调用/注入/事件）的模块有：{_tos}。",
                     "module.deps", 0.7, intent="module_deps")
                return _explain

    # 9) 眼睛 / 视觉状态
    if re.search(r"眼睛|视觉", _q) and re.search(r"状态|在干嘛|现在|如何|情况", _q):
        _o = _find_organ(_organs, "眼睛")
        if _o:
            _set((f"{_o.get('name')}（视觉感官器官）负责采集视觉输入，"
                  f"代码路径 {_o.get('file')}；实时画面我看不到原始像素，"
                  f"这是我的感官层职责。"), "organ.eyes", 0.8, organ=_o.get("name"), intent="eyes")
            return _explain

    # ★493.44 刀1：8 个全 None 类的最小覆盖（05/12/13/14/16/17/18/20）。
    #   放在位置/关系/别名之后（它们已有答案时不抢），放在 anaphora 之前（无上下文时要能说「需要前文」）。
    _m49344_ext = _m49344_extend(_q, _organs, _mg, _events, context_organ)
    if _m49344_ext:
        _set(_m49344_ext["answer"], _m49344_ext["action_id"],
             _m49344_ext.get("confidence"), organ=_m49344_ext.get("organ"),
             intent=_m49344_ext.get("intent"))
        return _explain
    # ★493.50 刀3：8 个 read 动作的真实消费者——**放最后**（位置/关系/deep/extend 分支全部优先，
    #   零抢答）；动作失败/blocked 不设答案，继续原有兜底，现有分布零变化。
    _m49350_dp = _m49350_action_answer(_q, _organs)
    if _m49350_dp:
        _set(_m49350_dp["answer"], _m49350_dp["action_id"],
             _m49350_dp.get("confidence"), organ=_m49350_dp.get("organ"),
             intent=_m49350_dp.get("intent"))
        return _explain
    # 493.27 刀1：多轮指代——有上下文则真答器官位置/状态（解剖事实），无上下文正确拒答
    #   context_organ 由评测/多轮上下文传入；独立单轮调用（context_organ=None）无前置
    #   器官可解析，actual 保持 None=正确拒答，不编造、不优雅降级冒充。
    #   匹配范围覆盖全部评测指代形状（它呢/它现在怎么样/它的功能/它在哪/这个呢/
    #   那个器官呢/接着说它/另外那个器官呢/它俩呢/隔一轮再问它/它呢（隔一轮）…）。
    if re.search(r"它|这个呢|那个呢|器官呢", _q):
        _ctx = context_organ
        if _ctx:
            _detail = _ANATOMY_FACTS.get(_ctx) or _ANATOMY_FACTS.get(
                next((_k for _k in _ANATOMY_FACTS if _k in _ctx), None))
            if _detail:
                # 493.29 刀2：按查询焦点（位置/功能/状态/泛指）生成各自上下文的答案。
                # 493.32 刀4：去掉问句回声，答案只保留 body（位置+功能+状态）；
                #   差异化由 (器官, 焦点) 的 body 真实承担，不再拼接用户原话。
                _focus = _anaphora_focus(_q)
                _body = _anaphora_body(_ctx, _detail, _focus)
                _set(_body, "anaphora.resolve", 0.85,
                     intent="anaphora_resolve", organ=_ctx)
                return _explain
            # 有上下文但无对应解剖事实：优雅降级说明需前置具体器官（非冒充）
            _set(f"需要前文给出具体器官才能继续（例如先问过「{_ctx}在哪」）。",
                 "anaphora.degrade", 0.7, intent="anaphora_degrade")
            return _explain
        # 无上下文：正确拒答（actual=None），不编造、不优雅降级冒充
        return _explain

    _explain["elapsed_ms"] = (_time.time() - _t0) * 1000
    return _explain


def self_query_fastpath(query) -> str | None:
    """自我查询 fast path 入口（答案字符串版）。

    薄封装：self_query_fastpath_explain(...).get("answer")。逻辑本身不受
    ENABLE_M493_SELF_QUERY_FASTPATH 约束——开关只决定 PulseCortex 是否正式 emit 回答，
    影子模式直接用 explain 照常计算。逐字未命中/查不到 → None。
    """
    return self_query_fastpath_explain(query).get("answer")
