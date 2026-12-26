# 兼容性策略与验收标准

> 适用范围：Poji Core 渐进重构（Phase 0–7）。原则：**旧数据可读、旧 API 可用、旧 UI 不变、旧角色/会话/积木/滤镜/导演/本地工具不丢、可回滚**。
> 配套：[审计报告](ARCHITECTURE_AUDIT.md) · [Poji Core](POJI_CORE.md) · [迁移路线图](MIGRATION_ROADMAP.md) · [测试基线](TEST_BASELINE.md)。

## 1. 兼容性原则

1. **先冻结，后演进**：`8e75f75` 的 API、数据、提示词、DOM/localStorage 与动作语义是基线；新增能力优先通过“新增字段/新增端点/新增插件”，不重命名、不删除、不改变已有字段语义。
2. **读取兼容、写入保守**：读取旧数据时做缺省补全/归一化；写入时保留未知字段与旧字段；不自动迁移/重写用户数据；任何迁移必须显式、可备份、可回滚。
3. **Facade 优先**：`app.py` 保留旧符号；`Poji*` 全局保留；旧路由保留；旧 localStorage 键保留；直到明确弃用周期结束。
4. **默认安全不牺牲兼容**：安全修复若改变行为（iframe、滤镜、CSRF、SSH 自动信任），提供显式迁移/受信模式并在 CHANGELOG/README 说明；不能静默破坏工作流。
5. **可回滚**：每阶段独立 PR/可 revert；数据写入保持旧格式，回退旧版本仍可读；过渡期可保留旧执行路径/开关（安全变更除外，需明确默认安全与 opt-out 期限）。
6. **不引入新框架/构建链**：Python 标准库优先；前端保持 classic script/原生 DOM；可选依赖继续可选。
7. **隐私与合规**：不提交密钥/私人会话/用户素材；发布前扫描；第三方依赖/目录许可证/数据流说明完整。

## 2. 兼容性契约矩阵

| 契约 | 当前基线 | 兼容要求 | 验证方式 | 主要风险 |
|---|---|---|---|---|
| 入口 | `python app.py`、`start.bat`/`start.sh`、`POJI_PORT`/`POJI_NO_BROWSER`；默认 `127.0.0.1:8765` | 保持；`POJI_HOST` 新增文档与安全语义（默认仍 loopback） | 启动 smoke、`/api/health` | 非 loopback 用户迁移；端口冲突 |
| HTTP API | 49 分支（GET 21/POST 27/DELETE 1）：角色、会话、设置、聊天/视觉/触摸/主动/井字棋、积木、搜索/生图/上传、位置/天气、代理、SSH | 路径/方法/主要响应字段不变；新增字段可选；错误结构尽量保持；旧 `/api/session/save|delete` 保留 | 路由快照测试（已有）；每阶段 API 契约/假模型集成 | 路由迁移遗漏、错误码/字段变化 |
| 设置 | `data/settings.json` 10 节；6 个 `SECRET_PATHS`；深合并；未知键保留；`public_settings` 掩码 + `_keys_set` + `armor_core_default`；空/`__KEEP__` 保留密钥 | 键名/语义/掩码/保留规则不变；新设置只增不改；`settings.plugins.<id>` 为新增 | 设置契约测试（已有）；密钥保留/掩码；示例 JSON | 迁移时丢未知键/密钥；默认值变化 |
| 角色 | `data/characters/<id>.json`；`expressions` 镜像、`outfits`、`active_outfit`、`backgrounds`、`touch`、`layout`、`advanced`；旧卡无 outfits/advanced 自动归一化；3 个示例角色 | 旧卡可读可保存；未知字段保留；角色 ID/素材路径不变；导入生成新 id 的规则保持；导出包格式保持 | 角色契约/旧卡归一化测试；导入导出 round-trip；素材存在 | 归一化漂移、字段丢弃、导入覆盖 |
| 角色包 | `{type:"poji-character",version:1,character,assets}`；导入忽略包内 id、生成 `<name>-<hex4>`、重写素材 | 旧包可导入；type/version/资产字段保持；更严格校验不能拒绝合法旧包；不覆盖原角色 | 旧包 fixture（无 assets/带 assets）；恶意包拒绝测试 | 新 schema 校验过度、路径/素材改写错误 |
| 会话/故事 | `data/sessions/<sid>.json` 字段；`data/stories/<cid>.md` 格式；`resume_last`；`memory_mode=story` 取末尾 5000 字 | 字段/路径/格式不变；旧会话（缺 timestamp/可选字段）可读；新写入可被旧版本读取（未知字段忽略） | 会话/故事 round-trip；旧 session fixture；并发测试 | 加锁/脱敏改变标题或内容；并发覆盖 |
| 积木 | 18 block/8 condition/3 event；嵌套/步数/长度限制；`advanced.state` 写回；`/api/advanced/run`；`character.advanced` 字段 | 积木类型/字段/ID 语义保持；旧程序可运行；`advanced.state` 保留；新增 block 只能扩展；`{{message}}` 语义保持但写入脱敏 | 积木 normalize/runtime 测试；旧程序 fixture；状态脱敏测试 | 脱敏误伤变量；事件/状态写回差异；新 block 冲突 |
| 滤镜 | 8 内置；自定义 JSON/JS/CSS 字段、`ctx` API、`.fx-*`、256KB/40 上限；`poji.filter*`；`examples/filters/*` | 旧自定义滤镜仍可用（受信模式/兼容层）；overlay/css 选择器契约保持；修复 `.fx-vignette` 属补全 | 示例解析；旧滤镜加载/沙箱兼容测试；overlay 类清单 | 沙箱化破坏 `ctx`/`innerHTML` 用法；旧代码被拒绝 |
| 提示词/协议 | `build_system_prompt` 段落/标签/`extra_context`/armor 置底（`MAX_PROMPT_RULES_CHARS=30000`）；JSON 输出字段/DSML 兼容；5 个入口 | 标记/顺序/armor 最后/默认开启/自定义标签语义不变；`{name}`/长度限制保持；新增上下文在 armor 前 | Golden prompt 快照；armor 开关/自定义；5 入口提示词测试 | 段落顺序/标签/长度/armor 被插件覆盖 |
| 动作/角色控制 | `WIDGET_ACTIONS` 10 widget；最多 5 项；显式覆盖；`character_widget_control`；SSH 凭据当前消息过滤；自然语言短语回退 | 动作名/参数/上限/合并语义/短语回退保持；新动作只通过注册表增量；凭据规则不弱化 | 动作快照 + 已有短语回归；SSH 过滤/脱敏测试 | 注册表替换导致动作丢失/覆盖语义变化 |
| 前端 DOM | 517 个 ID、101 个 `data-*`、`data-widget*`、`#stage` class/CSS 变量；10 个 widget 结构；无 UI 改版 | 不改变 ID/data-*/视觉/交互/文案（除安全提示/缺陷修复）；脚本顺序/经典脚本形态保持 | 静态契约测试（已有）；浏览器回归/截图；ID 清单对比 | 抽取模块改变事件/初始化/DOM 时序 |
| 全局 JS/钩子 | 顶层 `api/toast/sendMessage/openWidget/browserSearch...`；`window.PojiAdvanced/Filters/Midi/Tv/Radio/Ssh`；`window.Hls`；`__poji*UnlockInstalled` | 保留为兼容 facade；方法名/参数/行为不变；新 `PojiCore` 在内部使用 | 静态契约测试；浏览器控制台无错；旧调用回归 | 模块化后旧调用/顺序失效 |
| localStorage | 12 个键（含 `poji.midi.song.v1`/`prefs.v1`、`poji.ssh.form`）；滤镜/MIDI 数据 | 键名/格式保持；新 key 只增；旧数据可读/可迁移；清除策略不误删 | 前端契约测试；旧数据加载；配额/失败路径 | 迁移/清理误删；版本 key 变化 |
| 目录数据 | TV 30/24；电台 18 精选/60 国家/27 标签；字段/别名/URL；mtime 缓存 | 旧字段/别名/ID 保持；追加数据兼容；缓存刷新语义保持 | 目录 schema/计数快照（已有）；联调/搜索回退 | 插件迁移改结构/ID；缓存 stale |
| 本地工具 | file/desktop/map/assist 动作/白名单/限制；`local_tools.root`/`allow_any_path`；`system_control_enabled`；路径守卫 | 动作名/参数/返回/限制保持；权限收紧只能显式/兼容；旧设置可读 | 工具动作契约/路径守卫测试；假环境；人工回归 | 权限收紧误伤合法路径；工具迁移漏 action |
| SSH | 三种认证、主机指纹固定/自动信任、命令/超时/输出上限、`data/ssh_known_hosts.json`、角色凭据规则、脱敏 | 认证/指纹/动作/输出结构保持；凭据不落盘；旧 known hosts 可读；自动信任策略变更需兼容说明 | SSH 真连接集成测试（本地假服务）；known hosts/脱敏测试；角色登录/命令 | 脱敏改变标题/输出；指纹策略收紧影响旧用户 |
| 插件（新增） | 无 | `api_version` 主版本匹配；内置插件 ID 保留；manifest/权限只增不删；外部插件默认关闭；旧应用不识别插件数据但忽略 | 插件契约/生命周期/回滚测试；版本拒绝测试 | 权限/接口破坏；插件数据混入 legacy |
| 依赖/许可 | 本地 hls；可选 paramiko/pyautogui/pyperclip/rapidocr；MIT | 不引入强制新依赖/框架；可选依赖仍可选；许可证/版本可追溯 | 依赖清单/许可证审计；CI 环境 | paramiko 未装导致 SSH 不可用（应优雅提示）；许可证遗漏 |

## 3. 旧数据/旧客户端兼容清单

必须在 Phase 1–2 建立 fixture 并长期运行：

1. **旧设置**：缺少 `armor_break_enabled`/`armor_break_prompt`、`local_tools` 部分字段、未知插件设置 → 默认开启/补默认/保留未知。
2. **旧角色**：仅 `expressions` 无 `outfits`；无 `advanced`；无 `backgrounds.tags/source_type`；未知字段 → 自动迁移/补全/保留。
3. **旧会话**：无 `timestamp`、无 `widget_actions/local_results`、旧 title；可读、可继续聊天、保存后仍可被旧版本读取（字段可选）。
4. **旧故事**：无/旧格式 Markdown；`memory_mode=story` 截断逻辑保持。
5. **旧积木**：无 `id`/旧 `uiCat`/旧事件结构；`normalize_advanced_blocks` 兼容；运行结果一致。
6. **旧滤镜**：无 id 的 JSON、只有 `js` 字符串/`css`/`overlayHtml`；受信模式可继续；示例 `retro-frame.json`/`neon-rain.js`/`vhs.css`。
7. **旧角色包**：`version:1`、无 `assets`、资产路径旧；导入成功且素材重写正确。
8. **旧 localStorage**：`poji.character`、`poji.dual`、`poji.filter*`、`poji.midi.*.v1`、`poji.ssh.form`；旧值可读取。
9. **旧 known hosts**：`host:port` → `{fingerprint,algorithm,...}`；缺 `first_seen/last_seen` 可补；指纹比较语义不变。
10. **旧 API 客户端/脚本**：`/api/session/save|delete`、`/api/history/clear`、`/api/status`、`/api/state` 等字段；外部脚本调用保持。

**历史数据中的 SSH 凭据**：新版本只保证“新写入/导出/日志”脱敏；不自动改写历史会话/角色（避免破坏用户数据）。提供**可选**清理脚本（用户显式执行、先备份、dry-run），并在 SECURITY/README 说明；历史会话标题/advanced.state 的旧明文在用户运行清理前仍可能保留。

## 4. 版本与弃用策略

- **应用版本**：当前 README `v0.1.0` 与 CHANGELOG `[Unreleased]` 不一致；Phase 0/1 对齐（建议下一功能发布 `v0.2.0`，本次审计不触发 release）。`server_version` 与应用版本统一或明确区分（建议 `PojiLauncher/<app-version>`）。
- **Plugin API 版本**：`api_version` 主版本不兼容即拒绝；次版本 additive；弃用先文档/警告至少一个次版本；保留旧字段读取。
- **API 版本**：暂不引入 `/api/v2`；保持 `/api/*`。未来破坏性变更需并行 `/api/v2` + 过渡期；本轮不做。
- **弃用顺序**：
  1. 文档标注 `[deprecated]`、日志/开发 warning（不打扰 UI）；
  2. 保留至少 2 个 minor / 1 个发布周期；
  3. 仅在下一主版本移除；移除前提供迁移说明/工具与最终审计。
- **Facade 保留**：`app.py` 兼容导入、旧函数/常量、`window.Poji*`、旧全局函数在 v0.2/v0.3 保留；Phase 7 只收缩内部实现，不删除公开兼容层（除非负责人明确批准）。
- **数据迁移**：默认无自动迁移；若未来需要（例如新容器格式），提供 `scripts/migrate_*.py`、备份、dry-run、校验、回滚；不在本路线图承诺。

## 5. 验收标准

### 5.1 全局 Definition of Done（每个 PR / 阶段）

- [ ] 对应阶段目标与发现编号在 PR 描述中；不夹带无关功能/UI 改版。
- [ ] `python scripts/verify_baseline.py` 通过（当前 12/12，87 tests；后续随阶段更新）。
- [ ] 原 72 项测试 + 本审计 15 项契约测试全部通过；新增测试覆盖新边界。
- [ ] `node --check` 全部前端脚本；`py_compile`/语法通过；CI 绿。
- [ ] 49 个路由分支无缺失/无语义变化（除非该 PR 明确的安全变更且有兼容说明）。
- [ ] 数据格式/路径不变；旧 fixture 读取/round-trip 通过；无用户数据写入测试。
- [ ] 提示词 golden 通过（段落/顺序/armor 置底/长度）——适用于涉及提示词的 PR。
- [ ] 无新框架/强制依赖/遥测；无密钥/私人会话/用户素材进入提交；`.gitignore`/发布检查通过。
- [ ] UI 无未批准变化（截图/ID/文案对比）；安全提示/缺陷修复需记录。
- [ ] 文档/CHANGELOG/迁移说明已更新；回滚方式明确。

### 5.2 分阶段验收门禁

| 阶段 | 必须达到 | 不通过即阻断 |
|---|---|---|
| Phase 0 审计（本分支） | 7 份 docs + 15 项基线测试 + `verify_baseline` 12/12；本地验证通过（未推送则远端 CI 待补跑）；main 仅有文档/test/script 增量 | 发现未经复核、基线不稳、main 功能改动 |
| Phase 1 Core 骨架/脱敏 | `poji/core` 不依赖 feature；`app.py` facade 全量符号/原测试；标题/advanced.state/导出/日志无明文凭据；旧数据可读；示例路径/`.tmp`/assist 忽略修复 | 任何凭据仍落盘；旧数据不可读；import 循环 |
| Phase 2 仓储/并发 | 角色/设置/会话/故事/目录/known hosts 全部经 repository；并发写不损坏；API 契约测试；字段/格式零变化 | 并发覆盖/损坏；字段丢失；密钥掩码退化 |
| Phase 3 Prompt/Action/Tool/Orchestrator | 5 入口统一；golden prompt；动作/工具全量契约；`handle_chat` <150 行；proactive/tictactoe 复用；旧行为通过 | 提示词顺序漂移；动作/短语回退缺失；任一入口 armor 缺失 |
| Phase 4 安全硬化 | S-01/S-02/S-03/S-04/S-05 关闭或有负责人签字的接受记录；SSRF DNS/重定向、Origin/CSRF/Host、iframe、滤镜/角色包、媒体/SSH 测试；UI 回归 | 代理可访问私网/任意源；远程内容同源；明文凭据落盘；非 loopback 无保护 |
| Phase 5 插件宿主 | manifest/lifecycle/permissions/rollback 契约测试；内置功能经插件；`app.py` 组合根；无外部插件默认加载；PLUGINS.md | 外部插件默认加载；无权限/回滚；内置功能丢失；插件可读 legacy 写 |
| Phase 6 前端内聚 | widget registry；请求/保存并发修复；media session；PojiCore 边界；旧全局/localStorage/DOM 兼容；UI 截图无差异；浏览器回归 | UI 差异未批准；旧 `Poji*`/脚本顺序/localStorage 失效；竞态仍存在 |
| Phase 7 清理/发布 | `app.py` 入口化；文档/版本/依赖/许可一致；安全/兼容/人工矩阵全绿；最终审计；v0.2/v0.3 发布候选 | 未关闭 P0/P1；文档/版本不一致；无回滚/备份；发布检查失败 |

### 5.3 最终整体验收（重构完成定义）

**功能与兼容（必须全部满足）**
1. 72 项原测试 + 15 项基线测试 + 各阶段新增测试全绿；`verify_baseline` 通过；CI 绿。
2. 角色、会话、故事、积木、滤镜、导演、本地工具、10 个 widget、MIDI/TV/电台/SSH、搜索/生图/位置/天气全部可用；旧角色/旧会话/旧积木/旧滤镜/旧角色包/旧 localStorage/旧 known hosts 可读可用。
3. 49 个 API 分支与响应契约保持（或经批准的安全/版本变更）；`/api/state`/`/api/chat` 等主流程字段兼容；`app.py` facade/`window.Poji*` 兼容层仍可用。
4. 提示词顺序 + armor 置底 + 5 入口一致；`character_widget_control`/`system_control_enabled`/`local_tools` 开关语义保持。
5. UI 无未批准变化；脚本顺序/ID/`data-*`/CSS/文案不变；localStorage 12 键兼容。
6. 无新框架/强制依赖；可选 `paramiko` 未安装时 SSH 优雅提示；`hls.js`/第三方许可/版本可追溯。
7. 用户数据不丢：测试前后 demo/旧 fixture 哈希/round-trip 一致；迁移/清理均显式可回滚。

**安全与治理（必须全部满足）**
8. S-01/S-02/S-03/S-04/S-05 关闭或书面接受；S-06…S-09 有明确缓解/计划；无 P0/P1 未关闭。
9. 凭据/密钥/私人会话/素材不落测试/仓库/未授权日志；SSH 凭据不因标题/积木/导出/历史/日志泄漏；主机指纹不匹配中止；敏感输出进入模型有明确告知。
10. 外部插件默认关闭；插件权限/信任模型文档化；无市场/远程下载；`HostGuard`/CSRF/出站策略/iframe/滤镜/角色包边界生效。
11. 文档（README/ARCHITECTURE/SECURITY/NOTICE/PLUGINS/FILTERS/data README/CHANGELOG）与实现一致；发布检查通过。

**工程质量（建议目标）**
12. `app.py` 从 7,354 行降到 < 1,000 行（入口/facade；目标 <300 行 Phase 7）；`poji/core` 无 feature 依赖；插件/领域模块可独立测试；循环/隐式全局依赖显著减少。
13. `verify_baseline` 可在 Windows/Linux + Python 3.10–3.12 复现（CI Linux + 本机 Windows）；启动/测试耗时不显著退化（测试 < 60s；启动 smoke 通过）。
14. 至少一次完整人工回归 + 自动化浏览器脚本（widget/媒体/角色/积木/滤镜/SSH/电台/TV）；关键安全项有自动化或可重复脚本。

### 5.4 发布前检查清单（建议脚本化）

- [ ] `python scripts/verify_baseline.py` 通过；测试数量与文档一致。
- [ ] `git ls-files` 无 settings/sessions/stories/known_hosts/logs/tmp/uploads/audio/runtime/用户素材；`.gitignore` 覆盖 `.tmp`/assist。
- [ ] `settings.example.json` 无密钥、无个人绝对路径；文档计数/版本/链接/截图有效。
- [ ] `data/characters/xia|xiaoyi|xiaomajiang` 等 demo fixture 未被用户数据污染；测试不读取真实 `data/settings.json`。
- [ ] 许可清单（MIT、hls.js、paramiko 传递依赖、iptv-org/Radio Browser 条款/素材来源）完整。
- [ ] 人工回归清单（README/CHANGELOG 记录）通过；无 UI 未批准差异。
- [ ] 回滚预案：上一版 tag/分支、数据备份说明、安全开关/受信模式说明。

## 6. 审计发现关闭矩阵（验收对照）

| 发现 | 关闭阶段 | 验收证据 | 当前状态 |
|---|---|---|---|
| S-01 iframe 同源远程内容 | Phase 4B | sandbox/独立 origin 测试 + 手工浏览回归 + 文档 | Open |
| S-02 滤镜任意代码 | Phase 4B/6 | 沙箱/受信模式测试；旧滤镜兼容；文档 | Open |
| S-03 代理 SSRF/CORS | Phase 4A | DNS/重定向/私网/来源白名单测试；移除/收紧 ACAO | Open |
| S-04 Host/Origin/CSRF/POJI_HOST | Phase 4A | 中间件测试；非 loopback 需 token；文档 | Open |
| S-05 SSH 凭据泄漏 | Phase 1B（title/advanced/导出/日志）+ Phase 4C（历史/自动信任） | 全链路脱敏测试；历史清理脚本（可选）；文档 | Open（本审计仅基线，未修） |
| S-06 工具确认/风险 | Phase 3C/4C | ToolSpec risk/permission；策略测试；保留默认行为 | Open |
| S-07 数据流/隐私披露 | Phase 1/4/7 | DataFlow 文档/清单；发布检查；`.tmp`/assist 忽略 | Open（示例路径等） |
| S-08 角色包/素材信任 | Phase 4B | 恶意包/CSS/URL/大小测试；旧包兼容 | Open |
| S-09 本地工具边界 | Phase 3C/4C | PermissionPolicy/路径/删除测试；文档 | Open |
| A-01 单文件/全局状态 | Phase 1–3/5 | `app.py` 行数/依赖规则/插件化 | Open |
| A-02 扩展点硬编码 | Phase 3/5/6 | 注册表/插件/前端 registry 测试 | Open |
| A-03 编排重复 | Phase 3D | `handle_chat` 拆解、5 入口统一、golden | Open |
| A-04 前端隐式全局/环依赖 | Phase 6 | PojiCore/registry；旧契约测试；浏览器回归 | Open |
| A-05 持久化并发/覆盖 | Phase 2/6 | 写锁/串行队列/并发测试/前端保存队列 | Open |
| A-06 测试缺口 | Phase 0–7 | 本基线 + 每阶段契约/集成/安全测试 | 部分（+15） |
| A-07 媒体生命周期/竞态 | Phase 4C/6 | close 停止/取消/媒体 session 回归 | Open |
| A-08 `.fx-vignette` 缺失 | Phase 1/4B | overlay 类清单测试 + 视觉回归 | Open |
| A-09 文档漂移 | Phase 1/7 | 文档契约/发布检查；README/ARCH/SECURITY 修正 | Open（本报告记录） |
| A-10 可观测性 | Phase 1/4 | 错误/请求 ID/超时；日志脱敏；测试 | Open |
| A-11 依赖/许可/版本 | Phase 5/7 | manifest/依赖/许可清单/CI 检查 | Open |
| A-12 平台/性能 | Phase 7 | 启动/测试/长会话/并发基线 | 未测（后续） |
