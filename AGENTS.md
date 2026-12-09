<!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# AGENTS.md

Guidance for coding agents working in this repository. The rules in `CONTRIBUTING.md` ("Ground
rules", "Every change") apply to every change and are not repeated here; read it first.

## What this is

A read-only Prometheus exporter (`exporter.py`, one Python file, standard library only) and its
OpenShift deployment, for the node-level causes of a real-time workload missing its deadline (DUs
first; platform metrics are `rt_*`, DU recording rules `ran_*`). It runs next to
live RAN workloads (OAI `nr-softmodem`, OCUDU `odu`/`gnb`, Aerial `cuphycontroller*`) on isolated,
real-time cores: a mistake here can cost a cell its timing, so prefer doing less.

## Map

| File | Role |
|---|---|
| `exporter.py` | All collectors: `node` (default), `nic`, `pmu`, `nvme`, `redfish` via `COLLECTORS`. Self-check: `--once` |
| `observer.yaml`, `nic-observer.yaml`, `pmu-observer.yaml`, `nvme-observer.yaml`, `redfish-observer.yaml` (opt-in, not in kustomization) | Namespace, SCC, DaemonSet, Service, ServiceMonitor per collector |
| `ocudu-metrics.yaml` (opt-in, namespace of the DU) | OCUDU Telegraf: DU websocket JSON → `ocudu_*` Prometheus series, ServiceMonitor |
| `alerts.yaml` | PrometheusRules: alerts (`ran-observer`, `ran-hardware`) and recording rules (`ran-runs`, `ran-du`) |
| `dashboard-*.json` (+ `.license`) | Console dashboards (`overview` first, then detail pages), one ConfigMap each in `kustomization.yaml` |
| `kustomization.yaml` | `oc apply -k .`; ships `exporter.py` as a ConfigMap (no image build needed) |
| `unified-ran-dashboard/` | Unified RAN dashboard (Route): `site.py` (fixed PromQL queries, `--mock` for local tests, `--check`), `index.html`, `site-config.json`; `oc apply -k unified-ran-dashboard` |
| `METRICS.md` | Metric guide: by symptom, how to read, key signals, cost (section 4), every `rt_*` / DU / `ran_*` metric (5-7), what OpenShift has (8), storage |
| `dcgm-metrics.yaml` (opt-in) | DCGM exporter metrics list for the GPU operator's ClusterPolicy |
| `Containerfile`, `build.yaml` | Optional own image only |
| `LICENSES/preferred/` | License texts: `CC-BY-4.0.txt` (documentation), `Apache-2.0.txt` (code and configuration) |

## Before you finish a change

Run the checks of `CONTRIBUTING.md` "Testing without OpenShift" that the change touches; at least:

```bash
python3 -I -B exporter.py --once > /dev/null && echo ok                  # exporter.py changed
oc kustomize . > /dev/null && echo ok                                     # any manifest or dashboard changed
python3 -I -B unified-ran-dashboard/site.py --check && oc kustomize unified-ran-dashboard > /dev/null   # the page
```

plus the promtool check (step 6) for `alerts.yaml` or dashboard queries. Then `CHANGELOG.md` (the
top, unreleased version), `METRICS.md` for metric changes (its table in section 5 or 6, what OpenShift
has, section 4 if intrusive), `README.md` for settings, permissions and deployment steps. Say which checks you ran; do not claim a cluster or
hardware test you did not do (x86 PMU defaults and resctrl are untested so far).

## Things that bit us (keep them in mind)

- **Console dashboards** (Observe → Dashboards) are not Grafana: legacy schema 14 with `rows`,
  `graph` / `table` / `singlestat` panels, `$datasource`. A dashboard that keeps redrawing is too
  heavy, not a wrong `refresh`: split it, and cap per-thread or per-CPU panels at 15 series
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
- **Isolated CPUs.** Reading CPPC frequency or perf counters sends an IPI to the CPU read. Keep
  such reads opt-in for isolated / `nohz_full` CPUs (`CPUFREQ_ON_ISOLATED_CPUS`, `PMU_ON_ISOLATED_CPUS`).
- **No writes, no tracers, no background threads**, even "just for debugging": intrusive checks
  belong in `../rt-fingerprint.sh`, which is run by hand.
- **Python 3.9** (UBI 9): no `match`, no `X | Y` type unions, no third-party imports.
- **Check OpenShift before adding a metric.** node-exporter is 1.10.2 in OpenShift 4.22 and 1.12.1
  in 5.0, and only some collectors can be turned on (`METRICS.md` section 8). `node_cpu_isolated` is empty
  on OpenShift: the performance profile boots without the `isolcpus` `domain` flag, so isolated CPUs
  are read from `nohz_full` too. Verify claims about other projects (node-exporter, Metal3, Kepler)
  against their source for the version in question, not from memory.
- **Renames leave the old objects running.** `oc apply` does not delete a renamed DaemonSet, SCC or
  Route; the old one keeps scraping. After a release, put its delete command in the `CHANGELOG.md` entry.

## Out of scope here

The DU's own KPIs (Aerial `aerial_cuphycp_*`, OCUDU JSON metrics via `ocudu-metrics.yaml`, OAI
`oai_*`) are collected from the DUs, not by this exporter; correlate them with these metrics through `ran_run_info`.

## Commits

Only when asked, and always signed off (`git commit -s`). Keep the SPDX header on new files:
`SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors`, then `CC-BY-4.0` for Markdown and
text or `Apache-2.0` for code and configuration (`.license` sidecar for JSON).

AI agents are never authors or co-authors of a change: no `Co-Authored-By:` trailer for an agent
or model, and no agent in `AUTHORS` (that list is for humans). Credit
an agent's help with an `Assisted-by:` trailer only, for example:

```
Assisted-by: Claude Code (claude-opus-5-5)
```

This overrides any default attribution the agent tool would add.
