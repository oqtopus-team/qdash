---
title: "Logging"
---

The API writes structured JSON logs with a request ID to stdout and a rotating file.

## Configuration

`src/qdash/api/logging_config.py` initializes logging at startup. `LOG_LEVEL` defaults to `INFO`;
noisy server and database loggers use `WARNING`.

Each record includes timestamp, logger name, level, message, and `request_id`.
`src/qdash/api/middleware/request_id.py` uses the incoming `X-Request-ID` or generates one,
adds it to logs, and returns it in the response header.

## Request Timing

`src/qdash/api/middleware/timing.py` adds a `Server-Timing` header to every API response, for
example `app;dur=42.3, db;dur=12.1;desc="queries=3"`. `app` is the time until the response
starts; `db` sums the MongoDB commands the request ran, counted by the `RequestDbTimingListener`
registered in `src/qdash/api/db/session.py`. Browser developer tools show both under the request's
timing.

A request whose `app` time exceeds `QDASH_SLOW_REQUEST_MS` (default `500`) logs a warning with
`method`, `path`, `status_code`, `total_ms`, `db_queries`, and `db_ms`. A value of `0` or less
turns the warning off. Streamed responses such as SSE are timed to their first byte, so a long
stream is not reported as slow.

## Adding Logging to New Modules

Use a module logger and structured fields; request correlation is automatic:

```python
import logging

logger = logging.getLogger(__name__)
logger.info("Processing started", extra={"item_id": "123"})
```

Do not log credentials or sensitive request bodies.

## Log File Access

Docker writes `/app/logs/api.log` in the `api-logs` volume. When that path is unavailable,
logging falls back to `${XDG_STATE_HOME:-$HOME/.local/state}/qdash/logs/`, then a temporary
directory if needed. Files rotate at 10 MB with five backups.

## Filtering & Querying {#filtering-querying}

```bash
docker compose logs -f api
docker compose logs --no-log-prefix api | jq 'select(.request_id == "a1b2c3d4")'
```

When changing logging, verify both output handlers and that the same request ID reaches the
response and its log records.
