<!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# AI-RAN-Node-Observer

AI-RAN-Node-Observer helps you see whether a RAN workload is meeting its timing, and look into what was happening on the node when it wasn't.

It puts the DU's own metrics next to CPU scheduling, fronthaul, PTP, GPU and hardware health, all in OpenShift's built-in monitoring (no Grafana, no second Prometheus). It works with Duranta/OAI, Aerial and OCUDU; how many DU metrics you get depends on what each DU exposes.

**Where to look first:** Observe → Dashboards → **RAN node: overview**. From there, open a detail dashboard for threads, isolated CPUs, fronthaul or hardware.

## What it helps you do

1. **See the outcome.** Slot timing, late fronthaul packets, slots in error and the other KPIs the DU reports.
2. **Find likely causes.** Put those outcomes side by side with thread scheduling, noise on isolated CPUs, PTP, NIC drops, cache contention and hardware health, on one time axis. This gives you evidence to follow up; two things moving together does not prove one caused the other.
3. **Check a node before and after a change.** Isolation, pinning, kernel settings and hardware health.

The same metrics can feed an autonomous manager as well as a person.

## How it fits together

```
DU metrics (oai_*, aerial_*, ocudu_*) ──┐                ┌──► recording rules (ran_*) ──► OpenShift dashboards and alerts
Node, NIC, PMU collectors (rt_*) ───────┼──► Prometheus ─┼──────────────────────────────► (they also read the raw metrics)
PTP, GPU, BMC, node-exporter ───────────┘                └──► fixed queries on the raw metrics ──► Unified RAN dashboard
                                                                                                    (optional lab demo)
```

OpenShift already collects a lot (node-exporter, cAdvisor, kube-state-metrics, the PTP, GPU and SR-IOV operators). This project uses that first and only adds what's missing, or what can't be read without disturbing an isolated core. [`METRICS.md`](METRICS.md) shows, metric by metric, what OpenShift
already has.

## Where to start

| I want to… | Go to |
|---|---|
| Check one node and its DU (**the general starting point**) | Observe → Dashboards → **RAN node: overview** |
| Dig into scheduling, isolated CPUs, fronthaul, hardware or the BMC | The matching **RAN node: …** dashboard |
| Show one lab's radios, DUs and server on a single page | The [unified RAN dashboard](#unified-ran-dashboard): an optional demo, laid out for a specific lab |
| Understand a metric, where it comes from, or what it costs | [`METRICS.md`](METRICS.md) |

## What gets installed

| | Part | What you get |
|---|---|---|
| **Default** (`oc apply -k .`) | Node collector (`ai-ran-node-observer`) | Threads of the DU processes, CPUs, kernel settings, PCIe links (`rt_thread_*`, `rt_cpu_*`, `rt_node_*`, `rt_pcie_*`) |
| | `nic-observer` | Fronthaul VFs, ports and optics (`rt_nic_*`) |
| | `pmu-observer` | Hardware counters, cache and, on Grace, NIC DMA per PCIe root port (`rt_pmu_*`, `rt_pcie_dma_*`, `rt_resctrl_*`) |
| | Alerts, recording rules, six dashboards | |
| **Optional** | [DU metrics](#du-metrics) | `oai_*`, `aerial_*`, `ocudu_*` |
| | [GPU health](#gpu-health-dcgm) | Extra DCGM health fields |
| | [NVMe](#nvme-drives) (`nvme-observer`) | Drive health and wear (`rt_nvme_*`) |
| | [Server BMC](#server-bmc-redfish) (`redfish-observer`) | Temperatures, fans, power, event logs (`rt_bmc_*`) |
| | [Unified RAN dashboard](#unified-ran-dashboard) | Lab-specific demo page: radios, DUs and server on one screen |

What each part is allowed to do is under [Permissions](#permissions).

## Quick start

### 1. Before you begin

You need OpenShift 4.22 (tested on a single-node GH200 cluster) and cluster-admin rights: the install creates SCCs, a namespace, cluster roles and dashboard ConfigMaps. Newer OpenShift versions and Intel or AMD servers may work too, but haven't been tested.

**Turn on user workload monitoring** (once per cluster). Add to the existing settings, don't replace them:

```bash
oc -n openshift-monitoring get configmap cluster-monitoring-config -o yaml
# If it doesn't exist, create it:
oc -n openshift-monitoring create configmap cluster-monitoring-config \
  --from-literal=config.yaml='enableUserWorkload: true'
# If it exists, add "enableUserWorkload: true" under data.config.yaml:
oc -n openshift-monitoring edit configmap cluster-monitoring-config
oc -n openshift-user-workload-monitoring get pods     # prometheus-user-workload-* and thanos-ruler-* Running
```

**Let the rules read other namespaces.** The recording rules combine metrics from kube-state-metrics and the DU pods, which live in other namespaces:

```bash
oc -n openshift-user-workload-monitoring edit configmap user-workload-monitoring-config
#   data:
#     config.yaml: |
#       namespacesWithoutLabelEnforcement: [ai-ran-node-observer]
```

Without this, everything works except `ran_run_info` and `ran_du:*` (the overview's "DU outcome" row and the run picker on the threads dashboard).

**Check your PTP settings** (PTP operator, not this project). ptp4l only reports "locked" if it prints a line per sync. In the PtpConfig's `ptp4lConf`, set `summary_interval` to the sync interval or lower, e.g. `-4` for 16 syncs/s. With `0`, the state can stay FREERUN after a link flap even though the clock
is in sync.

### 2. Install

From this directory:

```bash
oc apply -k .
```

Nothing to build: the collectors run Red Hat's `ubi9/ubi` image with `exporter.py` mounted from a ConfigMap. To skip a part, remove it from `kustomization.yaml` (`nic-observer.yaml`,
`pmu-observer.yaml` or `alerts.yaml`).

### 3. Check it works

```bash
oc -n ai-ran-node-observer get pods -o wide                  # node, nic and pmu observer on each node
oc -n ai-ran-node-observer logs ds/ai-ran-node-observer      # empty when all is well
```

- **Observe → Targets**: `ai-ran-node-observer`, `nic-observer` and `pmu-observer` are Up.
- **Observe → Metrics**: `rt_node_info` returns data.

Some metrics can be missing on a healthy install, so "no data" doesn't always mean the install failed:

- `rt_nic_port_info` is empty when the node has no SR-IOV physical function for `nic-observer` to report (or `NIC_INTERFACES` names none).
- `rt_pmu_*` depends on the hardware and on permissions: check `rt_node_pmu_info` (what the kernel offers) and `rt_observer_read_errors_total` (what was refused).

### 4. Open the dashboard

Observe → Dashboards → **RAN node: overview**. The "Data coverage" table at the top shows 1 or 0 for each source, so you can see what's missing before reading any graph.

## Optional integrations

Each of these is independent. Add the ones you need after the defaults.

### DU metrics

This project's collectors only read the node. Each DU publishes its own metrics:

- **Duranta/OAI**: needs the metrics endpoint patch (`metrics-develop.patch`) in the DU image. In the `duranta-oai-du-fhi72` chart, `config.metricsPort: 9090` (the default) turns it on; set `0` for an image without it. After `helm upgrade`, `oai_du_info` shows up in Observe → Metrics.
- **Aerial**: comes from the `aerial-oai` chart's metrics sidecar. Nothing to add.
- **OCUDU**: has no Prometheus endpoint; it streams JSON over a websocket. `ocudu-metrics.yaml` runs OCUDU's own Telegraf to turn that into Prometheus metrics, in the DU's namespace. In the DU's `du-config.yml`:

```yaml
remote_control: {enabled: true, bind_addr: 0.0.0.0, port: 8001}
metrics:
  enable_json: true
  layers: {enable_sched: true, enable_sched_ue: true, enable_mac: true, enable_rlc: true,
           enable_du_low: false, enable_ru: true, enable_app_usage: true}
```

Set `metricsService.enabled: true` in the `ocudu-du` chart. In `ocudu-metrics.yaml`, set `WS_URL` to that Service (`<release>-metrics.<namespace>.svc:8001`) and `GNB_ID` to a name for the DU, then
`oc apply -f ocudu-metrics.yaml`. `ocudu_ue_cqi` appears once a UE attaches.

**PHY timing per stage (`ocudu_du_low_*`), for an investigation only.** It adds a system call around each PHY block in the slot path ([cost](METRICS.md#4-what-collecting-costs)), so it's off above. To look at the PHY, set `enable_du_low: true`, restart the DU, compare the slot timing with and without it, and set it back to `false` when you're done.

Once a DU is up, `ran_run_info` and `ran_du:*` return data too.

### GPU health (DCGM)

The DCGM exporter's default list misses the early signs of a failing GPU. `dcgm-metrics.yaml` keeps what the dashboards use and adds the time the GPU was slowed down by power or temperature, XID errors, ECC errors and memory row remapping. The `GpuMemoryFailing` and `GpuXidError` alerts need it.

The list uses the field names of dcgm-exporter 4.9 (GPU operator 26.7), which put the unit in the name, e.g. `DCGM_FI_DEV_FB_USED_BYTES` instead of `DCGM_FI_DEV_FB_USED` (MiB). For an older exporter, use the names from before 4.9 (e.g. `DCGM_FI_DEV_POWER_USAGE`, `DCGM_FI_DEV_XID_ERRORS`); the file's comments say more. The dashboards and alerts accept both.

Setting a list in the ClusterPolicy replaces the exporter's own, so look first:

```bash
oc get clusterpolicy -o jsonpath='{.items[0].spec.dcgmExporter}{"\n"}'   # no "config" = default list
oc apply -f dcgm-metrics.yaml
oc patch clusterpolicy gpu-cluster-policy --type merge -p '{"spec":{"dcgmExporter":{
  "config":{"name":"ran-dcgm-metrics"},
  "env":[{"name":"DCGM_EXPORTER_COLLECTORS","value":"/etc/dcgm-exporter/dcgm-metrics.csv"}]}}}'
oc logs -n nvidia-gpu-operator -l app=nvidia-dcgm-exporter --tail=20   # an unknown field stops it
```

If the ClusterPolicy already has a `config`, add the lines from `dcgm-metrics.yaml` to that ConfigMap instead.

### NVMe drives

Reading drive health needs a privileged pod (see [Permissions](#permissions)), so it's not installed by default:

```bash
oc apply -f nvme-observer.yaml
```

### Server BMC (Redfish)

Reads the server's own sensors and logs from its BMC. You need network access from the pod to the BMC and a **read-only** BMC account (on Supermicro: the "Operator" or "ReadOnly" role, not ADMIN). If your
cluster runs Metal3 with its sensor exporter, compare the two first
([METRICS.md](METRICS.md#9-server-power-and-health-bmc-metal3-kepler)).

```bash
# Get the BMC's certificate and check its fingerprint against the BMC web page
openssl s_client -connect <bmc-address>:443 </dev/null 2>/dev/null | openssl x509 > bmc.crt
openssl x509 -in bmc.crt -noout -fingerprint -sha256
oc -n ai-ran-node-observer create secret generic ran-redfish \
  --from-literal=url=https://<bmc-address> --from-literal=username=<read-only user> \
  --from-literal=password=<password> --from-file=ca.crt=bmc.crt
# Set REDFISH_NODE in redfish-observer.yaml to the node this BMC belongs to, then:
oc apply -f redfish-observer.yaml
oc -n ai-ran-node-observer logs -f deploy/redfish-observer   # "redfish: up, N series in T s"
```

For a second server, copy the file with another name, Secret and `REDFISH_NODE`.

### Unified RAN dashboard

A lab-specific demo page, built for the One Summit Japan 2026 demo. For everyday use, start from the OpenShift overview dashboard instead.

On one screen it shows three radios, the fronthaul switch, the DU server's health (air temperature, CPU and GPU temperature and headroom, fans, power supplies, PTP), each DU pod (Duranta/OAI, Aerial, OCUDU) with its GPU slice, slot timing and resources, the LLM, and the CU site (drawn for context, not measured). The layout comes from `unified-ran-dashboard/site-config.json`.

> **Who can see it.** The page is open to anyone who can reach the cluster's router. It shows pod
> names, temperatures and DU timing, but no credentials. Put it behind the OpenShift login (an OAuth
> proxy) if that's too open for your network.

Edit `unified-ran-dashboard/site-config.json` first: the DU server (`node`), the DUs (`name`, `kind` oai / ocudu / aerial, `namespace`, `pod` name pattern, `radio`), the LLM, and the switch and CU site names. Then:

```bash
oc apply -k unified-ran-dashboard
oc -n ai-ran-node-observer get route unified-ran-dashboard -o jsonpath='https://{.spec.host}{"\n"}'
```

The page only reads metrics (`cluster-monitoring-view`), runs a fixed set of queries at most every 15 s, and never sends anything typed in the browser to Prometheus. Each DU card shows the pod that publishes that DU's metrics, or else the first running pod matching its `pod` pattern; the "Pods running on this server" section at the bottom shows which pod each card picked.

To try it without a cluster:
`python3 unified-ran-dashboard/site.py --mock unified-ran-dashboard/mock-status.json`, then open
http://localhost:8080 (sample values).

## Settings you may want to change

- **Which processes are watched.** Per-thread metrics cover only processes whose name matches
  `WATCH_PROCESSES`. The default matches the three DUs (`nr-softmodem`, `odu`, `gnb`,
  `cuphycontroller*`). For another real-time application:
  `oc -n ai-ran-node-observer set env ds/ai-ran-node-observer WATCH_PROCESSES='nr-softmodem|my-rt-app'`.
- **Reading isolated CPUs.** Reading a CPU's frequency (on Grace) or its hardware counters briefly interrupts that CPU, so the DU's isolated CPUs are skipped by default. For an investigation, set `CPUFREQ_ON_ISOLATED_CPUS=true` or `PMU_ON_ISOLATED_CPUS=true` (or list CPUs in `PMU_CPUS`). Until then, the isolated-CPU panels on the hardware dashboard stay empty.
- **x86 servers.** `pmu-observer` picks the kernel's generic events there (cycles, instructions, cache references and misses). Not tested on an x86 server yet.
- **Cache occupancy per workload (resctrl)** On Intel (RDT) and AMD (PQoS) servers whose kernel has resctrl, `pmu-observer` can report how much last-level cache each monitoring group holds. Not available on Grace with OpenShift 4.22. It needs `/sys/fs/resctrl` mounted on the host (e.g. by a MachineConfig) and in the pod. Check from `oc debug node/<node> -- chroot /host` with `grep resctrl /proc/filesystems` and `ls /sys/fs/resctrl/mon_data`, then add to `pmu-observer.yaml`:

  ```yaml
  # SCC pmu-observer:  allowHostDirVolumePlugin: true,  volumes: [configMap, hostPath]
  # DaemonSet, container volumeMounts:
              - {name: resctrl, mountPath: /sys/fs/resctrl, readOnly: true}
  # DaemonSet, volumes:
          - {name: resctrl, hostPath: {path: /sys/fs/resctrl, type: Directory}}
  ```

  It only reads groups that already exist; per-workload groups have to come from the platform (e.g.
  CRI-O RDT classes). Without them you get one value for the whole cache (`group="default"`).

## Updating and removing

The script, dashboards and page are shipped as ConfigMaps, so running pods keep the old copy until they restart:

```bash
oc apply -k .
oc -n ai-ran-node-observer rollout restart ds/ai-ran-node-observer ds/nic-observer ds/pmu-observer
oc -n ai-ran-node-observer rollout restart deploy/redfish-observer      # if installed
oc apply -k unified-ran-dashboard && oc -n ai-ran-node-observer rollout restart deploy/unified-ran-dashboard
```

To remove: `oc delete -k unified-ran-dashboard`, `oc delete -f ocudu-metrics.yaml`, `oc delete -f redfish-observer.yaml`, `oc delete -f nvme-observer.yaml` (whichever you installed),
then `oc delete -k .`.

## Trying it without a DU

Everything except the thread metrics works without a DU. To see thread metrics anyway, watch some other process:

```bash
oc -n ai-ran-node-observer set env ds/ai-ran-node-observer WATCH_PROCESSES='crio|ovs-vswitchd'
# and back: WATCH_PROCESSES='nr-softmodem|odu|gnb|cuphycontroller.*'
```

Without a cluster, `python3 exporter.py --once` prints the metrics of your own machine. [`CONTRIBUTING.md`](CONTRIBUTING.md) has a test for each collector.

## Permissions

Each collector runs in its own pod so it only gets what it needs. They all only read, and change nothing on the node.

| Part | What it is allowed | Why |
|---|---|---|
| Node collector | **The host's process list (host PID namespace).** No added Linux capabilities, non-root, read-only filesystem, default seccomp, no host network or host paths | To read the DU's threads in `/proc`. If the DU pods are privileged (`spc_t`), this collector needs `spc_t` too; you'll see `rt_observer_read_errors_total` grow otherwise |
| `nic-observer` | Host network; root with `CAP_NET_ADMIN` | To see the physical NICs; the kernel requires `NET_ADMIN` to read an optical module's data. It only sends read requests. `OPTICS=false` removes the need for root and `NET_ADMIN` |
| `pmu-observer` | Root with `CAP_PERFMON`, SELinux `spc_t`, seccomp `Unconfined`; no host namespaces or paths (unless you add resctrl) | Counting a whole CPU needs `PERFMON`; the default SELinux and seccomp settings on OpenShift 4.22 block `perf_event_open`. Counters only count (no sampling) |
| `nvme-observer` | **Privileged** | Reading drive health is an NVMe admin command, which needs `CAP_SYS_ADMIN` and the device file; Kubernetes only allows that in privileged pods. One read per drive every 5 minutes |
| `redfish-observer` | Nothing special (default restricted SCC); no access to the node | Only HTTPS GET requests to the BMC with a read-only account; the BMC's certificate is pinned |
| Unified RAN dashboard | Read-only metrics (`cluster-monitoring-view`) | Fixed queries only; see "Who can see it" above |

On single-node clusters with workload partitioning, the collectors run on the housekeeping CPUs.

## Not covered yet

- **OS noise tracers** (`osnoise`, `timerlat`). They aren't read-only and `osnoise` takes over the CPUs it traces, so they don't belong in an always-running collector. Run them once on an idle node before deploying the DU: `oc debug node/<node>`, then `chroot /host rtla timerlat top -c 4-64 -d 1m`.

## Files

| File | What it is |
|---|---|
| `exporter.py` | All collectors (Python standard library only) |
| `observer.yaml`, `nic-observer.yaml`, `pmu-observer.yaml` | The default collectors |
| `nvme-observer.yaml`, `redfish-observer.yaml` | Optional collectors |
| `ocudu-metrics.yaml`, `dcgm-metrics.yaml` | Optional: OCUDU metrics bridge; DCGM metrics list |
| `alerts.yaml` | Alerts and recording rules |
| `dashboard-*.json` | The six console dashboards |
| `kustomization.yaml` | What `oc apply -k .` installs |
| `unified-ran-dashboard/` | The unified RAN dashboard |
| `Containerfile`, `build.yaml` | Optional: your own image (below) |
| `METRICS.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CHANGELOG.md` | Metric guide, contributing and tests, notes for coding agents, changes |

**Your own image** (for clusters that only pull from their own registry): `oc apply -f build.yaml`, then `oc -n ai-ran-node-observer start-build ai-ran-node-observer --from-dir=. --follow`, and add to
`kustomization.yaml`:

```yaml
images:
  - name: registry.access.redhat.com/ubi9/ubi
    newName: image-registry.openshift-image-registry.svc:5000/ai-ran-node-observer/ai-ran-node-observer
    newTag: latest
```

The script is still mounted from the ConfigMap, so `oc apply -k .` keeps updating it without a rebuild.

## License

Copyright AI-RAN-Node-Observer Authors (see [`AUTHORS`](AUTHORS)). Code and configuration: Apache-2.0. Documentation (Markdown and text): CC-BY-4.0. Full texts in `LICENSES/preferred/`.
