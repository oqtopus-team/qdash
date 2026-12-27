# ASGI server benchmark

`run_benchmark.py` compares the servers that can run the QDash API: uvicorn, gunicorn with uvicorn
workers (the command of the API image), and Granian. It serves the unchanged API from this checkout
on a temporary MongoDB with synthetic data, and deletes everything when it ends. It never reads your
`.env`, your `QDASH_*` or `MONGO_*` variables, or an existing QDash instance.

## Run it

Install the `granian` extra with the other plugins, then name an output directory:

```bash
uv sync --all-packages --all-groups --all-extras
uv run python scripts/benchmarks/asgi_server/run_benchmark.py --output-dir /tmp/qdash-bench
```

The benchmark needs `mongod`, and `caddy` for the `caddy` topology. It takes `MONGOD_BIN` and
`CADDY_BIN`, then the newest version `qdash server start` downloaded to `~/.cache/qdash/`, then
`PATH`.

The defaults measure every cell three times for 60 seconds after 15 seconds of warm-up. All 216
cells then take about 14 hours, so select what you need. A quick check of the harness:

```bash
uv run python scripts/benchmarks/asgi_server/run_benchmark.py --output-dir /tmp/qdash-bench-smoke \
  --warmup 2 --duration 5 --repeats 1 --concurrency 1,8 \
  --servers uvicorn-1w,gunicorn-1w,granian-1w
```

`--mode http` or `--mode sse` runs one half. `--help` lists the other options. To check only the
data, run `seed.py --check`.

The exit status is 1 when any request failed, a stream check failed, or two servers answered the
same request differently. Interrupting a run keeps the results of the finished server starts.

## Matrix

| Server | Command |
| --- | --- |
| `uvicorn-1w` | uvicorn, 1 worker, `httptools` and `uvloop` |
| `gunicorn-1w`, `gunicorn-4w` | The command line of `qdash server start --server gunicorn` |
| `granian-1w`, `granian-4w` | The command line of `qdash server start --server granian`, `--runtime-threads 1` |
| `granian-4w-rt2` | The same with `--runtime-threads 2`, which `qdash server start` does not offer |

The `direct` topology connects to the server. The `caddy` topology connects to Caddy with
`config/caddy/Caddyfile.dev`, which reaches the server over HTTP/1.1.

`seed.py` looks up the path of each operation in the API's own OpenAPI document, so a renamed route
stops the run instead of measuring 404 responses. Every distinct request must answer 200 before a
server is measured.

| Workload | Requests |
| --- | --- |
| `health` | `GET /api/health`: no sign-in, no database |
| `chips` | Chip list, chip details, and the data of 64 qubits |
| `task_results` | Task result pages of 50 and 100 rows, a deep page, a filtered page, and the latest results of a task |
| `execution` | Execution list pages and the details of the 8 latest executions |
| `artifact` | Figures (about 75 KB PNG) and figure JSON (about 40 KB). The API serves these without checking the token the client sends |
| `mixed` | 25% `chips`, 30% `task_results`, 20% `execution`, 25% `artifact` |

The order of server starts, and of the cells within each start, is shuffled with `--seed` and
recorded. The server starts anew for each repeat and topology.

The stream check serves the API with one extra route, from `sse_app.py`, because the real streams
need an Agent Runtime and a model. It opens `--sse-streams` streams and measures the first event, the
delivery time of each event, and `/api/health` and a task result page with and without the open
streams. It then closes the streams and waits until each generator was cancelled, and reads one
finite stream to its end.

## Output

Each run writes `asgi-benchmark-<UTC time>-<commit>.json` and a Markdown summary of it. The JSON has
`schema_version` 1:

| Key | Content |
| --- | --- |
| `environment` | Commit, OS, CPU, memory, load average, and versions. No host name, user name, or token |
| `settings`, `server_configs`, `seed_spec`, `counts`, `workload_requests` | What was run, on which data |
| `run_order` | Every server start, with its cells in order |
| `runs[]` | One measurement: `server`, `topology`, `workload`, `concurrency`, `repeat`, `result`, `usage` |
| `runs[].result` | Requests, `rps`, `bytes_per_second`, `statuses`, `errors`, latency percentiles in total and per operation, `server_timing_ms`, client CPU |
| `runs[].usage` | CPU, peak RSS, and process count of the `server`, `mongod`, and `caddy` process trees |
| `sse[]` | One stream check per server start |
| `body_mismatches` | Requests whose response body differed between servers |

Percentiles are nearest-rank over successful requests; individual samples are not kept. A percentile
without samples is `null`.

## Read the results with care

- The load is a closed loop: a slow server receives fewer requests, so its tail latency looks better
  than under a fixed arrival rate. Compare latency only at similar throughput.
- The client, the servers, MongoDB, and Caddy share one machine. Run nothing else on it, and leave
  more CPU cores free than the workers use.
- `client_saturated` marks cells where one client process used more than 85% of a core. Raise
  `--client-processes` and measure again.
- MongoDB and the file system cache stay warm between servers. The random order and the repeats
  spread this effect; they do not remove it.
- With few connections and several workers, the operating system can give some workers more
  connections than others. Compare worker counts at a concurrency well above the number of workers.
- RSS counts memory shared between workers once per worker, which overstates forked gunicorn workers.
  CPU comes from the cumulative time `ps` reports, in whole seconds on Linux, so measure for 30
  seconds or more there.
- `Server-Timing` is sampled from every tenth response of a connection. `app` ends when the response
  starts, and `db` adds up commands that may overlap, so the rest is not the server's overhead.
- The API sees no compression, TLS, HTTP/2, uploads, or background calibration here.
