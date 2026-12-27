# ASGI Server Evaluation Decision Record (Issue #2750)

## Decision

**Keep Granian as an opt-in ASGI server (`qdash-app[granian]` / `--server granian`); do not change the default native (`uvicorn`) or container (`gunicorn` + `UvicornWorker`) serving stack.**

### Adoption threshold and verdict

- **Threshold**: >=15% lower p95 latency at matched realistic load **or** >=20% higher sustainable successful throughput within the same CPU/memory/error/SSE budget, with no material regression in low-concurrency UX, correctness, memory, security, or operational reliability.
- **Verdict**: **No-Go for production default migration** based on the current benchmark evidence; **Go for optional, reversible integration** and reproducible benchmarking.
- **Summary of evidence**:
  - Granian 2.8.10 passed all functional compatibility checks (ASGI lifespan per worker, migrations once, pinned `FORWARDED_ALLOW_IPS` proxy header handling, Caddy HTTPS redirects, `/api` prefix preservation, `FileResponse`, SSE streaming and cancellation, bounded SIGTERM shutdown via `--workers-kill-timeout 30`, zero response-body mismatches, zero request errors).
  - Granian significantly accelerated `FileResponse` artifact downloads (+43% to +47% RPS at 1 worker; +74% RPS direct / +22.4% RPS through Caddy at 4 workers).
  - However, on realistic DB + Pydantic serialization browsing workloads (`chips`, `task_results`, `execution`, `mixed`) and `/api/health` at the production worker count (`4` workers, 3 repeats, direct and Caddy), `gunicorn-4w` outperformed `granian-4w` in both throughput and p95 latency (e.g., Caddy `mixed` c=8: 913 vs 551 RPS, p95 24.84 vs 49.96 ms; Caddy `mixed` c=32: p95 133.47 vs 185.21 ms; Caddy `health` c=32: 15,773 vs 12,314 RPS).
  - Because the benchmark host was macOS (Apple M3 Ultra, Darwin 27.2.0), multi-worker `granian-4w` exhibited uneven worker utilization (227–265% CPU vs 344–446% for `gunicorn-4w` at c=8), consistent with Darwin `SO_REUSEPORT` connection distribution under persistent keep-alive connections. Re-running the same harness on a Linux container host is recommended before revisiting the default.

## Tested versions and environment

- **Commit**: `a2701a8b9f65` + Issue #2750 working tree
- **Host**: Darwin 27.2.0, Apple M3 Ultra (32 logical CPUs, 512.0 GiB RAM)
- **Python**: `3.11.14` (QDash supports `>=3.11,<3.14`; `granian==2.8.10` ships pre-built wheels for Python 3.11–3.13 on Linux `x86_64`/`aarch64` and macOS `x86_64`/`arm64`, requiring no Rust toolchain)
- **Servers**: `uvicorn==0.58.0` (`httptools==0.9.0`, `uvloop==0.24.0`), `gunicorn==26.0.0`, `granian==2.8.10`
- **App / Infra**: `fastapi==0.165.2`, `starlette==1.11.2`, `pydantic==2.14.4`, `pymongo==4.18.3`, MongoDB `9.0.8`, Caddy `v2.11.9`
- **Synthetic dataset**: 1 chip, 64 qubits, 112 couplings, 400 executions, 20,000 task results, 64 artifact files (32 PNG ~75 KB + 32 JSON ~40 KB), disposable local MongoDB with auth enabled.

## Server comparison

| Aspect | Uvicorn (native default) | Gunicorn + UvicornWorker (image default) | Granian ASGI (opt-in extra) |
| --- | --- | --- | --- |
| Primary use | Native local dev (`--dev` / `--reload`), standalone UI (`--no-proxy`), single-process | Container / multi-worker production behind Caddy | Experimental opt-in multi-worker API behind Caddy or external proxy |
| Packaging | Base dependency (`uvicorn[standard]`) | Base dependency (`gunicorn==26.0.0`) | Optional extra `qdash-app[granian]` (`granian==2.8.10`, ~4.3 MiB wheel) |
| ASGI lifespan | Full ASGI lifespan | Full ASGI lifespan per worker | Full ASGI lifespan per worker (`--interface asgi --factory`) |
| Proxy headers | Native `--forwarded-allow-ips` / `FORWARDED_ALLOW_IPS` | Native `--forwarded-allow-ips` | `granian.utils.proxies.wrap_asgi_with_proxy_headers` via `qdash.runtime.granian_app:create_granian_app` |
| Graceful shutdown | SIGINT/SIGTERM | Graceful timeout 30s default | Bounded via `--workers-kill-timeout 30` (otherwise waits indefinitely on open SSE) |
| 4w RSS (macOS, sum) | N/A (1w ~228 MiB) | ~930 MiB (5 processes) | ~975 MiB (6 processes) |
| Artifact (`FileResponse`) | Baseline | Baseline | **+22% to +74% higher RPS** |
| Browsing (`mixed`, 4w) | N/A | **Faster & lower p95 on macOS** | Regressed p95 (+39% to +101% on macOS) |

## Benchmark summary

### 1. Single-worker smoke comparison (1 repeat, 5s, c=8, 0 errors, 427,032 requests)

Command:

```bash
uv run python scripts/benchmarks/asgi_server/run_benchmark.py \
  --output-dir /tmp/qdash-bench-smoke \
  --warmup 2 --duration 5 --repeats 1 --concurrency 1,8 \
  --servers uvicorn-1w,gunicorn-1w,granian-1w --topologies direct,caddy
```

Key c=8 results:

| Topology / Workload | `uvicorn-1w` | `gunicorn-1w` | `granian-1w` |
| --- | --- | --- | --- |
| `direct` / `health` | 6,239 RPS / p95 1.64 ms | 6,326 RPS / p95 1.61 ms | 6,508 RPS / p95 1.58 ms |
| `direct` / `artifact` | 1,162 RPS / p95 9.39 ms | 1,363 RPS / p95 7.23 ms | **2,005 RPS / p95 5.11 ms** |
| `direct` / `mixed` | 379 RPS / p95 81.28 ms | 383 RPS / p95 79.65 ms | 388 RPS / p95 79.92 ms |
| `caddy` / `artifact` | 1,291 RPS / p95 7.69 ms | 1,291 RPS / p95 7.70 ms | **1,846 RPS / p95 5.55 ms** |
| `caddy` / `mixed` | 310 RPS / p95 87.74 ms | 377 RPS / p95 79.57 ms | 384 RPS / p95 81.98 ms |

`Server-Timing` showed that >90% of request latency on `chips`, `task_results`, `execution`, and `mixed` is inside FastAPI/Pydantic serialization and synchronous PyMongo calls, limiting single-worker HTTP-server gains to `FileResponse` and lightweight endpoints.

### 2. Production worker count A/B comparison (`4` workers, 3 repeats, randomized order, 0 errors)

Command:

```bash
uv run python scripts/benchmarks/asgi_server/run_benchmark.py \
  --servers gunicorn-4w,granian-4w \
  --topologies direct,caddy \
  --workloads health,chips,task_results,execution,artifact,mixed \
  --concurrency 8,32 --warmup 2 --duration 5 --repeats 3 --seed 42 \
  --output-dir /tmp/qdash-bench-4w
```

Medians over 3 repeats (all 0 failed requests, 0 response body mismatches):

| Topology / Workload (c) | `gunicorn-4w` | `granian-4w` | Delta (Granian vs Gunicorn) |
| --- | --- | --- | --- |
| `direct` / `health` (c=32) | **19,585 RPS** / p95 2.10 ms | 17,260 RPS / p95 2.94 ms | -11.9% RPS / +40% p95 |
| `direct` / `artifact` (c=8) | 3,011 RPS / p95 4.39 ms | **5,244 RPS / p95 2.60 ms** | **+74.2% RPS / -41% p95** |
| `direct` / `artifact` (c=32) | 2,758 RPS / p95 15.22 ms | **3,629 RPS** / p95 16.20 ms | **+31.6% RPS** / +6% p95 |
| `direct` / `mixed` (c=8) | **965 RPS / p95 22.95 ms** | 884 RPS / p95 34.56 ms | -8.4% RPS / +51% p95 |
| `direct` / `mixed` (c=32) | 847 RPS / **p95 135.65 ms** | **981 RPS** / p95 156.42 ms | +15.8% RPS / +15% p95 |
| `caddy` / `health` (c=32) | **15,773 RPS / p95 2.61 ms** | 12,314 RPS / p95 4.01 ms | -21.9% RPS / +54% p95 |
| `caddy` / `chips` (c=8) | **2,005 RPS / p95 5.63 ms** | 1,274 RPS / p95 9.71 ms | -36.5% RPS / +72% p95 |
| `caddy` / `task_results` (c=32) | **815 RPS / p95 72.53 ms** | 729 RPS / p95 108.45 ms | -10.6% RPS / +50% p95 |
| `caddy` / `execution` (c=8) | **616 RPS / p95 23.35 ms** | 326 RPS / p95 49.56 ms | -47.1% RPS / +112% p95 |
| `caddy` / `artifact` (c=8) | 3,344 RPS / p95 2.88 ms | **3,770 RPS** / p95 3.52 ms | +12.7% RPS / +22% p95 |
| `caddy` / `artifact` (c=32) | 2,558 RPS / p95 16.29 ms | **3,132 RPS** / p95 17.55 ms | **+22.4% RPS** / +8% p95 |
| `caddy` / `mixed` (c=8) | **913 RPS / p95 24.84 ms** | 551 RPS / p95 49.96 ms | -39.6% RPS / +101% p95 |
| `caddy` / `mixed` (c=32) | 911 RPS / **p95 133.47 ms** | 919 RPS / p95 185.21 ms | +0.9% RPS / +39% p95 |

### 3. SSE streaming (20 concurrent streams + 4 background readers)

- Every server and topology (`direct` and `caddy`, 1w and 4w) passed all checks (`20/20` generators cancelled within ~6.5 ms on client disconnect, incremental delivery without proxy buffering, no degradation on concurrent reads).

## Deployment commands and rollback

### Native / external API

```bash
# Install optional extra
uv sync --extra granian
# or: pip install "qdash-app[granian]"

# External API-only launch (explicit 1 worker or API_WORKERS/default 4)
qdash server start --external --no-ui --server granian --workers 1

# Managed local instance behind Caddy (non-dev)
qdash server start --ephemeral --server granian --workers 2
```

### Experimental Docker API image (no Compose default changes)

```bash
docker build --target api \
  --build-arg API_UV_EXTRAS="--extra qubex --extra slack --extra granian" \
  -t qdash-api:granian .

# Run with the same CLI entrypoint, swapping only --server
docker run --rm qdash-api:granian \
  qdash server start --external --no-ui --no-banner \
  --server granian --host 0.0.0.0 --forwarded-allow-ips "*"
```

### Rollback

No defaults were changed. To revert an opt-in Granian deployment back to the default stack, switch `--server granian` back to `--server gunicorn` (container) or omit `--server` / pass `--server uvicorn` (native).

## Supported modes, limitations, and tuning notes

- **Supported**: `--external --no-ui --server granian` and managed local mode behind Caddy (without `--dev`, `--reload`, `--ui`, `--ui-dir`, or `--no-proxy`).
- **Unsupported (rejected before migrations)**: `--reload`, `--dev`, `--ui`, `--ui-dir`, managed `--no-proxy`, and hostname `--host` values such as `localhost` (Granian binds IP addresses only; bracketed IPv6 like `[::1]` is normalized automatically).
- **Proxy headers**: `FORWARDED_ALLOW_IPS` / `--forwarded-allow-ips` defaults to `"127.0.0.1"` and is strictly validated (IPv4, IPv6, CIDR, or `*`). In Granian `2.8.10`, `wrap_asgi_with_proxy_headers` updates `scope["scheme"]` from `X-Forwarded-Proto` only when `X-Forwarded-For` is also present (Caddy sends both).
- **Environment isolation**: Ambient `GRANIAN_*` variables are stripped before `exec` so QDash CLI/env flags remain the single source of truth.
- **Worker/DB pool note**: Each worker opens its own synchronous PyMongo pool (`maxPoolSize=100`) and AnyIO sync thread pool (40 threads) plus background sweepers. Keep `API_WORKERS=4` (or lower on calibration hosts) when comparing.
- **Future re-evaluation**: Re-run `scripts/benchmarks/asgi_server/run_benchmark.py` on a Linux container host (where `SO_REUSEPORT` distributes connections more evenly than Darwin) with longer windows (`--warmup 15 --duration 60 --repeats 3`) if production migration is reconsidered.
