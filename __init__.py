"""Cordis: a Python port of ``cordiverse/cordis`` ``packages/core``.

Public surface mirrors the official ``index.ts`` (``export *`` from every
module), with camelCase aliases kept alongside the Pythonic names.

中文说明
--------
``cordis_port`` 是 cordiverse/cordis（TS 版）核心包 ``packages/core`` 的 Python
移植，实现了「组件化 + 依赖注入 + 事件总线」的运行时框架。

模块结构（对应官方同名文件）：

=========================  ================================================
模块                        职责
=========================  ================================================
:mod:`~cordis_port.context`    ``Context``：插件门面（服务访问入口）
:mod:`~cordis_port.fiber`      ``Fiber``：组件生命周期、副作用与任务调度
:mod:`~cordis_port.component`  组件注册表、``@Inject`` 与 ``Component``
:mod:`~cordis_port.reflect`    ``ServiceRegistry``：服务仓库与属性访问路由
:mod:`~cordis_port.events`     ``EventEmitter``：事件总线
:mod:`~cordis_port.service`    ``Service`` 基类
:mod:`~cordis_port.utils`      基础设施（符号、追踪代理、错误工具）
:mod:`~cordis_port.logger`     ``LoggerService`` / ``Logger``（上游 ``@cordisjs/logger``）
=========================  ================================================

最简用法::

    from cordis_port import Context

    ctx = Context()
    fiber = ctx.use(lambda ctx, config: print("loaded", config), {"foo": 1})
    await fiber
"""

from .component import (
    Component,
    ComponentRegistry,
    ComponentRuntime,
    Inject,
    InjectMap,
    InjectSpec,
    PluginCallback,
    PluginConfig,
    PluginLike,
    PluginRuntime,
    Runtime,
    is_applicable,
    resolve_inject,
)
from .context import Context, is_context
from .events import (
    AggregateError,
    EventDispatchError,
    EventEmitter,
    EventEmitterOptions,
    EventName,
    EventOptions,
    EventOptionsInput,
    Hook,
    forward_internal,
)
from .fiber import (
    AbortController,
    AbortSignal,
    AsyncEffect,
    Disposable,
    Effect,
    EffectMeta,
    EffectMetadata,
    EffectRunner,
    EffectWrapper,
    Fiber,
    FiberError,
    FiberSnapshot,
    FiberState,
    SyncEffect,
    UpdateSupersededError,
    drain,
)
from .logger import (
    Exporter,
    Formatter,
    Logger,
    LoggerIntercept,
    LoggerLevel,
    LoggerOptions,
    LoggerService,
    LoggerType,
    Message,
    c16,
    c256,
    default_formatters,
    expand_error,
    is_aggregate_error,
)
from .reflect import (
    AccessorGetter,
    AccessorOptions,
    AccessorSetter,
    Impl,
    Namespace,
    Property,
    PropertyAccessor,
    ServiceRegistry,
    enhance_error,
    is_special_property,
    locate,
)
from .service import (
    Service,
    is_service_instance,
    merge_intercept_config,
    resolve_intercept_config,
)
from .utils import (
    Completed,
    Deferred,
    DisposableList,
    ProtoDict,
    StackInfo,
    SuppressedError,
    Tracker,
    ValidationError,
    apply_traceable,
    build_outer_stack,
    build_stack,
    compose_error,
    consume_failure,
    create,
    create_callable,
    create_proto_dict,
    create_traceable,
    format_error,
    get_property_descriptor,
    get_proto,
    get_symbol,
    get_traceable,
    get_use_site,
    has_symbol,
    is_constructor,
    is_nullable,
    is_object,
    is_thenable,
    join_prototype,
    maybe_await,
    service_symbol,
    set_proto,
    set_symbol,
    spawn,
    symbols,
    try_awaitable,
    with_prop,
    with_props,
)

# 兼容旧名称（上游重命名前的模块/类名）
ReflectService = ServiceRegistry
RegistryService = ComponentRegistry
EventsService = EventEmitter

# camelCase aliases for the JS API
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
createCallable = create_callable
applyTraceable = apply_traceable
composeError = compose_error
formatError = format_error
tryAwaitable = try_awaitable
buildStack = build_stack
buildOuterStack = build_outer_stack
getUseSite = get_use_site
createProtoDict = create_proto_dict
hasSymbol = has_symbol
setSymbol = set_symbol
getSymbol = get_symbol
setProto = set_proto
getProto = get_proto
resolveInject = resolve_inject
isSpecialProperty = is_special_property
enhanceError = enhance_error
isAggregateError = is_aggregate_error
isServiceInstance = is_service_instance
isContext = is_context
isApplicable = is_applicable
forwardInternal = forward_internal
mergeInterceptConfig = merge_intercept_config
resolveInterceptConfig = resolve_intercept_config
expandError = expand_error
maybeAwait = maybe_await

__all__ = [  # noqa: RUF022
    # component
    "Component",
    "ComponentRegistry",
    "ComponentRuntime",
    "Inject",
    "InjectMap",
    "InjectSpec",
    "PluginCallback",
    "PluginConfig",
    "PluginLike",
    "PluginRuntime",
    "Runtime",
    "is_applicable",
    "isApplicable",
    "resolve_inject",
    "resolveInject",
    # context
    "Context",
    "is_context",
    "isContext",
    # events
    "AggregateError",
    "EventDispatchError",
    "EventEmitter",
    "EventEmitterOptions",
    "EventName",
    "EventOptions",
    "EventOptionsInput",
    "Hook",
    "forward_internal",
    "forwardInternal",
    # fiber
    "AbortController",
    "AbortSignal",
    "AsyncEffect",
    "Disposable",
    "Effect",
    "EffectMeta",
    "EffectMetadata",
    "EffectRunner",
    "EffectWrapper",
    "Fiber",
    "FiberError",
    "FiberSnapshot",
    "FiberState",
    "SyncEffect",
    "UpdateSupersededError",
    "drain",
    # logger
    "Exporter",
    "Formatter",
    "Logger",
    "LoggerIntercept",
    "LoggerLevel",
    "LoggerOptions",
    "LoggerService",
    "LoggerType",
    "Message",
    "c16",
    "c256",
    "default_formatters",
    "expand_error",
    "expandError",
    "is_aggregate_error",
    "isAggregateError",
    # reflect
    "AccessorGetter",
    "AccessorOptions",
    "AccessorSetter",
    "Impl",
    "Namespace",
    "Property",
    "PropertyAccessor",
    "ServiceRegistry",
    "enhance_error",
    "enhanceError",
    "is_special_property",
    "isSpecialProperty",
    "locate",
    # service
    "Service",
    "is_service_instance",
    "isServiceInstance",
    "merge_intercept_config",
    "mergeInterceptConfig",
    "resolve_intercept_config",
    "resolveInterceptConfig",
    # 兼容旧名称
    "ReflectService",
    "RegistryService",
    "EventsService",
    # utils
    "Completed",
    "Deferred",
    "DisposableList",
    "ProtoDict",
    "StackInfo",
    "SuppressedError",
    "Tracker",
    "ValidationError",
    "apply_traceable",
    "applyTraceable",
    "build_outer_stack",
    "build_stack",
    "buildOuterStack",
    "buildStack",
    "compose_error",
    "composeError",
    "consume_failure",
    "create",
    "create_callable",
    "createCallable",
    "create_proto_dict",
    "createProtoDict",
    "create_traceable",
    "createTraceable",
    "format_error",
    "formatError",
    "get_property_descriptor",
    "get_proto",
    "get_symbol",
    "get_traceable",
    "get_use_site",
    "getPropertyDescriptor",
    "getProto",
    "getSymbol",
    "getTraceable",
    "getUseSite",
    "has_symbol",
    "hasSymbol",
    "is_constructor",
    "is_nullable",
    "is_object",
    "is_thenable",
    "isConstructor",
    "isNullable",
    "isObject",
    "isThenable",
    "join_prototype",
    "joinPrototype",
    "maybe_await",
    "maybeAwait",
    "service_symbol",
    "set_proto",
    "set_symbol",
    "setProto",
    "setSymbol",
    "spawn",
    "symbols",
    "try_awaitable",
    "tryAwaitable",
    "with_prop",
    "with_props",
    "withProp",
    "withProps",
]
