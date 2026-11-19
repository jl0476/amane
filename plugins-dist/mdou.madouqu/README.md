# 麻豆区 (madouqu.com) 来源插件

影片元数据来源, 供国产 (`chinese`) 类型路由使用.

- **插件 id**: `mdou.madouqu`
- **入口**: `plugin.py` 导出 `Plugin` (继承 `FilmSourcePlugin`)
- **共享骨架**: `madou_family.py` —— 与 `mdou.madou` 共用同一份内容 (两站同属麻豆族).
  插件按目录独立分发, 安装 API 只复制单个目录, 因此共享模块各存一份;
  `tests/plugins/test_site_plugins.py` 断言两份逐字节相同.
- **站点地址**: 走 `scraping.site_config["mdou.madouqu"].base_url` (宿主 host 键控通道).
  插件自身不写死域名.
- **配置**: `plugins["mdou.madouqu"].config` —— `search_variants` (检索词尝试次数),
  `result_limit` (单次检索读取的结果条数), `studio` (片商覆写值).
  cookie / 代理 / 浏览器渲染走 `site_config`, 不在插件配置里.

## 页面形态

- 检索: `GET /?s=<番号>` → 结果条目里的详情页链接.
- 详情页: 条目标题以番号开头 (``MD-0362 踢爆！…``); 正文首行写明番号 / 片名 / 出演者
  (``麻豆番号：`` / ``麻豆片名：`` / ``麻豆女郎：``); 分类与发行日在标题下的一栏; 封面在
  ``og:image``.
- 演员: 正文「麻豆女郎」一行的标签链接 —— 该栏只列出演者, 与标签栏混放的题材标签不冲突.

## 已知限制

番号写法在带连字符 (``MD-0362``) 与不带 (``MD0362``) 之间摇摆, 检索词按站内写法改写;
数字段之后的后缀连字符是番号的一部分 (``MD0180-4`` 与 ``MD01804`` 是两部不同的片), 不改写.

站内有一部分条目不写番号 (``M399`` / ``M398`` 一类), 检索按番号走, 因此这类条目**不可达**.

夹具的采集与脱敏说明见 [fixtures/README.md](fixtures/README.md).
