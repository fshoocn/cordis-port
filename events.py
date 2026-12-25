"""EventEmitter：类型化事件订阅与派发（port of ``packages/core/src/events.ts``）。

主要派发模式：

==============  ==========================================================
方法             行为
==============  ==========================================================
``emit``        同步调用所有匹配监听器；抛出的异常汇总为 :class:`EventDispatchError`
``emit_async``  并发等待所有监听器；失败汇总为 :class:`EventDispatchError`
``bail``        同步依次调用，遇到第一个非 ``None`` 返回值即中止
``bail_async``  异步依次调用，遇到第一个非 ``None`` 返回值即中止
``cascade``     链式传递：每个监听器收到 ``next`` 回调（等同于旧 ``waterfall``）
==============  ==========================================================

已弃用的 ``parallel`` / ``serial`` / ``waterfall`` 分别转发到 ``emit_async`` /
``bail_async`` / ``cascade``。``Context`` 上同名的事件方法也是转发到全局
``ctx[Context.events]``（已弃用，官方建议用 ``EventEmitter`` + ``mixin``）。

监听器通过 ``ctx.fiber.effect`` 注册，随所在 fiber 卸载自动注销。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .utils import (
    Tracker,
    _Symbol,
    consume_failure,
    get_symbol,
    get_use_site,
    is_nullable,
    is_object,
    is_thenable,
    set_symbol,
    spawn,
    symbols,
)

if TYPE_CHECKING:
    from .context import Context

#: 事件名：字符串或符号
EventName = str | _Symbol


@dataclass
class EventOptions:
    """监听器注册选项。

    字段:
        prepend: 插到同事件监听器列表最前面。
        global_: 跳过 ``[Context.filter]`` 的隔离过滤（对应官方 ``global``）。
    """

    prepend: bool = False
    global_: bool = False


#: ``on`` 接受的宽松选项形式（已移除布尔简写）
EventOptionsInput = EventOptions | Mapping[str, Any] | None


@dataclass
class EventEmitterOptions:
    """``EventEmitter`` 的构造选项（对应 ``EventEmitter.Options``）。"""

    label: str | None = None
    register: Callable[..., Any] | None = None


@dataclass(eq=False)
class Hook:
    """一条已注册的监听器记录。"""

    ctx: Context
    callback: Callable[..., Any]
    prepend: bool = False
    global_: bool = False
    removed: bool = False


class EventDispatchError(Exception):
    """Port of ``AggregateError``：多个监听器失败时汇总抛出。"""

    def __init__(self, errors: list[BaseException], name: Any = None) -> None:
        self.errors = errors
        label = _event_label(name)
        super().__init__(f"one or more listeners of event {label} failed")


def _event_label(name: Any) -> str:
    if isinstance(name, _Symbol):
        return f"Symbol({name.name})"
    if name is None:
        return '"unknown"'
    return f'"{name}"'


def _aggregate(name: Any, errors: list[BaseException]) -> None:
    if not errors:
        return
    raise EventDispatchError(errors, name)


class EventEmitter[E]:
    """Port of the official ``EventEmitter``。

    每个 ``EventEmitter`` 拥有自己的 ``_hooks`` 表；``for_context`` 派生的视图共享
    同一份表，但绑定到各自的使用点上下文（用于确定监听器归属的 fiber）。
    """

    def __init__(self, ctx: Context, options: EventEmitterOptions | Mapping[str, Any] | None = None) -> None:
        self._hooks: dict[Any, list[Hook]] = {}
        self._options = _normalize_emitter_options(options)
        set_symbol(self, symbols.tracker, Tracker(property="ctx", no_shadow=True))
        self.ctx: Context = get_use_site(ctx)

    # -- 视图 ---------------------------------------------------------------
    def for_context(self, ctx: Context) -> EventEmitter[E]:
        """派生出面向 ``ctx`` 的视图（共享 ``_hooks`` 与选项）。"""
        view = object.__new__(type(self))
        view._hooks = self._hooks
        view._options = self._options
        set_symbol(view, symbols.tracker, Tracker(property="ctx", no_shadow=True))
        view.ctx = get_use_site(ctx)
        return view

    # -- mixin --------------------------------------------------------------
    @staticmethod
    def mixin(proto: Any, property: str, methods: list[str] | tuple[str, ...]) -> None:
        """把 ``methods`` 以转发方法的形式定义到 ``proto`` 上。

        转发方法形如 ``this[property][key](...args)``；若 ``proto`` 已定义同名成员则抛错。
        """
        for key in methods:
            if hasattr(proto, key):
                raise RuntimeError(
                    f'property "{key}" is already defined on the prototype'
                )

            def forward(self: Any, *args: Any, _key: str = key, _property: str = property, **kwargs: Any) -> Any:
                return getattr(getattr(self, _property), _key)(*args, **kwargs)

            setattr(proto, key, forward)

    # -- resolution ---------------------------------------------------------
    def _resolve(self, args: list[Any]) -> tuple[Any, list[Hook], Any]:
        this_arg: Any = None
        if args and not isinstance(args[0], (str, _Symbol)) and is_object(args[0]):
            this_arg = args.pop(0)
        name = args.pop(0) if args else None
        filter_callback = (
            get_symbol(this_arg, symbols.filter, None)
            if this_arg is not None
            else None
        )
        hooks = [
            hook
            for hook in list(self._hooks.get(name, ()))
            if hook.global_
            or not callable(filter_callback)
            or filter_callback(hook.ctx)
        ]
        return this_arg, hooks, name

    def _watch_async(self, hook: Hook, result: Any) -> None:
        """监听器在 ``emit`` 中返回可等待对象时，异步等待并上报异常。"""
        async def _watch() -> None:
            try:
                await result
            except BaseException as error:  # noqa: BLE001
                _report_error(hook.ctx, hook.ctx.fiber, error)

        task = spawn(_watch())
        if isinstance(task, asyncio.Task):
            task.add_done_callback(consume_failure)

    # -- dispatch -----------------------------------------------------------
    def emit(self, *args: Any) -> None:
        """同步派发事件；收集所有监听器的同步异常并汇总抛出。"""
        pending = list(args)
        _, hooks, name = self._resolve(pending)
        errors: list[BaseException] = []
        for hook in hooks:
            if hook.removed:
                continue
            try:
                result = hook.callback(*pending)
                if is_thenable(result):
                    self._watch_async(hook, result)
            except BaseException as error:  # noqa: BLE001
                errors.append(error)
        _aggregate(name, errors)

    async def emit_async(self, *args: Any) -> None:
        """异步并发派发事件；所有失败在全部结算后汇总抛出。"""
        pending = list(args)
        _, hooks, name = self._resolve(pending)

        async def invoke(hook: Hook) -> tuple[bool, Any]:
            if hook.removed:
                return True, None
            try:
                result = hook.callback(*pending)
                if is_thenable(result):
                    result = await result
                return True, result
            except BaseException as error:  # noqa: BLE001
                return False, error

        results = await asyncio.gather(*(invoke(hook) for hook in hooks))
        errors = [value for ok, value in results if not ok]
        _aggregate(name, errors)

    def bail(self, *args: Any) -> Any:
        """同步依次调用，返回第一个非 ``None`` 的结果。"""
        pending = list(args)
        _, hooks, _ = self._resolve(pending)
        for hook in hooks:
            if hook.removed:
                continue
            result = hook.callback(*pending)
            if not is_nullable(result):
                return result
        return None

    async def bail_async(self, *args: Any) -> Any:
        """异步依次调用，返回第一个非 ``None`` 的结果。"""
        pending = list(args)
        _, hooks, _ = self._resolve(pending)
        for hook in hooks:
            if hook.removed:
                continue
            result = hook.callback(*pending)
            if is_thenable(result):
                result = await result
            if not is_nullable(result):
                return result
        return None

    def cascade(self, *args: Any) -> Any:
        """链式派发：最后一个实参是链条末端的 ``inner``，监听器收到 ``next`` 回调。"""
        pending = list(args)
        _, hooks, _ = self._resolve(pending)
        inner = pending.pop() if pending else None
        index = 0

        def dispatch() -> Any:
            nonlocal index
            while index < len(hooks) and hooks[index].removed:
                index += 1
            if index >= len(hooks):
                return inner() if callable(inner) else None
            hook = hooks[index]
            index += 1
            called = False

            def next_callback() -> Any:
                nonlocal called
                if called:
                    raise RuntimeError("next() called multiple times")
                called = True
                return dispatch()

            return hook.callback(*pending, next_callback)

        return dispatch()

    # -- deprecated dispatch methods ---------------------------------------
    async def parallel(self, *args: Any) -> None:
        """已弃用：改用 :meth:`emit_async`。"""
        await self.emit_async(*args)

    async def serial(self, *args: Any) -> Any:
        """已弃用：改用 :meth:`bail_async`。"""
        return await self.bail_async(*args)

    def waterfall(self, *args: Any) -> Any:
        """已弃用：改用 :meth:`cascade`。"""
        return self.cascade(*args)

    # -- registration -------------------------------------------------------
    def _label(self, name: Any) -> str:
        base = self._options.label or "ctx"
        if isinstance(name, _Symbol):
            formatted = f"Symbol({name.name})"
        else:
            formatted = f'"{name}"'
        return f"{base}.on({formatted})"

    def _register(
        self,
        label: str,
        name: Any,
        callback: Callable[..., Any],
        options: EventOptions,
    ) -> Any:
        def execute() -> Callable[[], Any]:
            hooks = self._hooks.setdefault(name, [])
            hook = Hook(
                ctx=self.ctx,
                callback=callback,
                prepend=options.prepend,
                global_=options.global_,
            )
            if options.prepend:
                hooks.insert(0, hook)
            else:
                hooks.append(hook)

            def dispose() -> Any:
                return self._unregister(name, hook)

            return dispose

        return self.ctx.fiber.effect(execute, label)

    def _unregister(self, name: Any, hook: Hook) -> bool | None:
        hook.removed = True
        hooks = self._hooks.get(name)
        if not hooks:
            return None
        try:
            hooks.remove(hook)
        except ValueError:
            return None
        if not hooks:
            self._hooks.pop(name, None)
        return True

    def on(
        self,
        name: Any,
        listener: Callable[..., Any],
        options: EventOptionsInput = None,
    ) -> Any:
        """注册监听器并返回注销函数（随所在 fiber 卸载自动注销）。"""
        normalized = _normalize_options(options)
        self.ctx.fiber.assert_live()
        bound = self.ctx[symbols.services]._bind(listener)
        label = self._label(name)

        def next_(callback: Callable[..., Any] = bound, _options: EventOptions = normalized) -> Any:
            return self._register(label, name, callback, _options)

        register = self._options.register
        if register is None:
            return next_()
        return register(self.ctx, name, bound, normalized, next_)

    def once(
        self,
        name: Any,
        listener: Callable[..., Any],
        options: EventOptionsInput = None,
    ) -> Any:
        """注册只触发一次的监听器（首次调用前自动注销）。"""
        called = False
        registering = True
        dispose_ref: list[Any] = []

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            nonlocal called
            if called:
                return None
            called = True
            if not registering and dispose_ref:
                dispose_ref[0]()
            return listener(*args, **kwargs)

        dispose = self.on(name, wrapper, options)
        dispose_ref.append(dispose)
        registering = False
        if called:
            dispose()
        return dispose

    # camelCase aliases
    emitAsync = emit_async
    bailAsync = bail_async


def _normalize_emitter_options(options: Any) -> EventEmitterOptions:
    if options is None:
        return EventEmitterOptions()
    if isinstance(options, EventEmitterOptions):
        return options
    if isinstance(options, Mapping):
        return EventEmitterOptions(
            label=options.get("label"),
            register=options.get("register"),
        )
    return EventEmitterOptions(
        label=getattr(options, "label", None),
        register=getattr(options, "register", None),
    )


def _normalize_options(options: EventOptionsInput) -> EventOptions:
    if options is None:
        return EventOptions()
    if isinstance(options, EventOptions):
        return options
    if isinstance(options, bool):
        raise TypeError(
            "boolean shorthand for EventOptions was removed; use EventOptions(prepend=True)"
        )
    if isinstance(options, Mapping):
        return EventOptions(
            prepend=bool(options.get("prepend", False)),
            global_=bool(options.get("global", options.get("global_", False))),
        )
    return EventOptions(
        prepend=bool(getattr(options, "prepend", False)),
        global_=bool(getattr(options, "global_", getattr(options, "global", False))),
    )


def _report_error(ctx: Context, fiber: Any, error: BaseException) -> None:
    from .utils import format_error

    components = ctx.__get_symbol__(symbols.components, None)
    if components is not None:
        components._report_error(fiber, format_error(error))


# 已弃用的 ``internal/*`` 事件 → 新宿主事件映射
_FORWARDED: dict[str, tuple[Any, str]] = {
    "internal/update": ("fiber", "update"),
    "internal/fiber": (symbols.components, "fiber"),
    "internal/replace": (symbols.components, "replace"),
    "internal/status": (symbols.components, "status"),
    "internal/get": (symbols.services, "get"),
    "internal/set": (symbols.services, "set"),
    "internal/service": (symbols.services, "service"),
}


def forward_internal(
    ctx: Context,
    name: Any,
    listener: Callable[..., Any],
    options: EventOptions,
    next_: Callable[[], Any],
) -> Any:
    """Port of ``forwardInternal``：把已弃用的 ``internal/*`` 事件转发到对应宿主。"""
    if not isinstance(name, str) or name not in _FORWARDED:
        return next_()
    host, event = _FORWARDED[name]
    if host == "fiber":
        target = ctx.fiber
    else:
        target = ctx[host]
    return target.on(event, listener, options)


# camelCase alias
forwardInternal = forward_internal
AggregateError = EventDispatchError
