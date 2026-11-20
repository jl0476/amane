"""识别词生产入口的集成测试 (规格 §3.1.6 注入表): 真实扫描流程两库同番号不同类型,
调度发现与清理清单解析注入对应库 ParseRuleSet.
"""

from pathlib import Path

import pytest
from fastapi import HTTPException

from amane.db.models import PARSE_RULE_SCOPE_LIBRARY, MediaFileStatus, TaskType
from amane.db.parse_rules import ParseRuleProvider
from amane.db.repository import Repository
from amane.enums import LibraryAutomation
from amane.events import EventBus
from amane.handlers import RefreshHandler, RefreshPayload, ScanMode
from amane.library import build_footprint
from amane.library.cleanup import footprint as footprint_module
from amane.parsing import ContentType, ParseRuleSet, RuleKind, parse_file_info
from amane.scheduler.service import WatcherService


@pytest.mark.asyncio(loop_scope="function")
async def test_two_libraries_different_rules_via_real_scan(repo: Repository, tmp_path: Path) -> None:
    """两个库对同一番号文件采用不同规则: 扫描扇出的 SCRAPE 载荷 content_type 各随其库;
    类型在全局唯一的 Metadata 上、首建时定, 库规则不改写既有条目 (upsert 契约)."""
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
    (root_b / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
    lib_a = await repo.create_library(name="a", path=str(root_a))
    lib_b = await repo.create_library(name="b", path=str(root_b))
    assert lib_a.id is not None and lib_b.id is not None
    await repo.create_parse_rule(
        scope_type=PARSE_RULE_SCOPE_LIBRARY,
        scope_id=lib_a.id,
        kind=RuleKind.NUMBER_KEYWORD,
        content_type=ContentType.CHINESE,
        pattern="MIDV",
    )
    await repo.create_parse_rule(
        scope_type=PARSE_RULE_SCOPE_LIBRARY,
        scope_id=lib_b.id,
        kind=RuleKind.NUMBER_KEYWORD,
        content_type=ContentType.WESTERN,
        pattern="MIDV",
    )

    provider = ParseRuleProvider(repo)
    result_a = await RefreshHandler(repo, parse_rules=provider).handle(
        RefreshPayload(library_id=lib_a.id, path=str(root_a), scan={ScanMode.add})
    )
    result_b = await RefreshHandler(repo, parse_rules=provider).handle(
        RefreshPayload(library_id=lib_b.id, path=str(root_b), scan={ScanMode.add})
    )
    assert result_a.success is True and result_b.success is True

    assert result_a.followups and result_b.followups
    payload_a = result_a.followups[0].payload
    payload_b = result_b.followups[0].payload
    assert payload_a["number"] == payload_b["number"] == "MIDV-123"
    assert payload_a["content_type"] == "chinese"
    assert payload_b["content_type"] == "western"

    # 库 A 的载荷先建条目; 库 B 的载荷再来不改写既有类型.
    meta_first = await repo.upsert_metadata("MIDV-123", content_type=ContentType.CHINESE)
    meta_again = await repo.upsert_metadata("MIDV-123", content_type=ContentType.WESTERN)
    assert meta_again.id == meta_first.id
    assert meta_again.content_type is ContentType.CHINESE


@pytest.mark.asyncio(loop_scope="function")
async def test_scheduler_and_cleanup_use_rules(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """调度发现解析与清理清单解析注入对应库 ParseRuleSet."""
    root = tmp_path / "lib"
    root.mkdir()
    video = root / "ABC-123.mp4"
    video.write_bytes(b"\x00" * 100)
    lib = await repo.create_library(name="lib", path=str(root), automation=LibraryAutomation.SCRAPE)
    assert lib.id is not None
    await repo.create_parse_rule(
        scope_type=PARSE_RULE_SCOPE_LIBRARY,
        scope_id=lib.id,
        kind=RuleKind.NUMBER_KEYWORD,
        content_type=ContentType.CHINESE,
        pattern="ABC",
    )

    # --- 调度: 文件发现解析按库规则定类型并随 SCRAPE 载荷下发 ---
    service = WatcherService(repo, EventBus(), use_polling=True, parse_rules=ParseRuleProvider(repo))
    await service._on_file_found(video, lib.id)

    media_files = await repo.list_media_files(library_id=lib.id, limit=None)
    assert [f.number for f in media_files] == ["ABC-123"]
    scrape_tasks = await repo.list_tasks(task_types=[TaskType.SCRAPE], limit=10)
    assert len(scrape_tasks) == 1
    assert scrape_tasks[0].payload["content_type"] == "chinese"

    # --- 清理清单: 足迹解析注入对应库 ParseRuleSet (content_type 不影响清单产物, 在注入点断言) ---
    meta = await repo.upsert_metadata("ABC-123", content_type=ContentType.CHINESE)
    assert meta.id is not None
    assert media_files[0].id is not None
    media = await repo.update_media_file(media_files[0].id, metadata_id=meta.id)
    assert media is not None

    captured: list[ParseRuleSet | None] = []
    real_parse = footprint_module.parse_file_info

    def spy(path: str | Path, **kwargs: object) -> object:
        captured.append(kwargs.get("rules"))  # pyright: ignore[reportArgumentType]
        return real_parse(path, has_external_subtitle=bool(kwargs.get("has_external_subtitle", False)))  # pyright: ignore[reportArgumentType,reportCallIssue]

    monkeypatch.setattr(footprint_module, "parse_file_info", spy)
    rules = await ParseRuleProvider(repo).for_library(lib.id)
    outcome = build_footprint.sync(
        library=lib,
        items=[media],
        indexed=[media],
        metas={meta.id: meta},
        include_work_dir=False,
        rules=rules,
    )
    assert outcome.inventory.entries
    assert captured and captured[0] is rules
    assert parse_file_info("/data/ABC-123.mp4", rules=captured[0]).content_type is ContentType.CHINESE
    assert parse_file_info("/data/other.mp4", rules=captured[0]).content_type is ContentType.WESTERN


@pytest.mark.asyncio(loop_scope="function")
async def test_subtree_refresh_keeps_out_of_scope_rows(repo: Repository, tmp_path: Path) -> None:
    """P1-001 回归 (钉 strict_subtree): 子目录范围的 add+remove 只判定该子树.

    范围外行**未被排除** —— 它被保留只能归因于子树口径, 与排除行过滤互不掩护.
    """
    root = tmp_path / "lib"
    incoming = root / "incoming"
    other = root / "other"
    incoming.mkdir(parents=True)
    other.mkdir()
    (incoming / "ABC-123.mp4").write_bytes(b"\x00" * 100)
    (other / "DEF-456.mp4").write_bytes(b"\x00" * 100)
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None

    seed = await RefreshHandler(repo).handle(RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add}))
    assert seed.success and seed.result and seed.result.added == 2

    # 删除范围内的来源文件; 范围外 (other/) 文件仍在盘上.
    (incoming / "ABC-123.mp4").unlink()
    result = await RefreshHandler(repo).handle(
        RefreshPayload(
            library_id=library.id,
            path=str(incoming),
            scan={ScanMode.add, ScanMode.remove},
        )
    )
    assert result.success and result.result and result.result.removed == 1

    rows = {row.path: row.status for row in await repo.list_media_files(library_id=library.id, limit=None)}
    # 范围外行保留 (strict_subtree 钉扎), 范围内已消失的行删除.
    assert set(rows) == {str(other / "DEF-456.mp4")}


@pytest.mark.asyncio(loop_scope="function")
async def test_whole_library_refresh_keeps_excluded_rows(repo: Repository, tmp_path: Path) -> None:
    """钉排除行过滤 (设计 §3.2 第一条): 整库 add+remove 不把排除子树的存量行判失效.

    场景: 先入库、后配排除 (如整理产物落盘之后才配) —— 行不被扫描遍历到, 但不得删除.
    """
    root = tmp_path / "lib"
    sorted_dir = root / "sorted" / "NUM"
    sorted_dir.mkdir(parents=True)
    (sorted_dir / "ABC-123.mp4").write_bytes(b"\x00" * 100)
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None

    seed = await RefreshHandler(repo).handle(RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add}))
    assert seed.success and seed.result and seed.result.added == 1

    # 行已在索引里; 此后配置排除目录 (模拟「产物落盘后才配排除」).
    updated = await repo.update_library(library.id, exclude_dirs=["sorted"])
    assert updated is not None and updated.exclude_dirs == ["sorted"]

    result = await RefreshHandler(repo).handle(
        RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add, ScanMode.remove})
    )
    assert result.success and result.result and result.result.removed == 0

    rows = await repo.list_media_files(library_id=library.id, limit=None)
    assert [row.path for row in rows] == [str(sorted_dir / "ABC-123.mp4")]


@pytest.mark.asyncio(loop_scope="function")
async def test_whole_library_refresh_keeps_baseline_removal(repo: Repository, tmp_path: Path) -> None:
    """整库 REFRESH (path=库根) 的既有行为不变: 已消失的行照常判失效, 含库根外陈旧行."""
    root = tmp_path / "lib"
    root.mkdir()
    (root / "ABC-123.mp4").write_bytes(b"\x00" * 100)
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None

    result = await RefreshHandler(repo).handle(
        RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add})
    )
    assert result.success and result.result and result.result.added == 1

    # 文件移出库根 (模拟整理到库外 / 库路径变更后的陈旧行).
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "ABC-123.mp4").rename(outside / "ABC-123.mp4")

    result = await RefreshHandler(repo).handle(
        RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add, ScanMode.remove})
    )
    assert result.success and result.result and result.result.removed == 1
    assert await repo.list_media_files(library_id=library.id, limit=None) == []


@pytest.mark.asyncio(loop_scope="function")
async def test_subtree_refresh_scrape_fanout_scoped(repo: Repository, tmp_path: Path) -> None:
    """P2-007 回归: 子目录 REFRESH 的 SCRAPE 扇出只覆盖该子树内的待刮文件."""
    root = tmp_path / "lib"
    incoming = root / "incoming"
    sorted_dir = root / "sorted"
    incoming.mkdir(parents=True)
    sorted_dir.mkdir(parents=True)
    (incoming / "ABC-123.mp4").write_bytes(b"\x00" * 100)
    (sorted_dir / "DEF-456.mp4").write_bytes(b"\x00" * 100)
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None

    # 两个文件都已入库且待刮: 子目录 REFRESH 的扇出若不按子树收敛, 会把范围外的 DEF-456 也扇出去.
    seed = await RefreshHandler(repo).handle(RefreshPayload(library_id=library.id, path=str(root), scan={ScanMode.add}))
    assert seed.success and seed.result and seed.result.added == 2

    result = await RefreshHandler(repo).handle(
        RefreshPayload(
            library_id=library.id,
            path=str(incoming),
            scan={ScanMode.add},
            scrape={MediaFileStatus.PENDING},
        )
    )
    assert result.success
    # 扇出只有 incoming 内那一行; sorted/DEF-456.mp4 虽已入库, 但在本次子目录范围之外.
    numbers = [f.payload["number"] for f in (result.followups or [])]
    assert numbers == ["ABC-123"]


@pytest.mark.asyncio(loop_scope="function")
async def test_whole_library_refresh_scrape_fanout_unchanged(repo: Repository, tmp_path: Path) -> None:
    """整库 REFRESH 的扇出既有行为不变: 库根外的陈旧行也被判失效, 待刮照常扇出."""
    root = tmp_path / "lib"
    root.mkdir()
    (root / "ABC-123.mp4").write_bytes(b"\x00" * 100)
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None

    result = await RefreshHandler(repo).handle(
        RefreshPayload(
            library_id=library.id,
            path=str(root),
            scan={ScanMode.add},
            scrape={MediaFileStatus.PENDING},
        )
    )
    assert result.success and result.result
    assert result.result.added == 1 and result.result.scrape == 1
    assert [f.payload["number"] for f in (result.followups or [])] == ["ABC-123"]


@pytest.mark.asyncio(loop_scope="function")
async def test_refresh_payload_scan_job_id_validation(repo: Repository, tmp_path: Path) -> None:
    """scan_job_id: 作业须存在且属于同一库; 校验经 resolve 入口 (与 path 越库同一入口)."""
    from amane.api.models.tasks import RefreshSubmission
    from amane.api.support.task_resolve import resolve_submission

    root = tmp_path / "lib"
    root.mkdir()
    library = await repo.create_library(name="t", path=str(root))
    assert library.id is not None
    other = await repo.create_library(name="o", path=str(tmp_path / "other"))
    assert other.id is not None
    job = await repo.create_scan_job(library_id=library.id, name="j", paths=[])
    assert job.id is not None

    ok = await resolve_submission(
        RefreshSubmission(type="refresh", library_id=library.id, scan={ScanMode.add}, scan_job_id=job.id),
        repo,
        rules_for=None,
    )
    assert ok[0] == TaskType.REFRESH
    payload = ok[1]
    assert isinstance(payload, RefreshPayload)
    assert payload.scan_job_id == job.id

    with pytest.raises(HTTPException) as missing:
        await resolve_submission(
            RefreshSubmission(type="refresh", library_id=library.id, scan={ScanMode.add}, scan_job_id=99999),
            repo,
            rules_for=None,
        )
    assert missing.value.status_code == 422

    with pytest.raises(HTTPException) as cross:
        await resolve_submission(
            RefreshSubmission(type="refresh", library_id=other.id, scan={ScanMode.add}, scan_job_id=job.id),
            repo,
            rules_for=None,
        )
    assert cross.value.status_code == 422
