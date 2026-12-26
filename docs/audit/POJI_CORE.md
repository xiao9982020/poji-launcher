# Poji Core 目标架构与最小插件接口

> 状态：设计提案（架构审计阶段）。不要求本轮实现；不引入新框架、不改 UI、不改数据格式。
> 快照：`main` @ `8e75f75`；配套：[审计报告](ARCHITECTURE_AUDIT.md)、[迁移路线图](MIGRATION_ROADMAP.md)、[兼容性与验收](COMPATIBILITY_ACCEPTANCE.md)。

## 1. 目标与非目标

### 1.1 目标
1. 把 `app.py` 从“单文件应用”拆成 **Poji Core（稳定内核） + 内置/外部能力插件**，让新能力通过公开契约接入，而不是修改中心文件。
2. 保持现有全部用户可见行为：聊天、角色、双角色、导演、积木、滤镜、本地工具、媒体、MIDI/TV/电台/SSH、数据与 localStorage 不丢失。
3. 建立清晰信任边界：远程网页、模型输出、自定义滤镜/角色包、插件、本机工具各自可审计、可限制。
4. 让每一阶段都可独立合并、可回滚、可验证；不进行大爆炸重写。

### 1.2 非目标（本轮及近期明确不做）
- 插件市场、在线安装/更新/评分、远程代码下载、插件签名/付费体系。
- 多用户/账号/权限后台、数据库、云同步、移动端客户端。
- 新前端框架、构建链/打包器、TypeScript 强制迁移、微服务、消息队列。
- 大改 UI 或现有交互流程；重写滤镜/积木编辑器。
- 自动迁移现有用户数据；改变 `data/` 结构或角色/会话/设置 JSON 字段语义。
- 在本轮实现插件系统本体（本轮只交付设计、基线与路线图）。

## 2. 总体架构

```text
┌──────────────────────────────────────────────────────────────────────┐
│  Interfaces (保持兼容)                                               │
│  app.py 入口 / static 前端（classic scripts + PojiCore shim）        │
│  HTTP API (/api/* 保持 49 个分支) · 本地 CLI/脚本                     │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────────┐
│  Poji Core（poji/core，稳定契约）                                    │
│  config/paths · storage/repositories · models · hooks · http/router  │
│  prompt pipeline · action registry · tool registry · plugin host     │
│  llm gateway · outbound policy · secret redactor · permissions       │
│  session/story recorder · character/settings services                │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ 只通过 Core 契约/扩展点
┌───────────────────────────────▼──────────────────────────────────────┐
│  Built-in Plugins（poji/plugins，默认随应用加载）                    │
│  characters · memory · director · advanced · local_tools · assist    │
│  location · media(audio/video/browser) · clock · tictactoe · midi    │
│  tv · radio · ssh · filters(前端/资产) · search/imagegen             │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ 未来（默认关闭、可信本地）
┌───────────────────────────────▼──────────────────────────────────────┐
│  Developer / local plugins（仅显式目录；v1 不下载、不联网安装）      │
└──────────────────────────────────────────────────────────────────────┘
```

### 2.1 分层与依赖方向

| 层 | 组件 | 可以依赖 | 禁止依赖 |
|---|---|---|---|
| L0 基础 | `poji.core.config`、`storage`、`security`（redaction/outbound/permissions）、`models` | Python 标准库 | 任何 feature/plugin/HTTP handler |
| L1 运行时 | `hooks`、`prompt`、`actions`、`tools`、`llm`、`http/router`、`plugins` | L0 + 标准库 | 具体领域实现 |
| L2 领域服务 | `characters`、`settings`、`sessions`、`stories`、`director`、`advanced`、`local_tools`、`search`、`imagegen`、`location` | L0/L1 接口 | 其他领域实现内部、静态前端 |
| L3 插件/入口 | `poji/plugins/*`、`poji.core.app` 组合根、`app.py` facade、`static/*` | L0/L1/L2 公开契约 | 直接读写其他插件内部/任意文件 |

**硬规则**：
1. `poji/core` 不 import `poji/plugins` 或领域实现；Core 只持有协议/注册表/默认实现。
2. 插件之间不直接 import；通过 Core 服务注册表（`ctx.services`）或 hook 协作；依赖必须写入 manifest 的 `requires`，由加载器拓扑排序。
3. 路由 handler 不写业务逻辑；只做参数适配 → 领域服务/插件方法 → 响应适配。
4. 持久化只经 Core repository；插件读写自己的命名空间，legacy 数据只读经 Core API。
5. 前端不再直接依赖其他 feature 的全局函数；通过 `PojiCore` 扩展点与 `window.Poji*` 兼容层。

### 2.2 建议目录（渐进落地，不要求一次完成）

```text
poji/
  __init__.py
  core/
    __init__.py
    app.py            # Application 组合根；装配 Core 服务与插件
    config.py         # DEFAULT_SETTINGS、SECRET_PATHS、路径、版本
    models.py         # Character/Session/WidgetAction 等轻量类型/协议
    storage.py        # 原子 JSON/Markdown 仓库、锁、备份、路径守卫
    hooks.py          # 轻量具名 hook 注册表（同步、有序、可失败）
    http.py           # Router/Request/Response/中间件/流式适配
    prompt.py         # PromptPipeline + PromptContributor
    actions.py        # WidgetActionRegistry（白名单/归一化/推断/合并）
    tools.py          # ToolRegistry + PermissionPolicy 执行包装
    plugins.py        # Manifest/Plugin/PluginContext/Loader
    security.py       # Host/Origin/CSRF、OutboundPolicy、SecretRedactor
    llm.py            # Chat/Vision provider 适配
    errors.py         # PojiError 层次与错误映射
  plugins/
    characters/ memory/ director/ advanced/ local_tools/ assist/
    location/ media/ clock/ tictactoe/ midi/ tv/ radio/ ssh/ discovery/
  services/           # 可被插件依赖的领域服务（先放 L2，稳定后迁 core 契约）
app.py                # 兼容入口：只做 from poji.core.app import main; 重新导出旧符号
scripts/verify_baseline.py
static/               # 现有前端不动；逐步加 static/js/core/* 与 widgets/registry.js
```

`app.py` 在过渡期承担 **facade**：保留所有旧函数/常量名（`app.load_character`、`app.DEFAULT_SETTINGS`、`app.run_advanced_program` 等）并转发到新模块；测试与外部脚本继续 `import app`。最终 Phase 7 才缩小为入口文件（建议 < 300 行）。

## 3. 稳定内核契约

### 3.1 配置与密钥（`config` / `settings`）
- `DEFAULT_SETTINGS`、`SECRET_PATHS`、`max_history` 等保持；新增字段必须带默认值并兼容旧文件（深合并、未知键保留）。
- 插件设置放 `settings.plugins.<plugin_id>`；插件密钥路径自动注册到 `SECRET_PATHS` 并默认掩码；`public_settings` 不得泄漏。
- 配置读取返回不可变视图（防止插件误改全局）；写操作经 `SettingsService`（校验、锁、保留密钥、审计）。

### 3.2 存储与安全脱敏（`storage` / `security`）
- Repository 接口：`get/list/save/delete` + 路径解析 + 原子写 + 每仓库写锁 + 版本/备份策略；**文件格式不变**。
- `SecretRedactor`：统一入口，覆盖 session title/messages、story、character `advanced.state`、角色包、日志、错误、插件上下文、模型消息构造；采用“字段级 + 文本模式 + PEM”多层规则；插件无法关闭。
- `OutboundPolicy`：所有第三方请求（TV/radio/图片/搜索/地图/模型/SSH 之外）统一经过 scheme/端口/主机白名单、DNS 解析到 IP 的私网/回环/保留段检查、重定向逐跳复检、响应大小/超时限制；代理接口不再携带 `ACAO:*`。
- 文件根目录、桌面、删除、进程等权限由 `PermissionPolicy` 统一判断；`allow_any_path` 默认值变更需单独兼容性评审。

### 3.3 提示词管道（`prompt`）
```python
@dataclass(frozen=True)
class PromptContribution:
    name: str
    order: int
    run: Callable[[PromptContext], str]

class PromptPipeline:
    def register(self, contributor: PromptContribution) -> None: ...
    def render(self, ctx: PromptContext) -> str: ...
```
- 固定段落顺序：base 角色规则 → 用户规则 → 搜索/环境/触摸 → advanced → 服装/换装 → widget → local → assist → local history → 行为理解 → **armor 最后**。
- `armor` 不是普通插件：由 Core 在所有插件/上下文之后强制追加（保持 `DEFAULT_ARMOR_CORE`、`{name}`、开关、`MAX_PROMPT_RULES_CHARS`、标签语义不变）。
- 同一上下文构造器被 chat/vision/touch/proactive/tictactoe 共用；消除 5 个入口的重复拼装。
- 插件只注册“片段 + 顺序带”（建议 100–799，armor 固定 1000），禁止返回覆盖 armor 的文本。

### 3.4 动作与工具注册（`actions` / `tools`）
```python
@dataclass
class WidgetActionSpec:
    widget: str
    actions: set[str]
    normalize: Callable[[dict], dict | None]       # 单条校验/裁剪
    infer: Callable[[InferContext], list[dict]]    # 口语显式回退
    prompt_state: Callable[[WidgetState], str]     # 注入提示词
    prompt_help: str                               # 动作说明/示例
```
- 保留：最多 5 项、显式动作覆盖模型动作、`character_widget_control` 开关、按 widget 归一化/长度限制、SSH 凭据当前消息过滤、`merge` 语义。
- `ActionRegistry` 负责 `WIDGET_ACTIONS` 的组装、规范化、推断、合并与调试信息；插件只能注册自己 widget 的 spec，不能注册通用 `open/close` 之外的任意动作。
- `ToolSpec`：`tool/actions/normalize/execute/risk/permissions`；执行器统一包装权限、超时、输出上限、结果脱敏与日志；`file/desktop/map/assist` 先作为内置工具迁移。
- 副作用分级（`read / write / process / network / destructive`）写入 spec；默认沿用现有行为，未来可在 UI/设置启用确认策略。

### 3.5 HTTP 边界（`http`）
- 保持现有路径/方法/响应形状；引入 `Router` + `RequestContext` + 中间件：
  1. `HostGuard`：默认只接受 loopback Host；非 loopback 绑定需显式开启并配置 token。
  2. `Origin/CSRF`：变更类请求校验 Origin/Sec-Fetch-Site + CSRF token；静态/代理/流式按需豁免并记录。
  3. 错误映射：统一 `PojiError` → JSON；流式/代理保留纯文本/二进制语义。
  4. 请求大小/超时/取消、请求 ID；访问日志脱敏。
- 路由仍由 Core/插件注册；现有 49 个分支在迁移期先“搬移”再“规范化”，不改变外部行为。

### 3.6 会话与录制（`sessions` / `stories`）
- `SessionRecorder` 统一处理 chat/vision/touch/proactive/tictactoe 的落盘、标题、截断、脱敏、并发（按 session 串行/版本化）；保持现有 JSON/Markdown 格式。
- 会话写入从 `handle_chat` 尾部策略移出，保证所有入口一致；标题也经 `SecretRedactor`。

## 4. 最小插件接口（Plugin API v1）

> 设计原则：**小而稳、默认内置、显式权限、可回滚、无市场**。v1 先支持服务端能力（路由/提示词/组件动作/工具/领域服务）；前端 UI 插件化放到 Phase 6 之后单独设计，避免在 UI 不变阶段引入加载器。

### 4.1 发现与加载
- v1 只发现 **随仓库分发的内置插件**：`poji/plugins/<id>/plugin.json` + 入口模块；加载器按 manifest 校验、依赖拓扑排序、顺序 `setup`；失败时回滚已加载插件并中止启动（或按配置禁用失败插件并显式报错）。
- 开发者插件（后续）仅从显式配置的本地目录发现；**不默认扫描、不联网下载、不做市场**。
- 无热重载（v1）；重启生效。`reload` 只在开发配置中支持单插件，且需释放资源。
- `Plugin` 是普通 Python 对象，可导入本插件内部模块；禁止在 `import` 阶段产生副作用，所有注册/IO 放 `setup`。

### 4.2 清单（`plugin.json`）
```json
{
  "id": "radio",
  "name": "World Radio",
  "version": "1.0.0",
  "api_version": "1",
  "description": "搜索并播放世界电台",
  "entrypoint": "poji.plugins.radio:RadioPlugin",
  "requires": [],
  "permissions": [
    "settings:own",
    "storage:own",
    "network:outbound",
    "prompt:state",
    "actions:widgets"
  ],
  "contributes": {
    "widgets": ["radio"],
    "routes": ["/api/radio/search", "/api/radio/stream"],
    "prompts": ["radio.state"],
    "hooks": ["app.shutdown"]
  }
}
```
字段约定：
- `id`：小写字母/数字/连字符；全局唯一；保留内置 widget 名。
- `api_version`：当前 `"1"`（Core 主版本）；不兼容时拒绝加载并给出升级提示。
- `version`：插件自己的 semver。
- `entrypoint`：`module:ClassName` 或 `module:factory`；加载器实例化后调用 `setup(ctx)`。
- `requires`：其他插件 id；只允许依赖声明过的 Core 服务；加载器检测缺失/环。
- `permissions`：见 4.4；安装/加载时校验并与 Core 能力匹配。
- `contributes`：声明式摘要，用于启动校验、文档/UI（未来）与冲突检测；**以代码注册为准**，但声明与注册不一致时启动失败或严格告警。

### 4.3 Python 协议与上下文
```python
from typing import Protocol, Any

class Plugin(Protocol):
    manifest: dict
    def setup(self, ctx: "PluginContext") -> None: ...
    def teardown(self, ctx: "PluginContext") -> None: ...

@dataclass(frozen=True)
class PluginContext:
    plugin_id: str
    api_version: str
    app: "AppServices"            # 只读服务访问
    paths: "PluginPaths"          # plugin_data_dir、legacy 只读路径
    settings: "SettingsView"      # 本插件命名空间，自动脱敏
    storage: "PluginStorage"      # data/plugins/<id>/，原子写
    routes: "RouteRegistrar"      # 注册 /api/<prefix>...
    widgets: "WidgetRegistrar"    # 声明 widget/actions/normalize/infer/prompt
    actions: "ActionRegistrar"    # 可选通用动作扩展
    tools: "ToolRegistrar"        # 注册本地/远程工具（带 permissions/risk）
    prompts: "PromptRegistrar"    # 注册提示词贡献者（带 order）
    hooks: "HookRegistrar"        # 生命周期/领域事件
    services: "ServiceLocator"    # 访问声明过的 Core/其他插件服务
    permissions: "PermissionSet"  # manifest 解析结果
    logger: "PluginLogger"        # 自动带 plugin id / 脱敏
```
- `setup` 只做注册与轻量初始化；重 IO/连接延迟到首次使用；`teardown` 释放连接/定时器/缓冲（如 SSH、TV、音频）。
- 注册 API 全部返回可撤销句柄，加载失败/卸载时自动撤销；重复 id/路径冲突 → 明确错误。
- `ctx.services` 只暴露 manifest `requires`/Core 允许的服务；不允许 `ctx.app` 任意反射内部模块。

### 4.4 权限模型（v1 为声明 + 执行点校验，不是代码沙箱）
| 权限 | 含义 | 校验点 |
|---|---|---|
| `settings:own` | 读写 `settings.plugins.<id>` | SettingsService |
| `storage:own` | 读写 `data/plugins/<id>/` | PluginStorage 路径守卫 |
| `storage:legacy:read` | 只读经 Core 读取角色/会话/目录等 | Repository 视图（默认不给写） |
| `network:outbound` | 出站 HTTP/流 | OutboundPolicy（白名单/超时/大小/SSRF） |
| `network:proxy` | 注册流式代理端点 | OutboundPolicy + 流式限制 |
| `filesystem:root` | 本地工具文件访问 | PermissionPolicy/根目录 |
| `process:desktop` | 键鼠/截图/OCR/打开应用 | PermissionPolicy + 用户设置 |
| `secrets:own` | 插件自己的密钥（settings） | SecretService/掩码 |
| `llm:prompt` | 向模型提示词贡献片段 | PromptPipeline 顺序/长度 |
| `actions:widgets` | 注册 widget 动作/提示 | ActionRegistry 冲突检查 |
| `tools:local` | 注册本地工具动作 | ToolRegistry + 风险声明 |
| `http:routes` | 注册路由 | Router（路径前缀/冲突/CSRF 规则） |
| `events:subscribe` | 订阅允许的 hook | HookRegistry 白名单 |

- **v1 信任模型**：插件仍是本机受信任代码（与本地工具同级），权限用于**审计、能力限制、未来 UI 授权与错误隔离**，不等同于安全沙箱；文档/UI 必须明确“只加载可信插件”。
- **v1 不允许**：动态下载/安装、远程更新、在插件中执行未声明网络域/文件根/进程；不允许注册核心路由之外的“通配”或覆盖核心路由；不允许读其他插件设置/存储（除通过 `services` 显式暴露）。
- 未来若要做市场，必须先有：签名/来源校验、沙箱/隔离进程、权限授权 UI、审计与下架机制——不在本轮范围。

### 4.5 扩展点（v1 必需）

| 扩展点 | 注册方式 | 约束 | 迁移对应 |
|---|---|---|---|
| HTTP 路由 | `ctx.routes.add(method, path, handler)` | 前缀 `/api/<plugin-id>` 或 manifest 声明；不可覆盖核心路径；返回协议适配 | TV/radio/SSH、assist、location、advanced 等路由 |
| 提示词片段 | `ctx.prompts.add(name, order, fn)` | 只返回本插件状态；顺序带；不得覆盖 armor | `widget_prompt_block`、`local_prompt_block`、`assist_prompt_block`、`local_history_block` |
| Widget 动作 | `ctx.widgets.register(spec)` | 动作白名单、最多 5、normalize/infer/prompt；显式覆盖语义 | clock/audio/video/browser/ttt/assist/midi/tv/radio/ssh |
| Widget 状态 | `spec.state_provider` / `prompt_state` | 只读、脱敏、长度上限；SSH 输出摘要按现有规则 | 前端 `getWidgetState` + 后端 prompt 块 |
| 本地工具 | `ctx.tools.register(spec)` | tool/actions/normalize/execute/risk/permissions；不可绕过 PermissionPolicy | file/desktop/map/assist |
| 生命周期/领域 Hook | `ctx.hooks.on("character.loaded"\|"chat.before_model"\|"chat.after_reply"\|"app.shutdown", fn)` | 同步、有超时/异常隔离；不得修改核心状态（通过服务方法） | director 需要 after_model/after_reply；advanced 需要 chat trigger；media 需要 shutdown |
| 设置页面/字段 | 由 Core 设置 schema 聚合；v1 不允许插件注入前端 HTML | 仅新增设置字段，旧 UI 不变 | 未来；v1 可先不提供 UI 配置项 |
| 前端 widget/UI | 预留 `frontend` manifest（脚本/样式/入口），**v1 不加载** | Phase 6 单独设计；仍受 `PojiCore`/widget registry 约束 | 后续 phase |

> 说明：`advanced` 的积木类型/执行器可作为 **内部扩展点**（`BlockTypeRegistry`）先实现，v1 不向外部插件开放任意新积木，避免权限/UI 同步复杂度；未来再以 manifest 声明开放。

### 4.6 生命周期与错误处理
1. `discover`：读取 manifest → schema/ID/版本/重复检查。
2. `resolve`：按 `requires` 拓扑排序；环/缺失 → 启动失败（清晰错误）。
3. `validate`：`contributes` 与实际注册一致性、权限合法、路由/动作冲突预检。
4. `setup`：按顺序调用；任何异常回滚已 setup 插件（逆序 teardown）并中止或禁用（可配置）；错误写本地日志（脱敏）。
5. `ready`：HTTP 开始接受请求；Core 校验关键不变量（armor 置底、路由完整）。
6. `shutdown`：先停止接收请求，逆序 teardown（SSH/TV/radio/媒体/定时器/文件句柄）；超时兜底。
- **插件降级**：单个插件 setup 失败不应让整个应用静默半可用；默认启动失败并给出插件名/错误（本地工具场景）；开发模式可 `--disable-plugin`。
- **版本升级**：`api_version` 主版本不匹配拒绝；次版本向后兼容；插件自己数据迁移由插件负责，Core 不自动改旧数据。

### 4.7 数据所有权与兼容
- 旧数据（角色、会话、故事、设置、known hosts、目录）归 Core；插件通过 Core 服务读写，不得直接改 legacy 文件；迁移期由内置插件适配器调用现有函数。
- 新数据：`data/plugins/<id>/...`（默认 gitignored 运行时）；不得写 `data/characters` 等其他位置；需要引用 legacy 素材时只读。
- 插件设置：`settings.plugins.<id>`；密钥路径加入 `SECRET_PATHS` 并掩码；未知键保留。
- 插件版本/数据 schema：`data/plugins/<id>/schema.json` 可选；升级备份；核心不感知。
- 与现有用户兼容：不迁移、不重命名、不删除字段；若插件替换内置功能，必须读取原格式并保持行为（双实现窗口 + 对比测试）。

### 4.8 内置插件映射（迁移目标）

| 插件 id | 吸收的现有职责 | 初始权限（示例） | 备注 |
|---|---|---|---|
| `characters` | 角色 CRUD/归一化/导入导出/素材 | `storage:legacy`, `filesystem:assets`（经理） | 素材路径/角色包校验 |
| `memory` | sessions/stories/历史/记忆模式 | `storage:legacy` | SessionRecorder |
| `director` | `direct_character_emotion`、表情/场景导演 | `llm:prompt`, `llm:call` | 独立 LLM 调用；可关闭 |
| `advanced` | 积木 editor/runtime/事件/状态/UI actions | `storage:legacy`, `llm:prompt`, `tools:*`（按现有） | 内部 BlockTypeRegistry |
| `local_tools` | 文件/桌面/OCR/本地浏览器点击 | `filesystem:root`, `process:desktop`, `tools:local` | 严格 PermissionPolicy |
| `assist` | 图片搜索/爬取/下载 | `network:outbound`, `filesystem:assets` | 独立于 local tools |
| `location` | 地理/天气/附近/地图图 | `network:outbound`, `settings:own` | provider 适配器 |
| `media` | audio/video/browser widget | `network:outbound`, `filesystem:assets` | iframe sandbox 改造 |
| `clock` / `tictactoe` | 闹钟/井字棋 | 无/`llm:prompt` | tictactoe 复用 orchestrator |
| `midi` / `tv` / `radio` / `ssh` | 各自 widget + 后端代理/会话 | 见 manifest；SSH 另需 `process`? 不需要，需 `network:outbound` + `secrets:own`? 凭据来自表单 | SSH 凭据不入存储 |
| `discovery` | 搜索/生图/图片源（可拆 `search`/`imagegen`） | `network:outbound`, `settings:own` | provider 链集中化 |
| `filters` | 滤镜资产/沙箱/契约（前端） | 前端能力，后端只读资产 | 前端沙箱单独阶段 |
| `armor` | **不迁移为普通插件**；Core 提示词策略 | — | 保证置底/默认开启/标签不变 |

## 5. 前端目标架构（不改变 UI）

### 5.1 模块边界
```text
static/js/core/api.js       统一 fetch：超时/取消/错误/JSON 适配，兼容现有 api()
static/js/core/dom.js       $/$$/escapeHtml/toast/modal/focus（不改 DOM 结构与样式）
static/js/core/storage.js   localStorage 封装（保留现有 12 个键；配额/失败提示）
static/js/core/store.js     轻量状态切片 + 订阅（替代散落全局变量；可保留 state 兼容别名）
static/js/core/events.js    轻量事件/hook（不引入框架）
static/js/core/format.js    时间/媒体/数字/文本工具
static/js/features/*        各功能控制器（chat、characters、advanced、location、media、filters、midi、tv、radio、ssh）
static/js/widgets/registry.js  组件注册：{id, element, init, refresh, stop, getState, applyAction}
static/js/widgets/legacy.js    现有 app.js 内 audio/video/browser/ttt/assist 的适配
static/js/poji-core.js      组装 PojiCore 并暴露 window.PojiCore（兼容层）
```
- **脚本形态**：继续 classic scripts/IIFE，保持 `index.html` 加载顺序兼容；不引入 bundler。`app.js` 在过渡期保留为聚合入口，逐步减薄；现有 `window.Poji*`、顶层函数名、DOM ID、`data-*`、CSS 类/变量、localStorage 键全部保留为兼容契约。
- **Widget Registry**：app.js 的 9 处硬编码改为注册表查询；每个 widget 声明 `{id, open, close, refresh, getState, applyAction, init}`；现有 `PojiMidi/Tv/Radio/Ssh` 模块通过适配器注册；audio/video/browser/ttt/assist 抽成内置适配器。DOM 骨架与样式不动。
- **请求/保存**：统一请求层（超时、AbortController、stale token、pending 队列）；`PojiStore` 管理 `state`，角色编辑 dirty tracking + 串行保存队列；消除整包覆盖丢数据。前端 phase 先加“保存队列/请求取消”，不改 UI 交互。
- **提示词上下文**：`buildChatPayload()` 单一构造器，统一 chat/vision/touch/proactive/tictactoe 的 history、widget_state、位置/天气、双角色上下文；widget 模块只提供 `getState`，不再各自拼 payload。
- **媒体**：`MediaSession` 统一 open/close/suspend/resume；`closeWidget` 统一 stop；iframe 经 sandbox/独立 origin 策略；自动播放错误统一提示（可保留现有 toast/覆盖层样式）。
- **滤镜**：引擎与 UI 分离；overlay 层 schema 由 `FilterRegistry` 管理并校验 CSS/DOM 一致性（修复 `.fx-vignette`）；自定义代码放入 sandbox/隔离执行环境（Phase 6 安全改造，保持合法旧滤镜 API 兼容模式）。
- **无 UI 变化验收**：DOM 结构、ID、文案、交互流程、截图不变；仅内部模块边界/事件绑定方式变化。

### 5.2 前端依赖规则
- `core/*` 不依赖任何 `features/*`/`widgets/*`。
- `features/*` 只依赖 `core/*` 与自身模块；跨功能协作通过 `PojiCore` 事件/服务或 app 提供的公开意图（如 `openWidget`），不直接读写其他功能内部变量/DOM（迁移逐步收紧）。
- widget 模块只通过注册表/`PojiCore` 与 app 交互；保留 `window.Poji*` 作为兼容 facade，直到 Phase 7 视情况弃用。
- 所有 `localStorage` 写入走 `storage` 层，键名不变；过滤器/角色/MIDI 旧数据可读。

## 6. 安全架构（与插件化的关系）

**发布/插件启用前的阻断项（P0/P1）**：
1. **S-01**：仿浏览器/audio/video iframe 加 sandbox/独立 origin；`browser-fetch` 不再把远程脚本执行在应用同源。
2. **S-03**：统一 `OutboundPolicy`（DNS 解析 + 重定向逐跳 + 私网/保留段 + 端口/大小/超时）；移除代理 `ACAO:*` 或改为来源白名单。
3. **S-04**：`HostGuard` + Origin/CSRF + 默认 loopback；非 loopback 需显式 token/警告；`POJI_HOST` 文档化。
4. **S-05**：`SecretRedactor` 全持久化/模型上下文链路（title、advanced.state、导出、日志、历史）；自动信任默认评审。
5. **S-02**：自定义滤镜/角色包/素材进入受信边界（沙箱或明确“受信模式”）；插件权限模型不允许绕过。
6. **S-06/S-09**：工具权限/风险声明 + `PermissionPolicy`；保留现有默认体验，但把策略集中，未来可加确认。

**插件信任模型（v1）**：内置插件 = 受信代码；外部/开发插件默认关闭、显式目录、权限声明、无市场/下载。插件不是安全沙箱；在文档、启动日志、UI（未来）明确。不能把“权限声明”当安全边界来宣传。

## 7. 核心不变量（重构全过程必须保持）

1. `python app.py` / `start.bat` 可启动；`/api/health` 正常；默认只监听 `127.0.0.1:8765`。
2. 49 个方法-路由分支保持（可内部迁移，不可缺失/改语义）；响应字段向后兼容；新增字段可选。
3. 数据格式与路径不变：设置 10 节/6 密钥路径、角色/会话/故事/积木/滤镜/目录/角色包/known hosts；旧数据无需迁移即可读；未知字段保留。
4. 提示词顺序与 armor 置底不变；5 个聊天入口都注入；`MAX_PROMPT_RULES_CHARS=30000`、`{name}`、默认开启/标签语义不变。
5. 前端：脚本加载顺序、`window.Poji*`/顶层函数、DOM ID、`data-*`、CSS 类/变量、localStorage 12 键、角色包/滤镜格式不变；UI 视觉/交互不变。
6. 动作/工具语义：最多 5 项、显式覆盖模型、`character_widget_control`、SSH 凭据当前消息过滤、`filter_ssh_action_credentials`、脱敏不退化。
7. 安全不退化：SSH 主机密钥固定/不匹配中止、凭据不入状态/日志/系统提示块、本地工具路径根约束。
8. 无新框架、无强制依赖（可选依赖保持可选）；无遥测；不提交密钥/私人会话/用户素材。

## 8. 开放决策（需在对应 Phase 前确认）

| # | 决策 | 建议 | 影响阶段 |
|---|---|---|---|
| D1 | 插件 v1 是否允许第三方本地插件目录 | 先只内置；外部目录仅开发开关，默认关闭 | Phase 5 |
| D2 | 前端 UI 插件是否进入 v1 | 不进；先 widget registry + 内置适配；外部前端 UI 放到 Phase 6+ 独立安全设计 | Phase 5/6 |
| D3 | iframe 隔离方案 | 独立 origin/端口或严格 sandbox（不含 allow-same-origin）+ 受控 postMessage | Phase 4/6 |
| D4 | 自定义滤镜是否默认 sandbox | 默认受限；显式“可信滤镜”模式保留旧行为；需用户选择迁移 | Phase 6 |
| D5 | SSH 自动信任默认值 | 默认关闭或首次显式确认；兼容性评审与 UI 提示 | Phase 2/4 |
| D6 | `allow_any_path` 默认值 | 保持默认以兼容；新安装可提示收紧；不静默改变 | Phase 2 |
| D7 | armor 是否永远留在 Core | 是；不作为普通插件；如需可替换策略，走 Core 配置而非插件注册 | Phase 3 |
| D8 | 插件数据目录与备份 | `data/plugins/<id>/` + 插件自管；Core 提供备份/删除入口 | Phase 5 |
| D9 | 发布版本策略 | 下一次功能发布建议 v0.2.0；本审计 docs 随分支/PR 不触发 release | Phase 0/7 |
| D10 | 兼容 facade 保留期限 | 至少 2 个次版本/一个发布周期；`app.py` facade 长期保留轻量导出 | Phase 7 |
