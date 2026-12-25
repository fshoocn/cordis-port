"""Fiber：组件实例的生命周期、副作用与任务调度（port of ``packages/core/src/fiber.ts``）。

状态机（:class:`FiberState`）：::

    PENDING ──► VALIDATING ──► LOADING ──► ACTIVE
                                              │  ▲
                                              ▼  │
                                          UPDATING / UNLOADING
                                              │
                                              ▼
                                          FAILED / DISPOSED

要点：

* **配置校验**（``Config`` Standard Schema）整合进生命周期：校验可为同步或异步；
  并发提交的 ``update()`` 只有最后通过的配置生效，较早的以
  :class:`UpdateSupersededError` 拒绝。
* **精细状态**：``is_live``（可注册 effect/task）、``is_ready``（服务可用）、
  ``snapshot`` / ``inertia`` / ``settle()`` / ``then()``。
* **Effect 引擎**：支持返回/产出销毁函数、可等待的销毁函数、同步/异步生成器；
  协同错误折叠为 :class:`~cordis_port.utils.SuppressedError`。
* **任务与信号**：``task()`` 注册的任务会推迟 fiber 卸载；``signal`` 提供卸载时的中止通知。

关于同步/异步：官方基于 Promise；本移植使用 asyncio。事件循环运行中时按任务异步
推进；没有事件循环时，通过 :func:`utils.spawn` 用临时循环把流程「跑到底」，保持
同步风格的 API 可用。
"""

from __future__ import annotations

import asyncio
import enum
import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, cast

from .component import Runtime, resolve_inject
from .events import EventEmitter, EventEmitterOptions
from .utils import (
    Completed,
    Deferred,
    OrderedSet,
    StackInfo,
    SuppressedError,
    ValidationError,
    build_stack,
    compose_error,
    consume_failure,
    format_error,
    get_symbol,
    get_traceable,
    is_constructor,
    is_object,
    is_thenable,
    spawn,
    symbols,
    try_awaitable,
)

if TYPE_CHECKING:
    from .context import Context

#: 「销毁函数」
type Disposable[T] = Callable[[], T]
#: 同步副作用：单个销毁函数或可迭代的一组
type SyncEffect[T] = Disposable[T] | Iterable[Disposable[T]]
#: 异步副作用：可等待得到销毁函数，或异步产出销毁函数
type AsyncEffect[T] = Awaitable[Disposable[T]] | Any
#: 副作用联合类型
type Effect[T] = SyncEffect[T] | AsyncEffect[T]


class FiberState(enum.StrEnum):
    """Port of ``FiberState``。"""

    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    LOADING = "LOADING"
    ACTIVE = "ACTIVE"
    UPDATING = "UPDATING"
    UNLOADING = "UNLOADING"
    FAILED = "FAILED"
    DISPOSED = "DISPOSED"


class FiberError(Exception):
    """Port of ``FiberError``：fiber 当前生命周期状态不允许该操作。"""

    NOT_LIVE = "fiber is not live"
    DISPOSED = "fiber has been disposed"
    PENDING = "fiber is pending"

    messages: ClassVar[dict[str, str]] = {
        "NOT_LIVE": NOT_LIVE,
        "DISPOSED": DISPOSED,
        "PENDING": PENDING,
    }

    def __init__(
        self,
        code: str,
        message: str | None = None,
        missing: list[str] | None = None,
    ) -> None:
        self.code = code
        self.missing = list(missing) if missing is not None else None
        text = message if message is not None else self.messages.get(code, code)
        if self.missing is not None:
            text = f"{text}: missing {', '.join(self.missing)}"
        super().__init__(text)

    @classmethod
    def is_(cls, error: Any) -> bool:
        return isinstance(error, FiberError) or bool(
            getattr(error, "_cordis_fiber_error", False)
        )


FiberError._cordis_fiber_error = True  # type: ignore[attr-defined]
setattr(FiberError, "is", FiberError.is_)


class UpdateSupersededError(Exception):
    """Port of ``UpdateSupersededError``：更新在生效前被更新的有效更新取代。"""

    def __init__(self) -> None:
        super().__init__("update superseded before it was accepted")

    @classmethod
    def is_(cls, error: Any) -> bool:
        return isinstance(error, UpdateSupersededError) or bool(
            getattr(error, "_cordis_update_superseded", False)
        )


UpdateSupersededError._cordis_update_superseded = True  # type: ignore[attr-defined]
setattr(UpdateSupersededError, "is", UpdateSupersededError.is_)


@dataclass
class EffectMetadata:
    """Port of ``EffectMetadata``：effect 诊断树节点。"""

    label: str | None = None
    children: list[EffectMetadata] = field(default_factory=list)


#: 兼容旧名称
EffectMeta = EffectMetadata


@dataclass
class FiberSnapshot:
    """Port of ``Fiber.Snapshot``：生命周期状态及关联数据。"""

    state: FiberState
    missing: list[str] | None = None
    value: Any = None
    reason: Any = None
    inertia: Any = None


@dataclass
class EffectNode:
    """内部 effect 记录：标签、销毁函数与子项。"""

    label: str | None
    dispose: Any
    children: list[Any]
    keys: list[Any]


@dataclass
class EffectRunner:
    """内部驱动器：``execute`` 返回副作用，``epoch`` 标识本轮执行。"""

    execute: Callable[..., Any]
    epoch: Any
    get_stack: Callable[[], list[str]]


class _Update:
    """一次 ``fiber.update()`` 请求：可等待，并携带校验状态。"""

    __slots__ = ("deferred", "validation")

    def __init__(self, raw: Any) -> None:
        self.deferred = Deferred()
        self.validation: dict[str, Any] = {"status": "pending", "raw": raw}

    @property
    def promise(self) -> Deferred:
        return self.deferred

    def resolve(self) -> None:
        self.deferred.resolve()

    def reject(self, error: BaseException) -> None:
        self.deferred.reject(error)

    def __await__(self) -> Any:
        return self.deferred.__await__()


class EffectWrapper:
    """``fiber.effect`` 返回的「可调用 + 可等待」销毁句柄。

    直接调用 ``wrapper()`` 触发销毁（返回可等待结果）；``await wrapper`` 等待
    effect 的异步 setup 完成，并解析为内部 ``settle`` 函数（与官方
    ``AsyncDisposable`` 语义一致）。
    """

    __slots__ = ("_settle", "_task")

    def __init__(self, settle: Callable[[], Any], task: Deferred | None) -> None:
        self._settle = settle
        self._task = task

    def __call__(self) -> Any:
        return self._settle()

    async def _await_impl(self) -> Callable[[], Any]:
        if self._task is not None:
            await self._task
        return self._settle

    def __await__(self) -> Any:
        return self._await_impl().__await__()

    def __repr__(self) -> str:
        return "<effect>"


# ---------------------------------------------------------------------------
# AbortSignal / AbortController —— 简易替代物
# ---------------------------------------------------------------------------


class AbortSignal:
    """Port of ``AbortSignal`` 的最小实现：``aborted`` 与中止监听器。"""

    __slots__ = ("_listeners", "aborted")

    def __init__(self, aborted: bool = False) -> None:
        self.aborted = aborted
        self._listeners: list[Callable[[], Any]] = []

    @classmethod
    def abort(cls) -> AbortSignal:
        return cls(True)

    def add_listener(self, callback: Callable[[], Any]) -> None:
        if not self.aborted:
            self._listeners.append(callback)

    addEventListener = add_listener

    def remove_listener(self, callback: Callable[[], Any]) -> None:
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    removeEventListener = remove_listener

    def _abort(self) -> None:
        if self.aborted:
            return
        self.aborted = True
        listeners, self._listeners = self._listeners, []
        for callback in listeners:
            try:
                callback()
            except BaseException:  # noqa: BLE001, S110
                pass


class AbortController:
    """Port of ``AbortController`` 的最小实现。"""

    __slots__ = ("signal",)

    def __init__(self) -> None:
        self.signal = AbortSignal()

    def abort(self) -> None:
        self.signal._abort()


# ---------------------------------------------------------------------------
# drain —— 按 LIFO 顺序执行销毁函数并折叠错误
# ---------------------------------------------------------------------------


def drain(disposables: list[Any]) -> Any:
    """Port of ``drain``：从尾部弹出并执行销毁函数。

    同步阶段遇到可等待结果时转为异步顺序等待；期间产生的所有错误折叠为
    :class:`~cordis_port.utils.SuppressedError`。
    """
    if not disposables:
        return None
    state: dict[str, Any] = {"has": False, "error": None}

    def record(reason: BaseException) -> None:
        if state["has"]:
            state["error"] = SuppressedError(
                reason, state["error"], "An error was suppressed during disposal"
            )
        else:
            state["has"] = True
            state["error"] = reason

    async def drain_async(first: Any) -> None:
        try:
            await first
        except BaseException as reason:  # noqa: BLE001
            record(reason)
        while disposables:
            dispose = disposables.pop()
            try:
                result = dispose()
                if is_thenable(result):
                    await result
            except BaseException as reason:  # noqa: BLE001
                record(reason)
        if state["has"]:
            raise state["error"]

    while disposables:
        dispose = disposables.pop()
        try:
            result = dispose()
            if is_thenable(result):
                return drain_async(result)
        except BaseException as reason:  # noqa: BLE001
            record(reason)
    if state["has"]:
        raise state["error"]
    return None


def _option(options: Any, key: str, default: Any = None) -> Any:
    if options is None:
        return default
    if isinstance(options, Mapping):
        return options.get(key, default)
    return getattr(options, key, default)


def _positional_count(fn: Callable[..., Any]) -> tuple[int, bool]:
    try:
        parameters = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return (0, True)
    count = 0
    for parameter in parameters:
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
        elif parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            return (count, True)
    return (count, False)


def _invoke_option_hook(
    fn: Callable[..., Any], fiber: Fiber, *args: Any
) -> Any:
    """调用 fiber options 中的钩子：按签名决定是否把 fiber 作为首参传入。"""
    count, varargs = _positional_count(fn)
    if varargs or count >= len(args) + 1:
        return fn(fiber, *args)
    return fn(*args)


def _invoke_check(check: Callable[..., Any], value: Any) -> Any:
    """调用服务的可用性检查函数，兼容 ``check(value)`` 与 ``check()`` 两种签名。"""
    count, varargs = _positional_count(check)
    if varargs or count >= 1:
        return check(value)
    return check()


def _call_component(callback: Callable[..., Any], ctx: Context, config: Any) -> Any:
    """按签名调用组件回调：兼容 ``(ctx, config)`` 与 ``(ctx)`` 两种写法。"""
    if is_constructor(callback):
        init = callback.__init__
        if init is object.__init__:
            return callback()
        count, varargs = _positional_count(init)
        # 跳过 ``self``
        count = max(count - 1, 0)
    else:
        count, varargs = _positional_count(callback)
    if varargs or count >= 2:
        return callback(ctx, config)
    if count == 1:
        return callback(ctx)
    return callback()


class Fiber:
    """Port of the official ``Fiber``。"""

    id: int
    parent: Context
    ctx: Context
    runtime: Runtime | None
    options: Any
    dispose: Callable[[], Any]

    def __init__(
        self,
        parent: Context,
        config: Any = None,
        inject: Mapping[str, Any] | None = None,
        runtime: Runtime | None = None,
        options: Any = None,
    ) -> None:
        self.parent = parent
        self.runtime = runtime
        self.options = options if options is not None else {}
        get_stack = _option(self.options, "getStack", None) or (list)

        self._disposed = False
        self._state = FiberState.PENDING
        self._inertia: Any = None
        self._interrupt: Callable[[], None] | None = None
        self._failure: BaseException | None = None
        self._instance: Any = None
        self._pending_updates: list[_Update] = []
        self._inject: dict[str, Any] = {}
        self._optional: set[str] = set()
        self._staged: dict[str, Any] = {}
        self._committed: dict[str, Any] | None = None
        self._provisions: OrderedSet[Any] = OrderedSet()
        self._release: Callable[[], None] | None = None
        self._disposables: dict[Any, None] = {}
        self._effects: dict[Any, EffectNode] = {}
        self._controller: AbortController | None = None
        self._tasks: OrderedSet[Deferred] | None = None

        if runtime is not None:
            self._validation: dict[str, Any] = {"status": "pending", "raw": config}
            self.id = parent[symbols.components]._allocate_id()
            self.ctx = parent.extend({"fiber": self})
            self._events = EventEmitter(
                self.ctx, EventEmitterOptions(label="ctx.fiber")
            )
            self._runner = EffectRunner(
                execute=self._run_component, epoch=0, get_stack=get_stack
            )

            def register() -> Callable[[], Awaitable[None]]:
                runtime.fibers.add(self)
                self._set_inject(inject if inject is not None else {})
                self._callback(
                    lambda: self.ctx[symbols.components]._events.emit("fiber", self)
                )
                self._validate_config()
                self._advance_inactive()

                def dispose_fiber() -> Awaitable[None]:
                    # 同步前缀：与 JS async 函数在首个 await 前同步执行一致
                    self._disposed = True
                    pending, self._pending_updates = self._pending_updates, []
                    for update in pending:
                        update.reject(FiberError("DISPOSED"))
                    runtime.fibers.discard(self)
                    for name in list(self._inject):
                        self.ctx[symbols.services]._untrack(self, name)
                    if not runtime.fibers:
                        self.ctx[symbols.components]._unregister(runtime)
                    self._callback(
                        lambda: self.ctx[symbols.components]._events.emit("fiber", self)
                    )
                    self._bump()
                    dispose_hook = _option(self.options, "dispose", None)
                    if dispose_hook is not None:
                        self._callback(
                            lambda: _invoke_option_hook(dispose_hook, self)
                        )

                    async def wait_inertia() -> None:
                        while self._inertia is not None:
                            await self._inertia
                        self._failure = None

                    return wait_inertia()

                return dispose_fiber

            self.dispose = parent.fiber.effect(register, "ctx.use()")
        else:
            self._validation = {"status": "fulfilled", "raw": config, "value": config}
            self.id = 0
            self.ctx = parent
            self._events = EventEmitter(
                self.ctx, EventEmitterOptions(label="ctx.fiber")
            )
            self._state = FiberState.ACTIVE
            self._committed = self._staged
            self._runner = EffectRunner(
                execute=lambda *_: None, epoch=0, get_stack=get_stack
            )

            def dispose_root() -> Any:
                self.restart()
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    return Completed(None)
                return self.then()

            self.dispose = dispose_root

    # -- properties ---------------------------------------------------------
    @property
    def name(self) -> str:
        fiber: Fiber = self
        while True:
            if fiber.runtime is not None and fiber.runtime.name:
                return fiber.runtime.name
            parent_fiber = fiber.parent.fiber if fiber.parent is not None else None
            if parent_fiber is None or parent_fiber is fiber:
                break
            fiber = parent_fiber
        return "root"

    @property
    def inject(self) -> dict[str, Any]:
        return self._inject

    @property
    def optional_inject(self) -> set[str]:
        return self._optional

    @property
    def config(self) -> Any:
        return self._validation["raw"]

    @config.setter
    def config(self, value: Any) -> None:
        self._validation["raw"] = value

    @property
    def state(self) -> FiberState:
        return self._state

    @property
    def snapshot(self) -> FiberSnapshot:
        state = self._state
        if state is FiberState.PENDING:
            return FiberSnapshot(
                state=state,
                missing=[
                    name
                    for name in self._inject
                    if name not in self._optional and name not in self._staged
                ],
            )
        if state in (FiberState.VALIDATING, FiberState.LOADING, FiberState.UNLOADING):
            return FiberSnapshot(state=state, inertia=self._inertia)
        if state is FiberState.ACTIVE:
            return FiberSnapshot(state=state, value=self._instance)
        if state is FiberState.UPDATING:
            return FiberSnapshot(state=state, value=self._instance, inertia=self._inertia)
        if state is FiberState.FAILED:
            return FiberSnapshot(state=state, reason=self._get_failure_reason())
        return FiberSnapshot(state=FiberState.DISPOSED)

    @property
    def inertia(self) -> Any:
        return self._inertia

    @property
    def is_live(self) -> bool:
        return self._state in (
            FiberState.LOADING,
            FiberState.ACTIVE,
            FiberState.UPDATING,
        )

    @property
    def is_ready(self) -> bool:
        return self._state in (FiberState.ACTIVE, FiberState.UPDATING)

    @property
    def is_disposed(self) -> bool:
        return self._disposed

    def assert_live(self) -> None:
        if self.is_live:
            return
        raise FiberError("NOT_LIVE")

    # -- await / settle -----------------------------------------------------
    async def settle(self) -> FiberSnapshot:
        while self._inertia is not None:
            await self._inertia
        return self.snapshot

    def then(
        self,
        on_fulfilled: Callable[[Any], Any] | None = None,
        on_rejected: Callable[[Any], Any] | None = None,
    ) -> Awaitable[Any]:
        async def _then() -> Any:
            settled = await self.settle()
            if settled.state is FiberState.ACTIVE:
                value = settled.value
                if on_fulfilled is None:
                    if is_thenable(value):
                        return await value
                    return value
                result = on_fulfilled(value)
                if is_thenable(result):
                    return await result
                return result
            if settled.state is FiberState.FAILED:
                reason: Any = settled.reason
            elif settled.state is FiberState.PENDING:
                reason = FiberError("PENDING", missing=settled.missing)
            else:
                reason = FiberError("DISPOSED")
            if on_rejected is None:
                raise reason
            result = on_rejected(reason)
            if is_thenable(result):
                return await result
            return result

        return _then()

    def __await__(self) -> Any:
        return self.then().__await__()

    # -- lifecycle actions --------------------------------------------------
    def restart(self) -> None:
        fiber = self.ctx.fiber
        if fiber._disposed:
            raise FiberError("DISPOSED")
        fiber._failure = None
        fiber._bump()

    def update(self, config: Any) -> _Update:
        fiber = self.ctx.fiber
        update = _Update(config)
        if fiber._disposed:
            update.reject(FiberError("DISPOSED"))
            return update
        fiber._pending_updates.append(update)
        fiber._validate_update(update)
        fiber._advance()
        return update

    def set_inject(self, inject: Any) -> None:
        if self._disposed:
            raise FiberError("DISPOSED")
        self._set_inject(resolve_inject(inject))
        self._advance()

    setInject = set_inject

    def _replace(self, runtime: Runtime, inject: Mapping[str, Any]) -> None:
        if runtime is not self.runtime:
            if self.runtime is not None:
                self.runtime.fibers.discard(self)
            runtime.fibers.add(self)
            self.runtime = runtime
        self._set_inject(inject)
        self._callback(
            lambda: self.ctx[symbols.components]._events.emit("replace", self)
        )
        raw = self.config
        self._validation = {"status": "pending", "raw": raw}
        self._validate_config()
        for update in list(self._pending_updates):
            update.validation = {"status": "pending", "raw": update.validation["raw"]}
            self._validate_update(update)
        self._failure = None
        self._bump()

    # -- internal state machine --------------------------------------------
    def _bump(self) -> None:
        old_epoch = self._runner.epoch
        self._runner.epoch += 1
        self._advance(old_epoch)

    def _advance(self, epoch: int | None = None) -> None:
        if epoch is None:
            epoch = self._runner.epoch
        if self._inertia is not None and self._interrupt is None:
            return
        if self._committed is not None:
            self._advance_active(epoch)
        else:
            self._advance_inactive()

    def _enter_validating(self, state: FiberState) -> None:
        if self._interrupt is not None:
            return
        deferred = Deferred()

        def callback() -> FiberState:
            self._interrupt = deferred.resolve
            self._inertia = deferred
            return state

        self._update_state(callback)

    def _settle(self) -> None:
        def callback() -> None:
            self._inertia = None

        self._update_state(callback)

    def _set_inertia(self, awaitable: Awaitable[Any], state: FiberState) -> None:
        """进入惯性状态（LOADING / UNLOADING）并启动任务。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            def callback() -> FiberState:
                self._inertia = awaitable
                return state

            self._update_state(callback)
            # 无事件循环：临时循环同步跑到底；完成逻辑会改写 _inertia
            spawn(awaitable)
            return

        def callback() -> FiberState:
            self._inertia = task
            return state

        task = asyncio.ensure_future(awaitable)
        task.add_done_callback(self._on_task_done)
        self._update_state(callback)

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self._report_error(error)

    def _advance_active(self, epoch: int) -> None:
        if (
            self._runner.epoch != epoch
            or self._failure is not None
            or not self._committable()
        ):
            unload = self._unload()
            self._set_inertia(unload, FiberState.UNLOADING)
            return

        self._commit(self._staged)
        if self._accept_update():
            self._update()
        elif self._pending_updates:
            self._enter_validating(FiberState.UPDATING)
        else:
            self._settle()

    def _advance_inactive(self) -> None:
        if self._accept_update():
            self._failure = None

        validation = self._validation
        if self._disposed or not self._committable():
            self._settle()
        elif self._pending_updates or validation["status"] == "pending":
            self._enter_validating(FiberState.VALIDATING)
        elif self._failure is not None or validation["status"] == "rejected":
            self._settle()
        else:
            self._commit(self._staged)
            load = self._load(validation.get("value"))
            self._set_inertia(load, FiberState.LOADING)

    def _update_state(self, callback: Callable[[], FiberState | None] | None) -> None:
        old_state = self._state
        was_ready = self.is_ready
        interrupt = self._interrupt
        self._interrupt = None
        result = callback() if callback is not None else None
        self._state = result if result is not None else self._get_state()
        if interrupt is not None:
            interrupt()
        if old_state is self._state:
            return
        self._callback(
            lambda: self.ctx[symbols.components]._events.emit(
                "status", self, old_state
            )
        )
        if was_ready == self.is_ready:
            return
        for impl in list(self._provisions):
            if self.ctx[symbols.services].store.get(impl.isolate) is not impl:
                continue
            self.ctx.isolate(impl.name, impl.isolate)[symbols.services].notify(
                [impl.name]
            )

    def _get_failure_reason(self) -> Any:
        if self._failure is not None:
            return self._failure
        if self._validation.get("status") == "rejected":
            return self._validation.get("reason")
        return None

    def _get_state(self) -> FiberState:
        if self._disposed:
            return FiberState.DISPOSED
        if self._failure is not None or self._validation.get("status") == "rejected":
            return FiberState.FAILED
        if self._committed is not None:
            return FiberState.ACTIVE
        return FiberState.PENDING

    # -- load / unload / update --------------------------------------------
    def _load(self, config: Any) -> Awaitable[None]:
        old_epoch = self._runner.epoch

        async def _run() -> None:
            try:
                await asyncio.sleep(0)
                if self._runner.epoch == old_epoch and self.runtime is not None:
                    node: EffectNode | None = None

                    def collect(dispose: Any) -> None:
                        nonlocal node
                        if node is None:
                            children: list[Any] = []
                            node = self._register_effect(
                                lambda: drain(children), children, "apply"
                            )
                        assert node is not None
                        self._collect(node.children, dispose)

                    result = self._execute(self._runner, collect, config)
                    if is_thenable(result):
                        await result
            except BaseException as reason:  # noqa: BLE001
                error = format_error(reason, self._runner.get_stack)
                self._report_error(error)
                if self._runner.epoch == old_epoch:
                    self._failure = reason
            self._advance_active(old_epoch)

        return _run()

    def _unload(self) -> Awaitable[None]:
        self._instance = None

        async def _run() -> None:
            await asyncio.sleep(0)
            controller = self._controller
            tasks = self._tasks
            self._controller = None
            self._tasks = None
            if controller is not None:
                controller.abort()

            while any(impl.dependents for impl in list(self._provisions)):
                await self._wait_release()
            self._release = None

            if tasks:
                await asyncio.gather(*list(tasks), return_exceptions=True)

            disposables = list(self._disposables.keys())[::-1]
            self._disposables.clear()

            async def dispose_one(dispose: Any) -> None:
                try:
                    async def body(info: StackInfo) -> None:
                        await asyncio.sleep(0)
                        info.error = RuntimeError()
                        result = dispose()
                        if is_thenable(result):
                            await result

                    await compose_error(body, self._runner.get_stack)
                except BaseException as reason:  # noqa: BLE001
                    self._report_error(format_error(reason, self._runner.get_stack))

            await asyncio.gather(*(dispose_one(d) for d in disposables))
            self._commit(None)
            self._advance_inactive()

        return _run()

    async def _wait_release(self) -> None:
        deferred = Deferred()
        self._release = deferred.resolve
        await deferred

    def _update(self) -> None:
        result = self._validation
        epoch = self._runner.epoch
        phase = Deferred()

        def enter() -> FiberState:
            self._inertia = phase
            return FiberState.UPDATING

        self._update_state(enter)

        def inner() -> None:
            if self._runner.epoch == epoch:
                self._bump()

        try:
            outcome = self._events.cascade(self, "update", result.get("value"), inner)
            task: Awaitable[Any] | Completed
            if is_thenable(outcome):
                task = outcome
            else:
                task = Completed(outcome)
        except BaseException as error:  # noqa: BLE001
            task = Completed(error=error)

        async def finish() -> None:
            try:
                try:
                    await task
                except BaseException as reason:  # noqa: BLE001
                    self._report_error(format_error(reason, self._runner.get_stack))
                    if self._runner.epoch == epoch:
                        self._failure = reason
                self._advance_active(epoch)
            except BaseException as error:  # noqa: BLE001
                self._report_error(error)
            finally:
                phase.resolve()

        handle = spawn(finish())
        if isinstance(handle, asyncio.Task):
            handle.add_done_callback(consume_failure)

    def _accept_update(self) -> bool:
        queue = self._pending_updates
        update = queue[-1] if queue else None
        if update is None or update.validation.get("status") != "fulfilled":
            return False
        queue.pop()
        for earlier in queue:
            earlier.reject(UpdateSupersededError())
        queue.clear()
        self._validation = update.validation
        commit = _option(self.options, "commit", None)
        if commit is not None:
            self._callback(lambda: _invoke_option_hook(commit, self, self.config))
        update.resolve()
        return True

    def _validate_config(self) -> None:
        validation = self._validation

        def callback(result: dict[str, Any]) -> bool:
            if self._validation is not validation:
                return False
            self._validation = result
            if result["status"] == "rejected":
                self._report_error(
                    format_error(result.get("reason"), self._runner.get_stack)
                )
            return True

        self._validate(validation, callback)

    def _validate_update(self, update: _Update) -> None:
        validation = update.validation

        def callback(result: dict[str, Any]) -> bool:
            if update.validation is not validation:
                return False
            queue = self._pending_updates
            try:
                index = queue.index(update)
            except ValueError:
                return False
            if result["status"] == "rejected":
                queue.pop(index)
                update.reject(result.get("reason"))
            else:
                update.validation = result
            return True

        self._validate(validation, callback)

    def _validate(
        self,
        validation: dict[str, Any],
        callback: Callable[[dict[str, Any]], bool],
    ) -> None:
        raw = validation["raw"]

        def validate_schema(schema: Any):
            if schema is None:
                return lambda config: config
            standard: Any
            if isinstance(schema, Mapping):
                standard = schema.get("~standard")
                if standard is None and callable(schema.get("validate")):
                    standard = schema
            else:
                standard = getattr(schema, "~standard", None) or getattr(
                    schema, "standard", None
                )
                if standard is None and callable(getattr(schema, "validate", None)):
                    standard = schema
            if standard is None:
                validator = None
            elif isinstance(standard, Mapping):
                validator = standard.get("validate")
            else:
                validator = getattr(standard, "validate", None)
            if not callable(validator):
                raise TypeError("component Config must implement Standard Schema V1")

            def normalize(result: Any) -> Any:
                issues = (
                    result.get("issues")
                    if isinstance(result, Mapping)
                    else getattr(result, "issues", None)
                )
                if issues:
                    raise ValidationError(issues)
                if isinstance(result, Mapping) and "value" in result:
                    return result.get("value")
                return getattr(result, "value", result)

            def validate(config: Any) -> Any:
                return try_awaitable(lambda: validator(config), normalize)

            return validate

        def run() -> Any:
            if self.runtime is None:
                return raw
            validate = validate_schema(self.runtime.Config)
            custom = _option(self.options, "config", None)
            if custom is not None:
                count, varargs = _positional_count(custom)
                if varargs or count >= 3:
                    return custom(self, raw, validate)
                return custom(raw, validate)
            return validate(raw)

        task = try_awaitable(
            run,
            lambda value: {"status": "fulfilled", "raw": raw, "value": value},
            lambda reason: {"status": "rejected", "raw": raw, "reason": reason},
        )
        if is_thenable(task):
            async def finish() -> None:
                result = await task
                if self._disposed or not callback(result):
                    return
                self._advance()

            handle = spawn(finish())
            if isinstance(handle, asyncio.Task):
                handle.add_done_callback(consume_failure)
        else:
            if self._disposed or not callback(task):
                return

    def _set_inject(self, inject: Mapping[str, Any]) -> None:
        prev = self._inject
        self._inject = dict(inject) if inject is not None else {}
        optional = getattr(inject, "optional", None)
        self._optional = set(optional) if optional else set()
        services = self.ctx[symbols.services]
        for name in prev:
            if name not in self._inject:
                services._untrack(self, name)
        self._staged = {}
        for name in self._inject:
            if name not in prev:
                services._track(self, name)
            self._stage(name)

    def _notify(
        self,
        names: Iterable[str],
        filter: Callable[[Context, str], bool],
    ) -> None:
        if self._disposed:
            return
        changed = False
        for name in names:
            if name not in self._inject or not filter(self.ctx, name):
                continue
            if self._stage(name):
                changed = True
        if changed:
            self._advance()

    def _stage(self, name: str) -> bool:
        impl = self._resolve_impl(name)
        if impl is self._staged.get(name):
            return False
        if self._staged is self._committed:
            self._staged = dict(self._staged)
        if impl is not None:
            self._staged[name] = impl
        else:
            self._staged.pop(name, None)
        return True

    def _resolve_impl(self, name: str) -> Any:
        impl = self.ctx[symbols.services]._get_impl(name, True)
        if impl is None:
            return None
        if impl.check is not None:
            try:
                if not _invoke_check(impl.check, get_traceable(self.ctx, impl.value)):
                    return None
            except BaseException as error:  # noqa: BLE001
                impl.ctx[symbols.components]._report_error(
                    impl.ctx.fiber, format_error(error)
                )
                return None
        return impl

    def _committable(self) -> bool:
        if self._staged is self._committed:
            return True
        for name in self._inject:
            impl = self._staged.get(name)
            if impl is None:
                return False
            if self._committed is not None and self._committed.get(name) is not impl:
                return False
        return True

    def _commit(self, next_map: dict[str, Any] | None) -> None:
        prev = self._committed
        if prev is next_map:
            return
        self._committed = next_map
        if prev is not None:
            for name, impl in prev.items():
                if next_map is not None and next_map.get(name) is impl:
                    continue
                if self not in impl.dependents:
                    continue
                impl.dependents.discard(self)
                if impl.dependents:
                    continue
                if impl.release is not None:
                    impl.release()
                provider = impl.ctx.fiber
                if provider._release is not None:
                    provider._release()
        if prev is not None:
            return
        if next_map is not None:
            for impl in next_map.values():
                if impl.ctx.fiber is not self:
                    impl.dependents.add(self)

    # -- effects ------------------------------------------------------------
    def effect(self, setup: Callable[[], Any], label: str | None = None) -> EffectWrapper:
        """在当前 fiber 上注册可回滚的副作用（fiber 非 live 时抛 ``FiberError('NOT_LIVE')``）。"""
        self.assert_live()
        disposables: list[Any] = []

        def dispose() -> Any:
            return drain(disposables)

        runner = EffectRunner(execute=setup, epoch=True, get_stack=build_stack())

        def collect(value: Any) -> None:
            self._collect(disposables, value)

        try:
            result = self._execute(runner, collect)
        except BaseException:
            if disposables:
                rollback = Deferred()

                def wait() -> Deferred:
                    return rollback

                self._disposables[wait] = None
                try:
                    res = dispose()
                except BaseException as error:  # noqa: BLE001
                    self._report_error(error)
                    self._disposables.pop(wait, None)
                    rollback.resolve()
                else:
                    if is_thenable(res):
                        async def finish_rollback() -> None:
                            try:
                                await res
                            except BaseException as error:  # noqa: BLE001
                                self._report_error(error)
                            finally:
                                self._disposables.pop(wait, None)
                                rollback.resolve()

                        handle = spawn(finish_rollback())
                        if isinstance(handle, asyncio.Task):
                            handle.add_done_callback(consume_failure)
                    else:
                        self._disposables.pop(wait, None)
                        rollback.resolve()
            raise

        task: Deferred | None = None
        if is_thenable(result):
            task = Deferred()
        teardown: Any = None
        wrapper_ref: list[EffectWrapper] = []
        node_ref: list[EffectNode] = []

        def finalize() -> None:
            if wrapper_ref:
                self._disposables.pop(wrapper_ref[0], None)
            if node_ref:
                for key in node_ref[0].keys:
                    self._effects.pop(key, None)

        def run() -> Any:
            try:
                res = dispose()
                if is_thenable(res):
                    async def finish() -> Any:
                        try:
                            return await res
                        finally:
                            finalize()

                    handle = spawn(finish())
                    if isinstance(handle, asyncio.Task):
                        handle.add_done_callback(consume_failure)
                    return handle
                finalize()
                return None
            except BaseException:
                finalize()
                raise

        def settle() -> Any:
            nonlocal teardown
            if not runner.epoch:
                return teardown
            runner.epoch = False
            if task is not None:
                if task.done:
                    # 异步 setup 已结算：同步执行 teardown（对齐 Promise 微任务顺序）
                    try:
                        res = run()
                    except BaseException as error:  # noqa: BLE001
                        teardown = Completed(error=error)
                    else:
                        teardown = res if is_thenable(res) else Completed(res)
                else:
                    async def after() -> Any:
                        try:
                            await task
                        except BaseException:  # noqa: BLE001, S110
                            pass
                        res = run()
                        if is_thenable(res):
                            return await res
                        return res

                    teardown = spawn(after())
                    if isinstance(teardown, asyncio.Task):
                        teardown.add_done_callback(consume_failure)
            else:
                teardown = run()
            return teardown

        wrapper = EffectWrapper(settle, task)
        wrapper_ref.append(wrapper)
        node = EffectNode(
            label=label, dispose=wrapper, children=disposables, keys=[wrapper, settle]
        )
        node_ref.append(node)
        self._disposables[wrapper] = None
        self._effects[wrapper] = node
        self._effects[settle] = node

        if task is not None:
            async def drive() -> None:
                try:
                    value = await cast(Awaitable[Any], result)
                except BaseException as error:  # noqa: BLE001
                    task.reject(error)
                    if runner.epoch:
                        res = settle()
                        if is_thenable(res):
                            try:
                                await res
                            except BaseException as rollback_error:  # noqa: BLE001
                                self._report_error(rollback_error)
                    return
                task.resolve(value)

            handle = spawn(drive())
            if isinstance(handle, asyncio.Task):
                handle.add_done_callback(consume_failure)

        return wrapper

    def leak(self, dispose: Any) -> None:
        """把某个 effect 的销毁句柄从 fiber 自动销毁中摘除（调用方自行负责调用）。"""
        node = self._effects.get(dispose)
        if node is not None:
            self._disposables.pop(node.dispose, None)

    def get_effects(self) -> list[EffectMetadata]:
        """返回当前 fiber 上全部 effect 的诊断树。"""

        def collect(disposables: Iterable[Any]) -> list[EffectMetadata]:
            result: list[EffectMetadata] = []
            for dispose in disposables:
                node = self._effects.get(dispose)
                if node is None:
                    continue
                result.append(
                    EffectMetadata(label=node.label, children=collect(node.children))
                )
            return result

        return collect(list(self._disposables.keys()))

    getEffects = get_effects

    def _execute(
        self,
        runner: EffectRunner,
        collect: Callable[[Any], None],
        *args: Any,
    ) -> Any:
        old_epoch = runner.epoch

        def body(info: StackInfo) -> Any:
            def safe_collect(dispose: Any) -> None:
                if callable(dispose):
                    collect(dispose)
                elif dispose is not None:
                    raise TypeError("Invalid effect")

            effect = runner.execute(*args)
            if callable(effect):
                return collect(effect)
            if effect is None:
                return None
            if not is_object(effect):
                raise TypeError("Invalid effect")
            if is_thenable(effect):
                async def await_effect() -> None:
                    value = await effect
                    safe_collect(value)

                return await_effect()
            if isinstance(effect, Iterable) and not isinstance(
                effect, (str, bytes, dict, Mapping)
            ):
                info.error = RuntimeError()
                iterator = iter(effect)
                while True:
                    try:
                        item = next(iterator)
                    except StopIteration as stop:
                        safe_collect(stop.value)
                        return None
                    safe_collect(item)
            if hasattr(effect, "__aiter__"):
                async_iterator = effect.__aiter__()

                async def consume() -> None:
                    await asyncio.sleep(0)
                    info.error = RuntimeError()
                    done = False
                    try:
                        while runner.epoch == old_epoch:
                            try:
                                item = await async_iterator.__anext__()
                            except StopAsyncIteration as stop:
                                done = True
                                safe_collect(getattr(stop, "value", None))
                                return
                            safe_collect(item)
                    finally:
                        if not done:
                            aclose = getattr(async_iterator, "aclose", None)
                            if aclose is not None:
                                await aclose()

                return consume()
            raise TypeError("Invalid effect")

        return compose_error(body, runner.get_stack)

    def _register_effect(
        self, dispose: Any, children: list[Any], label: str | None = None
    ) -> EffectNode:
        self._disposables[dispose] = None
        node = EffectNode(label=label, dispose=dispose, children=children, keys=[dispose])
        self._effects[dispose] = node
        return node

    def _collect(self, disposables: list[Any], dispose: Any) -> None:
        self.leak(dispose)
        disposables.append(dispose)

    # -- abort signal / tasks ----------------------------------------------
    @property
    def signal(self) -> AbortSignal:
        if not self.is_live:
            return AbortSignal.abort()
        if self._controller is None:
            self._controller = AbortController()
        return self._controller.signal

    def task(self, callback: Callable[[], Any]) -> Awaitable[Any]:
        """在当前 fiber 上运行任务；卸载会等待所有任务结算后再清理 effect。"""
        self.assert_live()
        if self._tasks is None:
            self._tasks = OrderedSet()
        deferred = Deferred()
        self._tasks.add(deferred)

        def finish(value: Any = None, error: BaseException | None = None) -> None:
            self._tasks.discard(deferred) if self._tasks is not None else None
            if error is not None:
                deferred.reject(error)
            else:
                deferred.resolve(value)

        try:
            result = callback()
        except BaseException as error:
            finish(error=error)
            raise

        if is_thenable(result):
            async def watch() -> None:
                try:
                    value = await result
                except BaseException as error:  # noqa: BLE001
                    finish(error=error)
                else:
                    finish(value=value)

            handle = spawn(watch())
            if isinstance(handle, asyncio.Task):
                handle.add_done_callback(consume_failure)
        else:
            finish(value=result)
        return deferred

    # -- component execution ------------------------------------------------
    def _run_component(self, config: Any) -> Any:
        if self.runtime is None:
            return None
        callback = self.runtime.callback
        self._instance = None
        if is_constructor(callback):
            instance = _call_component(callback, self.ctx, config)
            self._instance = instance
            self._run_init_hooks(instance)
            init = get_symbol(instance, symbols.init, None)
            if init is None:
                candidate = getattr(instance, "init", None)
                if callable(candidate):
                    init = candidate
            return init() if callable(init) else None
        return _call_component(callback, self.ctx, config)

    def _run_init_hooks(self, instance: Any) -> None:
        seen: set[int] = set()

        def call_hook(hook: Any, from_class: bool) -> None:
            if id(hook) in seen:
                return
            seen.add(id(hook))
            metadata = get_symbol(hook, symbols.decorator, None)
            if isinstance(metadata, Mapping) and metadata.get("inject_hook") or from_class:
                hook(instance)
            else:
                hook()

        own = get_symbol(instance, symbols.initHooks, None)
        if own is None:
            own = getattr(instance, "init_hooks", None)
        if own:
            for hook in list(own):
                call_hook(hook, False)
        for cls in type(instance).__mro__:
            for member in vars(cls).values():
                func = (
                    member.__func__
                    if isinstance(member, (staticmethod, classmethod))
                    else member
                )
                if func is None or not callable(func):
                    continue
                hooks = get_symbol(func, symbols.initHooks, None)
                if not hooks:
                    continue
                for hook in list(hooks):
                    call_hook(hook, True)

    # -- callbacks ----------------------------------------------------------
    def _callback(
        self, callback: Callable[..., Any] | None, *args: Any
    ) -> None:
        if callback is None:
            return
        try:
            result = callback(*args)
        except BaseException as error:  # noqa: BLE001
            self._report_error(error)
            return
        if is_object(result) and is_thenable(result):
            async def watch() -> None:
                try:
                    await result
                except BaseException as error:  # noqa: BLE001
                    self._report_error(error)

            handle = spawn(watch())
            if isinstance(handle, asyncio.Task):
                handle.add_done_callback(consume_failure)

    def _report_error(self, error: Any) -> None:
        components = self.ctx[symbols.components]
        components._report_error(self, format_error(error))


# 为 Fiber 安装 EventEmitter 的 ``on`` 转发（对应官方 EventEmitter.mixin）
EventEmitter.mixin(Fiber, "_events", ["on"])

# 类型别名（Fiber.Snapshot / Fibre.Settled 的便捷访问）
Fiber.Snapshot = FiberSnapshot  # type: ignore[attr-defined]
Fiber.Options = dict  # type: ignore[attr-defined]
