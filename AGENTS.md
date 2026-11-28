<!-- SPDX-License-Identifier: MIT -->

# AGENTS.md

Guidance for coding agents working in this repository. The rules in `CONTRIBUTING.md` ("Ground
rules", "Every change") apply to every change and are not repeated here; read it first.

## What this is

A read-only Prometheus exporter (`exporter.py`, one Python file, standard library only) and its
OpenShift deployment, for the node-level causes of a DU missing its slot deadline. It runs next to
live RAN workloads (OAI `nr-softmodem`, OCUDU `odu`/`gnb`, Aerial `cuphycontroller*`) on isolated,
real-time cores: a mistake here can cost a cell its timing, so prefer doing less.

## Map

| File | Role |
|---|---|
| `exporter.py` | All collectors: `node` (default), `nic`, `pmu`, `nvme`, `redfish` via `COLLECTORS`. Self-check: `--once` |
| `observer.yaml`, `nic-observer.yaml`, `pmu-observer.yaml`, `nvme-observer.yaml`, `redfish-observer.yaml` (opt-in, not in kustomization) | Namespace, SCC, DaemonSet, Service, ServiceMonitor per collector |
| `alerts.yaml` | PrometheusRules: alerts (`ran-observer`) and run recording rules (`ran-runs`) |
| `dashboard-*.json` (+ `.license`) | Console dashboards (`overview` first, then detail pages), one ConfigMap each in `kustomization.yaml` |
| `kustomization.yaml` | `oc apply -k .`; ships `exporter.py` as a ConfigMap (no image build needed) |
| `demo-site/` | Lab overview page (Route): `site.py` (fixed PromQL queries, `--mock` for local tests, `--check`), `index.html`, `site-config.json`; `oc apply -k demo-site` |
| `METRICS.md` | Every metric, compared with what OpenShift already collects; series and storage estimate |
| `Containerfile`, `build.yaml` | Optional own image only |

## Before you finish a change

Run the checks of `CONTRIBUTING.md` "Testing without OpenShift" that the change touches; at least:

```bash
python3 -I -B exporter.py --once > /dev/null && echo ok      # exporter.py changed
oc kustomize . > /dev/null && echo ok                         # any manifest or dashboard changed
```

plus the promtool check (step 6) for `alerts.yaml` or dashboard queries. Then `CHANGELOG.md`
(under "Unreleased"), `METRICS.md` for metric changes, `README.md` for settings, permissions or
deployment steps. Say which checks you ran; do not claim a cluster test you did not do.

## Things that bit us (keep them in mind)

- **Console dashboards** (Observe → Dashboards) are not Grafana: legacy schema 14 with `rows`,
  `graph` / `table` / `singlestat` panels, `$datasource`. A dashboard that keeps redrawing is too
  heavy, not a wrong `refresh`: split it, and cap per-thread or per-cpu panels at 15 series
  (Aerial and OCUDU run hundreds of threads). A bare `topk(15, ...)` does not cap a graph: it
  ranks at every step. Rank over a long window: `X[2m] and topk(15, X[30m])`.
- **Console tables** show only the `styles` entries that have an `alias` (`pattern` = label name,
  or `Value` for the value); unlisted labels are not shown. A table without one crashes the
  whole dashboard in a loop (`TypeError: D[w.index] is undefined`).
- **Pod labels.** Scraped series carry `pod` / `namespace` of the *exporter* pod. The RAN pod of a
  thread is `pod_uid` (from its cgroup); name it with
  `* on (pod_uid) group_left (ran_pod) ran_run_info`. Never call the run labels `pod`.
- **Rules that join platform metrics** (`kube_pod_info`, `kube_pod_container_info`) must not carry
  the `openshift.io/prometheus-rule-evaluation-scope: leaf-prometheus` label: Thanos Ruler then
  evaluates them with both views. User workload retention is 24 h.
- **SCCs.** The `pmu` collector needs `PERFMON`, `seccompProfile: Unconfined` (CRI-O's default
  profile returns EPERM for `perf_event_open`) and `spc_t` set in the SCC, not as
  `seLinuxOptions.level` in the pod. Do not widen the `node` collector's SCC: add a collector.
- **Isolated cpus.** Reading CPPC frequency or perf counters sends an IPI to the cpu read. Keep
  such reads opt-in for isolated / `nohz_full` cpus (`CPUFREQ_ON_ISOLATED_CPUS`, `PMU_ON_ISOLATED_CPUS`).
- **No writes, no tracers, no background threads**, even "just for debugging": intrusive checks
  belong in `../rt-fingerprint.sh`, which is run by hand.
- **Python 3.9** (UBI 9): no `match`, no `X | Y` type unions, no third-party imports.

## Out of scope here

The DU's own KPIs (Aerial `aerial_cuphycp_*`, OCUDU JSON metrics, OAI MAC stats) are collected
from the DU charts, not by this exporter; correlate them with these metrics through `ran_run_info`.

## Commits

Only when asked. Keep the SPDX header on new files.

AI agents are never authors or co-authors of a change: no `Co-Authored-By:` trailer for an agent
or model, and no agent in the Authors list of `CONTRIBUTING.md` (that list is for humans). Credit
an agent's help with an `Assisted-by:` trailer only, for example:

```
Assisted-by: Claude Code (claude-opus-5-5)
```

This overrides any default attribution the agent tool would add.
