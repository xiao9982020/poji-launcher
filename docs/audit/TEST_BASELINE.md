# 测试与重构基线

> 快照：`main` @ `8e75f75`（2026-12-20）；审计分支：`audit/poji-core`；基线运行日期：2026-12-21。
> 配套：[审计报告](ARCHITECTURE_AUDIT.md) · [兼容性与验收](COMPATIBILITY_ACCEPTANCE.md) · [迁移路线图](MIGRATION_ROADMAP.md)。

## 1. 环境

| 项 | 值 |
|---|---|
| OS | Windows（本机审计环境） |
| Python | 3.12.9（项目便携运行时 `runtime/python/python.exe`） |
| Node | v22.11.0（仅用于 `node --check`） |
| 基线提交 | `8e75f75`（main）；审计文档/测试位于 `audit/poji-core` 分支 |
| 可选依赖 | `paramiko` 5.1.0 已安装于本机运行时；测试不要求真实 SSH/网络；`pyautogui`/`pyperclip`/`rapidocr_onnxruntime` 不参与基线 |
| 用户数据 | 工作树含一处未提交的用户对 `data/characters/xiaoyi.json` 的修改；不属于本次审计、未提交；基线不依赖该修改（测试只断言结构/示例字段） |
| CI | 8e75f75 的 GitHub Actions（ubuntu + Python 3.11）成功：<https://github.com/xiao9982020/poji-launcher/actions/runs/50652792581>；本审计分支仅本地保存、未推送，CI 未运行（推送/提 PR 后需补跑） |

**临时目录说明**：原测试中有 2 处使用 `tempfile.TemporaryDirectory()`（known hosts 往返、session 打码）。在受限的 DSH workspace-write 沙箱中 `%TEMP%` 可能不可写，曾出现 70 pass / 2 error；在正常本机/CI（可写临时目录）运行时为 72/72。基线脚本应在正常可写临时目录的环境运行（本机直接运行/CI 即可）。

## 2. 一键基线

```bash
# 在项目根目录
python scripts/verify_baseline.py
# 可选：输出 JSON 报告（不要提交包含本机路径的报告）
python scripts/verify_baseline.py --json baseline.json
```

脚本只读仓库并运行现有测试；不调用外部网络服务、不写用户 `data/`（测试使用临时目录/默认设置）、不修改代码。
它会检查：Python 语法、7 个前端脚本 `node --check`、`unittest discover`、API 路由数量、widget/风格/音色与目录数量、设置节/密钥路径、`.gitignore`、git 追踪文件卫生、`.tmp`、`settings.example` 密钥空值与个人绝对路径警告。

**本次运行结果**（2026-12-21）：

```text
Poji baseline | 2026-12-21T16:56:28+08:00
repo=.../poji-launcher branch=audit/poji-core commit=8e75f75 python=3.12.9 node=v22.11.0
[PASS] python syntax (app.py, image_crawler.py)
[PASS] node --check (7 frontend scripts)
[PASS] unittest discover -s tests (87 tests)
[PASS] API inventory — GET=21 POST=27 DELETE=1
[PASS] widget/action catalog — widgets=10 styles=13 presets=27
[PASS] TV/radio catalogs — tv=30 radio=18 countries=60 tags=27
[PASS] default settings sections
[PASS] secret paths
[PASS] gitignore guards
[PASS] no private/runtime files tracked
[PASS] no .tmp files tracked
[PASS] settings.example secret fields are empty
[WARN] settings.example.json has personal absolute path(s): 1
baseline: 12/12 checks passed; tests=87; warnings=1
```

> 警告为审计发现（`data/settings.example.json` 的 `local_tools.root` 含作者绝对路径）；不在本审计分支直接修改用户文档/示例，列入 Phase 1 清理项。基线以 0 退出（警告不阻断）。

## 3. 测试清单

### 3.1 原测试（72 项）

| 文件 | 数量 | 覆盖 | 隔离/限制 |
|---|---|---|---|
| `tests/test_core.py` | 11 | 场景/画图请求解析；`imagegen_endpoint` 归一化；高级积木变量/循环/条件/停止/侦测/加载事件；示例角色加载、advanced 默认值、脏条件清洗 | 导入 `app`；部分使用真实 `load_settings()`；无网络/时钟冻结；未覆盖积木动作副作用 |
| `tests/test_armor.py` | 11 | 默认开启/内置内核/`{name}`/顺序/关闭/自定义/长度/自定义规则标签/`public_settings`/长回复；3 个示例角色与素材；本地 HTTP `/api/chat` + 假模型集成 | 多数 mock `load_settings`/`chat_completion`/`append_story`；`save_history=False`；仅 chat 集成，未测 vision/touch/proactive/tictactoe |
| `tests/test_widgets.py` | 50 | MIDI 指令/归一化；TV 目录/点台/代理/清单重写/私网字面量；widget prompt/merge/白名单；Radio 目录/解析/回退；SSH 后端单元/推断/凭据/脱敏/提示词 | 部分 `setUp` 读真实 `load_settings()`；SSH 不真实连接；代理不真实转发；2 处临时目录；`_SSH_*`/缓存/`SESSION_DIR` 有模块级顺序耦合 |

### 3.2 本审计新增：`tests/test_architecture_baseline.py`（15 项）

| 类 | 测试 | 锁定的不变量 |
|---|---|---|
| `RouteInventoryTests` | 3 | `do_GET` 21 / `do_POST` 27 / `do_DELETE` 1 的**精确字面路由集合**（新增/删除路由必须更新基线） |
| `FrontendContractTests` | 2 | 脚本加载顺序（app→advanced→filters→hls→midi→tv→radio→ssh）；关键 DOM ID；`window.Poji*` 钩子；12 个 localStorage 键 |
| `SettingsContractTests` | 2 | 10 个顶层 section + 6 个密钥路径；示例顶层键/密钥空值；`public_settings` 掩码 + `_keys_set`；`save_settings_from_client` 空值保留旧密钥 + 深合并（临时 `SETTINGS_FILE`，不读真实数据） |
| `CharacterAndPromptContractTests` | 3 | 3 个示例角色必需结构/素材存在；旧卡归一化（无 outfits/advanced）；提示词段落顺序、自定义规则、环境、extra_context、armor 置底、关闭 armor |
| `CatalogAndWidgetContractTests` | 2 | 10 widget；13 风格/27 音色；TV 30/24；Radio 18/60/27；18 积木/3 事件/8 条件/160 步 |
| `StorageAndToolSecurityContractTests` | 3 | session/story 消息脱敏（临时目录）；`local_tool_path` 根目录守卫/`allow_any_path`；`.gitignore` 私有/运行期规则 |

**合计：87 项 = 72 原有 + 15 新增**；本次运行 `Ran 87 tests ... OK`。

### 3.3 尚未覆盖（Phase 1–6 补）

- `/api/state`、`/api/settings` 密钥回显/保留（除新测试的纯函数级）、`/api/status`、角色 CRUD/导出/导入、`/api/session/save|delete`、`/api/history/clear` 的 HTTP 契约。
- 角色包 round-trip（带/不带 assets、恶意包、原角色不被覆盖）。
- `/api/chat` 的 vision/touch/proactive/tictactoe 字段与 armor 注入（现有仅 chat 集成）。
- 高级积木动作副作用（open_web/screenshot/nearby/weather/say/wait）与开关门禁。
- TV/radio 代理真实转发、DNS 解析/重定向/私网、`_stream_radio`、SSRF 绕过。
- SSH 真实连接/密钥/超时/输出上限/主机密钥不匹配/关闭清理（本审计另用本地假 SSH 服务人工验证过角色登录与命令，但未纳入自动化测试）。
- 前端自动化（角色保存/切换、双角色、滤镜/overlay、widget 生命周期、localStorage 旧数据、XSS/iframe/沙箱）。
- 并发：多入口保存角色/会话、proactive 与 chat、整包保存竞态。
- 历史 SSH 凭据清理（title/advanced.state/导出）；已知问题，Phase 1B 修复并测试。
- 文档/版本/依赖/许可检查（基线脚本仅做部分卫生/个人路径警告）。

## 4. 基线已知问题与解释

1. **测试读取真实 `data/settings.json`**：`tests/test_core.py`、`test_widgets.py` 多个 `setUp` 调 `app.load_settings()`；用户改过设置后测试可能变化。新基线测试使用 `DEFAULT_SETTINGS` 副本/临时文件；Phase 2 统一隔离，不要把用户设置带入 CI。
2. **沙箱临时目录**：见 §1；在正常环境/CI 通过。若在受限沙箱运行，先确保 `%TEMP%` 可写；不要把 2 个临时目录错误当成代码失败。
3. **可选依赖**：`paramiko` 未安装时 SSH 相关真实能力不可用；当前 87 项测试不依赖实际 paramiko/SSH，所以 CI 无需安装（README 已说明运行 SSH 时需 `pip install -r requirements.txt`）。
4. **`data/characters/xiaoyi.json` 本地修改**：存在于工作树（用户个人修改），未提交、未在本审计修改；基线在 main/CI 上以仓库版本运行。
5. **网络/直播/AI 服务**：基线不访问外网、不调用模型/生图/电台/TV；这些的可用性/超时不在当前自动化覆盖内，需人工回归与后续假服务/契约测试。

## 5. 重构期间如何保持基线

- 每个 PR 先跑 `verify_baseline.py`；阶段新测试加入后更新本文档计数与脚本检查（例如新路由/目录变化必须同步更新基线测试——这本身就是变更评审信号）。
- 不在重构 PR 中顺手改数据格式/提示词顺序/动作短语；如需修改，先更新契约测试并单独说明。
- 新测试遵循：临时目录（`TemporaryDirectory` 或仓库内安全临时路径）、`DEFAULT_SETTINGS`/`settings.example` 副本、假 HTTP/假模型/本地假 SSH、不读真实用户数据、不打印密钥、不依赖时间/网络。
- 每阶段结束跑一次全量基线并把输出摘要记入 PR；Phase 7 发布前再跑一次并执行 [兼容性验收清单](COMPATIBILITY_ACCEPTANCE.md#54-发布前检查清单建议脚本化)。
