# Lab — IceTune
_Standard: VM-LAB-STANDARD v1.6 (vendored in `docs/standards/`) · Created 2026-12-31_

## Host
- Pool: `VMDisks` (`LAB_POOL=VMDisks` in `lab.env`). Real values, if ever needed, go in git-ignored `docs/LAB.local.md`.
- Nothing is built or run on the host: builds, tests and containers run in the guest (or in CI once the GitHub
  repository exists).

## Guests
| Guest | Kind | Base | Size | Purpose | Snapshots |
|---|---|---|---|---|---|
| `lab-icetune-main` | vm | debian13 | 4 / 6 GB / 30 GB | Docker, Python tests, the image and its exit checks | clean, provisioned |

Every IceSuite guest counts toward the host's limit of three. The lab has one shared slot with a queue: message the
coordinating session before starting the guest, and shut it down after each unit.

## Commands
- Start: `LAB_MAX_GUESTS_IGNORE='lab-ti-* lab-jobs-* lab-tick-tock-* lab-th-* lab-altered-*' scripts/lab.sh up`
- Provision: `scripts/lab.sh push && scripts/lab.sh run 'bash scripts/provision.sh'`, then `scripts/lab.sh snap provisioned`
- Stop: `scripts/lab.sh down`

## Log
- 2026-12-31: repository created; no guest yet.
