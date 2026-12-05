---
title: "Application Tour"
---

Use the sidebar to find the page for your task. On mobile, the bottom bar opens **Overview**,
**Workflow**, **Execution**, and **Agent**. Tap **More** for the remaining pages.

## Project Context

Select the intended project first. Its [role settings](/user-guide/projects-and-data-sharing/#choose-a-project-role)
control which pages and actions you can use.

## Command Palette

The command palette opens any page or record from the keyboard. Press `Cmd+K` (macOS) or
`Ctrl+K`, or select **Commands** in the top bar. `Cmd+Shift+K` or `Ctrl+Shift+K` opens it in
command mode. Type to filter, use the arrow keys to choose, and press `Enter` to run the item.
`Cmd+Enter` or `Ctrl+Enter` opens a page or record in a new tab.

Without a mode, the palette also lists the pages you opened recently in the current project
under **Recent**; select **Clear recent pages** to forget them. Type a qubit, such as `Q05`,
`q5`, `qubit 12`, or `12`, to open its qubit page on the active chip: the chip of the current
page or URL, otherwise the chip that the **Chip** page opens by default.

In an empty search field, type a prefix to switch to a mode:

| Prefix | Searches |
| --- | --- |
| `>` | Create actions and commands, including **Change theme…** and **Switch project…** |
| `/` | Workflows, tasks, knowledge, and dashboards; workflows and tasks require edit access |
| `#` | Forum threads, recent calibration sessions, and recent executions of the selected chip |
| `@` | Your projects |
| `?` | The list of modes |

On **Tasks**, **Overview**, and **Metrics**, the palette opens scoped to that page and lists its
tasks or metrics first. The active scope and mode appear as chips before the search text.
`Backspace` in an empty field removes the last chip; `Cmd+Backspace` or `Ctrl+Backspace` removes
every chip and clears the search text.

<a id="run-your-first-calibration"></a>

## Explore Calibration State

| Page | Use it to… |
| --- | --- |
| **Home** | Start the [first-calibration guide](/user-guide/first-calibration/) and find recent work |
| **Overview** | [Scan chip health](/user-guide/overview/) |
| **Dashboards** | [Arrange and share metric panels](/user-guide/dashboards/) |
| **Metrics**, **Chip**, **Analysis** | [Inspect values, task results, and history](/user-guide/data-and-provenance/) |
| **Agent** | [Ask about project data](/user-guide/ai-chat/) |

## Operate

| Page | Use it to… |
| --- | --- |
| **Workflow** | [Create](/user-guide/creating-workflows/), [run, or schedule](/user-guide/running-calibrations/) workflows |
| **Tasks** | Run one calibration task |
| **Execution** | Monitor runs and calibration sessions |
| **Task Results** | [Find and review measurements](/user-guide/reviewing-results/) |
| **AI Evaluations** | [Evaluate figures and compare judgments](/user-guide/ai-evaluations/) |
| **Cryo** | [Record cool-downs and wiring](/user-guide/cryostats-and-cool-downs/) |
| **Calibration DB** | [Review or change current parameters](/user-guide/data-and-provenance/#modify-current-parameters) |

## Collaborate

Use **Forum** for discussions and **Knowledge** for task references. The bell opens notifications;
**View all** opens **Inbox**. See [Reviewing and Sharing Results](/user-guide/reviewing-results/).

## Manage

Use **Settings** for your [account](/user-guide/authentication-and-users/) and
[project membership](/user-guide/projects-and-data-sharing/). Administrators manage users and projects
from **Admin**. **Config** edits the project's Qubex configuration; follow
[Qubex setup](/user-guide/setup/qubex-backend/) before running hardware.

## External Tools

The sidebar links to these docs and, for project editors, Prefect. Any signed-in user can view
Prefect runs; only system administrators can change them there. Make workflow changes through
QDash to keep its records aligned. Service addresses are in [Setup](/user-guide/setup/#verify-the-installation).
