"""基础设施：符号表、追踪代理、错误工具（port of ``packages/core/src/utils.ts``）。

JavaScript 的 ``Symbol`` / ``Proxy`` / 原型链在 Python 中没有直接对应物，本模块负责模拟：

* ``Symbol.for(name)`` → 全局单例 :class:`_Symbol`（同名同对象）；``Symbol(name)`` → :func:`_new_symbol`；
* ``obj[symbols.x]`` → :func:`set_symbol` / :func:`get_symbol` / :func:`has_symbol`；
* ``Object.create(proto)`` → :class:`ProtoDict` 或对象的 ``__proto__`` 链接；
* ``new Proxy(value, handler)`` → :class:`_TraceableProxy`（追踪代理）与 :class:`_PropsProxy`（属性覆盖代理）。

其余工具与官方一一对应：:class:`ValidationError`、:func:`try_awaitable`、
:func:`compose_error`、:func:`format_error`、:func:`build_stack`、:class:`SuppressedError`。
"""

from __future__ import annotations

import asyncio
import inspect
import traceback
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any, NoReturn, TypeGuard, TypeVar, cast
from weakref import WeakKeyDictionary

_MISSING = object()
ValueT = TypeVar("ValueT")
ResultT = TypeVar("ResultT")


class DisposableList[T]:
    """有序的销毁函数列表（保留自早期移植的辅助容器）。

    * ``push`` 追加并返回可幂等的删除函数（重复调用返回 ``False``）；
    * ``delete`` 按值删除；
    * ``clear`` 清空并**逆序**返回（与卸载时「后注册先销毁」的顺序一致）。
    """

    def __init__(self) -> None:
        self._sn = 0
        self._map: dict[int, T] = {}
        self._weak: WeakKeyDictionary[Any, int] = WeakKeyDictionary()
        self._strong: dict[int, T] = {}

    @property
    def length(self) -> int:
        return len(self._map)

    def __len__(self) -> int:
        return len(self._map)

    def _remember(self, value: T, serial: int) -> None:
        try:
            self._weak[value] = serial  # type: ignore[index]
        except TypeError:
            self._strong[id(value)] = value

    def _recall(self, value: T) -> int | None:
        try:
            serial = self._weak.get(value)  # type: ignore[arg-type]
            return None if serial is None else serial
        except TypeError:
            if self._strong.get(id(value)) is not value:
                return None
            for serial, item in self._map.items():
                if item is value:
                    return serial
            return None

    def push(self, value: T) -> Callable[[], bool]:
        self._sn += 1
        serial = self._sn
        self._map[serial] = value
        self._remember(value, serial)

        def dispose() -> bool:
            self._strong.pop(id(value), None)
            return self._map.pop(serial, _MISSING) is not _MISSING

        return dispose

    def unshift(self, value: T) -> Callable[[], bool]:
        previous = self.clear()
        dispose = self.push(value)
        for item in previous:
            self.push(item)
        return dispose

    def delete(self, value: T) -> bool:
        serial = self._recall(value)
        if serial is None:
            return False
        self._strong.pop(id(value), None)
        return self._map.pop(serial, _MISSING) is not _MISSING

    def clear(self) -> list[T]:
        values = list(self._map.values())
        self._map.clear()
        self._weak = WeakKeyDictionary()
        self._strong.clear()
        values.reverse()
        return values

    def __iter__(self) -> Iterator[T]:
        return iter(self._map.values())

    def __repr__(self) -> str:
        return repr(list(self))


class OrderedSet[T]:
    """按插入顺序遍历的集合（对应 JS ``Set`` 的迭代顺序语义）。"""

    __slots__ = ("_data",)

    def __init__(self, iterable: Any = ()) -> None:
        self._data: dict[T, None] = dict.fromkeys(iterable)

    def add(self, item: T) -> None:
        self._data[item] = None

    def discard(self, item: T) -> None:
        self._data.pop(item, None)

    def remove(self, item: T) -> None:
        del self._data[item]

    def clear(self) -> None:
        self._data.clear()

    def __contains__(self, item: object) -> bool:
        return item in self._data

    def __iter__(self) -> Iterator[T]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __bool__(self) -> bool:
        return bool(self._data)

    def __repr__(self) -> str:
        return f"OrderedSet({list(self._data)!r})"


class _Symbol:
    """``Symbol.for(name)`` 的等价物：同名符号全局唯一。"""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f"Symbol.for({self.name!r})"

    def __str__(self) -> str:
        return self.name


_symbol_registry: dict[str, _Symbol] = {}


def _symbol_for(name: str) -> _Symbol:
    symbol = _symbol_registry.get(name)
    if symbol is None:
        symbol = _Symbol(name)
        _symbol_registry[name] = symbol
    return symbol


def _new_symbol(name: str) -> _Symbol:
    """对应 JS 的 ``Symbol(name)``：每次调用生成全新对象，可用作服务隔离键。"""
    return _Symbol(name)


_SERVICE_PREFIX = "cordis.service."


def service_symbol(name: str) -> _Symbol:
    """为服务名生成隔离键（对应官方 ``Symbol(name)``）。"""
    return _new_symbol(_SERVICE_PREFIX + name)


class _Symbols:
    """一一对应官方 ``symbols`` 常量表。"""

    # internal symbols —— 内部机制
    shadow = _symbol_for("cordis.shadow")
    caller = _symbol_for("cordis.caller")
    receiver = _symbol_for("cordis.receiver")
    original = _symbol_for("cordis.original")
    decorator = _symbol_for("cordis.decorator")
    initHooks = _symbol_for("cordis.initHooks")
    checkProto = _symbol_for("cordis.checkProto")

    # context symbols —— 上下文协议
    root = _symbol_for("cordis.root")
    filter = _symbol_for("cordis.filter")
    isolate = _symbol_for("cordis.isolate")
    intercept = _symbol_for("cordis.intercept")
    events = _symbol_for("cordis.events")
    services = _symbol_for("cordis.services")
    components = _symbol_for("cordis.components")

    # service symbols —— 服务协议
    init = _symbol_for("cordis.init")
    check = _symbol_for("cordis.check")
    invoke = _symbol_for("cordis.invoke")
    metadata = _symbol_for("cordis.metadata")
    extend = _symbol_for("cordis.extend")
    tracker = _symbol_for("cordis.tracker")
    mergeIntercept = _symbol_for("cordis.mergeIntercept")
    resolveIntercept = _symbol_for("cordis.resolveIntercept")

    # ``Context.is`` 类型协议（``Symbol.for('cordis.is')``）
    is_context = _symbol_for("cordis.is")


symbols = _Symbols()


@dataclass
class Tracker:
    """Port of ``interface Tracker``：描述如何从对象追踪回上下文。

    字段:
        associate: 关联服务名。访问 ``ctx.foo.bar`` 时若存在 ``foo:bar`` 服务，
            会把访问转发给它。
        property: 对象持有上下文所用的属性名（通常是 ``ctx``）。
        no_shadow: 为 ``True`` 时不创建 shadow 上下文（如 Registry / EventEmitter）。
    """

    associate: str | None = None
    property: str | None = None
    no_shadow: bool = False

    def __getattr__(self, name: str) -> Any:
        if name == "noShadow":
            return self.no_shadow
        raise AttributeError(name)


class ValidationError(TypeError):
    """Port of ``ValidationError``：Standard Schema 校验失败。"""

    name = "ValidationError"

    def __init__(
        self,
        issues: Any,
        message: str = "invalid config",
    ) -> None:
        self.issues = list(issues) if isinstance(issues, (list, tuple)) else [issues]
        lines: list[str] = []
        for issue in self.issues:
            text = _issue_message(issue)
            path = _issue_path(issue)
            if path:
                lines.append(f"  - {text} (at {self.format_path(path)})")
            else:
                lines.append(f"  - {text}")
        super().__init__(f"{message}:\n" + "\n".join(lines))

    @staticmethod
    def normalize_path(path: Any = None) -> list[Any]:
        segments = []
        for segment in path or []:
            if isinstance(segment, dict):
                segments.append(segment.get("key", segment))
            else:
                segments.append(getattr(segment, "key", segment))
        return segments

    @classmethod
    def format_path(cls, path: Any = None) -> str:
        return ".".join(str(part) for part in cls.normalize_path(path))

    @classmethod
    def is_(cls, error: Any) -> TypeGuard[ValidationError]:
        return isinstance(error, ValidationError) or bool(
            getattr(error, "_cordis_validation_error", False)
        )


def _issue_message(issue: Any) -> str:
    if isinstance(issue, dict):
        return str(issue.get("message", issue))
    message = getattr(issue, "message", None)
    return str(message if message is not None else issue)


def _issue_path(issue: Any) -> Any:
    if isinstance(issue, dict):
        return issue.get("path")
    return getattr(issue, "path", None)


# 官方静态方法名为 ``is``：Python 语法中 ``is`` 是关键字，用 ``is_`` 暴露，
# 同时通过 getattr 兼容 ``ValidationError.is(error)`` 写法。
ValidationError._cordis_validation_error = True  # type: ignore[attr-defined]
setattr(ValidationError, "is", ValidationError.is_)


_SYMBOL_PREFIX = "_cordis_"
_PROTO_ATTR = "__proto__"

#: 协议符号 → Python dunder 方法名（由 :mod:`service` 注册）
_PROTOCOL_METHODS: dict[_Symbol, str] = {}


def register_protocol(symbol: _Symbol, attr: str) -> _Symbol:
    """声明「符号 ``symbol`` 由名为 ``attr`` 的 dunder 方法实现」。"""
    _PROTOCOL_METHODS[symbol] = attr
    return symbol


def _symbol_attr(symbol: _Symbol) -> str:
    return _SYMBOL_PREFIX + symbol.name.replace(".", "_")


def protocol_attr(symbol: _Symbol) -> str | None:
    """查询符号映射的 dunder 方法名；未注册返回 ``None``。"""
    return _PROTOCOL_METHODS.get(symbol)


def set_symbol(value: Any, symbol: _Symbol, data: Any) -> Any:
    """Port of ``obj[symbols.x] = data``：写入符号槽位。"""
    custom = getattr(type(value), "__set_symbol__", None)
    if custom is not None:
        custom(value, symbol, data)
        return value
    if isinstance(value, dict):
        value[symbol] = data
        return value
    state = getattr(value, "__dict__", None)
    attr = _symbol_attr(symbol)
    if state is not None and attr in state:
        state[attr] = data
        return value
    try:
        object.__setattr__(value, attr, data)
    except (AttributeError, TypeError):
        if state is not None:
            state[attr] = data
    return value


def get_symbol(value: Any, symbol: _Symbol, default: Any = None) -> Any:
    """Port of ``obj[symbols.x]``：读取符号槽位（沿原型链上溯，支持协议 dunder 回退）。"""
    custom = getattr(type(value), "__get_symbol__", None)
    if custom is not None:
        return custom(value, symbol, default)
    current = value
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, dict):
            if symbol in current:
                return current[symbol]
        else:
            state = getattr(current, "__dict__", None)
            attr = _symbol_attr(symbol)
            if state is not None and attr in state:
                return state[attr]
            if attr in vars(type(current)):
                return vars(type(current))[attr]
        current = get_proto(current)
    protocol = protocol_attr(symbol)
    if protocol is not None:
        method = getattr(value, protocol, None)
        if callable(method):
            return method
    return default


def has_symbol(value: Any, symbol: _Symbol) -> bool:
    """符号槽位是否存在（用 ``_MISSING`` 哨兵区分「值为 None」与「不存在」）。"""
    return get_symbol(value, symbol, _MISSING) is not _MISSING


def get_proto(value: Any) -> Any:
    """读取 ``__proto__`` 原型链接。"""
    state = getattr(value, "__dict__", None)
    if state is not None and _PROTO_ATTR in state:
        return state[_PROTO_ATTR]
    if isinstance(value, dict):
        return value.get(_PROTO_ATTR)
    return None


def set_proto(value: Any, prototype: Any) -> Any:
    """建立「实例 → 原型」链接（对应 ``Object.create`` 的原型语义）。"""
    if isinstance(value, dict):
        value[_PROTO_ATTR] = prototype
        return value
    state = getattr(value, "__dict__", None)
    if state is not None:
        state[_PROTO_ATTR] = prototype
    return value


def create(prototype: Any = None) -> dict[str, Any]:
    """``Object.create(proto)`` → 带 ``__proto__`` 链接的字典。"""
    return {_PROTO_ATTR: prototype}


def _has_own_symbol(value: Any, symbol: _Symbol) -> bool:
    """判断符号是否为「自有」（不沿原型链），对应 ``Object.hasOwn``。"""
    if isinstance(value, dict):
        return symbol in value
    state = getattr(value, "__dict__", None)
    if state is not None:
        local_symbols = state.get("_symbols")
        if isinstance(local_symbols, dict) and symbol in local_symbols:
            return True
        if symbol in state:
            return True
        if _symbol_attr(symbol) in state:
            return True
    return _symbol_attr(symbol) in vars(type(value))


def is_constructor(func: Any) -> bool:
    """Port of ``isConstructor``：Python 中只有类是构造器。"""
    return inspect.isclass(func)


def is_object(value: Any) -> bool:
    """Port of ``isObject``：排除 ``None`` 与标量，其余对象/函数/容器均视为对象。"""
    if value is None or value is True or value is False:
        return False
    return not isinstance(value, (str, bytes, int, float, complex))


def is_nullable(value: Any) -> bool:
    """Port of ``isNullable``：仅 ``None``。"""
    return value is None


def is_thenable(value: Any) -> TypeGuard[Awaitable[Any]]:
    """是否为可等待对象（模拟 JS 的 thenable 探测）。"""
    if not is_object(value):
        return False
    if inspect.isawaitable(value):
        return True
    await_method = getattr(type(value), "__await__", None)
    return callable(await_method)


class ProtoDict(dict[Any, Any]):
    """带原型链接的字典（模拟 ``Object.create(parent)``）：读沿链回退，写只落本层。"""

    def __init__(
        self,
        mapping: dict[Any, Any] | None = None,
        proto: ProtoDict | None = None,
    ) -> None:
        if isinstance(mapping, ProtoDict) and proto is None:
            proto = mapping
            mapping = None
        super().__init__(mapping or {})
        self.proto = proto

    def get(self, key: Any, default: Any = None) -> Any:
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        if self.proto is not None:
            return self.proto.get(key, default)
        return default

    def __contains__(self, key: object) -> bool:
        if dict.__contains__(self, key):
            return True
        return self.proto is not None and key in self.proto

    def __getitem__(self, key: Any) -> Any:
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        if self.proto is not None:
            return self.proto[key]
        raise KeyError(key)

    def has_own(self, key: Any) -> bool:
        return dict.__contains__(self, key)

    def own_keys(self) -> list[Any]:
        return list(dict.keys(self))

    def own_items(self) -> list[tuple[Any, Any]]:
        return list(dict.items(self))

    def chain(self) -> Iterator[ProtoDict]:
        current: ProtoDict | None = self
        while current is not None:
            yield current
            current = current.proto

    def to_dict(self) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        for layer in reversed(list(self.chain())):
            result.update(dict.items(layer))
        return result

    def __repr__(self) -> str:
        return f"ProtoDict({dict(self)!r}, proto={self.proto!r})"


def create_proto_dict(mapping: dict[Any, Any] | None = None) -> ProtoDict:
    return ProtoDict(mapping=mapping)


def get_property_descriptor(target: Any, prop: str) -> Any:
    """模拟 ``Reflect.getOwnPropertyDescriptor(...).value``（沿实例字典 / 类 MRO / 原型链）。

    ``property`` 返回其 getter 函数，``staticmethod`` / ``classmethod`` 返回原函数。
    """
    if isinstance(target, dict):
        return target.get(prop)
    state = getattr(target, "__dict__", None)
    if state is not None and prop in state:
        return state[prop]
    for cls in type(target).__mro__:
        descriptor = vars(cls).get(prop)
        if descriptor is not None:
            return _descriptor_value(descriptor)
    proto = get_proto(target)
    if proto is not None:
        return get_property_descriptor(proto, prop)
    try:
        return getattr(target, prop)
    except Exception:  # noqa: BLE001
        return None


def _descriptor_value(descriptor: Any) -> Any:
    if isinstance(descriptor, property):
        return descriptor.fget
    if isinstance(descriptor, (staticmethod, classmethod)):
        return descriptor.__func__
    return descriptor


def join_prototype(proto1: Any, proto2: Any) -> Any:
    """Port of ``joinPrototype``：让 ``proto1`` 的成员优先、其余继承自 ``proto2``。"""
    if proto1 is None or proto1 is object:
        return proto2
    if not inspect.isclass(proto1) or not inspect.isclass(proto2):
        return proto2
    if proto1 is proto2 or issubclass(proto1, proto2):
        return proto1
    try:
        return type("JoinedPrototype", (proto1, proto2), {"__module__": __name__})
    except TypeError:
        return proto1


# ---------------------------------------------------------------------------
# traceable —— 追踪代理
# ---------------------------------------------------------------------------


def _lookup_descriptor(target: Any, name: str) -> tuple[bool, Any]:
    """按「实例字典 → 类 MRO」查找属性或描述符（不触发 ``__getattr__`` / ``property``）。"""
    state = getattr(target, "__dict__", None)
    if isinstance(state, dict) and name in state:
        return True, state[name]
    for cls in type(target).__mro__:
        descriptor = vars(cls).get(name, _MISSING)
        if descriptor is not _MISSING:
            return True, descriptor
    return False, None


def _raw_property_value(target: Any, name: str) -> Any:
    """对应 ``Reflect.getOwnPropertyDescriptor(target, name)?.value``。"""
    found, value = _lookup_descriptor(target, name)
    if not found:
        return _MISSING
    if isinstance(value, property):
        return _MISSING
    if isinstance(value, (staticmethod, classmethod)):
        return value.__func__
    return value


def get_use_site(ctx: Any) -> Any:
    """Port of ``getUseSite``：shadow 上下文的使用点即其原型。"""
    if isinstance(ctx, _TraceableProxy):
        ctx = object.__getattribute__(ctx, "_trace_ctx")
    if ctx is None:
        return ctx
    shadow = get_symbol(ctx, symbols.shadow, None)
    if shadow is not None:
        proto = get_proto(ctx)
        return proto if proto is not None else ctx
    return ctx


class _TraceableProxy:
    """Port of the ``Proxy`` returned by ``createTraceable``。

    约定（便于在 Python 中表达符号视图）：

    * ``proxy.original`` / ``get_symbol(proxy, symbols.original)`` → 被代理的原始对象；
    * ``proxy.caller`` / ``symbols.caller`` → 定义点上下文（def site）；
    * ``proxy.receiver`` → 代理自身；
    * ``proxy.<tracker.property>``（通常是 ``ctx``）→ 使用点上下文（use site）。
    """

    def __init__(self, ctx: Any, value: Any, tracker: Tracker) -> None:
        object.__setattr__(self, "_trace_value", value)
        object.__setattr__(self, "_trace_tracker", tracker)
        object.__setattr__(self, "_trace_ctx", ctx)

    def __getattribute__(self, name: str) -> Any:
        if name in ("__class__", "__dict__"):
            try:
                target = object.__getattribute__(self, "_trace_value")
            except AttributeError:
                return object.__getattribute__(self, name)
            if name == "__class__":
                target_class = getattr(target, "__class__", None)
                return target_class if isinstance(target_class, type) else type(target)
            state = getattr(target, "__dict__", None)
            return state if isinstance(state, dict) else {}
        return object.__getattribute__(self, name)

    @property
    def _def_site(self) -> Any:
        ctx = object.__getattribute__(self, "_trace_ctx")
        if ctx is None:
            return None
        shadow = get_symbol(ctx, symbols.shadow, None)
        return shadow if shadow is not None else ctx

    @property
    def _use_site(self) -> Any:
        return get_use_site(object.__getattribute__(self, "_trace_ctx"))

    def _shadow_for(self, target: Any) -> Any:
        tracker = object.__getattribute__(self, "_trace_tracker")
        prop = tracker.property
        if not prop:
            return self
        value = _raw_property_value(target, prop)
        if value is _MISSING:
            return self
        shadow = get_symbol(value, symbols.shadow, None)
        def_site = value if shadow is None else shadow
        use_site = self._use_site
        shadow_ctx = use_site.extend({symbols.shadow: def_site})
        return with_prop(self, prop, shadow_ctx)

    def _bound_method(self, func: Any, receiver: Any, ctx: Any) -> Callable[..., Any]:
        def method(*args: Any, **kwargs: Any) -> Any:
            result = func(receiver, *args, **kwargs)
            return get_traceable(ctx, result)

        return method

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_trace_"):
            raise AttributeError(name)
        tracker = object.__getattribute__(self, "_trace_tracker")
        target = object.__getattribute__(self, "_trace_value")
        if name == "original":
            return target
        if name == "caller":
            return self._def_site
        if name == "receiver":
            return self
        if tracker.property is not None and name == tracker.property:
            return self._use_site

        use_site = self._use_site
        associate = tracker.associate
        if associate:
            services = get_symbol(use_site, symbols.services, None)
            props = getattr(services, "props", None) or {}
            dotted = f"{associate}:{name}"
            if dotted in props:
                ctx = object.__getattribute__(self, "_trace_ctx")
                return ctx._get_prop(dotted, self)

        found, descriptor = _lookup_descriptor(target, name)
        if found:
            if isinstance(descriptor, property):
                shadow = self._shadow_for(target)
                inner_value = descriptor.__get__(shadow, type(target))
                return self._trace_member(use_site, inner_value)
            if isinstance(descriptor, staticmethod):
                return descriptor.__func__
            if isinstance(descriptor, classmethod):
                return descriptor.__get__(None, type(target))
            if inspect.isfunction(descriptor):
                if tracker.no_shadow:
                    return self._bound_method(descriptor, self, use_site)
                shadow = self._shadow_for(target)
                return self._bound_method(descriptor, shadow, use_site)
            inner_value = descriptor
        else:
            try:
                inner_value = getattr(target, name)
            except AttributeError:
                raise AttributeError(name) from None

        inner_tracker = (
            get_symbol(inner_value, symbols.tracker, None)
            if inner_value is not None
            else None
        )
        if inner_tracker is not None:
            return create_traceable(use_site, inner_value, inner_tracker)
        if callable(inner_value) and not found:
            # 实例上挂的可调用对象：不注入 self，仅追踪返回值
            return self._bound_method(lambda _self, *a, **k: inner_value(*a, **k), None, use_site)
        return inner_value

    @staticmethod
    def _trace_member(use_site: Any, inner_value: Any) -> Any:
        inner_tracker = (
            get_symbol(inner_value, symbols.tracker, None)
            if inner_value is not None
            else None
        )
        if inner_tracker is not None:
            return create_traceable(use_site, inner_value, inner_tracker)
        return inner_value

    def __get_symbol__(self, symbol: _Symbol, default: Any = None) -> Any:
        target = object.__getattribute__(self, "_trace_value")
        if symbol is symbols.original:
            return target
        if symbol is symbols.caller:
            return self._def_site
        if symbol is symbols.receiver:
            return self
        if symbol == symbols.tracker:
            return object.__getattribute__(self, "_trace_tracker")
        protocol = protocol_attr(symbol)
        if protocol is not None:
            func = getattr(type(target), protocol, None)
            if callable(func):
                return lambda *args, **kwargs: func(self, *args, **kwargs)
        return get_symbol(target, symbol, default)

    def __set_symbol__(self, symbol: _Symbol, data: Any) -> None:
        if symbol in (symbols.original, symbols.caller, symbols.receiver):
            return
        set_symbol(object.__getattribute__(self, "_trace_value"), symbol, data)

    def __has_symbol__(self, symbol: _Symbol) -> bool:
        if symbol in (symbols.original, symbols.caller, symbols.receiver, symbols.tracker):
            return True
        return has_symbol(object.__getattribute__(self, "_trace_value"), symbol)

    def __getitem__(self, name: Any) -> Any:
        if isinstance(name, _Symbol):
            return self.__get_symbol__(name)
        return getattr(self, name)

    def __setitem__(self, name: Any, value: Any) -> None:
        if isinstance(name, _Symbol):
            self.__set_symbol__(name, value)
        else:
            setattr(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_trace_"):
            object.__setattr__(self, name, value)
            return
        tracker = object.__getattribute__(self, "_trace_tracker")
        target = object.__getattribute__(self, "_trace_value")
        if name in ("original", "caller") or (tracker.property is not None and name == tracker.property):
            raise AttributeError(f'cannot set property "{name}"')
        use_site = self._use_site
        associate = tracker.associate
        if associate:
            services = get_symbol(use_site, symbols.services, None)
            props = getattr(services, "props", None) or {}
            dotted = f"{associate}:{name}"
            if dotted in props:
                ctx = object.__getattribute__(self, "_trace_ctx")
                ctx._set_prop(dotted, value, self)
                return
        found, descriptor = _lookup_descriptor(target, name)
        if found and isinstance(descriptor, property):
            shadow = self._shadow_for(target)
            descriptor.__set__(shadow, value)
            return
        setattr(target, name, value)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        target = object.__getattribute__(self, "_trace_value")
        tracker = object.__getattribute__(self, "_trace_tracker")
        receiver = self if tracker.no_shadow else self._shadow_for(target)
        return apply_traceable(receiver, target, self, args, kwargs)

    def __repr__(self) -> str:
        return repr(object.__getattribute__(self, "_trace_value"))

    def __eq__(self, other: object) -> bool:
        if self is other:
            return True
        return object.__getattribute__(self, "_trace_value") is other

    def __hash__(self) -> int:
        return id(object.__getattribute__(self, "_trace_value"))


def create_shadow_method(
    ctx: Any,
    value: Any,
    outer: Any = None,
    shadow: Any = None,
    receiver: Any = _MISSING,
) -> Callable[..., Any]:
    """Port of ``createShadowMethod``：绑定 receiver 调用函数并追踪结果。"""
    bound = shadow if receiver is _MISSING else receiver

    def shadow_method(*args: Any, **kwargs: Any) -> Any:
        if bound is None or bound is _MISSING:
            result = value(*args, **kwargs)
        else:
            result = value(bound, *args, **kwargs)
        return get_traceable(ctx, result)

    return shadow_method


def get_traceable[ValueT](ctx: Any, value: ValueT) -> ValueT:
    """按需把值包装成追踪代理；标量与无 tracker 的值原样返回（对应 ``getTraceable``）。"""
    if not is_object(value):
        return value
    if isinstance(value, _TraceableProxy):
        return cast(ValueT, value)
    if _has_own_symbol(value, symbols.shadow):
        prototype = get_proto(value)
        return cast(ValueT, prototype if prototype is not None else value)
    tracker = get_symbol(value, symbols.tracker, None)
    if tracker is None:
        return value
    return create_traceable(ctx, value, tracker)


def create_traceable[ValueT](ctx: Any, value: ValueT, tracker: Tracker) -> ValueT:
    """创建追踪代理（对应 ``createTraceable``）。"""
    return cast(ValueT, _TraceableProxy(ctx, value, tracker))


class _PropsProxy:
    """Port of the ``withProps`` Proxy：对 ``props`` 中的键读写落在 ``props`` 上。

    ``props`` 可以是字典（临时覆盖层），也可以是服务对象（对应官方
    ``withProps(receiver, service)``：服务实例上的成员优先于 ``target``）。
    """

    def __init__(self, target: Any, props: Any) -> None:
        object.__setattr__(self, "_props_target", target)
        object.__setattr__(self, "_props_map", props)

    def __getattribute__(self, name: str) -> Any:
        if name in ("__class__", "__dict__"):
            try:
                target = object.__getattribute__(self, "_props_target")
            except AttributeError:
                return object.__getattribute__(self, name)
            if name == "__class__":
                target_class = getattr(target, "__class__", None)
                return target_class if isinstance(target_class, type) else type(target)
            state = getattr(target, "__dict__", None)
            return state if isinstance(state, dict) else {}
        return object.__getattribute__(self, name)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_props_"):
            raise AttributeError(name)
        props = object.__getattribute__(self, "_props_map")
        if name != "constructor" and _props_contains(props, name):
            return _props_get(props, name)
        return getattr(object.__getattribute__(self, "_props_target"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_props_"):
            object.__setattr__(self, name, value)
            return
        props = object.__getattribute__(self, "_props_map")
        if name != "constructor" and _props_contains(props, name):
            _props_set(props, name, value)
            return
        setattr(object.__getattribute__(self, "_props_target"), name, value)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        target = object.__getattribute__(self, "_props_target")
        return target(*args, **kwargs)

    def __getitem__(self, name: Any) -> Any:
        if isinstance(name, _Symbol):
            return self.__get_symbol__(name)
        props = object.__getattribute__(self, "_props_map")
        if _props_contains(props, name):
            return _props_get(props, name)
        return object.__getattribute__(self, "_props_target")[name]

    def __setitem__(self, name: Any, value: Any) -> None:
        if isinstance(name, _Symbol):
            self.__set_symbol__(name, value)
            return
        props = object.__getattribute__(self, "_props_map")
        if _props_contains(props, name):
            _props_set(props, name, value)
            return
        object.__getattribute__(self, "_props_target")[name] = value

    def __get_symbol__(self, symbol: _Symbol, default: Any = None) -> Any:
        props = object.__getattribute__(self, "_props_map")
        if _props_contains(props, symbol):
            return _props_get(props, symbol)
        target = object.__getattribute__(self, "_props_target")
        protocol = protocol_attr(symbol)
        if protocol is not None:
            raw = _unwrap_target(target)
            func = getattr(type(raw), protocol, None)
            if callable(func):
                return lambda *args, **kwargs: func(self, *args, **kwargs)
        return get_symbol(target, symbol, default)

    def __set_symbol__(self, symbol: _Symbol, data: Any) -> None:
        props = object.__getattribute__(self, "_props_map")
        if _props_contains(props, symbol):
            _props_set(props, symbol, data)
            return
        set_symbol(object.__getattribute__(self, "_props_target"), symbol, data)

    def __has_symbol__(self, symbol: _Symbol) -> bool:
        props = object.__getattribute__(self, "_props_map")
        if _props_contains(props, symbol):
            return True
        return has_symbol(object.__getattribute__(self, "_props_target"), symbol)

    def __repr__(self) -> str:
        return repr(object.__getattribute__(self, "_props_target"))


def _props_contains(props: Any, key: Any) -> bool:
    if isinstance(props, dict):
        return key in props
    if isinstance(key, _Symbol):
        return has_symbol(props, key)
    try:
        return hasattr(props, key)
    except Exception:  # noqa: BLE001
        return False


def _props_get(props: Any, key: Any) -> Any:
    if isinstance(props, dict):
        return props[key]
    if isinstance(key, _Symbol):
        return get_symbol(props, key)
    return getattr(props, key)


def _props_set(props: Any, key: Any, value: Any) -> None:
    if isinstance(props, dict):
        props[key] = value
    elif isinstance(key, _Symbol):
        set_symbol(props, key, value)
    else:
        setattr(props, key, value)


def _unwrap_target(value: Any) -> Any:
    while isinstance(value, (_TraceableProxy, _PropsProxy)):
        if isinstance(value, _TraceableProxy):
            value = object.__getattribute__(value, "_trace_value")
        else:
            value = object.__getattribute__(value, "_props_target")
    return value


def with_props(target: Any, props: dict[Any, Any] | None = None) -> Any:
    """``withProps``：附加临时属性；``props`` 为空时直接返回原对象。"""
    if not props:
        return target
    return _PropsProxy(target, props)


def with_prop(target: Any, prop: Any, value: Any) -> Any:
    """``withProps`` 的单属性简写。"""
    return with_props(target, {prop: value})


def create_callable(name: str, proto: Any, tracker: Tracker) -> Any:
    """Port of ``createCallable``：构造带有 tracker 的可调用对象。

    ``proto`` 相当于 ``Object.setPrototypeOf``：若为类则作为动态类的基类，
    保留 ``isinstance`` 语义；若为实例则复制其字典。
    """

    bases: tuple[type, ...] = ()
    if inspect.isclass(proto) and proto is not object:
        bases = (proto,)

    namespace: dict[str, Any] = {"__module__": __name__}

    def __call__(self: Any, *args: Any, **kwargs: Any) -> Any:
        ctx = getattr(self, "ctx", None)
        proxy = create_traceable(ctx, self, tracker)
        return apply_traceable(proxy, self, None, args, kwargs)

    namespace["__call__"] = __call__
    namespace["__name__"] = name
    if isinstance(proto, dict):
        namespace.update(proto)

    safe_name = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name) or "Callable"
    if not bases and proto is not None and not inspect.isclass(proto):
        bases = (type(proto),)
    callable_type = type(safe_name, bases or (object,), namespace)
    instance = object.__new__(callable_type)
    if not inspect.isclass(proto) and getattr(proto, "__dict__", None):
        instance.__dict__.update(proto.__dict__)
    set_symbol(instance, symbols.tracker, tracker)
    return instance


def apply_traceable(
    proxy: Any,
    value: Any,
    this_arg: Any,
    args: tuple[Any, ...],
    kwargs: dict[str, Any] | None = None,
) -> Any:
    """Port of ``applyTraceable``：优先使用 ``symbols.invoke`` 协议。"""
    kwargs = kwargs or {}
    raw_invoke = getattr(type(value), "__invoke__", None)
    if callable(raw_invoke):
        return raw_invoke(proxy, *args, **kwargs)
    invoke = get_symbol(value, symbols.invoke, None)
    if invoke is not None and invoke is not value:
        return invoke(*args, **kwargs)
    if kwargs:
        return value(*args, **kwargs)
    return value(*args)


# ---------------------------------------------------------------------------
# errors / stacks —— 错误与长栈工具
# ---------------------------------------------------------------------------


class StackInfo:
    """Port of ``interface StackInfo``：长栈（long stack）辅助信息。"""

    __slots__ = ("error", "offset")

    def __init__(self, offset: int, error: BaseException) -> None:
        self.offset = offset
        self.error = error


def _append_outer_note(reason: BaseException, outer: list[str]) -> None:
    if not outer:
        return
    note = "Outer stack:\n" + "\n".join(line.rstrip("\n") for line in outer)
    notes = getattr(reason, "__notes__", None)
    if notes is None:
        notes = []
        try:
            reason.__notes__ = notes  # type: ignore[attr-defined]
        except (AttributeError, TypeError):
            return
    notes.append(note)


def _handle_error(
    info: StackInfo,
    reason: BaseException,
    get_stack: Callable[[], list[str]],
) -> NoReturn:
    """Port of ``handleError``：把外层栈快照作为 note 附加到异常上。"""
    _append_outer_note(reason, get_stack())
    raise reason


def compose_error[ResultT](
    callback: Callable[[StackInfo], ResultT],
    get_stack: Callable[[], list[str]] | None = None,
) -> ResultT:
    """Port of ``composeError``：同步/异步统一附加外层栈。"""
    if get_stack is None:
        get_stack = build_stack()
    info = StackInfo(1, RuntimeError())
    try:
        result = callback(info)
    except BaseException as reason:
        _handle_error(info, reason, get_stack)
        raise
    if is_thenable(result):
        async_result = cast(Awaitable[Any], result)

        async def _await() -> Any:
            try:
                return await async_result
            except BaseException as reason:
                _handle_error(info, reason, get_stack)
                raise

        return cast(ResultT, _await())
    return result


def format_error(reason: Any, get_stack: Callable[[], list[str]] | None = None) -> BaseException:
    """Port of ``formatError``：把非异常值包装成异常并附加外层栈。"""
    if isinstance(reason, BaseException):
        return reason
    if isinstance(reason, _Symbol):
        message = str(reason)
    else:
        message = str(reason)
    error = RuntimeError(message)
    if get_stack is not None:
        _append_outer_note(error, get_stack())
    return error


def build_stack(offset: int = 0) -> Callable[[], list[str]]:
    """Port of ``buildStack``：在当前调用点抓取栈快照，返回取栈闭包。"""
    stack = traceback.format_stack()

    def get_stack() -> list[str]:
        return stack[3 + offset :] if len(stack) > 3 + offset else []

    return get_stack


# ``getOuterStack`` 的更名兼容别名
build_outer_stack = build_stack


class SuppressedError(Exception):
    """Port of ``SuppressedError``：清理阶段多个错误折叠为一个。

    ``error`` 为最后捕获的错误，``suppressed`` 为此前累积的错误（可能仍是
    :class:`SuppressedError`）。
    """

    def __init__(self, error: Any, suppressed: Any, message: str = "An error was suppressed during disposal") -> None:
        super().__init__(message)
        self.error = error
        self.suppressed = suppressed


def try_awaitable(
    callback: Callable[[], Any],
    resolve: Callable[[Any], Any],
    reject: Callable[[BaseException], Any] | None = None,
) -> Any:
    """Port of ``tryAwaitable``：同步回调同步结算，可等待结果则转为协程链。

    返回 ``resolve(value)`` 的结果（同步路径），或一个可等待对象（异步路径）；
    抛出的异常交给 ``reject``（未提供 ``reject`` 时原样抛出）。
    """
    try:
        value = callback()
        if is_thenable(value):
            async def _settle() -> Any:
                try:
                    resolved = await value
                except BaseException as error:
                    if reject is None:
                        raise
                    return reject(error)
                return resolve(resolved)

            return _settle()
    except BaseException as error:
        if reject is None:
            raise
        return reject(error)
    return resolve(value)


# ---------------------------------------------------------------------------
# async helpers —— Promise 语义的 Python 模拟
# ---------------------------------------------------------------------------


class Deferred:
    """Promise-with-resolvers 等价物：可 await，也可由外部 ``resolve`` / ``reject``。"""

    __slots__ = ("_state", "_value", "_waiters")

    def __init__(self) -> None:
        self._state = 0  # 0 pending / 1 fulfilled / 2 rejected
        self._value: Any = None
        self._waiters: list[asyncio.Future[Any]] = []

    @property
    def done(self) -> bool:
        return self._state != 0

    def resolve(self, value: Any = None) -> None:
        if self._state != 0:
            return
        self._state = 1
        self._value = value
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(value)
        self._waiters.clear()

    def reject(self, error: BaseException) -> None:
        if self._state != 0:
            return
        self._state = 2
        self._value = error
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_exception(error)
        self._waiters.clear()

    async def _wait(self) -> Any:
        if self._state == 1:
            return self._value
        if self._state == 2:
            raise self._value
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters.append(future)
        try:
            return await future
        finally:
            if future in self._waiters:
                self._waiters.remove(future)

    def __await__(self) -> Any:
        return self._wait().__await__()

    def __repr__(self) -> str:
        return f"Deferred(state={self._state})"


class Completed:
    """已结算结果的伪任务（无事件循环时同步跑完的协程用它承载结果）。"""

    __slots__ = ("_error", "_value")

    def __init__(self, value: Any = None, error: BaseException | None = None) -> None:
        self._value = value
        self._error = error

    @property
    def done(self) -> bool:
        return True

    def result(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._value

    def exception(self) -> BaseException | None:
        return self._error

    def __await__(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._value
        yield  # pragma: no cover - makes this an awaitable generator

    def __repr__(self) -> str:
        return f"Completed(value={self._value!r}, error={self._error!r})"


async def _coerce(awaitable: Awaitable[Any]) -> Any:
    return await awaitable


def spawn(awaitable: Awaitable[Any]) -> asyncio.Task[Any] | Completed:
    """调度协程，模拟 JS Promise 的微任务调度。

    * 有运行中的事件循环：创建真实 Task，``await`` 它即等待完成；
    * 没有事件循环：新建临时循环把协程及其派生的所有任务跑到底，返回
      :class:`Completed`，使同步调用方也能继续。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run_and_drain(awaitable)
    return asyncio.ensure_future(awaitable)


def _run_and_drain(main: Awaitable[Any]) -> Completed:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        task = loop.create_task(_coerce(main))
        value: Any = None
        error: BaseException | None = None
        for _ in range(10000):
            pending = [item for item in asyncio.all_tasks(loop) if not item.done()]
            if not pending:
                break
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        if task.cancelled():
            error = asyncio.CancelledError()
        else:
            error = task.exception()
            if error is None:
                value = task.result()
        return Completed(value, error)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:  # noqa: BLE001, S110
            pass
        asyncio.set_event_loop(None)
        loop.close()


def consume_failure(task: asyncio.Task[Any]) -> None:
    """取走任务异常并丢弃，避免「Task exception was never retrieved」告警。"""
    if not task.cancelled():
        task.exception()


async def maybe_await(value: Any) -> Any:
    """等待可等待值直到得到普通结果。"""
    while is_thenable(value):
        value = await value
    return value


# camelCase aliases
isConstructor = is_constructor
joinPrototype = join_prototype
isObject = is_object
isNullable = is_nullable
isThenable = is_thenable
getPropertyDescriptor = get_property_descriptor
getTraceable = get_traceable
createTraceable = create_traceable
withProps = with_props
withProp = with_prop
createShadowMethod = create_shadow_method
createCallable = create_callable
applyTraceable = apply_traceable
composeError = compose_error
formatError = format_error
tryAwaitable = try_awaitable
buildStack = build_stack
buildOuterStack = build_stack
getUseSite = get_use_site
hasSymbol = has_symbol
setSymbol = set_symbol
getSymbol = get_symbol
setProto = set_proto
getProto = get_proto
createProtoDict = create_proto_dict
