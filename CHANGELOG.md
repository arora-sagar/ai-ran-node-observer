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
- Threads dashboard: an "Aerial outcome" row from cuphycontroller's own metrics (scraped through the
  `aerial-oai` chart's `aerial-metrics` sidecar): GPU slot processing time p99 per channel, UL
  U-plane packets early / late and lost PRBs, PUSCH CRC error ratio. Filtered by the `run` variable.

- Node collector: PCIe link speed and width (now and maximum) and AER error totals of the NICs,
  GPUs, accelerators (FEC) and NVMe drives (`ran_pcie_*`), from world-readable sysfs files: a link
  that trained down or keeps retrying is ageing hardware, which a slower DU would otherwise hide.
- `nvme` collector and `nvme-observer.yaml` (opt-in, privileged): SMART / health log of each NVMe
  drive (`ran_nvme_*`: critical warning, wear, spare, media errors, temperature), every 5 minutes.
- `dcgm-metrics.yaml` (opt-in): DCGM exporter metrics list with GPU health fields (clock event
  reasons, power/thermal violation time, XID, ECC, row remapping) for the GPU operator ClusterPolicy.
- Overview dashboard (**RAN node: overview**, `dashboard-overview.json`): data coverage per source,
  DU outcome, timing conditions, fronthaul and PTP, hardware, on one time axis, ten panels, each row
  pointing to its detail dashboard.
- `alerts.yaml`: group `ran-du` of recording rules `ran_du:*` that give OAI and Aerial DU metrics one
  name per signal (deadline margin, slots over budget, UL packets late/early, lost PRBs, load).
- `demo-site/`: lab overview page as an OpenShift Route (radios, DU server health, DU pods with their
  MIG slice, GPU use and slot timing, the LLM, the CU site; how the data is collected; every metric
  family with its live series count; CPU, memory, huge pages, disk and GPU memory of each DU and the
  LLM), served by a small standard-library
  server that runs a fixed set of queries with read-only metrics access (`cluster-monitoring-view`).
- `redfish` collector and `redfish-observer.yaml` (opt-in, no privileges, a Deployment): the server's
  BMC over Redfish with a read-only account (`ran_bmc_*`: inlet and component temperatures with
  critical thresholds, fans, power supplies, component health, firmware, event log by severity).
  Alerts `BmcUnreachable`, `BmcComponentCritical`, `BmcComponentWarning`, `BmcTemperatureNearCritical`,
  `BmcCriticalEvent`; a **RAN node: server (BMC)** dashboard (`dashboard-server.json`: health, temperatures and margin to critical, power, fans, event log); BMC lines in the overview's
  coverage and health tables.
- `alerts.yaml`: group `ran-hardware` with `PcieLinkDegraded`, `PcieErrors`, `NvmeUnhealthy`,
  `NvmeWornOut`, `GpuMemoryFailing` and `GpuXidError`.

### Changed

- `ran_cpu_frequency_hertz` now covers every online non-isolated cpu (with an `isolated` label), not
  only the RAN threads' cpus: on a node whose DU cpus are all isolated it had no series, and the
  overview's and the lab page's CPU clock stayed empty.
- Renamed the project to `ai-ran-node-observer`: namespace, DaemonSet, SCC `ai-ran-node-observer`,
  ConfigMaps and dashboard uids. Metric and rule names (`ran_*`, `ran_du:*`) and the `ran-nic-observer`,
  `ran-pmu-observer`, `ran-nvme-observer` collectors keep their names. Before deploying, remove the old
  copy: `oc delete ns ran-node-observer`, `oc delete scc ran-node-observer`,
  `oc delete clusterrole ran-node-observer-scc`, and the `ran-node-observer-*` dashboard ConfigMaps in
  `openshift-config-managed`.
- `pmu` collector: isolated / `nohz_full` cpus (the DU's) are no longer counted by default, since
  reading a cpu's counters is an IPI into it on every scrape. `PMU_ON_ISOLATED_CPUS=true` (or an
  explicit `PMU_CPUS`) counts them again; until then the hardware dashboard's isolated-cpu panels
  are empty.

### Fixed

- Threads dashboard restarted in a loop (`TypeError: D[w.index] is undefined` in the browser
  console): the console builds a table's columns only from `styles` entries with an `alias`, and
  both tables had none, so sorting read a column that did not exist and the page's error
  boundary remounted it. Both tables now list their columns.
- Threads dashboard kept refreshing: every thread panel is now limited to its top 15 series
  (Aerial and OCUDU run hundreds of threads).
- Threads dashboard still redrew once its graphs scrolled into view: `topk` in a range query ranks
  at every step, so a 1 h graph drew every thread that was ever in the top 15 (hundreds). The
  top 15 is now ranked once over 30 min (`rate(...[2m]) and topk(15, rate(...[30m]))`).
  The `run` variable is single-select, as the `node` variable of the other dashboards, and the
  runs table has an `id` and `refId`, as every other panel.
- `CONTRIBUTING.md` promtool check: read both documents of `alerts.yaml`.
- Hardware dashboard: the GPU panels were empty with dcgm-exporter 4.x, which names metrics with
  units (`DCGM_FI_DEV_BOARD_POWER_WATTS`, `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO`); both names are
  queried now. The power panel no longer mixes watts and MiB of memory on one axis.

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
