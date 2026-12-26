# 代理使用独立开关 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** `network.proxy` 只提供代理地址；为 LLM 翻译、播放反代、更新检查、本地浏览器各加一个默认关闭的「走代理」开关，打开后才经 `network.proxy` 出站。

**架构：** 四个 Hot 布尔字段就近放在 `LLMConfig`（`llm.use_proxy`）、`BrowserConfig`（`network.browser.use_proxy`）、`NetworkConfig`（`network.playback_use_proxy` / `network.release_use_proxy`）；各构造点用 `hot.network.proxy if 开关 else None` 算有效代理。浏览器池生命周期键改为 `(network.browser, 有效浏览器代理)`。前端仅加 i18n（SchemaForm 自动渲染），文档同步更新。

**技术栈：** Pydantic v2 配置模型 / FastAPI / pytest / React i18n（`i18next-cli`）/ OpenAPI 生成。

**规格：** `docs/superpowers/specs/2026-12-25-proxy-use-switch-design.md`（rev2，设计 PASS 于 `review-R0002.md`；下述 § 均指该文件）。

**分支：** `feature/proxy-use-switch`，工作树 `/data/u01/workspace/amane-proxy`（基点 `3adf263e`，main）。

## 全局约束

- 遵循仓库 AGENTS.md：类型安全第一；导入全放文件顶部（`TYPE_CHECKING` 除外）；禁 `hasattr/getattr` 反射与全局变量；表测试优先、必须含边界/非法用例。
- 不新增跨模块抽象（不引入 `effective_proxy` 函数/属性）：四个接线点各写一行条件表达式。
- 不改变站点 `SiteConfig.use_proxy`、字幕源 `SubtitleSourceConfig.use_proxy`、通知 endpoint `use_proxy`、`network.proxy` 加载期校验、WebClient 的 host 级代理解析。
- 播放开关只管主机 `PlaybackFactory` → `StreamClient`；播放源插件经 `PluginContext` 的共享 `WebClient` 不受该开关控制（既有契约，`docs/dev/plugins.md`「proxy 腿」）。
- 无 DB 迁移；`just generate` 更新 `web/openapi.json` 与 `web/src/client/*`；i18n zh-CN + en 对称。
- 不 push；每个任务至少一个 commit。
- 已知基线：全量 pytest 有既有环境失败（cv2/浏览器/插件等）与 `tests/net/test_http.py` 顺序污染；判断回归前先跑基线。`cd web && pnpm check` 应通过。

## 审查重点（Review Focus）

1. 有效代理计算与默认值：`network.proxy` 非空时，四个消费方在开关关闭（默认）必须传 `None`（直连），开启才等于 `network.proxy`；`network.proxy=None` 时开关无副作用。测试见任务 1/2/3/4/5。
2. 浏览器池重建判据：`browser.use_proxy=false` 时改 `network.proxy` 不重建池（保留挑战会话）；`use_proxy=true` 时改 `network.proxy` 或切换 `use_proxy` 要换新池。测试见任务 2。
3. PATCH 两层合并边界：`network.playback_use_proxy` / `release_use_proxy` / `llm.use_proxy` 单独 patch 不重置同节其它字段；`network.browser` 整对象替换（直接 API 部分对象会重置子字段，设置页提交完整对象不丢值）；`"maybe"` / `2` / `[]` 返回 422，`"yes"` 在 Pydantic v2 默认下被接受为 `True`。测试见任务 1。
4. 播放范围边界：`playback_use_proxy` 只影响 `StreamClient`；播放源插件经 `PluginContext.web_client` 的请求仍按共享 WebClient 的 host 级代理（站点 `proxy`/`use_proxy`/全局）解析，不受该开关控制。测试见任务 5。
5. 更新检查传参规范化：`get_release` 用 `(network.proxy or None) if release_use_proxy else None`；运行期 `hot.network.proxy` 被直改为 `""` 时不把空串传给 `httpx.AsyncClient`。测试见任务 4。

---

### 任务 1：四个配置开关字段与配置层测试

**文件：**
- 修改：`src/amane/config/manager.py`（`BrowserConfig`、`NetworkConfig`、`LLMConfig`）
- 测试：`tests/config/test_config_manager.py`、`tests/api/test_config_routes.py`

- [ ] **步骤 1：编写失败的测试**

在 `tests/config/test_config_manager.py` 新增类（文件顶部已导入 `HotSettings`、`ConfigManager`、`ValidationError`、`pytest`）：

```python
class TestProxyUseSwitches:
    """按消费方的代理开关: 默认直连, 缺省 false, TOML 往返保留."""

    def test_defaults_are_false(self):
        hot = HotSettings()
        assert hot.llm.use_proxy is False
        assert hot.network.browser.use_proxy is False
        assert hot.network.playback_use_proxy is False
        assert hot.network.release_use_proxy is False

    def test_round_trip_preserves_enabled_switches(self, mgr: ConfigManager):
        mgr.update(
            {
                "llm": {"use_proxy": True},
                "network": {
                    "playback_use_proxy": True,
                    "release_use_proxy": True,
                    "browser": {"use_proxy": True},
                },
            }
        )
        reloaded = ConfigManager.with_cold(mgr.cold)
        assert reloaded.hot.llm.use_proxy is True
        assert reloaded.hot.network.browser.use_proxy is True
        assert reloaded.hot.network.playback_use_proxy is True
        assert reloaded.hot.network.release_use_proxy is True

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            ("llm", "use_proxy"),
            ("network", "playback_use_proxy"),
            ("network", "release_use_proxy"),
        ],
    )
    def test_switches_independent_of_global_proxy(self, section: str, key: str):
        hot = HotSettings.model_validate({section: {key: True}})
        assert hot.network.proxy is None
        assert getattr(getattr(hot, section), key) is True

    @pytest.mark.parametrize("value", ["maybe", 2, []])
    def test_invalid_switch_values_rejected(self, value: object):
        with pytest.raises(ValidationError):
            HotSettings.model_validate({"llm": {"use_proxy": value}})
```

在 `tests/api/test_config_routes.py` 新增类（复用 `client`、`app` 夹具与 `hot_for_tests`）：

```python
class TestProxyUseSwitchesApi:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_partial_patch_preserves_sibling_fields(self, client: AsyncClient, app):
        runtime = app.state.runtime
        resp = await client.patch("config", json={"network": {"proxy": "http://127.0.0.1:7890"}})
        assert resp.status_code == 200
        resp = await client.patch("config", json={"network": {"playback_use_proxy": True}})
        assert resp.status_code == 200
        assert runtime.config.hot.network.proxy == "http://127.0.0.1:7890"
        assert runtime.config.hot.network.playback_use_proxy is True
        resp = await client.patch("config", json={"llm": {"enabled": True, "api_key": "k", "model": "m"}})
        assert resp.status_code == 200
        resp = await client.patch("config", json={"llm": {"use_proxy": True}})
        assert resp.status_code == 200
        assert runtime.config.hot.llm.api_key == "k"
        assert runtime.config.hot.llm.use_proxy is True

    @pytest.mark.asyncio(loop_scope="function")
    async def test_browser_full_object_keeps_siblings_and_partial_resets(self, client: AsyncClient, app):
        runtime = app.state.runtime
        full = {"backend": "solver", "bsk_path": None, "timeout": 45000,
                "solver_url": "http://solver.local:8191", "cdp_endpoint": "http://127.0.0.1:9222",
                "use_proxy": True}
        resp = await client.patch("config", json={"network": {"browser": full}})
        assert resp.status_code == 200
        assert runtime.config.hot.network.browser.use_proxy is True
        assert runtime.config.hot.network.browser.timeout == 45000
        # 直接 API 传部分 browser 对象: 既有整对象替换语义, 未列出的子字段回退默认
        resp = await client.patch("config", json={"network": {"browser": {"use_proxy": True}}})
        assert resp.status_code == 200
        assert runtime.config.hot.network.browser.timeout == 30000
        assert runtime.config.hot.network.browser.backend.value == "off"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_invalid_values_422_and_yes_is_accepted(self, client: AsyncClient):
        for payload in (
            {"llm": {"use_proxy": "maybe"}},
            {"llm": {"use_proxy": 2}},
            {"network": {"playback_use_proxy": []}},
        ):
            assert (await client.patch("config", json=payload)).status_code == 422
        # Pydantic v2 默认布尔解析: "yes" 被接受为 True (既有契约, 不新增严格校验器)
        assert (await client.patch("config", json={"llm": {"use_proxy": "yes"}})).status_code == 200
```

> 注：`test_browser_full_object_keeps_siblings_and_partial_resets` 中第二次 PATCH 后 `runtime.config.hot.network.browser.backend` 需按实际枚举类型断言；若 `backend` 是 `BrowserBackendName`，写 `is BrowserBackendName.OFF`（文件顶部导入枚举）。

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/bin/pytest tests/config/test_config_manager.py::TestProxyUseSwitches tests/api/test_config_routes.py::TestProxyUseSwitchesApi -q`
预期：FAIL（`AttributeError: 'LLMConfig' object has no attribute 'use_proxy'` 或 Pydantic 未知字段/422 断言失败）

- [ ] **步骤 3：在 `src/amane/config/manager.py` 中实现字段**

- `BrowserConfig` 增加字段（放在 `timeout` 之后附近）：
  ```python
  use_proxy: bool = False
  """本地浏览器后端 (patchright / camoufox) 经 ``network.proxy`` 出站; 默认直连.
  solver / cdp / bsk 后端不受此开关影响."""
  ```
- `NetworkConfig` 在 `proxy` 之后增加：
  ```python
  playback_use_proxy: bool = False
  """主机播放反代 ``StreamClient`` 经 ``network.proxy`` 出站; 默认直连.
  播放源插件经 ``PluginContext`` 的共享 WebClient 不受此开关控制."""
  release_use_proxy: bool = False
  """版本检查请求经 ``network.proxy`` 出站; 默认直连."""
  ```
- `LLMConfig` 在 `rate_limit` 之后增加：
  ```python
  use_proxy: bool = False
  """LLM 翻译的自建传输客户端经 ``network.proxy`` 出站; 默认直连. 不影响智能体."""
  ```

- [ ] **步骤 4：运行测试验证通过**

运行：`.venv/bin/pytest tests/config/test_config_manager.py tests/api/test_config_routes.py -q`
预期：全部 PASS（含既有用例）

- [ ] **步骤 5：Commit**

```bash
git add src/amane/config/manager.py tests/config/test_config_manager.py tests/api/test_config_routes.py
git commit -m "feat(config): 新增按消费方的代理开关字段 (llm/browser/playback/release)"
```

---

### 任务 2：浏览器池开关接线与生命周期键

**文件：**
- 修改：`src/amane/app/runtime.py`（`build_network_stack` 的 `BrowserPool(proxy=...)`、`_current_browser_key`）
- 测试：`tests/api/test_site_proxies.py`、`tests/api/test_config_routes.py`

- [ ] **步骤 1：编写失败的测试**

在 `tests/api/test_site_proxies.py` 修改既有 `test_browser_pool_keeps_global_proxy` 并新增（文件顶部已有 `HotSettings`、`httpx`、`pytest`、`build_network_stack`）：

```python
@pytest.mark.asyncio
async def test_browser_pool_defaults_to_direct_even_with_global_proxy():
    hot = HotSettings()
    hot.network.proxy = _GLOBAL_PROXY

    stack = build_network_stack(hot)

    assert stack.browser._proxy is None
    await stack.web_client.close()


@pytest.mark.asyncio
async def test_browser_pool_uses_global_proxy_only_when_switch_on():
    hot = HotSettings()
    hot.network.proxy = _GLOBAL_PROXY
    hot.network.browser.use_proxy = True

    stack = build_network_stack(hot)

    assert stack.browser._proxy == _GLOBAL_PROXY
    await stack.web_client.close()


@pytest.mark.asyncio
async def test_browser_pool_switch_on_without_global_proxy_stays_none():
    hot = HotSettings()
    hot.network.browser.use_proxy = True

    stack = build_network_stack(hot)

    assert stack.browser._proxy is None
    await stack.web_client.close()
```

修改既有 `test_browser_pool_keeps_global_proxy`：在设置 `hot.network.proxy = _GLOBAL_PROXY` 后加 `hot.network.browser.use_proxy = True`；保留原注释与断言（站点 `use_proxy=false` 与站点代理都不改变浏览器通道）。

在 `tests/api/test_config_routes.py` 的 `TestConfigRebuild` 新增：

```python
    @pytest.mark.asyncio(loop_scope="function")
    async def test_browser_use_proxy_off_keeps_pool_when_global_proxy_changes(self, client: AsyncClient, app):
        runtime = app.state.runtime
        pool = runtime.browser
        resp = await client.patch("config", json={"network": {"proxy": "http://127.0.0.1:7890"}})
        assert resp.status_code == 200
        assert runtime.browser is pool

    @pytest.mark.asyncio(loop_scope="function")
    async def test_browser_use_proxy_on_rebuilds_pool_when_global_proxy_changes(self, client: AsyncClient, app):
        runtime = app.state.runtime
        resp = await client.patch(
            "config", json={"network": {"browser": {"backend": "solver", "use_proxy": True}}}
        )
        assert resp.status_code == 200
        pool = runtime.browser
        assert pool is not None and pool._proxy is None
        resp = await client.patch("config", json={"network": {"proxy": "http://127.0.0.1:7890"}})
        assert resp.status_code == 200
        rebuilt = runtime.browser
        assert rebuilt is not None and rebuilt is not pool
        assert rebuilt._proxy == "http://127.0.0.1:7890"
        await asyncio.gather(*list(runtime._retire_tasks), return_exceptions=True)
        assert pool._closed is True

    @pytest.mark.asyncio(loop_scope="function")
    async def test_toggling_browser_use_proxy_rebuilds_pool(self, client: AsyncClient, app):
        runtime = app.state.runtime
        pool = runtime.browser
        resp = await client.patch(
            "config", json={"network": {"browser": {"backend": "solver", "use_proxy": True}}}
        )
        assert resp.status_code == 200
        assert runtime.browser is not pool
```

> `test_config_routes.py` 顶部需有 `import asyncio`（当前可能未导入；若无则补）。

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/bin/pytest tests/api/test_site_proxies.py tests/api/test_config_routes.py::TestConfigRebuild -q`
预期：FAIL（默认 `stack.browser._proxy` 仍为全局代理；开关切换后池未按预期重建）

- [ ] **步骤 3：在 `src/amane/app/runtime.py` 中实现**

- `build_network_stack` 的 `BrowserPool(...)`：`proxy=hot.network.proxy if hot.network.browser.use_proxy else None`。
- `_current_browser_key` 改为：
  ```python
  def _current_browser_key(self) -> tuple[BrowserConfig, str | None]:
      """浏览器池的生命周期键: 浏览器配置或有效代理变化都需要换新引擎."""
      network = self.config.hot.network
      effective = network.proxy if network.browser.use_proxy else None
      return (network.browser.model_copy(deep=True), effective)
  ```

- [ ] **步骤 4：运行测试验证通过**

运行：`.venv/bin/pytest tests/api/test_site_proxies.py tests/api/test_config_routes.py -q tests/net/test_browser.py -q`
预期：全部 PASS

- [ ] **步骤 5：Commit**

```bash
git add src/amane/app/runtime.py tests/api/test_site_proxies.py tests/api/test_config_routes.py
git commit -m "feat(runtime): 浏览器池按 network.browser.use_proxy 决定是否走全局代理"
```

---

### 任务 3：LLM 翻译开关接线

**文件：**
- 修改：`src/amane/app/runtime.py`（`build_handlers` 的 `build_translator(proxy=...)` 与注释）
- 测试：`tests/api/test_config_routes.py`

- [ ] **步骤 1：编写失败的测试**

在 `tests/api/test_config_routes.py` 的 `TestConfigRebuild` 新增（用 monkeypatch 捕获 `build_translator` 的 `proxy` 实参，返回 `None`；`build_handlers` 接受 `translator=None`）：

```python
    @pytest.mark.asyncio(loop_scope="function")
    async def test_llm_translator_proxy_follows_use_proxy(self, client: AsyncClient, app, monkeypatch):
        seen: list[str | None] = []

        def fake_build_translator(**kwargs):
            seen.append(kwargs["proxy"])
            return None

        monkeypatch.setattr("amane.app.runtime.build_translator", fake_build_translator)
        resp = await client.patch(
            "config",
            json={
                "network": {"proxy": "http://127.0.0.1:7890"},
                "llm": {"enabled": True, "api_key": "key", "model": "m", "use_proxy": False},
            },
        )
        assert resp.status_code == 200
        assert seen and seen[-1] is None
        resp = await client.patch("config", json={"llm": {"use_proxy": True}})
        assert resp.status_code == 200
        assert seen[-1] == "http://127.0.0.1:7890"
        resp = await client.patch("config", json={"llm": {"use_proxy": False}})
        assert resp.status_code == 200
        assert seen[-1] is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_llm_translator_proxy_none_when_global_proxy_unset(self, client: AsyncClient, app, monkeypatch):
        seen: list[str | None] = []

        def fake_build_translator(**kwargs):
            seen.append(kwargs["proxy"])
            return None

        monkeypatch.setattr("amane.app.runtime.build_translator", fake_build_translator)
        resp = await client.patch(
            "config",
            json={"llm": {"enabled": True, "api_key": "key", "model": "m", "use_proxy": True}},
        )
        assert resp.status_code == 200
        assert seen and seen[-1] is None
```

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/bin/pytest tests/api/test_config_routes.py::TestConfigRebuild -q -k "llm_translator_proxy"`
预期：`test_llm_translator_proxy_follows_use_proxy` FAIL（`assert seen[-1] == ...` 失败：当前不管开关都传 `hot.network.proxy`）；`test_llm_translator_proxy_none_when_global_proxy_unset` 修复前即通过（proxy 为 None 时当前也传 None），保留为该边界的回归锚点。

- [ ] **步骤 3：在 `src/amane/app/runtime.py` 中实现**

- `build_handlers` 的 `build_translator(...)`：`proxy=hot.network.proxy if hot.llm.use_proxy else None`。
- 同函数上方注释 `# 经 _rebuild() 热重载; 代理沿用 network.proxy.` 改为 `# 经 _rebuild() 热重载; 代理按 llm.use_proxy 决定是否使用 network.proxy.`。

- [ ] **步骤 4：运行测试验证通过**

运行：`.venv/bin/pytest tests/api/test_config_routes.py tests/llm/test_translator.py -q`
预期：全部 PASS

- [ ] **步骤 5：Commit**

```bash
git add src/amane/app/runtime.py tests/api/test_config_routes.py
git commit -m "feat(llm): 翻译器按 llm.use_proxy 决定是否使用全局代理"
```

---

### 任务 4：更新检查开关接线

**文件：**
- 修改：`src/amane/api/routes/system.py`（`get_release`）
- 测试：`tests/api/test_system.py`

- [ ] **步骤 1：编写失败的测试**

在 `tests/api/test_system.py` 新增（文件已导入 `ReleaseSnapshot`、`pytest`、`HttpxClient`、`FastAPI`）：

```python
@pytest.mark.asyncio(loop_scope="function")
async def test_release_proxy_follows_release_use_proxy(client: HttpxClient, app: FastAPI) -> None:
    seen: list[str | None] = []

    async def _fetch(*, proxy: str | None = None, url: str | None = None) -> ReleaseSnapshot:
        seen.append(proxy)
        return ReleaseSnapshot(None, None)

    app.state.runtime.release_checker.fetch = _fetch
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] is None
    resp = await client.patch("config", json={"network": {"proxy": "http://127.0.0.1:7890"}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] is None  # release_use_proxy 默认 false
    resp = await client.patch("config", json={"network": {"release_use_proxy": True}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] == "http://127.0.0.1:7890"
    resp = await client.patch("config", json={"network": {"release_use_proxy": False}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] is None
    # network.proxy 置空且开关开启 → None
    resp = await client.patch("config", json={"network": {"proxy": None, "release_use_proxy": True}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] is None

@pytest.mark.asyncio(loop_scope="function")
async def test_release_proxy_empty_string_normalized(client: HttpxClient, app: FastAPI) -> None:
    seen: list[str | None] = []

    async def _fetch(*, proxy: str | None = None, url: str | None = None) -> ReleaseSnapshot:
        seen.append(proxy)
        return ReleaseSnapshot(None, None)

    app.state.runtime.release_checker.fetch = _fetch
    app.state.runtime.config.hot.network.proxy = ""
    app.state.runtime.config.hot.network.release_use_proxy = True
    assert (await client.get("system/release")).status_code == 200
    assert seen[-1] is None
```

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/bin/pytest tests/api/test_system.py -q -k release_proxy`
预期：FAIL（开关关闭时仍传 `network.proxy`）

- [ ] **步骤 3：在 `src/amane/api/routes/system.py` 中实现**

`get_release` 中：
```python
    network = runtime.config.hot.network
    snapshot = await runtime.release_checker.fetch(
        proxy=(network.proxy or None) if network.release_use_proxy else None,
        url=runtime.config.cold.update_url,
    )
```

- [ ] **步骤 4：运行测试验证通过**

运行：`.venv/bin/pytest tests/api/test_system.py tests/test_release.py -q`
预期：全部 PASS

- [ ] **步骤 5：Commit**

```bash
git add src/amane/api/routes/system.py tests/api/test_system.py
git commit -m "feat(system): 更新检查按 network.release_use_proxy 决定是否走全局代理"
```

---

### 任务 5：播放反代开关接线与插件范围回归

**文件：**
- 修改：`src/amane/app/runtime.py`（`_rebuild` 的 `PlaybackFactory(proxy=...)`）
- 修改：`src/amane/app/bootstrap.py`（`start_app` 的 `PlaybackFactory(proxy=...)`）
- 创建：`tests/api/test_playback_proxy_switch.py`
- 测试：`tests/plugins/test_plugin_system.py`

- [ ] **步骤 1：编写失败的测试**

新建 `tests/api/test_playback_proxy_switch.py`（独立文件，避免为 `test_config_routes.py` 增加新导入）：

```python
"""播放反代开关: 主机 StreamClient 按 network.playback_use_proxy 走代理; bootstrap 与 _rebuild 两处一致."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from httpx2 import ASGITransport, AsyncClient as HttpxAsyncClient

from amane.api.routes import API_PREFIX
from amane.config import HotSettings
from amane.playback import PlaybackFactory as RealPlaybackFactory
from tests.api.conftest import make_app

if TYPE_CHECKING:
    from pathlib import Path

_PROXY = "http://127.0.0.1:7890"


async def _open_app(tmp_path: Path, hot: HotSettings) -> tuple[Any, Any, HttpxAsyncClient]:
    app = make_app(hot, tmp_path / "data", tmp_path / "logs", tmp_path / "files")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    transport = ASGITransport(app=app)
    client = HttpxAsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/")
    return app, ctx, client


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("proxy", "sw", "expected"),
    [
        (_PROXY, False, None),
        (_PROXY, True, _PROXY),
        (None, True, None),
    ],
    ids=["default_off", "on", "on_without_global_proxy"],
)
async def test_bootstrap_playback_proxy_follows_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proxy: str | None, sw: bool, expected: str | None
) -> None:
    bootstrap_seen: list[str | None] = []

    def recording(*args: Any, **kwargs: Any) -> RealPlaybackFactory:
        bootstrap_seen.append(kwargs["proxy"])
        return RealPlaybackFactory(*args, **kwargs)

    monkeypatch.setattr("amane.app.bootstrap.PlaybackFactory", recording)
    hot = HotSettings.model_validate(
        {"network": {"proxy": proxy, "playback_use_proxy": sw}}
    )
    _app, ctx, client = await _open_app(tmp_path, hot)
    try:
        assert bootstrap_seen and bootstrap_seen[-1] == expected
    finally:
        await client.aclose()
        await ctx.__aexit__(None, None, None)


@pytest.mark.asyncio(loop_scope="function")
async def test_rebuild_playback_proxy_follows_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_seen: list[str | None] = []

    def recording(*args: Any, **kwargs: Any) -> RealPlaybackFactory:
        runtime_seen.append(kwargs["proxy"])
        return RealPlaybackFactory(*args, **kwargs)

    monkeypatch.setattr("amane.app.runtime.PlaybackFactory", recording)
    hot = HotSettings.model_validate({"network": {"proxy": _PROXY}})
    _app, ctx, client = await _open_app(tmp_path, hot)
    try:
        resp = await client.patch("config", json={"network": {"playback_use_proxy": True}})
        assert resp.status_code == 200
        assert runtime_seen and runtime_seen[-1] == _PROXY
        resp = await client.patch(
            "config", json={"network": {"proxy": None, "playback_use_proxy": True}}
        )
        assert resp.status_code == 200
        assert runtime_seen[-1] is None
        resp = await client.patch("config", json={"network": {"proxy": _PROXY, "playback_use_proxy": False}})
        assert resp.status_code == 200
        assert runtime_seen[-1] is None
    finally:
        await client.aclose()
        await ctx.__aexit__(None, None, None)
```

在 `tests/plugins/test_plugin_system.py` 新增插件范围回归（文件已有 `PluginManager`、`PluginConfig`、`HotSettings`、`build_network_stack`、`PlaybackPlugin`、`PlaybackProvider`、`PluginContext`、`SourceDescriptor`、`SourceCapability` 导入；测试新增导入：`from amane.playback import PlaybackFactory`，以及从 `amane.plugin` 补 `PlaybackOffer`、`PlaybackQuery`）：

```python
class _ContextCapturingPlayback(PlaybackPlugin):
    def __init__(self) -> None:
        self.context: PluginContext | None = None

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.play",
            name="Capture playback",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.PLAYBACK}),
            urls=("https://play.example.test",),
        )

    def build_playback(self, context: PluginContext, config: BaseModel) -> PlaybackProvider:
        self.context = context
        return _NoopPlaybackProvider()


class _NoopPlaybackProvider(PlaybackProvider):
    async def probe(self, query: PlaybackQuery) -> tuple[PlaybackOffer, ...]:
        return ()

    async def resolve(self, query: PlaybackQuery):
        return None


@pytest.mark.asyncio
async def test_playback_plugin_context_ignores_playback_use_proxy_switch(tmp_path: Path) -> None:
    """playback_use_proxy=false 只影响主机 StreamClient; 插件经 PluginContext 的请求仍走共享 WebClient 的 host 级代理."""
    hot = HotSettings.model_validate(
        {"network": {"proxy": "http://127.0.0.1:7890", "playback_use_proxy": False}}
    )
    plugin = _ContextCapturingPlayback()
    manager = PluginManager({"acme.play": plugin}, [])
    stack = build_network_stack(hot, plugin_manager=manager)
    factory = PlaybackFactory(
        plugin_manager=manager,
        plugin_configs={"acme.play": PluginConfig(enabled=True)},
        http_client=stack.http_client,
        web_client=stack.web_client,
        data_dir=tmp_path,
        proxy=None,
    )
    provider = factory.provider("acme.play")
    assert provider is not None
    assert plugin.context is not None
    assert plugin.context.web_client is stack.web_client
    assert plugin.context.web_client._proxy_for("play.example.test") == "http://127.0.0.1:7890"
    await factory.aclose()
    await stack.web_client.close()
```

> 若 `PluginManager({"acme.play": plugin}, [])` 需要 `enabled` 等其它字段，按 `PluginConfig(enabled=True)`；若 `PlaybackFactory.provider` 读取 `hot.plugins` 的 key，按 `{"acme.play": PluginConfig(enabled=True)}`。

- [ ] **步骤 2：运行测试验证失败**

运行：`.venv/bin/pytest tests/api/test_playback_proxy_switch.py tests/plugins/test_plugin_system.py -q -k "playback_plugin_context or playback_proxy"`
预期：`default_off` 与 `_rebuild` 的 `proxy 非空 + 开关 false -> None` 用例 FAIL（当前传全局代理）；`on`（proxy 非空 + 开关 true）与 `on_without_global_proxy`（proxy 为 None 时修复前后都传 None）修复前即通过，保留为边界回归锚点。

- [ ] **步骤 3：实现**

- `src/amane/app/runtime.py::AppRuntime._rebuild` 的 `PlaybackFactory(...)`：`proxy=hot.network.proxy if hot.network.playback_use_proxy else None`。
- `src/amane/app/bootstrap.py::start_app` 的 `PlaybackFactory(...)`：`proxy=hot.network.proxy if hot.network.playback_use_proxy else None`。
- 确认 `PlaybackFactory` 自身签名与 `StreamClient(proxy=proxy)` 不变（无其它改动）。

- [ ] **步骤 4：运行测试验证通过**

运行：`.venv/bin/pytest tests/api/test_playback_proxy_switch.py tests/plugins/test_plugin_system.py tests/playback -q`
预期：全部 PASS（含既有用例）

- [ ] **步骤 5：Commit**

```bash
git add src/amane/app/runtime.py src/amane/app/bootstrap.py tests/api/test_playback_proxy_switch.py tests/plugins/test_plugin_system.py
git commit -m "feat(playback): 播放反代按 network.playback_use_proxy 决定是否走全局代理"
```

---

### 任务 6：前端 i18n 与生成物

**文件：**
- 修改：`web/src/i18n/locales/zh-CN/settings.json`、`web/src/i18n/locales/en/settings.json`
- 生成：`web/openapi.json`、`web/src/client/*`（`just generate`）

- [ ] **步骤 1：添加 i18n 键**

在 `zh-CN/settings.json` 的 `fields.llm` 增加：
```json
"use_proxy": { "label": "走代理", "description": "经全局代理访问 LLM 端点；默认直连" }
```
在 `zh-CN/settings.json` 的 `fields.network` 增加：
```json
"playback_use_proxy": { "label": "播放反代走代理", "description": "主机转发的播放请求（码流、HLS 分片、字幕）经全局代理出站；默认直连；播放源插件的探测与解析走站点代理设置，不受此项控制" },
"release_use_proxy": { "label": "更新检查走代理", "description": "版本检查请求经全局代理出站；默认直连" }
```
在 `fields.network.browser` 增加：
```json
"use_proxy": { "label": "走代理", "description": "本地浏览器后端（Patchright / Camoufox）经全局代理出站；默认直连；对 Solver、远程浏览器（CDP）与 BrowserSkill 后端无影响" }
```
`en/settings.json` 写对应英文（`Use proxy` / `Playback reverse-proxy uses proxy` / `Update check uses proxy` 及同义说明，语义一致）。

- [ ] **步骤 2：重新生成 OpenAPI 与 TS client**

运行：`just generate`
预期：`web/openapi.json`、`web/src/client/*` 更新（新增四个字段）；无报错。

- [ ] **步骤 3：验证前端**

运行：`cd web && pnpm check`
预期：oxlint / oxfmt / tsc / i18n:ci 全通过（i18n:ci 无未提取/未更新文件）。

- [ ] **步骤 4：Commit**

```bash
git add web/src/i18n/locales web/openapi.json web/src/client
git commit -m "feat(web): 代理开关字段文案与生成客户端"
```

---

### 任务 7：开发文档与用户文档

**文件：**
- 修改：`docs/dev/config.md`（重建判据 + 代理开关说明）
- 修改：`docs/dev/crawlers.md`（`:109` 浏览器通道句与末句「重建判据仍只看全局配置」、`:117` 浏览器池重建判据）
- 修改：`docs/dev/llm.md`（传输客户端归属句）
- 修改：`docs/dev/plugins.md`（proxy 腿句补播放插件说明）
- 修改：`docs/user/network.md`（`:24`、`:60`、`:139-145` 表、`:158` Patchright/Camoufox 步骤、`:197`、播放插件说明）
- 修改：`docs/user/scraping.md`（`:392` 翻译请求句、LLM 设置表加「走代理」行）
- 修改：`docs/user/configuration.md`（`:132` 网络清单、`:135` LLM 清单）

- [ ] **步骤 1：按规格 §7 逐文件修改**

关键改写：
- `docs/dev/config.md`：浏览器池重建段改为「`network.browser`（含 `use_proxy`）或有效浏览器代理变化时重建」；新增一段说明 `network.proxy` 只提供地址，站点/图片/订阅源默认使用，LLM 翻译/播放反代/更新检查/本地浏览器各按 `use_proxy` 开关且默认直连；`WebClient` 站点覆盖口径不变。
- `docs/dev/crawlers.md`：`:109` `浏览器通道` 句 → 本地浏览器只有 `network.browser.use_proxy` 开启时使用全局代理，solver/cdp/bsk 不变；**同句尾部的「因此浏览器池的重建判据仍只看全局配置」必须删除或改写**（改为「浏览器池的重建判据是 `network.browser`（含 `use_proxy`）与有效浏览器代理」），否则与 `:117` 的改写冲突；`:117` `浏览器池重建` 句 → 「`network.browser` 或有效浏览器代理（开启 `use_proxy` 时的 `network.proxy`）变化时重建」。
- `docs/dev/llm.md`：`传输客户端归属` 句 → 代理取 `network.proxy` 当 `llm.use_proxy` 为真，否则直连。
- `docs/dev/plugins.md`：「proxy 腿」句补：播放源插件经 `PluginContext` 的请求走共享 `WebClient` 的 host 级代理，不受 `network.playback_use_proxy`（主机播放反代）控制。
- `docs/user/network.md`：`:24` 全局代理句改为「`network.proxy` 只提供地址；站点请求、图片下载、订阅源拉取默认使用；LLM 翻译、播放反代、更新检查与本地浏览器默认直连，需在各自设置中开启『走代理』」，并列出四个开关位置；`:60` 浏览器句同步；`:139-145` 浏览器渲染设置表加「走代理」行（默认关闭）；**`:158` Patchright/Camoufox 步骤「浏览器在首次需要时启动, 使用全局代理; 空闲 10 分钟后关闭」改为「…首次需要时启动, 仅在开启『走代理』时使用全局代理; 空闲 10 分钟后关闭」**；`:197` 重启句补充：开启浏览器「走代理」时改全局代理会重启浏览器，关闭时不重启；在 `:24` 句后或代理节新增播放源说明：播放源插件的探测/解析请求经共享 WebClient 按站点代理设置（站点/全局）出站，不受「播放反代走代理」控制（这是正确的边界说明，允许保留「插件播放源」一词）。
- `docs/user/scraping.md`：`:392` 改为「翻译请求默认直连；需走『设置 → 网络 → 代理』时开启『设置 → LLM 翻译 → 走代理』」；LLM 设置表加「走代理 | 关闭 | 经全局代理访问 LLM 端点」行。
- `docs/user/configuration.md`：`:132` 网络分区清单加「播放反代走代理、更新检查走代理、浏览器渲染走代理」；`:135` LLM 翻译清单加「走代理」。
- 不写沿革/迁移动机；只写当前状态与生效的约束（遵循 `docs/dev/writing.md`）。

- [ ] **步骤 2：全仓 grep 复核**

运行：`grep -rn --exclude-dir=superpowers "翻译请求经由\|浏览器池只在\|全局代理用于\|浏览器在首次需要时启动, 使用全局代理\|重建判据仍只看全局配置" docs/`
预期：无输出（与默认直连或新开关相矛盾的旧句已清；排除 `docs/superpowers/` 下的设计/计划文档，它们按原文引用旧句）。随后运行 `grep -rn --exclude-dir=superpowers "走代理" docs/` 确认新开关与说明均在列；`grep -rn --exclude-dir=superpowers "插件播放源" docs/` 只应出现于已改写好的边界说明句（不复作为「必须无输出」的判据）。

- [ ] **步骤 3：Commit**

```bash
git add docs/dev docs/user
git commit -m "docs(proxy): 按消费方的代理开关文档与用户说明"
```

---

## 自检记录（编写计划时执行）

- **规格覆盖**：§3 四字段与接线 → 任务 1/2/3/4/5；§4.2 浏览器池键 → 任务 2；§4.3 播放范围与插件边界 → 任务 5；§4.4 LLM → 任务 3；§4.5 更新检查 → 任务 4；§4.6 PATCH 语义 → 任务 1；§5 测试矩阵 → 任务 1-5；§6 前端 i18n → 任务 6；§7 文档 → 任务 7；§8 兼容性 → 全局约束（不改默认站点/字幕/通知）；§9 环境代理与插件边界 → 任务 5 + 文档。
- **步骤扫描**：各任务测试名与断言钉死行为；实现步骤给签名/取值/算法要点，不照抄函数体。
- **类型一致性**：`use_proxy`/`playback_use_proxy`/`release_use_proxy` 字段（任务 1）→ 任务 2/3/4/5 读取；`BrowserConfig.use_proxy` 进 `_current_browser_key`（任务 2）；i18n 键（任务 6）与 schema 路径一致；文档（任务 7）行号按当前源码核对。
- **审查重点**：5 条分别在任务 1（1、3）、任务 2（1、2）、任务 3（1，含 `network.proxy=None` 用例）、任务 4（1、5，含 `network.proxy=None`）、任务 5（1、4，启动参数化含 `proxy=None` 与 `_rebuild` 覆盖）有对应测试。
- **比例**：计划为 7 个任务，测试块只给关键断言；实现仅列签名/取值；未照抄函数体。
