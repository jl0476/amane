# P6 扫描作业化与目录级移动 — 实现计划

设计规格: `docs/superpowers/specs/2026-11-21-mdc-p6-scan-job-design.md`

基线: `feat/mdc-p5-site-plugins` @ `2a9edcb`

## 全局约束

- 每项实现先写失败用例 (含边界与非法输入), 再改实现, 任务内保持提交粒度小.
- 测试用表驱动: 一个用例函数覆盖一组参数组合, 不为每个分支建独立函数.
- 类型标注完备; 禁 `getattr`/`hasattr` 反射; 禁内部导入 (`if TYPE_CHECKING:` 除外); 禁全局变量.
- 迁移必须 `uv run alembic revision --autogenerate -m "描述"` 生成, 不手写 revision ID.
- `uv.lock` 被镜像改写后必须 `git checkout -- uv.lock` 还原, 不提交.
- `uv sync` 用 `uv sync --all-extras --all-groups` (单 `--all-extras` 会移除 dev 组).
- 文档改动与代码改动同任务提交; `docs/dev/` 同步更新.

## T1 排除目录的判定原语

**产物**: `src/amane/library/exclude.py` (新)

从 `handlers/delete.py` 上移 `_path_keys` 与 `_matches`, 扩为扫描侧可复用的判定:

```python
def excluded_keys(paths: Sequence[str | Path], *, root: Path | None) -> set[str]:
    """排除项归约为比较键集合; 相对路径按 root 解释."""

def is_excluded(path: str | Path, *, keys: set[str]) -> bool:
    """路径是否落在排除集合内: 与某项相等, 或落在某项之下."""
```

- `handlers/delete.py` 改为导入这两个函数, 行为不变 (既有删除测试必须仍绿).
- `library/__init__.py` 导出新函数.

**验证**: `tests/library/test_exclude.py` —— 表驱动覆盖:

| 输入 | 期望 |
|---|---|
| 相对项 `sorted` + 库根 | 排除 `<root>/sorted` 及其子树命中; `<root>/sorted2` 不命中 |
| 绝对项 `/abs/sorted` | 命中 `/abs/sorted/x.mp4`; 不命中 `/abs/sorted2/x.mp4` |
| 大小写差异 | Windows 下 `SORTED` 与 `sorted` 等价 (`normcase`) |
| 相对项带 `.` / `..` | 归一后判定 |
| 空排除集 | 一律不命中 |

## T2 `Library.exclude_dirs` 列与迁移

**产物**: `src/amane/db/models.py`, `src/amane/db/repos/libraries.py`, `src/amane/api/models/libraries.py`, 新迁移

- `Library.exclude_dirs: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))`
- 迁移: `uv run alembic revision --autogenerate -m "add library exclude_dirs"` (revision ID 由工具生成, 不预指派、不改名).
- `repos/libraries.py` 的 create/update 接受 `exclude_dirs`, 归一化: 去空白、去重、保留序; 空串剔除.
- `api/models/libraries.py`: `LibraryCreateRequest` 与 `LibraryResponse` 加 `exclude_dirs: list[str] = []`.
- `api/routes/libraries.py`: create/update 透传.

**验证**: `tests/db/test_repository.py` 增库排除目录的读写用例; `tests/api/test_libraries.py` 增创建/更新/读回用例; 迁移测试确认列存在且默认 `[]`.

## T3 扫描时跳过排除目录

**产物**: `src/amane/library/scan.py`, `src/amane/handlers/_common.py`, `src/amane/library/cleanup/inventory.py`, `src/amane/handlers/refresh.py`

- `LibraryScan.__init__` 增 `exclude_dirs: Sequence[str] | None = None`, 编译为排除键集合.
- `LibraryScan.is_excluded(path) -> bool`: 路径自身或任一祖先命中排除集合即真; 目录用于下钻前剪枝, 文件用于单文件判定, 共用同一函数.
- `handlers/_common.py::scan_library` (clouddrive 目录扫描的执行体, 经 `route.scan` 调用): 现用 `Path.glob("**/*")`, 该 API 无剪枝参数, 被排除的子树仍会被遍历. 改为手写下钻: 对每个目录先判 `is_excluded`, 命中则整棵子树跳过 (不入库、不产出命中), 未命中则遍历其直接子项. 递归关闭时只取目录的直接子项.
- `library/cleanup/inventory.py::_walk`: 子目录列表构造处, 命中排除的目录不递归、不登记条目、不计为媒体 (与 `.amane_trash` 的处理并列, 但 `undeletable` 不置位 —— 排除目录不是「不可删除的子项」, 只是不参与本次扫描).
- `handlers/refresh.py`: 构造 `LibraryScan` 时传入 `library.exclude_dirs`.

**验证**: `tests/library/test_scan.py`、`tests/handlers/test_common.py`、`tests/library/test_inventory.py` —— 表驱动覆盖: 排除目录下的视频不入库; 排除目录不出现在清理清单; 排除目录内的无效文件不进清单; 非排除目录正常; 递归关闭 + 排除目录并存的组合.

## T4 REFRESH 的子树口径: 失效候选与 SCRAPE 扇出收敛到 `payload.path` 子树

**产物**: `src/amane/handlers/refresh.py`

基线的两处整库口径, 在子目录 REFRESH (`payload.path` 为库根的真子目录) 下都是缺陷:

1. **remove 差集** (第 60/68/76/120 行): `existing` 取全库索引, `seen` 只从 `payload.path` 起的遍历收集 → 范围外的全部索引行落进差集被删除. 基线的全部 REFRESH 创建点都用 `path=lib.path` 所以潜伏; 作业复跑把子目录 REFRESH 变成常规路径后点燃, 多路径作业还会互相删对方的范围.
2. **SCRAPE 扇出** (第 134-159 行): `list_media_files(library_id, status=…)` 无 path 过滤 → 子目录 REFRESH 也为全库 pending 文件派生 SCRAPE. N 条路径的作业复跑对同一文件派生 N 个 SCRAPE (`TaskLink` 的去重键 `scrape:{id}` 只在同一父内生效).

修法 (设计 §3.2 的口径修正, 一个任务内同处实现):

- 失效候选: `payload.path` 为库根时取全部索引行 (与基线一致, 含库根外的陈旧行); 为真子目录时取该子树内的索引行. 候选再减去被 `exclude_dirs` 排除的行.
- SCRAPE 扇出同口径: 库根时扇出全部待刮 (既有行为); 真子目录时只扇出该子树内的待刮.

`patterns` 排除的行**不在保护范围** (设计 §3.2 的语义决策): 整理产物改用 `exclude_dirs` 表达排除后不再触发副作用; 继续用 `patterns` 圈定来源的用户, 其被 patterns 排除的已入库行在 add+remove 下仍会被判失效删除 —— 语义原样保留.

**验证**: `tests/handlers/test_refresh.py` —— 表驱动覆盖:

| 场景 | 期望 |
|---|---|
| 子目录 REFRESH (add+remove) | 范围外索引行保留 (P1-001 回归用例) |
| 子目录 REFRESH + exclude_dirs 排除子树 | 排除子树内索引行保留 |
| 子目录 REFRESH 的 SCRAPE 扇出 | 只扇出范围内 pending (P2-007 回归用例) |
| 整库 REFRESH (path = 库根) | 既有行为不变, 含库根外陈旧行照常判失效 (口径修正不引入回归) |
| 子目录 REFRESH + 库根外陈旧行 | 库根外陈旧行不参与失效判定 (由 ORGANIZE 探活剪枝清理) |
| patterns 排除的行 + add+remove | 索引行删除 (既有语义, 文档化) |
| 非排除目录的文件已从磁盘删除 | 索引行删除 (既有行为不回归) |
| 仅 remove 模式 | 按 `path_exists` 逐条判定, 不遍历 (既有语义) |

## T5 watcher 与 clouddrive 的排除判定

**产物**: `src/amane/scheduler/watcher.py`, `src/amane/scheduler/service.py`

- `FileWatcher.watch` 增 `exclude_dirs` 参数, 传给 `_Handler`.
- `_Handler._matches`: 文件判定前先判其所在目录链是否被排除 (`LibraryScan.is_excluded`, 文件即查祖先链).
- `scheduler/service.py::_scan_for`: clouddrive 路由的 `LibraryScan` 构造点, 传入 `lib.exclude_dirs` (T3 只接线 native 与 REFRESH, clouddrive 路由的构造在这里); `_accept_cloud_file` 判定前先判父目录链是否被排除.

**验证**: `tests/scheduler/test_watcher.py`、`tests/scheduler/test_clouddrive.py` —— 表驱动覆盖: 排除目录下的新文件不回调 `on_file_found`; 云盘排除目录下的新增文件不入库、目录扫描不产出命中; 非排除目录的正常回调.

## T6 `ScanJob` 模型与仓储

**产物**: `src/amane/db/models.py`, `src/amane/db/repos/scan_jobs.py` (新), `src/amane/db/repository.py`, 新迁移

- `ScanJob` 模型 (见设计 §3.1; 不含 `exclude_dirs` —— 排除是库级配置, 设计 §3.4).
- 迁移: `uv run alembic revision --autogenerate -m "create scan_jobs table"`, 其 `down_revision` 链到 T2 实际生成的 revision (串行执行, `uv run alembic heads` 须单头).
- 仓储: `create_scan_job` / `get_scan_job` / `list_scan_jobs(library_id)` / `update_scan_job` / `delete_scan_job`.
- `paths` 与 `patterns` 的归一化: 去空白、去重、空串剔除; `paths` 必须是库下子目录 (建作业时校验, 越界抛 `ValueError` → 422).

**验证**: `tests/db/test_repository.py` 增作业的增删改查用例 (含越界路径被拒).

## T7 作业的 API

**产物**: `src/amane/api/models/scan_jobs.py` (新), `src/amane/api/routes/scan_jobs.py` (新), `src/amane/api/routes/__init__.py`, `src/amane/api/app.py` (或路由注册处)

- 请求模型: `ScanJobCreateRequest` / `ScanJobUpdateRequest` / `ScanJobResponse` / `ScanJobRunResponse`.
- 端点 (7 个): `GET /api/scan-jobs?library_id=N`、`POST /api/scan-jobs`、`GET /api/scan-jobs/{id}`、`PATCH /api/scan-jobs/{id}`、`DELETE /api/scan-jobs/{id}`、`POST /api/scan-jobs/{id}/run`、`GET /api/scan-jobs/{id}/runs`.
- 复跑: 为作业的每个 `path` 提交一个 REFRESH (payload 含 `scan_job_id`), `scan` 取 `{add, remove}`, `scrape` 按 `scrape_pending` 取 `{pending}` 或空集, `use_cache` 按作业设置. 多路径复跑不互删对方范围、不重复派生对方的 SCRAPE (T4 的子树口径保证).
- `paths` 为空时, 复跑提交一个整库 REFRESH (`path` 留空).
- `last_run_task_id` 记第一个任务的 id; `runs` 端点按 payload 的 `scan_job_id` 查询历史.

**验证**: `tests/api/test_scan_jobs.py` —— 表驱动覆盖: 创建/读取/修改/删除; 复跑产生预期数量的 REFRESH 且 payload 带 `scan_job_id`; 双路径作业复跑后两路径的既有索引行均保留 (P1-001 的作业级回归用例); 复跑的 SCRAPE 总数 = 各路径范围内 pending 之和; `runs` 返回历史; 越界路径 422.

## T8 REFRESH payload 增 `scan_job_id`

**产物**: `src/amane/handlers/models.py`

- `RefreshPayload` 增 `scan_job_id: int | None = Field(default=None)`.
- 校验: 非空时该作业必须存在且属于同一 library (经 T6 的 `db/repos/scan_jobs.py` 查询).

**验证**: `tests/handlers/test_refresh.py` 增 payload 解析用例 (作业存在/不存在/跨库).

## T9 库配置的排除目录与作业的前端

**产物**: `web/src/components/library/library-form.tsx`, `web/src/components/library/library-actions.tsx`, `web/src/i18n/locales/{en,zh-CN}/settings.json`, `web/src/i18n/locales/{en,zh-CN}/library.json` (既有命名空间, 不新建), 新增作业面板组件

- 库表单新增「排除目录」输入 (每行一条, 相对库根或绝对路径).
- 库页面新增「扫描作业」面板: 列表、新建、复跑、删除.
- i18n 键齐全 (中英), `fields.scraping.site_config.$.user_agent` 一类的编译期检查须通过.

**验证**: `pnpm check` (tsc + lint) 全绿; i18n 键对齐检查通过.

## T10 文档同步

**产物**: `docs/dev/task-system.md`, `docs/dev/watcher.md`, `docs/dev/organize.md`, `docs/dev/data-model.md`, `docs/user/libraries.md`, `docs/user/organize.md`

- `docs/dev/task-system.md`: REFRESH 的 `scan_job_id` 字段; 失效候选与 SCRAPE 扇出的 `payload.path` 子树口径; 排除目录在扫描遍历中的判定位置; 排除路径不参与失效判定的语义.
- `docs/dev/watcher.md`: watcher 的排除目录判定 (native 事件链与 clouddrive 路由).
- `docs/dev/data-model.md`: `ScanJob` 表与 `Library.exclude_dirs` 列.
- `docs/dev/organize.md`: 排除目录与整理产物的关系.
- `docs/user/libraries.md`: 「排除目录」的用户说明; 扫描作业的使用方式; 既有「整理产物在库内」一节与本轮内容合并压缩 (该节对 `patterns` 白名单副作用的 warning **保留**, 不删除 —— 本轮消除的是「改用 exclude_dirs 表达排除」的用户的副作用).
- `docs/user/organize.md`: 整理产物落在库内子目录时建议配排除目录.

按 AGENTS.md 的「先精简再加」: `docs/user/libraries.md` 既有「整理产物在库内」一节 (本轮前新增, 16 行) 与本轮内容重叠, 合并压缩, 不叠加.

**验证**: `uv run mkdocs build --strict` 无新告警; 文档中引用的符号名在实际代码中存在.

## T11 全量门禁与实机验收

- `uv run pytest tests/ -q -n logical --dist worksteal` 全绿.
- `uv run pyright` 0 errors; `uv run ty check` 全绿; `uv run ruff check` / `ruff format --check` 全绿.
- `pnpm check` 全绿.
- `just generate` 后 openapi 与前端 client 零漂移.
- `uv.lock` 零改动.
- 实机: 部署环境建库 → 配排除目录 → 放文件 → 扫描 → 验证 (a) 输出子目录不被重复入库, (b) 排除目录下的索引行与子目录复跑范围外的索引行在 add+remove 后均保留, (c) 多路径作业复跑不互删、SCRAPE 不重复派生, (d) 作业历史可查.

## 任务依赖

```
T1 (原语) ─> T2 (列与迁移) ─> T3 (扫描跳过) ─> T4 (子树口径) ─> T5 (watcher+cloud) ─> T6 (模型/仓储/迁移)
                                                                                ─> T8 (payload+校验) ─> T7 (API) ─> T9 (前端) ─> T10 (文档) ─> T11 (门禁)
```

- T1 是 T3/T4/T5/T8 的共同前置 (判定原语与 payload 结构).
- T2 与 T6 各产一个迁移, 串行执行 (T6 的 `down_revision` 链 T2) 避免 Alembic multi-head.
- T8 依赖 T6: `scan_job_id` 的存在性与同库校验要查 `scan_jobs` 表, 测试也要先能建作业.
- T4 与 T5 文件不相交 (refresh.py vs scheduler/), T3 之后可并行.
- T9 依赖 T7 的 API 与 T2 的库字段.
- T10 依赖 T1–T9 的最终符号名.
- T11 依赖全部.
