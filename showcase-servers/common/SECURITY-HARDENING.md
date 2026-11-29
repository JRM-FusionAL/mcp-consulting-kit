# Security Hardening Runbook

## API key lifecycle (SEC-02)

### Environment model

- `API_KEYS`: comma-separated active keys for zero-downtime rotation (example: `new-key,old-key`)
- `API_KEY`: legacy single-key fallback when `API_KEYS` is not set
- `REVOKED_API_KEYS`: comma-separated denylist of compromised/revoked keys

### Generate / rotate / revoke

1. Generate a new key in your secret manager.
2. Set `API_KEYS` to include both new and old keys (`new,old`).
3. Deploy and verify traffic succeeds with both keys during overlap.
4. Revoke old key by adding it to `REVOKED_API_KEYS`.
5. Remove old key from `API_KEYS` after all clients have switched.

A runtime revoke helper is available in the shared module: `revoke_api_key(app, api_key)`.

## Rate limiting with Redis (SEC-01)

### Redis environment model

- `REDIS_URL`: enables shared counters and TTL windows across instances.
- `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`: unchanged request/window controls.

### Degraded behavior

If Redis is unavailable, the limiter logs a warning and falls back to in-memory buckets.
This preserves endpoint behavior and status codes (`429` when limits are exceeded), while reducing cross-instance consistency until Redis recovers.

## Structured log redaction (SEC-05)

Observability middleware masks sensitive fields before serialization, including:

- `Authorization` / token-like headers
- `X-API-Key`
- Cookie and secret/password-like fields

Masked values are logged in redacted form and never emitted raw by the structured logger.

## CI vulnerability triage and waiver (SEC-08)

CI now runs dependency and image vulnerability scans.

- Failing threshold: high and critical vulnerabilities for container scan.
- Temporary waivers: add CVE IDs to `.trivyignore` with justification in SEC-TRACKER issue #11.
- Cleanup policy: remove waivers after package/image upgrade lands.

## Role-scoped MCP gateway aliases (T03)

Services may accept `API_READ_KEYS` and `API_WRITE_KEYS` in addition to the existing `API_KEYS`/`API_KEY` compatibility aliases. Read aliases authorize read operations only. Write aliases authorize write and read operations. Role-list intersections and read-only aliases repeated in the full-access legacy set are configuration errors. The REST and mounted MCP handlers must apply the same role check; unknown MCP `tools/call` names are denied until explicitly classified. Mixed JSON-RPC batches containing different roles are denied. The mounted MCP body reader authenticates before reading and caps bodies at 1 MiB and at 1,024 ASGI request events, counting actual chunk bytes. `API_KEY` and `API_KEYS` remain full access during overlap, so remove and revoke them to finish migration.

Receiver-first sequence: deploy receiver role enforcement, test the read alias against a write route and MCP write tool (both must be denied before dispatch), then add gateway read/write aliases and move callers. Retain legacy aliases only for a named, expiring overlap. Revoke at the receiver before removing temporary client compatibility; do not re-enable a revoked key during recovery. If cutover fails after revocation, issue a fresh scoped key or disable the route.

The Intelligence receiver classifies `intelligence_get_hot_topics`, `intelligence_find_business_leads`, `intelligence_get_trending_repos`, and `intelligence_daily_pulse` as reads. The first, third, and pulse tools use fixed public-source GET fetches; business leads uses curated static records; pulse only composes the other read tools. None sends mutations. Its HTTP fetcher follows public-source redirects and does not attach the MCP key to those outbound requests; outbound destination policy remains a separate egress concern.
