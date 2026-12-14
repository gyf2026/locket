# 代码导览

服务端代码在 `server/src/locket_server/`，测试在 `server/tests/`。

| 要检查的行为 | 主要入口 |
|---|---|
| 服务组装、配置、组件选择 | `app.py`、`config.py`、`settings.py`、`features.py`、`cli.py` |
| HTTP 控制台与 MCP | `admin_api.py`、`admin.py`、`mcp_server.py`、`service.py` |
| 身份与授权 | `permissions.py`、`agent_access.py`、`input_access.py` |
| 材料、事实、证据与项目接续 | `context/`、`work_store.py` |
| 录音、转写、声纹 | `recording_api.py`、`sources.py`、`ingest.py`、`asr.py`、`speaker.py` |
| 设备接入与讲述 | `xiaozhi.py`、`narration.py`、`tts.py` |
| 整理、模型端点和检索 | `summarize.py`、`llm.py`、`model_routes.py`、`memory_search.py`、`embed.py` |
| 维度与推断 | `input_dimensions.py`、`dimension_inference.py` |
| 目录、元数据和任务 | `input_cli.py`、`inputs.py`、`input_worker.py`、`photo_time.py` |
| 存储、恢复与更新 | `store.py`、`foundation_schema.py`、`recovery.py`、`portable.py`、`updater.py` |

`web-ui/` 是控制台与浏览器录音页源码，构建产物由服务端 `web/` 提供。`desktop/` 是独立录音客户端，`firmware/` 包含特定设备资料，`skills/locket/` 是面向 MCP 客户端的使用指引。
