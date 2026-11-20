# 站点源插件分发目录

本目录存放**站点来源插件**的源码, 供部署时安装到 `{data_dir}/plugins/sources/<插件 id>/`.

- 宿主只扫描 `{data_dir}/plugins/sources/`, 因此本目录里的插件**不会**被宿主自动发现
  (`tests/plugins/test_site_plugins.py::test_plugins_dist_not_scanned_by_host` 钉住这一点).
- 部署路径: `POST /api/plugins` (zip 载荷或服务器目录路径) → 宿主落盘 → 重新扫描 →
  `CrawlerFactory` 构建 provider.
- 每个插件目录的 `plugin.py` 导出名为 `Plugin` 的类, 继承 `amane.plugin` 的 `FilmSourcePlugin`.
  插件只从 `amane.plugin` 导入类型与契约, 不导入宿主内部模块.
- 站点地址 (cookie / 代理 / User-Agent / 浏览器渲染) 走 `scraping.site_config.<插件 id>`, 不在插件自己的
  配置里; 插件配置只放站点个性化参数.
- **User-Agent**: 宿主请求栈的浏览器指纹 UA 全是 macOS, 部分站点按 UA 判别 (对 macOS UA 返回空壳页).
  这类站点需在 `scraping.site_config.<插件 id>.user_agent` 给出可用的 UA; 插件只逐请求显式传参.

## 装载契约

宿主装载层只认两样东西: 插件目录里的 `plugin.py`, 以及其中名为 `Plugin` 的类.
**没有 manifest 契约** —— 插件 id 由 `Plugin.descriptor().id` 给出, 不读任何清单文件.
各插件目录里的 `README.md` 是**说明文档**, 宿主不解析它.

## 分发内容

安装 API 按目录整体复制, 因此 `fixtures/` (录制页面脱敏后的夹具) 一并分发.
夹具只供仓库内的解析测试使用, 运行时**不读取** —— 夹具里的页面是录制时的快照, 不是实时页面.

## 门禁

本目录的源码与宿主代码受同一套门禁约束: `ruff` / `pyright` / `ty` 都覆盖 `plugins-dist/`
(`Justfile` 的 `CHECK_DIRS` 与 `pyproject.toml` 的 `[tool.pyright] include` / `[tool.ty] src`).
插件目录名带点 (`mdou.madou`), 不是合法 Python 包名, `ty` 静态解析不了插件之间的相对导入 ——
插件因此在 `if TYPE_CHECKING:` 分支里改用绝对导入, 运行期仍走相对导入. 这样 `ty` 能解析到基类,
成员访问等类型检查照常生效, 无需豁免任何规则.

## 目录清单

| 插件 id | 站点 | 类型 | 说明 |
| --- | --- | --- | --- |
| `carib.caribbeancom` | カリビアンコム (caribbeancom.com) | `uncensored` / `amateur` | [README](carib.caribbeancom/README.md) |
| `hbox.hbox_jp` | HBOX.JP (hbox.jp) | `censored` / `amateur` | [README](hbox.hbox_jp/README.md) |
| `mdou.madou` | 麻豆社 (madou.club) | `chinese` | [README](mdou.madou/README.md) |
| `mdou.madouqu` | 麻豆区 (madouqu.com) | `chinese` | [README](mdou.madouqu/README.md) |
| `missav.miss_av` | MissAV (missav.fans / missav.media) | `censored` / `uncensored` / `amateur` / `fc2` / `chinese` | [README](missav.miss_av/README.md) |

未实现的来源与原因见 [ABANDONED.md](ABANDONED.md).
