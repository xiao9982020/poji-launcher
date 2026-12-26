# R02 后端模块化验收

本阶段以角色导入修复版为发布基线，把 `old.zip` 的 R01 审计和 R02 草稿集成到 `refactor/r02-modular-foundation`。合并时保留了新包的聊天回复恢复、输出预算、聊天待办接入和大角色包导入。

## 模块边界

```mermaid
flowchart LR
    App["app.py · 启动、HTTP 和现有聊天编排"] --> API["ApiRoutes"]
    API --> Domain["角色、会话、设置服务"]
    Domain --> Storage["StorageProvider"]
    App --> Model["ModelGateway"]
    App --> Director["PerformanceDirector"]
    Director --> Model
    App --> Images["图像服务"]
    App --> Blocks["积木执行器"]
    Blocks --> Tools["本地工具服务"]
    Tools --> Registry["ToolRegistry"]
    Registry --> Permissions["PermissionManager"]
    Blocks --> Events["EventBus"]
    Model --> Events
    Director --> Events
    Registry --> Events
    Events --> Audit["AuditLog"]
```

角色导入的 JSON 请求大小和 HTTP 错误由入口处理，角色识别、素材保存及失败清理由 `CharacterService` 负责。模型传输、重试、截断续取和文本提取都由 `ModelGateway` 的默认 OpenAI 兼容传输处理。导演通过网关生成表现指令，实际动作仍由原有执行入口处理。本地工具服务使用同一个注册表实例。

## 兼容性

| 范围 | 验证结果 |
| --- | --- |
| HTTP | 21 个 GET 项（含首页）、28 个 POST 项、1 个 DELETE 项。与导入修复版逐项比较了路由集合，另外启动两版并比对 10 项常用响应。 |
| 角色包 | 仍导出 v1 `.poji.json`。旧包和普通角色 JSON 都能建立新角色。实际旧版导出的 19 件素材包与扩充后的 25.4 MB 样本都通过导入、读取素材和重新导出验证。 |
| 本地持久化 | 继续使用原有角色、会话、故事和设置的 JSON 或 Markdown 路径。旧角色的服装和积木仍在读取时补齐默认字段。新写入从本地存储服务落盘。 |
| 模型与设置 | 保留默认云端 API、旧设置和自定义提示词。用本机模型替身验证了完整聊天、输出扩容和截断恢复。 |
| 聊天待办 | 同源请求仍交给现有待办服务，缺少同源标记的请求会被拒绝。自动化测试替代了实际的 Electron 启动。 |
| 本地工具权限 | 采用 R02 的显式授权默认值，缺少 `local_tools.allow_any_path` 时按关闭处理。已有设置中显式保存的值继续生效。 |

## 复测

```console
python scripts/verify_baseline.py
```

Windows、Python 3.12 和 Node.js 环境下通过 12 项基线检查及 404 项 Python 测试。检查范围包括模块语法、前端脚本、角色包、设置、会话、积木、导演、图像回退、工具权限和待办路由。对 25 个入口及模块的导入依赖做了静态检查，未发现循环。

实机复测清单：

- 从 `start.bat` 启动，检查首页、角色工作台和双角色切换。
- 用本人配置的模型发起聊天，从角色库导入一个旧角色包，检查服装切换、表情和背景。
- 在已配置联网搜索的环境检查生图失败回退，随后在待办页检查桌面待办启动。
- 在已配置权限的本地目录检查普通文件读取和目录外拒绝。

本次实机浏览器、真实模型账号、Electron、桌面权限和实际联网回退未纳入验收结果。

## R03 接口交接

R03 可以从 `poji/core/events.py`、`model_gateway.py`、`storage.py`、`tools.py` 和 `permissions.py` 演进。当前事件总线用于进程内同步订阅，正式事件信封、持久化队列和去重由 R03 定义。当前模型传输已可注入，能力请求仍由 R03 补齐统一的调用协议、追踪和结果定义。现有角色与会话服务继续承担存量数据读写。
