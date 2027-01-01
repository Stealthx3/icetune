# Usage Plan — IceTune
_Standard: TOKEN-USAGE-OPTIMIZATION-STANDARD v1.4 · Created 2026-12-31_
_Plan: Claude Max · weekly reset Wednesday (suite rule) · project share set by the coordinating session_

No Fable (allowed only for a refinement pass's read-only review), no usage credits, no API keys. Checkpoint (a
handoff note in `docs/handoff/`, then stop) if the weekly limit passes 75% or the 5-hour window passes 80%.

## Routing (A)
Project default effort: medium
| Task type | Tier | Effort | Why |
|---|---|---|---|
| Client API, connector contract and manifest, isolation design | opus | high | clients and connectors build on them; expensive to reverse |
| Executing planned work (Python, Dockerfile, Compose, tests, docs) | opus | medium | the plan is written |
| Mechanical steps (scans, renames, config edits) | opus | low | no judgement |
| Lab runs and spikes | opus | medium | scripted; only failures need thought |

## Agents (B)
| Agent | Model | Effort | Tools | Used for |
|---|---|---|---|---|
| none yet | | | | wide read-only searches only, when needed |

## Session brief (§4.1)
- Task: <goal, files in scope, what done looks like>. Model: opus. Effort: <level>.
- Standards in force: PII Redaction v1.2, Repo Structure v1.1, Token Usage v1.4, VM Lab v1.6; read this file's
  Handoff first.
- Checkpoint: send the coordinating session the branch and range for each coherent piece; stop before tags, releases,
  published images, GitHub settings and anything owner-only.

## Tools (C)
| Tool | Path | Scope | Replaces |
|---|---|---|---|
| lab.sh | scripts/lab.sh | devkit shim | the VM Lab commands |
| pii.sh | scripts/pii.sh | devkit shim | the PII scan |
| provision.sh | scripts/provision.sh | project | installing Docker and Python in the guest by hand |
Candidates to watch: an F1 exit-check script that starts the image and drives the test player.

## Pacing (D)
| Session | Covers | Size | Checkpoint |
|---|---|---|---|
| 1 | Repository and the connector-runner spike | S | two branches sent |
| 2 | F1 build | M | exit check evidence sent |

## Context (E)
- Never read by default: `docs/standards/` (read the section needed), lab logs
- On-demand docs: the suite's component plan (`plan/components/icetune.md`)
- CLAUDE.md line budget: 60

## Log
- 2026-12-31 — created; repository and spike at medium effort.

## Handoff
Merged: the manifest, the connector runner and runtime with the fixture provider, and client API contract revision 5
(revision 6 comes with the server).
The client API's server (`src/icetune/api`) is in review. Next, each as its own pull request: the container image with
its third-party notice, the test player with a minimal admin panel, then F1's exit check. The coordinating session gives
the word for F2.
