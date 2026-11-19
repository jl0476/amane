# 站点源插件分发目录

本目录存放**站点来源插件**的源码, 供部署时安装到 `{data_dir}/plugins/sources/<插件 id>/`.

- 宿主只扫描 `{data_dir}/plugins/sources/`, 因此本目录里的插件**不会**被宿主自动发现
  (`tests/plugins/test_site_plugins.py::test_plugins_dist_not_scanned_by_host` 钉住这一点).
- 部署路径: `POST /api/plugins` (zip 载荷或服务器目录路径) → 宿主落盘 → 重新扫描 →
  `CrawlerFactory` 构建 provider.
- 每个插件目录的 `plugin.py` 导出名为 `Plugin` 的类, 继承 `amane.plugin` 的 `FilmSourcePlugin`.
  插件只从 `amane.plugin` 导入类型与契约, 不导入宿主内部模块.
- 站点地址 (cookie / 代理 / 浏览器渲染) 走 `scraping.site_config.<插件 id>`, 不在插件自己的
  配置里; 插件配置只放站点个性化参数.

## 目录清单

| 插件 id | 站点 | 类型 | 说明 |
| --- | --- | --- | --- |
| `mdou.madou` | 麻豆社 (madou.club) | `chinese` | [README](mdou.madou/README.md) |
| `mdou.madouqu` | 麻豆区 (madouqu.com) | `chinese` | [README](mdou.madouqu/README.md) |

未实现的来源与原因见 [ABANDONED.md](ABANDONED.md).
