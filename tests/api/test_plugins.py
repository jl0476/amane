"""External source plugin API endpoints."""

import logging
import shutil
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from amane.api.routes import API_PREFIX
from amane.config import HotSettings
from tests.api.conftest import make_app
from tests.plugins.test_plugin_system import face_detector_plugin_source, plugin_source, write_plugin


def _plugin_zip(plugin_id: str, *, extra: str = "") -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("plugin.py", plugin_source(plugin_id) + extra)
    return buf.getvalue()


@pytest.fixture
def app(tmp_path: Path):
    data_dir = tmp_path / "data"
    write_plugin(data_dir, "acme.fake")
    hot = HotSettings.model_validate(
        {
            "scraping": {"content_routes": {"censored": ["acme.fake", "javdb"]}},
            "plugins": {"acme.fake": {"config": {"endpoint": "https://plugin.example.test"}}},
        }
    )
    return make_app(hot, data_dir, tmp_path / "logs", tmp_path / "files")


def _detector_app(tmp_path: Path, *, drop_plugin_dir: bool) -> FastAPI:
    """face_detector 引用插件 id 的应用; ``drop_plugin_dir`` 模拟停机期间插件目录被移除."""
    data_dir = tmp_path / "data"
    plugin_dir = write_plugin(data_dir, "acme.det", body=face_detector_plugin_source("acme.det"))
    if drop_plugin_dir:
        shutil.rmtree(plugin_dir)
    hot = HotSettings.model_validate(
        {"metadata": {"face_detector": "acme.det"}, "plugins": {"acme.det": {"config": {}, "enabled": True}}}
    )
    return make_app(hot, data_dir, tmp_path / "logs", tmp_path / "files")


async def _lifespan_client(app: FastAPI):
    """进入 lifespan 的 ASGI 客户端; 与 conftest ``client`` 同构, 供本地自建 app 使用."""
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            yield client
    finally:
        await ctx.__aexit__(None, None, None)


@pytest.fixture
def detector_app(tmp_path: Path):
    return _detector_app(tmp_path, drop_plugin_dir=False)


@pytest_asyncio.fixture
async def detector_client(detector_app: FastAPI):
    async for client in _lifespan_client(detector_app):
        yield client


@pytest_asyncio.fixture
async def removed_plugin_client(tmp_path: Path, caplog):
    """启动即完成 lifespan: 引用失效的 warning 在夹具装配期发出, 用 caplog 在此捕获."""
    app = _detector_app(tmp_path, drop_plugin_dir=True)
    ctx = app.router.lifespan_context(app)
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            yield client
    finally:
        await ctx.__aexit__(None, None, None)


class TestPluginsApi:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_patch_uninstall(self, client):
        listed = await client.get("plugins")
        assert listed.status_code == 200
        data = listed.json()
        assert [item["descriptor"]["id"] for item in data["items"]] == ["acme.fake"]
        assert data["failures"] == []
        assert data["items"][0]["config"]["enabled"] is True
        assert data["items"][0]["path"] is not None
        assert data["items"][0]["path"].endswith("acme.fake")

        assert (await client.get("plugins/acme.missing")).status_code == 404
        assert (await client.patch("plugins/acme.missing", json={"enabled": False, "config": {}})).status_code == 404

        updated = await client.patch("plugins/acme.fake", json={"config": {"endpoint": "https://configured.test"}})
        assert updated.status_code == 200
        assert updated.json()["config"]["config"]["endpoint"] == "https://configured.test"
        assert updated.json()["config"]["enabled"] is True
        assert (await client.patch("plugins/acme.fake", json={"config": {"unknown": True}})).status_code == 422

        disabled = await client.patch("plugins/acme.fake", json={"enabled": False})
        assert disabled.status_code == 200
        assert disabled.json()["config"]["enabled"] is False
        assert (await client.get("plugins")).json()["items"][0]["config"]["enabled"] is False

        config_resp = await client.patch(
            "config", json={"scraping": {"content_routes": {"fc2": ["acme.gone", "javdb"]}}}
        )
        assert config_resp.status_code == 200
        still = await client.patch("plugins/acme.fake", json={"config": {"endpoint": "https://still-ok.test"}})
        assert still.status_code == 200
        assert still.json()["config"]["config"]["endpoint"] == "https://still-ok.test"

        assert (await client.delete("plugins/acme.fake")).status_code == 204
        assert (await client.get("plugins")).json()["items"] == []
        assert (await client.delete("plugins/acme.missing")).status_code == 404

    @pytest.mark.asyncio(loop_scope="function")
    async def test_explicit_write_strict(self, client):
        """显式写入路径的预览校验传 strict_reference_checks=True: 三类新增引用失效 → 422;
        字段链引用失效仍是 v1 容忍语义 → 200 (设计 §4.7 分层)."""
        for payload in (
            {"metadata": {"face_detector": "acme.gone"}},
            {"common": {"strategy": "acme.gone"}},
            {"actor_scraping": {"profile_sites": ["acme.gone"]}},
        ):
            resp = await client.patch("config", json=payload)
            assert resp.status_code == 422, payload
            assert "acme.gone" in resp.json()["detail"]

        field_chain = await client.patch(
            "config", json={"scraping": {"content_routes": {"fc2": ["acme.gone", "javdb"]}}}
        )
        assert field_chain.status_code == 200

    @pytest.mark.asyncio(loop_scope="function")
    async def test_patch_plugin_disabling_referenced_detector_rejected(self, detector_client):
        """PATCH /plugins/{id} 同属显式写入: 停用被 face_detector 引用的插件 → 422 (引用已禁用同 422)."""
        resp = await detector_client.patch("plugins/acme.det", json={"enabled": False})
        assert resp.status_code == 422
        assert "disabled" in resp.json()["detail"]
        assert (await detector_client.get("config")).json()["plugins"]["acme.det"]["enabled"] is True

    @pytest.mark.asyncio(loop_scope="function")
    async def test_uninstall_configured_plugin_patch_still_ok(self, client):
        """卸载已配置插件后 PATCH /config (无关节) → 200: hot.plugins 残留条目不锁死显式写入."""
        assert (await client.delete("plugins/acme.fake")).status_code == 204
        resp = await client.patch("config", json={"semantic": {"auto_maintain": False}})
        assert resp.status_code == 200
        residual = (await client.get("config")).json()["plugins"]["acme.fake"]
        assert residual["enabled"] is True

    @pytest.mark.asyncio(loop_scope="function")
    async def test_uninstall_referenced_detector_succeeds(self, detector_client):
        """卸载被 face_detector 引用的插件 → 204 (生命周期路径不做 strict 校验); 配置残留."""
        assert (await detector_client.delete("plugins/acme.det")).status_code == 204
        config = (await detector_client.get("config")).json()
        assert config["metadata"]["face_detector"] == "acme.det"
        assert config["plugins"]["acme.det"]["enabled"] is True
        assert (await detector_client.get("plugins")).json()["items"] == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_boot_with_removed_plugin_dir(self, removed_plugin_client, caplog):
        """停机移除插件目录后启动 → warning 容忍, 不阻断 (生命周期路径缺省参数)."""
        config = await removed_plugin_client.get("config")
        assert config.status_code == 200
        # warning 在夹具装配期 (setup 阶段) 发出, caplog.text 只含 call 阶段.
        assert any("acme.det unavailable" in record.getMessage() for record in caplog.get_records("setup"))

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_response_includes_extensions(self, client):
        """列表响应同时给出源描述符 (可空) 与扩展描述符列表; 纯扩展插件也在列."""
        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr("plugin.py", face_detector_plugin_source("acme.det"))
        uploaded = await client.post("plugins", files={"file": ("det.zip", buf.getvalue(), "application/zip")})
        assert uploaded.status_code == 201, uploaded.text

        listed = (await client.get("plugins")).json()
        items = {
            item["descriptor"]["id"] if item["descriptor"] else item["extensions"][0]["id"]: item
            for item in listed["items"]
        }
        assert set(items) == {"acme.fake", "acme.det"}

        extension_only = items["acme.det"]
        assert extension_only["descriptor"] is None
        assert [extension["kind"] for extension in extension_only["extensions"]] == ["face_detector"]
        assert (await client.get("plugins/acme.det")).json()["descriptor"] is None

        source_plugin = items["acme.fake"]
        assert source_plugin["descriptor"]["id"] == "acme.fake"
        assert source_plugin["extensions"] == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_install_and_reload(self, client, tmp_path: Path):
        uploaded = await client.post(
            "plugins", files={"file": ("extra.zip", _plugin_zip("acme.extra"), "application/zip")}
        )
        assert uploaded.status_code == 201, uploaded.text
        assert [item["descriptor"]["id"] for item in uploaded.json()["items"]] == ["acme.extra", "acme.fake"]

        source = tmp_path / "files" / "acme.fromdir"
        source.mkdir(parents=True)
        (source / "plugin.py").write_text(plugin_source("acme.fromdir"), encoding="utf-8")
        from_dir = await client.post("plugins", data={"path": str(source)})
        assert from_dir.status_code == 201, from_dir.text

        zip_path = tmp_path / "files" / "fromzip.zip"
        zip_path.write_bytes(_plugin_zip("acme.fromzip"))
        from_zip = await client.post("plugins", data={"path": str(zip_path)})
        assert from_zip.status_code == 201, from_zip.text

        assert (await client.post("plugins")).status_code == 422
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "plugin.py").write_text(plugin_source("acme.extra2"), encoding="utf-8")
        assert (await client.post("plugins", data={"path": str(outside)})).status_code == 403

        not_zip = await client.post("plugins", files={"file": ("plugin.py", b"class Plugin: pass\n", "text/plain")})
        assert not_zip.status_code == 422
        assert "zip" in not_zip.json()["detail"]

        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr("readme.txt", "nope")
        assert (
            await client.post("plugins", files={"file": ("empty.zip", buf.getvalue(), "application/zip")})
        ).status_code == 422

        unimportable = await client.post(
            "plugins",
            files={
                "file": (
                    "unimportable.zip",
                    _plugin_zip("acme.broken", extra="\nimport amane_missing_test_dependency\n"),
                    "application/zip",
                )
            },
        )
        assert unimportable.status_code == 422, unimportable.text
        assert "amane_missing_test_dependency" in unimportable.json()["detail"]

        write_plugin(tmp_path / "data", "acme.dropin")
        reloaded = await client.post("plugins/reload")
        assert reloaded.status_code == 200
        ids = {item["descriptor"]["id"] for item in reloaded.json()["items"]}
        assert "acme.dropin" in ids
        assert "acme.fake" in ids

    @pytest.mark.asyncio(loop_scope="function")
    async def test_allow_all_installs_path_outside_files_dir(self, allow_all_client, tmp_path: Path):
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "plugin.py").write_text(plugin_source("acme.extra"), encoding="utf-8")
        response = await allow_all_client.post("plugins", data={"path": str(outside)})
        assert response.status_code == 201, response.text
        ids = [item["descriptor"]["id"] for item in response.json()["items"]]
        assert "acme.extra" in ids


class TestSiteConfigResidualKeys:
    """插件卸载后残留的 site_config 键不阻塞与该插件无关的写入 (P2-3)."""

    @pytest.fixture
    def residual_app(self, tmp_path: Path):
        """配置里留有已卸载插件的 site_config 键 (残留键), 且装有另一个插件."""
        data_dir = tmp_path / "data"
        write_plugin(data_dir, "acme.other")
        hot = HotSettings.model_validate(
            {
                "scraping": {"site_config": {"acme.gone": {"base_url": "https://gone.example.test"}}},
                "plugins": {"acme.other": {"config": {}}},
            }
        )
        return make_app(hot, data_dir, tmp_path / "logs", tmp_path / "files")

    @pytest_asyncio.fixture
    async def residual_client(self, residual_app: FastAPI):
        async for client in _lifespan_client(residual_app):
            yield client

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unrelated_config_write_succeeds(self, residual_client):
        """残留键 + 无关写入 (改 network.timeout) → 200, 不再 422."""
        resp = await residual_client.patch("config", json={"network": {"timeout": 20.0}})
        assert resp.status_code == 200, resp.text
        assert resp.json()["network"]["timeout"] == 20.0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unrelated_plugin_write_succeeds(self, residual_client):
        """残留键 + 改另一个插件的配置 → 200."""
        resp = await residual_client.patch("plugins/acme.other", json={"config": {"endpoint": "https://x.test"}})
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio(loop_scope="function")
    async def test_explicit_write_of_unregistered_key_rejected(self, residual_client):
        """显式写入未注册插件 id 键 → 422 (显式写入须先注册)."""
        resp = await residual_client.patch(
            "config", json={"scraping": {"site_config": {"acme.absent": {"base_url": "https://a.test"}}}}
        )
        assert resp.status_code == 422, resp.text
        assert "acme.absent" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_explicit_write_of_disabled_key_rejected(self, residual_client):
        """显式写入已禁用插件 id 键 → 422 (显式写入须先启用)."""
        disabled = await residual_client.patch("plugins/acme.other", json={"enabled": False})
        assert disabled.status_code == 200, disabled.text
        resp = await residual_client.patch(
            "config", json={"scraping": {"site_config": {"acme.other": {"base_url": "https://o.test"}}}}
        )
        assert resp.status_code == 422, resp.text
        assert "acme.other" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_whole_dict_resubmit_tolerates_residual_key(self, residual_client):
        """前端按整段回传 site_config (全量 dict) → 未编辑的残留键不参与 strict 校验."""
        current = (await residual_client.get("config")).json()
        site_config = current["scraping"]["site_config"]

        resp = await residual_client.patch("config", json={"scraping": {"site_config": site_config}})
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio(loop_scope="function")
    async def test_resubmit_with_edited_residual_key_rejected(self, residual_client):
        """整段回传且编辑了残留键 → 该键算本次写入 → strict 报错."""
        current = (await residual_client.get("config")).json()
        site_config = current["scraping"]["site_config"]
        site_config["acme.gone"] = {"base_url": "https://edited.example.test"}

        resp = await residual_client.patch("config", json={"scraping": {"site_config": site_config}})
        assert resp.status_code == 422, resp.text
        assert "acme.gone" in resp.json()["detail"]


class TestSiteConfigPluginDisable:
    """停用已配置站点配置的插件: 本次写入不触及 site_config → 不报错 (P2-3)."""

    @pytest.fixture
    def configured_app(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        write_plugin(data_dir, "acme.fake")
        hot = HotSettings.model_validate(
            {
                "scraping": {"site_config": {"acme.fake": {"base_url": "https://plugin.example.test"}}},
                "plugins": {"acme.fake": {"config": {}}},
            }
        )
        return make_app(hot, data_dir, tmp_path / "logs", tmp_path / "files")

    @pytest_asyncio.fixture
    async def configured_client(self, configured_app: FastAPI):
        async for client in _lifespan_client(configured_app):
            yield client

    @pytest.mark.asyncio(loop_scope="function")
    async def test_disable_plugin_with_site_config_succeeds(self, configured_client):
        """停用已配置站点配置的插件 → 200 (停用不写 site_config, 该键不是本次写入)."""
        resp = await configured_client.patch("plugins/acme.fake", json={"enabled": False})
        assert resp.status_code == 200, resp.text
        assert resp.json()["config"]["enabled"] is False
