---
title: "Python Client (`qdash-client`)"
---

Use `qdash-client` for existing applications and the `qdash-agent` command. New code should use
the [Python SDK](/v1.11/reference/clients/python/).

## Install the Package

```bash
pip install qdash-client
```

## Configure the Client

Put the following section in `$XDG_CONFIG_HOME/qdash/config.ini` (default
`~/.config/qdash/config.ini`). Replace the URL, token, and project ID with those from your
deployment. Keep the file readable only by your user.

```ini
[local]
base_url = http://localhost:5714/api
api_token = <your-api-token>
project_id = your-project-id
```

## Call the High-Level API

```python
from qdash.client import QDashClient

client = QDashClient.from_profile("local")
try:
    print(client.list_chips().total)
finally:
    client.close()
```

A count of `0` is a successful connection to a project with no chips. Before calibration examples,
[create a chip and run its first calibration](/v1.11/user-guide/first-calibration/).

Methods return typed models. `with_project(project_id)` shares the connection but changes the
project header; close the original client. See [OpenAPI](/api/) for the full API.

| Failure | Exception |
| --- | --- |
| Invalid configuration | `QDashConfigError` |
| Authentication | `QDashAuthError` |
| Missing record | `QDashNotFoundError` |
| Invalid arguments or response | `QDashValidationError` |
| Network or other HTTP failure | `QDashTransportError` |

GET transport failures and writes that never connected may be retried. A write that times out
after sending is not retried: check its effect before repeating it. Password authentication may
retry after a rejected login; other HTTP statuses are not retried.

`wait_for_execution()` returns failed or cancelled runs as results. A timeout raises
`TimeoutError` and does not cancel the run. For pipeline steps it waits for the whole pipeline;
use `whole_pipeline=False` for only that step.

## Use the Low-Level Client

Use `qdash.client.rest` only when a high-level method is unavailable. High-level methods share
authentication, project headers, retries, and validation.
