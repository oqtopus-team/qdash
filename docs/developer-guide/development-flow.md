# Development Flow

Branch from `develop`, test your change, and open a pull request back to `develop`.
Releases go from `develop` to `main`.

## Branch Strategy

Use `feature/<topic>`, `bugfix/<topic>`, or `hotfix/<topic>`. From a clean checkout:

<Diagram name="development-flow" caption="Work branches off develop and returns by squash-merged PR; releases go from develop to main through the release PR and tag." />

```bash
git fetch origin develop
git switch -c feature/your-topic origin/develop
```

If the checkout has work in progress, commit or stash it before switching branches.

<a id="commit-message-format"></a>

## Conventional Commits

Write `<type>(<scope>): <summary>` with a short English summary and no trailing period:

```text
docs(docs): simplify workflow authoring guide
```

Types: `feat`, `fix`, `docs`, `style`, `refactor`, `test`, `ci`, `chore`.
Scopes: `api`, `workflow`, `ui`, `docs`, `infra`, or `repo` when applicable.
Set the optional template with `git config --local commit.template .gitmessage`.

## Pull Requests

Use `.github/pull_request_template.md`. Describe the problem, changed behavior, and verification.
Keep the PR focused on one change. After the check below passes, stage and review the intended
diff, commit inside Nix or the DevContainer, and push your branch. On GitHub, choose `develop`
as the PR base. Contributors without repository write access push to their own fork instead.
A submitted PR should show the intended files and a recorded successful check command.

### Before Pushing

Every push requires a successful full `task check`, including docs-only changes and PR updates.
Focused tests and CI do not replace this gate.

`task check` completes auto-fixes before running independent checks in parallel, then runs
the leak scan after those checks pass. Output is grouped by task, so long-running tests can
remain silent until they finish. For focused troubleshooting, `task check-lanes` runs only
the parallel checks; it does not replace the full pre-push check.

When `task check` fails and the installed Bun packages differ from `bun.lock` or
`ui/bun.lock`, it prints the packages that differ and the `bun install --frozen-lockfile`
command that syncs each affected workspace after the failing check output. It does not change
`node_modules`; run the printed command, then rerun the check. See [Install Dependencies](./setup.md#refresh-dependencies).

While you work, `task check-fast` checks only the files changed on your branch, including
staged, unstaged, and untracked files, in seconds. Python files get Ruff, ty, and the test
files that match them, such as `tests/qdash/api/services/test_execution_reconciliation.py` for
`src/qdash/api/services/execution_reconciliation.py`. Files under `ui/` get the UI typecheck, lint, format
check, and the Vitest tests that import them. A changed TypeScript package runs its own task.
`task check-fast -- --dry-run` prints the checks without running them, and
`task check-fast -- --base origin/main` compares with another branch. It does not replace
`task check`, which every push still requires.

Local checks run the full Python test suite without coverage instrumentation. CI collects
coverage with the flags of `task ci-test`, split into two jobs by `scripts/pytest_shard.py`;
run `task ci-test` locally when you need a coverage report. Both spread the tests over up to
14 pytest-xdist workers, so a test must not depend on the order or the process in which other
tests run. The workers take tests one at a time
(`--dist loadgroup`). A module with a `scope="module"` fixture must add
`pytestmark = pytest.mark.xdist_group("<name>")` so that its tests share one worker and the
fixture is built once.

`task check` and `task check-lanes` scale their parallelism to the host's CPUs and RAM,
capped by container cgroup limits, and print the chosen budget before the checks start.
Hosts with 16 GiB or less, or four CPUs or fewer, use the `low` profile and run one check at
a time. Hosts with more than 40 GiB and more than 12 CPUs use the `high` profile and run every
check at once. Other hosts use the `standard` profile and run two checks at a time.
`task test`, `task test-fast`, `task ci-test`, `task ci-ui`, and `task ci-agent-runtime` use
the same worker counts when you run them on their own, except that a `high` host gives Vitest
more workers when it does not share the CPUs with pytest.
To override the budget, set these environment variables:

| Variable | Values | Effect |
| --- | --- | --- |
| `QDASH_CHECK_PROFILE` | `auto` (default), `low`, `standard`, `high` | Selects the profile instead of detecting it |
| `QDASH_CHECK_CONCURRENCY` | Integer of 0 or more; 0 means unlimited | Sets how many checks run at once |
| `QDASH_PYTEST_WORKERS` | Integer of 1 or more; 1 disables pytest-xdist | Sets the pytest worker count |
| `QDASH_VITEST_WORKERS` | Integer of 1 or more | Sets the Vitest worker count |
| `QDASH_AGENT_RUNTIME_WORKERS` | Integer of 1 or more | Sets how many `bun test` processes run the agent-runtime tests |

For example, `QDASH_CHECK_PROFILE=low nix develop -c task check` runs the checks one at a
time on any host. Run `python3 scripts/check_resources.py` to print the budget for the
current host and environment.

The Fern SDK generation checks and the TypeScript client and SDK builds record their inputs
under `.task/` after they succeed, and they skip on a later run when those inputs, including
the committed generated SDK files, have not changed. The builds also rerun when any file
they emitted under `dist/` is missing or changed. A fresh checkout, as in CI, always runs
them. To force a rerun, delete `.task/` or pass `--force`, for example
`task --force check-python-sdk-generated`.

1. Stage intended new files so the leak scan includes them.
2. Fetch the PR target and run the checks from the repository root:

   ```bash
   git fetch origin develop
   nix develop -c task check
   ```

   For another target, fetch it and set `LEAKS_BASE`, for example:

   ```bash
   git fetch origin main
   nix develop -c task check LEAKS_BASE=origin/main
   ```

3. Review auto-fixes and include intended changes. If you edit afterward, rerun the check.
4. Require exit status 0 before pushing. Fix failures; never bypass them.
5. Record the command and result in the PR and handoff.

### Check Code Quality Locally

GitHub Code Quality runs the CodeQL `code-quality` suites for Python and
JavaScript/TypeScript. To see the same findings before pushing, run the pinned CodeQL bundle
from the opt-in `codeql` Nix shell:

```bash
nix develop .#codeql -c task code-quality-local
```

The task analyzes the files Git would check out, including local edits, so virtualenvs and
`node_modules` are skipped. It writes SARIF to `.cache/codeql/results/` and prints the
findings grouped by rule. A full run takes about two minutes.

- `LANGS=python` or `LANGS=javascript` analyzes one language.
- `EXTENDED=true` uses the `*-code-quality-extended` suites, which GitHub does not run by default.
- Findings in generated code, such as `ui/src/client/` and the SDK `_generated/` directories,
  are counted but not listed; `nix develop .#codeql -c task code-quality-local -- --show-generated`
  lists them.

The task is an inspection command and exits 0 when findings exist. It is not part of
`task check`.

`.github/workflows/code-quality-weekly.yml` runs the same suites every Monday at 00:00 UTC
and keeps one open issue, `chore(quality): weekly Code Quality report`, that lists the
actionable findings. The issue counts `py/ineffectual-statement`, `py/unused-import`, and
`py/unused-global-variable` separately as noisy rules, and the workflow closes it once no
actionable finding remains.

## Publish a Release

Each push to `develop` updates the release PR targeting `main`. Merge it with **Create a
merge commit**, then tag the merged commit on `main` with the intended `vX.Y.Z` version
and push that tag. Verify the GitHub Release and the [six package publications](./agent/packages.md#distribution).
That guide also covers registry setup and retrying a partial publication.

## Secret Scanning

On the host, run checks and commits inside Nix (`nix develop -c git commit`). Inside the
DevContainer, run them directly. Both provide the pinned Betterleaks release required by the
pre-commit hook. See [Credential Scanning](./conventions/credential-scan.md) for failures and findings.
