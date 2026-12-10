<!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Metrics guide

This guide answers four questions about each signal: where it comes from, what it means, how to read
it, and what collecting it costs. Start with what you're seeing
([section 1](#1-start-here-what-are-you-seeing)), then look up the details.

**Where a metric comes from: look at its prefix.** Only `rt_` and `ran_` come from this project;
everything else keeps the name its own exporter gives it.

| Prefix | Comes from | Examples |
|---|---|---|
| `node_` | OpenShift: node-exporter | `node_cpu_seconds_total`, `node_hwmon_temp_celsius` |
| `container_`, `kube_` | OpenShift: cAdvisor, kube-state-metrics | `container_cpu_usage_seconds_total`, `kube_pod_info` |
| `openshift_ptp_`, `DCGM_`, `sriov_`, `baremetal_` | OpenShift operators: PTP, GPU, SR-IOV, Metal3 | `openshift_ptp_offset_ns`, `DCGM_FI_DEV_FB_USED_BYTES` |
| `rt_` | **This project**: platform metrics OpenShift doesn't have. "rt" = real-time: they work for any real-time workload, not only RAN | `rt_thread_runqueue_wait_seconds_total`, `rt_bmc_fan_speed_rpm` |
| `oai_`, `aerial_`, `ocudu_` | The DUs themselves | `oai_l1_slot_tick_to_done_seconds`, `aerial_cuphycp_slots_total` |
| `ran_` | **This project**: recording rules that combine the two for a DU | `ran_run_info`, `ran_du:deadline_margin_ratio` |

## 1. Start here: what are you seeing?

| If you see… | Look at first | Then |
|---|---|---|
| Late slots or slots in error | `ran_du:slots_in_error:rate2m`, `ran_du:deadline_margin_ratio` (OAI) | Thread waits and preemptions, interrupts on isolated CPUs, CPU clock |
| Late or early fronthaul packets | `ran_du:ul_packets_outside_window:rate2m` | PTP offset and lock, NIC port drops, optics light level |
| A DU thread waiting or being preempted | `rt_thread_runqueue_wait_seconds_total`, `rt_thread_context_switches_total{kind="involuntary"}` | `rt_thread_info` (pinning, policy), interrupts and softirqs on its CPU |
| Throughput dropping as load grows | DU load (`ran_du:network_bytes:rate2m`), CPU use | Hardware counters and cache (`rt_pmu_*`), GPU use, CPU clock |
| Link or hardware errors | `rt_nic_port_stat_total`, `rt_pcie_aer_errors_total` | Optics (`rt_nic_optics_*`), BMC health and logs, NVMe health |
| Empty panels | The overview's "Data coverage" table | [Why a metric can be empty](#why-a-metric-can-be-empty) |

## 2. How to read a metric

**Counters, gauges and histograms.** Metrics ending in `_total` are *counters*: they only go up (and
go back to 0 when the process restarts). The raw number means little; what matters is how fast it
grows, which `rate()` gives you. *Histograms* are the other exception (see below): their `_bucket`,
`_sum` and `_count` series are counters too, even without `_total`. Everything else is a *gauge*: a
value right now, like a temperature.

**A worked example.**

```promql
rate(rt_thread_runqueue_wait_seconds_total[2m])
```

`rt_thread_runqueue_wait_seconds_total` is the total time a thread has spent ready to run but waiting
for a CPU. `rate(...[2m])` turns it into *seconds of waiting per second*, averaged over the last two
minutes. Multiply by 1000 to read it in milliseconds: 0.0005 means the thread lost half a millisecond
every second to waiting.

What it does **not** tell you is the longest single wait: it's an average. Metrics are collected every
15 seconds, so one slow slot inside those 15 seconds can't be seen here. For slot-level detail, use the
DU's own slot timing histograms.

**Histograms** (`_bucket`, `_sum`, `_count`) count how many events fell in each range. For the 99th
percentile: `histogram_quantile(0.99, rate(..._bucket[2m]))`. A histogram shows the *distribution*
over the window: it tells you that some slots were slow and roughly how slow, not when each slow slot
happened or which one it was. The percentile is also an estimate within the bucket's range.

**Labels** narrow a metric down: `{cpu="12"}`, `{direction="dl"}`. Thread metrics carry the pod's UID,
not its name; `ran_run_info` gives the name ([section 7](#7-recording-rules-ran_)).

**What a metric covers.** Watch the scope:

- `rt_thread_*` is one thread.
- `rt_pmu_cpu_events_total` is everything that ran on that CPU, not only the DU. A DU with dedicated
  CPUs is usually alone there, but interrupts and kernel threads still count.
- `rt_pmu_uncore_events_total` covers a whole socket (or, for NVLink-C2C, the link to the GPU).
- `rt_pcie_dma_bytes_total` covers all devices behind one PCIe root port.
- `rt_resctrl_*` is per resctrl monitoring group and cache domain: everything the group's tasks do in
  that cache.

### Why a metric can be empty

- The collector or integration isn't installed: check the overview's "Data coverage" table.
- It's off by default because collecting it costs something ([section 4](#4-what-collecting-costs)).
- The DU doesn't expose it, or its image lacks the patch.
- The hardware doesn't have it (e.g. resctrl on Grace).
- There's nothing to divide by: with no traffic, an error ratio is 0/0 and shows nothing.
- A `ran_*` rule can't see other namespaces: it needs the exemption from the README's quick start.

## 3. The key signals

These ten cover most investigations. The full lists are in sections 5 to 8.

**Is the DU meeting its slot deadline?**
- Metric: `ran_du:deadline_margin_ratio{direction}` (OAI only), `ran_du:slots_in_error:rate2m{kind}`
  (all three DUs).
- Read it: the margin is 1 when idle and 0 at the deadline; the closer to 0, the less room is left.
  Slots in error should be 0.
- Caveat: each DU stops its clock at a different point, so slot times can't be compared between DUs
  ([section 6](#6-application-metrics-the-dus)).

**Are fronthaul packets arriving on time?**
- Metric: `ran_du:ul_packets_outside_window:rate2m{timing}`.
- Read it: late or early packets per second; should be 0.
- Next: PTP offset, NIC port drops, optics light level.

**Did a DU thread wait for a CPU?**
- Metric: `rate(rt_thread_runqueue_wait_seconds_total[2m])`, per thread.
- Read it: when it rises, the thread was ready but something else held its CPU.
- Next: pinning (`rt_thread_info{cpus_allowed}`), other threads on that CPU, interrupts, policy.
- Caveat: an average; it can't show the single longest wait.

**Was a real-time thread preempted?**
- Metric: `rate(rt_thread_context_switches_total{kind="involuntary"}[2m])`.
- Read it: a FIFO/RR deadline thread on its own CPU should almost never be preempted. The
  `RanThreadPreempted` alert fires on it.
- Next: find what else runs on that CPU (threads, interrupts).

**Are isolated CPUs getting interrupts?**
- Metric: `rate(rt_cpu_interrupts_total[2m])`, `rate(rt_cpu_softirqs_total[2m])`, by CPU and source.
- Read it: an isolated CPU should see very few. A steady source (a NIC queue, a timer) points to the
  setting to fix.

**Is the clock in sync?**
- Metric: `openshift_ptp_offset_ns`, `openshift_ptp_clock_state` (1 = locked).
- Read it: the `PtpOffsetJump` alert fires when the largest *observed* offset in the last minute is
  above 100 ns.
- Caveat: the offset is sampled at each scrape (every 15 s), so a jump shorter than that can be missed.
  Don't use `openshift_ptp_max_offset_ns` instead; it can keep an old value for hours.

**Is the fronthaul link losing packets?**
- Metric: `rt_nic_port_stat_total{stat}` (discards, CRC errors, out of buffer), `rt_nic_vf_dropped_total`.
- Next: `rt_nic_optics_rx_power_watts` per lane. Compare it with the receive range in the module's
  data sheet. Light below that range is one possible cause (a dirty connector, a damaged fiber, a
  failing module at either end); within range, look elsewhere.
- Also: `rt_pcie_dma_bytes_total` shows how many bytes the NIC actually moves to and from memory.

**Is the CPU slowing down?**
- Metric: `rt_cpu_frequency_hertz` (housekeeping CPUs), `rt_bmc_temperature_headroom_celsius`.
- Read it: a lower clock on the housekeeping CPUs can come from heat or a power cap, which may also
  slow the DU's CPUs; the governor and power settings can lower it too. A headroom below 0 is the
  BMC reporting that the chip is at its thermal limit.
- Caveat: the isolated CPUs' clock is opt-in ([section 4](#4-what-collecting-costs)), so this is
  indirect evidence for the DU's CPUs.

**Is something competing with the DU for cache or memory?**
- Metric: `rt_pmu_cpu_events_total`, as instructions per cycle and cache misses per 1000 instructions;
  on Grace, memory traffic per socket (`rt_pmu_uncore_events_total`).
- Read it: instructions per cycle falling while the load stays the same suggests contention, e.g. an
  LLM on the same socket.
- Caveat: off on isolated CPUs by default, and it covers everything on the CPU, not only the DU.

**Is the hardware ageing?**
- Metric: `rt_pcie_aer_errors_total`, `rt_pcie_link_speed_transfers_per_second`, `rt_bmc_health`,
  `rt_nvme_critical_warning`.
- Read it: growing PCIe errors or any non-zero health value deserves a look. A link below its
  maximum speed or width is worth checking, but it can be how the platform was designed (a slot wired
  for fewer lanes) or what the two ends negotiated, not only a fault; compare with a known-good node.
  Alerts: `PcieErrors`, `PcieLinkDegraded`, `BmcComponentCritical`, `NvmeUnhealthy`.

## 4. What collecting costs

There are two separate questions: **is it on by default?** and **does it disturb the DU?**

- **Low overhead.** Read from housekeeping CPUs or from the BMC, or a few instructions in the DU's slot
  path. That's the design, not a guarantee: measure on your own deployment, especially for DU
  instrumentation and BMC polling.
- **Intrusive.** It interrupts an isolated CPU, adds system calls to the slot path, or needs a CPU of
  its own. These are off by default. Turn them on for an investigation, for a limited time.

**Intrusive metrics, and how to turn them on:**

| Metric | What it costs | How to turn it on |
|---|---|---|
| `rt_cpu_frequency_hertz` on isolated CPUs | On Grace, reading the frequency interrupts the CPU at every collection | `CPUFREQ_ON_ISOLATED_CPUS=true` |
| `rt_pmu_cpu_events_total` on isolated CPUs | Reading a CPU's counters interrupts it, once per collection | `PMU_ON_ISOLATED_CPUS=true`, or list CPUs in `PMU_CPUS` |
| node-exporter's cpufreq collector | Same, on every CPU, with no way to skip isolated ones | `nodeExporter.collectors.cpufreq.enabled` |
| OCUDU `ocudu_du_low_*` (PHY per stage) | A system call around each of 19 PHY blocks, in the slot path | `enable_du_low: true` in the DU's `du-config.yml` (`false` in the README's example) |
| Aerial network counters (`aerial_cuphycp_net_*`, U/C-plane packets) | Aerial's metrics thread, which needs a CPU of its own. `rt_nic_*` has VF counters without it | `prometheus_thread` in `cuphycontroller.yaml` |
| Aerial `pmu_metrics` | The L1 threads read their own hardware counters | A non-zero `pmu_metrics` |

Never collected, because they take over CPUs: OS noise tracers (`osnoise`, `timerlat`), `cyclictest`,
`oslat`, OAI's `-q` statistics. Run them by hand on an idle node.

**What has been tested:**

| Status | What |
|---|---|
| Tested on GH200, OpenShift 4.22 | Node, NIC and PMU (Grace events) collectors; Redfish on a Supermicro ARS-111GL-NHR; the DCGM exporter (no effect seen on Aerial) |
| Written, not tested on hardware | PMU defaults for x86; resctrl; NIC DMA per root port (`rt_pcie_dma_bytes_total`) |
| From upstream documentation only | Metal3's sensor exporter; Kepler |

## 5. Platform metrics (`rt_*`)

What this project adds. The last column says what OpenShift 4.22 has without it.
**Default** = installed by `oc apply -k .`; **Optional** = installed separately.

### Threads of the DU processes · Default · node collector

Read from `/proc/<pid>/task/*` for processes matching `WATCH_PROCESSES`, every 15 s. Labels:
`pod_uid`, `container_id`, `pid`, `tid`, `process`, `thread`.

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_thread_info{policy,cpus_allowed}` | Scheduling policy (FIFO, RR, OTHER…) and the CPUs the thread may use | No |
| `rt_thread_rt_priority` | Real-time priority | No |
| `rt_thread_last_cpu` | CPU the thread last ran on | No |
| `rt_thread_context_switches_total{kind}` | Voluntary and involuntary (preempted) switches | Whole node only |
| `rt_thread_cpu_seconds_total` | CPU time | Per container |
| `rt_thread_runqueue_wait_seconds_total` | Time ready to run but waiting for a CPU | Per CPU |
| `rt_thread_page_faults_total{kind}` | Minor and major page faults | No |

### CPUs · Default · node collector

For the isolated CPUs and the CPUs the watched threads may use.

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_cpu_info{isolated,governor,driver,pm_qos_resume_latency_us}` | Whether the CPU is isolated; its governor and wake-up latency setting | `node_cpu_isolated`, but it's empty on OpenShift ([section 8](#8-what-openshift-already-collects)) |
| `rt_cpu_frequency_hertz{cpu,isolated}` | Clock of the non-isolated CPUs (isolated ones: opt-in) | cpufreq collector: off, and intrusive |
| `rt_cpu_idle_state_seconds_total{state}`, `rt_cpu_idle_state_disabled{state}` | Time in each idle state, and which are disabled | No |
| `rt_cpu_interrupts_total{source,description}` | Interrupts per CPU, by source | No (can be turned on in 5.0) |
| `rt_cpu_softirqs_total{source}` | Softirqs per CPU, by type | No (can be turned on in 5.0) |

### Kernel settings · Default · node collector

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_node_info{kernel,cmdline,isolated,nohz_full,thp}` | Kernel, boot options, isolated CPUs, transparent huge pages | Kernel version only |
| `rt_node_sysctl{name}` | Real-time sysctls (`sched_rt_runtime_us`, `timer_migration`…) | No |
| `rt_node_hugepages{size,kind}` | Total and free huge pages of every size | Default size only |
| `rt_node_pmu_info{pmu}` | Hardware counter units the kernel offers | No |

### PCIe links · Default · node collector

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_pcie_link_speed_transfers_per_second{pci_address,class,driver,kind}`, `rt_pcie_link_width_lanes` | Link speed and width, now and maximum, for NICs, GPUs, accelerators and NVMe. A link below its maximum can be a bad seat or an ageing connector, but also the platform's wiring or what the two ends negotiated | No |
| `rt_pcie_aer_errors_total{...,severity}` | PCIe errors since boot. `correctable`: the hardware resent data (a link going bad; adds latency). `nonfatal`: a transfer was lost. `fatal`: the device needs a reset | No |

On Grace Hopper the GPU uses NVLink-C2C. Its PCIe link is a small stub that slows down when idle, so
the `PcieLinkDegraded` alert ignores it.

### Fronthaul NICs and optics · Default · `nic-observer`

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_nic_vf_info{interface,vf,pci_address,mac}` | VFs of each NIC; `pci_address` matches the DU config | SR-IOV exporter (off by default) |
| `rt_nic_vf_{packets,bytes,dropped}_total{direction}` | Traffic and drops per VF | SR-IOV exporter (off by default) |
| `rt_nic_port_stat_total{interface,stat}` | Port counters (discards, CRC errors, out of buffer, pause…), filtered by `PORT_STATS` | ethtool collector (off, unfiltered) |
| `rt_nic_port_info{interface,driver,pci_address,operstate,speed}` | Driver, state, speed | Yes |
| `rt_nic_carrier_changes_total{interface}` | Link up/down | Yes (kept so the fronthaul dashboard has one source) |
| `rt_nic_optics_info{vendor,part_number}` | Optical module | No |
| `rt_nic_optics_{temperature_celsius,voltage_volts}` | Module temperature and voltage | No |
| `rt_nic_optics_{tx_bias_amperes,tx_power_watts,rx_power_watts}{lane}` | Laser current, light sent and received per lane | No |

SFP and QSFP modules are decoded; newer CMIS modules (QSFP-DD, QSFP112) are skipped.

### Hardware counters and cache · Default · `pmu-observer`

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_pmu_cpu_events_total{cpu,isolated,event}` | Cycles, instructions and cache events per CPU (non-isolated CPUs by default) | No |
| `rt_pmu_uncore_events_total{pmu,event}` | Grace: memory traffic and shared cache per socket; GPU reading/writing CPU memory over NVLink-C2C | No |
| `rt_pcie_dma_bytes_total{root_port,pci_address,driver,direction}` | Grace: bytes the NICs behind a PCIe root port read from memory (`read`: e.g. transmit) or write to it (`write`: e.g. receive), CPU or GPU memory (GPUDirect included). `PCIE_DMA=false` turns it off | No |
| `rt_resctrl_llc_occupancy_bytes{group,domain}` | Last-level cache held by a resctrl group (not tested) | No |
| `rt_resctrl_memory_bandwidth_bytes_total{group,domain,scope}` | Memory bandwidth of the group (not tested) | No |

The last-level cache is shared, so a neighbour (an LLM, another DU) can slow the DU down without
touching its CPUs. What you can see depends on the processor:

| | Misses per CPU | Shared cache of the socket | Cache held per workload |
|---|---|---|---|
| **Grace** | `ll_cache_rd`, `ll_cache_miss_rd` | `scf_cache`, `scf_cache_refill` | Arm MPAM: not in RHEL 9's kernel |
| **Intel Xeon** | `cache-references`, `cache-misses` (last-level cache) | Uncore counters, not set up | RDT, through resctrl |
| **AMD EPYC** | `cache-references`, `cache-misses` (L2 on Zen) | `amd_l3`: not usable (no named events) | PQoS, through resctrl |

resctrl is only read here: the collector reads groups that already exist and creates none. Setup is
in the README ("Settings you may want to change").

**NIC DMA per root port (Grace).** Grace's PCIe counter unit (`nvidia_pcie_pmu_<socket>`) can count
one or more root ports at a time. The collector finds the root ports that have a NIC behind them and
counts each one separately. It assumes root port N is PCI domain N (the GH200 has ten root ports and PCI domains
`0000`-`0009`, one per port); the kernel documentation doesn't state this mapping, so check it once: with
fronthaul running, `rate(rt_pcie_dma_bytes_total{direction="write"}[1m])` for the fronthaul NIC's
port should follow the NIC's own receive counters. Only the local socket's memory is counted (`_loc`
events). Like the other uncore counters it is read on the PMU's housekeeping CPU, so it doesn't
interrupt the DU.

### NVMe drives · Optional · `nvme-observer`

node-exporter (even 1.12.1 in OpenShift 5.0) has no drive health, because reading it needs an NVMe
admin command.

| Metric | What it shows | OpenShift has |
|---|---|---|
| `rt_nvme_info{device,pci_address,model,firmware}` | Drive identity | Yes (`node_nvme_info`) |
| `rt_nvme_critical_warning` | 0 is healthy; any bit set is a warning (spare low, temperature, read-only…) | No |
| `rt_nvme_percentage_used_ratio`, `rt_nvme_available_spare_ratio`, `rt_nvme_available_spare_threshold_ratio` | Wear: endurance used, spare left, warning level | No |
| `rt_nvme_media_errors_total`, `rt_nvme_error_log_entries_total`, `rt_nvme_unsafe_shutdowns_total` | Data errors, error log entries, power losses | No |
| `rt_nvme_temperature_celsius`, `rt_nvme_data_{read,written}_bytes_total`, `rt_nvme_power_on_seconds_total` | Temperature, traffic, age | Traffic per disk |

### Server BMC · Optional · `redfish-observer`

The BMC sees what the operating system can't: incoming air, fans, power supplies and the errors the
firmware logs, and it still answers when the node hangs. Slow trouble often starts here: a clogged
filter or a failed fan raises the temperature until the CPU or GPU throttles, and every slot gets
slower with nothing changing on the node. Read-only account, GET requests only, at most once a minute.

| Metric | What it shows |
|---|---|
| `rt_bmc_temperature_celsius{sensor,context}`, `rt_bmc_temperature_critical_celsius` | Inlet air, CPU, GPU, board, NIC, SSD; the vendor's critical limit |
| `rt_bmc_temperature_headroom_celsius{sensor}` | Grace / Hopper: degrees left before throttling (below 0 = throttling) |
| `rt_bmc_fan_speed_rpm{fan}` (`_ratio` if the BMC reports percent) | Fan speed |
| `rt_bmc_psu_power_watts{psu,direction}`, `rt_bmc_power_consumed_watts` | Power in and out of each supply; power drawn by the server |
| `rt_bmc_health{kind,name}` | 0 OK, 1 Warning, 2 Critical, per part |
| `rt_bmc_log_entries{owner,log,level}` | Event log entries by severity: SEL, firmware error records (CPER on Grace) |
| `rt_bmc_system_info{model,bios,power_state}`, `rt_bmc_manager_info{firmware}` | Model, BIOS, BMC firmware |
| `rt_bmc_up`, `rt_bmc_walk_seconds` | Whether the last read worked, and how long it took |

How this compares with Metal3 and Kepler: [section 9](#9-server-power-and-health-bmc-metal3-kepler).

### The collectors themselves · Default

| Metric | What it shows |
|---|---|
| `rt_observer_read_errors_total{what}` | Files or counters the collector couldn't read (permissions, SELinux, seccomp) |
| `rt_observer_scrape_seconds` | Time to collect |

## 6. Application metrics (the DUs)

These come from the DUs, not from this project. Which ones you get depends on the DU's integration
(README, "DU metrics").

> **Slot times can't be compared between DUs.** Each DU starts and stops its clock at a different
> point. OAI measures from the radio's slot tick to the end of processing. Aerial measures to the slot
> map release, which waits for the transmit window (about 1.9 ms whatever the load). OCUDU reports
> averages and maxima per period. Compare a DU with itself over time, not with another DU. For the
> signals they *do* share, use the `ran_du:*` rules ([section 7](#7-recording-rules-ran_)).

### Duranta/OAI · needs `metrics-develop.patch` in the DU image

Served by a low-priority thread on the DU's housekeeping CPUs. In the slot path it adds two clock reads
and one histogram update per stage per slot, with no lock. MAC and RLC values are copied once a second
inside a lock the scheduler already takes (about 2 µs per second, shown by
`oai_mac_metrics_copy_seconds`); `--nostats` turns that off. UE metrics carry `pci` and `rnti`;
`direction` is `dl` or `ul`.

| Metric | What it shows |
|---|---|
| `oai_l1_slot_tick_to_done_seconds{gnb,direction}` (histogram) | From the radio's slot tick to the end of that slot's processing |
| `oai_l1_slot_processing_seconds{gnb,stage,thread}` (histogram) | Time per stage (`mac_scheduler`, `dl_l1`, `ul_l1`) and the thread that runs it |
| `oai_du_slot_budget_seconds{direction}` | Time from the tick to the deadline |
| `oai_l1_slots_over_budget_total{gnb,direction}` | DL slots that missed the budget |
| `oai_fh_rx_packets_total{port,timing}` | UL fronthaul packets on time, early, late |
| `oai_fh_packets_total{port,direction}` | Fronthaul packets sent and received |
| `oai_fh_rx_errors_total{port,cause}` | Fronthaul receive errors by cause |
| `oai_fh_window_seconds{port,window}` | The radio's timing windows |
| `oai_du_info{numerology,n_rb_dl,tx_antennas,rx_antennas,split,ldpc,...}` | DU configuration |
| `oai_du_slot_duration_seconds`, `oai_du_slots_ahead` | Slot length; how many slots the DU works ahead |
| `oai_build_info{branch,commit,date}` | OAI build |
| `oai_metrics_scrape_duration_seconds` | Time to answer a scrape |
| `oai_mac_cell_ues{pci}` | Connected UEs |
| `oai_mac_ue_in_sync` | 1 while the UE is in sync |
| `oai_mac_ue_cqi`, `oai_mac_ue_dl_rank`, `oai_mac_ue_mcs{direction}` | Channel quality, rank, MCS |
| `oai_mac_ue_bler{direction}` | First-transmission error rate estimate (0-1) |
| `oai_mac_ue_harq_transmissions_total{direction,round}`, `oai_mac_ue_harq_failures_total{direction}` | Transmissions per HARQ round; blocks lost after the last round |
| `oai_mac_ue_bytes_total{direction}`, `oai_mac_ue_lc_bytes_total{lcid,direction}` | MAC bytes, total and per logical channel |
| `oai_mac_ue_prbs_total{direction,transmission}` | PRBs used, first transmissions and retransmissions |
| `oai_mac_ue_throughput_bytes_per_second{direction}` | MAC throughput (moving average) |
| `oai_mac_ue_snr_db{channel}`, `oai_mac_ue_rssi_db{channel}`, `oai_mac_ue_rsrp_dbm` | Uplink SNR and RSSI; RSRP reported by the UE |
| `oai_mac_ue_power_headroom_db`, `oai_mac_ue_pcmax_dbm` | UE power headroom and maximum power |
| `oai_mac_ue_dtx_total{channel}` | Expected uplink transmissions that weren't detected |
| `oai_mac_ue_cce_failures_total` | Scheduling attempts with no control channel space |
| `oai_mac_ue_buffer_bytes{direction}` | Data waiting to be sent |
| `oai_rlc_pdus_total`, `oai_rlc_sdus_total`, `oai_rlc_sdu_bytes_total` `{rb,mode,direction}` | RLC traffic per bearer |
| `oai_rlc_retransmitted_pdus_total`, `oai_rlc_dropped_total` | RLC retransmissions and drops |
| `oai_rlc_rx_duplicate_pdus_total`, `oai_rlc_rx_out_of_window_pdus_total` | Duplicate or out-of-window uplink PDUs |
| `oai_rlc_buffer_bytes`, `oai_rlc_dl_head_of_line_delay_seconds` | RLC buffer; how long the oldest DL data has waited |
| `oai_mac_metrics_age_seconds`, `oai_mac_metrics_copy_seconds` | Age of the MAC/RLC values; time the copy takes |

About 150 series per DU, plus 55-70 per connected UE.

### Aerial · from the `aerial-oai` chart

cuPHY-CP's own metrics, exposed by the chart's `aerial-metrics` sidecar. The L1 tasks update them;
histogram updates take a short lock shared with the scrape. The OAI L2 running above Aerial also
serves the `oai_mac_*` and `oai_rlc_*` metrics.

| Metric | What it shows |
|---|---|
| `aerial_cuphycp_slot_tick_to_done_seconds{direction}` (histogram) | Slot tick to slot map release. Stays near 1.9 ms by design and rises only on a stall. Needs `aerial-slot-tick-to-done.patch` |
| `aerial_cuphycp_slot_processing_duration_us{channel}` (histogram) | GPU run time per channel. In 26-2 only CSI-RS fills it, so it isn't a slot time |
| `aerial_cuphycp_slots_total{type}` | Slots processed |
| `aerial_cuphycp_{early,on_time,late}_uplane_rx_packets_total` (and `_srs`) | UL fronthaul packets by arrival time |
| `aerial_cuphycp_uplane_lost_prb_total{channel}` | PRBs expected but not received |
| `aerial_cuphycp_pusch_rx_tb_total`, `_bytes_total`, `_crc_error_total` | Uplink transport blocks, bytes, CRC errors |
| `aerial_cuphy_pdsch_tx_tb_total`, `aerial_cuphy_pdsch_tx_tb_bytes_total` | Downlink transport blocks and bytes |
| `aerial_cuphy_prach_rx_preambles_total` | PRACH preambles detected |
| `aerial_cuphycp_nrofuesperslot{channel}` (histogram) | UEs per slot |
| `aerial_cuphycp_fapi_{rx,tx}_packets_total{msg_type}` | Messages to and from L2; `ERROR.indication` counts slots the L1 got wrong |

### OCUDU · Optional, through `ocudu-metrics.yaml`

OCUDU streams JSON; `ocudu-metrics.yaml` turns it into Prometheus metrics named
`ocudu_<section>_<field>` (fields as in OCUDU's "JSON Metrics" manual). Values are per 1-second
report, not counters; a UE's series disappear 30 s after it leaves. Each layer is turned on in
`du-config.yml`.

| Metric | What it shows |
|---|---|
| `ocudu_ue_{cqi,dl_ri,ul_ri,dl_mcs,ul_mcs}{pci,rnti}` | Channel quality, rank, MCS per UE |
| `ocudu_ue_{dl_brate,ul_brate}` | Throughput per UE |
| `ocudu_ue_{dl_nof_ok,dl_nof_nok,ul_nof_ok,ul_nof_nok}` | DL ACK/NACK, UL CRC OK/failed |
| `ocudu_ue_{pusch_snr_db,pusch_rsrp_db,bsr,ta,last_phr}` | Uplink SNR and RSRP, buffer, timing advance, power headroom |
| `ocudu_cell_*` | Scheduler per cell: PRBs, allocation failures, late HARQs, PRACH, scheduler latency |
| `ocudu_du_du_high_mac_*` | MAC slot processing time and CPU use |
| `ocudu_du_du_high_rlc_*` | RLC per UE and bearer |
| `ocudu_ofh_*{pci}`, `ocudu_timing_stats_*` | Fronthaul: UL packets on time/early/late, missed symbols, late DL slots, NIC throughput |
| `ocudu_app_resource_usage_*` | DU process CPU and memory |
| `ocudu_cu_cp_*`, `ocudu_rrcs_*`, `ocudu_ngaps_*` | Only for a full gNB (a split DU has no RRC) |
| `ocudu_du_low_*` | PHY per stage. **Intrusive** ([section 4](#4-what-collecting-costs)) |

About 200-300 series per DU, plus about 45 per UE.

## 7. Recording rules (`ran_*`)

Rules in `alerts.yaml` that combine platform and DU metrics. They need the namespace exemption from
the README's quick start.

**Which pod a thread belongs to** (group `ran-runs`):

| Metric | What it shows |
|---|---|
| `ran_run_info{pod_uid,ran_pod,ran_namespace,node,created_by_name}` | One series per DU pod that runs watched threads |
| `ran_run_container_info{ran_pod,ran_namespace,container,image,container_id}` | Image of each container; `container_id` changes on restart |
| `ran_run_start_time_seconds{ran_pod,ran_namespace}` | Pod start time |

To put a pod name on a thread metric: `... * on (pod_uid) group_left (ran_pod) ran_run_info`.

**One name for what the DUs share** (group `ran-du`). Each series carries `source="oai|ocudu|aerial"`.

| Rule | Meaning | OAI | OCUDU | Aerial |
|---|---|---|---|---|
| `ran_du:ul_packets_outside_window:rate2m{timing}` | UL fronthaul packets late or early, per second | `oai_fh_rx_packets_total` | `ocudu_ofh_ul_received_packets_*` | `aerial_cuphycp_*_uplane_rx_packets_total` |
| `ran_du:ul_crc_error_ratio` | Share of uplink blocks failing CRC | HARQ retransmissions + losses | `ocudu_ue_ul_nof_nok` | `aerial_cuphycp_pusch_rx_tb_crc_error_total` |
| `ran_du:slots_in_error:rate2m{kind}` | Slots the DU got wrong, per second (a different event per DU) | `over_budget` | `late_dl_slot` | `error_indication` |
| `ran_du:lost_prbs:rate2m` | Uplink PRBs lost, per second | — | — | `aerial_cuphycp_uplane_lost_prb_total` |
| `ran_du:network_bytes:rate2m{direction}` | Load: bytes/s on the pod's network (not the fronthaul) | cAdvisor | cAdvisor | cAdvisor |
| `ran_du:tick_to_done_p99_seconds{direction}` | 99th percentile slot time | Yes | — | — |
| `ran_du:slot_budget_seconds`, `ran_du:deadline_margin_ratio` | The budget, and `1 - p99 / budget` | Yes (DL) | — | — |

Alerts on these: `DuSlotsInError`, `DuContainerRestarted`. If Aerial reports errors a few seconds after
starting, with no change in traffic, and then restarts, the GPU may be in a bad state after repeated
crashes: look for `NVRM: Xid` in `oc adm node-logs <node>`.

## 8. What OpenShift already collects

Reference for "why doesn't this project just use X?".

**node-exporter.** OpenShift 4.22 ships version 1.10.2; OpenShift 5.0 ships 1.12.1. Only some
collectors can be turned on (`cluster-monitoring-config` → `nodeExporter.collectors`), and then for
every node.

| Collector | Metrics | 4.22 | 5.0 | Notes for a real-time node |
|---|---|---|---|---|
| `cpu`, `stat`, `schedstat`, `pressure`, `loadavg` | `node_cpu_seconds_total`, `node_schedstat_*`, `node_pressure_*` | On | On | Per CPU, not per thread |
| `cpu` | `node_cpu_isolated` | On | On | **Empty on OpenShift.** It lists only CPUs isolated with the `isolcpus` `domain` flag. The performance profile (including the telco reference profile) uses `isolcpus=managed_irq` without `domain`; `domain` is added only with `cpu.balanceIsolated: false`, which isn't recommended. This project reads `nohz_full` instead |
| `meminfo`, `vmstat`, `zoneinfo` | `node_memory_*` | On (zoneinfo off) | On (zoneinfo optional) | Huge pages of the default size only |
| `hwmon`, `thermal_zone`, `edac`, `rapl` | `node_hwmon_*`, `node_edac_*` | On | On | Temperatures, power (Grace: four power sensors), memory errors |
| `netdev`, `netclass` | `node_network_*` | On | On | Kernel interfaces only, not the DPDK fronthaul |
| `nvme`, `nvmesubsystem` | `node_nvme_info`, sizes, paths | On (no nvmesubsystem) | On | No drive health |
| `cpufreq` | `node_cpu_scaling_frequency_hertz` | Off, optional | Same | **Intrusive** on Grace: it reads isolated CPUs too |
| `ethtool` | `node_ethtool_*` | Off, optional | Same | Every counter of every interface, no filter |
| `interrupts`, `softirqs` | `node_interrupts_total`, `node_softirqs_functions_total` | **Can't be turned on** | **Optional** | In 5.0 these could replace `rt_cpu_interrupts_total` and `rt_cpu_softirqs_total`, with more series (every CPU) |
| `perf`, `sysctl`, `pcidevice` | | Can't be turned on | Same | `pcidevice` has link speed but not errors |
| `resctrl` | `node_resctrl_*` | Not in 1.10.2 | Not in 1.12.1 | Added in 1.13; default group only |

**Other exporters:**

| Source | Metrics | On by default? | Gives |
|---|---|---|---|
| cAdvisor (kubelet) | `container_cpu_*`, `container_memory_*`, `container_network_*` | Yes | Per container: CPU, throttling, memory, network, disk |
| kube-state-metrics | `kube_pod_info`, `kube_pod_container_resource_*` | Yes | Pods and what they request, including GPU slices |
| PTP operator | `openshift_ptp_offset_ns`, `openshift_ptp_clock_state` | With the operator | Clock offset and lock |
| GPU operator (DCGM) | `DCGM_FI_*` | Yes | GPU use, memory, power, clocks; health fields with `dcgm-metrics.yaml` |
| SR-IOV operator | `sriov_vf_*`, `sriov_kubepoddevice` | No (feature gate) | Traffic per VF and which pod has it |
| Metal3 | `baremetal_*` | No | BMC sensors ([section 9](#9-server-power-and-health-bmc-metal3-kepler)) |
| Kepler | `kepler_*` | Not installed | Power per pod ([section 9](#9-server-power-and-health-bmc-metal3-kepler)) |

## 9. Server power and health: BMC, Metal3, Kepler

**Metal3.** On OpenShift's bare-metal platform, Metal3 already talks Redfish to each server's BMC.
Since OpenShift 4.21 it can also export sensor data (`Provisioning` → `spec.prometheusExporter.enabled`,
at most once a minute), with default hardware alerts.

| Metal3 gives | `redfish-observer` gives |
|---|---|
| Temperatures and temperature health | Temperatures with critical limits, and Grace / Hopper headroom |
| Fan health (no speed) | Fan speed and health |
| Power supply health (no watts) | Watts per supply and for the server, and health |
| Drive health | — (`nvme-observer` covers NVMe) |
| — | Event logs (SEL, CPER), BIOS and BMC firmware |

Use Metal3's when your cluster has it: it's built in and needs no second BMC account. It requires the
bare-metal platform, with the servers enrolled as `BareMetalHost`s. Otherwise, `redfish-observer`
covers it.

**Kepler.** Kepler estimates power **per pod**: it reads a power meter and splits the energy by CPU time. It doesn't report fans, inlet air, power supplies, headroom or logs; its only BMC metric (`kepler_platform_watts`) is experimental.

- Use of kepler depends on the user
- Upstream Kepler (v0.14.3) does publish an arm64 image. Grace has no RAPL, so Kepler falls back to the hwmon power sensors on its own; the GH200 has four. Not tried here, and not supported by Red Hat.

| Power reading | With Kepler | Without |
|---|---|---|
| Node / socket power | `kepler_node_cpu_watts` | `node_hwmon_power_*` (same sensors) |
| Power per pod | Yes (estimate) | No |
| GPU power | Per pod and slice (experimental) | DCGM, per GPU and slice |
| Whole server | `kepler_platform_watts` (experimental) | `rt_bmc_power_consumed_watts` |
| Per power supply, fans, inlet air, headroom, logs | No | `rt_bmc_*` |

So on the Grace node today, the server's power, fans and health come from the BMC, and node power from node-exporter. Per-pod power is Kepler's job; it isn't rebuilt here.

## 10. How much data it stores

A *series* is one metric with one set of labels. Storage grows with the number of series and how often they're collected: every 15 s (node, NIC, DU endpoints), 30 s (PMU), 60 s (BMC), 5 min (NVMe).

Series per node on the SuperMicro GH200 (72 CPUs, 61 of them isolated). "Measured" values come from the cluster; the rest are estimates.

| Source | Series | Grows with |
|---|---|---|
| CPU settings and idle states | 183 (measured) | Isolated CPUs |
| Softirqs | 428 (measured) | Isolated CPUs × softirq types |
| Interrupts | ~300-600 | Isolated CPUs × interrupt sources |
| Kernel settings, collector | ~53 (measured) | Fixed |
| DU threads | ~450-900 per DU | ~9 per thread, 50-100 threads per DU |
| NICs | ~100 (measured) | Ports, optics lanes, VFs |
| Hardware counters | ~440 | Counted CPUs |
| PCIe links | ~60 | Devices |
| NIC DMA | 2 per root port with a NIC (4 on the GH200) | NIC root ports |
| BMC (optional) | ~110 (measured) | Sensors, fans, supplies |
| NVMe (optional) | ~15 per drive | Drives |
| OAI DU | ~150, + 55-70 per UE | UEs |
| OCUDU DU (optional) | ~200-300, + ~45 per UE | UEs |
| Recording rules | ~20 per DU | DUs |
| **Total** | **~2,500-3,500** | With one or two DUs |

**Disk:** roughly 15-30 MB a day per node. User workload monitoring keeps 24 hours by default, inside the pod unless you give it a volume (`prometheus.volumeClaimTemplate`), so the data is lost when the
pod restarts.

**Churn:** thread series include process and thread IDs, so each DU restart creates a new set of
450-900 series. The old ones stay until they age out.

**Measure it** in Observe → Metrics:

```promql
sum by (job, node) (scrape_samples_scraped{namespace="ai-ran-node-observer"})   # series per collector and node
topk(15, count by (__name__) ({namespace="ai-ran-node-observer"}))              # the largest metrics
```

**Reduce it**, biggest effect first: a longer ServiceMonitor `interval` (15 s → 30 s halves it, but
short PTP jumps can be missed), fewer CPUs in `PMU_CPUS`, a narrower `WATCH_PROCESSES` or `PORT_STATS`,
or removing a collector from `kustomization.yaml`.
