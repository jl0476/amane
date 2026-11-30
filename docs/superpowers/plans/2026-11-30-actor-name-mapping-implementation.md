# 演员名映射自动同步 实现计划

日期: 2026-11-30 · 规格: [2026-11-30-actor-name-mapping-design.md](../specs/2026-11-30-actor-name-mapping-design.md) (R1 P1×0, P2×2 已修)

## 任务分解

| # | 任务 | 关键文件 | 验收 |
|---|---|---|---|
| T1 | 双源解析器: jam (group/a 属性式) 与 mdc (actor id 属性式) 各一, 产出统一 `MappingGroup(zh_cn, zh_tw, jp, aliases, source)` 流; 冲突合并规则 (jam 优先, mdc 补缺, 冲突组跳过记 notice) | 新模块 `src/amane/actors/mapping.py` | 表测试: 两源样例字节各一 + 冲突组跳过 + 空文件/坏 XML |
| T2 | 同步调和: 拉取 (WebClient, 走代理) → 逐组解析 → `resolve_actor_by_name`/`lookup_actors_by_name` 收集命中 → `merge_link_facets` (session 级直调, 自管事务, 每 500 组一提交; 治理规则重读按批量控制) → 展示名改 zh_cn + 其余名收 `ActorAlias` → `metadata.actors` 回写 (去重保序) → 源状态表 `actor_mapping_sources` 更新 | 同模块 + `src/amane/db/repos/actor_mapping.py` | 调和矩阵测试: 新建 / 改名 / 合并 (两实体同组) / 幂等重跑 / zh_cn 撞它组展示名 / 目录不在盘不炸 |
| T3 | 任务类型 `ACTOR_MAPPING_SYNC`: `TaskType` + `RoutineType` 双枚举、worker 分派、API Literal、task_resolve 联合、notifier 过滤 (~8 处); 结果模型 (组数/新建/合并/改名/回写/notice); 手动触发 `POST /tasks` 即可 + schedules 接线 | `src/amane/enums.py` · `scheduler/` · `api/models/tasks.py` · `handlers/` | 端到端: 提交 → worker 跑 → result 计数断言; 422/失败隔离 |
| T4 | 刮削层只读归一: ScrapeHandler 的 actors 提取段**之前**, `FilmActor.name` 逐名 `lookup_actors_by_name` 唯一命中改写 (多命中/无命中保持原文), 先于性别映射 | `src/amane/handlers/scrape.py` | 表测试: 唯一命中改写 / 歧义保持 / 无命中保持 |
| T5 | 配置节 `actor_mapping` (enabled=false 默认 / sources 各自 enabled+url / schedule 落 schedules 表) + 设置页节 + i18n + 手动「立即同步」入口 | `config/manager.py` · `web/` | schema 渲染 + 默认 false 不拉取 |
| T6 | 文档: `docs/user/actors.md` (或既有人物文档) + `docs/dev/` 对应行 + roadmap 勾掉 actor mapping | docs/ | — |
| T7 | 部署: build + 重启 + 实机 (启用源 → 同步 → 抽查 `七海ティナ→七海蒂娜` / `楓カレン→枫可怜`; 重跑幂等; 关源 Actor 不动) | — | 实机清单逐项 |

## 实现注意 (R1 P3 并入)

- `merge_link_facets` 是 session 级公开函数, 直调 + 自管事务; repo 包装逐次 commit 不满足分批
- 治理规则全表重读发生在每次 merge/rename 内, 批量同步控制在每 500 组一读
- `metadata.actors` 回写发生在 metadata.py 写库段之前 (持久化已核实)
- 任务 id 会复用 / app.log 时间戳是 UTC / SPA 直出 web/dist hashed 资产免重启

## 验收口径 (规格 §9)

单元 (T1/T2/T4) + 集成 (T3) + 实机 (T7)。存量回填即同步任务自身的调和范围 (全库 media_files 的 actors 由归一名落定后自然覆盖; 已挪走的旧库条目路径失效不阻碍 actors 回写——回写只动 metadata 行)。
