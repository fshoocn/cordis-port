"""Service 基类（port of ``packages/core/src/service.ts``）。

``Service`` 是所有可通过 ``ctx.xxx`` 访问的服务的基类：构造时把自身登记到
``ctx[Context.services]``，并携带 ``Tracker`` 以支持「关联服务」「定义点/使用点」
追踪语义。

官方使用符号键成员（``[symbols.invoke]``、``[symbols.filter]`` …）；Python 没有
符号键语法，本移植把协议符号映射到 dunder 方法：

============================  ==================================
官方符号                       Python 方法
============================  ==================================
``symbols.invoke``            ``__invoke__``
``symbols.filter``            ``__filter__``
``symbols.extend``            ``__extend__``
``symbols.mergeIntercept``    ``__merge_intercept__``
``symbols.resolveIntercept``  ``__resolve_intercept__``
``symbols.check``             ``__check__``
``symbols.init``              ``__init_service__``
============================  ==================================
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, TypeVar, cast

from .utils import (
    ProtoDict,
    Tracker,
    apply_traceable,
    create_callable,
    create_traceable,
    get_proto,
    get_symbol,
    is_nullable,
    register_protocol,
    set_symbol,
    symbols,
)

if TYPE_CHECKING:
    from .context import Context

ConfigT = TypeVar("ConfigT")

register_protocol(symbols.invoke, "__invoke__")
register_protocol(symbols.filter, "__filter__")
register_protocol(symbols.extend, "__extend__")
register_protocol(symbols.mergeIntercept, "__merge_intercept__")
register_protocol(symbols.resolveIntercept, "__resolve_intercept__")
register_protocol(symbols.check, "__check__")
register_protocol(symbols.init, "__init_service__")


def merge_intercept_config(host: Any, *values: Any) -> Any:
    """默认的拦截配置合并实现：对映射做浅合并（后者覆盖前者）。

    与官方 ``Object.assign({}, ...values)`` 对应；非映射值会被忽略。
    """
    result: dict[Any, Any] = {}
    for value in values:
        if isinstance(value, Mapping):
            result.update(value)
    return result


def resolve_intercept_config(host: Any) -> Any:
    """Port of ``[symbols.resolveIntercept]``：解析当前调用方的生效配置。

    优先级从低到高：

    1. 声明该依赖的 fiber 在 ``inject`` 中写下的元数据（经 :func:`reflect.locate` 找到）；
    2. 上下文拦截层（``ctx[Context.intercept]`` 原型链），越靠近当前上下文优先级越高。

    最后通过 ``__merge_intercept__`` 合并。
    """
    from .reflect import locate

    values: list[Any] = []
    intercept = host.ctx.__get_symbol__(symbols.intercept, None)
    while intercept is not None and host.name in intercept:
        has_own = (
            intercept.has_own(host.name)
            if isinstance(intercept, ProtoDict)
            else host.name in intercept
        )
        if has_own:
            values.insert(0, intercept[host.name])
        intercept = get_proto(intercept) if not isinstance(intercept, ProtoDict) else intercept.proto
    caller = get_symbol(host, symbols.caller, None) or host.ctx
    result = locate(caller, host.name)
    entry = None
    if result is not None and result[0] is not None:
        entry = result[0].inject.get(host.name)
    if not is_nullable(entry):
        values.insert(0, entry)
    merge = get_symbol(host, symbols.mergeIntercept, None)
    if callable(merge):
        return merge(*values)
    return merge_intercept_config(host, *values)


class Service[ConfigT]:
    """Port of the official abstract ``Service`` class."""

    # 官方静态符号（命名与 TS 版保持一致，便于对照阅读）
    init = symbols.init
    check = symbols.check
    invoke = symbols.invoke
    metadata = symbols.metadata
    extend = symbols.extend
    tracker = symbols.tracker
    mergeIntercept = symbols.mergeIntercept
    resolveIntercept = symbols.resolveIntercept

    # Python 风格别名
    init_key = symbols.init
    check_key = symbols.check
    invoke_key = symbols.invoke
    metadata_key = symbols.metadata
    extend_key = symbols.extend
    tracker_key = symbols.tracker
    merge_intercept_key = symbols.mergeIntercept
    resolve_intercept_key = symbols.resolveIntercept

    name: str
    ctx: Context
    #: 服务名；子类可直接写 ``provide = "foo"``，无需在构造时显式传 name
    provide: str | None = None
    Config: Any = None

    def __init__(self, ctx: Context, name: str | None = None) -> None:
        resolved_name = name or getattr(type(self), "provide", None)
        if not resolved_name:
            raise ValueError("service name is required")

        tracker = Tracker(associate=resolved_name, property="ctx")
        self.ctx = ctx
        self.name = resolved_name
        set_symbol(self, symbols.tracker, tracker)

        check = self._resolve_check()
        if check is not None:
            set_symbol(self, symbols.check, check)
        ctx[symbols.services].provide(resolved_name, self, check)

    # -- 可调用服务 ----------------------------------------------------------
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """可调用服务入口：对应官方 ``createCallable`` + ``applyTraceable``。"""
        if getattr(type(self), "__invoke__", None) is None:
            raise TypeError(f"service {self.name!r} is not callable")
        tracker = get_symbol(self, symbols.tracker, None)
        proxy = create_traceable(self.ctx, self, tracker) if tracker is not None else self
        return apply_traceable(proxy, self, None, args, kwargs)

    def _resolve_check(self) -> Callable[..., Any] | None:
        """收集子类声明的可用性检查（``__check__`` / ``check_method`` / 实例属性）。"""
        for klass in type(self).__mro__:
            if klass is Service:
                break
            if "__check__" in vars(klass):
                return vars(klass)["__check__"]
            if "check_method" in vars(klass):
                return vars(klass)["check_method"]
        candidate = self.__dict__.get("check")
        if callable(candidate):
            return cast(Callable[..., Any], candidate)
        return None

    # -- 协议方法 ------------------------------------------------------------
    def __filter__(self, ctx: Context) -> bool:
        """Port of ``[symbols.filter]``：仅同一隔离层内的监听器会被通知。"""
        isolate = ctx.__get_symbol__(symbols.isolate, {})
        mine = self.ctx.__get_symbol__(symbols.isolate, {})
        return isolate.get(self.name) == mine.get(self.name)

    def __extend__(self, props: Mapping[Any, Any] | None = None) -> Any:
        """Port of ``[symbols.extend]``：派生一个带附加属性的服务视图。"""
        raw = get_symbol(self, symbols.original, None) or self
        raw_cls = type(raw)
        if getattr(raw_cls, "__invoke__", None) is not None:
            extended: Any = create_callable(
                raw.name, raw, get_symbol(raw, symbols.tracker)
            )
        else:
            extended = object.__new__(raw_cls)
            extended.__dict__.update(raw.__dict__)
        for key, value in (props or {}).items():
            setattr(extended, key, value)
        return extended

    def __merge_intercept__(self, *values: ConfigT) -> ConfigT:
        """Port of ``[symbols.mergeIntercept]``：默认浅合并。"""
        return cast(ConfigT, merge_intercept_config(self, *values))

    def __resolve_intercept__(self) -> ConfigT:
        """Port of ``[symbols.resolveIntercept]``。"""
        return cast(ConfigT, resolve_intercept_config(self))

    def __check__(self) -> bool:
        """兼容默认实现：子类可重写为可用性判断。"""
        return True

    def __getitem__(self, name: Any) -> Any:
        if isinstance(name, str):
            return getattr(self, name)
        return get_symbol(self, name)

    def __setitem__(self, name: Any, value: Any) -> None:
        if isinstance(name, str):
            setattr(self, name, value)
            return
        set_symbol(self, name, value)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={getattr(self, 'name', '?')!r}>"


def is_service_instance(value: Any) -> bool:
    """Port of the official ``Symbol.hasInstance``：支持追踪代理。"""
    if value is None:
        return False
    seen: set[int] = set()
    current = value
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, Service):
            return True
        original = get_symbol(current, symbols.original, None)
        if original is None or original is current:
            break
        current = original
    return False
