# Development with Kiro

Open the repository root. The [code map](../.kiro/steering/structure.md) and [technical notes](../.kiro/steering/tech.md) describe the service and its clients. Check [current behavior](CAPABILITIES.zh-CN.md), [API contracts](API_CONTRACT.md) and the relevant tests before changing an integration.

## Local verification

Use a development checkout with an isolated environment. The development dependency group includes optional runtimes for tests.

```sh
cd server
uv sync --locked --group dev
uv run --no-sync pytest -q
```

The default suite excludes slow model and load tests. Run specific suites for the areas you change. Keep credentials and production databases out of test fixtures.

For console changes, run these commands from the repository root in a separate shell.

```sh
cd web-ui
npm ci
npm run typecheck
npm test
npm run build
```

The repository includes hooks for quick server tests and documentation review. The older memory-hub task list is retired. To use Kiro as an MCP client, follow the [connection guide](../README.md#connect-an-agent-mcp) and check the permissions on that connection.
