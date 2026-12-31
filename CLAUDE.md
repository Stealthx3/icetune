# CLAUDE.md: icetune

Read this file, `docs/DECISIONS.md` and `docs/USAGE-PLAN.md` (Handoff) at the start of every session.

IceTune is IceSuite's self-hosted audio streaming aggregator: a Python service in a Docker container with a versioned
client API (`/api/v1`) and connectors for every source. Its first client, IceTune-Jellyfin, is a separate repository.

## IceSuite rules
- One session per repository; branch, then commit; send the coordinating session the branch and range (or the PR once
  `Stealthx3/icetune` exists). Never push to `main`; no tags, releases or published images.
- Owner-only steps go to the suite's sitting queue. Reversible choices go ahead and are logged in `docs/DECISIONS.md`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- No accounts, keys or paid services until the plan calls for them; never handle credentials.

## Standards (vendored in `docs/standards/`)
- `PII-REDACTION-STANDARD.md` (v1.2): placeholders only; `scripts/pii.sh scan` before every review request
- `REPO-STRUCTURE-STANDARD.md` (v1.1)
- `TOKEN-USAGE-OPTIMIZATION-STANDARD.md` (v1.4): `docs/USAGE-PLAN.md`
- `VM-LAB-STANDARD.md` (v1.6): `docs/LAB.md`, `lab.env` (`LAB_POOL=VMDisks`)

devkit 1.3.2 is pinned in `.icesuite.json`.

## Building and testing
- Nothing runs on the host. Builds, tests and containers run in `lab-icetune-main` (`docs/LAB.md`) or in CI.
- The lab has one shared slot: ask the coordinating session before starting the guest; shut it down after each unit.
