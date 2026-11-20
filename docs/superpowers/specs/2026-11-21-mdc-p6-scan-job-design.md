# P6 扫描作业化与目录级移动 — 设计规格

## 1. 目标

把 Amane 的「一次性扫描任务」升级为「可保存、可复跑、可查看历史的扫描作业」，并补上目录级移动能力，解决两个具体场景:

1. 用户对同一批目录反复扫描, 每次都要在界面上重新选参数 (递归开关、匹配模式、路径范围), 希望把这次扫描存下来, 之后一键复跑.
2. 用户把视频按番号整理进子目录后, 该子目录会被后续扫描当成新来源重复处理, 需要一个「目录级排除」机制把它挡在扫描范围之外, 而不是靠匹配模式这种间接手段.

## 2. MDC 对照与可搬性

MDC (mdc-ng/mdc-core v1.36.0) 的后端是闭源 Rust + actix-web, 源码不公开, 镜像标签 AGPL-3.0. 本项目走黑盒行为逆向, 只取**行为语义与算法思路**, 不引用不移植其代码.

逆向材料: `docs/superpowers/mdc-research/` (架构、API 地图、配置 API、DB schema) 与 `.research/mdc/` (符号表、界面文本、配置实例).

### 2.1 MDC 的扫描作业模型

MDC 的 DB schema (`docs/superpowers/mdc-research/db_schema.sql`) 有两张表:

| 表 | 关键列 | 语义 |
|---|---|---|
| `manual_job` | `source_pathes` (多源路径)、`target_dir`、`link_mode`、`delete_empty_parent_after_move`、`total_count`/`finish_count`/`skip_count`/`error_count`、`status`、`stage`、`config_override`、`skipped_tasks`、`abort_count` | 一次批量作业: 多份来源路径 + 一个目标目录 + 逐文件计数 + 本次生效的配置快照 + 跳过的文件清单 |
| `task` | `manual_job_id`、`source_path`、`target_dir`、`target_path`、`link_mode`、`delete_empty_parent_after_move`、`number`、`parse_result`、`metadata`、`image_result`、`override_url`、`part`、`video_prefix`、`reorganize_use_global_config` | 作业下的单个文件任务 |

对应的 API (`docs/superpowers/mdc-research/api_map.md` 与符号表):

- `POST /api/manual-jobs` — 创建作业 (`create_manual_job`)
- `GET /api/manual-jobs`、`GET /api/manual-jobs/{id}` — 列表与详情
- `POST /api/manual-jobs/{id}/restart` — 复跑 (`restart_manual_jobs`)
- `POST /api/manual-jobs/{id}/stop` — 停止
- `GET /api/manual-jobs/config`、`PUT` — 作业的默认参数 (`get_manual_job_config` / `update_manual_job_config`)
- `POST /api/file-tree/scan` + `GET /api/file-tree/scan/progress` — 目录树扫描 (`scan_file_tree` / `get_scan_result_progress`)

### 2.2 MDC 的移动与整理模型

MDC 的整理配置 (`/api/config/common`, 界面文本见 `.research/mdc/mdc_settings.json` 的 `/settings/common`):

| 配置 | 语义 |
|---|---|
| `target_folder` | 整理目录, 刮削结果的存放目录 (必填) |
| `target_folder_metadata` | 元数据目录, 可选; 视频以外的文件整理到另外的目录 |
| `link_mode` | 整理模式: 硬链接 / 软链接 / 原地整理 / 移动 |
| `delete_empty_parent_after_move` | 移动后视频目录为空时自动删除 |
| `delete_metadata_folder_when_failed` | 刮削失败时删除已创建的元数据目录 |
| `target_overwrite_video` / `target_overwrite_pic` | 分别覆盖目标目录的视频+字幕 / 图片 |
| `file_size_filter` | 小于此值 (MB) 的文件被忽略, 影响目录监控和文件搜索 |
| `file_ext_filter` | 文件扩展名白名单, 影响目录监控和文件搜索 |
| `file_name_blacklist` | 文件名黑名单, 影响目录监控和文件搜索 |
| `file_sanitize_list` | 解析番号时从文件名剔除的垃圾信息 |
| `auto_clean_source` | **刮削后自动删除视频同目录不符合要求的文件**, 可细分: 删除小文件 / 删除非白名单类型 / 删除黑名单, 有「白名单保护」开关 |

MDC 的整理执行模块 (`mdc_ng_app::action::reorganize::`) 分两层:

- `action::reorganize_single_task` — 单文件整理
- `fs_ops::` 下的文件系统原语: `move_directory`、`copy_dir_recursive`、`move_companion_files`、`move_subtitles`、`reorganize_single_image`、`companion_target_name`、`safe_rename`、`cleanup_empty_parents`、`is_path_allowed`、`normalize_path`、`remove_file_if_allowed`

另有 `mdc_ng_app::action::scrape::action::execute_reorganize_task` — 刮削完成后触发整理.

### 2.3 逐项可搬性判定

| MDC 能力 | Amane 现状 | 判定 |
|---|---|---|
| 扫描作业保存 + 复跑 + 历史 | 只有一次性 REFRESH 任务; `retry_tasks` 是克隆为无根裸任务, 不保留参数快照, 不保留批次语义 | **可搬, 本轮核心** |
| 作业的多份来源路径 | REFRESH 只接受 `library_id` + 可选 `path` (单个子目录范围) | **可搬**: 作业持有多个 `path`, 每次复跑逐个提交扫描范围 |
| 作业的逐文件计数 | REFRESH 结果有 `added`/`removed`/`scrape`; 无「跳过/失败」逐文件清单 | **部分可搬**: 复用现有扫描结果计数, 不引入 MDC 的 `skipped_tasks` JSON 列 |
| 作业的参数快照 | REFRESH 的 `patterns`/`recursive`/`use_cache` 在 payload 里, 但任务本身是一次性的 | **可搬**: 作业行持有这些参数 |
| 目录级排除 | **无**; 只有文件名级的 `blacklist_patterns` 与路径段级的 `patterns` | **可搬, 本轮核心** |
| 整理目标与来源分离 | **有**: `video_template` 可为绝对路径, 落在 `AMANE_SAFE_DIRS` 内 | **已在** |
| 移动 / 硬链接 / 软链接 / 原地 | **有**: `MoveMode` 五值 | **已在** |
| 移动后删除腾空目录 | **有**: `prune_empty_dirs` | **已在** |
| 附属文件随视频移动 | **有**: `move_companion_files` 的对应物是 NFO/图片/字幕模板 | **已在** |
| 目标占用判定 + 覆盖 | **有**: `target_state` 四态 + `overwrite_video`/`overwrite_image` | **已在** |
| 失败时删除元数据目录 | 无 | **不搬**: Amane 的整理产物落在目标目录, 失败时不产生需清理的独立目录; 引入会产生一类新的残留状态 |
| 刮削后自动清理源目录 (删广告) | 无; Amane 有独立的「清理」任务 (生成清单 → 用户核对 → 删除) | **不搬**: 与 Amane 既有的清单确认机制冲突, 且属破坏性操作, 收益不足以承担误删风险 |
| 文件大小 / 扩展名 / 文件名过滤 | **有**: `min_file_size` / `patterns` + 全局 `media_extensions` / `blacklist_patterns` | **已在**, 且 MDC 的过滤是全局单份, Amane 是按库配置, 更细 |
| 文件名垃圾信息过滤 | **有**: `parse_rules` 的识别词与 `file_sanitize_list` 等价物 (识别词集) | **已在** |
| 目录级移动 (整目录搬走) | 无; Amane 逐文件移动 | **不搬**: 逐文件移动已满足需求, 目录级搬运会引入跨文件系统失败、回滚与索引重绑定的复杂度 |

## 3. 设计

### 3.1 扫描作业 (ScanJob)

新增持久化实体 `ScanJob`, 与既有 `Schedule` (定时任务) 并列但语义不同: `Schedule` 按 cron 触发固定任务, `ScanJob` 保存一组扫描参数供人工复跑.

```python
class ScanJob(SQLModel, table=True):
    """保存的扫描作业: 一组来源路径 + 一套扫描参数, 可反复复跑."""

    __tablename__ = "scan_jobs"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    library_id: int = Field(foreign_key="libraries.id", index=True)
    """所属库. 扫描范围与过滤规则都取自该库."""

    paths: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """扫描范围目录列表, 均为该库下的子目录. 空 = 整库."""

    recursive: bool | None = Field(default=None)
    """覆盖库的 recursive; None = 沿用库设置."""

    patterns: list[str] | None = Field(default=None)
    """覆盖库的 patterns; None = 沿用库设置."""

    scrape_pending: bool = Field(default=True)
    """复跑时是否刮削「待处理」的文件."""

    use_cache: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """刮削缓存种类; 空 = 全部强制刷新."""

    last_run_task_id: int | None = Field(default=None, index=True)
    """最近一次复跑产生的 REFRESH 根任务 id."""

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime | None = None
```

`paths` 存库下的子目录 (绝对路径), 与 `RefreshPayload.path` 的既有语义一致 —— REFRESH 的 `path` 必须是库子目录 (`handlers/models.py::LibraryBase.resolve` 的 403 校验).

排除目录不进作业模型: `exclude_dirs` 是**库级**配置 (§3.4), 作业只覆盖扫描参数, 不覆盖库的物理布局语义.

### 3.2 目录级排除 (exclude_dirs)

现有排除手段的粒度限制:

- `blacklist_patterns` 是**文件名**正则 (`library/rules.py::is_skipped_media` 只匹配 `path.name`), 不能排除目录
- `patterns` 是**路径段通配**白名单, 靠「不匹配即不入库」间接排除, 且与 REFRESH 的 add+remove 同次执行冲突 (被排除路径被判为失效记录并删除索引)

新增 `exclude_dirs` 的判定位置是**遍历入口**, 而不是文件分类:

- `library/scan.py::LibraryScan` 增加 `exclude_dirs: Sequence[str]` 字段与 `is_excluded(path)` 判定 —— 路径自身或任一祖先命中排除集合即真, 目录与文件共用同一判定 (目录用于下钻前剪枝, 文件用于单文件事件判定)
- `handlers/_common.py::scan_library` (clouddrive 库的目录扫描入口, `scheduler/service.py::_scan_cloud_dir` 经 `route.scan` 调用) 下钻时剪枝
- `library/cleanup/inventory.py::_walk` 遍历子目录时跳过被排除的目录, 不递归、不登记条目、不计为媒体
- `handlers/refresh.py` 与 `scheduler/service.py::_scan_for` (clouddrive 路由的 `LibraryScan` 构造点) 传入库的 `exclude_dirs`

native watcher 不经 `scan_library`: 事件判定在 `scheduler/watcher.py::_Handler._matches`, 该处需持有库的 `exclude_dirs`, 文件判定前先判其目录链 (§3.2 的 `is_excluded` 对文件即查祖先链).

**判定规则**: 路径按分量匹配. 排除项是库根下的相对路径 (`sorted` 排除 `<库根>/sorted` 及其子树) 或绝对路径. 组件比较复用 `handlers/delete.py::_path_keys` 与 `_matches` 的既有口径 (NFC + `normcase` + `normpath`, 相对路径按库根解释, 命中判定为「与某项相等或落在某项之下」). 这两个函数目前在 `handlers/delete.py` 内, 本轮上移到 `library/exclude.py` 供扫描与删除共用 —— 排除项的语义在两处必须一致, 各写一套会出现「扫描排除但删除不排除」的分裂.

排除项与被判定路径互为祖先时, 命中判定为「落在某项之下」, 祖先关系自然成立, 无需额外的深度裁决 (与 `_is_excluded` 的「最深的一条」裁决不同 —— 后者是因为存在**纳入项**的反向覆盖, 扫描排除没有反向覆盖).

**与 `patterns` 的关系**: `exclude_dirs` 优先. 一个目录被 `exclude_dirs` 排除时, 其下的一切 (含视频) 不参与扫描, 不入库, 不进入清理清单. `patterns` 仍在文件分类层生效, 两者并集收敛.

**与 REFRESH remove 模式的关系**: 这是本设计的核心, 也是基线的一个潜伏缺陷被本轮点燃的位置.

基线的 remove 差集是**整库口径**: `handlers/refresh.py` 的 `existing` 取全库索引, `seen` 只从 `payload.path` 起的遍历收集. 全库扫描 (`path` = 库根) 时两者口径一致, 无问题; 子目录扫描 (`path` = 某子目录) 时, 范围外的全部索引行落进差集被删除. 基线的全部 REFRESH 创建点 (库创建钩子、Agent 的两个工具) 都用 `path=lib.path`, 缺陷因此潜伏; 本设计的作业复跑把子目录 REFRESH 变成常规路径, 会点燃它.

本轮的口径修正 (与 `exclude_dirs` 过滤同处实现):

- **失效候选**: `payload.path` 为库根时取全部索引行 (与基线一致 —— 含库根外的陈旧行, 它们由本口径继续清理); 为真子目录时取该子树内的索引行. 候选再减去被 `exclude_dirs` 排除的行. 剩余候选中不在 `seen` 内的判失效删除.
- **SCRAPE 扇出**同口径: `payload.path` 为库根时扇出全部待刮 (既有行为); 为真子目录时只扇出该子树内的待刮. 否则 N 条路径的作业复跑会对同一文件派生 N 个 SCRAPE (`TaskLink` 的去重键 `scrape:{id}` 只在同一父内生效), `RefreshResult.scrape` 也被放大 N 倍.

整库扫描的既有行为在两条口径下逐字节不变 —— 库根外陈旧行的清理路径保留, 不引入回归.

被排除目录自身的语义: 扫描不进入, 因此其下「文件已从磁盘删除」的索引行不会被 add+remove 复验, 成为只能由 remove-only REFRESH (逐条 `path_exists`) 清理的残留. 这是排除语义的直接后果, 不是缺陷.

**`patterns` 的语义原样保留**: `patterns` 排除的路径在 add+remove 下仍会被判失效并删除索引 —— 这是白名单语义的既有结果, 本轮不改变它. 设计 §3.2 声称「消除副作用」仅指: 整理产物子目录**改用 `exclude_dirs` 表达排除**后, 不再触发该副作用; 继续用 `patterns` 圈定来源的用户不受保护. `docs/user/libraries.md` 对 `patterns` 的警告保留.

**与 watcher 的关系**: watcher 的事件判定 (`scheduler/watcher.py::_Handler._matches`) 只在文件创建时判定, 不知道父目录是否被排除. 因此 watcher 侧需要在 `_Handler` 持有库的 `exclude_dirs`, 在 `classify` 前先判父目录链.

### 3.3 作业复跑

复跑 = 为作业的每个 `path` 提交一个 REFRESH 任务. 作业本身不是任务类型, 不进 `tasks` 表; 复跑产生的任务才是.

- `POST /api/scan-jobs/{id}/run` — 提交复跑
- 每个 `path` 提交一个 REFRESH (payload 带 `patterns`/`recursive`/`use_cache` 覆盖, `scan` 取 `add`+`remove`, `scrape` 按 `scrape_pending` 取 `{pending}` 或空集)
- 子目录 REFRESH 的语义由 §3.2 的口径修正保证: 入库、失效判定、SCRAPE 扇出都限定在 `payload.path` 子树内, 多路径作业互不越界 (不删对方范围的索引, 不重复派生对方的 SCRAPE)
- 多个 REFRESH 之间无父子关系 (它们是并列的根任务), 但都挂在作业上: 作业记录 `last_run_task_id` 指向第一个, 完整的复跑历史通过「按 payload 中的作业 id 查询」得到

为使历史可查, REFRESH 的 payload 增加 `scan_job_id: int | None`. 查询接口 `GET /api/scan-jobs/{id}/runs` 按此列取该作业历次复跑产生的任务.

`paths` 为空时复跑提交一个整库 REFRESH (`path` 留空, `resolve` 回填库根).

### 3.4 排除目录的来源

`exclude_dirs` 是**库级**配置 (不是作业级), 因为它描述的是库的物理布局 (哪棵子树是整理产物), 与某次扫描的参数无关. 库配置面板新增「排除目录」多选/文本项, 写入 `Library.exclude_dirs` 列.

作业只覆盖 `recursive`/`patterns`/`use_cache`/`scrape_pending`, 不覆盖 `exclude_dirs` —— 库级排除对库的所有扫描与监控一律生效, 不会出现「这个作业扫得到, 那个作业扫不到」的分歧.

## 4. 数据迁移

新增两列, 均经 `uv run alembic revision --autogenerate -m "描述"` 生成 (revision ID 由工具生成, 不预指派):

- `libraries.exclude_dirs` (JSON, 非空, 默认 `[]`) —— 下称「libraries.exclude_dirs 迁移」
- `scan_jobs` 新表 —— 下称「scan_jobs 建表迁移」

两个迁移串行执行: scan_jobs 建表迁移的 `down_revision` 链到 libraries.exclude_dirs 迁移实际生成的 revision, 避免 multi-head.

## 5. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/scan-jobs?library_id=N` | 列出该库的作业 |
| POST | `/api/scan-jobs` | 创建作业 |
| GET | `/api/scan-jobs/{id}` | 作业详情 (含最近复跑结果) |
| PATCH | `/api/scan-jobs/{id}` | 修改作业参数 |
| DELETE | `/api/scan-jobs/{id}` | 删除作业 (不影响已产生的任务) |
| POST | `/api/scan-jobs/{id}/run` | 复跑: 为每个 `path` 提交 REFRESH |
| GET | `/api/scan-jobs/{id}/runs` | 该作业历次复跑产生的任务列表 |

库的 `exclude_dirs` 走既有的 `POST /api/libraries` / `PATCH /api/libraries/{id}`, 不新增端点.

## 6. 非目标

- 不搬 MDC 的「刮削后自动清理源目录」 (与既有的清单确认机制冲突, 破坏性强)
- 不搬 MDC 的「失败时删除元数据目录」 (Amane 无对应的独立元数据目录)
- 不做目录级整目录搬运 (逐文件移动已满足需求)
- 不引入 MDC 的 `manual_job` 表结构 (JSON 列存跳过清单), Amane 用既有的任务链与清单机制
- 不做作业的定时执行 (`Schedule` 已覆盖按 cron 触发; 作业是人工复跑)
- 不做作业的并发控制与队列优先级 (任务系统已有)

## 7. 验证口径

- 单元测试: `LibraryScan.is_excluded_dir` 的路径分量匹配 (相对/绝对、互为祖先、边界)
- 单元测试: `scan_library` / `scan_inventory` 跳过被排除目录 (不入库、不进清单)
- 单元测试: REFRESH remove 模式不删除被排除目录下的索引行 (覆盖 `patterns` 白名单的已知副作用)
- 单元测试: watcher 不把被排除目录下的新文件登记入库
- 单元测试: 作业的创建/修改/复跑/历史查询
- 回归: 全量 pytest + pyright + ty + ruff + pnpm check
- 实机: 部署环境建库 → 配排除目录 → 放文件 → 扫描 → 验证输出子目录不被重复入库

## 8. 与既有契约的关系

- `docs/dev/task-system.md`: 新增 REFRESH 的 `scan_job_id` payload 字段、失效候选与 SCRAPE 扇出的子树口径、排除目录在扫描遍历中的判定位置
- `docs/dev/watcher.md`: watcher 的排除目录判定 (native 事件链与 clouddrive 路由)
- `docs/dev/data-model.md`: `ScanJob` 表与 `Library.exclude_dirs` 列
- `docs/dev/organize.md`: 排除目录与整理产物的关系 (整理产物所在子树应配入排除目录)
- `docs/user/libraries.md`: 「排除目录」的用户可见说明与作业的使用方式; 既有「整理产物在库内」一节的 `patterns` 警告保留
- `docs/user/organize.md`: 整理产物落在库内子目录时的建议配置
