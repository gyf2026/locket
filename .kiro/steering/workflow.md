# 工作方式

1. 遵循当前工作区开发指引和用户任务。查阅[当前能力](../../docs/CAPABILITIES.zh-CN.md)、[架构](../../docs/ARCHITECTURE.md)与[接口契约](../../docs/API_CONTRACT.md)。版本日志只说明当时的变更。设备说明限对应板型。
2. 改动前核对调用方、权限、配置和数据迁移影响。以代码和测试验证行为。新增入口要检查未授权、停用、撤权、失败恢复和缺少可选运行库的情况。
3. 按改动选择下方验证命令。仅把已实现且验证过的行为写入公开说明，保持中英文、接口和隐私说明一致。
4. 按用户授权处理提交、发布和用户级配置。测试使用隔离数据，保留现有工作区改动。

接手时核对当前用户指令、分支、未提交修改和测试结果。同一条件下用户明确更改要求时沿用较新的表述，保留未变部分。区分用户原话、助手概括与推测。交接写清纠正原因、失败条件、已测范围、未测路径和下一步。只有用户明确认可才能记录验收。历史指令不延续操作授权。

优先复用共用模块，用能复现问题的最小用例验证改动。更新受影响的入口、示例和双语说明，移除失效引用。

## 开发验证

- 在隔离环境的 `server/` 执行 `uv sync --locked --group dev` 和 `uv run --no-sync pytest -q`。默认排除慢测。交接改动可先跑 `uv run --no-sync pytest -q tests/test_handoff_transports.py tests/test_context_eval.py tests/test_mcp_dynamic_policy.py tests/test_evidence_graph.py`。协议回归与真实客户端验证分开记录。
- 在 `web-ui/` 执行 `npm ci`、`npm run typecheck`、`npm test`、`npm run build`。保持中英文词条一致。桌面录音客户端独立构建。
- 用独立数据目录验证升级与恢复。检查 HTTP 和 stdio 在切换项目、撤权后的可见范围。模型探测避免下载权重。凭据和用户原文不得写入测试或日志。
- 仓库包含快速测试及文档核对钩子。接入 Kiro 见[MCP 配置](../../README.md#connect-an-agent-mcp)。

## 持续集成与发版

[日常检查](../../.github/workflows/test.yml)按 PR 或 main 推送涉及的文件选择任务。多类改动合并检查范围。

| 改动 | 自动检查 |
| --- | --- |
| 仅说明文档 | 核对中英文 README 的安装命令 |
| 网页源码或后端内置网页 | 前端测试、类型检查、构建，再验证生成页面和 API 契约。松鼠图标变更同时检查客户端 |
| 桌面客户端代码、测试、打包资源、LICENSE 或 NOTICE | Linux、macOS、Windows 测试，Windows 另测 Electron 更新。install-recorder.* 和随客户端分发的 install.sh、install.ps1 同时触发后端检查。仅改 desktop/README.md 跳过客户端测试 |
| 常规后端 | Linux 跑默认套件，macOS 和 Windows 验证接入、自启动、客户端发现、配置、安装、网络、运行时与更新 |
| 后端核心模块、录音接口、依赖、工作流或未知路径 | 三平台默认后端套件和网页检查。仅同时涉及桌面端或其共用文件时追加桌面测试 |
| 无法比较的提交、夜间和手动检查 | 完整矩阵 |

每天北京时间 03:17 定时运行完整矩阵，也可在 Actions 手动运行 test。默认套件沿用 pytest 配置，排除 slow。排查耗时先看 pytest 日志最慢的 15 项。管理接口测试通过注入固定地址隔离运行机的局域网探测，网络专项测试模拟路由和解析失败。

获当次授权后，先确认 main 对应提交检查通过，再推送版本标签。[发布流程](../../.github/workflows/release.yml)按标签指向的提交打包。只复用同一提交成功的 main 推送中实际通过的 Linux 后端测试、网页类型检查和三平台客户端单测。任务跳过、结果缺失或查询失败时，发布流程补跑对应检查。网页仍重新构建。联合发布保留 macOS 签名与更新验证、Windows 解压与安装卸载验证、归档及校验和。仅后端发布沿用附注标签中的 `Release-Target: backend`。未指定发布范围时，以标签对应提交的 desktop/package.json 为准。桌面版本与标签一致时联合发布。版本不同时，核对桌面版本对应标签以来的客户端和随包资源，未变化则仅发布后端。存在变化或基线无法核实时停止，需核对目标与版本。可在 server 运行 `uv run --no-sync pytest -q tests/test_workflow_scope.py` 验证选择规则。
