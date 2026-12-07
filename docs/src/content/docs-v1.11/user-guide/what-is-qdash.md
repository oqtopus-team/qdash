---
title: "What is QDash?"
---

QDash runs quantum-chip calibrations and keeps their results, parameters, and discussions together.

## What QDash Manages

| Term | Meaning |
| --- | --- |
| Project | A team's shared data and access boundary |
| Chip | The device being calibrated |
| Task | One measurement or calibration operation |
| Workflow | A reusable sequence of tasks |
| Execution | One run and its results |
| Calibration state | Accepted values used by later tasks |

Select the project and chip before working. Chips with the same ID in different projects do
not share calibration state.

## Typical Calibration Loop

1. [Run a workflow or task](/v1.11/user-guide/running-calibrations/).
2. [Inspect the results](/v1.11/user-guide/reviewing-results/) and [parameter history](/v1.11/user-guide/data-and-provenance/).
3. Record findings and decide which values later tasks should use.

## Ways to Work

Use the web application for interactive work, the [clients](/v1.11/reference/) for scripts,
or the [Agent](/v1.11/user-guide/ai-chat/) for assistance. Check AI findings against the recorded evidence.

## Demo

<video controls playsinline preload="metadata" src="/qdash/videos/qdash-demo.mp4" style="width: 100%; border-radius: 8px;"></video>

Continue with [Setup](/v1.11/user-guide/setup/) or [Run Your First Calibration](/v1.11/user-guide/first-calibration/).
