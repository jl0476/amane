from pydantic import BaseModel, Field

from ...plugins.manager import PluginLoadFailure
from ...plugins.models import ExtensionDescriptor, PluginConfig, SourceDescriptor


class PluginConfigUpdate(BaseModel):
    enabled: bool | None = None
    config: dict[str, object] = Field(default_factory=dict)


class PluginResponse(BaseModel):
    """一个插件的管理面条目 (设计 §4.8): 源描述符可空 (纯扩展插件), 扩展描述符列表可空."""

    descriptor: SourceDescriptor | None = None
    extensions: list[ExtensionDescriptor] = Field(default_factory=list)
    config: PluginConfig
    config_schema: dict[str, object]
    path: str | None = None


class PluginListResponse(BaseModel):
    items: list[PluginResponse]
    failures: list[PluginLoadFailure] = Field(default_factory=list)
