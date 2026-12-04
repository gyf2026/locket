# 工作方式

- 先读 `docs/HANDOFF.md` 了解当前状态和约定(本地交接文档,不提交到仓库;没有就跳过)。
- 按 `.kiro/specs/memory-hub/tasks.md` 的顺序开发。完成一项就勾选一项。
- 先写测试,再写实现。运行 `cd server && uv run pytest`,通过后才算完成。
- 设计有改动时,先改 `design.md` 或 `requirements.md`,再改代码。
- 每完成一个任务做一次本地 git 提交,提交信息用中文简述做了什么。
- 不推送远程、不公开仓库、不改用户级 MCP 配置。这些先问用户。
- 与用户沟通用中文,简短直接。
