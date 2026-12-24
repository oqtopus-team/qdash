---
name: qdash-sdk
description: Connect to a QDash deployment and read or run calibrations with the QDash Python SDK (qdash-sdk), the TypeScript SDK (@oqtopus-team/qdash-sdk), or the HTTP API. Use when writing scripts, notebooks, or tools that list chips, read task results, or launch calibrations on QDash.
---

# QDash SDK and API

QDash is a qubit calibration platform. Its API serves one deployment under
`<deployment>/api`, such as `http://localhost:5714/api` for a local deployment.
Full documentation: https://oqtopus-team.github.io/qdash/

## Choose an interface

- Python: `pip install qdash-sdk` (Python 3.11 or later). Reference:
  https://oqtopus-team.github.io/qdash/reference/clients/python/
- TypeScript: `npm install @oqtopus-team/qdash-sdk` (Node.js 20 or later). Reference:
  https://oqtopus-team.github.io/qdash/reference/clients/typescript/
- HTTP: every operation and schema is in the API reference:
  https://oqtopus-team.github.io/qdash/api/

Prefer an SDK. It handles authentication, the project header, and error types.

## Connect

1. Ask the user to copy their token from **Settings → API Token** in the QDash UI. Never invent,
   print, or commit a token.
2. Create a profile without a token in the command line:

   ```bash
   qdash config init --base-url http://localhost:5714/api --project-id <project-id>
   ```

   The command never overwrites an existing file. It prints the file's path, by default
   `~/.config/qdash/config.toml`, and leaves `api_token = ""` empty.
3. Have the user open that file and paste the token into `api_token`; keep the file readable only
   by them. Alternatively, create the profile with `--api-token-env QDASH_LOCAL_TOKEN` and set
   that environment variable before connecting.
4. Connect and verify with a read:

   ```python
   from qdash.sdk import QDash

   qdash = QDash()
   print([chip.chip_id for chip in qdash.chips.list()])
   ```

   ```ts
   import { QDash } from "@oqtopus-team/qdash-sdk";

   const qdash = await QDash.fromProfile("local");
   console.log((await qdash.api.chip.listChips()).chips);
   ```

An empty chip list means the connection works and the project has no chips yet.

## Call the HTTP API directly

Send `Authorization: Bearer <token>`. Project-scoped operations read the project from the
`X-Project-Id` header; without it, the user's default project applies.

```bash
curl --header "Authorization: Bearer $QDASH_API_TOKEN" \
  --header "X-Project-Id: $QDASH_PROJECT_ID" \
  http://localhost:5714/api/chips
```

## Rules

- Reads are safe to retry. Calibration launches and other writes are not: check the run's state
  before sending a write again.
- Running a calibration needs Editor or Owner access to the project. A Viewer can only read.
- On hardware deployments, confirm the chip and targets with the user before launching a run.
- Use the Qubex emulator backend to try calibrations without hardware:
  https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-emulator/
