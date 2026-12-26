# Poji Core 渐进式迁移路线图

> 前提：架构审计（`main` @ `8e75f75`），本分支 `audit/poji-core` 仅新增审计文档、基线测试与只读脚本；**不直接改 main、不改 UI、不改数据格式、不引入新框架**。
> 配套：[审计报告](ARCHITECTURE_AUDIT.md) · [现状清单](INVENTORY.md) · [Poji Core](POJI_CORE.md) · [兼容性与验收](COMPATIBILITY_ACCEPTANCE.md) · [测试基线](TEST_BASELINE.md)。

## 1. 策略

- **Strangler Fig（绞杀榕）**：旧 `app.py` 保持入口与导出；新 `poji.core` 逐块接管；每阶段完成后旧路径变薄壳，而不是重写。
- **行为优先**：Phase 1–3 以“搬移 + 适配 + 等价测试”为主，不改变请求/响应/数据/提示词顺序；安全与缺陷修复集中在 Phase 4/7 的独立 PR，便于评审与回滚。
- **小 PR、可回滚**：每阶段拆 2–5 个 PR；单 PR 尽量 < 600–800 行移动代码（纯搬移可放宽）；每次合并都可单独 revert；不要求一次性切换。
- **门禁**：`python scripts/verify_baseline.py` + 新增阶段测试 + CI；每阶段更新基线（测试数/清单/文档）。
- **数据不迁移**：全过程保持 `data/` 文件与 JSON 字段不变；需要新字段时只做“缺省补全/读取兼容”，写入保留旧字段与未知字段；任何破坏性变更另立 ADR 且需明确用户确认。
- **安全先于插件**：Phase 4 的 P0/P1 安全项是 Phase 5（外部插件/前端插件）的前置门禁；内部内置插件重构可在 Phase 5 先行。

## 2. 阶段总览

| 阶段 | 目标 | 主要产物 | 风险 | 预计工作量* |
|---|---|---|---|---|
| Phase 0 | 审计与基线 | 本目录 6 份文档、15 项契约测试、`scripts/verify_baseline.py` | 低（仅文档/测试） | 已完成（本分支） |
| Phase 1 | Core 骨架 + 叶子工具提取 + P0 凭据泄漏修复 | `poji/core/{config,storage(基础),security(redactor),errors}`；`app.py` facade；脱敏全链路 | 中（import/循环） | 1–2 周 |
| Phase 2 | 仓储/领域边界 + 并发安全 | characters/settings/sessions/stories/catalog repositories；写锁/串行/版本；API 契约测试 | 中（写语义/兼容） | 2 周 |
| Phase 3 | 提示词/动作/工具注册表 + 编排拆解 | `PromptPipeline`、`ActionRegistry`、`ToolRegistry`、`ChatOrchestrator`；5 入口统一 | 高（行为易漂移） | 2–3 周 |
| Phase 4 | HTTP/安全硬化（P0/P1） | Router/中间件、Host/Origin/CSRF、OutboundPolicy、iframe sandbox、滤镜/角色包信任、媒体生命周期 | 高（行为/UI 边界） | 2–3 周 |
| Phase 5 | 插件宿主 + 内置插件适配 | Manifest/Context/Loader；characters/memory/director/advanced/local_tools/media/location/MIDI/TV/radio/SSH 等内置插件；`app.py` 变组合根/facade | 高（装配/生命周期） | 3–4 周 |
| Phase 6 | 前端内聚（不改 UI） | `static/js/core/*`、widget registry、请求/保存队列、媒体 session、滤镜引擎边界 | 中高（隐式 ABI） | 2–3 周 |
| Phase 7 | 清理/弃用/发布 | `app.py` <300 行入口、旧 facade 降级、文档/发布一致、最终审计 | 中 | 1–2 周 |

\* 单人参考估算，不含产品/UI 设计与外部依赖等待；可与并行工作流重叠。总周期建议 10–14 周，按两个发布周期拆分（v0.2 Core 提取 + 安全；v0.3 插件宿主 + 前端内聚）。

## 3. 各阶段执行方案

### Phase 0 · 审计与基线（本分支 / PR）

**目标**：冻结行为，建立可重复验证基线，明确目标架构与迁移顺序。

- 产物：`docs/audit/{README,ARCHITECTURE_AUDIT,INVENTORY,POJI_CORE,MIGRATION_ROADMAP,COMPATIBILITY_ACCEPTANCE,TEST_BASELINE}.md`；`tests/test_architecture_baseline.py`；`scripts/verify_baseline.py`。
- 不改 `app.py`、前端、数据、UI；不改 main（本分支 PR）。
- 门禁：`scripts/verify_baseline.py` 12/12（87 tests）；本地验证通过（未推送，远端 CI 待推送/提 PR 后补跑）；人工复核审计发现。
- 回滚：关闭 PR 即可；对 main 零影响。
- 遗留（不在本 PR 修，登记到 Phase 4）：S-01…S-05、A-05/A-07/A-08 等；`settings.example.json` 个人路径；文档漂移。

**退出标准**：负责人确认审计结论、目标架构与阶段顺序；基线在干净环境可复现；PR 合并后 main 仍只多出 `docs/audit`、`tests/test_architecture_baseline.py`、`scripts/verify_baseline.py`。

### Phase 1 · Core 骨架 + 叶子提取 + P0 凭据泄漏修复

**目标**：建立 `poji/core` 最小骨架；把无领域依赖的叶子函数与常量搬出，`app.py` 保留同名 facade；先关闭最明确的凭据落盘漏洞（不改 API/UI/数据格式）。

- 搬移：`now_iso`、`deep_merge`、`read_json`、`write_json`（升级为原子写/锁的最小版）、`slugify`、`get_path`/`set_path`、`safe_static_path`、`valid_*`、基础时间/解析/错误类型；`DEFAULT_SETTINGS`、`SECRET_PATHS`、`version` 常量归 `core/config`。
- `app.py`：`from poji.core... import *` 或显式别名；保留 `DEFAULT_SETTINGS`、`SECRET_PATHS`、`Handler` 等旧符号；`python app.py` 行为不变。
- **P0 安全小修**：`SecretRedactor` 应用于 session `title`、`advanced.state`（含 `{{message}}` 场景）、角色导出/导入、日志/错误；保持现有会话/角色字段；补充测试。`settings.example.json` 去除个人绝对路径；`.gitignore` 补 `.tmp` / `static/assets/assist/`；同步 `data/README`/`NOTICE` 的 known hosts 字段说明。**这些是数据/安全修复，不改文件格式/UI；如维护者希望严格零行为变化，可拆成独立 PR Phase 1B。**
- 门禁：`verify_baseline.py` + 新脱敏/导入导出/旧数据读取测试；89–95 tests；CI；无 API 变化。
- 回滚：每 PR 独立；`app.py` facade 可切回旧实现（先保留双路径到 Phase 2）。
- 风险：import 时副作用/循环；`app.py` facade 符号遗漏 → 用测试覆盖常用 `app.*` 符号（原 72 项 + 新契约）。

**退出标准**：`poji/core` 无 feature 依赖；`app.py` 旧导入全部可用；全量测试通过；标题/积木状态/导出包无明文 SSH 凭据；无 UI/API/数据格式变化。

### Phase 2 · 仓储与领域边界 + 并发安全

**目标**：将角色/设置/会话/故事/目录/known hosts 的读写收口到 repository；建立写锁/串行/备份；不改 JSON。

- `poji/core/storage.py`：`JsonRepository`、`CharacterRepository`、`SettingsService`、`SessionRepository`、`StoryRepository`、`CatalogRepository`、`KnownHostsRepository`；保留原路径；原子写 + 每仓库 `RLock` + 可选备份/版本号（文件内 `_rev` 需评估；先不写额外字段则用进程内版本/mtime 检测）。
- `app.py`：`load_settings`/`save_settings`/`load_character`/`save_character`/`load_session`/`save_session`/`append_story`/`tv_catalog`/`radio_catalog` 等变薄壳转发；语义/返回保持一致。
- **API 契约测试**：用现有假模型/本地假服务覆盖 `/api/state`、`/api/settings`（密钥保留/掩码）、角色 CRUD/导入导出、session/story 往返、`/api/chat` 字段全集；不读真实用户数据。
- 前端暂不改（Phase 6 处理整包保存竞态）；后端先加写锁，避免并发覆盖。
- 门禁：原 72 + 新增契约测试；`.tmp`/备份测试；并发写测试（两线程保存同一角色/session 不产生损坏）；CI。
- 回滚：facade 双路径直到测试通过；若锁引入死锁，回退到无锁旧版并保留测试。
- 风险：`save_session`/`save_character` 调用点极多（chat/proactive/active outfit/advanced）；先全量搜索调用点并保留 `save_character` 行为（`id` slug、`updated_at`）；勿改变返回值。

**退出标准**：领域存储调用集中在 repository（`app.py` 不再直接拼路径写文件，除迁移期兼容）；并发/旧数据测试通过；数据格式零变化。

### Phase 3 · 提示词/动作/工具注册表 + 编排拆解

**目标**：消灭“多入口复制 + 硬编码动作 + 长函数”；先建注册表并保持 `handle_chat` 顺序，再把编排拆为阶段。

- **3A PromptPipeline**：搬移 `build_system_prompt` + `widget_prompt_block`/`local_prompt_block`/`assist_prompt_block`/`local_history_block` 为 contributors；5 个入口统一调用；armor 由 Core 最后追加；顺序/文本/长度/标签逐字回归（golden prompt 快照）。
- **3B ActionRegistry**：`WIDGET_ACTIONS`、`infer_widget_actions`、`normalize_widget_actions`、`merge_widget_actions`、凭据过滤；每个 widget 的 spec 搬到 `poji/plugins/*` 或 `poji/core` 内置注册表；保留 49 路由/动作语义与自然语言短语测试。
- **3C ToolRegistry**：`LOCAL_FILE_ACTIONS`/`LOCAL_DESKTOP_ACTIONS`、`normalize_local_actions`、`execute_local_actions`；工具 spec 带 risk/permissions；PermissionPolicy 包装；保留 file/desktop/map/assist 行为与 fallback。
- **3D ChatOrchestrator**：把 `handle_chat` 拆为 `Intent → Search/Env → Advanced → Prompt → Model → Parse → LocalToolLoop → Director → Actions → Scene → Persist → Respond`；`handle_proactive`/`handle_tictactoe` 改为复用阶段（不复制）；`direct_character_emotion` 作为 director 服务。
- 门禁：提示词 golden（各入口、armor 开/关/自定义、30000 上限）；动作/工具全量契约 + 短语回归；5 入口 HTTP 假模型集成；`verify_baseline`；阶段测试 100+。
- 回滚：每子步双跑（旧函数 vs 新服务）对比；可单独 revert 3A/3B/3C/3D。
- 风险：顺序/时机（例如换装先保存、场景生图、动作在 director 后）极易漂移；必须逐行对照 + golden；`handle_chat` 中 try/except 静默行为保持。

**退出标准**：`handle_chat` 主体 < 150 行，阶段服务可独立测试；5 入口统一提示词/动作；所有现有行为测试通过；`app.py` 旧函数名保留。

### Phase 4 · HTTP/安全硬化（P0/P1 前置门禁）

> 此阶段有**行为/安全变化**，需单独 PR、明确变更说明与人工回归；目标是关闭公开插件化的阻断项，不改变 UI 与数据格式。

**4A · HTTP 边界与出站策略**
- `Router`/中间件：HostGuard（默认 loopback）、Origin/CSRF（变更类；保留本地 curl/脚本可行方式，如自定义头/本机 token）；`POJI_HOST` 非 loopback 必须显式 token/警告并文档化；流式/代理保留原协议。
- `OutboundPolicy`：DNS 解析后私网/回环/保留段检查、重定向逐跳、端口/域名/大小/超时；TV/radio/image proxy 全部走策略；移除代理 `ACAO:*` 或改显式源白名单；补充 DNS rebinding/重定向测试。
- 现有 `/api/*` 路径/响应不变；仅安全头/拦截行为变化。

**4B · 内容信任（iframe/滤镜/角色包/素材）**
- 仿浏览器 iframe：`sandbox`（不含 `allow-same-origin`）或独立 origin；`browser-fetch` 不再执行远程脚本于应用同源；`postMessage` 来源校验；audio/video iframe sandbox；远端 URL scheme 校验。
- 自定义滤镜：将 JS/HTML/CSS 放入受控 sandbox/独立 origin；保留“受信模式”兼容旧滤镜（显式选择 + 文档）；先补 `.fx-vignette` DOM（A-08）并加 overlay 契约测试。
- 角色包/素材：schema/版本/数量/大小/路径穿越校验；`backgrounds[].image` CSS/URL 白名单；`bg.css` 限制；导出包脱敏。
- 文档：SECURITY/README/FILTERS/NOTICE 更新（iframe/滤镜/角色包信任模型、托管边界）。

**4C · 媒体/SSH 生命周期**
- `closeWidget` 统一停止 audio/video；TV 直接媒体走代理或显式提示；清理事件 handler/objectURL/AbortController；角色切换/请求 stale token；主动回复 pending 队列。
- SSH：手动失败清空密钥、自动信任默认策略评审、关闭/刷新取消排队中的 connect/run、输出摘要脱敏范围（命令/参数中的凭据模式）。
- 前端不改 UI；行为修复需回归。

**门禁**：安全测试（SSRF DNS/重定向、Origin/CSRF/Host、iframe sandbox 手工/自动、滤镜沙箱、角色包恶意用例、SSH 脱敏全链路）；原有 72+ 全通过；UI 截图/DOM 对比（除安全提示/行为修复）；人工回归清单；`verify_baseline` 更新。

**退出标准**：S-01/S-02/S-03/S-04/S-05 关闭或有明确风险接受记录；代理/API 安全测试通过；无已知明文凭据落盘路径；可作为插件化门禁。

### Phase 5 · 插件宿主 + 内置插件适配（先内置，不开放第三方）

**目标**：实现 `poji/core/plugins.py` + `PluginContext` + 最小注册表；把现有领域包装为内置插件；`app.py` 成为组合根/facade；**不加载外部插件、不做市场**。

- 实现 manifest 校验、依赖拓扑、权限校验、setup/teardown 回滚、route/action/tool/prompt/widget 注册、hook 生命周期；`PluginContext` 如 [POJI_CORE §4](POJI_CORE.md#4-最小插件接口plugin-api-v1)。
- 内置插件迁移顺序（低风险→高风险）：`clock`/`tictactoe` → `midi`/`tv`/`radio`/`ssh`（已模块化前端，后端适配）→ `assist`/`location`/`media` → `characters`/`memory` → `director`/`advanced`/`local_tools`/`discovery`。
- 先“委托旧函数”的薄插件（行为等价），再逐步内聚；`app.py` 保留所有旧符号；测试确保 import 顺序/注册冲突/关闭顺序。
- 插件契约测试：最小示例插件（临时目录/内置测试插件）验证注册/生命周期/权限拒绝/回滚；内置插件启动/关闭/健康。
- 文档：`PLUGINS.md`（v1 仅内置/受信本地插件、权限表、manifest、示例、禁止市场/下载）；`README` 链接。
- 门禁：完整测试 + 插件契约 + 启动/关闭/回滚 + 全量人工回归；`verify_baseline` 更新；`app.py` 继续可运行；不加载任何未声明外部插件。

**退出标准**：所有内置功能经插件注册表工作；`app.py` 主要是组合根与 facade（< 1,000 行，目标 Phase 7 再缩）；插件接口文档+示例+拒绝用例可用；无外部插件默认加载。

### Phase 6 · 前端内聚（不改 UI）

- `PojiCore`（api/dom/storage/store/events/format）；`widget registry` 替换 app.js 9 处硬编码；现有 `window.Poji*` 模块经适配器注册；audio/video/browser/ttt/assist 抽成内置 adapter。
- `buildChatPayload` 统一；请求 AbortController/stale token；角色保存队列/dirty tracking；`MediaSession`；过滤器引擎/overlay registry（与 4B 沙箱衔接）。
- 保留：DOM ID/结构/文案/样式、脚本顺序、window 函数、localStorage 12 键、旧数据可读；不引入 bundler。
- 测试：前端静态契约（已有）+ 新增关键行为浏览器脚本（可继续用 Puppeteer/Edge 本地；不纳入 CI 可先脚本化）；CSS/DOM 快照；人工 UI 对比截图。
- 门禁：现有 UI 视觉/交互无变化（截图/清单）；所有 FE 功能回归；旧 `Poji*` 调用兼容；控制台无新错误。

**退出标准**：widget 新增只需注册（DOM/回调约定）；请求/保存竞态修复；旧全局 shim 保留；UI 无差异。

### Phase 7 · 清理/弃用/发布

- `app.py` 缩为入口（`from poji.core.app import main`）+ 兼容导出清单（按测试/外部使用决定保留）；旧 `Poji*`/顶层函数在一个发布周期内保留 `@deprecated` 文档/warning。
- 消除重复：`FILTERS.md` 副本、文档计数、版本号、`server_version`、settings example、`.gitignore`、依赖锁定/许可证清单、发布检查脚本。
- 观察/性能：启动时间、内存、长会话、并发、代理/流式；拆出非目标优化（不引入新框架）。
- 最终审计：对照本报告验证 S/A 项关闭；输出 `docs/audit/FINAL_REVIEW.md`、更新 `ARCHITECTURE.md`/SECURITY/README；发布 v0.2/v0.3（版本策略见 ADR D9）。
- 门禁：全部测试 + 人工矩阵 + 安全清单 + 兼容性清单 + 文档一致；无 P0/P1 未关闭项；回滚预案（保留上一版 tag/分支）。

## 4. 迁移不变量与保护措施

1. **每个 PR**：`python scripts/verify_baseline.py` 必须通过；新增/修改测试随 PR；不得删除旧测试来“通过”。
2. **双跑/影子验证**：Phase 2–3 的关键函数（prompt、normalize、actions、session save）在迁移期保留旧实现，对照新实现输出（开发模式/测试 fixture）；差异先解释再切换。
3. **数据安全**：重构前用户可备份 `data/`；任何写入失败/异常不得破坏原文件（原子写 + 备份）；不自动迁移；角色/会话导入导出保持旧格式。
4. **安全变更隔离**：Phase 4/6 的安全行为变更（iframe/CSRF/代理/过滤）单独 PR + 风险说明 + 回滚开关（如配置允许旧行为一个版本，需明确默认安全）。
5. **UI 冻结**：除安全提示/缺陷修复外，不改 DOM 结构/样式/文案；使用前后截图与 ID/`data-*` 清单对比。
6. **回滚层级**：PR revert；阶段 feature flag（如 `POJI_CORE=0` 走旧路径，仅过渡期）；代码分支；发布 tag。任何回滚不得破坏数据。
7. **禁止项**：不引入新框架/构建链；不把用户会话/密钥/素材加入测试或提交；不直接推 main（全部经 PR）；不在 Phase 4 完成前开放外部插件；不做插件市场。

## 5. 风险与缓解（迁移专项）

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 隐式提示词/动作顺序漂移 | 高 | 角色行为变化 | golden prompt + 5 入口测试 + 双跑；Phase 3 先不加新功能 |
| `app.py` facade 遗漏符号导致测试/脚本断裂 | 中 | 开发/CI 失败 | 导出清单测试；原 72 项 + grep 使用点；过渡期保留旧实现 |
| 前端全局/DOM 隐式 ABI 破坏 | 中高 | UI 不可用 | 冻结 ID/函数/localStorage/脚本顺序；静态契约 + 本地浏览器回归；Phase 6 最后做 |
| 安全硬化改变本地工作流（iframe/滤镜/CSRF/SSH 自动信任） | 中 | 用户不便/回归 | 显式迁移说明/兼容模式；受信模式 opt-in；CHANGELOG/README；分 PR |
| 并发锁引入死锁/性能下降 | 低中 | 请求挂起 | 每仓库独立锁 + 超时；不跨仓库持锁；压力测试；可回退 |
| 插件权限过度承诺（误当沙箱） | 中 | 安全预期错误 | 文档/UI 明确“受信代码”；外部插件默认关闭；Phase 4 门禁；未来隔离另立项 |
| 范围膨胀（插件市场/新 UI/框架） | 中 | 延期 | 非目标清单；每阶段退出标准；需要新范围另立项目 |
| 测试环境差异（temp/paramiko/网络） | 中 | 基线误报 | 基线脚本说明；测试隔离/临时目录；假服务；CI 固定 Python/OS；本审计新增测试不依赖网络 |
| 用户数据/密钥误提交 | 低 | 严重 | `.gitignore` + 基线 hygiene 检查 + 发布前扫描；PR 审查清单 |

## 6. 首批可执行 PR 序列（建议）

1. **PR-0（本分支）**：`audit/poji-core` — 审计文档 + 15 项契约测试 + 基线脚本；不触碰 main 功能。
2. **PR-1**：`poji/core` 骨架 + 叶子工具/config + `app.py` facade；无行为变化（Phase 1A）。
3. **PR-2**：`SecretRedactor` 全链路（session title、advanced.state、导出、日志）+ `.gitignore`/example 路径/文档小修 + 测试（Phase 1B；含安全修复，单独评审）。
4. **PR-3**：存储 repository + 锁/并发 + API 契约测试（Phase 2A）。
5. **PR-4**：PromptPipeline + 5 入口统一 + golden（Phase 3A）。
6. **PR-5**：ActionRegistry/ToolRegistry（Phase 3B/3C）。
7. **PR-6**：ChatOrchestrator 拆解 + proactive/tictactoe 复用（Phase 3D）。
8. **PR-7…**：Phase 4 安全硬化（4A/4B/4C 分开）；Phase 5 插件宿主；Phase 6 前端；Phase 7 发布。

> 每个 PR 在描述中写明：对应阶段、发现编号、兼容性影响、测试证据、回滚方式；涉及安全/行为变更需单独 reviewer + 人工回归记录。
