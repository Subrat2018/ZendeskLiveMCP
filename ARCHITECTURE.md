# Architecture

## Purpose

Zendesk Live MCP is a read-only Model Context Protocol server for generating
management reports from live Zendesk ticket data. Cursor or another MCP client
launches the server over standard input/output and invokes structured tools.

The application does not use the archived SQLite ticket database and does not
create, update, or delete Zendesk records.

## System Context

```text
Management user
      |
      v
Cursor / MCP client
      |
      | JSON-RPC over stdio
      v
Zendesk Live MCP
      |
      | HTTPS, API token authentication
      v
Zendesk Support API
```

## Main Components

### MCP server

`zendesk_mcp/server.py`

- Implements MCP initialization, tool discovery, and tool execution.
- Returns both text and structured JSON results.
- Exposes field discovery, dashboards, grouped reports, ticket search, and
  ticket detail tools.

### Zendesk client

`zendesk_mcp/zendesk_client.py`

- Authenticates using `email/token` and a Zendesk API token.
- Retries rate limits and transient server errors.
- Supports Search Count, Search API, Search Export, ticket details, comments,
  users, organizations, groups, and ticket-field metadata.
- Counts HTTP requests so reports expose their API cost.

### Field registry

`zendesk_mcp/fields.py`

- Discovers standard and custom Zendesk ticket fields.
- Maps human-readable field names to ticket properties or custom-field IDs.
- Resolves Zendesk dropdown tags to display labels.
- Resolves user, organization, and group IDs to names.

### Report engine

`zendesk_mcp/reports.py`

- Converts calendar-month requests into exact date ranges.
- Downloads and reconciles every matching ticket.
- Applies filters and performs grouping locally.
- Produces multiple dashboard sections from one shared ticket dataset.
- Refuses to produce a management report when reconciliation fails.

### Cache

`zendesk_mcp/cache.py`

- Stores JSON files beside the application in `.cache`.
- Caches metadata for 24 hours.
- Caches complete reconciled ticket windows for 30 minutes.
- Allows follow-up reports over the same period without new Zendesk requests.

## Complete-Report Algorithm

1. Convert the requested month window into exact calendar dates.
2. Request the expected ticket count from Zendesk.
3. If the interval contains no more than 1,000 tickets, retrieve it with the
   faster Search API.
4. If it exceeds 1,000 tickets, recursively split the date interval until each
   slice fits the Search API limit.
5. If a single day exceeds 1,000 tickets, use cursor-paginated Search Export.
6. Deduplicate all results by Zendesk ticket ID.
7. Request the expected count again.
8. Require the before count, after count, and unique ticket count to match.
9. Retry the complete operation once if the Zendesk search index changes.
10. Return an error instead of a report if reconciliation still fails.

## Correctness Contract

Management reports include:

```text
report_mode: complete
completeness.status: passed
expected_count
exported_count
unique_ticket_count
duplicate_ticket_count
generated_at_utc
zendesk_api_requests
cache_hit
```

A report should be treated as final only when `completeness.status` is
`passed` and `expected_count` equals `unique_ticket_count`.

Zendesk search indexing can lag newly created or changed records by a few
minutes. Responses explicitly include this freshness qualification.

## Security

- The server exposes read-only tools only.
- Credentials are loaded from `.env` and are excluded from Git.
- Cached ticket data is excluded from Git.
- Use a dedicated Zendesk service account and API token where possible.
- Do not share a configured runtime folder because it contains `.env` and
  cached live ticket data.

## Performance

- Multi-section dashboards fetch the ticket window once.
- Follow-up reports reuse the 30-minute complete-data cache.
- Metadata and identity lookups are cached.
- Date slicing avoids the Search API 1,000-result ceiling.
- Search Export uses 100 records per page only for exceptional high-volume
  single-day intervals.

## Failure Handling

- HTTP 429 and transient 5xx responses are retried with backoff.
- Reconciliation is attempted twice.
- Invalid or ambiguous field names produce explicit errors.
- Incomplete ticket retrieval never silently becomes a management report.
