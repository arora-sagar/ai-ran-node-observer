<!-- SPDX-License-Identifier: MIT -->

# Changelog

## Unreleased

### Added

- `AGENTS.md`: guidance for coding agents (file map, checks to run, known pitfalls), and the
  rule that AI tools are credited with `Assisted-by:`, never `Co-Authored-By:` (also in
  `CONTRIBUTING.md`).
- `alerts.yaml`: recording rules `ran_run_info`, `ran_run_container_info` and
  `ran_run_start_time_seconds` (PrometheusRule `ran-runs`, Thanos Ruler) that tie a thread's
  `pod_uid` to the pod, namespace, image and start time of its run (OAI, OCUDU or Aerial pod).
- Threads dashboard: a `run` variable (RAN pod), a table of the runs on the node, and the pod in
  the thread legends.

### Fixed

- Threads dashboard kept refreshing: every thread panel is now limited to its top 15 series
  (Aerial and OCUDU run hundreds of threads).

## 0.1.0 - 2026-11-03

### Added

- `exporter.py`: read-only Prometheus exporter for the threads of RAN processes (scheduling
  policy, pinning, involuntary context switches, run-queue wait, page faults), the interrupts,
  softirqs, idle states and frequency of RAN and isolated cpus, and node real-time settings.
- `observer.yaml`: namespace, SCC limited to hostPID with no capability, DaemonSet, Service and
  ServiceMonitor for OpenShift user workload monitoring.
- Console dashboard (Observe → Dashboards), with the DCGM,
  PTP and cAdvisor throttling panels next to the exporter's.
- `kustomization.yaml`: `oc apply -k .`
- nic collector (`COLLECTORS=nic`) and `nic-observer.yaml`: per-VF packets/bytes/drops from the PF
  over netlink, physical port counters (ethtool -S), SFP/QSFP optics (ethtool -m), without the
  SR-IOV operator's metrics exporter.
- `alerts.yaml`: PTP offset jump, PTP clock not locked, VF and port drops, link flap, preempted
  real-time thread.
- Dashboards in the legacy Grafana schema (version 14, rows) that the console expects, split into
  four of at most 10 panels: threads and settings, isolated cpus, fronthaul and PTP, hardware
  counters and GPU (one ConfigMap each); larger ones kept redrawing in the console. Two
  panels per line, no legends: series names are in the hover tooltip.
- ran-pmu-observer runs with seccomp `Unconfined`: the CRI-O default profile on OpenShift 4.22
  returns EPERM for perf_event_open even with CAP_PERFMON. Its log shows the first perf_event_open
  error of each PMU.
- Dashboard panels for the fronthaul VFs, ports and optics, and PTP max offset and clock state.
- `Containerfile` and `build.yaml`: optional image with the script inside, for clusters that pull only from their own registry.
- pmu collector (`COLLECTORS=pmu`) and `pmu-observer.yaml`: per-cpu cycles, instructions, L1D/L2D
  refills and last-level cache reads/misses from the core PMU, and on Grace the memory traffic and
  system-level cache of each socket (`nvidia_scf_pmu_*`), with its own SCC (`CAP_PERFMON`, `spc_t`).
  On Grace Hopper, the GPU's reads and writes of CPU memory over NVLink-C2C (`nvidia_nvlink_c2c*_pmu_*`).
  `PMU_UNCORE` takes `pmu glob:event,...;...`.
  Dashboard panels: IPC, misses per 1000 instructions, LLC read miss ratio, memory GB/s, SLC refill
  ratio, NVLink-C2C GB/s.
- `METRICS.md`: every metric, with what OpenShift monitoring already collects (or can, with a
  collector turned on) and what it does not.
  Section "Volume and storage": series per node, disk per day, churn, the queries that measure it
  on the cluster, and the knobs that reduce it.
- `CONTRIBUTING.md`: ground rules (read-only, least privilege, isolated cpus), per-change checklist,
  tests without OpenShift (self-check, each collector, HTTP, kustomize, promtool), authors.
- README: step-by-step deployment on OpenShift (user workload monitoring without overwriting the existing configuration, checks, update, removal) and how to try it without a DU.
