# 媒体服务器入库 Webhook 与媒体库刷新 设计

> 日期: 2026-12-09 · 状态: 待审核
> 来源: MDC-NG v1.40.0 对照调研 (`.research/mdc/v140/README.md`)。Amane 已有推送侧 (`handlers/actor_push.py`), 本设计补触发侧。

## 1. 目标

1. Emby / Jellyfin 侧新影片入库时, 自动补齐关联演员资料并推送到媒体服务器。
2. Amane 整理任务成功后, 可选触发媒体服务器媒体库刷新。

非目标: 不刮影片元数据 (影片刮削仍由文件 / 手动 / RSS 驱动); 不推送影片条目到媒体服务器 (影片经 NFO/图片落盘交付); 不做定时轮询。

## 2. 现状事实 (设计依据)

- 媒体服务器客户端 `src/amane/media_server.py`: `MediaServerClient` 只有人物读取/写回/主图上传; 无条目读取、无媒体库刷新。
- 推送 handler `src/amane/handlers/actor_push.py`: `ActorPushPayload(actor_ids, force)`, `force=False` 即补空语义; 媒体服务器未配置时任务失败返回。
- 演员刮削链: `ScrapeHandler._actor_scrape_followups` (`handlers/scrape.py`) 对 `Actor.raw` 为空的演员发 `ACTOR_SCRAPE` 后继 (priority=-1); `ActorScrapeHandler` 刮削成功后按 `actor_scraping.auto_push` 链 `ACTOR_PUSH`。
- 任务系统: 后继任务只经 `TaskResult.followups` (`handlers/protocol.py::FollowupTask`), 父完成与子创建同事务, `UNIQUE(parent_task_id, key)` 幂等; 活跃去重走 `db/repos/tasks.py::_EXCLUSIVE_FIELDS` (payload 整数键, 同键 queued/running 复用行)。**本设计将其扩展为整数或字符串键** (见 §5)。
- Webhook: `api/routes/webhooks.py` 已有 `POST /api/webhooks/clouddrive` (204, service 缺失也 204); 全局鉴权在 `api/middleware.py::TokenAuthMiddleware`, 豁免名单 `_TOKEN_EXEMPT = {"/api/health", "/api/agent-guide"}`。
- 番号解析: `parsing/file_info.py::parse_file_info` (路径) / `extract_number` (自由文本); 元数据按番号大小写不敏感查 `db/repos/metadata.py::get_metadata_by_number`; `Metadata.actors` 是 FacetRule 后的规范名, `get_actors_by_names` 对应 `Actor` 行 (facet 同步在 `upsert_metadata` 时已建行)。
- 配置: `MediaServerConfig` (`config/manager.py`) `enabled = url && api_key`; `HotSettings.extra=forbid`, 配置改动需 `just generate` 重新生成 TS client。

## 3. 配置 (`MediaServerConfig` 新增)

| 字段 | 类型/默认 | 语义 |
|---|---|---|
| `webhook_token` | `str \| None`, 归一同 `api_key` | 入库 webhook 专用密钥; **空 = 端点整体不可达 (404)**。与全局 API token 相互独立 |
| `refresh_after_organize` | `bool = False` | 整理任务成功后是否触发媒体库刷新 |

`enabled` 属性语义不变 (仍只看 `url && api_key`); ingest / refresh 任务执行时仍要求 `enabled`。

## 4. 入站端点 `POST /api/webhooks/emby`

位置: `api/routes/webhooks.py` (与 clouddrive 同 router)。

- **鉴权**: 该路径加入 `_TOKEN_EXEMPT` (媒体服务器 webhook 无法携带 Amane 的 Bearer; 豁免须显式登记并有注释)。端点内自校验专用密钥: `X-Amane-Webhook-Token` 头或 `?token=` 查询参数, `hmac.compare_digest` 比对 `webhook_token`。
- **响应矩阵**:
  | 条件 | 响应 |
  |---|---|
  | `webhook_token` 未配置 | `404` (不可区分「未启用」与「路径不存在」) |
  | 密钥不匹配 / 缺失 | `401` |
  | `Event` 属触发集且负载可用 | `202` + `{"task_id": <id>}` |
  | 其它事件 / 无 `Event` / `Item` 缺 `Id` | `204` (忽略 + Warn 日志; 不给非 2xx, 避免媒体服务器重试风暴) |
  | 请求体非合法 JSON | `422` (FastAPI 默认) |
- **事件集**: `library.new`、`item.add` (大小写不敏感)。负载模型 `EmbyWebhookRequest`: `Event: str = ""`, `Item: EmbyWebhookItem | None`; `EmbyWebhookItem` 取 `Id` (str)、`Path` (str)、`Name` (str)、`Type` (str), 其余字段忽略 (`extra="ignore"`)。
- 端点只做鉴权与解析, 随后 `repo.create_task(TaskType.MEDIA_SERVER_INGEST, EmbyIngestPayload(...))`, 不做任何网络调用。

## 5. `MEDIA_SERVER_INGEST` 任务

- payload: `EmbyIngestPayload(item_id: str, path: str = "")`。
- 去重: `_EXCLUSIVE_FIELDS[TaskType.MEDIA_SERVER_INGEST] = "item_id"` — 同条目的重复事件在 queued/running 期间复用同一行。现有机制只认整数键 (`tasks.py::_exclusive_value` 非 int 返回 None, `_active_exclusive_ids` 只匹配 `json_type == "integer"`), **须扩展为双类型**: `_exclusive_value` 放宽到 `int | str` (bool 仍排除), `_active_exclusive_ids` 的 `json_type` 过滤放宽到 `("integer", "text")`; `ACTOR_SCRAPE` 的整数口径不变。
- 注册: `TaskType` 枚举加 `MEDIA_SERVER_INGEST`; `app/runtime.py::build_handlers` 注册 handler。
- handler (`handlers/emby_ingest.py`, `EmbyIngestHandler`):

  1. `media_server.enabled` 为假 → `TaskResult(success=False, error=...)` (与 actor_push 口径一致)。
  2. `client.get_items([item_id])` 取条目; 传输 / 认证错误 (`MediaServerError`) → 任务失败; 响应中无该条目 (已删除) 或 `Type` 不在 `{Movie, Episode}` → 记 Warn, 结果计 `skipped_item`, 成功结束。
  3. 番号: `path` (payload 优先, 其次条目 `Path`; 两者皆空直接落到 Name 分支) 经 `parse_file_info(...).number`; 未命中再用条目 `Name` 经 `extract_number`。仍无 → 计 `skipped_number`, 成功结束。
  4. `repo.get_metadata_by_number(number)`; 无 → 计 `skipped_metadata`, 成功结束 (webhook 不触发影片刮削)。
  5. `repo.get_actors_by_names(metadata.actors)` (`db/repos/facets.py`) 得演员行。
  6. 后继 (经 `TaskResult.followups`, priority=-1; 后继入队同走 `_insert_tasks`, `ACTOR_SCRAPE` 已在 `_EXCLUSIVE_FIELDS` 按 `actor_id` 活跃去重, 与影片刮削链产生的同名任务合并):
     - `Actor.raw` 为空的演员 → `ACTOR_SCRAPE`, key `actor-scrape:{actor_id}` (与影片刮削链同一 key 形状);
     - 全部演员 (去重) → 一条 `ACTOR_PUSH` (`force=False` 补空语义), key `actor-push:{metadata_id}`。`ACTOR_PUSH` 无跨父去重: 重复事件的收敛依赖本任务的 `item_id` 去重; 残余重复 (不同条目同元数据) 因补空语义幂等, 不另设机制。
  7. 结果: `EmbyIngestResult(item_id, number: str | None, metadata_id: int | None, actor_count, scrape_count, push_count, skipped: str | None)`。

## 6. `MEDIA_SERVER_REFRESH` 任务 (整理后刷新)

- `TaskType` 加 `MEDIA_SERVER_REFRESH`; payload `MediaServerRefreshPayload(library_id: int)` (仅记录来源库, 刷新是全库级 `POST /Library/Refresh`); 结果 `MediaServerRefreshResult(type: Literal[TaskType.MEDIA_SERVER_REFRESH], library_id: int)`。两个新结果模型与既有任务一致携带 `type` Literal, 供前端判别联合 (`handlers/models.py` 现行模式)。
- `_EXCLUSIVE_FIELDS` 映射 `"library_id"`: 只合并**同库**的活跃刷新 (同一库多个整理任务先后完成时只保留一条排队刷新); 不同库各自成行、各自全库刷新, 刷新本身幂等。
- handler: `enabled` 为假 → 失败 (可见, 不静默); 否则 `client.refresh_library()`, `MediaServerError` → 任务 FAILED, 不影响已完成整理的终态 (后继任务独立)。
- 触发点: `OrganizeHandler` 成功分支 (`handlers/file.py::_handle_unlocked` 成功 `TaskResult` 处) 在 `media_server.enabled && media_server.refresh_after_organize` 时追加该后继, key `media-server-refresh:{library_id}`, priority=-1。整理结果语义不变。

## 7. 客户端扩展 (`media_server.py`)

- `MediaItem` 模型: `id, name, path, item_type` (`from_dto` 容错, 缺 Id 丢弃)。
- `get_items(item_ids: Sequence[str]) -> list[MediaItem]`: `GET /Items?ids=...&fields=Path` (api key 认证, Emby/Jellyfin 同源接口); 响应缺 `Items` 视为 `MediaServerError`。
- `refresh_library() -> None`: `POST /Library/Refresh`。
- `MediaServerClientLike` Protocol 同步补两方法 (handler 依赖最小契约, 测试用替身)。

## 8. 前端

- `web/src/routes/settings.tsx` 媒体服务器设置区新增: `webhook_token` 输入 (含生成/清除)、`refresh_after_organize` 开关、webhook URL 展示 (`POST {server}/api/webhooks/emby`, token 经 header/查询参数携带的说明文案)。
- 两个新 `TaskType` 的 UI 面: `web/src/lib/task/display.ts::TASK_ICONS` (exhaustive Record) 与 `web/src/lib/exhaustive-maps.ts::TASK_TYPES` (exhaustiveTuple) 因枚举扩展在类型检查期强制补齐; i18n 补两个显示名。分类决策: 两类型**不进** `SubmittableTaskType` / `ManualTaskType` — 均为系统内部任务, 不可手动提交。
- 配置模型变更后 `just generate` 重新生成 TS client。

## 9. 错误处理汇总

| 场景 | 行为 |
|---|---|
| 媒体服务器未配置 | ingest/refresh 任务失败, error 说明缺什么 |
| 条目拉不到 / 类型不符 / 无番号 / 无元数据 | ingest 任务成功结束, 结果带 `skipped_*` 计数与 Warn 日志 |
| 单演员刮削/推送失败 | 已有链路自行处理 (actor_push 单条失败计 `failed` 不中断), ingest 不感知 |
| `refresh_library` 失败 | refresh 任务 FAILED; 整理任务终态不受影响 |
| webhook 鉴权失败 | 401; 未配置 404; 不写任务 |
| Emby 重试导致重复事件 | `item_id` 活跃去重; 后继 key 幂等兜底 |

## 10. 测试

- `tests/api/test_webhooks.py` 扩展: 鉴权矩阵 (未配置 404 / 错误 401 / header 与 query 正确 202 / 豁免路径无 Bearer 可达)、事件矩阵 (触发集 / 未知事件 204 / 缺 Item.Id 204 / 非法 body 422)、同 item_id 重复提交去重 (活跃期内复用同一 task id)。
- `tests/db/` 去重口径表测试 (扩展 `_EXCLUSIVE_FIELDS` 机制所在测试, 位置以现有去重测试为准): str / int / bool / 缺失四类值的活跃去重行为。
- `tests/handlers/test_emby_ingest.py` (新): 表测试覆盖 §5 每一步的终止分支与后继组装 (只对 `raw` 空演员发 scrape; push 含全部演员且 `force=False`); 替身 client。
- `tests/handlers/test_media_server_refresh.py` (新): handler 成功/失败; OrganizeHandler 成功时按开关产出/不产出后继。
- `tests/media_server/test_client.py` 扩展: `get_items` 解析与错误、`refresh_library` 请求形状。
- `tests/config/test_config_manager.py` 扩展: `webhook_token` 归一与 `enabled` 语义不变、`refresh_after_organize` 默认值。

## 11. 文档同步 (AGENTS.md 要求)

- `docs/dev/api.md`: `webhooks` 行改为涵盖两个回调; 组合语义 bullet 补一条 (emby 端点的鉴权豁免、专用 token、事件集、202/204 语义、`_EXCLUSIVE_FIELDS` 去重); 更新「免鉴权在此显式登记」相关表述 (豁免从两条变三条)。`watcher.md` 不动 (它是文件发现通道, emby webhook 是媒体服务器集成)。
- `docs/dev/task-system.md`: 若记载 `_EXCLUSIVE_FIELDS` 整数键口径, 同步为双类型。
- `src/amane/api/middleware.py` 注释: 「图片 token 是唯一经由 URL 传递的凭证」在 webhook token 支持查询参数后过期, 随本设计更新 (API token 仍不经 URL)。
- `docs/user/media-server.md`: webhook 配置说明 (URL、token、事件订阅要求) 与刷新开关。

## 12. 迁移

无 schema 变更 (`TaskType` 为文本枚举, 任务行按需插入)。`_EXCLUSIVE_FIELDS`、`_TOKEN_EXEMPT` 均为代码常量。
