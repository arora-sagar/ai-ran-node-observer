<!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Changelog

## 0.1.0 - unreleased

First release. AI-RAN-Node-Observer shows whether a RAN workload on OpenShift meets its timing, and
what the node was doing when it didn't. It reuses OpenShift's own exporters and adds only what they
lack, or can't read without disturbing the DU's isolated CPUs.

### What the node collectors measure (`rt_*`)

- **Node collector** (installed by default, no added Linux capabilities):
  - the DU's threads: scheduling policy and priority, pinning, preemptions, CPU time, time waiting
    for a CPU, page faults;
  - their CPUs: interrupts, softirqs, idle states, clock speed (isolated CPUs only on request);
  - kernel settings: boot options, isolated CPUs, sysctls, huge pages of every size;
  - PCIe links: speed and width compared with their maximum, and PCIe errors.
- **NIC collector** (default): traffic and drops per VF, port counters, and the optical modules'
  temperature, laser and light levels.
- **PMU collector** (default): instructions, cycles and cache misses per CPU; memory and shared cache
  traffic per socket on Grace; GPU access to CPU memory over NVLink-C2C; on Grace, bytes each NIC
  moves to and from memory, counted per PCIe root port (`rt_pcie_dma_bytes_total`, `PCIE_DMA=false`
  turns it off). Defaults for Intel and AMD, cache use per workload through resctrl, and the NIC DMA
  counters are included but not yet tested on hardware.
- **NVMe collector** (optional, privileged): drive health and wear, every 5 minutes.
- **Redfish collector** (optional, no special permissions): the server's BMC: temperatures and limits,
  Grace / Hopper headroom before throttling, fans, power supplies, server power, health, firmware and
  event logs.

### DU metrics

- **Duranta/OAI** (`oai_*`, with `metrics-develop.patch`): slot timing and budget, slots over budget,
  fronthaul packet timing, MAC per UE and RLC per bearer.
- **Aerial** (`aerial_*`, from the `aerial-oai` chart): slot timing (with
  `aerial-slot-tick-to-done.patch`), fronthaul packet timing, lost PRBs, CRC errors, L1 errors.
- **OCUDU** (`ocudu_*`, optional `ocudu-metrics.yaml`): scheduler, MAC, RLC, PHY and fronthaul, from
  OCUDU's JSON stream.
- Metrics that would slow the DU down (OCUDU `du_low`, Aerial's metrics thread and `pmu_metrics`) are
  listed separately and stay off by default.

### Alerts, rules and dashboards

- **Recording rules**: `ran_run_*` names the DU pod behind each thread; `ran_du:*` gives one name to
  what the three DUs share (late or early packets, CRC error ratio, slots in error, lost PRBs, load)
  and OAI's deadline margin.
- **Alerts** for: PTP offset jumps and loss of lock; fronthaul drops and link flaps; preempted real-time
  threads; PCIe links degraded or erroring; NVMe unhealthy or worn out; GPU memory and XID errors; BMC
  unreachable, failing parts, temperatures near critical and new critical events; DU slots in error and
  DU restarts.
- **Six console dashboards** (Observe → Dashboards): **RAN node: overview**, then threads and
  settings, isolated CPUs, fronthaul and PTP, hardware counters and GPU, and the server's BMC.
- **GPU health** (optional `dcgm-metrics.yaml`): adds power and thermal slowdown time, XID, ECC and
  memory row remapping to the DCGM exporter, with the field names of dcgm-exporter 4.9 (GPU operator
  26.7). Dashboards and alerts accept both the 4.9 names and the older ones. Running the DCGM
  exporter showed no effect on Aerial on the lab node.

### Unified RAN dashboard (optional)

- One web page for the lab: the three radios, the fronthaul switch, the DU server's health, each DU
  with its GPU slice, slot timing, fronthaul and resources, the fronthaul port and optics in plain
  words, and the LLM.
- Shows numbers only, says which console dashboard to open for more detail, and counts the live
  series of every metric family.
- Read-only: a fixed set of queries with `cluster-monitoring-view`.

### Documentation

- `README.md`: what the project does, where to start, quick start, optional integrations, permissions.
- `METRICS.md`: a guide by symptom, how to read a metric, the ten key signals, what each collection
  costs and what has been tested, every metric, and what OpenShift already collects (including why
  `node_cpu_isolated` is empty, and how the BMC compares with Metal3 and Kepler).
- License: code and configuration under Apache-2.0, documentation under CC-BY-4.0 (`LICENSES/preferred/`);
  copyright held by the AI-RAN-Node-Observer Authors, listed in `AUTHORS`.
