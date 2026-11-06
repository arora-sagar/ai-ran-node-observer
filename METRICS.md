<!-- SPDX-License-Identifier: MIT -->

# Metrics

Every metric the observer exports, compared with what OpenShift monitoring collects by default.

**In OpenShift**, for a cluster with the default monitoring configuration:

- **Yes**: OpenShift already has the same information.
- **Partly**: OpenShift has some of it (node-wide instead of per thread, or per container instead of per
  thread, or some labels only).
- **Off by default**: a collector exists in OpenShift's node-exporter or in an operator, but it is
  disabled; the last column says how to turn it on and what it costs.
- **No**: nothing in OpenShift collects it.

Checked against the node-exporter and cAdvisor configuration of cluster-monitoring-operator and
the node-exporter source (November 2026, OpenShift 4.22).

## Threads of the RAN processes (`ran-node-observer`)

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

## Cpus (`ran-node-observer`)

For the isolated / `nohz_full` cpus and the cpus the RAN threads may use.

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_cpu_info{isolated,governor,driver,pm_qos_resume_latency_us}` | Isolation, frequency governor and driver, PM QoS resume latency (CRI-O `cpu-c-states` annotation) | Partly | `node_cpu_isolated` lists `/sys/devices/system/cpu/isolated` only, which is empty with `isolcpus=managed_irq,...` (`nohz_full` is not used). Governor: `node_cpu_scaling_governor`, cpufreq collector off by default. PM QoS: no |
| `ran_cpu_frequency_hertz` | Current frequency (not on isolated cpus unless `CPUFREQ_ON_ISOLATED_CPUS=true`) | Off by default | `node_cpu_scaling_frequency_hertz`: `nodeExporter.collectors.cpufreq.enabled: true`. It reads every cpu, isolated ones included: on Grace that is an IPI into each DU core per scrape |
| `ran_cpu_idle_state_seconds_total{state}` | Time in each idle (C) state | No | node-exporter has no cpuidle collector |
| `ran_cpu_idle_state_disabled{state}` | Whether an idle state is disabled | No | — |
| `ran_cpu_interrupts_total{source,description}` | Interrupts and IPIs per cpu, by source | Off by default | `node_interrupts_total`: `nodeExporter.collectors.interrupts.include: [".*"]`, every cpu and every interrupt (many series on a 72-cpu node) |
| `ran_cpu_softirqs_total{source}` | Softirqs per cpu, by type | Off by default | `node_softirqs_functions_total`: `nodeExporter.collectors.softirqs.enabled: true` |

## Node settings (`ran-node-observer`)

| Metric | What it shows | In OpenShift | Closest OpenShift metric / how to get it |
|---|---|---|---|
| `ran_node_info{kernel,cmdline,isolated,nohz_full,thp}` | Kernel, boot command line, cpu isolation, transparent huge pages | Partly | `node_uname_info` (kernel). Command line, `nohz_full`, THP: no |
| `ran_node_sysctl{name}` | Real-time sysctls (`sched_rt_runtime_us`, `timer_migration`, `perf_event_paranoid`...) | No | node-exporter has a sysctl collector, but OpenShift's monitoring configuration cannot enable it |
| `ran_node_hugepages{size,kind}` | Total and free huge pages of every size | Partly | `node_memory_HugePages_Total` / `_Free`: default size only. `kube_node_status_allocatable{resource=~"hugepages.*"}`: allocatable per size, not free |
| `ran_node_pmu_info{pmu}` | PMUs the kernel exposes | No | — |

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

## Used by the dashboards, not collected by the observer

The dashboards and alerts also use metrics OpenShift already has:

| Metric | From |
|---|---|
| `openshift_ptp_offset_ns`, `openshift_ptp_max_offset_ns`, `openshift_ptp_clock_state` | PTP operator |
| `DCGM_FI_PROF_GR_ENGINE_ACTIVE`, `DCGM_FI_DEV_POWER_USAGE`, `DCGM_FI_DEV_FB_USED` | NVIDIA GPU operator (DCGM exporter) |
| `container_cpu_cfs_throttled_periods_total` | cAdvisor (kubelet) |

Turning on a node-exporter collector is done in the `cluster-monitoring-config` ConfigMap of
`openshift-monitoring`, under `config.yaml` → `nodeExporter.collectors`. It applies to every node of
the cluster.

## Volume and storage

A Prometheus series is one metric with one set of labels; storage grows with the number of series
and how often they are scraped (15 s for `ran-node-observer` and `ran-nic-observer`, 30 s for
`ran-pmu-observer`, set in the ServiceMonitors).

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
| Hardware counters | ~440 | 6 per counted cpu (`PMU_CPUS`, default all 72), plus 8 uncore |
| **Total** | **~2,000-2,700** | |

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
sum by (job, node) (scrape_samples_scraped{namespace="ran-node-observer"})
# the largest metrics
topk(15, count by (__name__) ({namespace="ran-node-observer"}))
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
| `PMU_CPUS` (e.g. the DU's cpus only) | 6 series less per cpu not counted |
| `WATCH_PROCESSES` | Only the processes you need |
| `PORT_STATS` | Fewer port counters per PF |
| Remove a collector from `kustomization.yaml` | All of its series |
