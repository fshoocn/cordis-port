# cordis-port

[![PyPI](https://img.shields.io/pypi/v/cordis-port.svg)](https://pypi.org/project/cordis-port/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#安装)
[![CI](https://github.com/fshoocn/cordis-port/actions/workflows/ci.yml/badge.svg)](https://github.com/fshoocn/cordis-port/actions/workflows/ci.yml)

[cordis](https://github.com/cordiverse/cordis) 核心包（`packages/core`）的 **Python 移植**：
一套轻量的**插件化运行时**，提供依赖注入、事件总线与自动生命周期管理。

- 纯标准库实现，**零第三方依赖**
- 需要 **Python 3.12+**（使用了 PEP 695 泛型语法）
- 完整中文注释，各模块文件头可直接当作文档阅读
- 已标注 `py.typed`，mypy / pyright / Pylance 可直接获得类型提示

> **关键词**：插件框架 · 依赖注入容器 · IoC 容器 · 服务容器 · 事件总线 · 异步运行时 ·
> 依赖驱动的生命周期管理 · cordis 移植
> —— plugin framework, DI container, IoC container, service container, event bus,
> async runtime, cordis port

## 移植基线

本库对齐的上游版本如下，移植层的 API 语义均以该基线的 TypeScript 源码为准：

| 项目 | 值 |
| --- | --- |
| 上游仓库 | [cordiverse/cordis](https://github.com/cordiverse/cordis) |
| 目标包 | `packages/core`（npm 包名 `cordis`）；日志服务来自 `packages/logger`（`@cordisjs/logger`） |
| 分支 | `main` |
| 提交 | [`8dece7f6eaa8ee464ac62a2982476056f635cecf`](https://github.com/cordiverse/cordis/commit/8dece7f6eaa8ee464ac62a2982476056f635cecf)（短号 `8dece7f`） |
| 提交时间 | 2026-12-21 00:42:23 +0800 |
| 提交说明 | `perf(core): skip validation inertia for synchronous configs (#482)` |
| 上游版本号 | `4.0.0-rc.16` |
| 文档更新时间 | 2026-12-25 |

> 移植基线已逐文件校验：`packages/core/src` 的 9 个源文件按提交 SHA 从上游取回核对。
> 上游已将日志服务从 core 移出到 `@cordisjs/logger`（`std:logger`），本包仍以
> `logger.py` 作为配套模块同步移植该实现，便于开箱即用。
>
> 另保留两项 **Koishi 语义扩展**（上游 v4 尚无）：`inject` 可选依赖、
> `cascade`/`waterfall` 的 `next(x)` 跨拦截器传值。

> **移植侧对齐说明**：
> 1. 官方 JS 的 async 函数在首个 `await` 前同步执行，Python 协程要到 `await` 才启动，
>    因此 `_load` / `_unload` / `dispose_fiber` / `provide` 的销毁函数等关键路径改为
>    「调用点同步执行同步前缀」，异步生成器的关闭时序与官方一致；
> 2. 官方 `Set` 按插入顺序遍历，Python 内置 `set` 不保序，因此依赖集合、fiber 集合、
>    任务集合等改用保序的 `OrderedSet`，保证通知与卸载顺序与官方一致；
> 3. 官方 `Symbol` 作为属性键，Python 用 `_cordis_<name>` 属性槽 + 自定义
>    `__get_symbol__` 模拟；`[symbols.invoke]` 等符号键成员映射到 dunder 方法；
> 4. 官方 `Proxy` 用 `_TraceableProxy` / `_PropsProxy` 模拟；`Context` 的代理处理器
>    由 `__getattr__` / `__setattr__` / `__contains__` / `__getitem__` 分派到
>    `ServiceRegistry.handler_*`。

---

## 安装

### 在线安装

**方式一：从 PyPI 安装（推荐）**

```powershell
pip install cordis-port
```

**方式二：从 GitHub 直接安装**（始终取最新代码）

```powershell
pip install "git+https://github.com/fshoocn/cordis-port.git"
```

锁定到某个标签或提交：

```powershell
# 指定标签
pip install "git+https://github.com/fshoocn/cordis-port.git@v0.2.0"

# 指定提交
pip install "git+https://github.com/fshoocn/cordis-port.git@8fbc905"
```

两种方式导入名都是 `cordis_port`：

```python
from cordis_port import Context
```

### 本地安装

**方式一：克隆到项目内（推荐用于参与开发）**

```powershell
git clone https://github.com/fshoocn/cordis-port.git cordis_port
```

> **关键要求是包目录必须命名为 `cordis_port`**（否则 `import cordis_port` 无法生效）。
> 若克隆时未指定目录名，需手动重命名：

```powershell
git clone https://github.com/fshoocn/cordis-port.git
Rename-Item cordis-port cordis_port
```

之后在 `cordis_port/` 的**父目录**运行代码，即可 `import cordis_port`。

**方式二：从本地目录安装**

```powershell
# 可编辑模式：改动源码立即生效，适合开发
pip install -e path/to/cordis-port

# 普通安装
pip install path/to/cordis-port
```

**方式三：加入 `sys.path`**

```python
import sys
sys.path.insert(0, r"path/to/cordis-port-parent")   # 含 cordis_port/ 目录的那一级
from cordis_port import Context
```

**从源码构建（可选）**

```powershell
pip install build
python -m build          # 产物在 dist/
```

**自检**

```powershell
# 语法检查（在仓库根目录运行）
python -c "import ast, pathlib; [ast.parse(f.read_text(encoding='utf-8')) for f in pathlib.Path('.').glob('*.py')]; print('OK')"

# 导出表检查（在仓库的父目录运行）
python -c "import cordis_port; print(len(cordis_port.__all__), 'exports')"
```

> 本项目要求包目录名为 `cordis_port`，仓库根目录即为包目录。
> `pyproject.toml` 已通过 `package-dir` 映射处理了该布局，
> 因此 pip（无论从网络还是本地）安装时都能正确识别包名。

---

## 简介

核心思想：

> 应用由许多**组件**组成，组件之间不直接引用，而是通过**服务**与**事件**通信；
> 框架负责按依赖关系自动加载/卸载组件，并在组件退出时清理其产生的所有副作用。

### 核心概念

| 概念 | 类型 | 职责 |
| --- | --- | --- |
| **上下文** | `Context` | 组件看到的「全局门面」：`ctx.xxx` 访问服务，`ctx.use()` 加载子组件，`ctx.effect()` 注册副作用 |
| **纤程** | `Fiber` | 一次组件加载的生命周期载体：管理副作用、响应依赖变化、校验配置、隔离错误 |
| **服务** | `Service` | 可被其他组件依赖的能力单元（数据库连接、日志、配置……） |
| **组件** | 函数 / 类 / 带 `apply` 的对象 | 可被 `ctx.use()` 加载的插件单元，由 `ComponentRegistry` 管理 |
| **副作用** | effect | 组件产生的任何需要清理的东西（监听器、定时器、服务注册），随 fiber 卸载自动回收 |
| **事件** | `EventEmitter` | 类型化事件总线：`emit` / `emit_async` / `bail` / `bail_async` / `cascade` |

### 依赖驱动的状态流转

```mermaid
stateDiagram-v2
    [*] --> PENDING: ctx.use(...)
    PENDING --> VALIDATING: 依赖就绪，异步校验配置
    VALIDATING --> LOADING: 校验通过
    LOADING --> ACTIVE: 组件执行完成
    ACTIVE --> UPDATING: fiber.update() 被接受
    UPDATING --> ACTIVE: 更新完成
    ACTIVE --> UNLOADING: 依赖消失 / restart / dispose
    LOADING --> UNLOADING: 依赖变化 / dispose
    UPDATING --> UNLOADING: 依赖变化 / dispose
    UNLOADING --> PENDING: 依赖仍缺失
    UNLOADING --> LOADING: 重新加载
    UNLOADING --> FAILED: 加载/校验失败
    UNLOADING --> DISPOSED: fiber.dispose()
    PENDING --> DISPOSED: fiber.dispose()
    FAILED --> DISPOSED: fiber.dispose()
```

关键特性：**组件无需手动监听依赖变化**。当某个服务被注册，依赖它的组件自动激活；
当该服务被注销，依赖它的组件自动卸载。这一机制由 `Fiber` 的「纪元（epoch）」比对驱动。

---

## 快速开始

### 1. 最小组件

组件可以是**类**或**函数**。类组件会依次执行 `__init__(ctx, config)` → 初始化钩子 → `init()`：

```python
import asyncio
from cordis_port import Context, FiberState

class Greeter:
    def __init__(self, ctx, config):
        self.ctx = ctx
        self.config = config

    def init(self):
        print("greeter ready:", self.config)

async def main():
    ctx = Context()
    fiber = ctx.use(Greeter, {"hello": "world"})   # 返回 Fiber（可 await）
    await fiber                                    # 等待加载完成
    print(fiber.state == FiberState.ACTIVE)        # True
    print(fiber.snapshot.state)                    # FiberState.ACTIVE

asyncio.run(main())
```

> 类组件也可以实现 `__init_service__()`（对应官方 `[Service.init]` 符号）来返回
> 销毁函数或生成器；`init()` 是 Python 风格的兼容写法。

### 2. 定义服务

继承 `Service` 并声明 `provide`（服务名）；构造即注册：

```python
from cordis_port import Service

class Counter(Service):
    provide = "counter"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.n = 0

    def inc(self):
        self.n += 1
        return self.n
```

在其他组件中注册它，之后即可通过 `ctx.counter` 全局访问：

```python
class Provider:
    def __init__(self, ctx, config=None):
        self.ctx = ctx

    def init(self):
        Counter(self.ctx)          # 生命周期跟随当前 fiber

await ctx.use(Provider)
ctx.counter.inc()                  # 1
```

> 服务名在同一隔离层内必须唯一，重复注册会抛出 `RuntimeError`。
> 服务访问受 `inject` 约束：未声明依赖的组件访问 `ctx.counter` 会抛出
> `AttributeError: cannot get property "counter" without inject`；
> 根上下文（`ctx` 本身）与 `ctx.get()` 不受此限制。

### 3. 声明依赖

四种写法，推荐按需选择：

```python
# (a) 列表形式：只声明名字
class A:
    inject = ["counter"]

    def __init__(self, ctx, config=None):
        self.ctx = ctx

# (b) 字典形式：可携带依赖配置（写入拦截层供服务读取）
class B:
    inject = {"counter": {"opt": 1}}

    def __init__(self, ctx, config=None):
        self.ctx = ctx

# (c) 装饰器形式：依赖就绪后自动调用被装饰方法
from cordis_port import Inject

class C(Service):
    provide = "consumer"

    @Inject("counter")
    def use_counter(self):
        print(self.ctx.counter.n)      # 依赖就绪后被调用
        return lambda: print("bye")    # 返回值可作为清理函数

# (d) 可选依赖（Koishi 形态）：required 阻塞加载，optional 不阻塞
class D:
    inject = {"required": ["counter"], "optional": ["comm"]}

    def __init__(self, ctx, config=None):
        self.comm = ctx.comm           # comm 缺席时为 None，不报错
```

必需依赖满足前 fiber 停留在 `PENDING`；服务出现后自动切换为 `ACTIVE`。
**可选依赖**（`optional`）不进入必需依赖映射：缺席不阻塞加载，访问返回 `None`；
出现/消失只经 `internal/service` 事件通知，不触发重载——适合「可增强、不阻塞」
的软依赖。`fiber.optional_inject` 可查看当前声明的可选依赖名。

> **关于 `@Inject` 方法装饰器**（与上游设计一致）
>
> 装饰器会发现宿主实例上的 `Tracker.property` 来决定把注入的上下文绑定到哪个属性。
> `Service` 基类会自动安装 `Tracker(property="ctx", associate=服务名)`，因此**推荐用于
> `Service` 子类**：方法体内的 `self.ctx` 会被替换为「声明了该依赖的子插件上下文」，
> 从而可以直接访问依赖。
>
> 只有通过 `ctx.use(ServiceClass)` 加载的服务类会进入插件 Fiber 的 hook 扫描；
> 在其他插件中直接执行 `ServiceClass(ctx)` 不会自动扫描并执行其 `@Inject` 方法。
>
> 普通插件类没有 Tracker，`property` 为空，此时方法虽仍会在依赖就绪后被调用，
> 但 `self.ctx` 不会被替换（与上游 `property ? withProps(this, ...) : this` 的分支一致）。
> 因此这类插件请改用 (a) / (b) 两种声明方式。
>
> **行为细节**：
> 1. 被装饰方法的**返回值会被当作 effect 处理** —— 返回可调用对象即注册为清理函数，
>    在依赖卸载时被调用；
> 2. 方法调用经「内部子插件」异步加载，相对父插件存在一个延迟；若需等待其执行完毕，
>    可在加载后 `await asyncio.sleep(0)` 让出一轮事件循环；该子插件出错时，错误记录在
>    内部 Fiber 中，宿主 Fiber 仍可能保持 `ACTIVE`，应同时检查内部 Fiber 状态；
> 3. `@Inject` 方法是持续依赖监听，不是只执行一次的初始化器；依赖服务重载时可能再次调用。
>    有副作用的逻辑应保持幂等，或返回对应的清理函数；
> 4. `Service` hook 和服务方法中的 `self` 都可能是用于临时追踪的代理。
>    `isinstance()`、`self.__class__` 和 `self.__dict__` 可用，但 `type(self) is SomeClass`、
>    `self is original`、`id(self)` 不应作为身份判断；也不要长期保存该代理用于序列化或 pickle。

### 4. 事件

核心提供 `EventEmitter`（`ctx[Context.events]` 是全局事件宿主）。`Context` 上仍保留
已弃用的全局事件方法（`ctx.on` / `once` / `emit` / `parallel` / `bail` / `serial` /
`waterfall`），它们转发到 `ctx[Context.events]`。

推荐使用 `EventEmitter` 服务：

```python
from cordis_port import EventEmitter, EventOptions, Service

class Ticker(Service):
    def __init__(self, ctx, config=None):
        super().__init__(ctx, "ticker")
        self.events = EventEmitter(ctx, config)   # config 可含 label / register

    def tick(self, value):
        self.events.emit("tick", value)

# 把 EventEmitter 的方法挂到宿主类上（只暴露指定的方法）
EventEmitter.mixin(Ticker, "events", ["on"])
```

五种派发模式：

```python
# emit：同步通知所有监听器；同步异常汇总为 EventDispatchError
events.on("greet", lambda name: print("hi", name))
events.emit("greet", "world")

# emit_async（别名 emitAsync）：并发等待所有监听器，失败汇总为 EventDispatchError
await events.emit_async("greet", "world")

# bail：同步依次调用，遇到第一个非 None 返回值即返回
events.on("pick", lambda: None)
events.on("pick", lambda: "first")
print(events.bail("pick"))            # "first"

# bail_async（别名 bailAsync）：异步依次调用
print(await events.bail_async("pick"))  # "first"

# cascade：链式传递，最后一个实参是链条末端 inner，监听器收到 next 回调
events.on("calc", lambda value, next: next() + 1)
print(events.cascade("calc", 41, lambda: 0))   # 42

# 已弃用别名：parallel → emit_async，serial → bail_async，waterfall → cascade
```

`cascade` 的值传递语义（对齐 cordis/Koishi）：`next(x)` 的参数覆盖传给后续监听器的
首个实参（不传则沿用）；`next()` 的**返回值**是剩余链条的结果（含末尾 `inner` 的
返回值），监听器可后处理再向上传播。`inner` 始终无参调用。`next()` 重复调用会抛
`RuntimeError("next() called multiple times")`。

其它要点：

```python
dispose = events.on("evt", handler)   # 返回注销函数（随所在 fiber 卸载自动注销）
dispose()

events.once("evt", handler)           # 只触发一次

events.on("evt", handler, EventOptions(prepend=True))   # 插到最前面
events.on("evt", handler, {"prepend": True})            # 字典形式
events.on("evt", handler, {"global": True})             # 跳过隔离过滤
```

> 上游已移除 `EventOptions` 的布尔简写（`ctx.on(name, fn, True)`）；本移植对布尔值
> 抛出 `TypeError`，请改用 `EventOptions(prepend=True)`。
>
> 监听器注册在 `ctx.fiber.effect` 中，**插件卸载时自动注销**，无需手动管理。
> `EventEmitter` 的 `register` 选项可自定义注册流程（例如回放历史事件），
> `EventEmitterOptions(label=..., register=...)` 对应官方 `EventEmitter.Options`。

### 5. 隔离与拦截

`isolate` 让同名服务在不同分支互不干扰（实现「多实例」）；`intercept` 为服务叠加配置：

```python
# 隔离：两个分支的 "db" 是两个不同的服务
a_ctx = ctx.isolate("db")
b_ctx = ctx.isolate("db")
a_ctx[Context.isolate]["db"] is not b_ctx[Context.isolate]["db"]   # True

# 拦截：让服务读到本分支专属的配置
class CfgService(Service):
    provide = "cfgsvc"

    def load(self):
        cfg = self.__resolve_intercept__() or {}
        return cfg.get("mode", "default")

fast_ctx = ctx.isolate("cfgsvc").intercept("cfgsvc", {"mode": "fast"})
svc = CfgService(fast_ctx)
svc.load()        # "fast"
```

`Service.__resolve_intercept__()` 的合并顺序：声明该依赖的 fiber 在 `inject` 中写下的
元数据（经 `locate` 找到）→ 上下文拦截层（越内层优先级越高）。子类可重写
`__merge_intercept__(*values)` 自定义合并逻辑（对应官方 `[Service.mergeIntercept]`）。

### 6. 配置校验

给组件声明 `Config`（标准 Schema），每次加载（含重载与 `update()`）都会自动校验并转换。
Python 中可用字典 `{"~standard": {"validate": fn}}`，或直接提供带 `validate` 方法的对象：

```python
class Schema:
    def validate(self, value):
        if not isinstance(value, dict) or "port" not in value:
            return {"issues": [{"message": "port is required", "path": ["port"]}]}
        try:
            port = int(value["port"])
        except (TypeError, ValueError):
            return {"issues": [{"message": "port must be an integer", "path": ["port"]}]}
        return {"value": {"port": port}}

class Server:
    Config = Schema()

    def __init__(self, ctx, config):
        self.ctx = ctx
        self.config = config

fiber = ctx.use(Server, {"port": "8080"})
await fiber
print(fiber.config)                     # {'port': '8080'}（保留原始配置）
```

`fiber.config` 始终保留**原始配置**；校验转换后的**生效配置**传给组件
（`Server.__init__` 的 `config` 参数，即 `{'port': 8080}`），`fiber.on("update", ...)`
监听器收到的也是生效配置。

校验失败时：`await fiber` 抛出 `ValidationError`，fiber 进入 `FAILED`，
可用 `update()` 修正后自动恢复。`fiber.update(config)` 返回可等待对象，校验失败时
`await fiber.update(...)` 抛出 `ValidationError`，插件保持原配置继续运行：

```python
bad = ctx.use(Server, {"port": "x"})
try:
    await bad
except ValidationError as e:
    print(e)      # invalid config:
                  #   - port must be an integer (at port)

print(bad.state)                         # FiberState.FAILED
await bad.update({"port": "9090"})       # 修正 -> ACTIVE
```

并发提交的 `update()` 会并发校验：**最后一个通过校验的更新生效**，较早的待处理更新以
`UpdateSupersededError` 拒绝。校验可为异步（`validate` 返回可等待对象）；异步校验期间
fiber 处于 `VALIDATING`（更新时为 `UPDATING`），可通过 `fiber.snapshot.inertia` 观察。
`ctx.use(component, config, options)` 的 `options` 支持：

| 选项 | 说明 |
| --- | --- |
| `getStack` | 返回外层调用栈帧列表的函数（用于长栈） |
| `config` | 自定义校验器 `(fiber, raw, validate)` 或 `(raw, validate)` |
| `commit` | 更新被接受时同步调用 `(fiber, config)` 或 `(config)` |
| `dispose` | fiber 销毁时调用 `(fiber)` 或 `()` |

### 7. 生命周期与清理

```python
class Lifecycle:
    def __init__(self, ctx, config=None):
        self.ctx = ctx

    def init(self):
        self.ctx.on("tick", lambda: None)                 # 自动随 fiber 清理

fiber = ctx.use(Lifecycle)
await fiber
print(len(fiber.get_effects()))    # 1

await fiber.dispose()              # 卸载：注销事件、执行清理
print(fiber.state)                 # FiberState.DISPOSED
```

在 `init()`（或 `__init_service__()`）中返回销毁函数，可实现自定义清理：

```python
def init(self):
    self.conn = open_connection()
    return self.conn.close          # fiber 卸载时调用
```

`ctx.effect(setup, label=None)` 支持多种形态：

```python
ctx.effect(lambda: cleanup)                       # 返回销毁函数
ctx.effect(lambda: [cleanup1, cleanup2])          # 返回销毁函数列表

def setup():                                      # 生成器：逐个 yield 销毁函数（LIFO）
    yield cleanup1
    yield cleanup2

ctx.effect(setup)
ctx.effect(async_setup)                           # 异步 setup：可等待得到销毁函数
ctx.effect(async_generator_setup)                 # 异步生成器：逐个 yield 销毁函数
```

- 销毁函数按 **LIFO** 顺序执行；异步销毁函数会被依次等待；
- 多个清理错误折叠为 `SuppressedError`（`.error` 为最后错误，`.suppressed` 为先前累积）；
- 组件返回/产出的 effect 会挂到 `apply` 节点下，卸载时与组件内直接注册的 effect
  并发清理（`fiber.get_effects()` 可查看 effect 树）；
- `fiber.leak(dispose)` 可把某个 effect 的销毁句柄从自动销毁中摘除（调用方自行负责）；
- `fiber.task(callback)` 注册的任务会推迟 fiber 卸载（先等任务结算，再执行清理）；
- `fiber.signal` 在 fiber 开始卸载时触发 `aborted`，可注册中止监听器。

```python
fiber = ctx.use(MyComponent)
await fiber
signal = fiber.signal
signal.add_listener(lambda: print("aborting"))
task = fiber.task(async_work)      # 卸载会等待 task 结算
await fiber.dispose()
```

### 8. 日志

上游已将日志服务移出 core 到 `@cordisjs/logger`，本包以 `logger.py` 配套移植，
服务名为 `std:logger`（通过 `ctx.std.logger` 或 `ctx['std:logger']` 访问）：

```python
from cordis_port import LoggerService

ctx = Context()
await ctx.use(LoggerService)

ctx.std.logger.info("hello %s, n=%d", "world", 7)     # printf 风格占位符
ctx.std.logger.warn("careful")
ctx.std.logger.error(exception)                       # 自动展开异常链

# 自定义导出器：过滤级别 + 自定义输出
def export(msg):
    print(f"[{msg.type}] {msg.name}: {msg.args}")

ctx.std.logger.exporter({"colors": False, "levels": {"default": 2}, "export": export})

# 内置环形缓冲区（默认上限 1000 条）
ctx.std.logger.bufferSize = 500
print(ctx.std.logger.buffer[-1].name)
```

- `%o` 输出 JSON（处理循环引用）、`%C` 输出按日志名着色的文本；
- 日志名默认取调用方 fiber 名（下划线/驼峰转连字符），可用 `ctx.intercept("std:logger", {"name": ...})` 覆盖；
- 导出器失败被隔离：单个导出器抛错不影响其它导出器，连续失败只上报一次；
- 日志参数中的异常链（`__cause__` / `EventDispatchError` / `SuppressedError`）会被展开；
- 组件注册表上报的错误（`ctx[Context.components].on("error", ...)`）会自动写入同一隔离域的日志服务。

---

## API 速查

### Context（`ctx`）

| 成员 | 说明 |
| --- | --- |
| `ctx.use(component, config=None, options=None)` | 加载组件，返回可 `await` 的 `Fiber` |
| `ctx.inject(deps, callback)` | 依赖就绪时运行 `callback` 的简写 |
| `ctx.plugin(component, config=None, options=None)` | 已弃用：改用 `use` |
| `ctx.provide(name, value=None, check=None)` | 注册服务，返回注销函数 |
| `ctx.get(name) / ctx.set(name, value)` | 按名字读写服务（`get` 不要求 `inject`） |
| `ctx.effect(setup, label=None)` | 创建副作用（fiber 卸载时自动清理） |
| `ctx.isolate(name, label=None) / ctx.intercept(name, cfg)` | 返回新的隔离/拦截上下文 |
| `ctx.extend(meta=None)` | 派生上下文（`meta` 可含普通属性与符号键） |
| `ctx.on / once / emit / parallel / bail / serial / waterfall` | 已弃用的全局事件方法（转发到 `ctx[Context.events]`） |
| `ctx[Context.root]` | 根上下文 |
| `ctx[Context.isolate] / ctx[Context.intercept]` | 隔离键 / 拦截配置映射（原型链字典） |
| `ctx[Context.events]` | 全局 `EventEmitter` |
| `ctx[Context.services]` | `ServiceRegistry`（`accessor` / `namespace` / `mixin` / `notify` / `on`） |
| `ctx[Context.components]` | `ComponentRegistry`（`use` / `inject` / `replace` / `get` / `on`） |
| `ctx.std` | 命名空间代理：`ctx.std.logger` 即 `ctx['std:logger']` |
| `ctx.fiber / ctx.parent` | 当前 fiber / 父上下文 |

> 符号键在类上访问：`Context.root`、`Context.filter`、`Context.isolate`、`Context.intercept`、
> `Context.events`、`Context.services`、`Context.components`；同时提供 `root_key` 等
> snake_case 别名。`Context.is_(value)` 判断对象是否为上下文（官方名 `is` 是 Python
> 关键字，可用 `getattr(Context, "is")(value)` 访问）。

### Fiber

| 成员 | 说明 |
| --- | --- |
| `await fiber` / `fiber.then(on_fulfilled, on_rejected)` | 等待加载/卸载完成；`then` 可处理成功/失败 |
| `await fiber.settle()` | 等待惯性阶段结束并返回 `FiberSnapshot` |
| `fiber.snapshot` | 当前状态快照：`state` / `missing` / `value` / `reason` / `inertia` |
| `fiber.state` | `PENDING` / `VALIDATING` / `LOADING` / `ACTIVE` / `UPDATING` / `UNLOADING` / `FAILED` / `DISPOSED` |
| `fiber.is_live / is_ready / is_disposed` | 生命周期判定 |
| `fiber.dispose()` | 卸载（返回可等待对象） |
| `fiber.restart()` | 重载（已销毁时抛 `FiberError("DISPOSED")`） |
| `fiber.update(config)` | 提交配置更新（返回可等待对象；失败抛 `ValidationError` / `UpdateSupersededError`） |
| `fiber.set_inject(inject)` | 更新依赖声明（别名 `setInject`） |
| `fiber.effect(setup, label=None)` | 注册副作用，返回可调用/可等待的 `EffectWrapper` |
| `fiber.leak(dispose)` / `fiber.get_effects()` | 摘除 effect / 查看 effect 诊断树 |
| `fiber.task(callback)` | 注册任务（卸载会等待其结算） |
| `fiber.signal` | 卸载中止信号（`aborted` / `add_listener`） |
| `fiber.on("update", listener)` | 监听配置更新（`listener(config, next)`） |
| `fiber.id / name / config / inject / optional_inject / inertia / runtime / ctx / parent` | 元信息 |

`FiberError` 的 `code`：`NOT_LIVE`（非 live 状态注册 effect/task）、`DISPOSED`（已销毁）、
`PENDING`（依赖缺失，`missing` 列出缺失服务）。`FiberError.is_(error)` /
`UpdateSupersededError.is_(error)` 可用于类型判断（官方名 `is` 可用 `getattr` 访问）。

### Service

| 成员 | 说明 |
| --- | --- |
| `provide = "name"` 或 `super().__init__(ctx, "name")` | 服务名；构造即注册 |
| `__invoke__(...)` | 可调用服务（对应 `[Service.invoke]`） |
| `__filter__(ctx)` | 事件隔离过滤（对应 `[Service.filter]`） |
| `__extend__(props)` | 派生服务视图（对应 `[Service.extend]`） |
| `__merge_intercept__(*values)` | 自定义拦截配置合并（对应 `[Service.mergeIntercept]`） |
| `__resolve_intercept__()` | 解析当前生效配置（对应 `[Service.resolveIntercept]`） |
| `__check__()` | 服务可用性检查（对应 `[Service.check]`） |
| `__init_service__()` | 服务初始化（对应 `[Service.init]`，可返回/产出销毁函数） |

### ServiceRegistry（`ctx[Context.services]`）

| 成员 | 说明 |
| --- | --- |
| `provide(name, value=None, check=None)` | 注册服务（随 fiber 卸载自动注销） |
| `get(name) / set(name, value)` | 读取（不要求 inject）/ 修改服务值 |
| `notify(names, filter=None)` | 重新评估依赖并广播 `service` 事件 |
| `accessor(name, {get, set})` | 注册计算属性 |
| `namespace(name)` | 把 `name:key` 服务暴露为 `ctx[name][key]` |
| `mixin(source, names_or_mapping)` | 把服务成员以别名暴露到上下文 |
| `on("service" / "get" / "set", listener)` | 监听服务事件（`get`/`set` 为瀑布） |

### ComponentRegistry（`ctx[Context.components]`）

| 成员 | 说明 |
| --- | --- |
| `use(component, config=None, options=None)` | 加载组件，返回 `Fiber` |
| `inject(deps, callback)` | 依赖就绪时运行 `callback` |
| `plugin(component, config=None, options=None)` | 已弃用：改用 `use` |
| `replace(old_component, new_component)` | 原位替换组件实现，返回被重新绑定的 fiber 列表 |
| `get(component) / has(component)` | 查询组件运行时 |
| `keys() / values() / entries() / for_each(fn)` | 遍历已注册组件 |
| `on("fiber" / "replace" / "status" / "error", listener)` | 监听组件事件 |

### EventEmitter

| 成员 | 说明 |
| --- | --- |
| `emit(*args)` | 同步派发；同步异常汇总为 `EventDispatchError` |
| `emit_async(*args)` / `emitAsync` | 并发派发；失败汇总为 `EventDispatchError` |
| `bail(*args)` | 同步依次调用，返回第一个非 `None` 结果 |
| `bail_async(*args)` / `bailAsync` | 异步依次调用，返回第一个非 `None` 结果 |
| `cascade(*args)` | 链式派发（最后一个实参为 `inner`） |
| `on(name, listener, options=None)` / `once(...)` | 注册监听器，返回注销函数 |
| `parallel / serial / waterfall` | 已弃用别名：`emit_async` / `bail_async` / `cascade` |
| `EventEmitter.mixin(proto, property, methods)` | 把方法转发到宿主上的 emitter 字段 |

事件名可为字符串或符号（`_Symbol`）；`EventOptions(prepend=False, global_=False)` 控制
顺序与隔离过滤；`EventEmitterOptions(label=None, register=None)` 控制标签与注册流程。

### Logger

| 成员 | 说明 |
| --- | --- |
| `LoggerService` | 注册为 `std:logger` 的可调用服务 |
| `ctx.std.logger(name=None)` | 创建 `Logger`（默认取调用方 fiber 名） |
| `logger.error / warn / info / debug` | 记录日志（支持 `%s` / `%d` / `%f` / `%o` / `%C` 等占位符） |
| `logger.exporter(exporter)` | 注册导出器（随 fiber 卸载自动注销） |
| `logger.buffer / bufferSize` | 内置环形缓冲区 |
| `Logger.format(exporter, message)` | 格式化消息 |
| `Logger.color / Logger.code` | ANSI 着色工具 |
| `expand_error(error)` | 展开异常链（cause / 聚合异常 / `SuppressedError`） |

### 命名约定

导入名为 `cordis_port`，与发布名 `cordis-port` 对应：

```python
from cordis_port import Context, Service, Inject
```

包内同时导出两套 API 名字，指向同一对象：

```python
from cordis_port import is_context, isContext     # 二者相同
from cordis_port import resolve_inject, resolveInject
```

`snake_case` 为 Python 风格（代码内部与文档统一使用），`camelCase` 与官方
TypeScript API 对齐，便于对照上游文档。

---

## 模块结构

模块文件平铺在包内，各文件顶部有详细中文说明，可直接当作模块文档阅读：

| 文件 | 内容 |
| --- | --- |
| `context.py` | 插件门面 `Context`：符号宿主、`extend` / `isolate` / `intercept`、`std` 命名空间 |
| `fiber.py` | `Fiber`：生命周期状态机、配置校验、副作用引擎、任务与中止信号 |
| `reflect.py` | `ServiceRegistry`：服务仓库、属性访问路由、`locate`、`accessor` / `namespace` / `mixin` |
| `component.py` | `ComponentRegistry`、`Component`、`@Inject`、`resolve_inject`、`replace` |
| `events.py` | `EventEmitter`：五种派发模式、`mixin`、`forward_internal` |
| `logger.py` | `LoggerService` / `Logger`（上游 `@cordisjs/logger` 的配套移植） |
| `service.py` | `Service` 基类与协议映射、拦截配置解析 |
| `utils.py` | 基础设施：符号、原型链、追踪代理、`ValidationError`、`SuppressedError`、异步调度 |
| `__init__.py` | 统一导出（含 camelCase 别名） |

---

## 与官方实现的差异

移植过程中为适配 Python 语言特性做了以下调整，行为语义保持一致：

| 官方（TypeScript） | 本移植（Python） |
| --- | --- |
| `Context` 构造返回 `Proxy` | `__getattr__` / `__setattr__` / `__contains__` / `__getitem__` 分派到 `ServiceRegistry.handler_*` |
| `Symbol` 作为属性键 | 统一存为 `_cordis_<name>` 属性槽；自定义 `__get_symbol__` 的对象可自行处理 |
| `[symbols.invoke]` 等符号键成员 | 映射到 dunder 方法（`__invoke__` / `__filter__` / `__extend__` / `__merge_intercept__` / `__resolve_intercept__` / `__check__` / `__init_service__`） |
| 原型链（`Object.create`） | `__proto__` 链接 + `ProtoDict`（读沿链回退、写只落本层） |
| `Proxy` 实现的追踪代理 | `_TraceableProxy` / `_PropsProxy` |
| `Set` 插入顺序 | `OrderedSet`（依赖集合、fiber 集合、任务集合） |
| Promise 调度 | asyncio；事件循环缺席时由临时循环同步「跑到底」，保持同步 API 可用 |
| `AggregateError` | `EventDispatchError`（`emit` / `emit_async` 失败时抛出） |
| `SuppressedError` | `utils.SuppressedError`（清理阶段错误折叠） |
| TC39 装饰器 | 普通装饰器 `@Inject(...)` |
| 日志服务在 `@cordisjs/logger` | 配套模块 `logger.py`（服务名同为 `std:logger`） |
| `waterfall` / `cascade` 的 `next()` | 额外支持 `next(x)` 覆盖首个实参（Koishi 语义扩展） |
| `inject` 仅必需依赖 | 额外支持 `{"required": [...], "optional": [...]}`（Koishi 语义扩展） |

---

## 参考

- 上游项目：[cordiverse/cordis](https://github.com/cordiverse/cordis)
- 移植基线提交：[`8dece7f`](https://github.com/cordiverse/cordis/commit/8dece7f6eaa8ee464ac62a2982476056f635cecf)（分支 `main`，2026-12-21）
- 对照文件：上游 `packages/core/src/*.ts` 与本包中的同名模块一一对应；`logger.py` 对应 `packages/logger/src/index.ts`

### 如何对照上游源码

```powershell
# 拉取移植基线的上游源码
git clone --depth 1 --branch main https://github.com/cordiverse/cordis.git
git -C cordis fetch --depth 1 origin 8dece7f6eaa8ee464ac62a2982476056f635cecf
git -C cordis checkout 8dece7f6eaa8ee464ac62a2982476056f635cecf

# 源码位于 cordis/packages/core/src/ 与 cordis/packages/logger/src/
```

本地源码与上游模块的对应关系：

| 本包 | 上游 |
| --- | --- |
| `context.py` | `packages/core/src/context.ts` |
| `fiber.py` | `packages/core/src/fiber.ts` |
| `reflect.py` | `packages/core/src/reflect.ts` |
| `component.py` | `packages/core/src/component.ts` |
| `events.py` | `packages/core/src/events.ts` |
| `service.py` | `packages/core/src/service.ts` |
| `utils.py` | `packages/core/src/utils.ts` |
| `logger.py` | `packages/logger/src/index.ts` |
| `__init__.py` | `packages/core/src/index.ts` |

---

## 许可证

本项目采用 [MIT License](LICENSE)。

作为 cordis 的衍生作品，LICENSE 中同时保留了上游的版权声明
（`Copyright (c) 2021-present Shigma`），符合上游 MIT 条款的要求。

---

## 贡献

欢迎提交 Issue 与 Pull Request。开始之前请留意：

- **Bug 报告**：请附最小复现代码与完整 traceback（含 `Outer stack` 段落，它包含长栈信息）
- **功能建议**：本库为上游移植，涉及 API 语义的改动会优先与上游保持一致
- **安全漏洞**：请勿通过公开 Issue 报告，参见 [SECURITY.md](SECURITY.md)
- **提交前自检**：CI 会在 Python 3.12 / 3.13 / 3.14 上执行语法检查、导入检查与冒烟测试，
  本地可用 README「安装」一节的自检命令预先验证

```powershell
# 本地等价于 CI 的快速检查（在仓库根目录）
python -c "import ast, pathlib; [ast.parse(f.read_text(encoding='utf-8')) for f in pathlib.Path('.').glob('*.py')]; print('语法 OK')"
cd ..; python -c "import cordis_port; print(len(cordis_port.__all__), 'exports')"
```

---

## 发布到 PyPI（维护者）

仓库已配置自动发布工作流（`.github/workflows/publish.yml`），
推送标签即会自动构建并发布，**无需在仓库中保存任何密钥**（使用 PyPI 可信发布）。

> 本项目发布名为 **`cordis-port`**，导入名为 **`cordis_port`**（连字符不能作导入名，
> 下划线是 Python 打包的标准映射）。
>
> 导入名与上游 TS 包名（`cordis`）不同，但**类名、方法名、服务名均保持一致**，
> 对照上游文档时只需注意导入路径的差异。

### 发布新版本

```powershell
# 1. 修改 pyproject.toml 中的 version
# 2. 提交
git add pyproject.toml
git commit -m "chore: 发布 v0.2.0"

# 3. 打标签并推送（工作流会校验标签与版本号是否一致）
git tag v0.2.0
git push origin main --tags
```

推送后工作流会依次执行：构建 → 元数据检查 → 冒烟测试 → 发布 PyPI → 创建 GitHub Release。

### 手动触发

在 Actions 页面手动运行 `Publish` 工作流只会**构建并上传产物**，不会发布到 PyPI
（`publish` 任务仅在推送标签时执行），可用于验证构建是否正常。
