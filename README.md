<!-- SPDX-License-Identifier: MIT -->

# ai-ran-node-observer

A read-only node exporter for what decides whether a DU meets its slot deadline, and that the
OpenShift platform exporters do not show. It feeds OpenShift's own monitoring: the metrics are
in **Observe → Metrics** next to the DCGM (GPU), PTP and cAdvisor ones, and the
dashboards are in **Observe → Dashboards**: **RAN node: overview** (start here), **RAN node: threads
and settings**, **RAN node: isolated cpus**, **RAN node: fronthaul and PTP**, **RAN node: hardware
counters and GPU** and **RAN node: server (BMC)**. No Grafana is needed.

**RAN node: overview** answers "is the node giving this DU what it needs, and where do I look?" on one
time axis, for a node and a RAN pod: which sources are collected (an empty panel means missing data, not
health), the DU outcome (deadline margin, slots over budget, UL packets late/early, lost PRBs, load),
the timing conditions (real-time threads waiting for a cpu, GPU / MIG slice contention), fronthaul and
PTP, and hardware (delivered cpu clock, health checks). Each row names the dashboard to drill into. A
signal that moves with a DU symptom is a lead, not a proof. DU outcome needs the DU's own metrics in
Prometheus: OAI's endpoint (`--metrics.port`, scraped by a PodMonitor on the DU pod) or Aerial's
(aerial-oai chart); OCUDU does not export Prometheus metrics yet.

A second DaemonSet, `ran-nic-observer` (same script, `COLLECTORS=nic`), reports the fronthaul
NICs: packets, bytes and drops of every VF, the physical port counters, and the SFP/QSFP optics.
A third, `ran-pmu-observer` (`COLLECTORS=pmu`), reads hardware counters: instructions per cycle
and L1D/L2D/last-level cache misses of each cpu, and on Grace the memory traffic and system-level
cache of each socket.
An opt-in fourth, `ran-nvme-observer` (`COLLECTORS=nvme`, privileged), reads the SMART / health log
of the NVMe drives.
An opt-in fifth, `ran-redfish-observer` (`COLLECTORS=redfish`, a Deployment with no privileges),
reads the server's BMC over Redfish with a read-only account: inlet air and component temperatures,
fans, power supplies, component health, firmware and the event log.
Alerts (`alerts.yaml`) fire on PTP jumps or loss of lock, fronthaul drops, link flaps,
preempted real-time threads, and ageing or failing hardware (PCIe links below their maximum or
reporting errors, NVMe and GPU memory errors, failed fans or power supplies, temperatures near
their critical threshold, new critical BMC events), in **Observe → Alerting**.

It works for any RAN stack: OAI (`nr-softmodem`), OCUDU (`odu`, `gnb`), Aerial (`cuphycontroller*`).
The DU's own metrics (slot timing against its budget, fronthaul packets on time / late) come from
the DU itself: OAI's Prometheus endpoint (`oai_*`, added for this work, enabled by the DU chart's
`config.metricsPort` and scraped by its PodMonitor) and Aerial's cuphycontroller metrics. The
recording rules of `alerts.yaml` put them next to the node's evidence (`ran_du:*`).

A lab overview page (`demo-site/`, an OpenShift Route) shows the radios, the DU server, each DU pod
with its MIG slice and slot timing, how the data is collected, and every metric family with its
live series count; see "Lab overview page".

## What it exports

| Metric | What it shows |
|---|---|
| `ran_thread_info{process,thread,policy,cpus_allowed,pod_uid}` | Every thread of the RAN processes, its scheduling policy and pinning |
| `ran_thread_rt_priority`, `ran_thread_last_cpu` | Real-time priority, cpu it last ran on |
| `ran_thread_context_switches_total{kind}` | `involuntary` = preempted; a deadline thread should stay at 0 |
| `ran_thread_runqueue_wait_seconds_total` | Time runnable but waiting for a cpu |
| `ran_thread_cpu_seconds_total`, `ran_thread_page_faults_total{kind}` | Cpu time, minor/major faults |
| `ran_cpu_interrupts_total{cpu,source,description}` | Interrupts and IPIs on the RAN and isolated cpus, by source |
| `ran_cpu_softirqs_total{cpu,source}` | Softirqs on those cpus (TIMER, SCHED, RCU... are kernel noise) |
| `ran_cpu_info{cpu,isolated,governor,driver,pm_qos_resume_latency_us}` | Cpu settings, e.g. whether the CRI-O power annotations took effect |
| `ran_cpu_frequency_hertz{cpu,isolated}`, `ran_cpu_idle_state_*` | Frequency of every non-isolated cpu (isolated ones opt-in), idle state residency and whether states are disabled |
| `ran_node_info{kernel,cmdline,isolated,nohz_full,thp}`, `ran_node_sysctl{name}` | Kernel, boot command line, isolation, real-time sysctls |
| `ran_node_hugepages{size,kind}`, `ran_node_pmu_info{pmu}` | Huge pages; PMUs available for memory bandwidth / cache counters |
| `ran_pcie_link_speed_transfers_per_second{pci_address,class,driver,kind}`, `ran_pcie_link_width_lanes{...,kind}` | PCIe link of each NIC, GPU, accelerator (FEC) and NVMe physical function: `kind="current"` vs `"max"`. A link that trained down (x16 → x8, Gen5 → Gen4) after reseating or with an ageing connector |
| `ran_pcie_aer_errors_total{...,severity}` | PCIe errors the device reported (AER) since boot: `correctable` (retried, a link going bad), `nonfatal`, `fatal` |
| `ran_observer_read_errors_total{what}` | Files it could not read (see SELinux below) |

Recording rules (`alerts.yaml`, `ran-runs`) name the RAN pod of each thread: `ran_run_info{pod_uid,ran_pod,ran_namespace}`, `ran_run_container_info{image,container_id}`, `ran_run_start_time_seconds`; see `METRICS.md`.

`ran-nic-observer`, for the SR-IOV PFs (or the interfaces in `NIC_INTERFACES`):

| Metric | What it shows |
|---|---|
| `ran_nic_vf_info{interface,vf,pci_address,mac}` | VFs of each PF; `pci_address` is the one in the DU config (e.g. `dpdk_devices`) |
| `ran_nic_vf_packets_total`, `ran_nic_vf_bytes_total`, `ran_nic_vf_dropped_total` `{direction}` | Per-VF traffic and drops as the PF counts them (`ip -s link show <pf>`) |
| `ran_nic_port_stat_total{interface,stat}` | Port counters (`ethtool -S`, filtered by `PORT_STATS`): on mlx5 `rx_packets_phy`, `rx_discards_phy` (dropped by the NIC), `rx_crc_errors_phy`, `rx_out_of_buffer`, pause frames... |
| `ran_nic_port_info`, `ran_nic_carrier_changes_total` | Driver, PCI address, state, speed; link up/down transitions |
| `ran_nic_optics_{temperature_celsius,voltage_volts,tx_bias_amperes,tx_power_watts,rx_power_watts}` | Optics diagnostics (`ethtool -m`), per lane; the dashboard shows power in dBm |
| `ran_nic_optics_info{vendor,part_number}` | Module identification |

`ran-pmu-observer`:

| Metric | What it shows |
|---|---|
| `ran_pmu_cpu_events_total{cpu,isolated,event}` | Core PMU counts of a cpu (`PMU_EVENTS`; Grace defaults: `cpu_cycles`, `inst_retired`, `l1d_cache_refill`, `l2d_cache_refill`, `ll_cache_rd`, `ll_cache_miss_rd`) |
| `ran_pmu_uncore_events_total{pmu,event}` | Grace SCF PMU per socket: `cmem_rd_data` (32-byte beats read from memory), `cmem_wr_total_bytes`, `scf_cache` and `scf_cache_refill` (system-level cache requests and misses). On Grace Hopper, NVLink-C2C PMUs: `rd_bytes_loc`/`wr_bytes_loc`, the GPU reading/writing CPU memory (`nvidia_nvlink_c2c0_pmu_*`: ATS-translated, e.g. system-allocated or managed memory; `c2c1`: not translated) |

The dashboard turns these into IPC, misses per 1000 instructions and the last-level read miss
ratio of each isolated cpu, and memory GB/s and system-level cache refill ratio of each socket
(formulas from NVIDIA's Grace performance tuning guide).

**Per container?** Core counters count everything on a cpu. A DU with Guaranteed QoS and
`cpu-load-balancing.crio.io: disable` has its cpus to itself, so the counters of its cpus are the
DU's (`ran_thread_info{cpus_allowed}` tells which cpus those are). Counting per cgroup instead
would need the host cgroup filesystem mounted into the pod. The system-level cache and memory
counters belong to the whole socket: there is no per-container split of them on this kernel
(Arm MPAM, which partitions and monitors the shared cache per workload, is not in RHCOS 5.14).

`ran-nvme-observer` (opt-in, `nvme-observer.yaml`), per NVMe controller, from its SMART / health log:

| Metric | What it shows |
|---|---|
| `ran_nvme_info{device,pci_address,model,firmware}` | Drive identification |
| `ran_nvme_critical_warning` | Bit field, 0 is healthy (spare low, temperature, reliability degraded, read-only, backup failed) |
| `ran_nvme_percentage_used_ratio` | Share of the rated write endurance used (can exceed 1) |
| `ran_nvme_available_spare_ratio`, `ran_nvme_available_spare_threshold_ratio` | Spare blocks left, and the level the drive warns at |
| `ran_nvme_media_errors_total`, `ran_nvme_error_log_entries_total`, `ran_nvme_unsafe_shutdowns_total` | Unrecovered data errors, error log entries, power losses |
| `ran_nvme_temperature_celsius`, `ran_nvme_data_{read,written}_bytes_total`, `ran_nvme_power_on_seconds_total` | Composite temperature, traffic, age |

`ran-redfish-observer` (opt-in, `redfish-observer.yaml`, deployment in step 5 below), from the
BMC's Redfish API (DMTF schema; tested on the Supermicro ARS-111GL-NHR GH200 BMC). It sends only
GETs, at most one walk a minute (cached for the second Prometheus replica). Its log reports the first walk (`up, N series in T s` or `DOWN` with
the reason), every change between up and down, failed requests and requests slower than 3 s.
A walk stops after `REDFISH_BUDGET` (40 s) so that a slow BMC does not exceed the scrape timeout;
`ran_bmc_walk_seconds` shows how long it took.

| Metric | What it shows |
|---|---|
| `ran_bmc_up` | 1 if the last Redfish walk succeeded (0: network, account or certificate) |
| `ran_bmc_temperature_celsius{chassis,sensor,context}`, `ran_bmc_temperature_critical_celsius` | Temperatures (inlet air: sensor `Inlet Temp` on Supermicro, context `Intake` elsewhere) and the vendor's critical threshold |
| `ran_bmc_temperature_headroom_celsius{chassis,sensor}` | Grace / Hopper: degrees left before thermal throttling (NVIDIA `TempLimit` sensors; below 0 means throttling) |
| `ran_bmc_fan_speed_rpm{chassis,fan}` (or `_ratio`) | Fan speed |
| `ran_bmc_power_consumed_watts{chassis,control}`, `ran_bmc_psu_power_watts{chassis,psu,direction}` | Power drawn by the server, per power supply input and output |
| `ran_bmc_health{kind,name}` | 0 OK, 1 Warning, 2 Critical, per system, chassis, sensor, fan and power supply (absent parts skipped) |
| `ran_bmc_log_entries{owner,log,level}` | Event log entries by severity, per log: `Log1` (SEL), `CPERLog` (firmware hardware-error records on Grace), `PostCodes` |
| `ran_bmc_system_info{model,bios,power_state}`, `ran_bmc_manager_info{firmware}` | Server model, BIOS and BMC firmware |

**PCIe on Grace Hopper.** The GPU talks to the CPU over NVLink-C2C; its PCIe function is a x1 stub
that also lowers its speed when idle, so the `PcieLinkDegraded` alert ignores GPU speed. Integrated
devices without a link (on-chip GPUs, Wi-Fi) are skipped.

Optics are decoded for SFP/SFP28 (SFF-8472) and QSFP/QSFP28 (SFF-8636/8436) modules. CMIS modules
(QSFP-DD, QSFP112) are not read through this kernel interface and are skipped.

What only the DU sees stays on the application side: drops because the DU did not drain its
queues in time (`rx_out_of_buffer` of the VF itself, DPDK `imissed`) and O-RAN late/early packets.

PTP comes from the PTP operator's own metrics; the dashboard and alerts use
`openshift_ptp_max_offset_ns` (largest offset of each ptp4l/phc2sys summary interval, so jumps
between two scrapes are not missed), `openshift_ptp_offset_ns` and `openshift_ptp_clock_state`.

Thread metrics carry the pod UID; to see pod names, join with kube-state-metrics:

```promql
rate(ran_thread_context_switches_total{kind="involuntary"}[2m])
  * on(pod_uid) group_left(pod, namespace) label_replace(kube_pod_info, "pod_uid", "$1", "uid", "(.*)")
```

## Files

| File | What it is |
|---|---|
| `exporter.py` | The exporter (Python standard library only): node, nic, pmu, nvme and redfish collectors |
| `observer.yaml` | Namespace `ai-ran-node-observer`, SCC, service account, DaemonSet, Service, ServiceMonitor of the node collector |
| `nic-observer.yaml` | Same for the nic collector (`ran-nic-observer`), with its own SCC |
| `pmu-observer.yaml` | Same for the pmu collector (`ran-pmu-observer`), with its own SCC |
| `nvme-observer.yaml` | Opt-in: the nvme collector (`ran-nvme-observer`), privileged; `oc apply -f` it separately |
| `redfish-observer.yaml` | Opt-in: the redfish collector (`ran-redfish-observer`), BMC over Redfish; needs the `ran-redfish` Secret |
| `demo-site/` | Lab overview page as an OpenShift Route (`oc apply -k demo-site`): `site.py`, `index.html`, `site-config.json` |
| `dcgm-metrics.yaml` | Opt-in: DCGM exporter metrics list with the GPU health fields, for the GPU operator's ClusterPolicy |
| `alerts.yaml` | PrometheusRule: PTP, fronthaul drops, link flaps, preempted real-time threads, hardware health |
| `dashboard-overview.json`, `dashboard-threads.json`, `dashboard-cpu.json`, `dashboard-fronthaul.json`, `dashboard-hardware.json`, `dashboard-server.json` | The console dashboards: the overview, then the five detail pages |
| `kustomization.yaml` | Puts it all together: `exporter.py` and the dashboards become ConfigMaps |
| `METRICS.md` | Every metric, and whether OpenShift collects it already |
| `CONTRIBUTING.md` | How to contribute and test without OpenShift; authors |
| `Containerfile`, `build.yaml` | Optional: an image with the script inside (see below) |

## Image

No image has to be built. The DaemonSets run Red Hat's stock `registry.access.redhat.com/ubi9/ubi`
image, which has `python3`, and mount `exporter.py` from the `ai-ran-node-observer-script` ConfigMap at
`/opt/ai-ran-node-observer`. Changing the script is `oc apply -k .` and a rollout restart, no rebuild.

## Lab overview page

`demo-site/` is a single page for visitors and new users: the three radios on 10 Gb/s fiber to the
fronthaul switch, 100 Gb/s to the DU server, the DU server with the
health of the server (inlet air, CPU / GPU temperature and headroom, fans and power supplies, PTP),
each DU pod with its MIG slice, GPU use, slot timing and container resources (CPU and memory
against its limits, huge pages, disk, GPU memory), the LLM, and the CU and core server on the
other cluster (drawn for context, not measured). Below the lab, a diagram of how the data is
collected (sources, collectors, Prometheus, where it is shown) and a table of every metric family
this work adds, with what OpenShift gives without it and the number of series collected now. It
reads the same metrics as the dashboards.

Deploy it with step 6 of "Deploy on OpenShift". The page computes the DU values from the DUs' own metrics (`oai_*`, `aerial_cuphycp_*`), so it
does not need the recording rules or their namespace exemption. The page's server runs a fixed list of PromQL queries (none come from the browser) with a service
account bound to `cluster-monitoring-view` (read-only), at most once every 15 seconds. The Route
is open to anyone who can reach the cluster's router. A DU card shows the pod that publishes that DU's
own metrics (`oai_du_info`, Aerial's), or else the first running pod in its `namespace` whose name
matches its `pod` pattern in `demo-site/site-config.json`; a pod goes to one card only. The page's
"Pods running on this server" section lists what it found. After editing the configuration (names,
radios, patterns), run
`oc apply -k demo-site` and `oc -n ai-ran-node-observer rollout restart deploy/ai-ran-lab-site`.
The PTP state is "Locked" when ptp4l and phc2sys are; other PTP processes (ts2phc) are listed beside it.
Try it without a cluster: `python3 demo-site/site.py --mock demo-site/mock-status.json`, then open
http://localhost:8080 (sample values).

## Deploy on OpenShift

Everything below needs cluster-admin: it creates SCCs, a namespace, cluster roles and the dashboard
ConfigMaps in `openshift-config-managed`. Steps 1 and 2 are the base; 3 to 6 are independent
add-ons, deploy the ones you need. Run the commands from this directory.

| Step | What | Gives |
|---|---|---|
| 1 | User workload monitoring | Prometheus scrapes this project and evaluates its rules |
| 2 | `oc apply -k .` | node, nic and pmu collectors, alerts, recording rules, the 6 dashboards |
| 3 | `dcgm-metrics.yaml` | GPU health fields (XID, ECC, row remapping, throttling) |
| 4 | `nvme-observer.yaml` | NVMe wear and errors (privileged) |
| 5 | `redfish-observer.yaml` | Server BMC: temperatures, fans, power supplies, event logs |
| 6 | DU chart and `demo-site` | The DU's own metrics, and the lab overview page |

**Upgrading from `ran-node-observer`** (the project's old name): remove the old copy first, or both
scrape the node:

```bash
oc delete ns ran-node-observer
oc delete scc ran-node-observer
oc delete clusterrole ran-node-observer-scc
oc -n openshift-config-managed delete cm ran-node-observer-overview ran-node-observer-threads \
  ran-node-observer-cpu ran-node-observer-fronthaul ran-node-observer-hardware --ignore-not-found
```

**1. User workload monitoring** (once per cluster). Look at the existing configuration first: the
keys below are added to it, never replace it.

```bash
oc -n openshift-monitoring get configmap cluster-monitoring-config -o yaml
# no such ConfigMap: create it
oc -n openshift-monitoring create configmap cluster-monitoring-config \
  --from-literal=config.yaml='enableUserWorkload: true'
# it exists: add the line "enableUserWorkload: true" under data.config.yaml
oc -n openshift-monitoring edit configmap cluster-monitoring-config
oc -n openshift-user-workload-monitoring get pods     # prometheus-user-workload-* and thanos-ruler-* Running
```

The recording rules (`ran-runs`, `ran-du`) join series of other namespaces: kube-state-metrics and
the DU pods' own metrics. Rules of a user namespace see only their own namespace unless it is
exempted, in `user-workload-monitoring-config` (created by step 1; add the key to its
`config.yaml`):

```bash
oc -n openshift-user-workload-monitoring edit configmap user-workload-monitoring-config
#   data:
#     config.yaml: |
#       namespacesWithoutLabelEnforcement: [ai-ran-node-observer]
```

Without it the collectors and most dashboard panels work, but `ran_run_info` and the `ran_du:*`
series stay empty (the overview's DU outcome row, the run selector of the threads dashboard).

**2. The observer:**

```bash
oc apply -k .
```

This creates the `ai-ran-node-observer` namespace; the `ai-ran-node-observer` (node),
`ran-nic-observer` and `ran-pmu-observer` DaemonSets with their SCCs, Services and ServiceMonitors;
the alerts and recording rules; and the six "RAN node: …" console dashboards. To leave a part out,
remove it from `kustomization.yaml`: `nic-observer.yaml` (no NIC/optics metrics, no `NET_ADMIN`),
`pmu-observer.yaml` (no hardware counters, no `PERFMON`, no `spc_t`) or `alerts.yaml`.

**3. GPU health (optional):** change the DCGM exporter's metrics list as described in "GPU health
(DCGM)" below. The GPU panels work without it; the `GpuMemoryFailing` and `GpuXidError` alerts need it.

**4. NVMe drives (optional, privileged):**

```bash
oc apply -f nvme-observer.yaml
```

**5. Server BMC over Redfish (optional).** Needs a pod-to-BMC network path and a **read-only** BMC
account (Supermicro: a user with the "Operator" or "ReadOnly" role, not ADMIN):

```bash
# the BMC's certificate (self-signed on Supermicro); compare its fingerprint with the BMC web page
openssl s_client -connect <bmc-address>:443 </dev/null 2>/dev/null | openssl x509 > bmc.crt
openssl x509 -in bmc.crt -noout -fingerprint -sha256
oc -n ai-ran-node-observer create secret generic ran-redfish \
  --from-literal=url=https://<bmc-address> --from-literal=username=<read-only user> \
  --from-literal=password=<password> --from-file=ca.crt=bmc.crt
# set REDFISH_NODE in redfish-observer.yaml to the node this BMC belongs to, then
oc apply -f redfish-observer.yaml
oc -n ai-ran-node-observer logs -f deploy/ran-redfish-observer   # "redfish: up, N series in T s"
```

One Deployment per BMC: for a second server, copy the file with another name, Secret and
`REDFISH_NODE`.

**6. The DU's metrics and the lab page.**

*DU metrics.* OAI exports them with the metrics endpoint patch (`metrics-develop.patch`, in the DU
image). In the `duranta-oai-du-fhi72` chart, `config.metricsPort: 9090` (default) sets
`metrics.port`, adds the `metrics` container port and a PodMonitor (`podMonitor.enabled`); set it
to `0` for an image without the endpoint. Redeploy the DU (`helm upgrade`), then in Observe →
Targets the `duranta-oai-du-fhi72` target is Up and `oai_du_info` answers in Observe → Metrics.
Aerial's metrics come from the `aerial-oai` chart's metrics sidecar.

*Lab page.* Edit `demo-site/site-config.json` first: `node` (the DU server), the DUs (`name`,
`kind` oai / ocudu / aerial, `namespace`, `pod` name pattern, `radio`), the LLM, and the names of
the switches and the CU site. Then:

```bash
oc apply -k demo-site
oc -n ai-ran-node-observer get route ai-ran-lab -o jsonpath='https://{.spec.host}{"\n"}'
```

It adds a service account bound to `cluster-monitoring-view` (read-only metrics), the page's
Deployment, a Service and an edge-TLS Route open to anyone who can reach the cluster's router.

**PTP prerequisite** (PTP operator, not this project): `openshift_ptp_clock_state`, used by the
dashboards, the alerts and the lab page, reports ptp4l as LOCKED only when ptp4l prints a
`master offset ... s2` line per sync message. In the PtpConfig's `ptp4lConf`, set
`summary_interval` to the sync interval or lower, e.g. `summary_interval -4` for 16 syncs/s. With
`summary_interval 0`, ptp4l prints a one-second `rms ... max ...` summary instead, and after a link
flap or a grandmaster holdover the state stays FREERUN although the clock is in sync. Check with
`openshift_ptp_clock_state{process="ptp4l"}` in Observe → Metrics (1 = locked).

**7. Check:**

```bash
oc -n ai-ran-node-observer get pods -o wide        # one node, nic, pmu observer per node; nvme, redfish, lab site if deployed
oc -n ai-ran-node-observer logs ds/ai-ran-node-observer     # empty when all is well
oc -n ai-ran-node-observer get servicemonitor,prometheusrule,route
```

In the console:

- **Observe → Targets**: the `ai-ran-node-observer`, `ran-nic-observer`, `ran-pmu-observer` (and
  `ran-nvme-observer`, `ran-redfish-observer`, the DU) targets are Up.
- **Observe → Metrics**: `ran_node_info`, `ran_nic_port_info`, `ran_pmu_cpu_events_total`,
  `ran_bmc_up`, `oai_du_info`, `ran_run_info`, `ran_du:deadline_margin_ratio` (the last two need
  the exemption of step 1 and a running DU).
- **Observe → Dashboards**: the six "RAN node: …" dashboards. On the overview, the "Data coverage"
  table shows 1 or 0 for every source.
- **The lab page**: the "Pods running on this server" section at the bottom shows which pod each DU
  card picked.

**Updating** after a change to the script, a dashboard or the page:

```bash
oc apply -k .
oc -n ai-ran-node-observer rollout restart ds/ai-ran-node-observer ds/ran-nic-observer ds/ran-pmu-observer
oc -n ai-ran-node-observer rollout restart deploy/ran-redfish-observer      # if deployed
oc apply -k demo-site && oc -n ai-ran-node-observer rollout restart deploy/ai-ran-lab-site
```

The script and the page ship as ConfigMaps: a running pod keeps the old copy until it restarts.

**Removing it:** `oc delete -k demo-site`, `oc delete -f redfish-observer.yaml`,
`oc delete -f nvme-observer.yaml` (those deployed), then `oc delete -k .`.

## Trying it without a DU

Everything except the RAN thread metrics works without a DU: the cpu, interrupt, softirq, idle,
sysctl and huge page metrics of the node collector, all the NIC, VF and optics metrics, and the
hardware counters (they count whatever runs on each cpu; idle isolated cpus show almost nothing). The
thread metrics follow the processes named in `WATCH_PROCESSES`; to see them without a DU, point it
at any process on the node, for example:

```bash
oc -n ai-ran-node-observer set env ds/ai-ran-node-observer WATCH_PROCESSES='crio|ovs-vswitchd'
# and back: WATCH_PROCESSES='nr-softmodem|odu|gnb|cuphycontroller.*'
```

Without a cluster: `python3 exporter.py --once` prints the metrics of the machine it runs on
(`COLLECTORS=nic` for the NIC ones; `COLLECTORS=pmu` needs root or `CAP_PERFMON`, and on a
non-Grace machine `PMU_CORE`/`PMU_EVENTS` set to its PMU, e.g. `PMU_CORE=cpu PMU_EVENTS=cpu-cycles,instructions`).

## Optional: own image

For clusters that may only pull from their own registry, `Containerfile` builds an image with the
script inside (UBI minimal and `python3`). On OpenShift:

```bash
oc apply -f build.yaml
oc -n ai-ran-node-observer start-build ai-ran-node-observer --from-dir=. --follow
```

Then point the DaemonSets at it by adding to `kustomization.yaml`:

```yaml
images:
  - name: registry.access.redhat.com/ubi9/ubi
    newName: image-registry.openshift-image-registry.svc:5000/ai-ran-node-observer/ai-ran-node-observer
    newTag: latest
```

The ConfigMap is still mounted over `/opt/ai-ran-node-observer`, so `oc apply -k .` keeps updating
the script without a rebuild. With podman elsewhere: `podman build -f Containerfile -t <registry>/ai-ran-node-observer .`

## What it is allowed to do

It only reads `/proc` and `/sys`, on each scrape (every 15 s), and changes nothing. Its SCC
(`observer.yaml`) grants exactly:

- `hostPID`, to see the processes of the other pods;
- non-root user, no capability (all dropped), no privilege escalation, read-only root filesystem,
  `runtime/default` seccomp;
- no host network, IPC, ports or host paths: the container's own `/proc` and `/sys` already show
  the host cpu, interrupt and process files, read-only;
- only ConfigMap volumes, and no service account token.

On single-node clusters with workload partitioning, it runs on the reserved (housekeeping) cpus.

**SELinux.** The pod runs as `container_t` like any pod, with every MCS category
(`s0:c0.c1023`), so that it may read the `/proc` files of the processes of other pods. This works
when the DU pods are `container_t` too, i.e. not privileged. If `ran_observer_read_errors_total`
grows and the thread metrics are missing, the DU pod is probably privileged (`spc_t`); then set
the SCC and pod `seLinuxOptions` to `type: spc_t` — still with no capability and no privilege.

**ran-nic-observer** (`nic-observer.yaml`) needs more, so it has its own SCC: the host network
namespace (to see the PFs), and `CAP_NET_ADMIN` as root, only because the kernel requires that
capability to read a module EEPROM; the exporter only sends netlink link dumps and ethtool "get"
requests. It listens on the node IP only. With `OPTICS=false` you can remove `NET_ADMIN` and
the root requirement from its SCC and DaemonSet.

**ran-pmu-observer** (`pmu-observer.yaml`) has its own SCC too: `CAP_PERFMON` as root, which the
kernel requires to count the events of a whole cpu, and SELinux type `spc_t`: the container
policy has no `perf_event` permission for `container_t`, so a confined pod gets `EACCES`. It stays
unprivileged, with no host namespaces or paths and a read-only root filesystem. Its seccomp profile
is `Unconfined`: the node's CRI-O default profile returns `EPERM` for `perf_event_open` even with
`CAP_PERFMON` (seen on OpenShift 4.22, RHCOS 9.8). Keeping seccomp would need a localhost profile
that allows it, i.e. a file on the node (MachineConfig) or the Security Profiles Operator. The counters only count (no sampling, no buffers): they are opened once and read on each
scrape (every 30 s). The kernel reads a cpu's counters on that cpu, i.e. one inter-processor
interrupt per cpu per scrape. By default the isolated / `nohz_full` cpus (the DU's) are therefore
not counted, and the three isolated-cpu panels of the hardware dashboard stay empty. To count the
DU's cores during an investigation, set `PMU_ON_ISOLATED_CPUS=true` in `pmu-observer.yaml` (or list
the cpus in `PMU_CPUS`, which overrides both); the per-socket memory and cache counters are read
from a housekeeping cpu either way. `ran_observer_read_errors_total{what="perf_event_open"}` counts
counters that could not be opened (SELinux, missing capability, or more events than counters).

**ran-nvme-observer** (`nvme-observer.yaml`) is the only privileged part, which is why it is not
in `kustomization.yaml`. The kernel requires `CAP_SYS_ADMIN` for any NVMe admin command, even a
read, and the pod must open `/dev/nvme*`, which Kubernetes allows only in privileged containers
(there is no `--device`). The code sends one Get Log Page (SMART / health, log 02h) per controller
per scrape, every 5 minutes, and nothing else; `/dev` is mounted read-only. Deploy it with
`oc apply -f nvme-observer.yaml` after `oc apply -k .`, if the drives' wear matters to you (DU logs,
images, the LLM's model files).

**ran-redfish-observer** (`redfish-observer.yaml`) needs no privilege at all: a Deployment under
the default restricted SCC (non-root, no capability, read-only root filesystem), with no access to
the node. It talks to the BMC over HTTPS with the read-only BMC account of the `ran-redfish` Secret,
verifies the BMC's certificate against the pinned `ca.crt` (host name not checked, as BMC
certificates rarely name their address), and sends only GET requests.

**The lab page** (`demo-site/`) reads metrics only: its service account is bound to
`cluster-monitoring-view`, and its server runs a fixed list of queries (nothing typed in the browser
reaches Prometheus). The Route is open to anyone who can reach the cluster's router and shows pod
names, temperatures and DU timing, no credentials. Put it behind the OpenShift login (an OAuth
proxy) if that is too open for your network.

**Frequency of isolated cpus.** On Grace (CPPC), reading the current frequency of a cpu sends it
an inter-processor interrupt to read its activity counters. The exporter therefore does not read
it for isolated / `nohz_full` cpus unless `CPUFREQ_ON_ISOLATED_CPUS=true`.

## GPU health (DCGM)

The GPU operator's DCGM exporter reports a short metrics list by default. `dcgm-metrics.yaml`
replaces it with one that keeps the metrics the dashboards use and adds the signals of an ageing
or failing GPU: clock event (throttle) reasons, time limited by power or temperature, XID errors,
ECC errors and HBM row remapping. The `GpuMemoryFailing` and `GpuXidError` alerts use them.
A list set in the ClusterPolicy replaces the exporter's own, so check what is there first:

```bash
oc get clusterpolicy -o jsonpath='{.items[0].spec.dcgmExporter}{"\n"}'   # no "config": the default list
oc apply -f dcgm-metrics.yaml
oc patch clusterpolicy gpu-cluster-policy --type merge -p '{"spec":{"dcgmExporter":{
  "config":{"name":"ran-dcgm-metrics"},
  "env":[{"name":"DCGM_EXPORTER_COLLECTORS","value":"/etc/dcgm-exporter/dcgm-metrics.csv"}]}}}'
oc logs -n nvidia-gpu-operator -l app=nvidia-dcgm-exporter --tail=20   # a field DCGM does not know stops it
```

If the ClusterPolicy already has a `config`, add the lines of `dcgm-metrics.yaml` to that ConfigMap
instead. With MIG, device fields (clocks, ECC, rows) are per GPU and `DCGM_FI_PROF_*` per instance.

## Not covered yet

- OS noise tracers (`osnoise`, `timerlat`): not in a monitoring DaemonSet on purpose. They are not
  read-only: they start a tracer, and `osnoise` runs a kernel thread on every traced cpu that
  takes it for most of each period, i.e. it would take the DU's cores. Run them once on an idle
  node instead, before deploying the DU, e.g. from `oc debug node/<node>`:
  `chroot /host rtla timerlat top -c 4-64 -d 1m` (if `rtla` is installed on the node).
- The cpu's own view of the CPU-GPU link (Grace reading or writing GPU memory) and the NIC's DMA
  into memory: the SCF and PCIe PMUs have them, not added.

`../rt-fingerprint.sh` remains the one-shot tool for what a scrape cannot give: the gcc each
library was built with, NUMA placement and stdout target of the DU process (they need root or
the process owner).
