# 麻豆社 (madou.club) 来源插件

影片元数据来源, 供国产 (`chinese`) 类型路由使用.

- **插件 id**: `mdou.madou`
- **入口**: `plugin.py` 导出 `Plugin` (继承 `FilmSourcePlugin`)
- **共享骨架**: `madou_family.py` —— 与 `mdou.madouqu` 共用同一份内容 (两站同属麻豆族).
  插件按目录独立分发, 安装 API 只复制单个目录, 因此共享模块各存一份;
  `tests/plugins/test_site_plugins.py` 断言两份逐字节相同.
- **站点地址**: 走 `scraping.site_config["mdou.madou"].base_url` (宿主 host 键控通道).
  插件自身不写死域名.
- **配置**: `plugins["mdou.madou"].config` —— `search_variants` (检索词尝试次数),
  `result_limit` (单次检索读取的结果条数), `studio` (片商覆写值).
  cookie / 代理 / 浏览器渲染走 `site_config`, 不在插件配置里.

## 页面形态

- 检索: `GET /?s=<番号>` → 结果条目里的详情页链接.
- 详情页: 条目标题以番号开头 (``MD0362 踢爆 …``); 标签栏混放演员与题材; 封面在页面脚本的
  `shareimage` 里; 分类在标题下的「分类：」一栏.
- 演员: 详情页的 iframe 指向播放页, 播放页标题 = 详情页标题 + 末尾的出演者段.
  出演者取「播放页标题里详情页标题没有的那一段」, 再与详情页标签栏交叉核对 (出演者必在标签栏里),
  并剔除侧栏热门标签云里的题材词 —— 热门标签云是该站区分出演者与题材的唯一结构信号.
  热门标签云取不到时不解析演员 (宁缺勿猜).

## 已知限制

详情页的 slug 带中文, 长中文地址被上游拒绝, 因此检索只走「搜索 → 从结果取详情链接」,
不自行拼详情地址. 域名不可直连, 需经部署侧代理.

站内有条目不在标题里写番号 (片名以中文开头), 检索按番号走, 因此这类条目**不可达** —
详情页的 h1 不以番号开头时解析报 `SourceError`.

夹具的采集与脱敏说明见 [fixtures/README.md](fixtures/README.md).
