# P7 出站通知与 MDC 配置搬迁 — 实现计划

设计规格: `docs/superpowers/specs/2026-11-21-mdc-p7-notify-config-design.md`

基线: `feat/mdc-p7-notify` @ `08c4b2b` (P6 implementation PASS 版本), worktree `/data/u01/workspace/amane-p6`.

## 全局约束

- 与 P6 相同: TDD 先行 / 表驱动 / 完备类型标注 / 禁反射 / 禁内部导入 / 迁移走 autogenerate / uv.lock 镜像噪声还原 / 凭据不进仓库不在对话回显.
- 通知发送**不得影响任务终态**: 发送失败仅记 warning.

## T1 `notifications` 配置节

**产物**: `src/amane/config/manager.py`, API schema 收口

- `NotificationEndpoint` / `NotificationsConfig` (设计 §3.1) 定义于 manager.py, `HotSettings.notifications` 注册.
- 校验: method 白名单; `body_template` 非空时 Jinja2 沙箱编译 (复用 `organize/template_jinja.py` 的 SandboxedEnvironment); url 非空; timeout 范围.
- `model_config = {"extra": "forbid"}` 与其余节一致; `just generate` 后 schema 无手改.

**验证**: `tests/config/test_notify_config.py` —— 表驱动: 合法节 / 模板语法错误拒绝 / method 非法拒绝 / categories 非法值拒绝 / 默认关闭.

## T2 通知发送器与 worker 挂钩

**产物**: `src/amane/notifications/__init__.py` + `src/amane/notifications/notifier.py`, `src/amane/scheduler/worker.py`, `src/amane/app/runtime.py` (组装), `src/amane/app/bootstrap.py` (注入)

- `TaskNotifier(repo, get_hot)`: `notify_task_finished(task, *, success, error, started_at, duration)`.
  - 读热配置 → 过滤 enabled / events / categories (task_type 必须 SCRAPE) → 构造变量 (§3.3; repo 补 source_path/number/title 等, 查询失败按缺变量) → 逐 endpoint 渲染 URL+body → `WebClient.request(method, url, headers, data=渲染文本, timeout=…, use_proxy=…, max_attempts=1)` → 非 2xx 与异常均 warning. body 经 `data=` **原文发送** (经 `json=` 会把渲染字符串双重 JSON 编码, 飞书收到字符串字面量); 内置默认头 `Content-Type: application/json`, endpoint `headers` 可覆盖.
  - GET 不带 body; body_template 为 None 不发送 body.
- worker: 成功分支与两个失败分支在终态落库后调用 `self._notifier.notify_task_finished(...)` (notifier 可为 None —— bootstrap 未注入时跳过); 内部异常全部吞掉记 warning.
- runtime/bootstrap 组装: notifier 持有 repo 引用; `WebClient` 复用 runtime 的实例.
- 内部发送按 endpoint 逐个, 单个 endpoint 失败不影响其余.

**验证**: `tests/notifications/test_notifier.py` —— 表驱动: enabled=false 不发 / event 过滤 / categories 过滤 (censored 命中, chinese 不命中) / 缺变量渲染空串 / URL 模板渲染 / GET 无 body / 端点间隔离 / WebClient 异常不冒泡. WebClient 以桩替代 (capture 参数), 断言 method/url/headers/data(渲染文本).

## T3 worker 挂钩回归

**产物**: `tests/scheduler/test_worker_notify.py`

- 真实 Worker + SCRAPE 失败任务 (番号无来源) → notifier 桩收到 failed 事件且 duration/error_message 就位; 任务终态不受发送失败影响 (notifier 桩抛异常 → 任务仍 failed 落库).
- 成功任务 → finished 事件.

**验证**: 上述用例全绿; `pytest tests/scheduler/ tests/notifications/ -q` 全绿.

## T4 MDC 配置搬迁

**产物**: `.superpowers/review-loop/p7-notify/migrate_mdc_config.py` (一次性脚本, gitignore 目录不入库), 部署 `config.toml` 与识别词表的变更

- 脚本读 `/data/u01/docker_data/mdc/config/config.json` 与部署 `/data/u01/apps/amane/data/config.toml`:
  - 按 §4 映射表写 config.toml (用 **tomlkit** 保留既有键序与注释; tomli_w 不保格式会丢注释).
  - `content_routes` 不在写入集合内 (用户明确顺序不动).
  - `parser.uncensored_prefixs` → 21 条 `repo.create_parse_rule(scope_type=PARSE_RULE_SCOPE_GLOBAL, scope_id=0, kind=RuleKind.NUMBER_KEYWORD, content_type=ContentType.UNCENSORED, pattern="r:^(?i)<前缀>")` (幂等: 先查存在性; `r:` 前缀走 RE2 正则, `^` 锚定 + `(?i)` 保持 MDC 前缀语义与大小写不敏感 —— 无 `r:` 会按字面子串匹配而永不命中).
  - `metadata.flaresolverr` → `network.browser.backend="solver"` + `network.browser.solver_url` (去 `/v1` 后缀).
  - `system.scrape_thread_count` → `worker.concurrency=1`.
  - `naming` → `syntax` 保持 native; `video_template` = 设计 §4 重写模板 (两段复现 MDC 布局: 中文显示目录 + 短标记文件名); `category_mapping` 按 §4 映射.
  - `download` → `scraping.download_resources=["poster", "thumb"]` (写入后断言成员 ∈ DownloadableResource 枚举值).
  - `webhook` → `notifications` 节 (categories 映射, body_template 原文).
  - provider 的 `cookies` 是报头字符串 (形如 `a=b; c=d`), 搬到 `site_config.<id>.cookie` 时按 `; ` 拆分为 dict.
  - dry-run 模式打印将写入的键 (凭据打码); `--apply` 实写.
- 凭据流转: MDC config.json → 部署 config.toml, 全程本机文件, 不进仓库 / 不在对话回显.

**验证**: dry-run 输出人工核对; 应用后 `HotSettings` 加载校验通过 (服务重启健康检查); parse_rules 表行数核对 + 经 `ParseRuleSet` 对样例番号断言前缀匹配 (`PT-123` → uncensored, `MIDV-123` 不误伤); `git status` 确认仓库无凭据泄漏.

## T5 文档

**产物**: `docs/dev/config.md` (notifications 节登记), `docs/dev/task-system.md` (worker 挂钩一句), `docs/user/notifications.md` (新), `docs/user/index.md` (登记), `docs/user/scraping.md` (指向)

- 用户文档含: 配置结构、飞书配置示例 (msg_type text 模板)、变量表 (§3.3)、触发事件与分类过滤说明、发送失败语义 (只记日志).

**验证**: `uv run mkdocs build --strict` 无新告警; 引用符号存在.

## T6 全量门禁与实机验收

- 全量 pytest / pyright 0 errors / ruff / pnpm check / `just generate` 零漂移 / `alembic heads` 单头.
- 实机: 部署重启 → 构造失败刮削 (不存在的番号, content_type=censored) → 飞书群收到与 MDC 同文案的通知 → 内容路由顺序核对 (迁移前后 diff 仅非 content_routes 键) → 成功刮削不触发 failed 通知.
- 实机 (naming 对齐): cracked × 中字 × 1080p 样本整理后, 产物目录与文件名和 MDC 现网产物逐字对照 (`【{actor}】ABC-123-无码破解-中字-(1080P)/ABC-123-U-C.mp4`); censored 无字幕样本确认回退形状 (纯番号文件名、目录段无类型段).

## 任务依赖

```
T1 (配置节) ─> T2 (发送器+挂钩) ─> T3 (挂钩回归) ─> T4 (配置搬迁) ─> T5 (文档) ─> T6 (门禁+实机)
```

串行: T2 依赖 T1 的配置节; T4 依赖 T1 的节定义与 T2 的加载路径; T6 依赖全部.
