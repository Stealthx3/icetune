# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply the README's decision rule (fixed before the run) to results.jsonl and print the verdict as Markdown."""
import json
import statistics
import sys

SPEED_LIMIT_US = 1000
THROUGHPUT_MIN = 50
BAD = ["env_secret", "other_process_env_secret", "vault_file", "outside_direct", "icetune_admin_api"]

rows = [json.loads(line) for line in open(sys.argv[1] if len(sys.argv) > 1 else "results.jsonl") if line.strip()]
speed = {}
for r in rows:
    if "mode" in r:
        speed.setdefault(r["mode"], []).append(r)
probes = {r["placement"]: r for r in rows if "placement" in r}
hop = next((r["hop_connect_us"] for r in rows if "hop_connect_us" in r), {})


def med(mode, key):
    return statistics.median(r[key] for r in speed[mode])


lines = ["## Connector-runner spike", "",
         "| Placement | resolve p50 (µs) | resolve p99 (µs) | stream (MB/s) | RSS (KiB) |",
         "| --- | --- | --- | --- | --- |"]
for mode in ("inproc", "stdio", "tcp"):
    if mode in speed:
        rss = speed[mode][0]["connector_rss_kib"]
        lines.append(f"| {mode} | {med(mode, 'resolve_p50_us')} | {med(mode, 'resolve_p99_us')} | "
                     f"{med(mode, 'stream_mb_s')} | {rss if rss is not None else 'n/a'} |")
lines += ["", "| Probe | " + " | ".join(BAD + ["gateway_reachable", "other_processes_visible", "writable_dirs"]) + " |",
          "| --- " * (len(BAD) + 4) + "|"]
for name in ("inproc", "child", "runner"):
    p = probes.get(name, {})
    cells = [str(p.get(k)) for k in BAD + ["gateway_reachable", "other_processes_visible"]]
    cells.append(" ".join(p.get("writable_dirs", [])) or "none")
    lines.append(f"| {name} | " + " | ".join(cells) + " |")
lines += ["", f"Bare hop, TCP connect (µs, median): {hop}", ""]

extra = med("tcp", "resolve_p50_us") - med("stdio", "resolve_p50_us")
speed_ok = extra <= SPEED_LIMIT_US
thr_ok = med("tcp", "stream_mb_s") >= THROUGHPUT_MIN
child_bad = {k for k in BAD if probes["child"].get(k)}
runner_bad = {k for k in BAD if probes["runner"].get(k)}
iso_ok = runner_bad <= {"icetune_admin_api"} and child_bad > runner_bad and probes["runner"].get("gateway_reachable")
verdict = "connector runner" if speed_ok and thr_ok and iso_ok else "IceTune container"
lines += [
    f"1. Speed: the runner adds {extra:.1f} µs at the median over a child process (limit {SPEED_LIMIT_US}): "
    f"{'pass' if speed_ok else 'FAIL'}",
    f"2. Throughput: {med('tcp', 'stream_mb_s')} MB/s through the runner (minimum {THROUGHPUT_MIN}): "
    f"{'pass' if thr_ok else 'FAIL'}",
    f"3. Isolation: child reaches {sorted(child_bad) or 'nothing'}; runner reaches {sorted(runner_bad) or 'nothing'}: "
    f"{'pass' if iso_ok else 'FAIL'}",
    "",
    f"**Verdict: built-in code connectors run in the {verdict}.**",
]
if "icetune_admin_api" in runner_bad:
    lines.append("Design fix needed: on the connectors network IceTune listens with its gateway only.")
print("\n".join(lines))
