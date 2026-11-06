<!-- SPDX-License-Identifier: MIT -->

# ran-node-observer

A read-only node exporter for what decides whether a DU meets its slot deadline, and that the
OpenShift platform exporters do not show. It feeds OpenShift's own monitoring: the metrics are
in **Observe → Metrics** next to the DCGM (GPU), PTP and cAdvisor ones, and the
dashboards are in **Observe → Dashboards**: **RAN node: threads and settings**, **RAN node: isolated
cpus**, **RAN node: fronthaul and PTP** and **RAN node: hardware counters and GPU**. No Grafana is needed.

A second DaemonSet, `ran-nic-observer` (same script, `COLLECTORS=nic`), reports the fronthaul
NICs: packets, bytes and drops of every VF, the physical port counters, and the SFP/QSFP optics.
A third, `ran-pmu-observer` (`COLLECTORS=pmu`), reads hardware counters: instructions per cycle
and L1D/L2D/last-level cache misses of each cpu, and on Grace the memory traffic and system-level
cache of each socket.
Alerts (`alerts.yaml`) fire on PTP jumps or loss of lock, fronthaul drops, link flaps and
preempted real-time threads, in **Observe → Alerting**.

It works for any RAN stack: OAI (`nr-softmodem`), OCUDU (`odu`, `gnb`), Aerial (`cuphycontroller*`).
Application metrics of the DU (slot deadline margin, L1 timings, fronthaul counters, DPDK
telemetry) are out of scope here: collect them from the DU side.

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
| `ran_cpu_frequency_hertz`, `ran_cpu_idle_state_*` | Frequency, idle state residency and whether states are disabled |
| `ran_node_info{kernel,cmdline,isolated,nohz_full,thp}`, `ran_node_sysctl{name}` | Kernel, boot command line, isolation, real-time sysctls |
| `ran_node_hugepages{size,kind}`, `ran_node_pmu_info{pmu}` | Huge pages; PMUs available for memory bandwidth / cache counters |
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
| `exporter.py` | The exporter (Python standard library only), node and nic collectors |
| `observer.yaml` | Namespace `ran-node-observer`, SCC, service account, DaemonSet, Service, ServiceMonitor of the node collector |
| `nic-observer.yaml` | Same for the nic collector (`ran-nic-observer`), with its own SCC |
| `pmu-observer.yaml` | Same for the pmu collector (`ran-pmu-observer`), with its own SCC |
| `alerts.yaml` | PrometheusRule: PTP, fronthaul drops, link flaps, preempted real-time threads |
| `dashboard-threads.json`, `dashboard-cpu.json`, `dashboard-fronthaul.json`, `dashboard-hardware.json` | The four console dashboards |
| `kustomization.yaml` | Puts it all together: `exporter.py` and the dashboards become ConfigMaps |
| `METRICS.md` | Every metric, and whether OpenShift collects it already |
| `CONTRIBUTING.md` | How to contribute and test without OpenShift; authors |
| `Containerfile`, `build.yaml` | Optional: an image with the script inside (see below) |

## Image

No image has to be built. The DaemonSets run Red Hat's stock `registry.access.redhat.com/ubi9/ubi`
image, which has `python3`, and mount `exporter.py` from the `ran-node-observer-script` ConfigMap at
`/opt/ran-node-observer`. Changing the script is `oc apply -k .` and a rollout restart, no rebuild.

## Deploy on OpenShift

Everything below needs cluster-admin: it creates SCCs, a namespace, and the dashboard ConfigMap in
`openshift-config-managed`.

**1. Enable user workload monitoring** (once per cluster), so that Prometheus scrapes the
ServiceMonitors and evaluates the PrometheusRule of this namespace. Look at the existing
configuration first, the key must be added to it, not replace it:

```bash
oc -n openshift-monitoring get configmap cluster-monitoring-config -o yaml
# no such ConfigMap: create it
oc -n openshift-monitoring create configmap cluster-monitoring-config \
  --from-literal=config.yaml='enableUserWorkload: true'
# it exists: add the line "enableUserWorkload: true" under data.config.yaml
oc -n openshift-monitoring edit configmap cluster-monitoring-config
oc -n openshift-user-workload-monitoring get pods     # prometheus-user-workload-* Running
```

**2. Deploy**, from this directory:

```bash
oc apply -k .
```

This creates the `ran-node-observer` namespace, the three SCCs, the three DaemonSets, their Services
and ServiceMonitors, the alerts and the console dashboard. To deploy only part of it, remove
`nic-observer.yaml` (no NIC/optics metrics, no `NET_ADMIN`), `pmu-observer.yaml` (no hardware
counters, no `PERFMON`, no `spc_t`) or `alerts.yaml` from `kustomization.yaml`.

**3. Check**:

```bash
oc -n ran-node-observer get pods -o wide                    # one ran-node-observer, ran-nic-observer and ran-pmu-observer per node
oc -n ran-node-observer logs ds/ran-node-observer           # empty when all is well
oc -n ran-node-observer get servicemonitor,prometheusrule
```

Then in the console: **Observe → Metrics**, query `ran_node_info`, `ran_nic_port_info` and `ran_pmu_cpu_events_total`;
**Observe → Targets**, the three `ran-node-observer` targets are Up; **Observe → Dashboards**,
the four "RAN node: …" dashboards.

Updating the script or dashboard: edit the file, `oc apply -k .`, then
`oc -n ran-node-observer rollout restart ds/ran-node-observer ds/ran-nic-observer ds/ran-pmu-observer`.

Removing it: `oc delete -k .`

## Trying it without a DU

Everything except the RAN thread metrics works without a DU: the cpu, interrupt, softirq, idle,
sysctl and huge page metrics of the node collector, all the NIC, VF and optics metrics, and the
hardware counters (they count whatever runs on each cpu; idle isolated cpus show almost nothing). The
thread metrics follow the processes named in `WATCH_PROCESSES`; to see them without a DU, point it
at any process on the node, for example:

```bash
oc -n ran-node-observer set env ds/ran-node-observer WATCH_PROCESSES='crio|ovs-vswitchd'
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
oc -n ran-node-observer start-build ran-node-observer --from-dir=. --follow
```

Then point the DaemonSets at it by adding to `kustomization.yaml`:

```yaml
images:
  - name: registry.access.redhat.com/ubi9/ubi
    newName: image-registry.openshift-image-registry.svc:5000/ran-node-observer/ran-node-observer
    newTag: latest
```

The ConfigMap is still mounted over `/opt/ran-node-observer`, so `oc apply -k .` keeps updating
the script without a rebuild. With podman elsewhere: `podman build -f Containerfile -t <registry>/ran-node-observer .`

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
interrupt per cpu per scrape. To keep that off the DU's isolated cpus, set
`PMU_CPUS` to the other cpus (e.g. `0-3`); the per-socket memory and cache counters are read from
a housekeeping cpu either way. `ran_observer_read_errors_total{what="perf_event_open"}` counts
counters that could not be opened (SELinux, missing capability, or more events than counters).

**Frequency of isolated cpus.** On Grace (CPPC), reading the current frequency of a cpu sends it
an inter-processor interrupt to read its activity counters. The exporter therefore does not read
it for isolated / `nohz_full` cpus unless `CPUFREQ_ON_ISOLATED_CPUS=true`.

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
