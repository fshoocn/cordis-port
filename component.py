"""组件定义与注册表（port of ``packages/core/src/component.ts``）。

包含：

* :func:`Inject` 装饰器与 :func:`resolve_inject`（依赖声明归一化）；
* :class:`Component`（组件定义辅助，``Component.define(component)``）；
* :class:`ComponentRegistry`（安装为 ``ctx[Context.components]``）：解析组件、
  创建 fiber、以 ``replace()`` 原位替换组件，并派发 ``fiber`` / ``replace`` /
  ``status`` / ``error`` 事件。

组件可以是函数、类，或带 ``apply`` 方法的对象；三类形状都接受 ``name``、
``Config``、``inject`` 元数据。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .events import EventEmitter, EventEmitterOptions
from .utils import (
    OrderedSet,
    ProtoDict,
    Tracker,
    build_stack,
    consume_failure,
    get_proto,
    get_symbol,
    is_object,
    set_symbol,
    spawn,
    symbols,
    with_props,
)

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Fiber

#: 依赖声明：服务名列表，或「服务名 -> 拦截元数据」映射
type InjectSpec = list[str] | tuple[str, ...] | Mapping[str, Any] | None
type PluginConfig = Any
type PluginCallback = Callable[..., Any]
type PluginLike = Any


def is_applicable(component: Any) -> bool:
    """组件是否为「带可调用 ``apply`` 的对象/映射」。"""
    if component is None:
        return False
    if isinstance(component, Mapping):
        return callable(component.get("apply"))
    try:
        return callable(getattr(component, "apply", None))
    except Exception:  # noqa: BLE001
        return False


def resolve_inject(
    inject: InjectSpec,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Port of ``Inject.resolve``：把依赖声明归一化为「服务名 -> 元数据」映射。

    * 列表/元组：全部为必需依赖，元数据为 ``None``；
    * 映射：键为服务名，值为拦截元数据（``None`` 视为无元数据）；
    * 带 ``symbols.checkProto`` 标记的映射会先沿原型（父类/父映射）合并。

    Koishi 形态的可选依赖 ``{"required": [...], "optional": [...]}`` 也会被识别：
    ``optional`` 中的名字不进入必需依赖映射，而是记录在返回映射的
    ``optional`` 属性上（见 :class:`InjectMap`）。
    """
    optional: set[str] = set()
    if isinstance(result, InjectMap):
        optional = result.optional
    else:
        result = InjectMap(result or {})
        result.optional = optional

    def merge(source: Any) -> None:
        if not source:
            return
        source_optional = getattr(source, "optional", None)
        if source_optional:
            optional.update(source_optional)
        if isinstance(source, (list, tuple)):
            for name in source:
                if isinstance(name, str):
                    result[name] = None
            return
        if isinstance(source, Mapping):
            parent = None
            if isinstance(source, ProtoDict):
                parent = source.proto
            elif get_symbol(source, symbols.checkProto, None):
                parent = get_proto(source)
            if parent is not None:
                merge(parent)
            items = poll_source(source)
        else:
            items = poll_source(source)
        for key, value in items:
            if not isinstance(key, str):
                continue
            if key == "optional" and isinstance(value, (list, tuple)):
                for name in value:
                    if isinstance(name, str):
                        optional.add(name)
                        result.pop(name, None)
                continue
            if key == "required" and isinstance(value, (list, tuple)):
                for name in value:
                    if isinstance(name, str):
                        result[name] = None
                continue
            if key in optional:
                continue
            result[key] = value

    def poll_source(source: Any):
        if isinstance(source, Mapping):
            return list(source.items())
        try:
            return list(vars(source).items())
        except TypeError:
            return []

    merge(inject)
    return result


class InjectMap(dict[str, Any]):
    """归一化后的依赖映射；``optional`` 属性记录可选依赖名。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.optional: set[str] = set()


def Inject(name: str, config: Any = None) -> Callable[..., Any]:
    """Port of the ``@Inject()`` 装饰器（类或类方法）。

    * 类上：把 ``name -> config`` 合并进静态 ``inject`` 映射（保留继承）；
    * 方法上：记录注入声明，并在组件实例化后通过 ``ctx.inject`` 在依赖就绪时调用。
    """

    def decorator(value: Any, kind: str | None = None) -> Any:
        resolved_kind = kind or ("class" if isinstance(value, type) else "method")

        if resolved_kind == "class":
            merged = InjectMap()
            for klass in reversed(value.__mro__[1:]):
                if "inject" in klass.__dict__:
                    resolved = resolve_inject(klass.__dict__["inject"])
                    merged.update(resolved)
                    merged.optional.update(getattr(resolved, "optional", ()))
            own = value.__dict__.get("inject")
            if own is not None:
                resolved = resolve_inject(own)
                merged.update(resolved)
                merged.optional.update(getattr(resolved, "optional", ()))
            set_symbol(merged, symbols.checkProto, True)
            value.inject = merged
            merged[name] = config
            return value

        if resolved_kind == "method":
            descriptor_kind: str | None = None
            method: Callable[..., Any] = value
            if isinstance(value, staticmethod):
                descriptor_kind = "static"
                method = value.__func__
            elif isinstance(value, classmethod):
                descriptor_kind = "class"
                method = value.__func__

            metadata = get_symbol(method, symbols.decorator, None)
            if metadata is None:
                metadata = {}
                set_symbol(method, symbols.decorator, metadata)
            inject = metadata.setdefault("inject", {})
            inject[name] = config

            if metadata.get("init_hook") is not None:
                return value

            def init_hook(instance: Any) -> None:
                tracker = get_symbol(instance, symbols.tracker, None)
                property_name = getattr(tracker, "property", None) if tracker is not None else None
                hook_kind = descriptor_kind

                def callback(ctx: Context, config: Any = None) -> Any:
                    if hook_kind == "static":
                        return method()
                    if hook_kind == "class":
                        return method(type(instance))
                    if property_name:
                        receiver = with_props(instance, {property_name: ctx})
                        return method(receiver)
                    return method(instance)

                callback.__name__ = (
                    f"ctx.inject({','.join(inject)})@{instance.ctx.fiber.name}."
                    f"{getattr(method, '__name__', 'hook')}"
                )
                instance.ctx.inject(inject, callback)

            set_symbol(init_hook, symbols.decorator, {"inject_hook": True})
            metadata["init_hook"] = init_hook
            hooks = get_symbol(method, symbols.initHooks, None)
            if hooks is None:
                hooks = []
                set_symbol(method, symbols.initHooks, hooks)
            hooks.append(init_hook)
            return value

        raise TypeError("@Inject() can only be used on class or class methods")

    return decorator


Inject.resolve = resolve_inject


@dataclass
class Runtime:
    """Port of ``Component.Runtime``：一个组件的运行时记录。"""

    name: str | None
    callback: Callable[..., Any]
    fibers: OrderedSet[Fiber] = field(default_factory=OrderedSet)
    Config: Any = None

    def __repr__(self) -> str:
        return f"Runtime(name={self.name!r})"


class Component:
    """组件定义辅助命名空间（对应官方 ``namespace Component``）。"""

    @staticmethod
    def define(component: Any) -> Any:
        """原样返回一个对象组件（保留上下文类型推断）。"""
        return component


class _InlineComponent:
    """``ctx.inject(deps, callback)`` 内部使用的一次性组件。"""

    __slots__ = ("apply", "inject", "name")

    def __init__(self, inject: InjectSpec, apply: Callable[..., Any], name: str | None) -> None:
        self.inject = inject
        self.apply = apply
        self.name = name


class _RegistryState:
    """跨上下文视图共享的注册表状态。"""

    __slots__ = ("aliases", "counter", "internal")

    def __init__(self) -> None:
        self.counter = 0
        self.internal: dict[Callable[..., Any], Runtime] = {}
        self.aliases: dict[Callable[..., Any], Any] = {}


class ComponentRegistry:
    """Port of the official ``ComponentRegistry``（``ctx[Context.components]``）。"""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self._state = _RegistryState()
        self._events = EventEmitter(
            ctx, EventEmitterOptions(label="ctx[Context.components]")
        )
        set_symbol(self, symbols.tracker, Tracker(property="ctx", no_shadow=True))

    def for_context(self, ctx: Context) -> ComponentRegistry:
        """派生出面向 ``ctx`` 的视图（共享注册表状态与事件表）。"""
        from .utils import get_use_site

        view = object.__new__(type(self))
        view.ctx = get_use_site(ctx)
        view._state = self._state
        view._events = self._events.for_context(view.ctx)
        set_symbol(view, symbols.tracker, Tracker(property="ctx", no_shadow=True))
        return view

    # -- error reporting ----------------------------------------------------
    def _report_error(self, fiber: Fiber, error: Any) -> None:
        """直接调用 ``error`` 监听器（不让监听器异常再触发 error 事件）。"""
        hooks = self._events._hooks.get("error", ())
        for hook in list(hooks):
            if hook.removed:
                continue
            try:
                result = hook.callback(fiber, error)
                if is_object(result) and hasattr(result, "__await__"):
                    async def _swallow(value: Any = result) -> None:
                        try:
                            await value
                        except BaseException:  # noqa: BLE001, S110
                            pass

                    task = spawn(_swallow())
                    if isinstance(task, asyncio.Task):
                        task.add_done_callback(consume_failure)
            except BaseException:  # noqa: BLE001, S110
                pass

    def _allocate_id(self) -> int:
        self._state.counter += 1
        return self._state.counter

    # -- component resolution ----------------------------------------------
    def resolve(self, component: Any) -> Callable[..., Any] | None:
        """Port of ``resolve``：取得组件的可执行回调（失败返回 ``None``）。"""
        try:
            if callable(component):
                return component
            if isinstance(component, Mapping):
                apply = component.get("apply")
                return apply if callable(apply) else None
            apply = getattr(component, "apply", None)
            if callable(apply):
                return apply
        except Exception:  # noqa: BLE001
            return None
        return None

    def _forward(self, component: Any) -> tuple[Callable[..., Any], Any] | None:
        key = self.resolve(component)
        while key is not None:
            nxt = self._state.aliases.get(key)
            if nxt is None:
                return (key, component)
            component = nxt
            key = self.resolve(nxt)
        return None

    def _create(self, callback: Callable[..., Any], component: Any) -> Runtime:
        name = _component_name(component)
        if name == "apply":
            name = None
        runtime = Runtime(
            name=name,
            callback=callback,
            fibers=OrderedSet(),
            Config=_component_attr(component, "Config"),
        )
        self._state.internal[callback] = runtime
        return runtime

    def get(self, component: Any) -> Runtime | None:
        forwarded = self._forward(component)
        key = forwarded[0] if forwarded is not None else None
        return self._state.internal.get(key) if key is not None else None

    def has(self, component: Any) -> bool:
        forwarded = self._forward(component)
        key = forwarded[0] if forwarded is not None else None
        return key is not None and key in self._state.internal

    def _unregister(self, runtime: Runtime) -> None:
        self._state.internal.pop(runtime.callback, None)

    # -- replace ------------------------------------------------------------
    def replace(self, old_component: Any, new_component: Any) -> list[Fiber]:
        """用 ``new_component`` 原位替换 ``old_component``，返回被重新绑定的 fiber。"""
        source = self._forward(old_component)
        if source is None:
            raise TypeError(_invalid_component_message(old_component))
        key = self.resolve(new_component)
        if key is None:
            raise TypeError(_invalid_component_message(new_component))

        self._state.aliases.pop(key, None)
        old_key = source[0]
        runtime = self._state.internal.get(old_key)
        target = self._state.internal.get(key)
        if old_key is not key:
            self._state.internal.pop(old_key, None)
            self._state.aliases[old_key] = new_component

        fibers = list(runtime.fibers) if runtime is not None else []
        if not fibers:
            return fibers
        if target is None:
            target = self._create(key, new_component)

        inject = resolve_inject(_component_attr(new_component, "inject"))
        for fiber in fibers:
            fiber._replace(target, inject)
        return fibers

    # -- iteration ----------------------------------------------------------
    def keys(self) -> list[Callable[..., Any]]:
        return list(self._state.internal.keys())

    def values(self) -> list[Runtime]:
        return list(self._state.internal.values())

    def entries(self) -> list[tuple[Callable[..., Any], Runtime]]:
        return list(self._state.internal.items())

    def __len__(self) -> int:
        return len(self._state.internal)

    def __iter__(self) -> Iterator[Callable[..., Any]]:
        return iter(list(self._state.internal.keys()))

    def for_each(self, callback: Callable[[Runtime, Callable[..., Any]], Any]) -> None:
        for key, value in list(self._state.internal.items()):
            callback(value, key)

    forEach = for_each

    # -- use / inject / plugin ---------------------------------------------
    def inject(self, deps: InjectSpec, callback: Callable[..., Any]) -> Fiber:
        """依赖就绪时运行 ``callback``（``ctx.use({ inject: deps, apply, name })`` 的简写）。"""
        return self.use(
            _InlineComponent(deps, callback, getattr(callback, "__name__", None))
        )

    def plugin(
        self,
        component: Any,
        config: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> Fiber:
        """已弃用：改用 :meth:`use`。"""
        opts = dict(options or {})
        get_stack = opts.get("getStack") or build_stack()
        opts["getStack"] = get_stack
        return self.use(component, config, opts)

    def use(
        self,
        component: Any,
        config: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> Fiber:
        """在当前上下文中实例化组件并返回其 :class:`~cordis_port.fiber.Fiber`。"""
        from .fiber import Fiber

        opts = dict(options or {})
        get_stack = opts.get("getStack") or build_stack()
        forwarded = self._forward(component)
        if forwarded is None:
            raise TypeError(_invalid_component_message(component))
        self.ctx.fiber.assert_live()

        callback, target = forwarded
        runtime = self._state.internal.get(callback)
        if runtime is None:
            runtime = self._create(callback, target)
        inject = resolve_inject(_component_attr(target, "inject"))
        opts["getStack"] = get_stack
        return Fiber(self.ctx, config, inject, runtime, opts)


def _component_attr(component: Any, key: str) -> Any:
    if isinstance(component, Mapping):
        return component.get(key)
    return getattr(component, key, None)


def _component_name(component: Any) -> str | None:
    name = _component_attr(component, "name")
    if name is None:
        name = getattr(component, "__name__", None)
    if name == "<lambda>":
        return None
    return name if isinstance(name, str) else None


def _invalid_component_message(component: Any) -> str:
    if component is None:
        received = "NoneType"
    else:
        received = type(component).__name__
    return (
        'invalid component, expect function or object with an "apply" method, '
        f"received {received}"
    )


def _install_mixins() -> None:
    EventEmitter.mixin(ComponentRegistry, "_events", ["on"])


_install_mixins()

#: 兼容旧名称
PluginRuntime = Runtime
ComponentRuntime = Runtime
