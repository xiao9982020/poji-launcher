# Poji Core 架构审计（2026-12-21）

整合后的 R02 交付和复测结果见 [R02 后端模块化验收](R02_ACCEPTANCE.md)。

本地提醒、Poji Core 协议和故障注入结果见 [R03 Poji Core 交付与验证](R03_ACCEPTANCE.md)。

官方插件接入、管理与降级验证见 [R04 官方插件交付与验证](R04_ACCEPTANCE.md)。

> 本目录是 **架构审计与重构准备** 交付物，不包含功能改造。审计快照：`main` @ `8e75f75`；所有新增文件位于本地 `audit/poji-core` 分支（提交见 `git log`），**未修改 main 分支、未改 UI、未改数据格式、未引入新框架**。按用户要求当前仅本地保存、未推送 GitHub；推送/提 PR 后需补跑远端 CI。

## 交付物

| 文档 | 内容 |
|---|---|
| [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md) | 审计报告：范围/方法、现状、发现（安全/架构/文档/测试）、依赖与耦合分析、扩展瓶颈、结论 |
| [INVENTORY.md](INVENTORY.md) | 现状清单：代码规模、功能清单、49 个 API 分支、数据结构、模块依赖图、关键运行流程 |
| [POJI_CORE.md](POJI_CORE.md) | 目标架构：分层与依赖规则、Core 契约、**最小插件接口（manifest / Plugin / PluginContext / 权限 / 生命周期）**、前端边界、安全前提 |
| [MIGRATION_ROADMAP.md](MIGRATION_ROADMAP.md) | 分阶段迁移（Phase 0–7）：目标、范围、门禁、回滚、风险与首批 PR 序列 |
| [COMPATIBILITY_ACCEPTANCE.md](COMPATIBILITY_ACCEPTANCE.md) | 兼容性矩阵、旧数据/API/UI/提示词契约、弃用策略、验收标准、发布清单、发现关闭矩阵 |
| [TEST_BASELINE.md](TEST_BASELINE.md) | 测试基线：环境、命令、72+15=87 项测试、基线脚本结果、覆盖缺口与复现注意事项 |

配套代码（仅测试/脚本，不改变运行功能）：
- `tests/test_architecture_baseline.py`（新增 15 项不变量测试）
- `scripts/verify_baseline.py`（可重复基线：测试 + 语法 + 清单 + 数据卫生）

## 一句话结论

功能与本地数据是完整的，但**当前不适合直接开放插件生态**：先补信任边界（同源 iframe、自定义滤镜、TV/电台代理 SSRF/DNS、HTTP Host/Origin/CSRF、SSH 凭据落盘链路），再按“叶子工具 → 仓储 → 提示词/动作/工具注册表 → 编排 → 插件宿主 → 前端内聚”渐进拆分。所有阶段保持旧 API、旧数据、旧 UI、旧角色/会话/积木/滤镜/导演/本地工具可用，且每个 PR 可独立回滚。

## 关键发现（Top 6）

1. **S-01 Critical**：仿浏览器 `iframe` 无 `sandbox`，远程网页与应用同源，可访问本地 API/localStorage（`static/index.html:556`、`app.py:3762-3797`）。
2. **S-02 High**：自定义滤镜通过 `new Function`/`innerHTML`/`<style>` 在页面同源执行任意代码（`static/js/filters.js:195,201,318-328`）。
3. **S-03 High**：TV/电台/图片代理只检查字面 IP、不做 DNS 解析/重定向逐跳复检；`/api/tv/proxy` 带 `ACAO:*`（`app.py:1135-1149,1175,6059,6266`）。
4. **S-04 High**：无 Host/Origin/CSRF 校验；`POJI_HOST` 可绑定非 loopback 且无认证（`app.py:7337`）。
5. **S-05 High**：SSH 凭据虽不进小部件状态，但会话 `title`、积木 `advanced.state`、角色导出/历史重发仍可能带出（`app.py:5971-5978,5540-5558,5769-5785,5932-5935,7269`）。
6. **A-01/A-02/A-03 High**：`app.py` 7,354 行单文件 + 模块全局状态；新 widget 约改 9 处；`handle_chat` 约 400 行混编排，5 个入口重复提示词/导演/动作逻辑。

完整清单与证据见 [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md)。

## 复现基线

```bash
cd poji-launcher
python scripts/verify_baseline.py
# 本次结果：12/12 检查通过；87 tests；1 条警告（settings.example.json 个人绝对路径）
```

环境与临时目录说明见 [TEST_BASELINE.md](TEST_BASELINE.md)。

## 明确不做（本阶段）

- 插件市场/在线安装/签名、新 UI、前端框架或构建链、数据库、云同步；
- 大规模功能改造、数据迁移、直接修改 main；
- 上传密钥、私人会话、用户素材或含个人路径的示例；
- 提前实现插件市场或复杂新功能。

## 建议的下一步

1. 评审本分支与 [迁移路线图](MIGRATION_ROADMAP.md) 的 Phase 0/1 范围。
2. 合并本审计 PR（仅 docs/tests/script）。
3. 从 **PR-1：`poji/core` 骨架 + 叶子工具 + `app.py` facade** 开始；随后 **PR-2：凭据全链路脱敏**；再进入 Phase 2。
4. 在 Phase 4 安全硬化完成前，不开放外部插件；Phase 5 先只加载内置插件。

> 本审计分支不直接修改 `main`；合并需通过 PR 评审。
