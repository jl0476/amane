# 字幕中心（在线字幕源 + AI 翻译原轴）实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 按番号从 AVSubtitles / SubtitleCat 下载字幕，必要时把外语原轴交给既有 LLM 翻译成中文，落盘后刷新 `has_external_subtitle`，并提供单条/批量入口与任务结果展示。

**架构：** 新增 `subtitle` 热配置节与两内置字幕源（`crawlers/subtitle/`），新增内部任务 `SUBTITLE_FETCH` 由 `SubtitleFetchHandler` 串起「解析目标→选候选→下载校验→翻译→原子写→刷新标记」；下载走新增 `WebClient.download_bounded` 有界流式接口；冷却状态按 `(source_id, cookie 指纹)` 存于 `AppRuntime` 会话级 `SubtitleSourceState` 并在配置重建时 `reconcile`。

**技术栈：** FastAPI + Pydantic v2 / SQLModel / WebClient (curl_cffi) / parsel / React + Mantine + TanStack Query / schema 驱动设置表单。

**规格：** `docs/superpowers/specs/2026-12-22-subtitle-center-design.md`（rev4，设计 PASS 于 `review-R0004.md`，快照 `bb66a70b…f9f6`；下述 § 均指该文件。实现细节吸收 review-R0004 的 `has_latin` 区间排除 `×`/`÷`，不改设计文本；失败文案保持设计 §7 原文「字幕下载或校验全部失败」，文案修订若需要留待设计阶段单独处理）。

**分支：** 从含规格与计划的当前 HEAD 建 `feature/subtitle-center` 工作树（如 `/data/u01/workspace/amane-subtitle`）。

## 全局约束

- 遵循仓库 AGENTS.md：类型安全第一（Pydantic model 传数据）；导入全放顶部（`TYPE_CHECKING` 除外）；禁 `hasattr/getattr` 反射与全局变量；表测试优先、复用 fixture、必须含边界/非法用例。
- `HotSettings.extra="forbid"`；新配置只加在 `SubtitleConfig` / `SubtitleSourceConfig` 上，不扩既有 section。
- 不新增 `MetadataField` 枚举成员；字幕翻译不走既有译文缓存/合并器。
- `SUBTITLE_FETCH` 是内部任务：不加入 `TaskSubmission` / `RoutineSubmission`，不能经 `POST /tasks` 提交；只走专用端点与 retry。
- robots 口径：一个源参与字幕任务 = `enabled && allow_download`；AVSubtitles 默认两项皆 false，SubtitleCat `allow_download=True`。设置页文案必须含 AVSubtitles robots 限制。
- Cookie 只做 subtitle cookie 的响应掩码与记录脱敏，不改既有 `api_key` 的 API 返回行为。
- 前端绝对类型安全：禁 `as` 断言与 `any`；i18n 严格类型，zh-CN + en 同补；lint/format 不过用 `just fix` / `pnpm fix`，不手改。
- 文档与代码同 commit 同步；中文措辞遵循 `docs/dev/writing.md`。
- 不 push、不动远程；commit 细粒度（每任务至少一个）。
- 全量 pytest 基线有 8 个既有顺序污染失败（`net/test_http.py` 5 + `notifications/test_notifier.py` 3），判断回归前先跑基线。

## 审查重点（Review Focus）

1. Cookie 掩码回传与清除：GET 返回 `"***"` 后前端整段回传 `subtitle.sources`，后端须按来源 `id` 回填真实 cookie；`""`/null/缺失清除；未知 id + `"***"` 422；来源顺序变化不影响、删源丢弃 cookie。测试见任务 1。
2. 候选 `ref` 不得注入任意 URL：下载 URL 只由来源 base_url + 校验过的相对路径/数字 id 构造，带 `http://`/`..`/`//` 的 ref 拒绝。测试见任务 6/7。
3. 冷却隔离与配置重建：按 `(source_id, cookie 指纹)` 记录；匿名配额冷却后保存 Cookie 触发 `apply_rebuild` 必须立即解除冷却；匿名↔已配置切换不复活旧冷却；冷却中的源不发请求。测试见任务 2/8/9。
4. 已存在字幕判定不得误伤：共享目录 A 有字幕、B 无字幕时 B 不被 skip（用 `discover_subtitles` 逐视频配对，不用目录级 `has_external_subtitle`）；链接/自定义目标目录已有同视频不同名字幕也算已存在。测试见任务 5/8。
5. 不安全下载与半成品：下载超 10 MiB、zip 条目/解压超限、恶意成员名、HTML 响应、空/乱码、非 SRT 全部拒绝且不留临时文件；overwrite 原子替换不留 `.tmp`；单文件失败不影响其它文件。测试见任务 3/5/6/8。

---

### 任务 1：`subtitle` 配置节、校验、Cookie 脱敏与 PATCH 回填

**文件：**
- 修改：`src/amane/config/manager.py`（`SubtitleSourceConfig`/`SubtitleConfig` 置于 `HotSettings` 前；`HotSettings.subtitle: SubtitleConfig = SubtitleConfig()`）
- 修改：`src/amane/config/__init__.py`（导出两模型并加入 `__all__`）
- 修改：`src/amane/observability/redact.py`（`redact_hot` 掩码 `subtitle.sources[*].cookie`；`needs_secrets_file` 遇非空返回 True）
- 修改：`src/amane/api/routes/config.py`（`_masked_hot`、`_normalize_subtitle_cookies`，GET/PATCH 用掩码副本）
- 测试：`tests/config/test_subtitle_config.py`（新建）、`tests/observability/test_redact.py`、`tests/observability/test_recorder.py`、`tests/api/test_config_routes.py`

- [ ] **步骤 1：编写失败的测试**

`tests/config/test_subtitle_config.py`（表测试 + 非法组合）：

```python
@pytest.mark.parametrize(("kwargs"), [ ... ] )  # cookie 换行/非 ASCII/超 8192、id 非法、重复 id、重复 kind、id!=kind、cookie 给 subtitlecat、allow_machine_translated 给 avsubtitles、quota_cooldown_seconds 越界
def test_subtitle_source_config_rejects_invalid(kwargs): ...

def test_subtitle_defaults():
    cfg = HotSettings().subtitle
    by_id = {s.id: s for s in cfg.sources}
    assert by_id["avsubtitles"].enabled is False
    assert by_id["avsubtitles"].allow_download is False
    assert by_id["subtitlecat"].enabled is False
    assert by_id["subtitlecat"].allow_download is True
    assert cfg.translate_foreign_subtitles is False
    assert cfg.language_preference is Language.ZH_CN
    assert cfg.existing_policy == "skip"

def test_cookie_blank_strips_to_none():
    s = SubtitleSourceConfig(id="avsubtitles", kind="avsubtitles", name="AV", cookie="  PHPSESSID=x  ")
    assert s.cookie == "PHPSESSID=x"
    assert SubtitleSourceConfig(id="avsubtitles", kind="avsubtitles", name="AV", cookie="  ").cookie is None
```

`tests/observability/test_redact.py`：`test_needs_secrets_file` 表加 `{"subtitle": {"sources": [{"cookie": "PHPSESSID=x"}]}}` → True、`cookie=None` → False；`redact_hot` 测试断言 cookie → `"***"` 且原对象未被修改。`tests/observability/test_recorder.py` 两个 zip 测试在 `HotSettings` 上设 `hot.subtitle.sources[0].cookie="PHPSESSID=secret"`，默认导出断言 `"***"` 且 `SECRETS_HOT_FILENAME` 不出现，`include_secrets=True` 断言恢复明文。

`tests/api/test_config_routes.py` 新增 `TestSubtitleCookieMasking`：

```python
async def test_get_masks_and_patch_backfills_cookie(client):
    src = {"id": "avsubtitles", "kind": "avsubtitles", "name": "AVSubtitles", "enabled": True, "allow_download": True,
           "use_proxy": True, "rate_limit": 1.0, "cooldown_seconds": 60, "quota_cooldown_seconds": 3600,
           "cookie": "PHPSESSID=real", "allow_machine_translated": False}
    assert (await client.patch("config", json={"subtitle": {"sources": [src], "existing_policy": "skip"}})).status_code == 200
    got = (await client.get("config")).json()["subtitle"]["sources"][0]
    assert got["cookie"] == "***"
    src2 = {**src, "cookie": "***", "rate_limit": 2.0}
    assert (await client.patch("config", json={"subtitle": {"sources": [src2]}})).status_code == 200
    assert (await client.get("config")).json()["subtitle"]["sources"][0]["cookie"] == "***"
    # 持久化文件仍保存真实 cookie(读 config.toml 断言), 内存 config 也保留真值
    # "" 或 null 清除 → GET cookie is None; 未知 id + "***" → 422; 已知 id 但已存 cookie 为 None + "***" → None; 来源顺序交换仍按 id 回填; 删除源 → GET 无该源
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/config/test_subtitle_config.py tests/observability/test_redact.py tests/api/test_config_routes.py -q`
预期：FAIL（`SubtitleConfig` 不存在 / 字段缺失）。

- [ ] **步骤 3：实现**

- `config/manager.py` 新增模型（字段与默认值逐字照 §3.1）：

```python
class SubtitleSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["avsubtitles", "subtitlecat"]
    name: str
    enabled: bool = False
    allow_download: bool = False
    use_proxy: bool = True
    rate_limit: float = Field(1.0, ge=0.1, le=100)
    cooldown_seconds: int = Field(60, ge=0, le=3600)
    quota_cooldown_seconds: int = Field(3600, ge=0, le=86400)
    cookie: str | None = None
    allow_machine_translated: bool = False

class SubtitleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[SubtitleSourceConfig] = Field(default_factory=lambda: [ ...两内置默认... ])
    translate_foreign_subtitles: bool = False
    language_preference: Literal[Language.ZH_CN, Language.ZH_TW] = Language.ZH_CN
    existing_policy: Literal["skip", "overwrite"] = "skip"
```

校验：

- `SubtitleSourceConfig`：`id` 匹配 `^[a-z0-9_-]+$`；`cookie` before-validator `strip()` 空→None、拒绝换行/非 ASCII/`len>8192`；after-validator：`cookie is not None` 仅 `kind=="avsubtitles"` 合法，`allow_machine_translated=True` 仅 `kind=="subtitlecat"` 合法。
- `SubtitleConfig`：`sources` 中 `id` 唯一、`kind` 唯一，且内置两源要求 id 与 kind 一一对应（`avsubtitles`↔`avsubtitles`、`subtitlecat`↔`subtitlecat`；本期仅内置两源，拒绝其它 id 组合）。

- `observability/redact.py`：`needs_secrets_file` 检查 `subtitle.sources` 任一非空 `cookie`；`redact_hot` 把非空 `cookie` 置 `REDACTION_PLACEHOLDER`。
- `api/routes/config.py`：
  - `def _masked_hot(hot: HotSettings) -> HotSettings`: `model_copy(deep=True)` 后把非空 subtitle cookie 置 `REDACTION_PLACEHOLDER`；GET/PATCH 均返回它。
  - `def _normalize_subtitle_cookies(req: dict[str, Any], current: SubtitleConfig) -> dict[str, Any]`：复制 req；仅当 `subtitle` 为 dict 且含 `sources` 列表时处理每个条目 dict：按 `id` 匹配 `current.sources`；`cookie == "***"` 时：id 在 `current.sources` 中 → 回填该源已存 cookie（已存为 None 时结果仍为 None），id 不在当前配置 → 抛 `HTTPException(422, detail=...)`；`cookie` 缺失/`None`/`""` → 置 `None`；其它原样。识别不了的结构留给 Pydantic 422。在 `update_config` 的 `preview = config.preview(snapshot)` 前处理，并注意不要让 `preview` 看到掩码串；`config.update` 仍用归一后的 patch。
- 测试里配置 API 的 `config.toml` 通过 `client` 夹具目录 `data_dir` 读取；如现有 fixture 不暴露路径，用 `app.state` 或临时目录读取。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/config/test_subtitle_config.py tests/observability/test_redact.py tests/observability/test_recorder.py tests/api/test_config_routes.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/config/manager.py src/amane/config/__init__.py src/amane/observability/redact.py src/amane/api/routes/config.py tests/config/test_subtitle_config.py tests/observability/test_redact.py tests/observability/test_recorder.py tests/api/test_config_routes.py
git commit -m "feat(config): subtitle 配置节与 cookie 掩码/回填"
```

### 任务 2：字幕域模型、源接口、冷却状态与能力枚举

**文件：**
- 创建：`src/amane/crawlers/subtitle/__init__.py`（空或导出）
- 创建：`src/amane/crawlers/subtitle/models.py`
- 创建：`src/amane/crawlers/subtitle/base.py`
- 创建：`src/amane/crawlers/subtitle/state.py`
- 修改：`src/amane/plugins/models.py`（`SourceCapability.SUBTITLE_SOURCE = "subtitle_source"`）
- 测试：`tests/crawlers/subtitle/test_models.py`、`tests/crawlers/subtitle/test_state.py`

- [ ] **步骤 1：编写失败的测试**

`test_models.py`：

```python
@pytest.mark.parametrize(("raw", "expected"), [
    ("zh", SubtitleLanguage.ZH), ("zh-cn", SubtitleLanguage.ZH_CN), ("zh_cn", SubtitleLanguage.ZH_CN),
    ("zh-tw", SubtitleLanguage.ZH_TW), ("zh_tw", SubtitleLanguage.ZH_TW),
    ("ja", SubtitleLanguage.JA), ("jp", SubtitleLanguage.JA), ("en", SubtitleLanguage.EN),
    ("ko", SubtitleLanguage.OTHER), ("orig", SubtitleLanguage.OTHER), ("", SubtitleLanguage.OTHER),
])
def test_normalize_subtitle_language(raw, expected): ...

@pytest.mark.parametrize(("lang", "pref", "rank"), [
    (SubtitleLanguage.ZH_CN, Language.ZH_CN, 0), (SubtitleLanguage.ZH, Language.ZH_CN, 1),
    (SubtitleLanguage.ZH_TW, Language.ZH_CN, 2), (SubtitleLanguage.ZH_TW, Language.ZH_TW, 0),
    (SubtitleLanguage.ZH_CN, Language.ZH_TW, 2),
])
def test_chinese_language_rank(lang, pref, rank): ...

def test_source_capability_has_subtitle_source():
    assert SourceCapability.SUBTITLE_SOURCE == "subtitle_source"
```

`test_state.py`（注入 clock 保证确定性）：

```python
def test_cooldown_checked_and_expires():
    now = 100.0
    st = SubtitleSourceState(clock=lambda: now)
    st.cooldown("avsubtitles", 60, cookie=None)
    assert st.is_cooling("avsubtitles", cookie=None) is True
    now = 160.0
    assert st.is_cooling("avsubtitles", cookie=None) is False

def test_cookie_change_invalidates_cooldown():
    st = SubtitleSourceState(clock=lambda: 100.0)
    st.cooldown("avsubtitles", 3600, cookie=None)
    assert st.is_cooling("avsubtitles", cookie="PHPSESSID=x") is False

@pytest.mark.parametrize("cookie_value", [None, "PHPSESSID=a", "PHPSESSID=b"])
def test_reconcile_only_clears_changed_fingerprint(cookie_value): ...  # 设置 a 冷却, reconcile 传相同→仍冷却; 传不同/匿名→清除
def test_reconcile_clears_deleted_source(): ...  # 设置 a/b 冷却, reconcile 只传 {a: None} → b 被 clear
def test_cooldown_zero_seconds_not_cooling(): ...
def test_clear_removes_entry(): ...
async def test_source_wrappers_enter_limiter_and_set_max_attempts(): ...
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/crawlers/subtitle/test_models.py tests/crawlers/subtitle/test_state.py -q`
预期：FAIL（模块不存在）。

- [ ] **步骤 3：实现**

- `models.py`：`SubtitleLanguage`（`zh`/`zh_cn`/`zh_tw`/`ja`/`en`/`other`）、`SubtitleOrigin`（`native_chinese`/`native_foreign`/`machine`）、`SubtitleCandidate`/`SubtitleFile`（逐字照 §4 与 §3.3）；`normalize_subtitle_language(raw: str) -> SubtitleLanguage`；`chinese_language_rank(language, preference) -> int | None`（按 §3.4，非中文返回 None）；异常类 `SubtitleSourceError(Exception)`、`SubtitleQuotaExceededError(SubtitleSourceError)`。
- `base.py`：

```python
class SubtitleSource(ABC):
    def __init__(self, web_client: WebClient, config: SubtitleSourceConfig) -> None:
        self._web = web_client
        self.config = config
        self._limiter = AsyncLimiter(1, 1 / config.rate_limit)
    @property
    def source_id(self) -> str: return self.config.id
    def _cookies(self) -> dict[str, str]: return {}
    def _use_proxy(self) -> bool: return self.config.use_proxy
    async def _get_text(self, url: str, *, headers: dict[str, str] | None = None) -> str:
        async with self._limiter:
            resp = await self._web.request("GET", url, headers=headers, cookies=self._cookies(), use_proxy=self._use_proxy(), max_attempts=1)
        return resp.text
    async def _download(self, url: str, dest: Path, *, headers: dict[str, str] | None = None, max_bytes: int) -> bool:
        async with self._limiter:
            return await self._web.download_bounded(url, dest, headers=headers, cookies=self._cookies(), use_proxy=self._use_proxy(), max_bytes=max_bytes)
    @abstractmethod
    async def search(self, number: str) -> list[SubtitleCandidate]: ...
    @abstractmethod
    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile: ...
```
统一包装保证每个源的每次出站（HTML GET + 二进制下载）都过 `_limiter` 且 `max_attempts=1`（重试预算集中在 handler）。

- `state.py`：`SubtitleSourceState(clock: Callable[[], float] = time.monotonic)`，内部 `dict[str, tuple[float, str]]`（`cooldown_until`, `cookie_fp`）；`_cookie_fp(cookie) -> str`（`"anon"` 或 `hashlib.sha256(cookie.encode()).hexdigest()`，不存明文）；`is_cooling(source_id, *, cookie)`（到期/指纹不符→False 并清过期或陈旧条目）、`cooldown(source_id, seconds, *, cookie)`（`seconds <= 0` 不入表）、`clear(source_id)`、`reconcile(cookies: Mapping[str, str | None])`（先 clear 所有不在 `cookies` 键中的旧源条目（删除源），再对每个传入源：当前指纹与已存不符→clear）。
- `plugins/models.py` 加枚举值。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/crawlers/subtitle/test_models.py tests/crawlers/subtitle/test_state.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/subtitle src/amane/plugins/models.py tests/crawlers/subtitle/test_models.py tests/crawlers/subtitle/test_state.py
git commit -m "feat(subtitle): 字幕域模型、源接口与 cookie 指纹冷却状态"
```

### 任务 3：字幕校验器、SRT 工具与拉丁字母判定

**文件：**
- 创建：`src/amane/crawlers/subtitle/validator.py`
- 创建：`src/amane/crawlers/subtitle/srt.py`
- 修改：`src/amane/utils/language.py`（`LATIN` 正则 + `has_latin`；排除 `×` U+00D7 / `÷` U+00F7）
- 测试：`tests/crawlers/subtitle/test_validator.py`、`tests/crawlers/subtitle/test_srt.py`、`tests/utils/test_utils.py`

- [ ] **步骤 1：编写失败的测试**

`test_validator.py`（fixture 小数据在测试内构造）：

```python
@pytest.mark.parametrize(("raw_bytes", "expected_prefix"), [
    (b"\xef\xbb\xbf" + SRT_UTF8, "1\n"), (SRT_UTF8, "1\n"),
    (SRT_GB18030, "1\n"), (SRT_BIG5, "1\n"), (SRT_SHIFT_JIS, "1\n"), (SRT_EUC_JP, "1\n"),
])
def test_decode_encodings(raw_bytes, expected_prefix): assert decode_subtitle(raw_bytes).startswith(expected_prefix)
def test_invalid_bytes_and_html_rejected():  # b"\xff\xff\x80\x80" 与 " \n<!DOCTYPE html>..." 与 "<html>..."
def test_empty_and_missing_timecode_rejected(): ...
def test_zip_valid_returns_single_srt(): ...
@pytest.mark.parametrize("bad_zip", [17 条目, 0 个 .srt, 2 个 .srt, 成员名 "../x.srt", "/abs.srt"])
def test_zip_rejects(bad_zip): ...
def test_zip_uncompressed_cap_monkeypatched(monkeypatch): ...  # monkeypatch MAX_SUBTITLE_UNCOMPRESSED_BYTES=8
@pytest.mark.parametrize(("text", "ok"), [
    ("[SSIS-123] title", "SSIS-123", True), ("SSIS-328-123", "SSIS-123", False),
    ("SSIS-1230", "SSIS-123", False), ("ssis 123", "SSIS-123", False), ("[FC2-778300]", "FC2-778300", True),
])
def test_number_matches_exact(text, target, ok): ...
```

`test_srt.py`：

```python
def test_parse_render_roundtrip():  # 2 cue，保留 index/timecode/多行正文
def test_parse_rejects_bad_structure():  # 缺序号/缺时间码/无正文
def test_chunk_limits():  # max_cues=2 / max_chars=小值 按 cue 分块; 单 cue 超 max_chars 抛 SubtitleValidationError
def test_apply_translated_chunk_preserves_original_timecode():  # 译文改时间码或序号 → 仍保留原 timecode/index; 只换 text
@pytest.mark.parametrize("bad_translated", ["", "not srt", 少一条, 序号不匹配])
def test_apply_translated_chunk_rejects(bad_translated): ...
```

`test_validator.py` 再加 `validate_srt_text(text: str) -> str` 用例：正常 SRT 返回 LF 归一文本；空串/`<html>`（含 BOM/空白前缀）/无时间码行 → 抛 `SubtitleValidationError`。

`test_utils.py` 加表：`has_latin` 对 `"English"` True，`"こんにちは"`/`"汉字"`/`"한국어"`/`"Кириллица"`/`"×÷"` False。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/crawlers/subtitle/test_validator.py tests/crawlers/subtitle/test_srt.py tests/utils/test_utils.py -q`
预期：FAIL（模块/函数不存在）。

- [ ] **步骤 3：实现**

- `validator.py`：常量 `MAX_SUBTITLE_DOWNLOAD_BYTES = 10 * 1024 * 1024`、`MAX_SUBTITLE_ZIP_ENTRIES = 16`、`MAX_SUBTITLE_UNCOMPRESSED_BYTES = 10 * 1024 * 1024`；`class SubtitleValidationError(ValueError)`；`decode_subtitle(raw: bytes) -> str`（顺序 `utf-8-sig`/`utf-8`/`gb18030`/`big5`/`shift_jis`/`euc_jp`，全部失败抛错；换行归一 LF）；`validate_subtitle_bytes(payload: bytes, *, is_zip: bool, name: str = "") -> SubtitleFile`：zip 分支检查条目数、总解压字节（声明值与实际读取都限长）、成员名（拒绝空、绝对路径、含 `..` 段、反斜杠路径段逃逸）、恰 1 个 `.srt`（大小写不敏感、跳过目录）；zlib 解压错误转 `SubtitleValidationError`；普通分支直接解码；随后调用公开 `validate_srt_text(text: str) -> str`（非空、去 BOM/空白后不以 `<html`/`<!doctype` 开头、至少一行 `^\d{2}:\d{2}:\d{2}[,.]\d{3} --> `；通过则返回 LF 归一文本，失败抛 `SubtitleValidationError`）并返回 `SubtitleFile(name=..., text=...)`。`validate_srt_text` 在 `validator.py` 模块级导出，任务 8 译文校验复用同一函数。
- 番号 helper 同放 `validator.py`：`normalize_number(s: str) -> str`（只留字母数字、casefold）；`number_matches(text: str, target: str) -> bool`（用正则 `(?i)(?<![A-Za-z0-9])(?:FC2-)?[A-Za-z0-9]+-\d+(?:-\d+)*|\b\d{6}-\d{3}\b` 抽 token，任一 `normalize_number(token) == normalize_number(target)`；`SAMPLE` 里 `SSIS-328-123` 抽完整 token 不匹配 `SSIS-123`）。
- `srt.py`：`SrtCue` dataclass（`index: str`、`timecode: str`、`text: str`）；`parse_srt(text) -> list[SrtCue]`（空行分块，首行纯数字、次行含 `-->`，剩余为正文；非法抛 `SubtitleValidationError`）；`render_srt(cues) -> str`（块间空行、末尾换行）；`chunk_srt(cues, *, max_cues=SUBTITLE_TRANSLATE_CHUNK_CUES, max_chars=SUBTITLE_TRANSLATE_CHUNK_CHARS) -> list[list[SrtCue]]`（常量 `SUBTITLE_TRANSLATE_CHUNK_CUES = 200`、`SUBTITLE_TRANSLATE_CHUNK_CHARS = 200_000`；按顺序打包，任一单 cue 文本字符 > max_chars 抛错）；`apply_translated_chunk(original: Sequence[SrtCue], translated_text: str) -> list[SrtCue]`（解析译文，要求 cue 数相等且 `index` 序列一致，否则抛错；返回原 index/timecode + 译文 text 的新 cue 列表）。
- `utils/language.py`：`LATIN = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u1e00-\u1eff]")`；`has_latin(s) -> bool`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/crawlers/subtitle/test_validator.py tests/crawlers/subtitle/test_srt.py tests/utils/test_utils.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/subtitle/validator.py src/amane/crawlers/subtitle/srt.py src/amane/utils/language.py tests/crawlers/subtitle/test_validator.py tests/crawlers/subtitle/test_srt.py tests/utils/test_utils.py
git commit -m "feat(subtitle): 校验器、SRT 分块/重拼与 has_latin"
```

### 任务 4：任务类型、结果模型与协议联合

**文件：**
- 修改：`src/amane/db/models.py`（`TaskType.SUBTITLE_FETCH = "subtitle_fetch"`）
- 修改：`src/amane/db/repos/tasks.py`（`_EXCLUSIVE_FIELDS[TaskType.SUBTITLE_FETCH] = "metadata_id"`）
- 修改：`src/amane/handlers/models.py`（`SubtitleFetchPayload`、`SubtitleFileOutcome`、`SubtitleFetchResult`，逐字照 §3.3）
- 修改：`src/amane/api/models/tasks.py`（`TaskResultPayload` 加 `SubtitleFetchResult`）
- 测试：`tests/handlers/test_protocol.py`、`tests/db/test_task_enqueue_batch.py`、`tests/api/test_tasks.py`

- [ ] **步骤 1：编写失败的测试**

`tests/handlers/test_protocol.py` 的 `RESULT_CASES` 加：

```python
pytest.param(
    SubtitleFetchResult(
        metadata_id=7, source="avsubtitles", language=SubtitleLanguage.ZH, origin=SubtitleOrigin.NATIVE_CHINESE,
        translated=False, raw_language="zh",
        files=[SubtitleFileOutcome(media_file_id=3, status="written", path="/lib/ABC-123.srt")],
    ),
    id="subtitle_fetch",
),
pytest.param(SubtitleFetchResult(metadata_id=8, skipped="no_media"), id="subtitle_fetch_skipped"),
```

`tests/db/test_task_enqueue_batch.py` 加参数化行：`TaskType.SUBTITLE_FETCH, {"metadata_id": 5}` 两次 `create_task` 返回同一 id；`{"metadata_id": 6}` 得到新 id；`{"metadata_id": True}`（bool）不互斥（两次不同 id）。`tests/api/test_tasks.py` 加 `POST /tasks {"type":"subtitle_fetch","metadata_id":1}` → 422；并把一个 `SUBTITLE_FETCH` 任务置 failed 后 `POST /tasks/batch {"action":"retry","task_ids":[id]}`，断言新任务 type/payload（含 metadata_id/覆盖字段）一致。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/handlers/test_protocol.py tests/db/test_task_enqueue_batch.py tests/api/test_tasks.py -q`
预期：FAIL（枚举/模型不存在）。

- [ ] **步骤 3：实现**

- `TaskType` 追加 `SUBTITLE_FETCH = "subtitle_fetch"`（放 `ACTOR_MAPPING_SYNC` 之后）。
- `handlers/models.py` 在末尾追加三模型（字段逐字照 §3.3，`language: SubtitleLanguage | None`、`origin: SubtitleOrigin | None`；从 `..crawlers.subtitle.models` 导入两枚举）；确保 `handlers/__init__.py` 的 `from .models import *` 自动导出。
- `api/models/tasks.py` 导入并在 `TaskResultPayload` 加 `| SubtitleFetchResult`；不碰 `TaskSubmission` / `RoutineSubmission`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/handlers/test_protocol.py tests/db/test_task_enqueue_batch.py tests/api/test_tasks.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/db/models.py src/amane/db/repos/tasks.py src/amane/handlers/models.py src/amane/api/models/tasks.py tests/handlers/test_protocol.py tests/db/test_task_enqueue_batch.py tests/api/test_tasks.py
git commit -m "feat(tasks): SUBTITLE_FETCH 任务类型、互斥键与结果模型"
```

### 任务 5：WebClient.download_bounded、目录扫描 helper 与刷新标记扩展

**文件：**
- 修改：`src/amane/net/http.py`（新增公开 `download_bounded`，传输失败传播 `RequestError`、内部 `max_attempts=1`；`_download_bounded` 增 `headers`/`cookies`/`raise_transport` 形参）
- 修改：`src/amane/library/rules.py`（拆出 `has_subtitle_in_dir`，`has_companion_subtitle` 复用）
- 修改：`src/amane/library/__init__.py`（导出 `has_subtitle_in_dir`）
- 修改：`src/amane/handlers/_common.py`（`refresh_external_subtitle(..., *, consume_path: Path | None = None)`）
- 测试：`tests/net/test_http.py`、`tests/library/test_rules.py`、`tests/handlers/test_common.py`

- [ ] **步骤 1：编写失败的测试**

`tests/net/test_http.py` 新类 `TestBoundedDownload`（复用 `_StubSession`/`_StubResponse`）：

```python
async def test_download_bounded_passes_headers_cookies_and_caps(monkeypatch, tmp_path):
    client = WebClient(limiters=RateLimiters(default_rate=100))
    session = _StubSession(_StubResponse(content=b"x" * 11, chunks=[b"x" * 11]))
    monkeypatch.setattr(client, "_session", session)
    dest = tmp_path / "sub.tmp"
    ok = await client.download_bounded("https://www.avsubtitles.com/download_sub.php?subid=1&revid=2", dest,
        headers={"Referer": "https://www.avsubtitles.com/download_page.php?subid=1&revid=2"},
        cookies={"PHPSESSID": "abc"}, use_proxy=True, max_bytes=10)
    assert ok is False and not dest.exists()
    call = session.calls[0]
    assert call["headers"]["Referer"].endswith("download_page.php?subid=1&revid=2")
    assert call["cookies"] == {"PHPSESSID": "abc"} and call["stream"] is True

class _RecordingFailingSession(_StubSession):
    async def request(self, method: str, url: str, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        raise CurlError("unexpected eof")

async def test_download_bounded_propagates_request_error_without_inner_retry(monkeypatch, tmp_path):
    client = WebClient(limiters=RateLimiters(default_rate=100), max_retries=2)
    session = _RecordingFailingSession()
    monkeypatch.setattr(client, "_session", session)
    with pytest.raises(RequestError):
        await client.download_bounded("https://www.avsubtitles.com/x", tmp_path / "x", max_bytes=10)
    assert len(session.calls) == 1  # max_attempts=1，不叠加 WebClient 内置重试

class _StreamFailingResponse(_StubResponse):
    async def aiter_content(self):
        yield b"partial"
        raise CurlError("unexpected eof during stream")

async def test_download_bounded_stream_error_becomes_request_error_and_cleans_dest(monkeypatch, tmp_path):
    client = WebClient(limiters=RateLimiters(default_rate=100))
    monkeypatch.setattr(client, "_session", _StubSession(_StreamFailingResponse(stream=True)))
    dest = tmp_path / "x"
    with pytest.raises(RequestError):
        await client.download_bounded("https://example.com/x", dest, max_bytes=10)
    assert not dest.exists()  # 流读取传输错误同样清理临时文件

async def test_download_bounded_success_writes_exact_bytes(...): assert ok True, dest.read_bytes() == b"12345"
async def test_download_legacy_bounded_keeps_inner_retries(monkeypatch, tmp_path):
    client = WebClient(limiters=RateLimiters(default_rate=100), max_retries=2)
    session = _RecordingFailingSession()
    monkeypatch.setattr(client, "_session", session)
    assert await client.download("https://pics.example/a.jpg", tmp_path / "a.jpg", max_bytes=10) is False
    assert len(session.calls) == 3  # legacy download(..., max_bytes) 仍走 WebClient 默认 1+2 次重试
```

`tests/library/test_rules.py` 加 `has_subtitle_in_dir.sync` 表测试（从 `amane.library` 导入，与 `has_companion_subtitle` 同面；目录内有 `.srt`/空扩展名/目录不可读）。`tests/handlers/test_common.py` 加：视频目录无字幕、字幕在链接侧目录（`consume_path=link_dir / "ABC-123.srt"`）→ `refresh_external_subtitle(..., consume_path=...)` 写回 True；默认 `consume_path=None` 时只查视频目录不变；链接侧陈旧路径（不存在但视频目录有）也 True。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/net/test_http.py -k bounded tests/library/test_rules.py tests/handlers/test_common.py -q`
预期：FAIL（`download_bounded`、`has_subtitle_in_dir`、`consume_path` 不存在）。

- [ ] **步骤 3：实现**

- `net/http.py`：`_download_bounded` 签名加 `headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None, raise_transport: bool = False, max_attempts: int | None = None`；内部 `request("GET", url, headers=headers, cookies=cookies, max_attempts=max_attempts, use_proxy=..., egress=..., stream=True)`（`max_attempts=None` 保持既有 `download` 的 WebClient 默认重试）；初始 `request` 的 `except RequestError` 与流读取分支都按 `raise_transport` 归类：

```python
# 流读取分支（async for chunk in resp.aiter_content()）:
#   except RequestError: if raise_transport: raise; log; return False
#   except (CurlError, TimeoutError) as e:
#       err = RequestError(url, RequestFailure(kind=FailureKind.CURL if isinstance(e, CurlError) else FailureKind.TIMEOUT, message=str(e)))
#       if raise_transport: raise err
#       log; return False
#   except (OSError, Exception) as e: log; return False   # 写盘/其它非传输错误仍 False
```

新增：

```python
async def download_bounded(self, url, dest, *, headers=None, cookies=None, use_proxy=True, egress=None, max_bytes) -> bool:
    """带 headers/cookies 的限长流式下载; 请求或流读取传输失败抛 RequestError; 超限/写盘失败返回 False 并删除 dest."""
    try:
        ok = await self._download_bounded(url, dest, use_proxy=use_proxy, egress=egress, max_bytes=max_bytes,
                                          headers=headers, cookies=cookies, raise_transport=True, max_attempts=1)
    except BaseException:
        with contextlib.suppress(OSError): dest.unlink(missing_ok=True)
        raise
    if not ok:
        with contextlib.suppress(OSError): dest.unlink(missing_ok=True)
    return ok
```

既有 `download` 调用 `_download_bounded` 时不传 `headers`/`cookies`/`raise_transport`/`max_attempts`（保持原重试与返回 False 语义）。

- `library/rules.py`：`@in_thread def has_subtitle_in_dir(directory: Path, subtitle_extensions: Sequence[str]) -> bool`（原 `has_companion_subtitle` 的目录扫描部分，空扩展名 False、OSError False）；`has_companion_subtitle` 保留自身后缀判定再调 `has_subtitle_in_dir(video_path.parent, ...)`。
- `handlers/_common.py::refresh_external_subtitle`：`found = await has_companion_subtitle(Path(media.path), extensions)`；`if not found and consume_path is not None: found = await has_subtitle_in_dir(consume_path.parent, extensions)`；其余写回不变。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/net/test_http.py tests/library/test_rules.py tests/handlers/test_common.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/net/http.py src/amane/library/rules.py src/amane/library/__init__.py src/amane/handlers/_common.py tests/net/test_http.py tests/library/test_rules.py tests/handlers/test_common.py
git commit -m "feat(net): 带请求头的有界下载与字幕目录扫描扩展"
```

### 任务 6：AVSubtitles 字幕源

**文件：**
- 创建：`src/amane/crawlers/subtitle/avsubtitles.py`
- 测试：`tests/crawlers/subtitle/test_avsubtitles.py`（fixture HTML/zip 字符串写在测试内）

- [ ] **步骤 1：编写失败的测试**

用 `FakeWeb`（异步 `request(method, url, **kwargs)` 记录调用并返回带 `text`/`status_code`/`headers` 的对象；`download_bounded(url, dest, **kwargs)` 写 fixture 字节到 `dest`，可配置抛 `RequestError` 或返回 False）与内置夹具：

```python
SEARCH_HTML = """<div class="card"><a href="/movie123/ssis-123">SSIS-123 ...</a><span class="title">[SSIS-123] title</span></div>
<div class="card"><a href="/movie124/ssis-328-123">SSIS-328-123</a></div>"""
MOVIE_HTML = """<div id="subtitles_list"><a href="/movie123/ssis-123/subtitles/zh/9001">zh SRT</a>
<a href="/movie123/ssis-123/subtitles/ja/9002">ja SRT</a><a href="/movie123/ssis-123/subtitles/en/9003">en ASS</a></div>"""
DETAIL_HTML = """<form><input type="hidden" name="subid" value="9001"><input type="hidden" name="revid" value="20260101000000"></form>"""
QUOTA_HTML = "Due to abuse, a download limit has been set temporary. ..."
```

断言：

```python
async def test_search_filters_exact_number_and_builds_candidates():
    src = AVSubtitlesSource(FakeWeb(...), config_for("avsubtitles", cookie="PHPSESSID=x"))
    cands = await src.search("SSIS-123")
    assert [(c.language, c.origin, c.ref["subid"]) for c in cands] == [
        (SubtitleLanguage.ZH, SubtitleOrigin.NATIVE_CHINESE, "9001"),
        (SubtitleLanguage.JA, SubtitleOrigin.NATIVE_FOREIGN, "9002"),
    ]  # 328-123 与 ASS 被过滤
    # search 请求带 PHPSESSID cookie, 查询参数保留连字符
async def test_search_fc2_ppv_query_is_normalized(): ...  # FC2-PPV-778300 → search=FC2-778300
async def test_download_flow_order_referer_cookie_and_zip():
    # 校验调用序列: 详情页 → download_page → download_sub; 后两步带 Referer; download_bounded 带 cookies/use_proxy/max_bytes
    # 校验返回 SubtitleFile.text 是 zip 内 .srt 解码正文
async def test_quota_html_raises_quota_error():
    with pytest.raises(SubtitleQuotaExceededError): await src.download(cand)
async def test_download_rejects_foreign_ref():
    # ref["movie"]="https://evil.example/x" 或 subid="../1" → 抛 SubtitleSourceError, 不发请求
async def test_download_request_error_propagates_and_false_becomes_validation_error():
    # FakeWeb.download_bounded 抛 RequestError → 源不吞, 原样传播; 返回 False(超限/写盘) → 抛 SubtitleValidationError（不重试不冷却）
async def test_all_outbound_calls_enter_limiter_and_use_max_attempts_1():
    # 替换 src._limiter 为计数替身: 详情/下载页/下载各进入一次; request 收到 max_attempts==1; download_bounded 收到 headers/cookies/use_proxy/max_bytes
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/crawlers/subtitle/test_avsubtitles.py -q`
预期：FAIL（模块不存在）。

- [ ] **步骤 3：实现**

`class AVSubtitlesSource(SubtitleSource)`，`BASE_URL = "https://www.avsubtitles.com"`：
- cookie 解析 helper `_cookie_dict(cookie: str | None) -> dict[str, str]`（按 `;` 分段、`partition("=")`，忽略空/无 `=` 段）；重写 `_cookies(self)` 返回它；所有 HTML GET 统一走 `await self._get_text(url, headers=...)`、二进制下载统一走 `await self._download(url, dest, headers=..., max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)`（两者内部都有 `_limiter` 与 `max_attempts=1`）；`_check_quota(text)`（大小写不敏感含 `Due to abuse, a download limit` → 抛 `SubtitleQuotaExceededError` 文案「今日匿名下载额度已用完/受限；在设置填写并保存 AVSubtitles Cookie 后立即生效，或稍后再试」）。
- `search(number)`：查询串 `_search_query(number)`（`FC2-PPV-<id>` → `FC2-<id>`，其余原样）；`await self._get_text(f"{BASE}/search_results.php?search={quote(query)}")`；parsel 解析 `.card`，找 card 内 `/movie\d+/[^/]+` 链接与标题文本，`number_matches(title + " " + href, number)` 精确过滤；逐匹配 movie 用 `_get_text` GET 详情页；解析 `a[href*="/subtitles/"]`，正则 `^/movie\d+/[^/]+/subtitles/([^/]+)/([^/]+)$` 取 lang/subid；行文本含 `ass`/`ssa`/`vtt`（大小写不敏感）过滤；返回候选（`source_id=self.source_id`、`language=normalize_subtitle_language(lang)`、`raw_language=lang`、`origin=NATIVE_CHINESE if language in {ZH,ZH_CN,ZH_TW} else NATIVE_FOREIGN`、`fmt="srt"`、`title=行文本.strip()`、`score=None`、`ref={"movie": movie_path, "lang": lang, "subid": subid}`）。
- `download(candidate)`：校验 `ref` 键集合与值形态（`movie` 匹配 `^/movie\d+/[^/]+$`、`lang` `^[a-z0-9_-]+$`、`subid` `^\d+$`；不通过抛 `SubtitleSourceError`）；`detail_url = f"{BASE}{movie}/subtitles/{lang}/{subid}"` 用 `self._get_text(detail_url)`（检查 quota）；parsel 取 `input[name="subid"]`/`input[name="revid"]` 的 `value`（缺失抛 `SubtitleSourceError`）；`page_url = f"{BASE}/download_page.php?subid={subid}&revid={revid}"` 用 `self._get_text(page_url, headers={"Referer": detail_url})`（检查 quota）；在 `with tempfile.TemporaryDirectory(prefix="amane-subtitle-") as td:` 内 `dest = Path(td)/"payload"`，`ok = await self._download(f"{BASE}/download_sub.php?subid={subid}&revid={revid}", dest, headers={"Referer": page_url}, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)`；`RequestError` 由 `_download` 原样传播；`ok is False`（超限/写盘失败）→ 抛 `SubtitleValidationError("字幕下载失败或超过大小上限")`（候选级不重试）；读 bytes，先以 UTF-8/errors=ignore 解出片段判 quota → 抛 quota；再 `validate_subtitle_bytes(payload, is_zip=True)` 返回 `SubtitleFile`（zip 成员名保留为 `name`）。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/crawlers/subtitle/test_avsubtitles.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/subtitle/avsubtitles.py tests/crawlers/subtitle/test_avsubtitles.py
git commit -m "feat(subtitle): AVSubtitles 内置字幕源"
```

### 任务 7：SubtitleCat 字幕源

**文件：**
- 创建：`src/amane/crawlers/subtitle/subtitlecat.py`
- 测试：`tests/crawlers/subtitle/test_subtitlecat.py`

- [ ] **步骤 1：编写失败的测试**

夹具：`SEARCH_HTML` 含 `/subs/f1/SSIS-123.html`（标题 `SSIS-123.zh-cn(by transub)`）与 `/subs/f2/SSIS-328-123.html`；`ITEM_HTML` 含 `/subs/f1/SSIS-123-orig.srt` 与 `/subs/f1/SSIS-123-zh-cn.srt`、`/subs/f1/SSIS-123-ja.srt`；`FakeWeb.download_bounded` 按 URL 返回 fixture 字节（含 GB18030 编码的原轴样本）。

断言：

```python
async def test_search_exact_number_and_orig_language():
    # search("SSIS-123") 只取 /subs/f1/SSIS-123.html; 328-123 被过滤
    # orig 内容为日文 → language JA, origin NATIVE_FOREIGN, raw_language "orig"
    # 默认 allow_machine_translated=False → 不返回 zh-cn/ja 的 MACHINE 候选
async def test_search_machine_candidates_only_when_allowed():
    # allow_machine_translated=True → 出现 origin MACHINE、language ZH_CN / JA 的候选, ref={folder,name,lang}
@pytest.mark.parametrize(("body", "expected"), [
    ("こんにちは", SubtitleLanguage.JA), ("中文字幕", SubtitleLanguage.ZH), ("Hello", SubtitleLanguage.EN),
    ("안녕하세요", SubtitleLanguage.OTHER), ("Кириллица", SubtitleLanguage.OTHER),
])
async def test_orig_language_heuristic(body, expected): ...  # 前 2000 字采样; OTHER 不作为原生中文
async def test_download_builds_url_from_ref_and_decodes(): ...  # URL 用 quote; ref 非法(.. / 绝对 URL)抛 SubtitleSourceError
async def test_request_error_propagates_and_all_calls_enter_limiter():
    # _fetch_bytes/下载遇 RequestError 不吞; 替换 _limiter 计数: search/item/orig fetch/download 每次都进入; request 收到 max_attempts==1
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/crawlers/subtitle/test_subtitlecat.py -q`
预期：FAIL（模块不存在）。

- [ ] **步骤 3：实现**

`class SubtitleCatSource(SubtitleSource)`，`BASE_URL = "https://www.subtitlecat.com"`：
- `search(number)`：`await self._get_text(f"{BASE}/index.php?search={quote(number)}")`；解析锚点 `/subs/<folder>/<file>.html`，`number_matches(anchor_text, number)` 精确过滤；对匹配条目用 `_get_text` GET `/subs/{folder}/{file}.html`；解析 `/subs/<folder>/<name>-orig.srt` 与 `/subs/<folder>/<name>-<lang>.srt` 链接（unquote 后匹配）。
  - orig：用共享 `_fetch_bytes(url)`（`self._download(url, dest, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)` 到临时目录，`RequestError` 向上抛；返回 False 视为 `SubtitleValidationError`；`validate_subtitle_bytes(is_zip=False)` 返回 text；validation 错误该候选跳过 warning 日志）；取 `text[:2000]` 按 `has_kana→JA`、`has_han→ZH`、`has_latin→EN`、否则 `OTHER`；候选 `origin = NATIVE_CHINESE if language is ZH else NATIVE_FOREIGN`、`raw_language="orig"`、`ref={"folder": folder, "name": name, "lang": "orig"}`、`title` 取条目标题。
  - machine：仅 `self.config.allow_machine_translated` 时，对每个 `<name>-<lang>.srt` 生成候选；`language=normalize_subtitle_language(lang)`、`raw_language=lang`、`origin=MACHINE`、`ref={"folder": folder, "name": name, "lang": lang}`。
- `download(candidate)`：校验 ref 三段（`^[A-Za-z0-9_.-]+$` 且非 `..`/不以 `.` 开头？folder/name 宽松排除 `/`；`lang` 为 `orig` 或 `^[a-z]{2}(-[a-z]{2})?$`），不通过抛 `SubtitleSourceError`；URL `/subs/{quote(folder)}/{quote(name)}-{lang}.srt`（`lang=="orig"` 即 `-orig.srt`）；用 `self._download(url, dest, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)` 到临时文件（`RequestError` 向上抛；False → 抛 `SubtitleValidationError`）后 `validate_subtitle_bytes(payload, is_zip=False, name=...)` 返回 `SubtitleFile`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/crawlers/subtitle/test_subtitlecat.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/subtitle/subtitlecat.py tests/crawlers/subtitle/test_subtitlecat.py
git commit -m "feat(subtitle): SubtitleCat 内置字幕源"
```

### 任务 8：LLM translate_subtitle、SubtitleFetchHandler 与 Runtime 接线

**文件：**
- 修改：`src/amane/llm/translator.py`（`LLMTranslator.translate_subtitle(text: str, target: Language) -> str | None`）
- 创建：`src/amane/handlers/subtitle_fetch.py`（`build_subtitle_sources`、`SubtitleFetchHandler`）
- 修改：`src/amane/app/runtime.py`（`AppRuntime.subtitle_source_state`、`_rebuild` reconcile/注入、`build_handlers` 参数与注册）
- 修改：`src/amane/handlers/__init__.py`（`from .subtitle_fetch import *`）
- 测试：`tests/llm/test_translator.py`、`tests/handlers/test_subtitle_fetch.py`（新建）

- [ ] **步骤 1：编写失败的测试**

`tests/llm/test_translator.py` 加：

```python
async def test_translate_subtitle_uses_fixed_prompt_and_no_cache(monkeypatch):
    # monkeypatch LLMTranslator._ask 记录 system_prompt/user_prompt 并返回 "1\n00:00:01,000 --> 00:00:02,000\n译文\n"
    # 调用 translate_subtitle(srt_text, Language.ZH_CN) → 返回原文译文; 断言 system 含「保留 SRT」且 user_prompt 为原文
    # 不读写 cache/coalescer(传 cache 实例断言未被调用); _ask 返回 None 时 translate_subtitle 返回 None
```

`tests/handlers/test_subtitle_fetch.py`：fixture `library/media/metadata`（`repo.create_library`、`repo.upsert_metadata`、`repo.create_media_file`、写真实视频与目录文件）+ `ParseRuleProvider(repo)`（或 fake provider 返回 `ParseRuleSet`）+ `FakeSubtitleSource`（带 `config`、`source_id`，`search`/`download` 返回预设或抛异常）；`monkeypatch.setattr("amane.handlers.subtitle_fetch.build_subtitle_sources", lambda web, configs: fake_sources_for(configs))`（按配置顺序返回）；handler 测试显式注入 `parse_rules=provider`、`placeholder_specs=lambda: mapping`，并有一条用默认 `parse_rules=None` 的构造用例。测试矩阵（表测试优先）：

```python
# 流程/错误:
async def test_metadata_missing(): ...  # success False, error == "元数据 99 不存在"
async def test_no_media(): ...  # success True, skipped == "no_media", files == []
async def test_no_enabled_source(): ...  # False, error == "未启用可用字幕源"
async def test_allow_download_false_not_built_or_called(): ...  # avsubtitles enabled=True allow_download=False → configured 为空, build_subtitle_sources 未收到该配置, 无请求
async def test_all_sources_cooling(): ...  # False, error == "字幕源冷却中，请稍后再试或更换/填写 Cookie"; 断言未调用 search

# 选择三档:
async def test_tier1_prefers_native_chinese_and_zh_preference(): ...
    # 源 A 只有 JA, 源 B 有 ZH_TW/ZH/ZH_CN; preference ZH_CN 选 ZH_CN; 再设 preference ZH_TW 选 ZH_TW; ZH 任何偏好下可接受
    # 结果 source/language/origin/translated/raw_language 按 §3.3 赋值表; 文件内容为对应候选文本
async def test_tier2_translate_foreign(): ...
    # translate_foreign 生效 + translator fake translate_subtitle 返回译文 → 结果 language ZH_CN, origin NATIVE_FOREIGN, translated True, raw_language "ja"; 落盘为译文, 不落原轴文件
async def test_llm_unavailable_skips_tier2(): ...  # translator None + 只 tier2 → success True, skipped "llm_unavailable"
async def test_tier3_machine_when_allowed(): ...  # origin MACHINE, translated False
async def test_candidate_failure_falls_through_and_no_intermediate_failed(): ...
    # 首候选 download 抛 SubtitleValidationError, 第二候选成功 → 文件 written, 无 failed outcome
async def test_translation_failure_falls_through(): ...  # 首候选翻译返回 None/解析失败 → 下一候选成功 → written; 全失败 → success False error "字幕下载或校验全部失败", 各文件 failed
async def test_no_candidates_at_all(): ...  # success True skipped "no_candidate"

# 缓存/生效覆盖:
async def test_payload_overrides_config(): ...  # config false、payload True → 生效; config true、payload 省略 → 生效

# 写盘/skip/覆盖:
async def test_existing_policy_skip_target_exists(): ...  # skipped(reason="existing")
async def test_shared_dir_a_has_subtitle_b_not_skipped(): ...
    # ABC-123-CD1.mp4 + ABC-123-CD1.srt, ABC-123-CD2.mp4 同元数据; A 已刷新 has_external_subtitle True; B outcome written 不被 skip
async def test_discover_subtitles_in_link_target_dir_skips(): ...  # 链接/自定义目标目录已有同视频不同名字幕 → skip
async def test_overwrite_replaces_target_atomically_and_leaves_no_tmp(): ...  # overwrite; 内容替换; 目录无 .tmp
async def test_link_mode_writes_link_dir_and_refreshes_mark(): ...
    # library link_template + video.link_path 文件存在; 显式传 safe_dirs=[links_root] 允许链接目录; 字幕落链接目录; refresh 后 media.has_external_subtitle True
async def test_stale_link_path_falls_back_to_video_dir(): ...  # link_path 指向不存在文件 → 写视频目录并刷新 True
async def test_library_missing_fails_file(): ...  # failed(reason="媒体库不存在")
async def test_global_subtitle_template(): ...  # HotSettings.naming.subtitle_template="{video_dir}/{video_name}.sub.{ext}" → 目标在视频目录 *.sub.srt
async def test_library_subtitle_template_requires_template_overrides(): ...
    # 从 template_overrides=[] 的新库开始: 设 library.subtitle_template 仍用全局; update_library(template_overrides=["subtitle_template"])（追加语义，断言最终恰为 ["subtitle_template"]）后生效
async def test_effective_naming_from_config_override(): ...  # repo.upsert_config_override(library_id, "naming", {"subtitle_template": "{video_dir}/{video_name}.ov.{ext}"}) → 目标 *.ov.srt
async def test_plugin_placeholder_reaches_subtitle_template(): ...  # placeholder_specs=lambda: {"plugin_field": PluginPlaceholder(...)}; 模板含 {plugin_field} → 目标含插件值; spy 断言 actor_genders 与 file_info 来自 repo/parse_rules
async def test_unnumbered_shared_dir_ambiguity(): ...  # 两个无番号视频 + 同目录 chs.srt → 按既有 _belongs 口径两者均命中(记录既定行为)
async def test_default_parse_rules_none_runs(): ...  # handler 不注入 parse_rules 也能解析目标
async def test_path_escape_fails_file(): ...
    # 显式设置 HotSettings.naming.subtitle_template = "../x.srt"（或库级 override + template_overrides）使有效模板生效 → 该文件 failed; 其它文件不受影响

# 冷却/重试:
async def test_quota_exception_sets_cooldown_with_quota_seconds(): ...
    # fake 抛 SubtitleQuotaExceededError → state.is_cooling(id, cookie) True, 时长用 quota_cooldown_seconds; 下一次任务不再调用该源
async def test_transport_retries_then_cooldown(monkeypatch): ...
    # monkeypatch amane.handlers.subtitle_fetch.asyncio.sleep; 假源 download 抛 RequestError 两次后成功 → sleep await 2 次 (1.0, 2.0)
    # 三次失败 → cooldown 用 cooldown_seconds
async def test_real_download_bounded_failure_retries_once_per_layer_and_cools(monkeypatch): ...
    # 真实 WebClient + _StubSession.request 抛 CurlError, fake source 的 download 调 web.download_bounded; handler 驱动
    # 断言 session.calls 总数 3（每次 download_bounded max_attempts=1，handler 再重试 2 次）+ sleep 2 次 + state.is_cooling(..., cookie) True
async def test_real_download_bounded_stream_failure_retries_and_cools(monkeypatch): ...
    # 响应头成功但 aiter_content 抛 CurlError → download_bounded 转 RequestError → handler 同样重试 2 次(总 3 次请求)并设 cooldown_seconds
async def test_validation_error_not_retried_and_no_cooldown(monkeypatch): ...  # SubtitleValidationError/False 超限 → sleep 未调用, is_cooling False
async def test_refresh_called_with_consume_path(monkeypatch): ...  # spy refresh_external_subtitle 断言 consume_path == 落盘目标

# 运行时生命期:
async def test_rebuild_reconciles_cookie_and_keeps_state(): ...
    # AppRuntime/subtitle state: 匿名冷却 → 新 hot 配 cookie 调 reconcile → is_cooling false; 同一 state 实例跨 build_handlers 复用
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/llm/test_translator.py tests/handlers/test_subtitle_fetch.py -q`
预期：FAIL（方法/模块不存在）。

- [ ] **步骤 3：实现**

- `translator.py`：模块常量：

```python
_SUBTITLE_SYSTEM_PROMPT = "你是专业字幕翻译. 将用户提供的 SRT 字幕翻译为{target_lang}. 保留 SRT 序号、时间轴与正文结构, 只输出译文本身, 不要解释或附加内容."
```
`async def translate_subtitle(self, text: str, target: Language) -> str | None`：`text.strip()` 空→None；`system = _SUBTITLE_SYSTEM_PROMPT.replace("{target_lang}", _LANG_NAME[target])`；直接 `await self._ask(system_prompt=system, user_prompt=text)`（不走 `_cache`/`_coalescer`）。

- `handlers/subtitle_fetch.py`：

```python
_TRANSPORT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0)

def build_subtitle_sources(web_client: WebClient, configs: Sequence[SubtitleSourceConfig]) -> list[SubtitleSource]:
    # 仅 enabled && allow_download 的配置按原顺序构造 AVSubtitlesSource / SubtitleCatSource

class SubtitleFetchHandler(TaskHandler[SubtitleFetchPayload, SubtitleFetchResult]):
    def __init__(self, repo: Repository, hot: HotSettings, web_client: WebClient,
                 safe_dirs: Sequence[Path] | None = (),
                 *, parse_rules: ParseRuleProvider | None = None,
                 translator: LLMTranslator | None = None,
                 subtitle_source_state: SubtitleSourceState | None = None,
                 placeholder_specs: Callable[[], Mapping[str, PluginPlaceholder]] | None = None) -> None:
        super().__init__(payload_t=SubtitleFetchPayload, result_t=SubtitleFetchResult)
        self._repo, self._hot, self._web_client = repo, hot, web_client
        self._safe_dirs = safe_dirs
        self._parse_rules = parse_rules
        self._translator = translator
        self._state = subtitle_source_state if subtitle_source_state is not None else SubtitleSourceState()
        self._placeholder_specs = placeholder_specs
    def _placeholders(self) -> Mapping[str, PluginPlaceholder]:
        return self._placeholder_specs() if self._placeholder_specs is not None else {}
    async def _retry[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        attempts = len(_TRANSPORT_RETRY_DELAYS) + 1
        for index in range(attempts):
            try:
                return await operation()
            except RequestError:
                if index == attempts - 1:
                    raise
                await asyncio.sleep(_TRANSPORT_RETRY_DELAYS[index])
        raise AssertionError("unreachable")
```
`_retry` 只捕获 `RequestError`；`SubtitleQuotaExceededError`/`SubtitleValidationError`/`SubtitleSourceError`/其它异常立即穿透。调用方在 `_retry` 最终抛出 `RequestError` 时调用 `self._state.cooldown(id, c.cooldown_seconds, cookie=c.cookie)` 并记 warning；测试 monkeypatch `amane.handlers.subtitle_fetch.asyncio.sleep`。

处理流程逐条照 §5：

1. `metadata = await repo.get_metadata(payload.metadata_id)`；None → `TaskResult(success=False, error=f"元数据 {payload.metadata_id} 不存在")`。
2. `media_files = await repo.get_media_by_metadata_id(payload.metadata_id)`；空 → `TaskResult(success=True, result=SubtitleFetchResult(metadata_id=..., skipped="no_media"))`。
3. 生效 `existing_policy` / `translate_foreign`（payload None 继承 `self._hot.subtitle`）；`configured = [c for c in self._hot.subtitle.sources if c.enabled and c.allow_download]`；空 → False `"未启用可用字幕源"`；`sources = build_subtitle_sources(self._web_client, configured)`；再过滤 `not self._state.is_cooling(source.config.id, cookie=source.config.cookie)`；空 → False `"字幕源冷却中，请稍后再试或更换/填写 Cookie"`。
4. 逐 media 解析 library（None → failed("媒体库不存在")）；`rules = await self._parse_rules.for_library(media.library_id) if self._parse_rules is not None else None`；`file_info = parse_file_info(media.path, has_external_subtitle=media.has_external_subtitle, rules=rules)`；`actor_genders = {a.name: a.gender for a in await self._repo.get_actors_by_names(metadata.actors)}`；`naming = await ConfigResolver(self._hot, self._repo).resolve(NamingConfig, scope=library, library=library)`；`target = resolve_subtitle_path(library, metadata, Path(f"{Path(media.path).stem}.srt"), video_dir=Path(media.path).parent, link_dir=..., link_name=..., video_name=Path(media.path).stem, video_dest=Path(media.path), source_path=Path(media.path), file_info=file_info, safe_dirs=self._safe_dirs, actor_genders=actor_genders, naming=naming, placeholders=self._placeholders(), category_mapping=naming.category_mapping, category_rules=naming.category_rules)`；`link_dir/link_name` 仅当 `media.link_path` 非空且 `Path(link_path).exists()`；`resolve_subtitle_path` 抛 `ValueError` → 该文件 failed。`existing_policy == "skip"` 时：`target.exists()` 或 `await discover_subtitles(Path(media.path), library.subtitle_extensions, file_info)` 非空，或目标目录 ≠ 视频目录且 `await discover_subtitles(target, library.subtitle_extensions, file_info)` 非空 → skipped("existing")。全部 skipped → success True + files。
5. 有写入文件时收集候选：逐可用源 `await self._retry(lambda: source.search(metadata.number))`；`SubtitleQuotaExceededError` → `self._state.cooldown(id, c.quota_cooldown_seconds, cookie=c.cookie)`, warning, 跳过该源剩余候选；`RequestError` 重试用尽 → `self._state.cooldown(id, c.cooldown_seconds, cookie=c.cookie)`, warning；其它异常 warning。`_retry` 捕获 `RequestError`（源的所有 HTML GET 与 `download_bounded` 都以 `max_attempts=1` 发一次，重试预算只在 handler），按 `_TRANSPORT_RETRY_DELAYS` `await asyncio.sleep(delay)` 重试 2 次，最后一次仍失败则抛出并由调用方 `self._state.cooldown(id, c.cooldown_seconds, cookie=c.cookie)`；流读取阶段中断已由 `download_bounded` 归一为 `RequestError` 进入同一重试/冷却路径。`SubtitleValidationError`/`SubtitleSourceError`（超限、HTML、非 SRT、ref 非法）不重试、不设冷却，只记 warning 并继续下一候选。
   分档尝试（§5.1）：档1 `NATIVE_CHINESE` 且语言 ∈ {ZH,ZH_CN,ZH_TW}，排序键 `(chinese_language_rank(language, preference), source_index, score is None, -(score or 0.0), original_index)`；档2 仅 `translate_foreign` 生效且候选语言 ∈ {JA,EN}，排序 `(0 if JA else 1, source_index, score is None, -(score or 0.0), original_index)`；`translator is None` 跳过档2并记 warning；档3 `MACHINE` 按 `(source_index, original_index)`。逐候选 `download`（同样 `_retry`）→ `validate`（源内完成）→（档2）翻译 → 第一个成功的候选落盘；候选失败 warning 继续；`SubtitleQuotaExceededError` 设冷却并跳过该源剩余候选；`RequestError` 用尽设 `cooldown_seconds`。轮完无成功时按 §7：全部失败 → `TaskResult(success=False, error="字幕下载或校验全部失败", result=SubtitleFetchResult(..., files=[每文件 failed(reason=...)])`；无候选或仅 LLM 不可用 → success True + `skipped="no_candidate"` / `skipped="llm_unavailable"`（仅当档2候选存在、translate_foreign 生效、translator None 且档3无候选时用 llm_unavailable）。
   翻译：`parse_srt(text)` → `chunk_srt(cues)`（默认 200 cue/200,000 字符）→ 每块 `render_srt` 交 `translator.translate_subtitle(chunk_text, language_preference)` → None/异常/解析失败 → 该候选翻译失败；`apply_translated_chunk` → 合并 cues → `validate_srt_text(render_srt(...))`。
   落盘：每个需写文件用同目录 `tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")` 写 UTF-8 文本后 `os.replace(tmp, target)`；异常清理 tmp 并该文件 `failed(reason=...)`，不影响其它文件。写入成功 outcome `SubtitleFileOutcome(media_file_id=media.id, status="written", path=str(target))`。
6. 每个 written 文件调用 `await refresh_external_subtitle(self._repo, media, library, consume_path=target)`；异常记 warning 不改 outcome。结果 `SubtitleFetchResult` 填 `metadata_id`、命中 `source_id`、`language`（档1 候选语言；档2 目标 `language_preference`；档3 候选语言）、`origin`、`translated`（仅档2 True）、`raw_language`、`files`、`skipped`；按表 above 设置 success/error（至少一个 written 或 skipped 成功 → success True；无 written 且有 failed → False）。

- `app/runtime.py`：`AppRuntime` 加字段 `subtitle_source_state: SubtitleSourceState = field(default_factory=SubtitleSourceState)`；`_rebuild()` 开头（用新 `hot`）`self.subtitle_source_state.reconcile({s.id: s.cookie for s in hot.subtitle.sources})`；`build_handlers(...)` 增 keyword-only `subtitle_source_state: SubtitleSourceState | None = None`（None → `SubtitleSourceState()`），注册 `TaskType.SUBTITLE_FETCH: SubtitleFetchHandler(repo, hot, web_client, safe_dirs, parse_rules=parse_rules, translator=translator, subtitle_source_state=subtitle_source_state, placeholder_specs=placeholder_specs)`；`_rebuild` 调用 `build_handlers(... subtitle_source_state=self.subtitle_source_state)`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/llm/test_translator.py tests/handlers/test_subtitle_fetch.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/llm/translator.py src/amane/handlers/subtitle_fetch.py src/amane/app/runtime.py src/amane/handlers/__init__.py tests/llm/test_translator.py tests/handlers/test_subtitle_fetch.py
git commit -m "feat(subtitle): SubtitleFetchHandler、字幕翻译与运行时冷却状态"
```

### 任务 9：专用 API 端点、任务标题与 OpenAPI 生成

**文件：**
- 修改：`src/amane/api/models/metadata.py`（`SubtitleFetchRequest`、`MetadataBatchSubtitleRequest`、`MetadataBatchSubtitleResponse`）
- 修改：`src/amane/api/models/__init__.py`（导出）
- 修改：`src/amane/api/routes/metadata.py`（`POST /metadata/{metadata_id}/subtitle`、`POST /metadata/batch/subtitle`）
- 修改：`src/amane/api/routes/tasks.py`（`_task_titles` 对 `SUBTITLE_FETCH` 取元数据番号）
- 生成：`just generate`（更新 `web/src/client/`）
- 测试：`tests/api/test_metadata.py`、`tests/api/test_metadata_batch.py`、`tests/api/test_tasks.py`、`tests/api/test_config_routes.py`

- [ ] **步骤 1：编写失败的测试**

`tests/api/test_metadata.py` 新增：

```python
async def test_subtitle_endpoint_submits_internal_task(client, repo):
    meta = await repo.upsert_metadata("SSIS-123", content_type=ContentType.CENSORED)
    resp = await client.post(f"metadata/{meta.id}/subtitle", json={"existing_policy": "overwrite", "translate_foreign": True})
    assert resp.status_code == 202
    body = resp.json()
    assert body["type"] == "subtitle_fetch" and body["title"] == "SSIS-123"
    # 再提交同 metadata 复用同一 queued 任务(exclusive)
    # payload 含 metadata_id 与两覆盖字段
    # 不存在 id → 404 "影片不存在"
```

`tests/api/test_metadata_batch.py` 新增：`POST metadata/batch/subtitle` body `{"ids": [id, id, 9999], "translate_foreign": True}` → `submitted == 1`, `skipped == 1`, `missing == 1`, `task_ids` 长度 1；空 ids / >1000 → 422。`tests/api/test_tasks.py` 加 `_task_titles`：创建 `SUBTITLE_FETCH` 任务后在任务列表/详情返回 title=元数据番号；`POST /tasks` 提交 `subtitle_fetch` 仍 422（任务 4 已写）。`tests/api/test_config_routes.py` 加集成：

```python
async def test_save_cookie_clears_quota_cooldown(client, app):
    state = app.state.runtime.subtitle_source_state
    state.cooldown("avsubtitles", 3600, cookie=None)
    assert state.is_cooling("avsubtitles", cookie=None)
    src = {... "id": "avsubtitles", "kind": "avsubtitles", "name": "AVSubtitles", "enabled": True, "allow_download": True,
            "cookie": "PHPSESSID=x", ...}
    assert (await client.patch("config", json={"subtitle": {"sources": [src]}})).status_code == 200
    assert state.is_cooling("avsubtitles", cookie="PHPSESSID=x") is False
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/api/test_metadata.py tests/api/test_metadata_batch.py tests/api/test_tasks.py tests/api/test_config_routes.py -q`
预期：FAIL（端点不存在）。

- [ ] **步骤 3：实现**

- 模型：`SubtitleFetchRequest(existing_policy: Literal["skip","overwrite"] | None = None, translate_foreign: bool | None = None)`；`MetadataBatchSubtitleRequest(ids: list[int] = Field(min_length=1, max_length=1000), existing_policy..., translate_foreign...)`；`MetadataBatchSubtitleResponse(submitted:int, missing:int, skipped:int, task_ids:list[int])`。
- `routes/metadata.py`：
  - `@router.post("/batch/subtitle", status_code=202)`，函数名固定 `async def batch_subtitle_metadata(...)`（放 `/batch/scrape` 附近、动态 `/{metadata_id}` 之前；生成 client 名 `batchSubtitleMetadataMutation`）：`ids = unique_ids(req.ids)`；`metadata_by_id = {m.id: m for m in await repo.get_metadata_by_ids(ids) if m.id is not None}`；构建 `SubtitleFetchPayload(metadata_id=id, existing_policy=req.existing_policy, translate_foreign=req.translate_foreign)`；`repo.create_tasks(TaskType.SUBTITLE_FETCH, payloads)`；返回计数（同 `batch_scrape_metadata` 口径，`skipped = len(req.ids) - len(ids)`）。
  - `@router.post("/{metadata_id}/subtitle", status_code=202)`，函数名固定 `async def subtitle_metadata(...)`（生成 client 名 `subtitleMetadataMutation`）：`metadata = await repo.get_metadata(metadata_id)`；None → `HTTPException(404, detail="影片不存在")`；`task = await repo.create_task(TaskType.SUBTITLE_FETCH, SubtitleFetchPayload(...))`；返回 `to_resp(TaskResponse, task).model_copy(update={"title": metadata.number})`。
- `routes/tasks.py::_task_titles`：收集 `SUBTITLE_FETCH` 任务的 `metadata_id`（int）批量 `await repo.get_metadata_by_ids(sorted(ids))` 建 `{id: number}`；分支设 title。
- `just generate` 重生成 OpenAPI + TS client（确认生成物包含 `subtitle_fetch` TaskType、`SubtitleFetchResult`、两新端点）。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/api/test_metadata.py tests/api/test_metadata_batch.py tests/api/test_tasks.py tests/api/test_config_routes.py -q`
预期：PASS。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/api/models/metadata.py src/amane/api/models/__init__.py src/amane/api/routes/metadata.py src/amane/api/routes/tasks.py web/src/client tests/api/test_metadata.py tests/api/test_metadata_batch.py tests/api/test_tasks.py tests/api/test_config_routes.py
git commit -m "feat(api): 补字幕单条/批量端点与任务标题"
```

### 任务 10：前端入口、任务展示与 i18n

**文件：**
- 修改：`web/src/lib/exhaustive-maps.ts`（`TASK_TYPES` 加 `"subtitle_fetch"`）
- 修改：`web/src/lib/task/display.ts`（`TASK_ICONS` 加 `subtitle_fetch: IconFileText` 并 import）
- 修改：`web/src/components/task/task-result-panel.tsx`（`case "subtitle_fetch"` 分支）
- 修改：`web/src/routes/meta.$metadataId.tsx`（详情页「补字幕」按钮；`@tabler/icons-react` import 加 `IconFileText`）
- 修改：`web/src/components/media/meta-table.tsx`（批量「补字幕」按钮；import 列表加 `IconFileText`）
- 修改：`web/src/i18n/locales/{zh-CN,en}/settings.json`、`tasks.json`、`metadata.json`、`common.json`
- 测试：无前端单测体系 → `pnpm check`（tsc + oxlint + oxfmt + i18n:ci）

- [ ] **步骤 1：先写失效检查**

在 `meta-table.tsx` / `meta.$metadataId.tsx` 先把生成的 `subtitleMetadataMutation` / `batchSubtitleMetadataMutation` 与 `actions.subtitle` 引用写上（尚未加 i18n key/分支），运行 `cd web && pnpm check`，预期 FAIL（i18n 缺键 / 类型穷尽缺 `subtitle_fetch`）。

- [ ] **步骤 2：实现**

- 任务穷举与图标：`TASK_TYPES` 加 `"subtitle_fetch"`；`TASK_ICONS` 加 `subtitle_fetch`。
- 结果面板：`resultBranch` 加 `case "subtitle_fetch"`，展示 `source` / `language` / `origin` / `translated` 徽章（i18n key `result.subtitle.source`, `language`, `originNativeChinese`, `originNativeForeign`, `originMachine`, `translated`），按 files 状态计数/列表展示 `media_file_id`、`status`、`reason`、`path`，有 `skipped` 时展示对应文案；新增样式尽量复用既有 Badge/Stack。
- 设置页：schema 驱动自动出现 `subtitle` 分区；在 `settings.json` 两语言补：`tabs.subtitle`、`fields.subtitle.translate_foreign_subtitles`、`language_preference`（enum options `zh_cn`/`zh_tw`）、`existing_policy`（options `skip`/`overwrite`）、`sources`（label/description + `$` 内所有字段 label/description；`kind` options `avsubtitles`/`subtitlecat`；`allow_download.description` 写 AVSubtitles robots 警示：「勾选允许请求该源下载端点；AVSubtitles 的 robots.txt 禁止其下载与翻译端点（/download_page.php、/download_sub.php）；勾选并启用即表示你已知悉并自行承担该限制」；`cookie.description` 说明保存后不回显、清除用空值）。
- 详情页：`useMutation({...subtitleMetadataMutation(), onSuccess: toast(t("common:toast.subtitleStarted")), onError: extractErrorMessage(...)})`，在操作按钮区加 `Button`（`leftSection={<IconFileText size={14}/>}`，label `t("actions.subtitle")`），`mutate({path: {metadata_id}, body: {}})`（按生成 client 签名实际为准）。
- 媒体表：`useMutation({...batchSubtitleMetadataMutation()})`；SelectionBar 内加 `Button`（`disabled={selected.size === 0}`）调用 `{body: {ids: selectedIds}}`，成功 toast `common:toast.batchSubtitleStarted`（带 count `submitted`）并 `clear()` + invalidate。
- i18n：zh-CN + en 对称补 `metadata.json` `actions.subtitle`/`actions.batchSubtitle`；`common.json` `toast.subtitleStarted`/`toast.batchSubtitleStarted`；`tasks.json` `filters.subtitle_fetch`、`result.subtitle.*`（含 skip reasons `no_media`/`no_candidate`/`llm_unavailable` 与文件 status）；`settings.json` 上述字段。运行 `cd web && pnpm fix` 后再 `pnpm check`。

- [ ] **步骤 3：运行检查验证通过**

运行：`cd web && pnpm check`
预期：PASS（零输出错误；i18n:ci 无缺失/多余键）。

- [ ] **步骤 4：Commit**

```bash
git add web/src/lib/exhaustive-maps.ts web/src/lib/task/display.ts web/src/components/task/task-result-panel.tsx web/src/routes/meta.\$metadataId.tsx web/src/components/media/meta-table.tsx web/src/i18n/locales
git commit -m "feat(web): 补字幕入口、subtitle_fetch 任务展示与 i18n"
```

### 任务 11：开发文档与决策记录

**文件：**
- 修改：`docs/dev/crawlers.md`（字幕源能力、两内置源、校验、番号过滤、robots/`allow_download`、`WebClient.download_bounded`）
- 修改：`docs/dev/config.md`（`subtitle` 节、cookie 响应掩码与记录脱敏、冷却指纹）
- 修改：`docs/dev/api.md`（两新端点与内部任务约束）
- 修改：`docs/dev/task-system.md`（`SUBTITLE_FETCH` 内部任务、注册、结果联合、`_EXCLUSIVE_FIELDS`）
- 修改：`docs/dev/llm.md`（`translate_subtitle` 固定提示词、不进缓存/合并器、分块与失败语义）
- 修改：`docs/dev/observability.md`（subtitle cookie 脱敏/导出）
- 修改：`docs/dev/decisions.md`（把「字幕刮削：优先级低，近期不实现（#73）」改为已纳入；新增「AVSubtitles robots 下载端点限制 → 保留但显式确认」决策）
- 修改：用户文档字幕说明（`docs/user/` 相关页或 `scraping.md`，按现有目录结构）
- 测试：无代码测试；逐文档按 `docs/dev/` 精简规则（只写边界/契约/取舍，不抄源码/字段）

- [ ] **步骤 1：更新文档并自检**

按 AGENTS 内容归属与「先精简再加」逐文档改；每篇只留跨模块契约/边界；`decisions.md` 两条记录；用户文档写清如何填 Cookie、AVSubtitles robots 提示与显式确认语义、AI 翻译与两入口。

- [ ] **步骤 2：验证全套**

运行：`just check`（或按既有约定 `just fix` → `just check`；基线 8 个既有顺序污染失败先以 stash 基线确认为准）。
预期：本次新增改动无回归；若 `just check` 因既有基线失败，记录与基线一致。

- [ ] **步骤 3：Commit**

```bash
git add docs/dev docs/user
git commit -m "docs(subtitle): 字幕中心开发文档与决策记录"
```

---

## 自检记录（编写计划时执行）

- **规格覆盖**：§3.1/§3.2 任务 1/2；§3.3/§3.4 任务 2/4；§4/§4.1/§4.2/§4.3 任务 2/3/6/7；§4.4 任务 2/8/9；§5/§5.1/§5.2/§5.3/§5.4 任务 5/8；§6 任务 8/9/10；§7 任务 8；§8 任务 1–10 各表测试；§9 任务 11；§10（无 schema 迁移，任务 9 `just generate`）。
- **类型一致性**：`SubtitleLanguage` / `SubtitleOrigin`（任务 2）→ 任务 4 结果模型 → 任务 6/7 候选 → 任务 8 结果赋值；`SubtitleSourceState`（任务 2）→ 任务 8/9；`SubtitleSourceConfig`（任务 1）→ 任务 6/7 构造；`download_bounded` / `has_subtitle_in_dir` / `refresh_external_subtitle(consume_path)`（任务 5）→ 任务 6/7/8。
- **审查重点**：5 条各自在任务 1/6+7/2+8+9/5+8/3+5+6+8 有对应断言测试；无未覆盖项。
- **review-R0004 P3**：`has_latin` 区间已在任务 3 排除 `×`/`÷` 并测；失败文案保持设计原文「字幕下载或校验全部失败」。
- **计划 R2 修复**：`download_bounded` 流读取 `CurlError`/`TimeoutError`/`RequestError` 归一为 `RequestError` 并清理 dest；`_download_bounded` 的 `max_attempts` 参数化（仅 `download_bounded` 传 1，legacy `download` 不变）；测试改用记录型失败会话并补流中断用例；handler `_retry` 给出泛型签名/实现；`validate_srt_text` 公开签名；`template_overrides` 测试从空状态开始。
- **计划 R1 修复**：任务 2 增加统一 `_get_text`/`_download` 包装（限速 + `max_attempts=1`）；任务 5 `download_bounded` 传播 `RequestError` 并清理 dest；任务 6/7 所有出站经包装；任务 8 `parse_rules` 可空回退、`actor_genders`/`_placeholders` 有明确来源、测试显式注入 provider，补路径/模板/无番号/robots/限速/真实 `download_bounded` 失败用例；任务 9 固定路由函数名；任务 4 补 retry 克隆测试。
