"""已弃用的兼容模块：上游已将 ``registry.ts`` 重命名为 ``component.ts``（#461）。

保留本模块仅为兼容旧导入路径，请改用 :mod:`cordis_port.component`。
"""

from __future__ import annotations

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

# 旧名称
RegistryService = ComponentRegistry
PluginBase = Component

__all__ = [
    "Component",
    "ComponentRegistry",
    "ComponentRuntime",
    "Inject",
    "InjectMap",
    "InjectSpec",
    "PluginBase",
    "PluginCallback",
    "PluginConfig",
    "PluginLike",
    "PluginRuntime",
    "RegistryService",
    "Runtime",
    "is_applicable",
    "resolve_inject",
]
