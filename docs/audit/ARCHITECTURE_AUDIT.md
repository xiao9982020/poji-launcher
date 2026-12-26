# Poji launcher 架构审计报告

> 审计快照：`main` @ `8e75f75`（`feat: add MIDI studio, world TV/radio and SSH terminal widgets`）。
> 审计分支：`audit/poji-core`；未修改 main，未改动现有 UI/功能代码，未触碰用户数据。
> 日期：2026-12-21。
> 配套文档：[现状清单](INVENTORY.md) · [Poji Core 目标架构](POJI_CORE.md) · [迁移路线图](MIGRATION_ROADMAP.md) · [兼容性与验收](COMPATIBILITY_ACCEPTANCE.md) · [测试基线](TEST_BASELINE.md)。

## 1. 执行摘要

Poji launcher 目前是一个**单进程、零构建、本地优先**的 AI 角色工作室：`app.py`（7,354 行）同时承担 HTTP 服务、领域模型、模型编排、导演、提示词、积木运行时、本地工具、代理与 SSH；前端是 8 个 classic script（约 10,200 行 JS）+ 单页 HTML（952 行），通过全局函数、共享 `state`、DOM 和 `window.Poji*` 钩子互相调用。产品能力已经远超 `README` 中“角色对话工作室”的初始范围，形成了事实上的“个人智能平台”雏形。

**结论**：功能与本地数据完整，短期内可继续迭代；但当前形态**不适合直接开放插件生态**。最需要先处理的是四类问题：

1. **信任边界**：同源浏览器 iframe、自定义滤镜代码、本机代理（TV/电台/图片）和 HTTP API 缺少 Host/Origin/CSRF/SSRF（DNS 解析）防护；`POJI_HOST` 可绑定非 loopback 且无认证。
2. **SSH 凭据泄漏面**：凭据不落小部件状态/日志/主会话消息，但会话 `title`、积木 `advanced.state`、角色导出包、聊天历史重发仍可能带出密码/私钥。
3. **重构阻力**：核心编排集中在 `handle_chat`（约 400 行）+ 多组 `infer_*` 回退；新 widget 需要改约 9 处，新积木需改 5–8 处，提示词/动作/状态装配在 5 个入口重复。
4. **被测行为不够完整**：原 72 项测试覆盖了主要回归，但缺 API 契约、代理安全、SSH 真连接、角色包 round-trip、积木动作副作用与前端自动化；本审计已补 15 项特征测试与 1 个可重复基线脚本。

**建议**：采用“**先护栏、再分层、后插件**”的渐进式 Strangler 路线，不引入新框架、不改 UI、不改数据格式；在 Phase 5 之前不加载第三方插件。详见 [迁移路线图](MIGRATION_ROADMAP.md)。

## 2. 范围与方法

| 项目 | 内容 |
|---|---|
| 源码 | `app.py` 全量 AST 结构（177 顶层函数、4 类、Handler 14 个方法、49 路由分支）+ 关键路径逐段阅读；`image_crawler.py`；前端 8 个 JS 文件、`index.html`、4 个 CSS 的逐文件/逐模块审查；`tests/` 3 个原始测试文件 |
| 文档 | `README.md`、`docs/ARCHITECTURE.md`、`SECURITY.md`、`ARMOR.md`、`ADVANCED-MODE.md`、`FILTERS.md`、`NOTICE.md`、`CONTRIBUTING.md`、`docs/ROADMAP.md`、`data/README.md`、`requirements.txt`、发布文档 |
| 数据 | `data/characters/*.json`、`data/settings.example.json`、`examples/filters/*`、TV/radio 目录、前端 localStorage 键与数据契约 |
| 测试 | 原 72 项 + 本审计新增 15 项契约测试；`scripts/verify_baseline.py` 12/12 检查通过；CI（8e75f75）成功 |
| 方法 | 代码静态审查 + AST 清单 + 关键词/调用关系扫描 + 运行测试 + 子代理并行前端/契约审查 + 关键发现二次抽查 |
| 限制 | 未连接真实第三方 TV/电台/AI 服务（避免依赖网络与消耗 Key）；未在真实用户数据上做迁移测试；未做自动化前端浏览器测试；行号以 8e75f75 为准 |

## 3. 现状快照

| 指标 | 数值 |
|---|---|
| Python 主文件 | `app.py` 7,354 行 / 378,156 bytes；177 顶层函数；4 类（Handler 14 个方法）；49 路由分支（GET 21 / POST 27 / DELETE 1） |
| 后端辅助 | `image_crawler.py` 337 行 |
| 前端 | `index.html` 952 行；JS 合计 10,201 行（app 4,326 / advanced 2,160 / filters 649 / midi 1,585 / tv 321 / radio 727 / ssh 433）；CSS 2,043 行 |
| 小组件 | 10 个：clock、audio、video、browser、tictactoe、assist、midi、tv、radio、ssh |
| 积木 | 18 种 block、8 种 condition、3 种 event、160 步上限 |
| 设置 | 10 个顶层 section；6 个密钥路径 |
| 数据 | 3 个示例角色；会话/故事 JSON/Markdown；TV 30 频道/24 国家；电台 18 精选/60 国家/27 标签；12 个 localStorage 键 |
| 测试 | 87 项（原 72 + 新 15）；运行约 4–5 秒；无网络依赖 |
| 外部依赖 | 本地 `hls.min.js`（415 KB）；可选 `paramiko`、`pyautogui`、`pyperclip`、`rapidocr_onnxruntime` |

规模与职责分布显示：`app.py` 是“单文件应用”，而不是“单文件库”；任何新领域都直接在同一个命名空间/模块里生长，导致常量、缓存、锁、路由、业务、IO 混在一起。

## 4. 发现（按风险与重构影响排序）

严重度定义：**Critical** = 当前本机信任模型下即可被远程内容/低权限输入击穿；**High** = 高概率造成数据丢失、凭据泄漏或大规模改动风险；**Medium** = 需特定条件/影响可控；**Low** = 文档/维护性。
证据标注：`[已复核]` 为本次直接读代码/运行验证；`[静态审查]` 为并行审查结果，未逐行复跑。

### 4.1 安全与信任边界

#### S-01 · Critical · 仿浏览器 iframe 未 sandbox，远程页面获得应用同源权限 `[已复核]`
- **证据**：`static/index.html:556` `<iframe id="browserFrame" ...>` 无 `sandbox`；`app.js` 把 `/api/browser-fetch` 返回的远程 HTML 注入该 iframe；`app.py:3762-3797` 的 `browser_fetch_page` **保留原页面 `<script>`**，只移除 CSP、注入 `<base>` 与 `postMessage` 脚本（并允许证书失败时 unverified 重试）。
- **影响**：用户在应用内打开任意网页时，该网页 JS 与 Poji 同源，可读取 `localStorage`（含 `poji.ssh.form` 主机/用户名、`poji.filter.custom` 等）、调用 `/api/sessions`、`/api/settings`、`/api/ssh/*`、`/api/local_*`（经 chat 触发）等；可伪造消息给 parent；`postMessage` 的 origin 校验无法补救。`audioFrame`/`videoFrame` 同样无 sandbox。这是公开插件化前必须关闭的 P0 缺口。
- **重构含义**：把“Web 内容渲染”作为独立插件/能力，默认使用带 `sandbox`（不含 `allow-same-origin`，或独立 origin/端口）的 iframe；远程内容不得直接访问 Core API。属行为/安全变更，需要单独 PR 与回归清单。

#### S-02 · High · 自定义滤镜是页面同源任意代码执行 `[已复核]`
- **证据**：`static/js/filters.js:195`、`:201` 使用 `new Function`；`:318-328` 将 `def.css` 写入 `<style>`、`overlayHtml` 写入 `innerHTML`；`:361` `ctx.createElement` 直接 `innerHTML`；启动恢复时即执行 JS 工厂（不限于选中的滤镜）；`FILTERS.md`/界面仅文字警告。
- **影响**：上传/导入一个恶意滤镜即可读 localStorage、调用本地 API、发起网络请求、修改页面；若未来插件可从商店安装，风险放大到供应链。
- **重构含义**：滤镜引擎与 UI 分离；自定义滤镜（尤其 JS）默认降级为受限模式或独立 sandbox origin；明确“可信滤镜”与“不可信滤镜”两档；Core 不把滤镜脚本当普通静态资源。

#### S-03 · High · TV/电台/图片代理的 SSRF 边界不完整 + CORS 过宽 `[已复核]`
- **证据**：`tv_url_blocked`（`app.py:1135-1149`）只检查字面主机名/IP，**不做 DNS 解析**；`tv_proxy_fetch`（`:1175`）与 `_stream_radio`（`:6059`）在请求发出后只检查最终 URL；`/api/tv/proxy` 响应带 `Access-Control-Allow-Origin: *`（`:6266`）；`/api/image-proxy` 使用相似字面量检查。
- **影响**：DNS rebinding、解析到私网/回环的域名、重定向链可绕过“仅本机代理”的假设；任意网页可调用带 `ACAO:*` 的 TV 代理读取公网内容（经用户浏览器）。虽然当前服务默认 `127.0.0.1`，未来插件/浏览器扩展环境会放大。
- **重构含义**：Core 提供统一 `OutboundPolicy`（scheme/host/IP 解析、重定向逐跳复检、端口白名单、允许域/超时/大小限制）；代理作为插件通过策略发起请求；移除对公网页面的 `ACAO:*`，或改为显式来源白名单。

#### S-04 · High · HTTP 接口缺少 Host/Origin/CSRF/绑定约束，`POJI_HOST` 可越出 loopback `[已复核]`
- **证据**：`app.py:7337` `host = os.environ.get("POJI_HOST", "127.0.0.1")`；README 只写 `POJI_PORT`/`POJI_NO_BROWSER`；SECURITY 声称“只监听 127.0.0.1”；所有 `/api/*`（含 `/api/ssh/*`、`/api/chat` 会触发本地工具/SSH）无 Origin、CSRF、Host 校验；无鉴权。`/api/settings`、`/api/reset-settings`、`/api/session/delete`、`/api/history/clear` 等破坏性接口同样无保护。
- **影响**：若用户为“手机访问”等目的设置 `POJI_HOST=0.0.0.0`，或本机存在 DNS rebinding/恶意页面，API 可被直接调用；本地工具的 `system_control_enabled` 是唯一闸门。
- **重构含义**：Phase 4 引入 HTTP 边界中间件：默认强制 loopback/`Host` 白名单；变更类请求校验 `Origin`/`Sec-Fetch-Site` + CSRF token；显式 opt-in 的非 loopback 模式要求 token/口令并显著警告；`POJI_HOST` 纳入文档与 SECURITY。

#### S-05 · High · SSH 凭据可能经标题、积木状态、导出包与历史重发泄漏 `[已复核]`
- **证据**：
  - `save_session`（`app.py:5971-5978`）只脱敏 `messages`；会话 `title` 在 `handle_chat` 中直接取 `message[:26]`（`:7269`），未脱敏。
  - `advanced_interpolate`（`:5540-5558`）支持 `{{message}}`；`state_set`/`state_change` 可把消息写入 `advanced.state`（`:5769-5785`），`run_advanced_program` 写回角色（`:5932-5935`），随后 `save_character` 与角色导出包都会带上。
  - 对话历史中的凭据：`filter_ssh_action_credentials` 只约束动作里的凭据必须出现在**当前**消息；用户消息本身会随会话/历史进入后续轮次，后端 `history` 截断后仍发给模型；文档只强调“当前消息”。
  - 主机密钥默认自动信任（`auto_trust` 默认 true），手动连接失败时表单密码/私钥不会立刻清空（仅成功/角色路径清理）。
  - UI/提示词不展示凭据，但命令输出摘要（约 600 字符）会进入后续提示词。
- **影响**：用户通过对话提供 SSH 密码/私钥后，可能落盘到会话标题、角色 `advanced.state`、角色包或后续历史；与“凭据不落盘”的承诺不一致。
- **重构含义**：Core 提供统一 `SecretRedactor`，在**所有**持久化边界（session title/messages、story、character advanced.state、角色导出、日志、错误）与所有模型上下文构造处统一处理；SSH 插件不得绕过；提示词/文档明确历史重发与模型服务商可见性；自动信任改默认关闭或首次显式确认（需 UI 不变量评估）。

#### S-06 · High · 模型/工具副作用缺少确认与事务边界 `[静态审查]`
- **证据**：`/api/chat` 内模型输出直接触发本地文件写/删除、桌面键鼠、打开浏览器、搜索点击、场景生图、SSH 命令；`allow_any_path` 默认 true；本地工具多轮循环最多 4 轮；`strict_intent_mode` 默认 true 但回退规则可绕过模型意图；角色动作可自动播放/搜索/切台。
- **影响**：提示词注入、模型误判、远程输出（SSH/网页/搜索）可诱导本机副作用；无“确认/撤销/审计”层。
- **重构含义**：Core 引入工具有副作用等级与可选确认策略（配置项/插件权限）；插件注册工具时声明 `risk`/`scopes`；保留现有默认行为，但把策略集中到 `PermissionPolicy`，便于未来 UI 确认。

#### S-07 · Medium · AI/第三方数据流与隐私边界披露不完整 `[已复核/静态审查]`
- **证据**：每次聊天发送完整 system prompt（角色卡、armor、advanced state、widget/local/SSH 摘要、位置/天气/搜索/图片）与最近历史到所配置模型；生图 prompt 发往生图服务；`/api/radio/search` 发送关键词到 Radio Browser；TV/radio 代理暴露本机 IP；`data/settings.json` 明文存储密钥（设计如此）；`settings.example.json` 含个人绝对路径；`write_json` 的 `.tmp` 未在 `.gitignore`；`static/assets/assist/` 未被忽略。
- **影响**：用户对“哪些数据会发给模型/第三方”缺少完整清单；崩溃残留/误提交风险。
- **重构含义**：在 Core 建立 `DataFlowRegistry`（字段/目的/接收方/保留期）并生成文档；`.gitignore` 补 `.tmp`/assist；示例设置去个人路径；发布前扫描脚本。

#### S-08 · Medium · 资产/角色包导入信任不足 `[静态审查]`
- **证据**：角色包 `version` 未校验、`assets` 无数量/大小/路径穿越的集中校验；`import_character` 生成新 id 并重写素材（`app.py:7308-7333`），但 `backgrounds[].image` 在前端被拼进 CSS `style`（`app.js`），恶意角色包可造成 CSS 注入/远程追踪；`bg.css` 直接应用；导入 JSON 无 schema 白名单。
- **影响**：导入不可信角色包可注入样式/外链；与 S-02 同属“内容信任”问题。
- **重构含义**：角色包/素材作为插件或 Core 导入器，使用 schema 校验 + URL/CSS 白名单 + 大小上限；保持旧包可读。

#### S-09 · Medium · 本地工具边界与默认宽松策略 `[已复核]`
- **证据**：`local_tool_path` 有根目录约束，但 `allow_any_path` 默认 `true`（`DEFAULT_SETTINGS` / 示例）；`execute_local_actions` 可 `shutil.rmtree`（仅根目录/磁盘根保护）、`subprocess.Popen([exe])` 打开应用、`pyautogui` 键鼠、截图 OCR；`assist` 独立于 `local_tools.enabled`；无审计日志。
- **影响**：本地工具开启时，模型/远程内容可造成文件删除、桌面操作等；路径保护依赖用户主动关闭 `allow_any_path`。
- **重构含义**：工具注册时声明权限；Core 的 `PermissionPolicy` 统一检查根目录、桌面、网络、删除；Phase 1 把默认改严需单独评审（兼容性）。

### 4.2 架构与可维护性

#### A-01 · High · `app.py` 单文件 + 模块级可变全局状态 `[已复核]`
- **证据**：7,354 行；177 顶层函数；全局可变：`_TV_CATALOG_CACHE`、`_RADIO_CATALOG_CACHE`、`_RADIO_SEARCH_CACHE`、`_SSH_CLIENT/_SSH_INFO/_SSH_LAST/_SSH_LOCK`、`_OCR_ENGINE/_OCR_LOCK`、`_WEATHER_CACHE`、`_PLACES_CACHE`、`_SEARCH_CACHE`、`_SCENE_IMAGE_CACHE`、`_SCENE_COOLDOWN`、`_CHARACTER_LOCK`、`_LAST_DESKTOP_WINDOW`；多个 `ThreadingHTTPServer` 工作线程共享。
- **影响**：测试/多实例/热重载困难；状态生命周期与请求边界不清；锁只覆盖部分路径（SSH、角色少量），设置/会话/目录缓存无统一并发策略；缓存无 TTL 清理。
- **重构含义**：Core 以 `Application` 组合根 + 显式 `AppState`/依赖注入替代模块全局；缓存/锁归属各自服务；禁止 import 时副作用。

#### A-02 · High · 扩展点全部硬编码，插件/模块边界缺失 `[已复核]`
- **证据**：
  - 新 widget 约改 9 处：`index.html`（菜单/窗口/脚本）、`widgetOpen`/`widgetMinimized`、默认位置、dock 标签/图标、`openWidget` 初始化分派、`closeWidget` 特判、启动 init、`getWidgetState`、`applyWidgetActions`、CSS + `window.Poji*`。
  - 新增积木需同步：`ACTIONS/STATES/SENSING`、`createBlock`、`blockFields`、`renderBlock`、`applyAdvancedUiActions`、后端 `ADVANCED_BLOCK_TYPES`/`normalize_advanced_blocks`/`run_advanced_program`、提示词。
  - 新增本地工具需同步：白名单、归一化、执行器、提示词、前端结果展示。
- **影响**：功能增长会线性放大重复与漂移；无法在不改核心的情况下组合能力；与“可编程平台”目标冲突。
- **重构含义**：Core 提供 Widget/Action/Tool/Prompt 注册表与插件上下文；前端 widget registry；先建注册表再迁移内置功能。

#### A-03 · High · 聊天主流程职责混杂、编排重复 `[已复核]`
- **证据**：`handle_chat`（`:6885-7280`）约 400 行，承担：意图判定/换装保存 → 搜索 → 环境 → 积木 → 提示词 → 模型 → 解析 → 本地工具多轮（含多个确定性分支与再次模型调用）→ 导演 → 组件动作 → 表情/场景/生图 → 会话/故事 → 返回。`handle_proactive`/`handle_tictactoe` 复制提示词/导演/动作逻辑；`handle_chat`、`handle_proactive`、`tictactoe` 各有 `build_system_prompt`/`direct_character_emotion` 调用；5 个入口（chat/vision/touch/proactive/tictactoe）需要同步 armor/动作约束。
- **影响**：修一处规则要改多处；难以单测分支；无法插件化“聊天前后”扩展；错误处理层层 try/except 静默。
- **重构含义**：拆为 `ChatOrchestrator` + 阶段接口（IntentResolver、ContextBuilder、LocalToolLoop、Director、ActionResolver、SceneResolver、SessionRecorder）；先保持顺序/行为不变，再逐步替换。

#### A-04 · High · 前端隐式全局契约与环形依赖 `[已复核/静态审查]`
- **证据**：`app.js` 顶层函数成为 `window.*`；`advanced.js` 裸用 `state/api/escapeHtml/openWidget` 并直接改 `state`/DOM；`filters.js` 用局部 `state` 但调用 app 的 `toast/switchPage`；widget 模块使用 `window.toast/sendMessage`；app 调用 `window.Poji*`；脚本顺序硬编码；无模块系统/声明/类型校验；所有 CSS 全局。详见 [INVENTORY §5.2](INVENTORY.md#52-前端classic-scripts--dom全局)。
- **影响**：任何重构都可能触发不可见破坏；无法独立测试/复用模块；初始化顺序/失败跳过（`/api/state` 失败会跳过 6 个模块 init）导致行为不稳定。
- **重构含义**：先建稳定 `PojiCore`（api/dom/storage/events/state）与显式 `window.Poji*` 兼容层，再迁移模块；DOM ID/全局函数/脚本顺序是硬不变量，需契约测试。

#### A-05 · High · 持久化缺少并发/事务控制，整包覆盖导致丢数据 `[已复核/静态审查]`
- **证据**：`write_json` 每次写独立临时文件再 replace，无文件锁/版本号；`save_character` 整包写；前端多处（换装、加背景、拖拽 pointerup、积木自动保存）整包 POST 未保存表单，last-writer-wins；`save_session` 在 `/api/chat` 与 `/api/proactive` 并发时可能互相覆盖；多个 async 请求无 stale 守卫；`_last_session` 取 mtime；导入/导出无锁。
- **影响**：编辑丢失、会话乱序/覆盖；测试/多实例下更明显。
- **重构含义**：Core 提供每个仓库的写队列/锁 + 乐观版本/合并策略（先保持文件格式）；前端 dirty-tracking + 串行保存；新增契约测试（并发/顺序）。

#### A-06 · Medium · 测试隔离与关键路径覆盖不足 `[已复核]`
- **证据**：原测试多个 `setUp` 调用真实 `load_settings()`（读取用户 `data/settings.json`），结果受本机设置影响；SSH 测试不实际连接；代理只测 URL 字面量与清单重写；无 `/api/state`/settings/角色 CRUD/角色包 round-trip/积木动作/前端自动化；`TemporaryDirectory` 在受限沙箱下可能失败（本机直接运行 72 项全部通过）。
- **影响**：重构时回归信心不足，环境差异造成“测试漂移”。
- **重构含义**：本审计新增 15 项特征测试 + `scripts/verify_baseline.py`；后续每阶段补对应契约/集成测试；测试统一 `DEFAULT_SETTINGS`/临时目录/假服务，不读真实用户数据。

#### A-07 · Medium · 媒体生命周期/自动播放/异步竞态不一致 `[已复核/静态审查]`
- **证据**：`closeWidget` 只停止 midi/tv/radio/ssh，audio 不暂停、video 只停监听（`app.js:475-486`），而模型 close 分支会暂停；audio/video iframe 无卸载；播放失败多被静默吞；MIDI 首次任意手势创建 AudioContext；TV 直接媒体分支 `video.src = custom ? url : url` 绕过代理；`tv.js` 的 `onerror/oncanplay` 未随切换清理；主动回复（idle/audio/video）不共享 pending 锁；`loadCharacter` 等无 stale token。
- **影响**：后台继续播放、切台旧 handler 误触、消息/会话竞态、角色切换旧响应覆盖。
- **重构含义**：Core 提供 `MediaSession`/生命周期接口（open/close/suspend/resume），widget registry 统一 `stop`；前端请求层统一 AbortController/stale token/pending 队列。

#### A-08 · Medium · 滤镜契约回归：`.fx-vignette` 层缺失 `[已复核]`
- **证据**：`filters.js:120-140` overlay 列表包含 scanlines/interlace/grain/flicker/scratches/dust/vcd-tracking/vcd-noise/frame/vcd 等，**没有 `.fx-vignette`**；`filters.css:101,126-180`、`FILTERS.md:145,186,195,291`、`examples/filters/retro-frame.json`、`vhs.css` 都依赖它。CRT/胶片/VCD 等预设与自定义暗角不会生效。
- **影响**：既有视觉功能静默失效；属审计发现的真实回归，建议作为 Phase 1 小修复（补 DOM 层，不改 UI 版式），并加 overlay class 一致性测试。
- **重构含义**：滤镜引擎与 overlay schema 应在 Core/前端插件契约中显式定义，并有 CSS/DOM 对照测试。

#### A-09 · Medium · 文档与实现漂移 / 发布一致性 `[已复核]`
- **证据**：
  - README L209“角色连接也只用这一种方式”与 L215-217（支持当前消息密码/私钥）矛盾；`docs/ARCHITECTURE.md` L111“角色动作不允许携带密钥”与实现/CHANGELOG 矛盾。
  - `docs/ARCHITECTURE.md` L30 “约 300KB”（实际 378KB）、L79 “12 风格”（实际 13）、L88 缺 `PojiRadio/PojiSsh`。
  - README 顶部 `v0.1.0` 与 CHANGELOG `[Unreleased]` + 新功能不一致；`server_version=PojiLauncher/1.0`（`app.py:6032`）不与产品版本对应。
  - `NOTICE.md`/`data/README.md` 仍称“两名示例角色”（现有 3 个）；`data/README.md` 把双角色字段写成 `advanced`；`ssh_known_hosts` 实际还包含 `algorithm/first_seen/last_seen`；`POJI_HOST` 未记录；SSH 服务端允许 120s 而前端 45s；`settings.example.json` 含作者绝对路径；`.tmp`/assist 未被忽略。
  - `static/FILTERS.md` 与根 `FILTERS.md` 两份副本，易漂移。
- **影响**：审计/用户/贡献者对安全与行为预期不一致；发布/合规风险。
- **重构含义**：Phase 0/1 建立“文档即契约”检查（关键声明/接口/计数），发布前脚本检查；安全声明统一到 SECURITY。

#### A-10 · Medium · 可观测性与错误处理偏弱 `[静态审查]`
- **证据**：服务端大量 `except Exception: pass`/回退，失败只写 `errors.log` 或返回泛化错误；无请求 ID/结构化日志/耗时指标；`http_json` 无重试策略（除个别）；前端 `api()` 无超时/AbortController，聊天阻塞且无取消；错误 toast 文案有限；`testModel` 使用已保存配置。
- **影响**：线上问题难定位；重构回归难比较；长任务用户体验差。
- **重构含义**：Core 提供统一错误类型/日志上下文/请求 ID；API 契约测试；前端请求层统一超时/取消；不要求引入日志框架。

#### A-11 · Medium · 依赖、许可与版本管理 `[已复核/静态审查]`
- **证据**：`requirements.txt` 仅下限（`paramiko>=3.4` 未锁定，传递依赖/许可证未列全）；`hls.min.js` 无版本常量/版权头，靠 `NOTICE` 说明；TV 目录参考 iptv-org、电台 Radio Browser 的数据条款未明确；示例素材/第三张角色卡复用没有逐文件来源清单；CI 未安装 paramiko（测试目前不需要）且无依赖锁定检查。
- **影响**：可复现性、许可证合规、供应链风险。
- **重构含义**：Core 插件清单强制声明第三方依赖与许可证；CI 增加可复现安装/许可证检查；不引入新框架前提下用 `requirements` 分组 + hash（可选）。

### 4.3 值得保留的优点

- 本地优先、零遥测、无外部数据库/构建链，部署/迁移成本低；`safe_static_path`、`local_tool_path`、`slugify` 等已有基本路径防护。
- 动作/积木/本地工具均有白名单与长度/步数/超时限制；SSH 有主机指纹固定、凭据过滤与部分脱敏；代理有字面私网拦截。
- `build_system_prompt` 的 `extra_context` + armor 置底顺序清晰，已有测试锁定；角色归一化兼容旧 `expressions`/无 `advanced` 卡。
- 数据以人类可读 JSON/Markdown 为主，旧字段保留/深合并；无破坏性 schema 迁移历史。
- 测试基础较好（72 项，覆盖 armor 顺序、积木、MIDI/TV/radio/SSH 解析、HTTP 假模型集成）；文档详实。
- 前端虽然耦合，但 DOM/全局/localStorage 契约明确，为渐进兼容提供了可测试的锚点。

## 5. 依赖关系与耦合分析

- **后端**：Python 模块无循环依赖（`app.py → image_crawler.py`；可选依赖 lazy import），但 `handle_chat` 形成**逻辑中心**：它调用 20+ 个模块/辅助函数，同时被 5 个入口复用；`run_advanced_program`、`execute_local_actions`、`prepare_auto_scene`、`direct_character_emotion` 又回调模型/存储/搜索，形成长事务链。没有清晰的“领域服务”和“接口适配器”边界。
- **前端**：存在真实双向/环状依赖（见 [INVENTORY §5.2](INVENTORY.md#52-前端classic-scripts--dom全局)）；`app.js` 同时是“状态容器 + DOM 控制器 + API 客户端 + 工具函数库”；`advanced.js` 直接写 `state`；widget 模块通过 window 回调 app。脚本顺序、全局函数、DOM ID、localStorage 键共同组成隐式 ABI。
- **数据**：文件存储被多个域直接访问（`app.py` 内 10+ 处直接 `CHAR_DIR`/`SESSION_DIR`/`STORY_DIR`/`SETTINGS_FILE`/`STATIC_DIR` 读写），没有 repository 边界；设置/角色/会话/目录/known hosts 的并发/校验策略不一致。
- **外部**：模型、生图、搜索、地图/天气、图片站点、直播源、Radio Browser、SSH 目标都通过 `urllib`/`subprocess`/`paramiko` 直接调用；无统一 provider 接口/超时/熔断/密钥隔离；生图/搜图/直播/SSH 的权限模型不同但共用一个 HTTP 进程。
- **测试**：测试直接 `import app` 并调用模块级函数/常量，形成对单文件布局的耦合；拆分时必须保留 `app.py` facade 或同步更新测试（见 [兼容性策略](COMPATIBILITY_ACCEPTANCE.md)）。

## 6. 扩展瓶颈（按“新增能力”量化）

| 扩展 | 必改位置 | 风险 |
|---|---|---|
| 新 widget | index HTML（菜单/窗口/脚本）、app.js 9 处、CSS、模块 `window.Poji*`、可选后端路由/权限 | 漏一处即不可用；生命周期/stop 不统一 |
| 新积木/动作 | 前端 5–8 处 + 后端 3 处 + 提示词；动作需权限/回退 | 定义漂移、无权限声明 |
| 新本地工具 | 白名单/归一化/执行器/提示词/结果 UI，可能影响安全策略 | 绕过权限/新副作用 |
| 新提示词上下文 | `build_system_prompt`、`handle_chat`、`handle_proactive`、`tictactoe`、`widget_prompt_block`、`local_prompt_block`、前端 `getWidgetState`/send payload | 多入口不一致、armor 顺序 |
| 新角色字段 | 后端 normalize/save/export/import/prompt、前端 render/save、角色包 schema | 旧卡兼容/字段丢失 |
| 新过滤器 | `BUILTINS`/CSS/overlay DOM/示例/文档/存储同步 | 契约漂移（`.fx-vignette` 已发生） |
| 新外部 provider | 直接新增函数/硬编码回退链 | 无统一超时/密钥/审计/测试 |
| 第三方插件 | 无发现/生命周期/权限/路由隔离机制 | 安全与兼容风险不可控 |

## 7. 基线验证

- 原测试：**72/72 通过**（`tests/test_core.py` 11、`test_armor.py` 11、`test_widgets.py` 50）。
- 本审计新增 `tests/test_architecture_baseline.py`：**15/15 通过**（路由快照、前端脚本/钩子/存储契约、设置/密钥、角色/旧卡归一化、提示词顺序/armor 置底、目录/积木常量、脱敏、本地路径、gitignore）。
- `scripts/verify_baseline.py`：**12/12 检查通过**，87 tests；1 条警告（`settings.example.json` 含个人绝对路径）。
- 详情与环境说明见 [TEST_BASELINE.md](TEST_BASELINE.md)。CI 在 8e75f75 上成功；本审计分支仅本地保存、未推送，新增基线测试尚未跑远端 CI。

## 8. 审计结论与建议

1. **先冻结行为**：以本分支的 87 项测试 + 只读基线脚本作为重构门禁；后续每个 PR 必须保持 `app.py` facade 与既有测试通过。
2. **先修信任边界，再谈插件**：S-01/S-02/S-03/S-04/S-05 是公开插件化前的 P0/P1 阻断项；至少 S-01（iframe）、S-03（DNS/SSRF/CORS）、S-05（脱敏全链路）应在 Phase 3 之前处理。
3. **按“叶子 → 领域 → 编排 → 插件”推进**：先抽纯函数/存储/契约，再抽 prompt/action/tool 注册表，再拆 HTTP/编排，最后接插件宿主和前端 registry；不重写、不换框架、不做数据迁移。
4. **保留全部兼容锚点**：`app.py` 导出、49 个 API 分支、JSON 字段、localStorage 12 键、DOM ID/`window.Poji*`、脚本顺序、armor 置底、角色包/滤镜格式。
5. **明确非目标**：插件市场、远程安装/签名、多用户认证、数据库、前端框架/构建链、云同步、完整流式聊天，均不在本轮及近期范围内。

> 下一步见 [POJI_CORE.md](POJI_CORE.md)（目标架构与最小插件接口）与 [MIGRATION_ROADMAP.md](MIGRATION_ROADMAP.md)（分阶段迁移与门禁）。
