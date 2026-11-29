# Content Automation MCP

Web scraping, table extraction, and RSS parsing for Claude Desktop.

## Features

- Extract article text from a URL
- Extract all links
- Extract HTML tables
- Parse RSS feeds

## Env vars

- `API_KEY` (required for all POST endpoints via `X-API-Key` header)
- `API_KEYS` (optional comma-separated active keys for overlap rotation)
- `REVOKED_API_KEYS` (optional comma-separated revoked key denylist)
- `ALLOWED_ORIGINS` (comma-separated, default: `http://localhost,http://127.0.0.1`)
- `RATE_LIMIT_REQUESTS` (default: `60`)
- `RATE_LIMIT_WINDOW_SECONDS` (default: `60`)
- `REDIS_URL` (optional shared limiter backend; falls back to in-memory if unavailable)
- `LOG_LEVEL` (default: `INFO`)
- `LOG_HEALTH_REQUESTS` (`true`/`false`, default: `false`)
- `SERVICE_NAME` (optional service label in logs)
- `PORT` (default 8103)

All responses include `X-Request-ID` for request tracing.
Sensitive auth/token values are redacted in structured request logs.

## Run

```bash
docker build -t content-mcp-showcase .
docker run --env-file .env -p 8103:8103 content-mcp-showcase
```

## Outbound fetch policy

`/rss/parse`, `/scrape/*` and the matching MCP tools fetch through one component, `safe_fetch.py`:

- http/https only; no embedded credentials.
- Every hop (including each redirect, max 5) is resolved and rejected if any address is private, loopback, link-local, multicast, reserved, unspecified, shared (100.64/10), metadata, or an IPv4-mapped/6to4/Teredo/NAT64 form of one. The TCP connection goes to the vetted IP, so a later DNS answer cannot change the destination; TLS still verifies the original hostname.
- 15 s total deadline, 2 MiB response cap, no proxy or credentials sent. Bytes are fetched first and then handed to the parser; feed entries are capped at 100.
- Deployments that must reach a private feed host need an explicit code change; there is no allowlist switch.
