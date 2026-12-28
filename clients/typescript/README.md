# @oqtopus-team/qdash-client

Typed QDash API access for Node.js 20 or later. For new code, use
[`@oqtopus-team/qdash-sdk`](https://oqtopus-team.github.io/qdash/reference/clients/typescript/)
instead; this package remains supported for existing applications.

```bash
npm install @oqtopus-team/qdash-client
```

```ts
import { QDashClient } from "@oqtopus-team/qdash-client";

const client = QDashClient.fromEnv();
const chip = await client.getDefaultChip();
console.log((await client.getChipMetrics(chip.chip_id)).qubit_metrics);
```

Set `QDASH_BASE_URL` (including `/api`), `QDASH_API_TOKEN`, and `QDASH_PROJECT_ID`.
Alternatively, `await QDashClient.fromProfile("local")` loads a profile from the legacy
`config.ini` that `qdash-client` for Python also reads; the SDK uses `config.toml` instead.
See the [client reference](https://oqtopus-team.github.io/qdash/reference/clients/typescript/)
for configuration, generated endpoints, and the calibration SDK.

## Development

Run from the repository root:

```bash
bun install --frozen-lockfile
mise exec -- ./scripts/ci.sh test-client-ts
mise run build-client-ts
```

After API changes, run `mise run generate`; never edit `src/generated/` manually.
Client, SDK, and pi packages share QDash's release version. See
[package releases](https://oqtopus-team.github.io/qdash/developer-guide/agent/packages/).
