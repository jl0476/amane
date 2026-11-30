# 演员名映射自动同步 设计规格

日期: 2026-11-30 · 状态: R1 评审完成 (P1×0 / P2×2 已修 / P3×4 并入实现注意), 可进实现计划

## 1. 背景与目标

`metadata.actors` 存站点原文 (通常日文, 如 `七海ティナ`), NFO `<actor>/<tag>`、目录模板 `{actor}`、演员页展示的都不是中文。MDC 系靠静态映射表 (`mapping_actor.xml`) 输出中文名; Amane 当初 P7 明确不搬。本设计补上: **接入两个社区映射数据源, 周期自动同步, 把演员展示名归一到简体中文**。

不做 LLM 翻译 (用户已裁定)。不做繁中/其他语言切换 (表里有 zh_tw, 先只消费 zh_cn; 字段保留扩展位)。

## 2. 数据源

| 源 | URL (raw) | 规模 | 更新节奏 | 结构 |
|---|---|---|---|---|
| **jam** = li-peifeng/Jav-Actors-Mapping (主) | `https://raw.githubusercontent.com/li-peifeng/Jav-Actors-Mapping/main/actor-mapping.xml` | 8.75MB / 27,986 组 | 周更 (11-27 刚更新) | `<actor><a zh_cn zh_tw jp keyword page_id tmdb_id verified bio_graphy/>…</actor>` |
| **mdc** = longyudev/mdcx-new (辅) | `https://raw.githubusercontent.com/longyudev/mdcx-new/master/resources/mapping_table/mapping_actor.xml` | 864KB / ~5.3k 组 | 仓库内维护 | `<actor id zh_cn zh_tw jp keyword href …/>` |

两源共同语义: **一组 = 一名多形等价** (zh_cn 展示名 + jp/keyword 等全部可出现形式)。

**许可与分发**: 两源均无明确开放许可 (jam README 声明「仅适用于 AVdb」)。因此 **amane 不内置、不分发数据**; 数据以「用户配置的数据源」身份在用户实例上拉取落盘 (`data_dir/actor-mapping/`), 与 gfriends 头像库同一先例。

## 3. 存储模型

不建独立映射表——映射的落地态就是既有 `Actor` / `ActorAlias`:

- 同步把每组落成: `Actor.name = zh_cn` (展示名), `jp` + `keyword` 逐个进 `ActorAlias(name)` 挂到该 Actor
- 已存在的同名 Actor 按 §5 调和合并, 不产生重复实体
- 同步状态 (每源: 上次成功时间 / 上次内容 hash / 条数) 存新表 `actor_mapping_sources`, 同时是「源是否启用」的配置载体
- 来源字段省略: 撤销/重放都通过重跑同步达成, 无需溯源

`metadata.actors` 改写为归一名 (见 §5), 站点原文双轨由 `metadata.raw` 已有的各站点 actors 承担, 不新增字段。

## 4. 同步机制

- **触发**: schedules 系统新增周期任务类型 `ACTOR_MAPPING_SYNC` (默认每天一次); 另提供手动入口 (设置页「立即同步」按钮 → 同类型一次性任务)。实现注意: 任务类型是 `TaskType` + `RoutineType` 双枚举 (cron 按 RoutineType 分派), 新增需同时改两枚举 + worker 分派 + API Literal + task_resolve 联合 + notifier 过滤, 约 8 处; `sync_schedule` 落 schedules 表 (库级 cron), 不再单设配置字段
- **流程**: 逐源 GET raw URL (经网络层, 走代理配置) → 解析 → 与另一源按展示名并集合并 (冲突时 jam 优先, 因 verified 标记与周更质量; mdc 补 jam 没有的组) → 调和落库 (§5) → 更新源状态
- **失败隔离**: 单源失败不影响另一源; 两源都失败保留上次落地态, 任务 failed + 通知 (通知面本就只发刮削任务的问题顺带扩展到该任务类型, 见 §7)
- **规模**: 27,986 组的调和在 SQLite 上分批事务 (每 500 组一提交)。实现注意: 组级复用 `merge_link_facets` (session 级函数, 直调不走 repo 包装——repo 版逐次 commit) 会每次全表重读治理规则, 批量须控制重读次数; 无命中组的逐名新建随后折叠应一次性完成。耗时按批量口径实测为准, 目标分钟级; 放 worker 任务而非请求内

## 5. 调和语义 (核心)

每组 (名字集合 N = 组内全部名字: zh_cn / zh_tw / jp / keyword 逐个拆分):

1. 只读收集 N 中每个名字命中的既有 Actor (展示名精确 + 别名表)
2. 命中 **恰一个** Actor → 生效: 展示名经 ``rename_link_facet`` 归一为 zh_cn
   (别名交换与链接行 ``metadata.actors`` 回写是其内建语义), 组内其余名字补进
   别名表 (已存在跳过)
3. 命中 0 个 → 跳过 (目录不预注册; 等条目经刮削出现后, 下一轮同步收敛)
4. 命中 ≥2 个 → 跳过并记歧义 notice —— 自动合并可能销毁用户刻意分开的实体
   (facet 合并删除源实体), 与读侧「歧义保持原文」同口径; 想合并的用户走演员
   治理手动做

4. 幂等: 重跑同内容时各步均为无动作

**边界**: 两源展示名冲突 (共享名字但 zh_cn 不同) 在合并阶段整组跳过 (jam 优先,
记 notice), 见 §4。不自动合并实体是本设计的保守取舍 (与 MDC 行为一致 —— MDC
也只换输出名, 不合并库内实体)。

## 6. 刮削时的应用 (持续生效)

落点在 **ScrapeHandler** (aggregate 层无 DB 会话): 取聚合结果组装 metadata 的字段段 (`handlers/scrape.py` 的 actors 提取处) **之前**, 对 `FilmActor.name` 逐名做**只读**别名反查 (`lookup_actors_by_name`, 不用会新建实体的 `resolve_actor_by_name`): 唯一命中 → 改写为展示名; 多命中 (共享别名歧义) 或无命中 → 保持原文。须先于性别映射提取。同步灌入的别名使新刮削天然命中, 无需等下一轮同步。

## 7. 配置与界面

- 设置新增 `actor_mapping` 节: `enabled` (默认 false, 不拉取不同步)、`sources` (两源各含 enabled + url 可覆盖)、`sync_schedule` (默认每日)
- 手动改名已有治理入口, 不新增; 映射来源不做展示标识 (来源不落库, 见 §3)
- 任务详情: 同步任务复用任务页展示 (计数: 组数/新建/合并/改名/回写行数)

## 8. 不做

- LLM 翻译 (用户裁定)
- 内置/分发映射数据 (无许可; 用户实例自行拉取)
- 繁中/英文展示切换 (数据保留 zh_tw, 旋钮后置)
- bio_graphy / page_id / tmdb_id 的落库利用 (数据在源里, 先不消费; page_id 后续可接 JavDB 演员页链接)

## 9. 验收

- 单元: 两源解析器 (格式各一)、调和语义 (新建/改名/合并/幂等/冲突跳过)、聚合期归一
- 集成: 双源样例端到端同步 → Actor/Alias/metadata.actors 三处落地断言
- 实机: 对部署实例跑一次同步, 抽查 `七海ティナ→七海蒂娜`、`楓カレン→枫可怜`; 重跑幂等; 关源后 Actor 不受影响
