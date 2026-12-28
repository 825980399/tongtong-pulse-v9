# -*- coding: utf-8 -*-
"""
PulseCodeSandbox —— 代码沙箱器官 · 外部代码安全执行与隔离

版本: v10 PulseNet
设计: 路灯、小林、星轨
日期: 2026年9月9日

职责: 承接 MotorEvent.EXECUTE 脉冲，在受限环境中执行外部/生成代码，先做危险关键字拦截与敏感输出脱敏，再把执行结果回灌为知识，是运动层唯一允许运行外部代码的出口。
机制: on_pulse 收单后 _security_precheck 用 DANGEROUS_KEYWORDS 做静态扫描（命中发 SecurityEvent.BLOCKED / THREAT_DETECTED，通过发 SecurityEvent.PASSED）；_run_in_sandbox 在受限命名空间执行并捕获超时与越界（SecurityEvent.SANDBOX_VIOLATION）；_filter_output 按 SENSITIVE_OUTPUT_PATTERNS 脱敏；_emit_result 广播 CodeEvent.RESULT，_emit_digest_pulse 发 DigestEvent.KNOWLEDGE 交胃消化；_record_execution 记档，get_resonance_conditions / on_field_oscillation 接入共振场。
定位: 「戴着手套的手」——不可信代码必须先过安检才能运行，是运动层的安全执行边界。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


import ast
import io  # noqa: F401
import os
import sys
import threading
import time
import traceback
from typing import Any

from nucleus.const import SecurityEvent

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from base.BasePulseOrgan import BasePulseOrgan
from nucleus.const import CodeEvent, DigestEvent, LogLevel, MotorEvent
from nucleus._silent_except import silent_exc


class PulseCodeSandbox(BasePulseOrgan):
    """代码沙箱 —— 外部代码安全执行与隔离器官（知识消化版 · v9.5 分层脉冲版）"""

    DANGEROUS_KEYWORDS = [  # noqa: RUF012  # 只读常量/注册表：类级共享，经确认不被原地修改
        "os.system", "subprocess", "__import__", "eval(", "exec(",
        "open(", "file(", "input(", "raw_input(",
        "sys.exit", "quit(", "exit(",
        "shutil.rmtree", "os.remove", "os.unlink", "os.rmdir",
        "importlib", "compile(", "globals()", "locals()",
        "getattr(", "setattr(", "delattr(",
        "socket.", "urllib.", "requests.",
        "threading.Thread", "multiprocessing",
        "ctypes.", "cffi.",
        # ★修复: 补充自省逃逸通道（经典沙箱逃逸不需要 getattr）
        "__globals__", "__builtins__", "__class__", "__base__",
        "__bases__", "__subclasses__", "__mro__", "__code__",
        "__getattribute__", "__dict__", "breakpoint(",
    ]

    # ★493.466 A189-2：AST 白名单（允许纯计算/print/math/statistics；其余一律 fail-closed）
    SAFE_IMPORT_MODULES = frozenset(("math", "statistics"))
    SAFE_CALL_NAMES = frozenset((
        "print", "len", "range", "int", "float", "str", "bool", "list", "dict",
        "tuple", "set", "abs", "min", "max", "sum", "round", "pow", "divmod",
        "sorted", "enumerate", "zip", "all", "any", "reversed", "slice",
        "ord", "chr", "hex", "oct", "bin", "repr", "format",
    ))
    FORBIDDEN_NAMES = frozenset((
        "open", "eval", "exec", "compile", "__import__", "getattr", "setattr",
        "delattr", "globals", "locals", "vars", "breakpoint", "input",
        "help", "exit", "quit", "type", "object", "super", "memoryview",
        "bytearray", "bytes", "classmethod", "staticmethod", "property",
        "__builtins__", "__loader__", "__spec__", "__package__", "__name__",
        "__file__", "__cached__", "__doc__",
    ))
    FORBIDDEN_MODULE_NAMES = frozenset((
        "os", "sys", "subprocess", "socket", "urllib", "requests", "pathlib",
        "shutil", "ctypes", "cffi", "importlib", "pickle", "marshal",
        "threading", "multiprocessing", "glob", "io", "builtins", "asyncio",
        "signal", "tempfile", "inspect", "gc", "resource", "platform",
        "http", "ftplib", "telnetlib", "webbrowser", "sysconfig", "runpy",
    ))
    SAFE_IMPORT_NAMES = frozenset((
        "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "fabs",
        "floor", "ceil", "trunc", "exp", "log", "log2", "log10", "pow", "pi",
        "e", "tau", "inf", "nan", "isnan", "isinf", "isfinite", "degrees",
        "radians", "factorial", "gcd", "hypot", "mean", "median", "mode",
        "stdev", "variance", "pstdev", "pvariance", "quantiles", "sumprod",
    ))

    # 允许的 AST 节点（表达式/简单赋值/循环控制/基础容器/推导式；无反射/无 IO）
    _SAFE_AST_NODES = tuple(
        getattr(ast, _n) for _n in (
            "Module", "Expr", "Constant", "Name", "Load", "Store",
            "BinOp", "UnaryOp", "BoolOp", "Compare", "IfExp",
            "Tuple", "List", "Dict", "Set", "Subscript", "Slice", "alias",
            "ListComp", "DictComp", "SetComp", "GeneratorExp", "comprehension",
            "Call", "keyword", "Starred", "JoinedStr", "FormattedValue",
            "Attribute", "Assign", "AugAssign", "AnnAssign",
            "For", "While", "If", "Break", "Continue", "Pass",
            "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow",
            "UAdd", "USub", "Not", "And", "Or", "Invert",
            "BitAnd", "BitOr", "BitXor", "LShift", "RShift",
            "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "In", "NotIn",
            "Is", "IsNot",
        ) if hasattr(ast, _n)
    )

    SENSITIVE_OUTPUT_PATTERNS = [  # noqa: RUF012  # 只读常量/注册表：类级共享，经确认不被原地修改
        ("C:\\", "[本地路径]"),
        ("D:\\", "[本地路径]"),
        ("/home/", "[用户路径]"),
        ("/Users/", "[用户路径]"),
        ("\\Users\\", "[用户路径]"),
        ("password", "[敏感字段]"),
        ("token", "[敏感字段]"),
        ("secret", "[敏感字段]"),
        ("api_key", "[敏感字段]"),
    ]

    def refresh_runtime_params(self):
        """★P1: 刷新运行时参数（热加载后调用）。"""
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            if 'sandbox_max_output_chars' in _rp and hasattr(self, '_max_output_chars'):
                self._max_output_chars = _rp['sandbox_max_output_chars']
            if 'sandbox_max_memory_mb' in _rp and hasattr(self, '_max_memory_mb'):
                self._max_memory_mb = _rp['sandbox_max_memory_mb']
            if 'sandbox_max_recent' in _rp and hasattr(self, '_max_recent'):
                self._max_recent = _rp['sandbox_max_recent']
        except Exception as e:
            self._log(LogLevel.ERROR, f'异常: {e}')


    def __init__(self, organ_name: str = "代码沙箱"):
        super().__init__(organ_name)

        self._timeout_seconds = 10
                # ★P1: 从RUNTIME_PARAMS读取参数（支持热加载）
        try:
            import config as _cfg
            _rp = getattr(_cfg, 'RUNTIME_PARAMS', {})
            self._max_output_chars = _rp.get('sandbox_max_output_chars', 5000)
            self._max_memory_mb = _rp.get('sandbox_max_memory_mb', 256)
            self._max_recent = _rp.get('sandbox_max_recent', 20)
        except Exception as _e_sb:
            # ★493.129 P1-8：配置失败回落默认值，标来源（本文件无 silent_exc，用 _log）
            self._log(LogLevel.WARNING,
                      f"[沙箱] 配置加载失败，回落默认值: "
                      f"{type(_e_sb).__name__}: {_e_sb}")
            self._sandbox_config_source = "default"
            self._max_output_chars = 5000
            self._max_memory_mb = 256
            self._max_recent = 20
        self.sandbox_core = None
        self._total_executions = 0

        # ★属性初始化完整性补全（自动审查添加）
        # ★P0-E修复（2026-09-05）：原值误写为 threading.Lock()，是**类型错误**，
        #   不是「多此一举的加锁」。_blocked_count 在本文件全部三处使用中
        #   （:131 日志、:168 拦截计数、:439 状态字典）都是**整数计数器**语义，
        #   全项目 0 处 .acquire()/.release() 用法（同类属性在
        #   SandboxCore.py:38 与 触觉器官.py:48 均初始化为 0，可对照）。
        #   原值造成的三重故障：
        #     ① :168 拦截危险代码时执行 `Lock() += 1`
        #        → TypeError: unsupported operand type(s) for +=:
        #          '_thread.lock' and 'int'
        #        即「安全防护生效的那一刻，沙箱自己崩溃」——
        #        危险代码没被拦下，反而把防护组件打挂了。
        #     ② :439 状态字典携带 Lock 对象，下游 json.dumps 即抛
        #        TypeError: Object of type lock is not JSON serializable
        #     ③ :131 停止日志打印 '<unlocked _thread.lock object at 0x...>'
        #   修复：改为 0，与同类属性的既定写法对齐。
        self._blocked_count = 0
        self._error_count = 0
        self._lock = threading.Lock()
        self._recent_executions = []
        self._success_count = 0
        self._timeout_count = 0
    def set_sandbox_core(self, core):
        self.sandbox_core = core
    # ========== 生命周期 ==========

    def start(self):
        super().start()
        self._log(LogLevel.INFO,
                  f"已启动，超时={self._timeout_seconds}s, "
                  f"最大输出={self._max_output_chars}字符, "
                  f"黑名单关键字={len(self.DANGEROUS_KEYWORDS)}项")

    def stop(self):
        super().stop()
        self._log(LogLevel.INFO,
                  f"已停止，执行{self._total_executions}次, "
                  f"成功{self._success_count}次, 超时{self._timeout_count}次, "
                  f"错误{self._error_count}次, 拦截{self._blocked_count}次")

    # ========== 脉冲入口 ==========

    def on_pulse(self, pulse: dict[str, Any]) -> dict[str, Any] | None:
        if not self.is_running:
            return None

        event_type = pulse.get("event_type", "")
        payload = pulse.get("payload", {})

        if event_type == MotorEvent.EXECUTE:
            code = payload.get("code", "")
            language = payload.get("language", "python")
            user_name = payload.get("user_name", "unknown")
            task_id = payload.get("task_id", "unknown")
            _m49454_on = False
            try:
                import config as _c49454sb
                _m49454_on = bool(getattr(_c49454sb, "ENABLE_M49454_SANDBOX_UTF8_REPLY", False))
            except Exception as _e49454sb:
                silent_exc(_e49454sb, where="PulseCodeSandbox.on_pulse.m49454", level="debug")
                _m49454_on = False
            _m49454_cid = str(payload.get("correlation_id") or "")
            if _m49454_on and not _m49454_cid:
                _tid49454 = str(task_id or "")
                if _tid49454.startswith("ctx_code_"):
                    _rest49454 = _tid49454[len("ctx_code_"):]
                    _m49454_cid = _rest49454.rsplit("_", 1)[0] if "_" in _rest49454 else _rest49454
                elif _tid49454.startswith("ctx_file_"):
                    _m49454_cid = _tid49454[len("ctx_file_"):]
            # ★493.466 A189-1：只认服务端签发的一次性确认令牌；payload 里的
            #   human_confirmed=True 等布尔自证字段一律不作为凭据。
            _a189_token = (payload.get("confirm_token")
                           or payload.get("execution_confirm_token")
                           or payload.get("confirmation_token") or "")
            _a189_source = str(payload.get("source") or payload.get("channel") or "")
            return self._execute_code(code, language, user_name, task_id,
                                      correlation_id=(_m49454_cid if _m49454_on else ""),
                                      confirm_token=_a189_token,
                                      source=_a189_source)

        return None

    def get_resonance_conditions(self) -> list[dict[str, Any]]:
        return [
            {
                "organ_name": self.organ_name,
                "event_types": [MotorEvent.EXECUTE],
                "min_priority": 1,
            },
        ]

    # ========== 代码执行核心 ==========

    def _m49466_deny_execution(self, code: str, language: str, user_name: str,
                                task_id: str, correlation_id: str, *,
                                reason: str, source: str = "",
                                error_type: str = "execution_denied") -> dict[str, Any]:
        """★493.466 A189-1：执行准入拒绝统一出口（审计计数 + BLOCKED + 单行日志，不启动子进程）。"""
        with self._lock:
            self._blocked_count += 1
            self._total_executions += 1
        self._log(LogLevel.WARNING,
                  f"[A189][执行准入] 拒绝 reason={reason} source={source or user_name or task_id} "
                  f"language={language} code_len={len(str(code or ''))}")
        result = {
            "success": False,
            "error_type": error_type,
            "error": f"confirmation_required: {reason}",
            "reason": "confirmation_required",
            "confirmation_required": True,
            "output": "",
            "execution_time_ms": 0,
            "user_name": user_name,
            "task_id": task_id,
        }
        self._emit(SecurityEvent.BLOCKED, {
            "verdict": "blocked",
            "level": "L0",
            "reason": f"执行确认校验失败: {reason}",
        }, priority=9, layer="L0")
        self._record_execution(result)
        self._m49454_attach_result(result, correlation_id)
        self._emit_result(result)
        return result

    def _execute_code(self, code: str, language: str, user_name: str, task_id: str,
                      correlation_id: str = "", *, confirm_token: str = "",
                      source: str = "") -> dict[str, Any]:
        start_time = time.time()

        # ★493.466 A189-1：**唯一执行准入闸**（on_pulse 与直接调用共用）。
        #   默认安全：无有效一次性人工确认令牌 → execution_denied，绝不启动子进程。
        from nucleus.security.execution_confirmation import (
            validate_confirmation as _a189_validate,
        )
        _conf_ok, _conf_why = _a189_validate(confirm_token, code)
        if not _conf_ok:
            return self._m49466_deny_execution(
                code, language, user_name, task_id, correlation_id,
                reason=_conf_why, source=source)

        # ★493.122 刀2（P0）：**安全裁决接电**（开关默认 False ⇒ 关态零行为差异：
        #   只多一次布尔判断，不调 adjudicate、不打日志、不加计数）。
        #   顺序：人工确认闸（第一道）→ 伦理裁决（第二道）→ `_security_precheck`（第三道，**不许跳过**）。
        # ★493.466 A189-2：adjudicate 异常必须 fail-closed（不得 fallback passed）。
        import config as _cfg122a
        if _cfg122a.ENABLE_SANDBOX_ADJUDICATE_WIRE and self.sandbox_core is not None:
            try:
                _verdict = self.sandbox_core.adjudicate(code, {
                    "source": "PulseCodeSandbox._execute_code",
                    "user_name": user_name, "task_id": task_id,
                })
            except Exception as _e122a:
                # ★493.466 A189-2：异常 fail-closed（拒绝并广播 BLOCKED），仅可见留痕
                self._log(LogLevel.WARNING,
                          f"[裁决] 493.122 裁决异常，fail-closed: "
                          f"{type(_e122a).__name__}: {_e122a}")
                _verdict = {"verdict": "blocked",
                            "reason": f"adjudicate_exception:{type(_e122a).__name__}"}
            if str((_verdict or {}).get("verdict") or "") == "blocked":
                _reason = (str((_verdict or {}).get("reason") or "")
                           or "伦理裁决拒绝")
                # ★拒绝分支**复用既有收尾**（与 :180-209 完全同构，不另起锁块/不新建出口）
                with self._lock:
                    self._blocked_count += 1
                    self._total_executions += 1
                result = {
                    "success": False,
                    "error_type": "adjudicate_denied",
                    "error": f"伦理裁决拒绝: {_reason}",
                    "output": "",
                    "execution_time_ms": 0,
                    "user_name": user_name,
                    "task_id": task_id,
                }
                self._emit(SecurityEvent.BLOCKED, {
                    "verdict": "blocked",
                    "level": "L2",
                    "reason": f"伦理裁决拒绝: {_reason}",
                }, priority=9, layer="L0")
                self._record_execution(result)
                self._m49454_attach_result(result, correlation_id)
                self._emit_result(result)
                self._emit_digest_pulse(code, language, user_name, result)
                return result

        security_check = self._security_precheck(code)
        if not security_check["safe"]:
            # ★7-1/P1-13：沙箱执行入口可被并发调用。两个计数同属一次执行，
            #   必须在同一临界区内自增，否则并发下会出现
            #   「分类计数之和 ≠ _total_executions」的对不上账现象。
            #   复用类内已有的 self._lock（:126）；此处不在 get_stats(:431)
            #   的锁块内，故不存在重入。
            with self._lock:
                self._blocked_count += 1
                self._total_executions += 1

            result = {
                "success": False,
                "error_type": "security_blocked",
                "error": f"代码包含危险关键字: {', '.join(security_check['blocked_keywords'])}",
                "output": "",
                "execution_time_ms": 0,
                "user_name": user_name,
                "task_id": task_id,
            }
            # v9.5: 安全拦截告警标记为L0生命线层
            self._emit(SecurityEvent.BLOCKED, {
                "verdict": "blocked",
                "level": "L2",
                "reason": f"包含危险关键字: {', '.join(security_check['blocked_keywords'])}",
            }, priority=9, layer="L0")
            # ★P3-5补发射：威胁探测信号（security.threat_detected 此前有订阅无发射）
            self._emit(SecurityEvent.THREAT_DETECTED, {
                "verdict": "threat",
                "level": "L2",
                "reason": f"代码威胁探测: {', '.join(security_check['blocked_keywords'])}",
            }, priority=8, layer="L0")

            self._record_execution(result)
            self._m49454_attach_result(result, correlation_id)
            self._emit_result(result)
            self._emit_digest_pulse(code, language, user_name, result)
            return result

        try:
            output = self._run_in_sandbox(code, language)
            execution_time_ms = int((time.time() - start_time) * 1000)

            filtered_output = self._filter_output(output)

            # ★7-1/P1-13：沙箱执行入口可被并发调用。两个计数同属一次执行，
            #   必须在同一临界区内自增，否则并发下会出现
            #   「分类计数之和 ≠ _total_executions」的对不上账现象。
            #   复用类内已有的 self._lock（:126）；此处不在 get_stats(:431)
            #   的锁块内，故不存在重入。
            with self._lock:
                self._success_count += 1
                self._total_executions += 1

            result = {
                "success": True,
                "output": filtered_output,
                "original_length": len(output),
                "filtered_length": len(filtered_output),
                "execution_time_ms": execution_time_ms,
                "user_name": user_name,
                "task_id": task_id,
            }
            # v9.5: 安全通过记录标记为L1实时交互层
            self._emit(SecurityEvent.PASSED, {
                "verdict": "passed",
                "level": "L2",
            }, priority=4, layer="L1")

        except TimeoutError as _e_to:
            # ★493.129 P1-9：超时升 warning（error_type=timeout 与 _timeout_count 已存在）
            self._log(LogLevel.WARNING,
                      f"[沙箱] 代码执行超时（>{self._timeout_seconds}s，"
                      f"累计{self._timeout_count + 1}次）: {type(_e_to).__name__}")
            # ★7-1/P1-13：沙箱执行入口可被并发调用。两个计数同属一次执行，
            #   必须在同一临界区内自增，否则并发下会出现
            #   「分类计数之和 ≠ _total_executions」的对不上账现象。
            #   复用类内已有的 self._lock（:126）；此处不在 get_stats(:431)
            #   的锁块内，故不存在重入。
            with self._lock:
                self._timeout_count += 1
                self._total_executions += 1
            execution_time_ms = int((time.time() - start_time) * 1000)

            result = {
                "success": False,
                "error_type": "timeout",
                "error": f"代码执行超时（>{self._timeout_seconds}秒）",
                "output": "",
                "execution_time_ms": execution_time_ms,
                "user_name": user_name,
                "task_id": task_id,
            }

        except Exception as e:
            # ★7-1/P1-13：沙箱执行入口可被并发调用。两个计数同属一次执行，
            #   必须在同一临界区内自增，否则并发下会出现
            #   「分类计数之和 ≠ _total_executions」的对不上账现象。
            #   复用类内已有的 self._lock（:126）；此处不在 get_stats(:431)
            #   的锁块内，故不存在重入。
            with self._lock:
                self._error_count += 1
                self._total_executions += 1
            execution_time_ms = int((time.time() - start_time) * 1000)

            result = {
                "success": False,
                "error_type": "runtime_error",
                "error": str(e),
                "traceback": traceback.format_exc()[:1000],
                "output": "",
                "execution_time_ms": execution_time_ms,
                "user_name": user_name,
                "task_id": task_id,
            }
            # v9.5: 沙箱违规告警标记为L0生命线层
            self._emit(SecurityEvent.SANDBOX_VIOLATION, {
                "verdict": "blocked",
                "level": "L2",
                "reason": str(e)[:100],
            }, priority=7, layer="L0")

        self._record_execution(result)
        self._m49454_attach_result(result, correlation_id)
        self._emit_result(result)
        self._emit_digest_pulse(code, language, user_name, result)
        return result

    # ========== 知识消化脉冲发射 ==========

    def _emit_digest_pulse(self, code: str, language: str, user_name: str, result: dict[str, Any]):
        if not self.info_field or not self.pulse_core:
            return

        success = result.get("success", False)
        output = result.get("output", "")
        error = result.get("error", "")
        error_type = result.get("error_type", "")

        if success:
            content = (
                f"{user_name} 执行了 {language} 代码:\n"
                f"```\n{code}\n```\n"
                f"执行结果: {output.strip()}\n"
                f"执行耗时: {result.get('execution_time_ms', 0)}ms"
            )
        else:
            content = (
                f"{user_name} 尝试执行 {language} 代码但失败了:\n"
                f"```\n{code}\n```\n"
                f"失败原因({error_type}): {error}"
            )

        # v9.5: 知识消化脉冲标记为L2认知思考层
        digest_pulse = self.pulse_core.emit(
            source_organ=self.organ_name,
            event_type=DigestEvent.KNOWLEDGE,
            payload={
                "content": content,
                "source_organ": self.organ_name,
                "trigger_reason": f"code_execution.{'success' if success else 'failure'}",
            },
            priority=3,
            layer="L2"
        )
        self.info_field.publish(digest_pulse)

    # ========== 沙箱执行 ==========


    def _m49454_attach_result(self, result: dict, correlation_id: str) -> None:
        """★493.454 P7：开态时把发起请求的 cid 带进沙箱结果（同 cid 回执）。"""
        if not correlation_id or not isinstance(result, dict):
            return
        try:
            import config as _c49454r
            _on = bool(getattr(_c49454r, "ENABLE_M49454_SANDBOX_UTF8_REPLY", False))
        except Exception as _e49454r:
            silent_exc(_e49454r, where="PulseCodeSandbox.m49454.cfg", level="debug")
            _on = False
        if _on:
            result["correlation_id"] = str(correlation_id)[:64]

    def _run_in_sandbox(self, code: str, language: str) -> str:
        if language.lower() != "python":
            return f"[代码沙箱] 暂不支持 {language} 语言的直接执行。"

        # ★修复(v2): 从"进程内 exec + 线程超时"改为"子进程隔离执行"。
        # 原方案两个硬伤：①用户代码与框架同进程，黑名单一旦绕过即可触及框架内存
        # （包括自修改链与环境变量中的凭证）；②Python 无法强杀线程，死循环代码
        # 超时后仍占 CPU 且卡住框架退出。子进程方案：超时由 subprocess 直接 kill，
        # 逃逸影响被限制在子进程内；同时清空环境变量防凭证泄漏。
        #
        # ★修复(8-1): 在子进程隔离之上叠加「资源上限」四道防线。
        # 此前子进程虽隔离，但没有资源天花板：while True:pass 吃满一核 CPU，
        # [0]*10**9 吃光宿主机内存，父进程只能干等。现交由
        # nucleus/security/sandbox_limits.execute_code_in_subprocess 统一兜底：
        #   ① CPU 时间（RLIMIT_CPU，仅 Linux/macOS）
        #   ② 地址空间（RLIMIT_AS / Windows ctypes 看门狗）
        #   ③ 文件描述符（RLIMIT_NOFILE）
        #   ④ 进程数（RLIMIT_NPROC，防 fork 炸弹）
        # 加上 subprocess 墙钟超时与内存轮询看门狗，全平台覆盖。
        # 资源超限统一抛 SandboxTimeoutError/SandboxMemoryError（二者分别继承
        # TimeoutError / RuntimeError），_execute_code 的既有 except 分支原样接住，
        # 计数口径与错误文案无需改动。
        from nucleus.security.sandbox_limits import (
            DEFAULT_ALLOWED_BUILTINS,
            SandboxCpuLimitError,
            SandboxMemoryError,
            SandboxTimeoutError,
            execute_code_in_subprocess,
        )
        _a189_builtins = list(DEFAULT_ALLOWED_BUILTINS) + ["__import__"]

        # 最小环境：防子进程读到 WECOM_SECRET 等敏感环境变量；
        # 保留 Windows 运行 Python 必需的 SystemRoot/PATH/TEMP
        _child_env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
        }
        for _k in ("SystemRoot", "TEMP", "TMP", "PYTHONHOME"):
            if _k in os.environ:
                _child_env[_k] = os.environ[_k]

        _m49454_utf8 = False
        try:
            import config as _c49454u
            _m49454_utf8 = bool(getattr(_c49454u, "ENABLE_M49454_SANDBOX_UTF8_REPLY", False))
        except Exception as _e49454u:
            silent_exc(_e49454u, where="PulseCodeSandbox.m49454.utf8_cfg", level="debug")
            _m49454_utf8 = False
        if _m49454_utf8:
            _res = execute_code_in_subprocess(
                code,
                timeout_seconds=self._timeout_seconds,
                allowed_builtins=_a189_builtins,
                child_env=_child_env,
                utf8_mode=True,
            )
        else:
            _res = execute_code_in_subprocess(
                code,
                timeout_seconds=self._timeout_seconds,
                allowed_builtins=_a189_builtins,
                child_env=_child_env,
            )

        # 把"资源超限"这一结果翻译成沙箱既有语义的异常，交给 _execute_code
        # 的分类计数分支（TimeoutError → _timeout_count；Exception → _error_count）
        if _res.limit_hit == "cpu":
            raise SandboxCpuLimitError("代码执行超过 CPU 时间上限（30 秒）")
        if _res.limit_hit == "wall_clock":
            raise SandboxTimeoutError(
                f"代码执行超过 {self._timeout_seconds} 秒")
        if _res.limit_hit == "memory":
            raise SandboxMemoryError("代码执行超过内存上限（512MB）")

        # ★344补 2：注入留痕——事后可区分「补丁自身写错」与「环境缺符号」。
        #   只记「实际命中」的符号（子进程按 getattr 结果回报），不把
        #   白名单整表当成“已注入”（那样留痕就没判别力了）。
        try:
            from nucleus.security.sandbox_limits import (
                parse_injected_symbols as _m344_pis,
            )
            _inj = _m344_pis(_res.stderr)
            if _inj:
                self._log(LogLevel.INFO,
                          f"[344沙箱] injected={','.join(_inj)}"
                          f" count={len(_inj)} code_len={len(code)}")
        except Exception as _m344_ie:
            self._log(LogLevel.DEBUG,
                      f"344补 2 注入留痕失败: {type(_m344_ie).__name__}: {_m344_ie}")

        if _res.returncode != 0:
            _err = (_res.stderr or "").strip()
            _last = _err.splitlines()[-1] if _err else f"退出码 {_res.returncode}"
            raise RuntimeError(_last)

        return _res.stdout

    # ========== 安全检查 ==========

    def _security_precheck(self, code: str) -> dict[str, Any]:
        """★493.466 A189-2：AST 白名单预检（fail-closed）+ 旧关键字表留兼容。"""
        _src = str(code or "")
        blocked: list[str] = []
        code_lower = _src.lower()
        for keyword in self.DANGEROUS_KEYWORDS:
            if keyword.lower() in code_lower:
                blocked.append(keyword)
        if not _src.strip():
            blocked.append("empty_code")
            return {"safe": False, "blocked_keywords": blocked,
                    "reason": "empty_code"}
        try:
            _tree = ast.parse(_src, filename="<PulseCodeSandbox._security_precheck>")
        except (SyntaxError, ValueError, TypeError, RecursionError) as _e_ast:
            blocked.append(f"ast_parse_error:{type(_e_ast).__name__}")
            return {"safe": False, "blocked_keywords": blocked,
                    "reason": f"ast_parse_error:{type(_e_ast).__name__}"}
        _unsafe_nodes: list[str] = []
        _SAFE_NODES = self._SAFE_AST_NODES
        _SAFE_CALLS = self.SAFE_CALL_NAMES
        _SAFE_IMPORTS = self.SAFE_IMPORT_MODULES
        _SAFE_IMPORT_NAMES = self.SAFE_IMPORT_NAMES
        _FORBIDDEN_NAMES = self.FORBIDDEN_NAMES
        _FORBIDDEN_MODS = self.FORBIDDEN_MODULE_NAMES
        for _n in ast.walk(_tree):
            if isinstance(_n, (ast.Import, ast.ImportFrom)):
                if isinstance(_n, ast.Import):
                    for _al in _n.names:
                        _root_mod = str(_al.name or "").split(".")[0]
                        if (_root_mod not in _SAFE_IMPORTS or _al.asname):
                            _unsafe_nodes.append(f"import:{_al.name}")
                else:
                    _root_mod = str(_n.module or "").split(".")[0]
                    if _n.level or not _n.module or _root_mod not in _SAFE_IMPORTS:
                        _unsafe_nodes.append(f"import_from:{_n.module}")
                    for _al in _n.names:
                        if _al.name == "*" or str(_al.name).startswith("_") or _al.name not in _SAFE_IMPORT_NAMES:
                            _unsafe_nodes.append(f"import_name:{_al.name}")
                continue
            if not isinstance(_n, _SAFE_NODES):
                _unsafe_nodes.append(f"ast:{type(_n).__name__}")
                continue
            if isinstance(_n, ast.Name):
                _id = str(_n.id or "")
                if _id.startswith("_") or _id in _FORBIDDEN_NAMES or _id in _FORBIDDEN_MODS:
                    _unsafe_nodes.append(f"name:{_id}")
            elif isinstance(_n, ast.Attribute):
                _attr = str(_n.attr or "")
                _base = _n.value if isinstance(_n.value, ast.Name) else None
                if _attr.startswith("_") or _base is None or _base.id not in _SAFE_IMPORTS:
                    _unsafe_nodes.append(f"attribute:{_attr}")
            elif isinstance(_n, ast.Call):
                _fn = _n.func
                if isinstance(_fn, ast.Name):
                    if _fn.id not in _SAFE_CALLS:
                        _unsafe_nodes.append(f"call:{_fn.id}")
                elif isinstance(_fn, ast.Attribute):
                    _v = _fn.value if isinstance(_fn.value, ast.Name) else None
                    if (_v is None or _v.id not in _SAFE_IMPORTS
                            or str(_fn.attr).startswith("_")
                            or _fn.attr not in _SAFE_IMPORT_NAMES):
                        _unsafe_nodes.append(f"call_attr:{_fn.attr}")
                else:
                    _unsafe_nodes.append(f"call_dynamic:{type(_fn).__name__}")
            elif isinstance(_n, ast.keyword):
                if _n.arg is None:
                    _unsafe_nodes.append("call:**kwargs")
        if _unsafe_nodes:
            blocked.extend(sorted(set(_unsafe_nodes))[:12])
        return {
            "safe": len(blocked) == 0,
            "blocked_keywords": blocked,
            "reason": "" if not blocked else ",".join(blocked[:6]),
        }

    def _filter_output(self, output: str) -> str:
        filtered = output

        for pattern, replacement in self.SENSITIVE_OUTPUT_PATTERNS:
            filtered = filtered.replace(pattern, replacement)

        if len(filtered) > self._max_output_chars:
            filtered = filtered[:self._max_output_chars] + "\n\n[输出已截断]"

        return filtered

    # ========== 结果发射 ==========

    def _emit_result(self, result: dict[str, Any]):
        if self.info_field and self.pulse_core:
            # v9.5: 代码执行结果标记为L1实时交互层
            result_pulse = self.pulse_core.emit(
                source_organ=self.organ_name,
                event_type=CodeEvent.RESULT,
                target_organ="PulseMouth",
                payload=result,
                priority=4,
                layer="L1"
            )
            self.info_field.publish(result_pulse)

    # ========== 执行记录 ==========

    def _record_execution(self, result: dict[str, Any]):
        with self._lock:
            self._recent_executions.append({
                "timestamp": time.time(),
                "success": result["success"],
                "error_type": result.get("error_type", ""),
                "execution_time_ms": result.get("execution_time_ms", 0),
                "user_name": result.get("user_name", ""),
            })

            if len(self._recent_executions) > self._max_recent:
                self._recent_executions.pop(0)
    def _on_status_request(self) -> dict[str, Any]:
        return self.get_stats()
    # ========== 统计信息 ==========

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "organ": self.organ_name,
                "total_executions": self._total_executions,
                "success_count": self._success_count,
                "timeout_count": self._timeout_count,
                "error_count": self._error_count,
                "blocked_count": self._blocked_count,
                "recent_executions": list(self._recent_executions[-5:]),
            }

    # ★398刀4：预埋未接 —— 全仓 0 调用点（398 实测 64 def / 0 引用）。
    #   场共振阶段（PHASE19+）再接线；在那之前不要当它是已生效的场感知能力。
    def on_field_oscillation(self, frequency: float, amplitude: float, phase: float, field_strength: float):
        """【预留 v10.0】"""
        pass  # noqa: PIE790


# ========== 自测 ==========

# ★插件化阶段1：器官注册表声明（供 organ_loader.scan_organs_directory 扫描发现）
ORGAN_META = {
    "name": "代码沙箱",
    "class_name": "PulseCodeSandbox",
    "attr_name": "code_sandbox",
    "system": "motor",
    "always_online": False,
    "feature_flag": "enable_motor",
    "extra_deps": {},
    "post_wiring": [
        {"target": "sandbox_core", "setter": "set_sandbox_core"},
    ],
}

