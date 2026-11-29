# 整理 (ORGANIZE)

> 源码: `handlers/file.py::OrganizeHandler` (任务入口) 与 `organize/` (落盘单元); 本文只记跨模块契约与边界.
> 协议步骤与失败分支的完整定义见 `organize/overwrite.py` 模块 docstring, 本文不重复.

## 落盘链路

任务入口解析一次生效配置 (`handlers/file.py::resolve_effective_config`, 规格 3.1.3) 后,
`execute_file_operations` 依次执行: `target_state` 预检 → 图片 → 落盘 (`execute_organize`) →
链接 → NFO → 字幕 → `commit_organized_media_file` (索引提交). 路径渲染只有一份实现
(`organize/path_templates.py::resolve_paths` / `resolve_sidecar_paths`), 落盘与清理清单共用;
`{category}` 的映射与规则由调用点注入这两个函数, 生产调用点四处 (命名试算 / NFO 重写 /
整理 handler / 清理足迹反解), 未注入时 `{category}` 回退内容类型枚举值 — 新增调用点必须
注入生效 NamingConfig 的两字段, 否则解析静默降级.
NFO 单独重写端点 (`api/routes/metadata.py::rewrite_nfo`) 消费同一入口 (只写 NFO, 其它模板即使无效也不阻断
—— 图片三项**逐个**求值, 一项坏掉只丢它自己那个元素): 以 `MediaFile.path` 与持久化的 `link_path` 为基准,
不重算视频与链接位置, 生效配置按各文件归属库合成.
NFO 的图片元素写**库内实际文件** (相对 NFO, `media/nfo.py::NfoImagePaths`): 元数据里的图片地址是内部
引用 (`/api/resources/<hash>`) 或站点外链 —— 前者对本机 API 有意义, 后者让媒体服务器每次重新下载,
两者都不是媒体服务器能消费的文件引用. 库内文件不存在时: 内部引用跳过该元素, 站点外链仍写. 图片文件名带
`{video_name}` 前缀, 与 NFO 同名同目录, 媒体服务器直接取同目录文件; `fanart` 是封面的字节副本, 未复制
封面时该元素不写出.
`<tag>` 的动态附加标签 (`media/nfo.py::_additional_tags`) 与图片元素同一调用点契约: 条目级来源取
metadata, 文件级 (分辨率 / 马赛克 / 中字) 取调用方传入的 `FileInfo`, 整理与 NFO 重写各传自己解析
的那份, 缺省时文件级三类不写; 开关全关是默认 (输出与旧版逐字节一致), 旧 list 形状由配置层迁入 literal 档.
整理落盘后**逐条自检** (`organize/verify.py::verify_artifacts`): 只核对流程确实写过的产物 (视频 / NFO /
本轮复制的图片, 集合来自 `PlacedImages.written`), 判定存在 / 非 0 字节 / 图片文件头可识别 / NFO 图片引用
在盘; 问题汇入 `OrganizeResult.verify_issues` (封顶同 conflicts). 刮削侧本来就没图不算整理缺陷, 不入清单.
落盘**之后**才发生的丢失 (云盘同步滞后等) 由库级巡检抓: `GET /libraries/{id}/verify` 只读遍历库根,
逐目录核对四件套 / NFO 引用 / 孤儿目录 / 登记路径在盘, 问题封顶 `VERIFY_ISSUE_LIMIT`; 网盘挂载上
是重操作, 按需调用. 任务域定向巡检 `GET /tasks/{id}/verify` 只扫该任务
`OrganizeResult.organized_dirs` 记录的目录 (秒级), 非整理任务或旧结果无该字段时 422.

## 模板引擎 {#template-engines}

命名模板按 `naming.syntax` 分派到双语法后端 (规格 3.2.1), 接口为 `organize/backend.py::TemplateBackend`
(render / validate / describe): native 后端 (自研语法, 占位符 `{name}`) 包装 `organize/template.py`
的 PathEngine, validate 委托 `validate_template`; jinja 后端 (`organize/template_jinja.py`, 变量
`{{ var }}` 与语句 `{% if %}`) 用 SandboxedEnvironment 渲染, `default` / `truncate` / `split`
filter 自建 (原生 default 只对 undefined 生效, 覆盖不了空串与 "Unknown"; 原生 truncate 按字符
计数并追加省略号), 其余 filter 用原生, `cd?` 等 4 个占位符写作改名后的 Jinja 变量
(`VARIABLE_MAP`), 条件与「有值」判定和 native 一致, 变量缺失渲染为空串而 native 回退 `Unknown`
(有意差异; 注册表管线 (调用方携带插件占位符注册表) 下两侧都把缺失名保留字面量并记 warning,
见 `organize/template.py::_keep_unknown_literals`). 两后端的路径输出共用段规范化与
`template.py::resolve_rendered` 逃逸防护. 附属模板未设置时按生效语法回退各自内建默认 (`path_templates.py::sidecar_template`), schema 下发
(`api/models/libraries.py::path_template_schema`) 与渲染回退共用 `sidecar_defaults` 一份取值.

## 覆写协议 (规格 3.4.2)

分派与协议分离: `execute_file_operations` 的 `OCCUPIED` 预检按 `common.overwrite_video` 分派
(False 维持现状记 `CONFLICT` 跳过; True 进入 `organize/overwrite.py::overwrite_target`),
前置检查 (目标在库内、是视频、不同于源) 是该预检的延伸; 覆写与跳过共用同一次预检.
`common.overwrite_image` 只影响图片写入: False 时目标已有图片跳过并计入结果 `skipped`, 水印随之保持原样 — 叠印只作用于本轮写出的产物 (分派契约见 [task-system.md](task-system.md) 封面角标).

- 提交点 = 目标路径上出现新内容 (`os.replace` 返回成功). 提交点之前失败回滚 (备份还原 + 删
  journal 行); 之后任何失败都不删除目标 —— MOVE 模式下源内容的副本此时只在目标路径上.
- journal (`organize_journal` 表) 是磁盘操作无法进入数据库事务的唯一持久凭据: 阶段 A 独立提交;
  索引接管与 `phase=committed` 在同一个数据库事务内 (`db/repos/organize_journal.py::
  takeover_overwrite_target`), 不存在「索引已接管、journal 未推进」的中间态.
- 指纹 = (path, oshash, size), 恢复时三字段全等才命中, 没有 NULL 跳过分支: SQLite 无
  `AUTOINCREMENT`, id 会被复用, journal 的 `source_file_id` / `target_file_id` 只是线索不是身份.
  阶段 A 现场补算 (`compute_oshash` + stat) 后 journal 指纹恒非空.
- 备份与临时文件名带任务 id (`<目标名>.amane-overwrite-<任务id>` / `.amane-tmp-<任务id>`);
  同一目标同时刻至多一条进行中的覆写, journal 行在案即对后续请求记 `CONFLICT`.

## 中断恢复

恢复入口是 `organize/overwrite.py::recover_organize_journals` (矩阵见模块 docstring), 两处调用:
`AppRuntime` 初始化时安排一次全量扫描; `execute_file_operations` 在占用判定前对命中 journal 的
目标就地恢复 —— 占用判定与覆写分派都基于恢复后的磁盘事实. 身份判定用指纹三字段全等
(按 id → path 次序找候选, 后置复验放行 `path` 已等于 `target_path` 的行, 视为接管已完成);
目标有效性用同一份 journal 指纹对目标现场重算判定. 恢复失败一律保留 journal 行写 `last_error`
交人工处理, 各步幂等, 下次启动或下次整理同一目标时重试.

## 链接路径持久化

`MediaFile.link_path` 记录链接的落盘位置: `execute_file_operations` 在 `create_video_link`
返回 PLACED 后写入实际落盘路径, 对外经 `api/models/media.py::MediaFileResponse` 暴露.
`resolve_paths` 每次按当前模板重渲染, 结果不是历史落盘位置, 读取侧 (NFO 重写等) 以该列为准;
链接文件已不存在时按无链接处理, 不改写该列.

## 导入边界

`organize/overwrite.py` 不得被 `amane.db` 侧导入: `db.models` 已经导入 organize 包, 反向依赖成环.
因此 `Repository` / `MediaFile` 在该模块只进 `TYPE_CHECKING`; 经 `organize/__init__` 导出是安全的.
