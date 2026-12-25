"""ServiceRegistry 与服务解析（port of ``packages/core/src/reflect.ts``）。

``ServiceRegistry`` 安装为 ``ctx[Context.services]``，负责：

1. 服务注册（``provide``）、读写（``get`` / ``set``）与依赖通知（``notify``）；
2. 属性访问路由：官方用 ``ProxyHandler`` 拦截 ``Context`` 的属性读写，本移植由
   :class:`~cordis_port.context.Context` 的 ``__getattr__`` / ``__setattr__`` /
   ``__contains__`` 调用这里的 ``handler_get`` / ``handler_set`` / ``handler_has``；
3. 访问器（``accessor``）、命名空间（``namespace``，``ctx.std`` 即由此实现）与
   ``mixin``（把服务成员以小写别名挂到上下文上）；
4. 依赖索引（``_dependents``）与 :func:`locate` —— 沿 fiber 树解析一次服务访问。
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

from .events import EventEmitter, EventEmitterOptions
from .utils import (
    _MISSING,
    OrderedSet,
    ProtoDict,
    Tracker,
    _Symbol,
    _unwrap_target,
    get_proto,
    get_symbol,
    get_traceable,
    is_nullable,
    service_symbol,
    set_symbol,
    symbols,
    with_props,
)

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Fiber

RESERVED_WORDS = ("prototype", "then")

#: 访问器 get 签名：``(ctx, receiver, error) -> 值``
AccessorGetter = Callable[["Context", Any, BaseException], Any]
#: 访问器 set 签名：``(ctx, value, receiver, error) -> bool``
AccessorSetter = Callable[["Context", Any, Any, BaseException], bool]
AccessorOptions = Mapping[str, AccessorGetter | AccessorSetter | None]

_INTERNAL_SERVICES = (symbols.events, symbols.services, symbols.components)


def is_special_property(prop: Any) -> bool:
    """Port of ``isSpecialProperty``：绕过服务解析的「特殊属性」。

    * 非字符串（符号等）；
    * ``prototype`` / ``then`` 保留字；
    * 与 ``parseInt`` 往返一致（``"0"``、``"1"`` … 与 ``"NaN"``）；
    * ``_`` 开头（内部字段）。
    """
    if not isinstance(prop, str):
        return True
    if prop in RESERVED_WORDS:
        return True
    if prop.startswith("_"):
        return True
    if prop == "NaN":
        return True
    try:
        if str(int(prop)) == prop:
            return True
    except ValueError:
        pass
    return False


def enhance_error(error: BaseException) -> BaseException:
    """Port of ``enhanceAccessError``：保证异常消息可读。"""
    if not error.args:
        error.args = (str(error),)
    return error


@dataclass
class PropertyAccessor:
    """访问器定义：``get`` 必需，``set`` 可选。"""

    get: AccessorGetter
    set: AccessorSetter | None = None


@dataclass
class Property:
    """``props`` 表中的一条声明：服务或访问器。"""

    type: Literal["service", "accessor"]
    accessor: PropertyAccessor | None = None

    @property
    def get(self) -> AccessorGetter | None:
        return self.accessor.get if self.accessor is not None else None

    @property
    def set(self) -> AccessorSetter | None:
        return self.accessor.set if self.accessor is not None else None


@dataclass(eq=False)
class Impl:
    """服务仓库中的一条实现记录（port of ``interface Impl``）。"""

    name: str
    ctx: Context
    dependents: OrderedSet[Fiber] = field(default_factory=OrderedSet)
    release: Callable[[], None] | None = None
    value: Any = None
    check: Callable[..., Any] | None = None
    isolate: _Symbol | None = None


def _isolate_map(ctx: Context) -> Any:
    return ctx.__get_symbol__(symbols.isolate, None)


def locate(ctx: Context, name: str) -> tuple[Fiber | None, Impl | None] | None:
    """Port of ``locate``：从定义点 ``ctx`` 沿 fiber 树解析对服务 ``name`` 的访问。

    返回 ``(fiber, impl)``：

    * ``(None, impl)``：当前 fiber 自己在同一隔离层提供了该实现；
    * ``(fiber, impl)``：实现来自 ``fiber`` 的已提交视图（``_committed``）；
    * ``(fiber, None)``：``fiber`` 声明了该服务但当前没有执行；
    * ``None``：没有 fiber 声明它，或途中遇到隔离边界。
    """
    isolate = _isolate_map(ctx) or {}
    key = isolate.get(name)
    table = _isolate_map(ctx)
    fiber = ctx.fiber
    while True:
        impl: Impl | None = None
        for provision in fiber._provisions:
            if (
                provision.name == name
                and (_isolate_map(provision.ctx) or {}).get(name) == key
            ):
                impl = provision
        if impl is not None:
            return (None, impl)

        fiber_table = _isolate_map(fiber.ctx)
        while table is not fiber_table:
            if table is None:
                return None
            if isinstance(table, ProtoDict):
                if table.has_own(name):
                    return None
                table = table.proto
            elif isinstance(table, dict):
                if name in table:
                    return None
                table = get_proto(table)
            else:
                table = get_proto(table)
        committed = fiber._committed
        view = committed if committed is not None else fiber.inject
        if name in view:
            return (fiber, committed.get(name) if committed is not None else None)
        if fiber.runtime is None:
            return None
        fiber = fiber.parent.fiber


def _is_optional_declared(ctx: Context, name: str) -> bool:
    """Koishi 语义扩展：``name`` 是否由定义点 fiber（或其祖先）声明为可选依赖。"""
    table = _isolate_map(ctx)
    fiber = ctx.fiber
    while True:
        if name in getattr(fiber, "_optional", ()):
            return True
        fiber_table = _isolate_map(fiber.ctx)
        while table is not fiber_table:
            if table is None:
                return False
            if isinstance(table, ProtoDict):
                if table.has_own(name):
                    return False
                table = table.proto
            elif isinstance(table, dict):
                if name in table:
                    return False
                table = get_proto(table)
            else:
                return False
        if fiber.runtime is None:
            return False
        fiber = fiber.parent.fiber


class Namespace:
    """``ctx.std`` 一类命名空间代理：把 ``name:key`` 服务暴露为 ``ns.key``。"""

    def __init__(self, ctx: Context, prefix: str, target: Any = None) -> None:
        object.__setattr__(self, "_ns_ctx", ctx)
        object.__setattr__(self, "_ns_prefix", prefix)
        object.__setattr__(self, "_ns_target", {} if target is None else target)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_ns_"):
            raise AttributeError(name)
        if is_special_property(name):
            raise AttributeError(name)
        return self._ns_ctx._get_prop(self._ns_prefix + name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_ns_"):
            object.__setattr__(self, name, value)
            return
        if is_special_property(name):
            raise AttributeError(name)
        self._ns_ctx._set_prop(self._ns_prefix + name, value)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        if is_special_property(name):
            return name in self._ns_target
        return self._ns_ctx._has_prop(self._ns_prefix + name)

    def __getitem__(self, name: str) -> Any:
        if is_special_property(name):
            raise KeyError(name)
        return self._ns_ctx._get_prop(self._ns_prefix + name)

    def __setitem__(self, name: str, value: Any) -> None:
        if is_special_property(name):
            raise KeyError(name)
        self._ns_ctx._set_prop(self._ns_prefix + name, value)

    def __get_symbol__(self, symbol: _Symbol, default: Any = None) -> Any:
        if symbol is symbols.original:
            return self._ns_target
        return get_symbol(self._ns_target, symbol, default)

    def __has_symbol__(self, symbol: _Symbol) -> bool:
        return symbol is symbols.original

    def __repr__(self) -> str:
        return f"Namespace({self._ns_prefix.rstrip(':')!r})"


def _reflect_get(service: Any, key: str, receiver: Any) -> Any:
    """``Reflect.get(service, key, receiver)`` 的 Python 近似。"""
    raw = _unwrap_target(service)
    if isinstance(raw, Mapping):
        if key in raw:
            return raw[key]
        raise AttributeError(key)
    state = getattr(raw, "__dict__", None)
    if isinstance(state, dict) and key in state:
        return state[key]
    for cls in type(raw).__mro__:
        descriptor = vars(cls).get(key, _MISSING)
        if descriptor is _MISSING:
            continue
        if isinstance(descriptor, property):
            return descriptor.__get__(receiver, type(raw))
        if isinstance(descriptor, staticmethod):
            return descriptor.__func__
        if isinstance(descriptor, classmethod):
            return descriptor.__get__(None, type(raw))
        if inspect.isfunction(descriptor):
            def bound(*args: Any, _descriptor: Any = descriptor, **kwargs: Any) -> Any:
                return _descriptor(receiver, *args, **kwargs)

            return bound
        return descriptor
    raise AttributeError(key)


def _reflect_set(service: Any, key: str, value: Any, receiver: Any) -> bool:
    """``Reflect.set(service, key, value, receiver)`` 的 Python 近似。"""
    raw = _unwrap_target(service)
    if isinstance(raw, dict):
        raw[key] = value
        return True
    for cls in type(raw).__mro__:
        descriptor = vars(cls).get(key, _MISSING)
        if descriptor is _MISSING:
            continue
        if isinstance(descriptor, property):
            if descriptor.fset is None:
                return False
            descriptor.__set__(receiver, value)
            return True
        break
    setattr(raw, key, value)
    return True


class ServiceRegistry:
    """Port of the official ``ServiceRegistry``（``ctx[Context.services]``）。"""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.caller = ctx
        self.store: dict[Any, Impl] = {}
        self.props: dict[str, Property] = {}
        self._dependents: dict[str, OrderedSet[Fiber]] = {}
        self._events = EventEmitter(ctx, EventEmitterOptions(label="ctx[Context.services]"))
        set_symbol(self, symbols.tracker, Tracker(property="ctx", no_shadow=True))

    def for_context(self, ctx: Context) -> ServiceRegistry:
        """派生出面向 ``ctx`` 的视图（共享 ``store`` / ``props`` / ``_dependents``）。"""
        from .utils import get_use_site

        view = object.__new__(type(self))
        view.ctx = get_use_site(ctx)
        view.caller = get_symbol(ctx, symbols.shadow, None) or view.ctx
        view.store = self.store
        view.props = self.props
        view._dependents = self._dependents
        view._events = self._events.for_context(view.ctx)
        set_symbol(view, symbols.tracker, Tracker(property="ctx", no_shadow=True))
        return view

    # -- proxy handler ------------------------------------------------------
    def handler_get(self, ctx: Context, prop: Any, receiver: Any = None) -> Any:
        """Port of ``ServiceRegistry._handler.get``：``ctx.<prop>`` 的解析。"""
        if isinstance(prop, _Symbol):
            return get_traceable(ctx, ctx.__get_symbol__(prop))
        if is_special_property(prop):
            return ctx._own_get(prop)
        if ctx._has_ctx_attr(prop):
            return get_traceable(ctx, ctx._own_get(prop))

        error = AttributeError(f'cannot get property "{prop}" without inject')
        services = ctx.__get_symbol__(symbols.services)

        try:
            defn = services.props.get(prop)
            if defn is not None and defn.type == "accessor":
                accessor = defn.accessor
                if accessor is not None:
                    return accessor.get(ctx, receiver, error)

            def_site = get_symbol(ctx, symbols.shadow, None) or ctx
            if def_site.fiber.runtime is None:
                impl = services._get_impl(prop, False)
                return get_traceable(ctx, impl.value if impl is not None else None)

            def fallback() -> Any:
                result = locate(def_site, prop)
                if result is None:
                    if _is_optional_declared(def_site, prop):
                        impl = services._get_impl(prop, True)
                        return get_traceable(ctx, impl.value if impl is not None else None)
                    raise error
                _, impl = result
                if impl is not None:
                    return get_traceable(ctx, impl.value)
                error.args = (f'cannot get required service "{prop}" in inactive context',)
                raise error

            return services._events.cascade("get", ctx, prop, error, fallback)
        except BaseException as exc:  # noqa: BLE001
            raise (enhance_error(exc) if exc is error else exc) from None

    def handler_set(self, ctx: Context, prop: str, value: Any, receiver: Any = None) -> bool:
        """Port of ``ServiceRegistry._handler.set``：``ctx.<prop> = value``。"""
        if is_special_property(prop):
            ctx._own_set(prop, value)
            return True

        error = AttributeError(f'cannot set property "{prop}" without provide')
        services = ctx.__get_symbol__(symbols.services)
        defn = services.props.get(prop)
        if defn is None:
            if ctx.fiber.runtime is None:
                ctx._own_set(prop, value)
                return True
            raise enhance_error(error)

        try:
            if defn.type == "accessor":
                accessor = defn.accessor
                if accessor is None or accessor.set is None:
                    return False
                return bool(accessor.set(ctx, value, receiver, error))
            return bool(
                services._events.cascade(
                    "set",
                    ctx,
                    prop,
                    value,
                    error,
                    lambda: services.set(prop, value),
                )
            )
        except BaseException as exc:  # noqa: BLE001
            raise (enhance_error(exc) if exc is error else exc) from None

    def handler_has(self, ctx: Context, prop: Any) -> bool:
        """Port of ``ServiceRegistry._handler.has``（``name in ctx``）。"""
        if isinstance(prop, _Symbol):
            return ctx.__has_symbol__(prop)
        if is_special_property(prop):
            return ctx._has_ctx_attr(prop)
        if ctx._has_ctx_attr(prop):
            return True
        services = ctx.__get_symbol__(symbols.services)
        return prop in services.props

    # -- storage ------------------------------------------------------------
    def _get_impl(self, name: str, strict: bool = True) -> Impl | None:
        isolate = _isolate_map(self.ctx)
        key = isolate.get(name) if isolate is not None else None
        if key is None:
            return None
        impl = self.store.get(key)
        if impl is None:
            return None
        if strict and not impl.ctx.fiber.is_ready:
            return None
        return impl

    def get(self, name: str) -> Any:
        """读取服务值而不要求 ``inject``；不可用或未提供时返回 ``None``。"""
        impl = self._get_impl(name, False)
        if impl is None:
            return None
        def_site = self.caller or self.ctx
        if not impl.ctx.fiber.is_ready:
            located = locate(def_site, name)
            if located is None or located[1] is not impl:
                return None
        ctx = def_site if def_site is self.ctx else self.ctx.extend({symbols.shadow: def_site})
        return get_traceable(ctx, impl.value)

    def set(self, name: str, value: Any) -> bool:
        """修改服务值；仅提供该服务的 fiber 可写。"""
        isolate = _isolate_map(self.ctx) or {}
        key = isolate.get(name)
        impl = self.store.get(key) if key is not None else None
        if impl is None:
            raise RuntimeError(f'cannot set property "{name}" without provide')
        if impl.ctx.fiber is not self.ctx.fiber:
            raise RuntimeError(f'cannot set property "{name}" in multiple fibers')
        impl.value = value
        return True

    def provide(
        self,
        name: str,
        value: Any = None,
        check: Callable[..., Any] | None = None,
    ) -> Any:
        """注册服务实现（随当前 fiber 卸载自动注销），返回注销函数。"""

        def execute() -> Callable[[], Any]:
            existing = self.props.get(name)
            if existing is not None and existing.type != "service":
                raise RuntimeError(
                    f'property "{name}" is already declared as {existing.type}'
                )
            self.props[name] = Property(type="service")

            root = self.ctx.__get_symbol__(symbols.root, None) or self.ctx
            root_isolate = _isolate_map(root)
            if root_isolate is None:
                root_isolate = ProtoDict()
                root.__set_symbol__(symbols.isolate, root_isolate)
            if root_isolate.get(name) is None:
                dict.__setitem__(root_isolate, name, service_symbol(name))
            key = (_isolate_map(self.ctx) or {}).get(name)

            impl = Impl(
                name=name,
                ctx=self.ctx,
                value=value,
                check=check,
                isolate=key,
            )
            if key in self.store:
                raise RuntimeError(
                    f'service "{name}" has been registered at <{self.store[key].ctx.fiber.name}>'
                )
            self.store[key] = impl
            self.ctx.fiber._provisions.add(impl)
            if self.ctx.fiber.is_ready:
                self.notify([name])

            def dispose() -> Any:
                # 同步前缀：与 JS async 函数在首个 await 前同步执行一致
                if self.store.get(impl.isolate) is impl:
                    self.store.pop(impl.isolate, None)
                self.ctx.isolate(name, impl.isolate)[symbols.services].notify([name])

                async def wait_release() -> None:
                    await _wait_released(impl)
                    impl.release = None
                    self.ctx.fiber._provisions.discard(impl)

                return wait_release()

            return dispose

        return self.ctx.fiber.effect(execute, f"ctx.provide({json.dumps(name)})")

    def notify(
        self,
        names: Sequence[str],
        filter: Callable[[Context, str], bool] | None = None,
    ) -> None:
        """Port of ``notify``：重新评估依赖 ``names`` 的 fiber 并广播 ``service`` 事件。"""
        if filter is None:
            mine = _isolate_map(self.ctx) or {}

            def filter(ctx: Context, name: str) -> bool:
                return (_isolate_map(ctx) or {}).get(name) == mine.get(name)

        fibers: OrderedSet[Fiber] = OrderedSet()
        for name in names:
            for fiber in self._dependents.get(name, ()):
                fibers.add(fiber)
        for fiber in list(fibers):
            fiber._notify(names, filter)
        for name in names:
            site = self.ctx.extend()
            set_symbol(
                site,
                symbols.filter,
                lambda target, _name=name: filter(target, _name),
            )
            impl = self._get_impl(name, False)
            try:
                self._events.emit(site, "service", name, impl.value if impl is not None else None)
            except BaseException as error:  # noqa: BLE001
                from .utils import format_error

                self.ctx[symbols.components]._report_error(
                    self.ctx.fiber, format_error(error)
                )

    def _track(self, fiber: Fiber, name: str) -> None:
        self._dependents.setdefault(name, OrderedSet()).add(fiber)

    def _untrack(self, fiber: Fiber, name: str) -> None:
        fibers = self._dependents.get(name)
        if fibers is None:
            return
        fibers.discard(fiber)
        if not fibers:
            self._dependents.pop(name, None)

    # -- accessors / namespace / mixin --------------------------------------
    def accessor(
        self,
        name: str,
        options: PropertyAccessor | AccessorOptions,
    ) -> Any:
        """定义计算属性（可读写的访问器），返回注销函数。"""
        if isinstance(options, PropertyAccessor):
            accessor = options
        else:
            accessor = PropertyAccessor(
                get=cast(AccessorGetter, options.get("get")),
                set=cast(AccessorSetter | None, options.get("set")),
            )

        def execute() -> Callable[[], None]:
            existing = self.props.get(name)
            if existing is not None:
                raise RuntimeError(
                    f'property "{name}" is already declared as {existing.type}'
                )
            self.props[name] = Property(type="accessor", accessor=accessor)

            def dispose() -> None:
                self.props.pop(name, None)

            return dispose

        return self.ctx.fiber.effect(execute, f"ctx.accessor({json.dumps(name)})")

    def namespace(self, name: str) -> Any:
        """把 ``name:key`` 服务暴露为 ``ctx[name][key]``。"""
        target: dict[str, Any] = {}
        prefix = name + ":"
        return self.accessor(
            name,
            PropertyAccessor(
                get=lambda ctx, receiver, error: Namespace(ctx, prefix, target)
            ),
        )

    def mixin(
        self,
        source: Any,
        mixins: Sequence[str] | Mapping[str, str],
    ) -> Any:
        """把服务 ``source`` 的成员以别名暴露到上下文上。"""
        entries = (
            [(key, key) for key in mixins]
            if isinstance(mixins, Sequence) and not isinstance(mixins, (str, bytes))
            else list(cast(Mapping[str, str], mixins).items())
        )

        def execute() -> list[Any]:
            disposers: list[Any] = []
            for key, exposed in entries:
                def get(
                    ctx: Context,
                    receiver: Any,
                    error: BaseException,
                    key: str = key,
                ) -> Any:
                    service = _get_source(ctx, source)
                    if is_nullable(service):
                        return service
                    mixin_obj = with_props(receiver, service) if receiver is not None else service
                    value = _reflect_get(service, key, mixin_obj)
                    if not callable(value):
                        return value
                    return value

                def set_value(
                    ctx: Context,
                    value: Any,
                    receiver: Any,
                    error: BaseException,
                    key: str = key,
                ) -> bool:
                    service = _get_source(ctx, source)
                    mixin_obj = with_props(receiver, service) if receiver is not None else service
                    return _reflect_set(service, key, value, mixin_obj)

                disposers.append(
                    self.accessor(exposed, PropertyAccessor(get=get, set=set_value))
                )
            return disposers

        label = (
            f"ctx.mixin(Symbol({source.name}))"
            if isinstance(source, _Symbol)
            else f"ctx.mixin({json.dumps(source)})"
        )
        return self.ctx.fiber.effect(execute, label)

    def trace(self, value: Any) -> Any:
        """把值按需包成追踪代理。"""
        return get_traceable(self.ctx, value)

    def _bind(self, callback: Callable[..., Any]) -> Callable[..., Any]:
        """用 Proxy 追踪监听器的实参与返回值（对应官方 ``_bind``）。"""
        def bound(*args: Any, **kwargs: Any) -> Any:
            traced = [self.trace(arg) for arg in args]
            return self.trace(callback(*traced, **kwargs))

        return bound


def _get_source(ctx: Context, source: Any) -> Any:
    if isinstance(source, _Symbol):
        return ctx.__get_symbol__(source)
    return ctx._get_prop(source)


async def _wait_released(impl: Impl) -> None:
    """等待 ``impl`` 的全部依赖方完成卸载。"""
    from .utils import Deferred

    deferred = Deferred()
    impl.release = deferred.resolve
    if not impl.dependents:
        deferred.resolve()
    await deferred


# -- Context attribute helpers called by the handler -------------------------


def _ctx_attr_targets(ctx: Context):
    current: Any = ctx
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = get_proto(current)


def ctx_has_attr(ctx: Context, prop: str) -> bool:
    """``Reflect.has(target, prop)``：沿上下文原型链查找普通属性/类成员。"""
    for current in _ctx_attr_targets(ctx):
        state = getattr(current, "__dict__", None)
        if isinstance(state, dict) and prop in state:
            return True
        for cls in type(current).__mro__:
            descriptor = vars(cls).get(prop, _MISSING)
            if descriptor is not _MISSING and not getattr(
                descriptor, "_cordis_symbol_key", False
            ):
                return True
    return False


def ctx_own_get(ctx: Context, prop: str) -> Any:
    for current in _ctx_attr_targets(ctx):
        state = getattr(current, "__dict__", None)
        if isinstance(state, dict) and prop in state:
            return state[prop]
        for cls in type(current).__mro__:
            descriptor = vars(cls).get(prop, _MISSING)
            if descriptor is not _MISSING and not getattr(
                descriptor, "_cordis_symbol_key", False
            ):
                if isinstance(descriptor, property):
                    return descriptor.__get__(current, type(current))
                if isinstance(descriptor, (staticmethod, classmethod)):
                    return descriptor.__get__(current, type(current))
                return descriptor
    raise AttributeError(prop)


#: 兼容旧名称
enhanceError = enhance_error


def _install_mixins() -> None:
    """为 ServiceRegistry 安装 EventEmitter 的 ``on`` 转发方法。"""
    EventEmitter.mixin(ServiceRegistry, "_events", ["on"])


_install_mixins()
