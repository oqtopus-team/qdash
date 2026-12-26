# Demo GIFs

Record one UI task with Playwright and convert it to a GIF with ffmpeg.
Published files live in `docs/public/images/guides/`.

## Recording

Start `mise run dev` in one terminal. In another terminal, set `UI_PORT` to the port
printed next to **Open QDash in your browser** and enter the temporary user ID and password on separate lines:

```bash
export UI_PORT=5714  # replace with the printed port
read -r QDASH_ADMIN_USERNAME
read -rs QDASH_ADMIN_PASSWORD
export QDASH_ADMIN_USERNAME QDASH_ADMIN_PASSWORD
task docs-gif -- login
unset UI_PORT QDASH_ADMIN_USERNAME QDASH_ADMIN_PASSWORD
```

The recorder downloads Chromium on its first run.
Intermediate video and poster files stay in `.tmp/docs-demos/<scenario>/`.
Use representative data; recordings can expose whatever appears on screen.

For options, run:

```bash
uv run --with playwright python3 docs/demos/record.py --help
```

## Scenario Format

Copy a scenario in `docs/demos/scenarios/`. Set `name` (the output filename), `target.url`,
and `steps`. `${VAR}` expands from the environment or `.env`. The optional `auth` section signs in before recording.
Targets match accessible names or visible text; use `css=` or `xpath=` for explicit selectors.

| Action | Fields | Notes |
| --- | --- | --- |
| `navigate` | `url` (optional) | Defaults to `target.url`. |
| `login` | `whenText` (optional) | Fills credentials from the `auth` env vars. Skipped when pre-authenticated. |
| `click` / `hover` | `target` | Cursor glides to the element first. |
| `fill` | `target`, `value` | Typed character by character. |
| `drag` | `target`, `dx`, `dy` | Grab and pull by a pixel offset. Use for resize handles (`css=[data-separator]`). |
| `press` | `value` | Keyboard key, e.g. `Enter`. |
| `scroll` | `value` | Wheel delta in px. |
| `waitForText` | `text`, `timeoutMs` | Waits until the text is visible. Pick text unique to the target state. |
| `wait` | `value` | Pause in ms. |
| `capture` | `label` | Saves a poster PNG to the run dir. |
| `reload` | – | Reloads the page. |
| `note` | `text` | Logs a note; no UI action. |

`optional: true` lets a step fail without stopping the recording.

## Page Macros

A page macro is a Python Playwright script that records one GIF of a user-guide page, for
steps that need API setup or logic a YAML scenario cannot express. Record every GIF of a page by
its docs path:

```bash
task docs-record                                      # list pages and their GIFs
task docs-record SCRIPT=user-guide/first-calibration
task docs-record SCRIPT=first-calibration GIF=first-calibration-start PREVIEW=1
```

`SCRIPT` also accepts the bare page name, the source path under `docs/src/content/docs/` or the published URL.
`GIF` limits the run to comma-separated stems. `PREVIEW=1` passes `--preview`; a macro that
supports it stops before its final action and writes `<stem>-preview.gif`. `HEADLESS=1` hides
the browser, `VIEWPORT` sets the size (default `1376x860`), and `ARGS` passes macro options such
as `--fps 10` or `--move-ms 1600`.
Run `task docs-record-install` once to download Chromium.

Each macro runs in its own process with a 20-minute limit, so one failing GIF does not stop
the others. The run ends with a summary per GIF and exits with status 1 when any GIF failed.
GIFs, videos and a log per GIF go to `.tmp/docs-gifs/<page>/`; `PUBLISH=1` copies the
successful GIFs to `docs/public/images/guides/`.

The macros need the local stack and `QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD` in `.env`.
They record in the admin's default project; set `DOCS_GIF_PROJECT_ID` to use another one.
A fresh stack is enough: each macro creates the users, projects, chip and results it needs and
deletes what it created, also when recording fails. Details are in each docstring. Keep in mind:

- The macros that use `john-smith` or `jane-doe` stop when that account already exists.
  Delete the account first; the macros never delete one they did not create.
- `change-password` changes the admin password back after recording.
- The overview, `share-results` and `switch-project` macros add demo results on chip `64Q`
  through the user-flow-worker container when they are missing, so they need the Docker CLI.
- The first-calibration macros run a calibration on the Fake backend and need at least 11 GiB
  of Docker memory. They share the chip `demo-64q` and its run within one `task docs-record`;
  the page's `_cleanup.py` removes the chip, its flow, its configuration and the calibration
  history and result files of these runs after the last GIF. They refuse to start when
  `demo-64q` already exists.

To add a macro, put `<stem>.py` in `scripts/docs_gifs/pages/<docs path>/`, named after the
GIF it writes. One macro records one GIF of one step; a page section with several steps gets
several macros. Build it on `record()` in `scripts/docs_gifs/lib/common.py`, which logs in
and loads the start screen before recording. Prepare earlier steps off camera, through the API
or in `open_page`. Code shared by the macros of one page goes in a module whose name starts
with `_`, such as `_journey.py`; the runner does not record those. A `_cleanup.py` there runs once
after the last GIF.

## Demo Video

The [Remotion project](./video/README.md) produces the older 30-second demo.
`task docs-video` overwrites the current 72-second published assets with that older version.
The current film uses Fake backend data and an illustrative AI response, disclosed on screen.
Its soundtrack is “Let's Move” (Mixkit item 836), under the
[Mixkit Stock Music Free License](https://mixkit.co/license/#musicFree).

## Generated Diagrams

Regenerate the execution animations from fixed illustrative timelines:

```bash
uv run --no-project --with pillow==13.0.0 python3 docs/demos/one_qubit_execution_modes.py
uv run --no-project --with pillow==13.0.0 python3 docs/demos/two_qubit_cr_schedule.py
```

Both scripts also update GIFs and posters in `ui/public/images/execution-help/`.
Use `--frames DIR` to inspect individual frames or `--no-ui` to skip UI assets.
Do not edit generated copies by hand.

Keep the CR animation fixture aligned with `docs/diagrams/cr-schedule-conflict-graph.svg`.
Check both the schedule and the copied assets:

```bash
uv run --locked pytest tests/qdash/workflow/engine/scheduler/test_cr_schedule_docs_example.py
uv run pytest tests/docs/test_execution_help_assets.py
```
