<!-- SPDX-License-Identifier: MIT -->

# Contributing to ai-ran-node-observer

Contributions are welcome: new metrics, fixes, dashboard panels, alerts, documentation, and
reports of what the exporter shows (or misses) on other nodes, NICs and RAN stacks.

## Ground rules

These keep the exporter safe to run next to a DU:

- **Read-only.** It only reads `/proc`, `/sys`, netlink link dumps, ethtool "get" requests and perf
  counters. Nothing that writes a sysctl or sysfs file, starts a tracer, or changes a NIC or
  process belongs here; put one-shot or intrusive checks in `../rt-fingerprint.sh` instead.
- **Least privilege.** A new data source that needs a capability, a host namespace or a host path
  goes in a collector of its own (`COLLECTORS=...`) with its own SCC, as `nic` and `pmu` do, so that
  the node collector stays capability-free. Explain in the SCC comment why each permission is needed.
- **Do not disturb isolated cpus.** Anything that makes the kernel run code on another cpu (an
  IPI: reading CPPC frequency, reading perf counters) must say so in `README.md` and be avoidable
  for the isolated / `nohz_full` cpus.
- **Python standard library only**, Python 3.9 (the version in UBI 9), so that the stock UBI image
  runs the script from a ConfigMap without a build.
- **Work on each scrape, no background threads.**
- **Metric names** start with `ran_`, use base units (seconds, bytes, hertz, watts), end in `_total`
  for counters, and keep label values bounded (no timestamps or free text that grows forever).

## Every change

- `SPDX-License-Identifier: MIT` at the top of every new file (in a comment, or in a
  `<file>.license` next to it for formats without comments, such as JSON). The license text is
  `LICENSES/MIT.txt`.
- An entry in `CHANGELOG.md` under the next version: what changed and why.
- `README.md` updated when a metric, setting, permission or deployment step changes; `METRICS.md`
  when a metric is added or changed, with what OpenShift has for it.
- Your name in **Authors** below, in the same change, if it is not there yet.

## Testing without OpenShift

Everything below runs on any Linux machine. Commands are run from this directory.

**1. Self-check and the node collector.** `--once` runs the built-in checks (cpu list parsing,
SFP optics decoding, perf group reads) and prints the metrics of the machine it runs on:

```bash
python3 -I -B exporter.py --once
```

To see the thread metrics without a RAN process, watch any running process:

```bash
WATCH_PROCESSES='bash|sshd' python3 -I -B exporter.py --once | grep ran_thread_info
```

**2. The nic collector.** By default it reports the SR-IOV PFs (interfaces with VFs); on a
machine without them, name interfaces with `NIC_INTERFACES`. Port counters need no privilege; the
optics need root (`CAP_NET_ADMIN`):

```bash
COLLECTORS=nic NIC_INTERFACES='eth0|enp.*' python3 -I -B exporter.py --once
sudo COLLECTORS=nic NIC_INTERFACES='enp.*' python3 -I -B exporter.py --once | grep optics
```

**3. The pmu collector.** It needs `CAP_PERFMON` (or root) and the PMU names of the machine.
The defaults are for Grace; on an x86 machine, use the names under `/sys/bus/event_source/devices`.
In a container with only that capability, as on OpenShift:

```bash
docker run --rm --cap-drop ALL --cap-add PERFMON --read-only \
  -v "$PWD/exporter.py:/e.py:ro" \
  -e COLLECTORS=pmu -e PMU_CORE=cpu -e PMU_EVENTS=cpu-cycles,instructions,cache-misses \
  -e 'PMU_UNCORE=uncore_imc_free_running_*:data_read,data_write' \
  registry.access.redhat.com/ubi9/ubi:latest python3 -I -B /e.py --once
```

On hybrid Intel cpus the core PMU is `cpu_core` instead of `cpu`. Errors opening a counter are
printed once per PMU on stderr and counted in `ran_observer_read_errors_total{what="perf_event_open"}`.

**3b. The nvme collector.** It needs `CAP_SYS_ADMIN` and the drive's device (`ls /dev/nvme?`):

```bash
docker run --rm --cap-drop ALL --cap-add SYS_ADMIN --device /dev/nvme0 --read-only \
  -v "$PWD/exporter.py:/e.py:ro" -e COLLECTORS=nvme \
  registry.access.redhat.com/ubi9/ubi:latest python3 -I -B /e.py --once | grep ran_nvme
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
panels, fewer when panels draw many series (one per cpu, for example); larger dashboards keep
redrawing in the console. A new dashboard file also needs its own ConfigMap in `kustomization.yaml` and a
`.license` file.

## Testing on OpenShift

See "Deploy on OpenShift" in `README.md`. After a change to `exporter.py` or a dashboard:
`oc apply -k .` and `oc -n ai-ran-node-observer rollout restart ds/ai-ran-node-observer ds/ran-nic-observer ds/ran-pmu-observer`.
Check the pod logs (empty when all is well) and `ran_observer_read_errors_total`.

## Submitting a change

Describe what the change shows that was not visible before, on which hardware and kernel it was
tested (`ran_node_info` output is enough), and which of the checks above you ran.

If an AI tool helped, credit it with an `Assisted-by:` trailer (e.g. `Assisted-by: Claude Code`),
never `Co-Authored-By:`; AI tools are not listed as authors.

## Authors

- Sagar Arora <sagar.arora@openairinterface.org>
