# GitHub MCP Safe showcase service

This service exposes rate-limited GitHub issue reads and issue creation over the kit's authenticated MCP endpoint (`/mcp`, port 8105). Its API client follows the read/write token split and repository policy used by the standalone `github-mcp-safe` package.

## Access policy

- `GITHUB_TOKEN` is required for GitHub requests and is used for reads only. For a fine-grained token, grant `Issues: read` on only the approved repositories.
- Issue creation is disabled unless `GITHUB_WRITES_ENABLED=true`, `GITHUB_WRITE_TOKEN` is set to a credential different from `GITHUB_TOKEN`, and the target is listed in `GITHUB_ALLOWED_REPOS`. For a fine-grained write token, grant `Issues: write` only on those repositories.
- `GITHUB_ALLOWED_REPOS` is a comma-separated list controlled by the repository owner. When configured, it limits both reads and writes. Writes always require a non-empty list.
- API requests use `GITHUB_API_URL` (default `https://api.github.com`) over HTTPS. The client constructs requests under that configured origin and does not follow redirects.
- Never commit `.env` or put a token in a prompt, tool argument, log, or issue body.

## Local deployment example

From the repository root, copy `showcase-servers/github-mcp-safe/.env.example` to `.env`. Set a random `API_KEY` for MCP authentication, a read-only `GITHUB_TOKEN`, leave writes disabled, and set `GITHUB_ALLOWED_REPOS` to the repositories the owner approves. Then start only this service:

```sh
docker compose up -d --build github-mcp-safe
```

The root Compose file binds port 8105 to loopback. A reverse proxy can expose it using the existing MCP authentication and host/origin configuration. Do not change the bind address or proxy route without separately reviewing the exposure and authentication controls.

To grant issue-creation access, the owner must explicitly enable writes, issue a separate least-privilege write token, and keep the repository list limited to approved repositories. No write token or write grant is needed for read-only operation.

The test suite uses synthetic credentials and mocked HTTP destinations. Tests do not call GitHub or any external destination.
