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
