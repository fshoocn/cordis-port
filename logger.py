"""LoggerService 与 Logger（port of ``@cordisjs/logger``，上游已从 core 移出）。

上游把日志服务从 ``packages/core`` 移到了独立包 ``@cordisjs/logger``，并改为以
``std:logger`` 名称注册（通过 ``ctx.std.logger`` 或 ``ctx['std:logger']`` 访问）。
本模块同步该实现：

* ``LoggerService`` 是可调用服务：``ctx.std.logger('name')`` 返回 :class:`Logger`；
* 默认导出器写入环形缓冲区（``buffer`` / ``bufferSize``）；
* 导出器失败被隔离：单个导出器抛错不影响其它导出器，连续失败只上报一次；
* 日志参数中的异常链（``__cause__`` / 聚合异常 / ``SuppressedError``）会被展开；
* 格式化对不可序列化/不可格式化值安全降级。
"""

from __future__ import annotations

import json
import re
import time
import traceback
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypedDict, TypeGuard

from .events import EventDispatchError
from .service import Service
from .utils import (
    SuppressedError,
    get_symbol,
    is_object,
    is_thenable,
    spawn,
    symbols,
)

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Fiber

LoggerType = Literal["error", "info", "warn", "debug"]


class Formatter(Protocol):
    """占位符格式化器：``(值, exporter, message) -> 任意可打印值``。"""

    def __call__(self, value: Any, exporter: Exporter, message: Message) -> Any: ...


class Exporter(TypedDict, total=False):
    """导出器配置。"""

    colors: int | Literal[False]
    maxLength: int
    levels: dict[str, int]
    formatters: dict[str, Formatter]
    export: Callable[[Message], Any]


class LoggerIntercept(TypedDict, total=False):
    """拦截层中的日志配置：``name`` 覆写日志名，``level`` 覆写最低级别。"""

    name: str
    level: int


class LoggerLevel(IntEnum):
    """日志级别（数值越大越详细）。"""

    ERROR = 0
    WARN = 1
    INFO = 2
    DEBUG = 3


#: 16 色 ANSI 调色板
c16 = [6, 2, 3, 4, 5, 1]
#: 256 色 ANSI 调色板
c256 = [
    20, 21, 26, 27, 32, 33, 38, 39, 40, 41, 42, 43, 44, 45, 56, 57, 62,
    63, 68, 69, 74, 75, 76, 77, 78, 79, 80, 81, 92, 93, 98, 99, 112, 113,
    129, 134, 135, 148, 149, 160, 161, 162, 163, 164, 165, 166, 167, 168,
    169, 170, 171, 172, 173, 178, 179, 184, 185, 196, 197, 198, 199, 200,
    201, 202, 203, 204, 205, 206, 207, 208, 209, 214, 215, 220, 221,
]


def _option(exporter: Any, name: str, default: Any) -> Any:
    if exporter is None:
        return default
    if isinstance(exporter, Mapping):
        return exporter.get(name, default)
    return getattr(exporter, name, default)


def _stringify(value: Any) -> str:
    """JSON 序列化（处理循环引用；不可序列化值回退到 ``repr``）。"""
    ancestors: list[int] = []

    def sanitize(item: Any) -> Any:
        if isinstance(item, dict):
            if id(item) in ancestors:
                return "[Circular]"
            ancestors.append(id(item))
            try:
                return {key: sanitize(val) for key, val in item.items()}
            finally:
                ancestors.pop()
        if isinstance(item, (list, tuple)):
            if id(item) in ancestors:
                return "[Circular]"
            ancestors.append(id(item))
            try:
                return [sanitize(val) for val in item]
            finally:
                ancestors.pop()
        return item

    return json.dumps(sanitize(value), ensure_ascii=False, default=repr)


def _safe_format(value: Any, format_fn: Callable[[], Any], reveal: bool) -> str:
    """格式化值而不抛错；仅内置格式化器失败时回退到 ``str(value)``。"""
    try:
        return str(format_fn())
    except BaseException:  # noqa: BLE001, S110
        pass
    if reveal:
        try:
            return str(value)
        except BaseException:  # noqa: BLE001, S110
            pass
    return "[unformattable]"


def _fmt_s(value: Any, exporter: Any = None, message: Any = None) -> str:
    return str(value)


def _fmt_d(value: Any, exporter: Any = None, message: Any = None) -> int:
    return int(float(value))


def _fmt_f(value: Any, exporter: Any = None, message: Any = None) -> float:
    return float(value)


def _fmt_o(value: Any, exporter: Any = None, message: Any = None) -> str:
    return _stringify(value)


def _fmt_c(value: Any, exporter: Any = None, message: Any = None) -> str:
    return ""


def _fmt_C(value: Any, exporter: Any = None, message: Any = None) -> str:
    if message is None or exporter is None:
        return str(value)
    return Logger.color(exporter, Logger.code(message.name, _option(exporter, "colors", False)), value)


#: 默认占位符格式化器表
default_formatters: dict[str, Formatter] = {
    "s": _fmt_s,
    "d": _fmt_d,
    "i": _fmt_d,
    "f": _fmt_f,
    "o": _fmt_o,
    "O": _fmt_o,
    "c": _fmt_c,
    "C": _fmt_C,
}


@dataclass
class Message:
    """一条日志消息。"""

    sn: int
    ts: int
    name: str
    type: LoggerType
    level: int
    args: list[Any]
    fiber: weakref.ReferenceType[Fiber] | Fiber | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoggerOptions:
    """构造 :class:`Logger` 的选项。"""

    name: str
    meta: dict[str, Any] = field(default_factory=dict)
    level: int | None = None


def is_aggregate_error(error: Any) -> TypeGuard[Any]:
    """判断是否为聚合异常（带 ``errors`` 列表/元组）。"""
    return isinstance(error, BaseException) and isinstance(
        getattr(error, "errors", None), (list, tuple)
    )


def expand_error(value: Any, visited: set[int] | None = None) -> Iterator[Any]:
    """Port of ``expandError``：展开异常链（cause / 聚合异常 / SuppressedError）。"""
    if visited is None:
        visited = set()
    try:
        if not isinstance(value, BaseException):
            yield value
            return
        if id(value) in visited:
            return
        visited.add(id(value))
        cause = getattr(value, "__cause__", None)
        if cause is not None:
            yield from expand_error(cause, visited)
            yield value
            return
        if isinstance(value, SuppressedError):
            yield from expand_error(value.suppressed, visited)
            yield from expand_error(value.error, visited)
            return
        if isinstance(value, EventDispatchError):
            for error in value.errors:
                yield from expand_error(error, visited)
            return
    except BaseException:  # noqa: BLE001, S110
        pass
    yield value


class Logger:
    """Port of the official ``Logger``。"""

    name: str
    level: int
    meta: dict[str, Any]

    def __init__(self, options: LoggerOptions, service: LoggerService) -> None:
        self.name = options.name
        self.level = options.level if options.level is not None else int(LoggerLevel.INFO)
        self.meta = options.meta
        self._service = service

    @staticmethod
    def color(exporter: Exporter, code: int, value: Any, decoration: str = "") -> str:
        """按 ``exporter.colors`` 用 ANSI 转义序列着色。"""
        colors = _option(exporter, "colors", False)
        if not colors:
            return str(value)
        color_code = str(code) if code < 8 else f"8;5;{code}"
        tail = decoration if colors >= 2 else ""
        return f"\x1b[3{color_code}{tail}m{value}\x1b[0m"

    @staticmethod
    def code(name: str, level: int | Literal[False] | None = None) -> int:
        """用稳定哈希把日志名映射到调色板颜色。"""
        hash_value = 0
        for char in name:
            hash_value = ((hash_value << 3) - hash_value) + ord(char) + 13
            hash_value &= 0xFFFFFFFF
        if hash_value >= 0x80000000:
            hash_value -= 0x100000000
        if not level:
            colors: list[int] = []
        elif level >= 2:
            colors = c256
        else:
            colors = c16
        if not colors:
            return 0
        return colors[abs(hash_value) % len(colors)]

    @staticmethod
    def format(exporter: Exporter, message: Message) -> str:
        """把消息格式化为文本（占位符替换 + 逐行截断）。"""
        args = list(message.args)
        if args and isinstance(args[0], BaseException):
            args[0] = "".join(
                traceback.format_exception(type(args[0]), args[0], args[0].__traceback__)
            )
            args.insert(0, "%s")
        elif not args or not isinstance(args[0], str):
            args.insert(0, "%o")

        fmt: str = args.pop(0) if args else ""
        custom_formatters = _option(exporter, "formatters", None) or {}

        def replace(match: re.Match[str]) -> str:
            if match.group(0) == "%%":
                return "%"
            char = match.group(1)
            custom = custom_formatters.get(char)
            formatter = custom if custom is not None else default_formatters.get(char)
            if callable(formatter):
                value = args.pop(0) if args else None
                return _safe_format(
                    value,
                    lambda: formatter(value, exporter, message),
                    custom is None,
                )
            return match.group(0)

        fmt = re.sub(r"%([a-zA-Z%])", replace, fmt)

        custom_o = custom_formatters.get("o")
        o_formatter = custom_o if custom_o is not None else default_formatters["o"]
        for arg in args:
            if is_object(arg):
                fmt += " " + _safe_format(
                    arg,
                    lambda arg=arg: o_formatter(arg, exporter, message),
                    custom_o is None,
                )
            else:
                fmt += " " + _safe_format(arg, lambda arg=arg: arg, True)

        max_length = _option(exporter, "maxLength", 10240)
        lines = re.split(r"\r?\n", fmt)
        return "\n".join(
            line[:max_length] + ("..." if len(line) > max_length else "") for line in lines
        )

    # -- logging methods ----------------------------------------------------
    def error(self, *args: Any) -> None:
        self._method("error", int(LoggerLevel.ERROR))(*args)

    def warn(self, *args: Any) -> None:
        self._method("warn", int(LoggerLevel.WARN))(*args)

    def warning(self, *args: Any) -> None:
        self.warn(*args)

    def info(self, *args: Any) -> None:
        self._method("info", int(LoggerLevel.INFO))(*args)

    def debug(self, *args: Any) -> None:
        self._method("debug", int(LoggerLevel.DEBUG))(*args)

    def _method(self, type_: LoggerType, level: int) -> Callable[..., None]:
        def method(*args: Any) -> None:
            if len(args) == 1 and is_object(args[0]):
                for value in expand_error(args[0]):
                    self._dispatch(type_, level, [value], False)
            else:
                self._dispatch(type_, level, list(args), False)

        return method

    def _dispatch(self, type_: LoggerType, level: int, args: list[Any], report: bool) -> None:
        service = self._service
        states = service._states
        sn = service._sn_message + 1
        service._sn_message = sn
        ts = int(time.time() * 1000)

        def get_state(exporter: Any) -> dict[str, Any]:
            key = id(exporter)
            state = states.get(key)
            if state is None:
                state = {"success": 0, "reported": None, "exporter": exporter}
                states[key] = state
            return state

        def resolve(exporter: Any) -> None:
            if report:
                return
            state = get_state(exporter)
            state["success"] = max(state["success"], sn)

        def reject(exporter: Any) -> bool:
            if report:
                return False
            state = get_state(exporter)
            success = state["success"]
            reported = state["reported"]
            if reported is not None and not (reported < success < sn):
                return False
            state["reported"] = sn
            return True

        errors: list[BaseException] = []
        for exporter in list(service.exporters.values()):
            try:
                levels = _option(exporter, "levels", None) or {}
                target_level = levels.get(
                    self.name,
                    levels.get(
                        "default",
                        self.level if self.level is not None else int(LoggerLevel.INFO),
                    ),
                )
                if target_level is not None and int(target_level) < int(level):
                    continue
                message = Message(
                    sn=sn,
                    ts=ts,
                    type=type_,
                    level=int(level),
                    name=self.name,
                    args=args,
                    fiber=self.meta.get("fiber"),
                    meta={k: v for k, v in self.meta.items() if k != "fiber"},
                )
                export = _option(exporter, "export", None)
                result = export(message)
                if is_object(result):
                    if is_thenable(result):
                        async def watch(
                            awaitable: Any = result, exp: Any = exporter
                        ) -> None:
                            try:
                                await awaitable
                            except BaseException as error:  # noqa: BLE001
                                if reject(exp):
                                    self._report(error)
                            else:
                                resolve(exp)

                        handle = spawn(watch())
                        if hasattr(handle, "add_done_callback"):
                            from .utils import consume_failure

                            handle.add_done_callback(consume_failure)
                    else:
                        resolve(exporter)
                else:
                    resolve(exporter)
            except BaseException as error:  # noqa: BLE001
                if reject(exporter):
                    errors.append(error)
        for error in errors:
            self._report(error)

    def _report(self, error: Any) -> None:
        logger = self._service("logger")
        for value in expand_error(error):
            logger._dispatch("error", int(LoggerLevel.ERROR), [value], True)


class LoggerService(Service[LoggerIntercept]):
    """Port of the official ``LoggerService``（注册为 ``std:logger``）。"""

    buffer_size = 1000

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "std:logger")
        self.buffer: list[Message] = []
        self._sn_message = 0
        self._sn_exporter = 0
        self._states: dict[int, dict[str, Any]] = {}
        self.exporters: dict[int, Exporter] = {}

        self.exporter(
            {
                "colors": 3,
                "export": self._buffer_export,
            }
        )

        def on_error(fiber: Fiber, error: Any) -> None:
            if _isolate_key(fiber.ctx, "std:logger") != _isolate_key(ctx, "std:logger"):
                return
            logger = fiber.ctx.get("std:logger")
            if logger is not None:
                logger.error(error)

        ctx[symbols.components].on("error", on_error)

    @property
    def bufferSize(self) -> int:
        return self.buffer_size

    @bufferSize.setter
    def bufferSize(self, value: int) -> None:
        self.buffer_size = int(value)

    def _buffer_export(self, message: Message) -> None:
        self.buffer.append(message)
        overflow = len(self.buffer) - self.buffer_size
        if overflow == 1:
            self.buffer.pop(0)
        elif overflow > 1:
            del self.buffer[:overflow]

    def exporter(self, exporter: Exporter) -> Any:
        """注册日志导出器（随当前 fiber 卸载自动注销）。"""
        def execute() -> Callable[[], None]:
            self._sn_exporter += 1
            exporter_id = self._sn_exporter
            self.exporters[exporter_id] = exporter

            def dispose() -> None:
                self.exporters.pop(exporter_id, None)

            return dispose

        return self.ctx.effect(execute, "logger.exporter()")

    def __invoke__(self, name: str | None = None) -> Logger:
        caller = get_symbol(self, symbols.caller, None)
        config = self.__resolve_intercept__() or {}
        fiber = (caller or self.ctx).fiber
        if name is None:
            name = config.get("name")
        if name is None:
            name = _hyphenate(fiber.name)
        return Logger(
            LoggerOptions(
                name=name,
                level=config.get("level"),
                meta={"fiber": _weak_fiber(fiber)},
            ),
            self,
        )

    # -- level shortcuts -----------------------------------------------------
    def error(self, *args: Any) -> None:
        self().error(*args)

    def warn(self, *args: Any) -> None:
        self().warn(*args)

    def warning(self, *args: Any) -> None:
        self().warn(*args)

    def info(self, *args: Any) -> None:
        self().info(*args)

    def debug(self, *args: Any) -> None:
        self().debug(*args)

    def __repr__(self) -> str:
        return f"<LoggerService buffer={len(self.buffer)}>"


def _isolate_key(ctx: Context, name: str) -> Any:
    isolate = ctx.__get_symbol__(symbols.isolate, None)
    if isolate is None:
        return None
    return isolate.get(name)


def _hyphenate(value: str) -> str:
    """把驼峰/下划线标识符转成连字符风格（``MyPlugin`` → ``my-plugin``）。"""
    result: list[str] = []
    for index, char in enumerate(value):
        if char == "_":
            result.append("-")
            continue
        if char.isupper():
            if index and value[index - 1] not in ":-" and not value[index - 1].isupper():
                result.append("-")
            result.append(char.lower())
        else:
            result.append(char)
    return "".join(result)


def _weak_fiber(fiber: Fiber | None) -> weakref.ReferenceType[Fiber] | Fiber | None:
    if fiber is None:
        return None
    try:
        return weakref.ref(fiber)
    except TypeError:
        return fiber
