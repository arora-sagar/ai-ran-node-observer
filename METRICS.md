<!-- SPDX-License-Identifier: MIT -->

# Metrics

Every metric this project produces (the observer's collectors, OAI's metrics endpoint, the recording
rules), compared with what OpenShift monitoring collects by default, and the platform metrics the
dashboards and the lab page use.

**In OpenShift**, for a cluster with the default monitoring configuration:

- **Yes**: OpenShift already has the same information.
- **Partly**: OpenShift has some of it (node-wide instead of per thread, or per container instead of per
  thread, or some labels only).
- **Off by default**: a collector exists in OpenShift's node-exporter or in an operator, but it is
  disabled; the last column says how to turn it on and what it costs.
- **No**: nothing in OpenShift collects it.

Checked against the node-exporter and cAdvisor configuration of cluster-monitoring-operator and
the node-exporter source (November 2026, OpenShift 4.22).

## Threads of the RAN processes (`ai-ran-node-observer`)

Labels on all of them: `pod_uid`, `container_id`, `pid`, `tid`, `process`, `thread`.

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_thread_info{policy,cpus_allowed}` | Each thread, its scheduling policy (FIFO, RR, OTHER...) and the cpus it may run on | No | — |
| `ran_thread_rt_priority` | Real-time priority | No | — |
| `ran_thread_last_cpu` | Cpu the thread last ran on | No | — |
| `ran_thread_context_switches_total{kind}` | Voluntary and involuntary (preempted) context switches | Partly | `node_context_switches_total`: node-wide, all processes, no voluntary/involuntary split |
| `ran_thread_cpu_seconds_total` | Cpu time | Partly | `container_cpu_usage_seconds_total` (cAdvisor): per container, not per thread |
| `ran_thread_runqueue_wait_seconds_total` | Time runnable but waiting for a cpu | Partly | `node_schedstat_waiting_seconds_total{cpu}`: per cpu, all threads together |
| `ran_thread_page_faults_total{kind}` | Minor and major page faults | No | cAdvisor has `container_memory_failures_total`, but OpenShift drops it at scrape |

## Cpus (`ai-ran-node-observer`)

For the isolated / `nohz_full` cpus and the cpus the RAN threads may use.

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_cpu_info{isolated,governor,driver,pm_qos_resume_latency_us}` | Isolation, frequency governor and driver, PM QoS resume latency (CRI-O `cpu-c-states` annotation) | Partly | `node_cpu_isolated` lists `/sys/devices/system/cpu/isolated` only, which is empty with `isolcpus=managed_irq,...` (`nohz_full` is not used). Governor: `node_cpu_scaling_governor`, cpufreq collector off by default. PM QoS: no |
| `ran_cpu_frequency_hertz{cpu,isolated}` | Current frequency of every online cpu except the isolated ones (those only with `CPUFREQ_ON_ISOLATED_CPUS=true`). Heat or a power cap lowers all cores' clocks, so the housekeeping cpus show it | Off by default | `node_cpu_scaling_frequency_hertz`: `nodeExporter.collectors.cpufreq.enabled: true`. It reads every cpu, isolated ones included: on Grace that is an IPI into each DU core per scrape |
| `ran_cpu_idle_state_seconds_total{state}` | Time in each idle (C) state | No | node-exporter has no cpuidle collector |
| `ran_cpu_idle_state_disabled{state}` | Whether an idle state is disabled | No | — |
| `ran_cpu_interrupts_total{source,description}` | Interrupts and IPIs per cpu, by source | Off by default | `node_interrupts_total`: `nodeExporter.collectors.interrupts.include: [".*"]`, every cpu and every interrupt (many series on a 72-cpu node) |
| `ran_cpu_softirqs_total{source}` | Softirqs per cpu, by type | Off by default | `node_softirqs_functions_total`: `nodeExporter.collectors.softirqs.enabled: true` |

## Node settings (`ai-ran-node-observer`)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_node_info{kernel,cmdline,isolated,nohz_full,thp}` | Kernel, boot command line, cpu isolation, transparent huge pages | Partly | `node_uname_info` (kernel). Command line, `nohz_full`, THP: no |
| `ran_node_sysctl{name}` | Real-time sysctls (`sched_rt_runtime_us`, `timer_migration`, `perf_event_paranoid`...) | No | node-exporter has a sysctl collector, but OpenShift's monitoring configuration cannot enable it |
| `ran_node_hugepages{size,kind}` | Total and free huge pages of every size | Partly | `node_memory_HugePages_Total` / `_Free`: default size only. `kube_node_status_allocatable{resource=~"hugepages.*"}`: allocatable per size, not free |
| `ran_node_pmu_info{pmu}` | PMUs the kernel exposes | No | — |

## PCIe links (`ai-ran-node-observer`)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_pcie_link_speed_transfers_per_second{pci_address,class,driver,kind}`, `ran_pcie_link_width_lanes{...}` | Link speed and width now and maximum, of NIC, GPU, accelerator and NVMe physical functions | No | node-exporter has no PCIe collector on this version |
| `ran_pcie_aer_errors_total{...,severity}` | AER error totals since boot | No | — (logged by the kernel only) |

About 6 series per device (4 x CX-7 ports, 4 NVMe, GPU on the GH200: ~60).

## NVMe drives (`ran-nvme-observer`, opt-in)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_nvme_info{device,pci_address,model,firmware}` | Drive identification | Yes | `node_nvme_info` |
| `ran_nvme_critical_warning`, `ran_nvme_percentage_used_ratio`, `ran_nvme_available_spare_*` | Health and wear | No | node-exporter does not read SMART; there is no smartctl exporter in OpenShift |
| `ran_nvme_media_errors_total`, `ran_nvme_error_log_entries_total`, `ran_nvme_unsafe_shutdowns_total` | Errors and power losses | No | — |
| `ran_nvme_temperature_celsius`, `ran_nvme_data_{read,written}_bytes_total`, `ran_nvme_power_on_seconds_total` | Temperature, traffic, age | Partly | `node_disk_*` count traffic per block device, not what the drive counts |

## Server BMC (`ran-redfish-observer`, opt-in)

Checked on the cluster with `hw-health-inventory.sh prom`: no `ipmi_*`, `redfish_*` or `node_power_supply*`
series exist, so nothing in OpenShift reports the BMC today.

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
Labels: `node` (set by `REDFISH_NODE`, the server the BMC belongs to), `chassis`, and per metric below.

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_bmc_temperature_celsius{sensor,context}`, `ran_bmc_temperature_critical_celsius` | Inlet air (`Inlet Temp` on Supermicro, context `Intake` elsewhere), CPU, GPU, board, NIC, SSD sensors, with the vendor's critical threshold | Partly | `node_hwmon_temp_celsius` (in-band sensors only, no inlet air, no thresholds on Grace) |
| `ran_bmc_temperature_headroom_celsius{sensor}` | Grace / Hopper `TempLimit` sensors: degrees left before thermal throttling (below 0: throttling) | No | — |
| `ran_bmc_fan_speed_rpm{fan}` (`_ratio` when the BMC reports percent) | Fan speed | No | — |
| `ran_bmc_psu_power_watts{psu,direction}`, `ran_bmc_power_consumed_watts{control}` | Power supply input / output, power drawn by the server | No | DCGM reports GPU power only |
| `ran_bmc_health{kind,name}` | 0 OK, 1 Warning, 2 Critical per system, chassis, sensor, fan, power supply (absent parts skipped) | No | — |
| `ran_bmc_log_entries{owner,log,level}` | Event log entries by severity: `Log1` (SEL), `CPERLog` (firmware hardware-error records on Grace), `PostCodes`; `owner` is `Managers/1` or `Systems/1` | No | — (EDAC and AER cover some memory and PCIe errors in-band) |
| `ran_bmc_system_info{model,bios,power_state}`, `ran_bmc_manager_info{firmware}` | Server model, BIOS and BMC firmware | No | — |
| `ran_bmc_up`, `ran_bmc_walk_seconds` | Whether the last Redfish walk succeeded, and how long it took (stops at `REDFISH_BUDGET`, 40 s) | No | — |

About 110 series on the Supermicro ARS-111GL-NHR GH200 (measured: 20 temperature sensors, 9 fans,
2 power supplies, 43 health values, 8 log counts), one walk a minute.

## Hardware counters (`ran-pmu-observer`)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_pmu_cpu_events_total{cpu,isolated,event}` | Core PMU per cpu: cycles, instructions, L1D/L2D refills, last-level cache reads and read misses | No | node-exporter has a perf collector, but OpenShift's monitoring configuration cannot enable it (and it needs `CAP_PERFMON`) |
| `ran_pmu_uncore_events_total{pmu,event}` | Grace: memory read/write traffic and system-level cache per socket (SCF PMU); GPU reads/writes of CPU memory over NVLink-C2C | No | The DCGM exporter reports the GPU's own counters, not the CPU socket's memory or cache |

## Fronthaul NICs (`ran-nic-observer`)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_nic_vf_info{interface,vf,pci_address,mac}` | VFs of each PF, PCI address and MAC | Off by default | `sriov_vf_*` and `sriov_kubepoddevice` (VF to pod) of the SR-IOV network metrics exporter: enable it in the `SriovOperatorConfig` (feature gate `metricsExporter`) |
| `ran_nic_vf_packets_total{direction}` | Packets per VF, as the PF counts them | Off by default | `sriov_vf_rx_packets`, `sriov_vf_tx_packets` (same exporter) |
| `ran_nic_vf_bytes_total{direction}` | Bytes per VF | Off by default | `sriov_vf_rx_bytes`, `sriov_vf_tx_bytes` (same exporter) |
| `ran_nic_vf_dropped_total{direction}` | Drops per VF | Off by default | `sriov_vf_rx_dropped`, `sriov_vf_tx_dropped` (same exporter) |
| `ran_nic_port_stat_total{interface,stat}` | Physical port counters (`ethtool -S`), filtered to drops, errors, pause, physical packets | Off by default | `node_ethtool_*`: `nodeExporter.collectors.ethtool.enabled: true`, every counter of every interface (hundreds per mlx5 port). `node_network_receive_*` (default) counts only the PF's kernel traffic, not the VFs' DPDK traffic |
| `ran_nic_port_info{interface,driver,pci_address,operstate,speed}` | Port driver, PCI address, state, speed | Partly | `node_network_info` (state, MAC), `node_network_speed_bytes`. Driver and PCI address: no |
| `ran_nic_carrier_changes_total{interface}` | Link up/down transitions | Yes | `node_network_carrier_changes_total` (node-exporter netclass collector, on by default) |
| `ran_nic_optics_info{vendor,part_number}` | SFP/QSFP module identification | No | — |
| `ran_nic_optics_temperature_celsius` | Module temperature | No | — |
| `ran_nic_optics_voltage_volts` | Module supply voltage | No | — |
| `ran_nic_optics_tx_bias_amperes{lane}` | Laser bias current | No | — |
| `ran_nic_optics_tx_power_watts{lane}` | Transmitted optical power | No | — |
| `ran_nic_optics_rx_power_watts{lane}` | Received optical power | No | — |

## DU metrics endpoint (OAI `nr-softmodem`, `metrics.port`)

Added to OAI for this work (`metrics-develop.patch`) and scraped by the DU chart's PodMonitor, so the
series carry the DU's own `namespace` and `pod`. A SCHED_OTHER, nice-19 thread on the DU's
housekeeping cpus serves them; the slot path only does relaxed atomic increments (about 40 ns a slot).

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `oai_l1_slot_tick_to_done_seconds{gnb,direction}` (histogram) | From the RU slot tick to the end of that slot's processing, DL and UL | No | — (OAI's `-q` statistics are console only and cost real-time time) |
| `oai_l1_slot_processing_seconds{gnb,stage,thread}` (histogram) | Processing time per stage: `mac_scheduler`, `dl_l1`, `ul_l1`, and the thread that runs it | No | — |
| `oai_du_slot_budget_seconds{direction}` | Time from the tick to the deadline: `(sl_ahead - 1) x slot - T1a_max_up` (7.2, DL) | No | — |
| `oai_l1_slots_over_budget_total{gnb,direction}` | DL slots whose tick-to-done exceeded the budget (exact count, one compare per slot) | No | — |
| `oai_fh_rx_packets_total{port,timing}` | UL U-plane packets `on_time`, `early`, `late` (xran counters) | No | — |
| `oai_fh_packets_total{port,direction}`, `oai_fh_rx_errors_total{port,cause}` | Fronthaul packets sent / received; drops and errors by cause | No | — |
| `oai_fh_window_seconds{port,window}` | The O-RAN delay windows of each RU (T1a, Ta4) | No | — |
| `oai_du_info{numerology,n_rb_dl,tx_antennas,rx_antennas,split,ldpc,...}`, `oai_du_slot_duration_seconds`, `oai_du_slots_ahead` | DU configuration that sets its deadlines | No | — |
| `oai_build_info{branch,commit,date}`, `oai_metrics_scrape_duration_seconds` | OAI build; time to answer a scrape | No | — |

About 150 series per DU (two histograms of 23 series per label set), scraped every 15 s.

## The exporter itself

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_observer_read_errors_total{what}` | Files or counters it could not read (SELinux, permissions, seccomp) | No | — |
| `ran_observer_scrape_seconds` | Time to collect the metrics | Partly | `scrape_duration_seconds` of the target (includes the network) |

## Runs (recording rules, `alerts.yaml`)

| Metric | Labels | Meaning |
|---|---|---|
| `ran_run_info` | `pod_uid`, `ran_pod`, `ran_namespace`, `node`, `created_by_name` | 1 for every pod that runs RAN threads: one series per run (a new pod is a new run) |
| `ran_run_container_info` | `ran_pod`, `ran_namespace`, `container`, `image`, `container_id` | Image of each container of a run; `container_id` changes on a container restart |
| `ran_run_start_time_seconds` | `ran_pod`, `ran_namespace` | Pod start time (Unix seconds) |

Join any `ran_thread_*` series to its run with `* on (pod_uid) group_left (ran_pod) ran_run_info`.

## DU outcome (recording rules, `alerts.yaml`, group `ran-du`)

One name per signal for every RAN stack, with `source="oai|aerial"` and the run as `ran_namespace` /
`ran_pod`. Inputs: OAI's metrics endpoint and Aerial's cuphycontroller metrics, scraped from the DU pod.

| Rule | What it is | OAI | Aerial |
|---|---|---|---|
| `ran_du:tick_to_done_p99_seconds{direction}` | p99 from the RU slot tick to the end of the slot's processing | `oai_l1_slot_tick_to_done_seconds` | — |
| `ran_du:slot_budget_seconds{direction}` | Time from the tick to the deadline | `oai_du_slot_budget_seconds` (7.2, DL) | — (no budget metric) |
| `ran_du:deadline_margin_ratio{direction}` | `1 - p99 / budget`: 1 idle, 0 at the budget | DL, 7.2 | — |
| `ran_du:slots_over_budget:rate2m{direction}` | Slots that missed the budget, /s (exact, not from buckets) | `oai_l1_slots_over_budget_total` | — |
| `ran_du:slot_processing_p99_seconds{channel}` | p99 GPU processing of a slot per channel | — | `aerial_cuphycp_slot_processing_duration_us` |
| `ran_du:ul_packets_outside_window:rate2m{timing}` | UL U-plane packets late / early, /s | `oai_fh_rx_packets_total` | `aerial_cuphycp_{late,early}_uplane_rx_packets_total` |
| `ran_du:lost_prbs:rate2m` | UL PRBs lost, /s | — | `aerial_cuphycp_uplane_lost_prb_total` |
| `ran_du:network_bytes:rate2m{direction}` | Load proxy: bytes/s on the RAN pod's kernel interfaces (F1-U / N3), not the DPDK fronthaul | cAdvisor | cAdvisor |

## Used by the dashboards and the lab page, not collected by this project

The dashboards, alerts and lab page also use metrics OpenShift already has:

| Metric | From |
|---|---|
| `openshift_ptp_offset_ns`, `openshift_ptp_max_offset_ns`, `openshift_ptp_clock_state` | PTP operator. `clock_state` of ptp4l reaches 1 (locked) only when ptp4l prints a `master offset` line per sync: `summary_interval` in the PtpConfig at or below the sync interval (e.g. `-4`) |
| `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO`, `DCGM_FI_DEV_BOARD_POWER_WATTS` (dcgm-exporter 4.x names; 3.x: `DCGM_FI_PROF_GR_ENGINE_ACTIVE`, `DCGM_FI_DEV_POWER_USAGE`, both queried) | NVIDIA GPU operator (DCGM exporter) |
| `DCGM_FI_DEV_ROW_REMAP_FAILURE`, `DCGM_FI_DEV_ECC_DBE_VOL_TOTAL`, `DCGM_FI_DEV_UNCORRECTABLE_REMAPPED_ROWS`, `DCGM_FI_DEV_XID_ERRORS` | DCGM exporter, once `dcgm-metrics.yaml` is applied (alerts) |
| `node_hwmon_temp_celsius`, `node_hwmon_power_*`, `node_thermal_zone_temp`, `node_edac_*_errors_total` | node-exporter: temperatures, power and power cap, RAM corrected/uncorrected errors (on Grace through `ghes_edac`) |
| `container_cpu_cfs_throttled_periods_total` | cAdvisor (kubelet) |
| `container_cpu_usage_seconds_total`, `container_memory_working_set_bytes`, `pod:container_fs_usage_bytes:sum` (or `container_fs_usage_bytes`) | cAdvisor and OpenShift's own recording rule: CPU, memory and disk of each pod (lab page) |
| `kube_pod_info`, `kube_pod_status_phase`, `kube_pod_container_resource_limits`, `kube_pod_container_resource_requests` | kube-state-metrics: pods on the node, their limits, huge pages and MIG slice requests (`nvidia_com_mig_*`) |
| `DCGM_FI_DEV_FB_USED`, `DCGM_FI_DEV_FB_FREE` | DCGM exporter: memory of each GPU / MIG slice (lab page) |
| `vllm:num_requests_running` | The LLM's vLLM server, when it is scraped (lab page) |
| `aerial_cuphycp_*` | Aerial cuphycontroller, through the `aerial-oai` chart's metrics sidecar |

Turning on a node-exporter collector is done in the `cluster-monitoring-config` ConfigMap of
`openshift-monitoring`, under `config.yaml` → `nodeExporter.collectors`. It applies to every node of
the cluster.

## Volume and storage

A Prometheus series is one metric with one set of labels; storage grows with the number of series
and how often they are scraped (15 s for `ai-ran-node-observer`, `ran-nic-observer` and the DU
endpoint, 30 s for `ran-pmu-observer`, 60 s for `ran-redfish-observer`, 5 min for `ran-nvme-observer`,
set in the ServiceMonitors and the DU chart's PodMonitor).

**Series per node**, estimated for a GH200 node (72 cpus, cpus 4-64 isolated). "Measured" values
come from the cluster's Prometheus; the others are estimates:

| Source | Series | How it scales |
|---|---|---|
| Cpu settings and idle states (`ran_cpu_info`, `ran_cpu_idle_state_*`) | 183 (measured) | 3 per isolated cpu with one idle state (`idle=poll`) |
| Softirqs | 428 (measured) | Per isolated cpu and softirq type with a non-zero count |
| Interrupts | ~300-600 (estimate) | Per isolated cpu and interrupt source with a non-zero count |
| Node settings, PMU list, exporter | ~53 (measured) | Fixed |
| RAN threads | ~450-900 per DU (estimate) | 9 per thread of each watched process; ~50-100 threads per DU |
| NICs | ~100 (measured) | Per PF: port counters kept by `PORT_STATS`, 6 (SFP) or 15 (QSFP) optics; 7 per VF |
| Hardware counters | ~440 | 6 per counted cpu (`PMU_CPUS`, default the non-isolated ones; all 72 with `PMU_ON_ISOLATED_CPUS=true`), plus 8 uncore |
| PCIe links | ~60 | About 6 per device |
| BMC (Redfish, opt-in) | ~110 (measured) | Per sensor, fan, power supply and component of the server |
| NVMe (opt-in) | ~15 per drive | Fixed per drive |
| OAI DU endpoint | ~150 per DU | Fixed per DU |
| Recording rules (`ran_run_*`, `ran_du:*`) | ~20 per DU | Per run and direction |
| **Total** | **~2,500-3,500** | With one or two DUs; the lab page shows the live count |

**Storage.** At 15 s, a series takes 5,760 samples a day (2,880 at 30 s). Prometheus compresses
a sample to about 1-2 bytes. That is about 14-16 million samples a day, i.e. **roughly 15-30 MB of
disk a day** per node, and some MB of memory for the series in the head block. User workload
monitoring keeps 24 h by default (platform monitoring: 15 days), set by `prometheus.retention` in the
`user-workload-monitoring-config` ConfigMap of `openshift-user-workload-monitoring`, so on disk that
is about one day's worth. Ten days would be ten times that.

**Where it is stored.** Without a persistent volume claim, the user workload Prometheus keeps its
data in the pod (`emptyDir`): it is lost when the pod restarts or moves. Check with
`oc -n openshift-user-workload-monitoring get pvc`; to keep the data, set
`prometheus.volumeClaimTemplate` in the same ConfigMap (the size from the numbers above).
See "Modifying retention time for Prometheus metrics data" and "Configuring persistent storage" in
the OpenShift monitoring documentation.

**Churn.** Thread series carry `pid` and `tid`: each DU restart starts a new set of ~450-900
series, and the old ones stay in storage until retention removes them. Restarting the DU often
adds index and memory, not much disk.

**Measuring it on the cluster** (Observe → Metrics):

```promql
# series per target, i.e. per collector and node
sum by (job, node) (scrape_samples_scraped{namespace="ai-ran-node-observer"})
# the largest metrics
topk(15, count by (__name__) ({namespace="ai-ran-node-observer"}))
# series held by the user workload Prometheus, all projects together
prometheus_tsdb_head_series{namespace="openshift-user-workload-monitoring"}
# bytes per sample and disk used, as that Prometheus measures them
rate(prometheus_tsdb_compaction_chunk_size_bytes_sum{namespace="openshift-user-workload-monitoring"}[6h])
  / rate(prometheus_tsdb_compaction_chunk_samples_sum{namespace="openshift-user-workload-monitoring"}[6h])
prometheus_tsdb_storage_blocks_bytes{namespace="openshift-user-workload-monitoring"}
```

**Reducing it**, from the largest:

| Knob | Effect |
|---|---|
| ServiceMonitor `interval` (15 s → 30 s or 60 s) | Halves or quarters every sample count; PTP jumps are still caught by `openshift_ptp_max_offset_ns` |
| `PMU_CPUS` (e.g. only some cpus) | 6 series less per cpu not counted |
| `WATCH_PROCESSES` | Only the processes you need |
| `PORT_STATS` | Fewer port counters per PF |
| Remove a collector from `kustomization.yaml` | All of its series |
