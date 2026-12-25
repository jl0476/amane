"""配置 API 端点的集成测试"""

import asyncio
import tomllib
from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from amane.api.support.validation_error import format_validation_error
from amane.config import HotSettings
from amane.enums import BrowserBackendName
from amane.organize.template_jinja import JINJA_TEMPLATE_DEFAULTS, JINJA_VIDEO_TEMPLATE_DEFAULT
from tests.api.conftest import hot_for_tests

if TYPE_CHECKING:
    from httpx2 import AsyncClient

_JINJA_NAMING = {"syntax": "jinja", "video_template": JINJA_VIDEO_TEMPLATE_DEFAULT, **JINJA_TEMPLATE_DEFAULTS}

_MISSING = object()


def _subtitle_source(source_id: str = "avsubtitles", *, cookie: str | None = None) -> dict[str, object]:
    return {
        "id": source_id,
        "kind": source_id,
        "name": "AVSubtitles" if source_id == "avsubtitles" else "SubtitleCat",
        "enabled": True,
        "allow_download": True,
        "use_proxy": True,
        "rate_limit": 1.0,
        "cooldown_seconds": 60,
        "quota_cooldown_seconds": 3600,
        "cookie": cookie,
        "allow_machine_translated": False,
    }


class TestConfigHttp:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_patch_schema(self, client: AsyncClient):
        resp = await client.get("config")
        assert resp.status_code == 200
        assert HotSettings.model_validate(resp.json()) == hot_for_tests()
        data = resp.json()
        assert isinstance(data["scraping"]["download_resources"], list)
        assert isinstance(data["worker"]["concurrency"], int)
        assert isinstance(data["worker"]["poll_interval"], float)

        schema = await client.get("config/schema")
        assert schema.status_code == 200
        assert schema.json()["type"] == "object"
        assert "properties" in schema.json()

        empty = await client.patch("config", json={})
        assert empty.status_code == 200
        assert HotSettings.model_validate(empty.json()) == hot_for_tests()
        assert (await client.patch("config", json={"worker": {"concurrency": 999}})).status_code == 422

        patched = await client.patch(
            "config",
            json={
                "network": {"proxy": "http://new"},
                "worker": {"concurrency": 8},
                "scraping": {
                    "crop_poster": False,
                    "field_priority": {"actors": ["javdb", "theporndb"]},
                    "field_blacklist": {"title": ["javbus"]},
                },
            },
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["worker"]["concurrency"] == 8
        assert body["scraping"]["crop_poster"] is False
        assert body["scraping"]["field_priority"]["actors"] == ["javdb", "theporndb"]
        assert body["scraping"]["field_blacklist"]["title"] == ["javbus"]

        await client.patch("config", json={"network": {"proxy": "socks5://test"}})
        got = await client.get("config")
        assert got.json()["network"]["proxy"] == "socks5://test"
        assert got.json()["worker"]["concurrency"] == 8


class TestConfigNamingValidation:
    """PATCH /config 的 naming 节执行语法感知校验 (规格 3.2.3): 残留即 422 且不落库."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_switch_with_native_default_templates_rejected(self, client: AsyncClient):
        """全局语法 native→jinja 而全局模板仍为 native 默认字面量 → 422 含模板字段与残留, 全局配置不变."""
        resp = await client.patch("config", json={"naming": {"syntax": "jinja"}})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "video_template" in detail
        assert "{studio}" in detail

        got = (await client.get("config")).json()
        assert got["naming"]["syntax"] == "native"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_switch_with_jinja_templates_accepted(self, client: AsyncClient):
        """全局模板随切换一并写入合法 Jinja 默认 → 200, 全局语法与模板更新."""
        resp = await client.patch("config", json={"naming": _JINJA_NAMING})
        assert resp.status_code == 200

        got = (await client.get("config")).json()
        assert got["naming"]["syntax"] == "jinja"
        assert got["naming"]["video_template"] == JINJA_VIDEO_TEMPLATE_DEFAULT

    @pytest.mark.asyncio(loop_scope="function")
    async def test_same_syntax_template_residual_rejected(self, client: AsyncClient):
        """语法未变但写入的模板携带另一语法残留 → 422 含模板字段与残留, 全局配置不变."""
        assert (await client.patch("config", json={"naming": _JINJA_NAMING})).status_code == 200

        resp = await client.patch("config", json={"naming": {"video_template": "{studio}/{number}.{ext}"}})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "video_template" in detail
        assert "{studio}" in detail

        got = (await client.get("config")).json()
        assert got["naming"]["video_template"] == JINJA_VIDEO_TEMPLATE_DEFAULT


class TestConfigRebuild:
    """PUT /config 触发 runtime rebuild + event broadcast"""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_triggers_worker_rebuild(self, client: AsyncClient, app):
        old_concurrency = app.state.runtime.worker._concurrency

        resp = await client.patch("config", json={"worker": {"concurrency": 3}})
        assert resp.status_code == 200
        assert resp.json()["worker"]["concurrency"] == 3

        new_concurrency = app.state.runtime.worker._concurrency
        assert new_concurrency == 3
        assert new_concurrency != old_concurrency

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_preserves_worker_functionality(self, client: AsyncClient, safe_path):
        scan_dir = safe_path / "after-rebuild"
        scan_dir.mkdir()

        await client.patch("config", json={"worker": {"concurrency": 5}})

        lib = (await client.post("libraries", json={"path": str(scan_dir)})).json()
        resp = await client.post("tasks", json={"type": "refresh", "library_id": lib["id"]})
        task_id = resp.json()["id"]

        for _ in range(40):
            check = await client.get(f"tasks/{task_id}")
            if check.json()["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await client.get(f"tasks/{task_id}")
        assert final.json()["status"] == "done"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_r18_dsn_change_rebuilds_read_engine(self, client: AsyncClient, app):
        runtime = app.state.runtime
        assert runtime.r18_db is None

        resp = await client.patch(
            "config", json={"r18": {"dsn": "postgresql://u:p@127.0.0.1:5432/postgres", "db_name": "r18dev"}}
        )
        assert resp.status_code == 200

        assert runtime.r18_db is not None
        assert runtime.r18_handle is not None
        assert runtime.r18_handle.engine is runtime.r18_db
        crawler = await runtime.factory.get("r18dev")
        assert crawler is not None
        assert crawler._db is runtime.r18_db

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
        resp = await client.patch("config", json={"network": {"browser": {"backend": "solver", "use_proxy": True}}})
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
        resp = await client.patch("config", json={"network": {"browser": {"backend": "solver", "use_proxy": True}}})
        assert resp.status_code == 200
        on_pool = runtime.browser
        assert on_pool is not pool
        resp = await client.patch("config", json={"network": {"browser": {"backend": "solver", "use_proxy": False}}})
        assert resp.status_code == 200
        assert runtime.browser is not on_pool

    @pytest.mark.asyncio(loop_scope="function")
    async def test_browser_change_rebuilds_pool_and_unrelated_change_keeps_it(self, client: AsyncClient, app):
        runtime = app.state.runtime
        pool = runtime.browser
        assert pool is not None

        resp = await client.patch("config", json={"network": {"browser": {"backend": "solver"}}})
        assert resp.status_code == 200

        rebuilt = runtime.browser
        assert rebuilt is not None
        assert rebuilt is not pool

        # 旧池随使用它的退役 worker 排空后关闭
        await asyncio.gather(*list(runtime._retire_tasks), return_exceptions=True)
        assert pool._closed is True

        resp = await client.patch("config", json={"worker": {"concurrency": 4}})
        assert resp.status_code == 200
        assert runtime.browser is rebuilt
        assert rebuilt._closed is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_rebuild_failure_does_not_persist_config(self, client: AsyncClient, app, monkeypatch):
        """P1-01: 重建失败时磁盘上必须还是旧配置 —— 否则下次启动 BOOT FAILED 且无法自愈."""
        config = app.state.runtime.config
        config_path = config.cold.config_path
        before = config_path.read_bytes() if config_path.exists() else b""
        previous = config.hot.model_copy(deep=True)

        async def boom() -> None:
            raise RuntimeError("rebuild exploded")

        monkeypatch.setattr(app.state.runtime, "apply_rebuild", boom)

        resp = await client.patch("config", json={"worker": {"concurrency": 7}})

        assert resp.status_code == 500
        # 内存已回滚到改动前
        assert config.hot.worker.concurrency == previous.worker.concurrency
        # 磁盘也还是旧值 —— 这是"下次能起来"的关键
        after = config_path.read_bytes() if config_path.exists() else b""
        assert after == before

    @pytest.mark.asyncio(loop_scope="function")
    async def test_rebuild_failure_rolls_back_bad_value(self, client: AsyncClient, app, monkeypatch):
        """R0008-03: 回滚必须覆盖**改动前等于默认值**的字段 (如 network.proxy).

        改动前的快照用 `exclude_unset` 不含默认 None 的字段, 合并语义下改坏的代理值
        不会被覆盖回 —— 界面说"已回滚"而内存里还是坏值, 之后每次保存都 500.
        """
        config = app.state.runtime.config
        previous = config.hot.model_copy(deep=True)
        assert previous.network.proxy is None

        async def boom() -> None:
            raise RuntimeError("rebuild exploded")

        monkeypatch.setattr(app.state.runtime, "apply_rebuild", boom)

        resp = await client.patch("config", json={"network": {"proxy": "http://192.168.50.68:6789"}})

        assert resp.status_code == 500
        # 关键: 代理必须真的回到 None, 而不是保留改动后的坏值
        assert config.hot.network.proxy is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_successful_update_persists_config(self, client: AsyncClient, app):
        """对照组: 重建成功后配置确实落盘 (否则上一条的"没落盘"是假阳性)."""
        config = app.state.runtime.config
        config_path = config.cold.config_path

        resp = await client.patch("config", json={"worker": {"concurrency": 9}})

        assert resp.status_code == 200
        assert config.hot.worker.concurrency == 9
        assert config_path.exists()
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        assert data["worker"]["concurrency"] == 9

    @pytest.mark.asyncio(loop_scope="function")
    async def test_llm_translator_proxy_follows_use_proxy(self, client: AsyncClient, monkeypatch):
        seen: list[str | None] = []

        def fake_build_translator(**kwargs: Any) -> None:
            seen.append(kwargs["proxy"])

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
        assert seen and seen[-1] == "http://127.0.0.1:7890"
        resp = await client.patch("config", json={"llm": {"use_proxy": False}})
        assert resp.status_code == 200
        assert seen and seen[-1] is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_llm_translator_proxy_none_when_global_proxy_unset(self, client: AsyncClient, monkeypatch):
        seen: list[str | None] = []

        def fake_build_translator(**kwargs: Any) -> None:
            seen.append(kwargs["proxy"])

        monkeypatch.setattr("amane.app.runtime.build_translator", fake_build_translator)
        resp = await client.patch(
            "config",
            json={"llm": {"enabled": True, "api_key": "key", "model": "m", "use_proxy": True}},
        )
        assert resp.status_code == 200
        assert seen and seen[-1] is None


class TestSyntaxSwitchValidatesLibraries:
    """全局语法切换校验所有库的生效模板 (联合审核 P2): 名单内钉住库行模板的库不受全局默认影响."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_switch_rejected_when_library_pins_native_template(self, client: AsyncClient, safe_path):
        scan_dir = safe_path / "lib-pin"
        scan_dir.mkdir()
        lib = (
            await client.post(
                "libraries",
                json={"path": str(scan_dir), "video_template": "{studio}/{number}/{number}.mp4"},
            )
        ).json()
        assert lib["id"] > 0

        resp = await client.patch(
            "config",
            json={"naming": {"syntax": "jinja", "video_template": JINJA_VIDEO_TEMPLATE_DEFAULT}},
        )

        assert resp.status_code == 422
        assert "lib-pin" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_switch_allowed_when_no_library_pins_templates(self, client: AsyncClient):
        resp = await client.patch(
            "config",
            json={"naming": {"syntax": "jinja", "video_template": JINJA_VIDEO_TEMPLATE_DEFAULT}},
        )
        assert resp.status_code == 200


class TestSubtitleCookieMasking:
    """GET/PATCH 响应掩码 subtitle cookie, 写入按来源 id 回填或清除."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_masks_and_patch_backfills_cookie(self, client: AsyncClient, app):
        src = _subtitle_source(cookie="PHPSESSID=real")
        resp = await client.patch("config", json={"subtitle": {"sources": [src], "existing_policy": "skip"}})
        assert resp.status_code == 200
        assert resp.json()["subtitle"]["sources"][0]["cookie"] == "***"
        assert (await client.get("config")).json()["subtitle"]["sources"][0]["cookie"] == "***"

        src2 = {**src, "cookie": "***", "rate_limit": 2.0}
        resp = await client.patch("config", json={"subtitle": {"sources": [src2]}})
        assert resp.status_code == 200
        assert resp.json()["subtitle"]["sources"][0]["cookie"] == "***"
        got = (await client.get("config")).json()["subtitle"]["sources"][0]
        assert got["cookie"] == "***"
        assert got["rate_limit"] == 2.0

        config = app.state.runtime.config
        assert config.hot.subtitle.sources[0].cookie == "PHPSESSID=real"
        assert config.hot.subtitle.sources[0].rate_limit == 2.0
        saved = tomllib.loads(config.cold.config_path.read_text(encoding="utf-8"))
        assert saved["subtitle"]["sources"][0]["cookie"] == "PHPSESSID=real"

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        "clear_value",
        [
            pytest.param("", id="空串"),
            pytest.param(None, id="null"),
            pytest.param(_MISSING, id="字段缺失"),
        ],
    )
    async def test_patch_clears_cookie(self, client: AsyncClient, app, clear_value: object):
        src = _subtitle_source(cookie="PHPSESSID=real")
        assert (await client.patch("config", json={"subtitle": {"sources": [src]}})).status_code == 200
        cleared = (
            {key: value for key, value in src.items() if key != "cookie"}
            if clear_value is _MISSING
            else {**src, "cookie": clear_value}
        )
        resp = await client.patch("config", json={"subtitle": {"sources": [cleared]}})
        assert resp.status_code == 200
        assert resp.json()["subtitle"]["sources"][0]["cookie"] is None
        assert (await client.get("config")).json()["subtitle"]["sources"][0]["cookie"] is None
        config = app.state.runtime.config
        assert config.hot.subtitle.sources[0].cookie is None
        saved = tomllib.loads(config.cold.config_path.read_text(encoding="utf-8"))
        assert "cookie" not in saved["subtitle"]["sources"][0]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_mask_for_known_source_without_cookie_stays_none(self, client: AsyncClient, app):
        src = _subtitle_source(cookie="***")
        resp = await client.patch("config", json={"subtitle": {"sources": [src]}})
        assert resp.status_code == 200
        assert resp.json()["subtitle"]["sources"][0]["cookie"] is None
        assert (await client.get("config")).json()["subtitle"]["sources"][0]["cookie"] is None
        assert app.state.runtime.config.hot.subtitle.sources[0].cookie is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unknown_id_with_mask_rejected(self, client: AsyncClient, app):
        src = _subtitle_source(cookie="PHPSESSID=real")
        assert (await client.patch("config", json={"subtitle": {"sources": [src]}})).status_code == 200
        unknown = _subtitle_source("unknown", cookie="***")
        resp = await client.patch("config", json={"subtitle": {"sources": [unknown]}})
        assert resp.status_code == 422
        assert "unknown" in resp.json()["detail"]
        config = app.state.runtime.config
        assert [s.id for s in config.hot.subtitle.sources] == ["avsubtitles"]
        assert config.hot.subtitle.sources[0].cookie == "PHPSESSID=real"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_source_order_swap_backfills_by_id(self, client: AsyncClient, app):
        av = _subtitle_source("avsubtitles", cookie="PHPSESSID=real")
        cat = _subtitle_source("subtitlecat")
        assert (await client.patch("config", json={"subtitle": {"sources": [av, cat]}})).status_code == 200
        swapped = [{**cat, "cookie": "***"}, {**av, "cookie": "***"}]
        resp = await client.patch("config", json={"subtitle": {"sources": swapped}})
        assert resp.status_code == 200
        sources = resp.json()["subtitle"]["sources"]
        assert [s["id"] for s in sources] == ["subtitlecat", "avsubtitles"]
        by_id = {s["id"]: s for s in sources}
        assert by_id["avsubtitles"]["cookie"] == "***"
        assert by_id["subtitlecat"]["cookie"] is None
        config = app.state.runtime.config
        assert [(s.id, s.cookie) for s in config.hot.subtitle.sources] == [
            ("subtitlecat", None),
            ("avsubtitles", "PHPSESSID=real"),
        ]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_removed_source_is_dropped(self, client: AsyncClient, app):
        av = _subtitle_source("avsubtitles", cookie="PHPSESSID=real")
        cat = _subtitle_source("subtitlecat")
        assert (await client.patch("config", json={"subtitle": {"sources": [av, cat]}})).status_code == 200
        resp = await client.patch("config", json={"subtitle": {"sources": [cat]}})
        assert resp.status_code == 200
        got = (await client.get("config")).json()["subtitle"]["sources"]
        assert [s["id"] for s in got] == ["subtitlecat"]
        config = app.state.runtime.config
        assert [s.id for s in config.hot.subtitle.sources] == ["subtitlecat"]
        assert "PHPSESSID=real" not in config.cold.config_path.read_text(encoding="utf-8")
        # 删除后旧来源不在当前配置, 其掩码回传按未知 id 拒绝
        resp = await client.patch("config", json={"subtitle": {"sources": [{**av, "cookie": "***"}]}})
        assert resp.status_code == 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_patch_other_section_keeps_subtitle_cookie(self, client: AsyncClient, app):
        src = _subtitle_source(cookie="PHPSESSID=real")
        assert (await client.patch("config", json={"subtitle": {"sources": [src]}})).status_code == 200
        resp = await client.patch("config", json={"worker": {"concurrency": 3}})
        assert resp.status_code == 200
        assert resp.json()["subtitle"]["sources"][0]["cookie"] == "***"
        assert (await client.get("config")).json()["subtitle"]["sources"][0]["cookie"] == "***"
        assert app.state.runtime.config.hot.subtitle.sources[0].cookie == "PHPSESSID=real"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_save_cookie_clears_quota_cooldown(self, client: AsyncClient, app):
        """保存配置触发冷却对账: cookie 指纹变化的来源冷却立即失效."""
        state = app.state.runtime.subtitle_source_state
        state.cooldown("avsubtitles", 3600, cookie=None)
        assert state.is_cooling("avsubtitles", cookie=None)

        src = _subtitle_source(cookie="PHPSESSID=x")
        assert (await client.patch("config", json={"subtitle": {"sources": [src]}})).status_code == 200
        assert state.is_cooling("avsubtitles", cookie="PHPSESSID=x") is False


class TestSubtitleValidationErrorRedaction:
    """PATCH /config 校验失败的 422 与日志均不得回显 cookie 明文."""

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                {
                    "id": "avsubtitles",
                    "kind": "avsubtitles",
                    "name": "AV",
                    "enabled": True,
                    "allow_download": True,
                    "use_proxy": True,
                    "rate_limit": 1.0,
                    "cooldown_seconds": 60,
                    "quota_cooldown_seconds": 3600,
                    "allow_machine_translated": True,
                    "cookie": "sid=SECRET123",
                },
                id="cookie 字段排在最后",
            ),
            pytest.param(
                {
                    "cookie": "sid=SECRET123",
                    "id": "avsubtitles",
                    "kind": "avsubtitles",
                    "name": "AV",
                    "enabled": True,
                    "allow_download": True,
                    "use_proxy": True,
                    "rate_limit": 1.0,
                    "cooldown_seconds": 60,
                    "quota_cooldown_seconds": 3600,
                    "allow_machine_translated": True,
                },
                id="cookie 字段排在最前且短值",
            ),
        ],
    )
    async def test_validation_error_does_not_echo_cookie(self, client: AsyncClient, source: dict[str, object]):
        # 先存入 cookie, 使掩码回填后真实 cookie 进入校验失败的 input
        assert (
            await client.patch(
                "config",
                json={"subtitle": {"sources": [{**source, "allow_machine_translated": False}]}},
            )
        ).status_code == 200

        # capture_logs 不依赖全局 logging/structlog 配置, 避免顺序污染导致日志断言失效
        with capture_logs() as logs:
            resp = await client.patch(
                "config",
                json={"subtitle": {"sources": [{**source, "cookie": "***"}]}},
            )
        assert resp.status_code == 422
        body = resp.json()
        detail = body["detail"]
        # 其它字段校验信息仍可读
        assert "allow_machine_translated" in detail
        assert "subtitlecat" in detail
        cookie = str(source["cookie"])
        assert cookie not in resp.text
        assert "input_value" not in detail
        rejected = [log for log in logs if log.get("event") == "config update rejected"]
        assert len(rejected) == 1
        error_text = str(rejected[0].get("error"))
        assert "allow_machine_translated" in error_text
        assert cookie not in error_text
        assert all(cookie not in str(value) for log in logs for value in log.values())


class _EmptyErrorsError:
    """伪造无 errors 明细的 ValidationError 外观, 验证兜底文案不回显输入."""

    def errors(self, **_kwargs: object) -> list[dict[str, object]]:
        return []

    def __str__(self) -> str:
        return "input_value={'cookie': 'sid=SECRET'}"


def test_format_validation_error_empty_messages_fallback() -> None:
    # 防御性分支: pydantic 正常不产出空 errors, 借 cast 构造触发兜底.
    detail = format_validation_error(cast("ValidationError", _EmptyErrorsError()))
    assert detail == "配置校验失败"
    assert "SECRET" not in detail
    assert "input_value" not in detail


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
        full = {
            "backend": "solver",
            "bsk_path": None,
            "timeout": 45000,
            "solver_url": "http://solver.local:8191",
            "cdp_endpoint": "http://127.0.0.1:9222",
            "use_proxy": True,
        }
        resp = await client.patch("config", json={"network": {"browser": full}})
        assert resp.status_code == 200
        assert runtime.config.hot.network.browser.use_proxy is True
        assert runtime.config.hot.network.browser.timeout == 45000
        # 直接 API 传部分 browser 对象: 既有整对象替换语义, 未列出的子字段回退默认
        resp = await client.patch("config", json={"network": {"browser": {"use_proxy": True}}})
        assert resp.status_code == 200
        assert runtime.config.hot.network.browser.timeout == 30000
        assert runtime.config.hot.network.browser.backend is BrowserBackendName.OFF

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"llm": {"use_proxy": "maybe"}}, id="llm_string"),
            pytest.param({"llm": {"use_proxy": 2}}, id="llm_int"),
            pytest.param({"network": {"browser": {"use_proxy": "maybe"}}}, id="browser"),
            pytest.param({"network": {"playback_use_proxy": []}}, id="playback"),
            pytest.param({"network": {"release_use_proxy": []}}, id="release"),
        ],
    )
    async def test_invalid_proxy_switch_values_422(self, client: AsyncClient, payload: dict[str, object]):
        assert (await client.patch("config", json=payload)).status_code == 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_yes_is_accepted_as_true(self, client: AsyncClient, app):
        # Pydantic v2 默认布尔解析: "yes" 被接受为 True (既有契约, 不新增严格校验器)
        assert (await client.patch("config", json={"llm": {"use_proxy": "yes"}})).status_code == 200
        assert app.state.runtime.config.hot.llm.use_proxy is True
