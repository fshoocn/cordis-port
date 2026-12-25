"""Context：cordis 的中央门面（port of ``packages/core/src/context.ts``）。

官方 ``Context`` 构造时返回 ``Proxy``，所有属性读写都经过
``ServiceRegistry._handler``；Python 没有该钩子，因此本移植在
``__getattr__`` / ``__setattr__`` / ``__contains__`` / ``__getitem__`` 中实现
同样的分派逻辑。

上下文提供：

* 符号槽位：``ctx[Context.root]``、``ctx[Context.isolate]``、``ctx[Context.intercept]``、
  ``ctx[Context.events]``、``ctx[Context.services]``、``ctx[Context.components]``；
* ``extend`` / ``isolate`` / ``intercept``：派生上下文（原型链语义）；
* ``std`` 命名空间：``ctx.std.logger`` 即 ``ctx['std:logger']``；
* 混合方法：``get`` / ``set`` / ``provide``、``use`` / ``plugin`` / ``inject``、
  ``effect``，以及已弃用的全局事件方法 ``on`` / ``once`` / ``emit`` / ``parallel`` /
  ``bail`` / ``serial`` / ``waterfall``。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, TypeGuard

from .utils import (
    _MISSING,
    ProtoDict,
    _new_symbol,
    _Symbol,
    symbols,
)

if TYPE_CHECKING:
    from .component import InjectSpec
    from .events import EventName, EventOptionsInput
    from .fiber import Fiber
    from .reflect import Namespace


class _SymbolKey:
    """类访问返回符号、实例访问抛 ``AttributeError``（让服务解析接管）。

    这样 ``Context.events`` 是符号，而 ``ctx.events`` 仍可解析名为 ``events`` 的服务。
    """

    #: 供 ``reflect.ctx_has_attr`` / ``ctx_own_get`` 跳过：它不是实例属性
    _cordis_symbol_key = True

    def __init__(self, symbol: _Symbol) -> None:
        self.symbol = symbol

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        if instance is None:
            return self.symbol
        raise AttributeError(self.symbol.name)


class _SymbolMethod:
    """类访问返回符号、实例访问返回绑定方法（如 ``Context.isolate`` 与 ``ctx.isolate()``）。"""

    _cordis_symbol_key = True

    def __init__(self, symbol: _Symbol, method_name: str) -> None:
        self.symbol = symbol
        self.method_name = method_name

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        if instance is None:
            return self.symbol
        return getattr(instance, self.method_name)


class Context:
    """Port of the official ``Context`` class."""

    # 官方静态符号（类上访问得符号）
    root = _SymbolKey(symbols.root)
    filter = _SymbolKey(symbols.filter)
    isolate = _SymbolMethod(symbols.isolate, "_isolate")
    intercept = _SymbolMethod(symbols.intercept, "_intercept")
    events = _SymbolKey(symbols.events)
    services = _SymbolKey(symbols.services)
    components = _SymbolKey(symbols.components)

    # Python 风格别名
    root_key = symbols.root
    filter_key = symbols.filter
    isolate_key = symbols.isolate
    intercept_key = symbols.intercept
    events_key = symbols.events
    services_key = symbols.services
    components_key = symbols.components

    #: 类型协议标记（``Context.is``）
    is_context = True

    fiber: Fiber
    std: Namespace

    def __init__(self) -> None:
        from .component import ComponentRegistry
        from .events import EventEmitter, EventEmitterOptions, forward_internal
        from .fiber import Fiber
        from .reflect import ServiceRegistry

        self.__dict__["_symbols"] = {
            symbols.isolate: ProtoDict(),
            symbols.intercept: ProtoDict(),
            symbols.root: self,
        }
        self.__dict__["_parent"] = None
        self.__dict__["__proto__"] = None

        # 根 fiber：无 runtime，状态恒为 ACTIVE，承载全局 effect
        self.__dict__["fiber"] = Fiber(self, {}, {}, None)
        self.__dict__["_services"] = ServiceRegistry(self)
        self.__dict__["_components"] = ComponentRegistry(self)
        self.__dict__["_events_view"] = EventEmitter(
            self, EventEmitterOptions(label="ctx", register=forward_internal)
        )
        # ``ctx.std`` 命名空间（accessor 注册在共享 props 中）
        self.__dict__["_services"].namespace("std")
        # 构造期注册的 effect 不需要随根 fiber 卸载
        self.fiber._disposables.clear()
        self.fiber._effects.clear()

    # -- symbol table -------------------------------------------------------
    def __get_symbol__(self, symbol: _Symbol, default: Any = None) -> Any:
        state = self.__dict__
        if symbol is symbols.events:
            view = state.get("_events_view")
            if view is not None:
                return view
        elif symbol is symbols.services:
            view = state.get("_services")
            if view is not None:
                return view
        elif symbol is symbols.components:
            view = state.get("_components")
            if view is not None:
                return view
        local = state.get("_symbols")
        if isinstance(local, dict) and symbol in local:
            return local[symbol]
        parent = state.get("_parent")
        if parent is not None:
            return parent.__get_symbol__(symbol, default)
        return default

    def __set_symbol__(self, symbol: _Symbol, data: Any) -> None:
        self.__dict__["_symbols"][symbol] = data

    def __has_symbol__(self, symbol: _Symbol) -> bool:
        if symbol in (symbols.events, symbols.services, symbols.components):
            return True
        if symbol in self.__dict__["_symbols"]:
            return True
        parent = self.__dict__.get("_parent")
        return parent.__has_symbol__(symbol) if parent is not None else False

    def _own_symbol(self, symbol: _Symbol, default: Any = None) -> Any:
        return self.__dict__["_symbols"].get(symbol, default)

    # -- protocol -----------------------------------------------------------
    @staticmethod
    def is_(value: Any) -> TypeGuard[Context]:
        """Port of ``Context.is``：对象自报 ``is_context`` 即为上下文。"""
        return bool(getattr(value, "is_context", False))

    @staticmethod
    def is_instance(value: Any) -> bool:
        return isinstance(value, Context) or bool(getattr(value, "is_context", False))

    # -- derivation ---------------------------------------------------------
    @staticmethod
    def _new_context(parent: Context, meta: Mapping[Any, Any] | None = None) -> Context:
        child = object.__new__(type(parent))
        state = child.__dict__
        state["_symbols"] = {}
        state["_parent"] = parent
        state["__proto__"] = parent
        fiber = parent.__dict__.get("fiber")
        if fiber is not None:
            state["fiber"] = fiber
        for key, value in (meta or {}).items():
            if isinstance(key, _Symbol):
                state["_symbols"][key] = value
            else:
                state[key] = value
        state["_services"] = parent.__dict__["_services"].for_context(child)
        state["_components"] = parent.__dict__["_components"].for_context(child)
        state["_events_view"] = parent.__dict__["_events_view"].for_context(child)
        return child

    def extend(self, meta: Mapping[Any, Any] | None = None) -> Context:
        """创建子上下文：``meta`` 中的自有属性遮蔽父级，不修改父上下文。"""
        shadow = self._own_symbol(symbols.shadow, _MISSING)
        child = self._new_context(self, meta)
        if shadow is _MISSING:
            return child
        # 父上下文本身是 shadow：派生上下文保留同一 shadow（不增加嵌套深度）
        wrapper = self._new_context(child, {symbols.shadow: shadow})
        return wrapper

    def _isolate(self, name: str, label: _Symbol | None = None) -> Context:
        """Port of ``isolate``：为 ``name`` 在当前分支创建独立隔离域。"""
        current = self.__get_symbol__(symbols.isolate, None)
        if not isinstance(current, ProtoDict):
            current = ProtoDict(mapping=current if isinstance(current, dict) else None)
        shadow = ProtoDict(proto=current)
        shadow[name] = label if label is not None else _new_symbol(f"cordis.isolate.{name}")
        return self.extend({symbols.isolate: shadow})

    def _intercept(self, name: str, config: Any) -> Context:
        """Port of ``intercept``：为 ``name`` 叠加一层拦截配置。"""
        current = self.__get_symbol__(symbols.intercept, None)
        if not isinstance(current, ProtoDict):
            current = ProtoDict(mapping=current if isinstance(current, dict) else None)
        intercept = ProtoDict(proto=current)
        intercept[name] = config
        return self.extend({symbols.intercept: intercept})

    # -- attribute helpers (called by ServiceRegistry handler) --------------
    def _has_ctx_attr(self, prop: str) -> bool:
        from .reflect import ctx_has_attr

        return ctx_has_attr(self, prop)

    def _own_get(self, prop: str) -> Any:
        from .reflect import ctx_own_get

        return ctx_own_get(self, prop)

    def _own_set(self, prop: str, value: Any) -> None:
        object.__setattr__(self, prop, value)

    def _get_prop(self, name: Any, receiver: Any = None) -> Any:
        if isinstance(name, _Symbol):
            return self.__get_symbol__(name)
        services = self.__dict__.get("_services")
        if services is None:
            raise AttributeError(name)
        return services.handler_get(self, name, receiver)

    def _set_prop(self, name: Any, value: Any, receiver: Any = None) -> None:
        if isinstance(name, _Symbol):
            self.__set_symbol__(name, value)
            return
        services = self.__dict__.get("_services")
        if services is None:
            object.__setattr__(self, name, value)
            return
        if not services.handler_set(self, name, value, receiver):
            raise TypeError(f'cannot set property "{name}"')

    def _has_prop(self, name: Any) -> bool:
        if isinstance(name, _Symbol):
            return self.__has_symbol__(name)
        services = self.__dict__.get("_services")
        if services is None:
            return name in self.__dict__
        return services.handler_has(self, name)

    # -- mixed service methods ---------------------------------------------
    def get(self, name: str) -> Any:
        """读取服务值而不要求 ``inject``（``ctx[Context.services].get``）。"""
        return self.__get_symbol__(symbols.services).get(name)

    def set(self, name: str, value: Any) -> bool:
        """修改当前 fiber 提供的服务值。"""
        return self.__get_symbol__(symbols.services).set(name, value)

    def provide(
        self,
        name: str,
        value: Any = None,
        check: Callable[..., Any] | None = None,
    ) -> Any:
        """注册服务（随当前 fiber 卸载自动注销）。"""
        return self.__get_symbol__(symbols.services).provide(name, value, check)

    def use(
        self,
        component: Any,
        config: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> Fiber:
        """实例化组件并返回其 fiber（可 ``await``）。"""
        return self.__get_symbol__(symbols.components).use(component, config, options)

    def plugin(
        self,
        component: Any,
        config: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> Fiber:
        """已弃用：改用 :meth:`use`。"""
        return self.__get_symbol__(symbols.components).plugin(component, config, options)

    def inject(self, deps: InjectSpec, callback: Callable[..., Any]) -> Fiber:
        """依赖就绪时运行 ``callback`` 的简写。"""
        return self.__get_symbol__(symbols.components).inject(deps, callback)

    def effect(
        self,
        setup: Callable[[], Any],
        label: str | None = None,
    ) -> Any:
        """在当前 fiber 上创建副作用（fiber 卸载时自动清理）。"""
        return self.fiber.effect(setup, label)

    # -- deprecated global event methods -----------------------------------
    def on(
        self,
        name: EventName,
        listener: Callable[..., Any],
        options: EventOptionsInput = None,
    ) -> Any:
        return self.__get_symbol__(symbols.events).on(name, listener, options)

    def once(
        self,
        name: EventName,
        listener: Callable[..., Any],
        options: EventOptionsInput = None,
    ) -> Any:
        return self.__get_symbol__(symbols.events).once(name, listener, options)

    def emit(self, *args: Any) -> None:
        return self.__get_symbol__(symbols.events).emit(*args)

    async def parallel(self, *args: Any) -> None:
        return await self.__get_symbol__(symbols.events).parallel(*args)

    async def serial(self, *args: Any) -> Any:
        return await self.__get_symbol__(symbols.events).serial(*args)

    def bail(self, *args: Any) -> Any:
        return self.__get_symbol__(symbols.events).bail(*args)

    def waterfall(self, *args: Any) -> Any:
        return self.__get_symbol__(symbols.events).waterfall(*args)

    # -- dict-like access ---------------------------------------------------
    def __contains__(self, name: object) -> bool:
        if isinstance(name, _Symbol):
            return self.__has_symbol__(name)
        if not isinstance(name, str):
            return False
        return self._has_prop(name)

    def __getitem__(self, name: Any) -> Any:
        if isinstance(name, _Symbol):
            return self.__get_symbol__(name)
        return self._get_prop(name)

    def __setitem__(self, name: Any, value: Any) -> None:
        if isinstance(name, _Symbol):
            self.__set_symbol__(name, value)
        else:
            self._set_prop(name, value)

    # -- attribute dispatch (the Proxy handler) -----------------------------
    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        services = self.__dict__.get("_services")
        if services is None:
            raise AttributeError(name)
        return services.handler_get(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        services = self.__dict__.get("_services")
        if services is None:
            object.__setattr__(self, name, value)
            return
        if not services.handler_set(self, name, value):
            raise TypeError(f'cannot set property "{name}"')

    # -- niceties -----------------------------------------------------------
    @property
    def parent(self) -> Context | None:
        """父上下文（根上下文为 ``None``）。"""
        return self.__dict__.get("_parent")

    @property
    def runtime(self) -> Any:
        """当前 fiber 的组件运行时（对应官方 ``ctx.runtime`` 混合访问器）。"""
        return self.fiber.runtime

    def __repr__(self) -> str:
        fiber = self.__dict__.get("fiber")
        name = getattr(fiber, "name", "root")
        return f"Context <{name}>"


setattr(Context, "is", Context.is_)


def is_context(value: Any) -> bool:
    """模块级类型判定（等价于 ``Context.is``）。"""
    return Context.is_(value)
