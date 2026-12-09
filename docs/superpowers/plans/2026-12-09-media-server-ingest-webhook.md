# 媒体服务器入库 Webhook 与媒体库刷新 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** Emby/Jellyfin 入库事件触发关联演员补齐推送；整理成功后可选触发媒体库刷新。

**架构：** 入站端点只做鉴权与解析、入队即返回；`MEDIA_SERVER_INGEST` 任务完成条目拉取、番号解析与演员后继组装（复用 `ACTOR_SCRAPE`/`ACTOR_PUSH` 既有链）；`MEDIA_SERVER_REFRESH` 独立任务由整理成功分支按开关派生。去重复用 `_EXCLUSIVE_FIELDS` 活跃互斥机制（本计划将其扩展为整数/字符串双类型）。

**技术栈：** FastAPI + Pydantic v2 / SQLModel / httpx2 / React + TanStack Router + schema 驱动配置表单。

**规格：** `docs/superpowers/specs/2026-12-09-media-server-ingest-webhook-design.md`（PASS 快照 commit 847e2882；§ 链接均指该文件）。执行者两份都读。

**分支：** 从含规格的当前 HEAD 建 `feature/media-server-ingest-webhook` 工作。

## 全局约束

- 遵循仓库 AGENTS.md：类型安全第一（Pydantic model 传递）；导入全放文件顶部（`TYPE_CHECKING` 除外）；禁止 `hasattr/getattr` 反射与全局变量；表测试优先、复用现有 fixture、禁止玩具测试、必须含边界/非法用例。
- `HotSettings.extra="forbid"`：新配置字段必须落在 `MediaServerConfig` 模型上。
- `webhook_token` 归一口径与 `api_key` 相同（strip，空 → None）；`MediaServerConfig.enabled` 语义不变（仍只看 `url && api_key`）。
- `_EXCLUSIVE_FIELDS` 机制：bool 不参与互斥（现状口径不变）；`ACTOR_SCRAPE` 整数口径不变。
- 前端绝对类型安全：禁 `as` 断言与 `any`；i18n 键严格类型；lint/format 不过用 `just fix`，不手改。
- 文档与代码同 commit 同步；中文措辞遵循 `docs/dev/writing.md`。
- 不 push、不动远程；commit 细粒度（每任务至少一个）。
- 全量 pytest 基线有 8 个既有顺序污染失败（`net/test_http.py` 5 + `notifications/test_notifier.py` 3），判断回归前先跑基线。

## 审查重点（Review Focus）

1. Emby/Jellyfin 实际事件名或负载与假设不符（大小写、缺字段、多字段）→ 未识别事件一律 204 忽略 + Warn 日志，绝不让媒体服务器进入重试循环。测试见任务 3 事件矩阵。
2. `Item.Id` 为整数（部分 Emby 版本发数字）→ before-validator 强转 `str`，不 422。测试见任务 3。
3. `webhook_token` 配置为空串 → 归一为 None → 端点 404（未配置即不可达），不留半开状态。测试见任务 3 鉴权矩阵与配置测试。
4. 条目 `Path` 为空或 strm 虚拟路径 → 名称兜底解析；两者皆空计 `skipped_number` 正常结束。测试见任务 4。
5. 媒体服务器未配置或 `refresh_library` 失败 → refresh 任务 FAILED 可见，整理任务终态不受影响。测试见任务 5。

---

### 任务 1：任务枚举、互斥双类型扩展与新任务模型

**文件：**
- 修改：`src/amane/db/models.py`（`TaskType` 加 `MEDIA_SERVER_INGEST = "media_server_ingest"`、`MEDIA_SERVER_REFRESH = "media_server_refresh"`，排在 `ACTOR_MAPPING_SYNC` 之后）
- 修改：`src/amane/db/repos/tasks.py`（`_EXCLUSIVE_FIELDS` 加两条映射；`_exclusive_value` 放宽 `int | str`；`_active_exclusive_ids` 的 `json_type` 过滤放宽 `("integer", "text")`）
- 修改：`src/amane/handlers/models.py`（`ActorPushResult` 之后追加四个模型）
- 测试：`tests/db/test_task_enqueue_batch.py`（沿用 `test_create_tasks_exclusive_reuse` 的参数化模式）

- [ ] **步骤 1：编写失败的测试**

在 `tests/db/test_task_enqueue_batch.py` 追加表测试（沿用现有 parametrize 风格）：

```python
@pytest.mark.parametrize(
    ("task_type", "payload", "expected_rows"),
    [
        (TaskType.MEDIA_SERVER_INGEST, {"item_id": "emby-123", "path": ""}, 1),   # str 键去重
        (TaskType.MEDIA_SERVER_REFRESH, {"library_id": 7}, 1),                    # int 键去重(现状)
        (TaskType.MEDIA_SERVER_INGEST, {"item_id": True, "path": ""}, 2),         # bool 不参与互斥
        (TaskType.MEDIA_SERVER_INGEST, {"path": ""}, 2),                          # 缺失互斥键 → 不去重(现状口径)
    ],
)
async def test_create_tasks_mixed_type_exclusive(repo, task_type, payload, expected_rows): ...
```

断言：同键两次 `create_task` 得到同一 id（bool / 缺失键情形得到两个不同 id）。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/db/test_task_enqueue_batch.py -k mixed_type -x -q`
预期：FAIL（`TaskType.MEDIA_SERVER_INGEST` 不存在）。

- [ ] **步骤 3：实现**

- `TaskType` 加两个枚举值（值用蛇形字符串，与现有一致）。
- `_exclusive_value` 签名改为 `(payload: dict[str, object], field: str) -> int | str | None`：`bool` 返回 None，`int`/`str` 原样返回，其余 None。
- `_active_exclusive_ids` 的过滤改为 `func.json_type(col(Task.payload), path).in_(("integer", "text"))`；返回 `dict[int | str, int]`。
- `handlers/models.py` 追加（全部带 `type: Literal` 判别字段，描述文案用中文）：

```python
class EmbyIngestPayload(BaseModel):
    item_id: str = Field(description="媒体服务器条目 Id")
    path: str = Field(default="", description="事件携带的条目路径; 优先于条目自身 Path")

class EmbyIngestResult(BaseModel):
    type: Literal[TaskType.MEDIA_SERVER_INGEST] = TaskType.MEDIA_SERVER_INGEST
    item_id: str
    number: str | None = None
    metadata_id: int | None = None
    actor_count: int = 0
    scrape_count: int = 0
    push_count: int = 0
    skipped: str | None = None  # "item" | "number" | "metadata"

class MediaServerRefreshPayload(BaseModel):
    library_id: int

class MediaServerRefreshResult(BaseModel):
    type: Literal[TaskType.MEDIA_SERVER_REFRESH] = TaskType.MEDIA_SERVER_REFRESH
    library_id: int
```

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/db/test_task_enqueue_batch.py -q`
预期：PASS（含既有用例，确认 ACTOR_SCRAPE 整数口径未回归）。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/db/models.py src/amane/db/repos/tasks.py src/amane/handlers/models.py tests/db/test_task_enqueue_batch.py
git commit -m "feat(tasks): 任务互斥支持字符串键, 新增 MEDIA_SERVER_INGEST/REFRESH 模型"
```

### 任务 2：媒体服务器客户端条目读取与媒体库刷新

**文件：**
- 修改：`src/amane/media_server.py`（`MediaPerson` 之后加 `MediaItem`；`MediaServerClientLike` 与 `MediaServerClient` 各加两方法）
- 测试：`tests/media_server/test_client.py`（沿用现有 `httpx2.MockTransport` 替身模式）

- [ ] **步骤 1：编写失败的测试**

```python
async def test_get_items_parses_items(): ...        # /Items?ids=a&fields=Path → [MediaItem(id="a", name=..., path=..., item_type="Movie")]
async def test_get_items_drops_missing_id(): ...    # 缺 Id 的条目被丢弃
async def test_get_items_missing_items_key(): ...   # 响应无 Items → MediaServerError
async def test_refresh_library_posts_refresh(): ... # POST /Library/Refresh, 2xx 即成功
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/media_server/test_client.py -k "get_items or refresh_library" -x -q`
预期：FAIL（属性不存在）。

- [ ] **步骤 3：实现**

```python
class MediaItem(BaseModel):
    id: str
    name: str = ""
    path: str = ""
    item_type: str = ""
    # from_dto: 缺 Id 或非 str 丢弃; Path/Name/Type 非 str 时取默认值
```

- `get_items(self, item_ids: Sequence[str]) -> list[MediaItem]`：`_get_json("/Items", {"ids": ",".join(item_ids), "fields": "Path"})`，`Items` 缺失或非 list 抛 `MediaServerError`（复用 `list_persons` 的报错风格）。
- `refresh_library(self) -> None`：`_post("/Library/Refresh")`。
- `MediaServerClientLike` Protocol 补两方法签名。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/media_server/test_client.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/media_server.py tests/media_server/test_client.py
git commit -m "feat(media-server): 客户端支持条目读取与媒体库刷新"
```

### 任务 3：配置字段与入站端点 `POST /api/webhooks/emby`

**文件：**
- 修改：`src/amane/config/manager.py`（`MediaServerConfig` 加 `webhook_token: str | None`、`refresh_after_organize: bool = False`；`webhook_token` validator 复用 `_normalize_api_key` 同一口径）
- 修改：`src/amane/api/models/webhooks.py`（追加 `EmbyWebhookItem`、`EmbyWebhookRequest`）
- 修改：`src/amane/api/routes/webhooks.py`（追加 emby 端点）
- 修改：`src/amane/api/middleware.py`（`_TOKEN_EXEMPT` 加 `"/api/webhooks/emby"`；更新「图片 token 是唯一经由 URL 传递的凭证」注释——webhook token 经查询参数后不再是唯一，API token 仍不经 URL）
- 修改：`docs/dev/api.md`（`webhooks` 行涵盖两个回调 + 组合语义 bullet：鉴权豁免、专用 token、事件集、202/204 语义、item_id 活跃去重；更新「免鉴权在此显式登记」相关表述——豁免名单从两条变三条）
- 测试：`tests/config/test_config_manager.py`、`tests/api/test_webhooks.py`

- [ ] **步骤 1：编写失败的测试**

config（`TestMediaServerConfig` 类内追加）：

```python
def test_webhook_token_normalizes_like_api_key(): ...  # "  x " → "x"; "" → None; None → None; enabled 不受影响
def test_refresh_after_organize_default_false(): ...
```

endpoint（新 `TestEmbyWebhook` 类；client fixture 与 clouddrive 测试共用，需先经测试配置把 `media_server.webhook_token` 设为 `"tok"`——沿用该文件既有配置写入方式。请求体一律用线上大写键 `Event` / `Item` / `Id` / `Path`）：

```python
async def test_emby_webhook_404_when_token_unset(): ...      # 未配置 token → 404
async def test_emby_webhook_401_wrong_or_missing_token(): ... # 错 token / 缺 token → 401
async def test_emby_webhook_accepts_header_and_query(): ...   # header X-Amane-Webhook-Token 与 ?token= 均 202
async def test_emby_webhook_unknown_event_204(): ...          # {"Event":"item.removed"} → 204, 无任务
async def test_emby_webhook_missing_item_or_id_204(): ...     # {"Event":"library.new"} 与 {"Event":"library.new","Item":{"Type":"Movie"}} → 均 204
async def test_emby_webhook_item_id_int_coerced(): ...        # {"Event":"library.new","Item":{"Id":123,"Type":"Movie"}} → 202, payload.item_id=="123"
async def test_emby_webhook_invalid_body_422(): ...
async def test_emby_webhook_creates_ingest_task(): ...        # 202 body {"task_id": N}; repo 里该任务 payload.item_id 正确
async def test_emby_webhook_dedupes_active_item(): ...        # 同 item_id 连发两次 → 同一 task id (测试结束 stop_worker 等待任务收尾)
async def test_emby_webhook_reachable_without_bearer(): ...   # 全局 api_token 开启的应用上 (参考 tests/api/test_auth.py 的自建 token app 模式), 不带 Bearer 走本端点 → 401/202 (而非全局 401 文案)
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/config/test_config_manager.py -k webhook_token -x -q && uv run pytest tests/api/test_webhooks.py -k emby -x -q`
预期：FAIL。

- [ ] **步骤 3：实现**

- config：`webhook_token: str | None = Field(default=None, description="入库 webhook 密钥; 建议随机长字符串, 为空时 webhook 端点不可达。在媒体服务器配置 POST {amane}/api/webhooks/emby, token 经 X-Amane-Webhook-Token 头或 ?token= 查询参数携带")` + 归一 validator（复用 `_normalize_api_key` 同一口径：strip，空 → None）；`refresh_after_organize: bool = Field(default=False, description="整理任务成功后触发媒体服务器媒体库刷新")`。description 即设计 §8「webhook URL 展示」的承接（schema 表单渲染为帮助文案，端点路径静态展示，不注入动态主机名）。
- 模型（线上键是媒体服务器的 PascalCase，`model_config = ConfigDict(extra="ignore", populate_by_name=True)`，模式对齐 `CloudDriveNotifyRequest` 的容错）：`EmbyWebhookItem` 字段 `id: str | None = Field(default=None, alias="Id")`（`field_validator(..., mode="before")` 把 int 强转 str，键缺失保持 None，非法类型报 ValueError）、`path/name/type: str = Field(default="", alias="Path"/"Name"/"Type")`；`EmbyWebhookRequest` 字段 `event: str = Field(default="", alias="Event")`、`item: EmbyWebhookItem | None = Field(default=None, alias="Item")`。
- 端点：`@router.post("/emby")`；鉴权用 `hmac.compare_digest`（header 优先，缺失取 query `token`）；`webhook_token` 未配置 → 404；不匹配 → 401。`event.strip().lower()` 不在 `{"library.new", "item.add"}`，或 `item` 为 None、`item.id` 为 None → 204。命中 → `repo.create_task(TaskType.MEDIA_SERVER_INGEST, EmbyIngestPayload(item_id=item.id, path=item.path))` → 202 `{"task_id": task.id}`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/config/test_config_manager.py tests/api/test_webhooks.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/config/manager.py src/amane/api/models/webhooks.py src/amane/api/routes/webhooks.py src/amane/api/middleware.py docs/dev/api.md tests/config/test_config_manager.py tests/api/test_webhooks.py
git commit -m "feat(api): Emby/Jellyfin 入库 webhook 端点与专用密钥"
```

### 任务 4：`EmbyIngestHandler`

**文件：**
- 创建：`src/amane/handlers/emby_ingest.py`（`EmbyIngestHandler`；本任务只含 ingest，refresh 在任务 5 加入同文件）
- 修改：`src/amane/app/runtime.py`（`build_handlers` 注册 `TaskType.MEDIA_SERVER_INGEST: EmbyIngestHandler(repo, hot, client_factory=MediaServerClient)`）
- 测试：`tests/handlers/test_emby_ingest.py`（新；替身 client 模式沿用 `tests/handlers/test_actor_push.py`）

- [ ] **步骤 1：编写失败的测试**

表测试（替身 client 参数化条目形状）：

```python
async def test_ingest_media_server_disabled_fails(): ...        # enabled=False → TaskResult(success=False, error 含 "media_server")
async def test_ingest_item_not_found_skips(): ...               # get_items 返回空 → result.skipped == "item", success=True
async def test_ingest_non_movie_type_skips(): ...               # item_type="Series" → skipped == "item"
async def test_ingest_no_number_skips(): ...                    # path 与 name 均解析不出 → skipped == "number"
async def test_ingest_no_metadata_skips(): ...                  # 番号有但库无条目 → skipped == "metadata"
async def test_ingest_followups_scrape_and_push(): ...          # 3 演员: 1 个 raw 空 → followups 含 1 条 ACTOR_SCRAPE + 1 条 ACTOR_PUSH(含全部 3 id, force=False); key 形状 actor-scrape:{id} / actor-push:{metadata_id}
async def test_ingest_scraped_actors_skip_scrape_followup(): ... # 全部 raw 非空 → 只有 ACTOR_PUSH
async def test_ingest_uses_payload_path_first(): ...            # payload.path 可解析而条目 Path 为空 → 仍定位成功
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/handlers/test_emby_ingest.py -x -q`
预期：FAIL（模块不存在）。

- [ ] **步骤 3：实现**

`class EmbyIngestHandler(TaskHandler[EmbyIngestPayload, EmbyIngestResult])`，构造参数 `(repo: Repository, config: HotSettings, client_factory: Callable[[MediaServerConfig], MediaServerClientLike] = MediaServerClient)`。`handle` 按规格 §5 步骤 1–7：`enabled` 检查 → `get_items([item_id])`（`MediaServerError` 直接上抛由 worker 记失败，不复刻 clouddrive 的吞异常）→ 类型过滤 → 番号（payload.path 优先、条目 path 次之、name 兜底；`parse_file_info` / `extract_number`）→ `get_metadata_by_number` → `get_actors_by_names(metadata.actors)` → followups（priority=-1；`Actor.raw` 空判空用 `not actor.raw`，与 `scrape.py` 同口径；ACTOR_PUSH payload `ActorPushPayload(actor_ids=全部 id).model_dump(mode="json")`）。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/handlers/test_emby_ingest.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/handlers/emby_ingest.py src/amane/app/runtime.py tests/handlers/test_emby_ingest.py
git commit -m "feat(handlers): 媒体服务器入库任务, 事件驱动演员补齐"
```

### 任务 5：`MediaServerRefreshHandler` 与整理后刷新门控

**文件：**
- 修改：`src/amane/handlers/emby_ingest.py`（追加 `MediaServerRefreshHandler`）
- 修改：`src/amane/handlers/file.py`（`OrganizeHandler._handle_unlocked` 成功 `TaskResult` 构造处：`media_server.enabled and media_server.refresh_after_organize` 时向 `followups` 追加一条）
- 修改：`src/amane/app/runtime.py`（注册 refresh handler）
- 测试：`tests/handlers/test_media_server_refresh.py`（新）+ `tests/handlers/test_organize.py`（追加门控用例）

- [ ] **步骤 1：编写失败的测试**

```python
async def test_refresh_handler_calls_client(): ...             # 替身 client 记录 refresh_library 调用, result.library_id 正确
async def test_refresh_handler_disabled_fails(): ...           # enabled=False → success=False
async def test_refresh_handler_error_fails(): ...              # refresh_library 抛 MediaServerError → success=False, error 含原因
async def test_organize_success_adds_refresh_followup(): ...   # 开关开 + enabled → 成功 TaskResult.followups 含 key f"media-server-refresh:{library_id}" 的 MEDIA_SERVER_REFRESH
async def test_organize_no_followup_when_switch_off(): ...     # 开关关 → followups 不含
async def test_organize_no_followup_when_server_disabled(): ...
```

（organize 门控用例沿用 `tests/handlers/test_organize.py` 现有的最小库 + 整理 fixture；以返回的 `TaskResult.followups` 断言，不真跑后继任务。）

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/handlers/test_media_server_refresh.py -x -q`
预期：FAIL。

- [ ] **步骤 3：实现**

- `MediaServerRefreshHandler(TaskHandler[MediaServerRefreshPayload, MediaServerRefreshResult])`：enabled 检查 → `client.refresh_library()`；`MediaServerError` → `TaskResult(success=False, error=str(exc), result=...)`。
- Organize 门控：成功分支 `TaskResult(..., followups=[FollowupTask(key=f"media-server-refresh:{library.id}", task_type=TaskType.MEDIA_SERVER_REFRESH, payload=MediaServerRefreshPayload(library_id=library.id).model_dump(mode="json"), priority=-1)])`，仅当门控条件成立；不改变既有结果字段。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/handlers/test_media_server_refresh.py tests/handlers/test_organize.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/handlers/emby_ingest.py src/amane/handlers/file.py src/amane/app/runtime.py tests/handlers/test_media_server_refresh.py tests/handlers/test_organize.py
git commit -m "feat(handlers): 整理成功后按开关派生媒体库刷新任务"
```

### 任务 6：前端任务类型补齐、文档收尾与全量验证

**文件：**
- 修改：`web/src/lib/task/display.ts`（`TASK_ICONS` 补两个键）
- 修改：`web/src/lib/exhaustive-maps.ts`（`TASK_TYPES` 补两个键；两者不进 `SubmittableTaskType` 联合 / `MANUAL_TASK_TYPES`）
- 修改：`web/src/i18n/locales/zh-CN/tasks.json` 与 `web/src/i18n/locales/en/tasks.json`（任务类型显示名键；显示名「入库同步」/「入库 sync」风格按 en 文件既有命名惯例，若 terms.md 有既定词以其为准）
- 修改：`web/src/i18n/locales/zh-CN/settings.json` 与 `web/src/i18n/locales/en/settings.json`（新配置字段的 schema i18n 键——`web/src/i18n/check/setting-schema.ts` 编译期强制 en+zh-CN 两侧补齐）
- 修改：`docs/dev/task-system.md`（第 27 行互斥段**无条件**更新：机制支持整数与字符串键，`MEDIA_SERVER_INGEST` 按 `item_id`、`MEDIA_SERVER_REFRESH` 按 `library_id` 复用，`ACTOR_SCRAPE` 口径不变）
- 修改：`docs/user/media-server.md`（webhook 配置：URL 模板 `POST {amane}/api/webhooks/emby`、token 经 `X-Amane-Webhook-Token` 头或 `?token=` 查询参数、事件订阅要求 library.new/item.add、`refresh_after_organize` 开关）
- 生成：`just generate`（配置模型变更后的 TS client 重新生成）

说明：`webhook_token` / `refresh_after_organize` 由 schema 驱动设置表单自动渲染（文本输入 / 开关），与 `llm.api_key` 同为纯文本输入先例；规格 §8 的「生成/清除」不另造自定义 widget——清除即清空输入，生成指引已在任务 3 写入字段 description。此为对规格 §8 的从宽实现，交付报告须显式声明。

- [ ] **步骤 1：类型检查驱动的补齐**

运行：`just generate && cd web && pnpm exec tsc --noEmit`
预期：报 `TASK_ICONS` / `TASK_TYPES` / i18n 键缺失 → 按上表补齐后再跑，预期无错。

- [ ] **步骤 2：文档同步**

按上表改 `task-system.md`（无条件口径）与 `docs/user/media-server.md`；`webhook_token` 的 Field description 在任务 3 已落。

- [ ] **步骤 3：全量验证**

运行：`just generate && just check`
预期：lint / format / typecheck / web check / test 全绿（`net/test_http.py` 与 `notifications/test_notifier.py` 的 8 个既有顺序污染失败除外，若出现须与基线对照确认非本次引入）。

- [ ] **步骤 4：Commit**

```bash
git add -A
git commit -m "feat(web)+docs: 媒体服务器任务类型界面与文档收尾"
```

---

## 执行注意

- 任务 3 的测试需要运行时配置 webhook_token——沿用 `tests/api/test_webhooks.py` 现有 fixture 的配置写入方式；若该文件没有 config 注入先例，参考 `tests/handlers/test_actor_push.py` 的 `HotSettings` 注入模式接 client fixture。
- 任务 4 中 `get_items` 的 `MediaServerError` 不在 handler 内吞掉：worker 已有统一失败落库路径，handler 只处理业务性跳过。
- 新 i18n 键的中文措辞先查 `docs/dev/terms.md`；显示名用「入库同步」「媒体库刷新」候选，若 terms.md 已有既定词以它为准。
