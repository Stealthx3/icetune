# Spike: where do built-in code connectors run?

F1's open question (component plan, "Still open"): do built-in code connectors run in the connector runner, like
custom ones, or in the IceTune container, to save a network hop?

Definition connectors (YAML) are not part of this: no connector code runs for them, so they stay in IceTune's
definition engine either way.

## Placements compared

| Placement | What it means |
| --- | --- |
| `inproc` | The connector is imported into IceTune's own Python process |
| `child` (`stdio` in the speed runs) | The connector is its own process inside IceTune's container, spoken to over stdin/stdout |
| `runner` (`tcp` in the speed runs) | The connector is its own process in the connector-runner container, on the internal `connectors` network, spoken to over TCP |

Both containers come from one image and run with a read-only root filesystem, no capabilities, `no-new-privileges`
and an unprivileged user, as the plan's isolation section asks. The secrets in the test are dummies.

## Decision rule, written before the run (31 Dec 2026)

**The runner wins unless its cost is visible to a listener.** The runner is chosen if all of these hold:

1. **Speed.** Going through the runner adds at most **1 ms** at the median to a `resolve` round trip, compared with
   `child`. The comparison is against `child`, not `inproc`, because the plan already gives each code connector its
   own process. For scale, a resolve that reaches any outside service costs tens to hundreds of milliseconds.
2. **Throughput.** Bytes relayed from the runner to IceTune reach at least **50 MB/s** on one stream. A lossless
   CD-quality stream is about 0.18 MB/s, so 50 MB/s is a few hundred streams' worth with room to spare. In the plan
   most playback is a resolved URL that never passes through a connector; relaying is the worst case.
3. **Isolation.** A hostile connector in the runner can reach nothing on this list:
   - IceTune's environment, or another process's environment;
   - the vault file;
   - the outside network directly (bypassing the gateway);
   - IceTune's admin API.

   It can reach only the gateway. The comparison is with `child`, which can reach more than the runner on this list.

**The container wins** if (1) or (2) fails, or if isolation shows no difference between `child` and `runner`. In that
case the runner's cost buys nothing.

If speed passes but the runner can still reach IceTune's admin API, the runner still wins. The fix is in IceTune's
design: on the `connectors` network IceTune listens with its gateway only. That fix goes into DECISIONS with the
result.

`inproc` is measured only as a floor. In-process code can do everything IceTune's process can, which is a superset of
the `child` probe.

## Running it

In CI: `.github/workflows/spike-connector-runner.yml` runs it on every pull request that touches the spike, applies
the rule with `evaluate.py`, writes the verdict to the job summary and keeps `results.jsonl` as an artifact. Once
merged it can also be run by hand.

Or in the lab guest (`docs/LAB.md`), never on the host:

```bash
scripts/lab.sh push && scripts/lab.sh run 'bash ~/src/spike/connector-runner/run.sh'
scripts/lab.sh pull spike/connector-runner/results.jsonl
```

`run.sh` writes `results.jsonl`:
- the speed runs (`bench.py`, three placements, three repeats each);
- the isolation probes (`probe.py`, one per placement);
- the bare hop (TCP connect time to the runner, compared with an outside host).

## Result

**Built-in code connectors run in the connector runner.** CI run 52947790335 at c664be5, 31 Dec 2026, on a GitHub
runner; medians of three repeats.

| Placement | resolve p50 | resolve p99 | Relay | Memory |
| --- | --- | --- | --- | --- |
| `inproc` | 2.3 µs | 2.6 µs | not comparable (no bytes are copied) | n/a |
| `child` | 24.8 µs | 42.7 µs | 2,466 MB/s | 25 MB |
| `runner` | 51.0 µs | 74.0 µs | 2,492 MB/s (slowest repeat 1,023) | 25 MB |

1. **Speed: pass.** The runner adds 26 µs at the median; the limit was 1,000. A new TCP connection to it takes 0.2 ms.
2. **Throughput: pass.** Even the slowest repeat is 20 times the 50 MB/s minimum.
3. **Isolation: pass.**

| A hostile connector can reach | `child` | `runner` |
| --- | --- | --- |
| IceTune's secrets, through another process's environment | yes | no |
| The vault file | yes | no |
| The outside directly, past the gateway | yes | no |
| IceTune's admin API | yes | **yes** |

An earlier CI run hung and gave no result: the child-process mode of the benchmark misread its pipe. That was fixed
in c664be5; the decision rule was not changed.

### What F1 must still do

- **Keep the admin and client APIs off the `connectors` network.** The runner reached the admin port in this test. Only
  the gateway may answer there.
- **Separate the connectors from each other.** The probe in the runner could see the runner's own process. Connectors
  that share a user id could read each other's settings and secrets, so each needs its own.

### Limits of this test

- The way out was tried by host name only. F1's isolation test must also try addresses, including the Docker host's
  address on the internal network.
- The connector was a stand-in, and a GitHub runner is not a home server. The margins are wide enough that neither
  should change the answer.
