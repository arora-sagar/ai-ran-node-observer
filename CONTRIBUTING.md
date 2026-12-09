<!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Contributing to ai-ran-node-observer

Contributions are welcome: new metrics, fixes, dashboard panels, alerts, documentation, and reports
of what the collectors show (or miss) on other servers, NICs and DUs.

## Ground rules

The collectors run next to live DUs, so these rules keep them safe:

- **Only read.** The collectors read `/proc`, `/sys`, netlink, ethtool "get" requests and hardware
  counters. Anything that writes a setting, starts a tracer, or changes a NIC or a process doesn't
  belong here; put one-off or intrusive checks in `../rt-fingerprint.sh` instead.
- **Ask for as little as possible.** A new source that needs a capability, a host namespace or a host
  path gets its own collector (`COLLECTORS=...`) and its own SCC, like `nic` and `pmu`, so the node
  collector keeps no added capabilities. Say in the SCC why each permission is needed.
- **Use what OpenShift already has.** Before adding a metric, check node-exporter (1.10.2 in OpenShift
  4.22, 1.12.1 in 5.0, and which collectors can be turned on), cAdvisor, kube-state-metrics and the
  operators (PTP, GPU, SR-IOV, Metal3); `METRICS.md` section 8 lists them. Add a metric only when they
  lack it, or can't read it without disturbing an isolated CPU.
- **Leave isolated CPUs alone.** Anything that makes the kernel interrupt another CPU (reading its
  frequency on Grace, reading its hardware counters) must be off by default for isolated CPUs, and
  listed as intrusive in `METRICS.md` section 4 and in the README.
- **Python standard library only**, Python 3.9 (the version in UBI 9), so the stock UBI image runs the
  script straight from a ConfigMap.
- **Collect when scraped, no background threads.**
- **Metric names** start with `rt_` (platform metrics, for any real-time workload); `ran_` is only
  for the recording rules about DU pods (`ran_run_*`, `ran_du:*`). Use base units (seconds, bytes,
  hertz, watts), end counters in `_total`, and keep label values bounded (no timestamps or free text
  that grows forever).

## Every change

- An SPDX header at the top of every new file: the copyright line
  `SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors`, then the license:
  `CC-BY-4.0` for documentation (Markdown and text files), `Apache-2.0` for code and configuration
  (Python, YAML, HTML/JavaScript, Containerfile, dashboards). Put both lines in comments, or in a
  `<file>.license` next to it for formats without comments, such as JSON. In Markdown:

  ```markdown
  <!-- SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors -->
  <!-- SPDX-License-Identifier: CC-BY-4.0 -->
  ```

  The license texts are `LICENSES/preferred/CC-BY-4.0.txt` and `LICENSES/preferred/Apache-2.0.txt`.
- An entry in `CHANGELOG.md` under the next version: what changed and why.
- `README.md` updated when a setting, permission or install step changes.
- `METRICS.md` updated when a metric is added or changed: in its table (section 5 or 6), with what
  OpenShift has for it, and in section 4 if it's intrusive.
- After a release, renaming an object or a metric needs the command that deletes the old one in the
  `CHANGELOG.md` entry (`oc apply` doesn't delete it).
- Your name in **Authors** below, in the same change, if it is not there yet.

## Testing without OpenShift

Everything below runs on any Linux machine. Commands are run from this directory.

**1. Self-check and the node collector.** `--once` runs the built-in checks (CPU list parsing,
SFP optics decoding, perf group reads) and prints the metrics of the machine it runs on:

```bash
python3 -I -B exporter.py --once
```

To see the thread metrics without a RAN process, watch any running process:

```bash
WATCH_PROCESSES='bash|sshd' python3 -I -B exporter.py --once | grep rt_thread_info
```

**2. The nic collector.** By default it reports the SR-IOV PFs (interfaces with VFs); on a
machine without them, name interfaces with `NIC_INTERFACES`. Port counters need no privilege; the
optics need root (`CAP_NET_ADMIN`):

```bash
COLLECTORS=nic NIC_INTERFACES='eth0|enp.*' python3 -I -B exporter.py --once
sudo COLLECTORS=nic NIC_INTERFACES='enp.*' python3 -I -B exporter.py --once | grep optics
```

**3. The pmu collector.** It needs `CAP_PERFMON` (or root) and the PMU names of the machine.
The defaults follow the architecture: Grace on aarch64, the generic `cpu` (or hybrid `cpu_core`)
events on x86; other machines: the names under `/sys/bus/event_source/devices`. In a container with
only that capability, as on OpenShift:

```bash
docker run --rm --cap-drop ALL --cap-add PERFMON --read-only \
  -v "$PWD/exporter.py:/e.py:ro" \
  -e COLLECTORS=pmu \
  -e 'PMU_UNCORE=uncore_imc_free_running_*:data_read,data_write' \
  registry.access.redhat.com/ubi9/ubi:latest python3 -I -B /e.py --once
```

On hybrid Intel CPUs the core PMU is `cpu_core` instead of `cpu`. Errors opening a counter are
printed once per PMU on stderr and counted in `rt_observer_read_errors_total{what="perf_event_open"}`.

**3b. The nvme collector.** It needs `CAP_SYS_ADMIN` and the drive's device (`ls /dev/nvme?`):

```bash
docker run --rm --cap-drop ALL --cap-add SYS_ADMIN --device /dev/nvme0 --read-only \
  -v "$PWD/exporter.py:/e.py:ro" -e COLLECTORS=nvme \
  registry.access.redhat.com/ubi9/ubi:latest python3 -I -B /e.py --once | grep rt_nvme
```

**4. The HTTP server**, as Prometheus scrapes it:

```bash
python3 -I -B exporter.py &          # PORT=9910 by default
curl -s localhost:9910/metrics | head
kill %1
```

**5. Manifests.** `kustomize` (or `oc kustomize` / `kubectl kustomize`) must build without errors:

```bash
oc kustomize . > /dev/null && echo ok
```

**6. Alerts and dashboard queries.** `promtool` checks the PromQL of `alerts.yaml` and of every
dashboard panel (needs PyYAML for the extraction, and podman or docker for promtool):

```bash
mkdir -p .check
python3 - <<'EOF'
import glob, json, yaml
yaml.safe_dump({"groups": [g for d in yaml.safe_load_all(open("alerts.yaml")) if d
                            for g in d["spec"]["groups"]]}, open(".check/alerts.yaml", "w"))
exprs = [t["expr"].replace("$node", ".*") for f in sorted(glob.glob("dashboard-*.json"))
         for r in json.load(open(f))["rows"] for p in r["panels"] for t in p.get("targets", [])]
yaml.safe_dump({"groups": [{"name": "dashboards", "rules": [{"record": f"dashboard:q{i}", "expr": e}
                for i, e in enumerate(exprs)]}]}, open(".check/dashboards.yaml", "w"))
EOF
podman run --rm -v "$PWD/.check:/c:ro,z" --entrypoint promtool docker.io/prom/prometheus:v2.53.0 \
  check rules /c/alerts.yaml /c/dashboards.yaml
rm -rf .check
```

**7. Dashboards.** Keep the format the OpenShift console expects: the legacy Grafana schema
(`"schemaVersion": 14`) with `rows` of panels, `span` widths (12 = full width), `graph`, `table` or
`singlestat` panels, and `$datasource` as the data source. Keep each dashboard small: at most ten
panels, fewer when panels draw many series (one per CPU, for example); larger dashboards keep
redrawing in the console. A new dashboard file also needs its own ConfigMap in `kustomization.yaml` and a
`.license` file.

**8. The unified RAN dashboard.** `--check` builds every query; `--mock` serves the page with the
sample values of `mock-status.json` (no cluster needed):

```bash
python3 -I -B unified-ran-dashboard/site.py --check
python3 -I -B unified-ran-dashboard/site.py --mock unified-ran-dashboard/mock-status.json   # http://localhost:8080
```

## Testing on OpenShift

See "Quick start" in `README.md`. After a change to `exporter.py` or a dashboard:
`oc apply -k .` and `oc -n ai-ran-node-observer rollout restart ds/ai-ran-node-observer ds/nic-observer ds/pmu-observer`.
Check the pod logs (empty when all is well) and `rt_observer_read_errors_total`.

## Submitting a change

Say what the change shows that wasn't visible before, which hardware and kernel you tested it on
(the `rt_node_info` output is enough), and which of the checks above you ran.

Sign off every commit (`git commit -s`): the `Signed-off-by:` line certifies that you may submit
the change under the project's licenses ([Developer Certificate of Origin](https://developercertificate.org/)).

If an AI tool helped, credit it with an `Assisted-by:` trailer (e.g. `Assisted-by: Claude Code`),
never `Co-Authored-By:`; AI tools are not listed as authors.

## Authors

The authors are listed in [`AUTHORS`](AUTHORS); the copyright line in each file refers to them. Add
yourself there with your first contribution.
