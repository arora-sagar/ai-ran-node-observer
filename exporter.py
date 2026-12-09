#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors
# SPDX-License-Identifier: Apache-2.0
"""Read-only Prometheus exporter for what decides a DU's slot deadline on a node, and that the
platform exporters (node-exporter, cAdvisor, DCGM, PTP, SR-IOV) do not show:
  - per-thread scheduling of the RAN processes: policy/priority, pinning, involuntary context
    switches, run-queue wait, page faults, joined to the pod by its UID
  - per-cpu noise on the cpus those threads may use: interrupts and IPIs by source, softirqs,
    idle state residency, frequency
  - node facts that change behaviour: isolation, sysctls, huge pages, THP, kernel, the PMUs
    available for memory bandwidth / cache counters
  - PCIe links of the NICs, GPUs, accelerators (FEC) and NVMe drives: speed and width now vs
    maximum, and AER error counters (a link that trained down or keeps retrying is ageing hardware)

With COLLECTORS=nic (a second DaemonSet, in the host network namespace) it reports the NICs
instead:
  - per-VF packets, bytes and drops, as the PF counts them (what `ip -s link show <pf>` shows)
  - physical port counters of the PFs (ethtool -S: *_phy, discards, out_of_buffer, pause, crc)
  - SFP/QSFP optics (ethtool -m: temperature, voltage, laser bias, TX and RX optical power)

With COLLECTORS=pmu (a third DaemonSet, CAP_PERFMON) it reports hardware counters:
  - per cpu: cycles, instructions, L1D/L2D refills, last-level cache reads and read misses, i.e.
    IPC and misses per kilo-instruction of whatever runs there; counters of the core PMU
    (PMU_CORE), events by their sysfs names. Isolated/nohz_full cpus (the DU's) only with
    PMU_ON_ISOLATED_CPUS=true or when listed in PMU_CPUS
    On x86 (Intel, AMD) the defaults are the kernel's generic events: cycles, instructions, cache
    references and misses
  - per socket on Grace (nvidia_scf_pmu_*): memory read/write traffic and system-level cache
    requests and refills, shared by everything on the socket
  - per resctrl group, where the kernel has resctrl monitoring (Intel RDT, AMD PQoS, Arm MPAM) and
    /sys/fs/resctrl is mounted in: last-level cache occupancy and memory bandwidth
  Counters are opened once and only read afterwards. Reading a cpu's counters makes the kernel run
  a short function on that cpu (an IPI), once per scrape: hence isolated cpus are opt-in.

With COLLECTORS=nvme (a fourth DaemonSet, privileged, opt-in) it reads each NVMe controller's SMART /
health log (wear, spare, media errors, temperature): one Get Log Page admin command per scrape.

With COLLECTORS=redfish (a Deployment, no privileges, opt-in) it walks the BMC's Redfish API with a
read-only account: inlet and component temperatures with their critical thresholds, fans, power
supplies, component health, BIOS / BMC firmware, and event-log (SEL) entries by severity.

Only reads: /proc and /sys, netlink link dumps, ethtool "get" requests and perf counters. The node collector needs
no capability (hostPID makes the other pods' processes visible, the files read are world-readable);
the nic collector needs CAP_NET_ADMIN for the optics only (the kernel requires it to read a module
EEPROM); the nvme collector needs CAP_SYS_ADMIN and the /dev/nvme* devices (admin commands). Metrics are computed on each scrape (no background work).
Python standard library only. Self-check: exporter.py --once
"""
import ctypes
import fcntl
import glob
import os
import re
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Processes whose threads are reported (regex on the full process name): OAI, OCUDU DU/gNB, Aerial
WATCH = re.compile(os.environ.get("WATCH_PROCESSES", r"nr-softmodem|odu|gnb|cuphycontroller.*"))
# Reading the current frequency of a CPPC cpu (Grace) runs a cross-call on that cpu to read its
# activity counters, i.e. an IPI into the DU core. Off for isolated/nohz_full cpus unless asked.
CPUFREQ_ISOLATED = os.environ.get("CPUFREQ_ON_ISOLATED_CPUS", "false") == "true"
PORT = int(os.environ.get("PORT", "9910"))
BIND = os.environ.get("BIND_ADDRESS", "")  # the nic collector binds to the node IP only
COLLECTORS = os.environ.get("COLLECTORS", "node").split(",")
# nic collector: interfaces to report (default: the SR-IOV PFs) and the ethtool -S counters kept
NIC_INTERFACES = os.environ.get("NIC_INTERFACES", "")
PORT_STATS = re.compile(os.environ.get("PORT_STATS",
    r".*_phy|.*discard.*|.*out_of_buffer|.*pause.*|.*crc.*|.*\.nic"))
OPTICS = os.environ.get("OPTICS", "true") == "true"
# pmu collector: core PMU and its events (sysfs names; missing ones are skipped), cpus counted
# (empty: the core PMU's cpus, without isolated/nohz_full ones unless PMU_ON_ISOLATED_CPUS=true), and "pmu glob:event,event;..." for uncore PMUs. Defaults: Grace (Neoverse V2)
# and, on Grace Hopper, the GPU's reads and writes of CPU memory over NVLink-C2C (c2c0: ATS-translated, c2c1: not).
# Neoverse V2 has 6 programmable counters plus the cycle counter: at most 6 events besides cpu_cycles.
# x86 (Intel, AMD): the kernel's generic events of the "cpu" PMU; cache-references / cache-misses are
# last-level cache accesses / misses on Intel, L2 on AMD Zen (its L3 is the amd_l3 uncore PMU). Not
# tested on a server: hybrid Intel parts have cpu_core (P-cores, the default then) and cpu_atom (E-cores).
X86 = os.uname().machine == "x86_64"
PMU_CORE = os.environ.get("PMU_CORE", ("cpu_core" if os.path.isdir("/sys/bus/event_source/devices/cpu_core") else "cpu")
                          if X86 else "armv8_pmuv3_0")
PMU_EVENTS = os.environ.get("PMU_EVENTS", "cpu-cycles,instructions,cache-references,cache-misses" if X86 else
    "cpu_cycles,inst_retired,l1d_cache_refill,l2d_cache_refill,ll_cache_rd,ll_cache_miss_rd").split(",")
# resctrl (Intel RDT CMT/MBM, AMD PQoS, Arm MPAM on kernels that have it): last-level cache occupancy and
# memory bandwidth of the monitoring groups that already exist. Read-only: no group is created. Empty
# unless the host's /sys/fs/resctrl is mounted here (hostPath, see README).
RESCTRL = os.environ.get("RESCTRL_DIR", "/sys/fs/resctrl")
PMU_CPUS = os.environ.get("PMU_CPUS", "")
PMU_ISOLATED = os.environ.get("PMU_ON_ISOLATED_CPUS", "false") == "true"
PMU_UNCORE = [(g, evs.split(",")) for g, _, evs in (x.partition(":") for x in os.environ.get("PMU_UNCORE",
    "nvidia_scf_pmu_*:cmem_rd_data,cmem_wr_total_bytes,scf_cache,scf_cache_refill;"
    "nvidia_nvlink_c2c*_pmu_*:rd_bytes_loc,wr_bytes_loc").split(";") if x)]
# Grace: DMA between the NICs and memory, per PCIe root port (nvidia_pcie_pmu, root_port filter). Same cost as
# the other uncore counters: read on the PMU's housekeeping cpu, no IPI into the DU's cpus.
PCIE_DMA = os.environ.get("PCIE_DMA", "true") == "true"
POLICY = {0: "OTHER", 1: "FIFO", 2: "RR", 3: "BATCH", 5: "IDLE", 6: "DEADLINE"}
SYSCTLS = ["kernel/sched_rt_runtime_us", "kernel/sched_rt_period_us", "kernel/timer_migration",
           "kernel/numa_balancing", "kernel/watchdog", "kernel/nmi_watchdog", "kernel/perf_event_paranoid",
           "vm/stat_interval", "vm/swappiness", "vm/zone_reclaim_mode", "net/core/busy_poll"]
read_errors = {}


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def cpulist(s):
    out = set()
    for part in (s or "").split(","):
        if "-" in part:
            a, b = part.split("-")
            out.update(range(int(a), int(b) + 1))
        elif part.strip().isdigit():  # also skips the "(null)" of an unset nohz_full
            out.add(int(part))
    return out


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


class Out:
    def __init__(self):
        self.meta, self.lines = {}, []

    def add(self, name, kind, help_, labels, value):
        if name not in self.meta:
            self.meta[name] = (kind, help_)
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        self.lines.append((name, f"{name}{{{lab}}} {value}"))

    def text(self):
        res = []
        for name, (kind, help_) in self.meta.items():
            res += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
            res += [line for n, line in self.lines if n == name]
        return "\n".join(res) + "\n"


def pod_of(pid):
    cg = read(f"/proc/{pid}/cgroup") or ""
    m = re.search(r"pod([0-9a-f_-]{36})", cg)
    c = re.search(r"(?:crio|cri-containerd|docker)-([0-9a-f]{12})", cg)
    return (m.group(1).replace("_", "-") if m else ""), (c.group(1) if c else "")


def threads(o):
    """Per-thread scheduling of the watched processes; returns the cpus they may run on."""
    cpus = set()
    for comm_path in glob.glob("/proc/[0-9]*/comm"):
        pid = comm_path.split("/")[2]
        process = read(comm_path)
        if process is None or not WATCH.fullmatch(process):
            continue
        uid, cid = pod_of(pid)
        for task in glob.glob(f"/proc/{pid}/task/[0-9]*"):
            tid = task.rsplit("/", 1)[1]
            stat, status, sched = read(f"{task}/stat"), read(f"{task}/status"), read(f"{task}/schedstat")
            if not stat or not status:
                read_errors["thread"] = read_errors.get("thread", 0) + 1
                continue
            f = stat[stat.rfind(")") + 2:].split()  # fields from 3 (state) on: field n is f[n-3]
            st = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
            allowed = st.get("Cpus_allowed_list", "").strip()
            cpus |= cpulist(allowed)
            lab = {"pod_uid": uid, "container_id": cid, "pid": pid, "tid": tid, "process": process,
                   "thread": read(f"{task}/comm") or ""}
            o.add("rt_thread_info", "gauge", "Thread of a RAN process, with its scheduling policy and allowed cpus",
                  {**lab, "policy": POLICY.get(int(f[38]), f[38]), "cpus_allowed": allowed}, 1)
            o.add("rt_thread_rt_priority", "gauge", "Real-time priority (0 for non-RT policies)", lab, f[37])
            o.add("rt_thread_last_cpu", "gauge", "Cpu the thread last ran on", lab, f[36])
            o.add("rt_thread_context_switches_total", "counter", "Context switches; involuntary = preempted",
                  {**lab, "kind": "voluntary"}, st.get("voluntary_ctxt_switches", "0").strip())
            o.add("rt_thread_context_switches_total", "counter", "Context switches; involuntary = preempted",
                  {**lab, "kind": "involuntary"}, st.get("nonvoluntary_ctxt_switches", "0").strip())
            o.add("rt_thread_page_faults_total", "counter", "Page faults", {**lab, "kind": "minor"}, f[7])
            o.add("rt_thread_page_faults_total", "counter", "Page faults", {**lab, "kind": "major"}, f[9])
            if sched:
                run_ns, wait_ns = sched.split()[:2]
                o.add("rt_thread_cpu_seconds_total", "counter", "Time on a cpu", lab, int(run_ns) / 1e9)
                o.add("rt_thread_runqueue_wait_seconds_total", "counter",
                      "Time runnable but waiting for a cpu (a deadline thread should have ~0)", lab, int(wait_ns) / 1e9)
    return cpus


def irq_table(path):
    """{name: (description, [count per cpu])} from /proc/interrupts or /proc/softirqs."""
    text = read(path)
    if not text:
        return 0, {}
    lines = text.splitlines()
    ncpu = len(lines[0].split())
    rows = {}
    for line in lines[1:]:
        parts = line.split()
        if not parts:
            continue
        counts = [int(x) for x in parts[1:1 + ncpu] if x.isdigit()]
        rows[parts[0].rstrip(":")] = (" ".join(parts[1 + len(counts):]), counts)
    return ncpu, rows


def per_cpu(o, cpus, isolated):
    for cpu in sorted(cpus):
        d = f"/sys/devices/system/cpu/cpu{cpu}"
        o.add("rt_cpu_info", "gauge", "Cpu settings: isolation, governor, driver, PM QoS resume latency",
              {"cpu": cpu, "isolated": str(cpu in isolated).lower(),
               "governor": read(f"{d}/cpufreq/scaling_governor") or "", "driver": read(f"{d}/cpufreq/scaling_driver") or "",
               "pm_qos_resume_latency_us": read(f"{d}/power/pm_qos_resume_latency_us") or ""}, 1)
        for s in sorted(glob.glob(f"{d}/cpuidle/state[0-9]*")):
            lab = {"cpu": cpu, "state": read(f"{s}/name") or s[-1]}
            o.add("rt_cpu_idle_state_seconds_total", "counter", "Time in the idle state", lab, int(read(f"{s}/time") or 0) / 1e6)
            o.add("rt_cpu_idle_state_disabled", "gauge", "1 when the idle state is disabled", lab, read(f"{s}/disable") or 0)

    # frequency of every online cpu but the isolated ones (reading it sends the cpu an IPI on Grace):
    # heat or a power cap lowers all cores' clocks, so the housekeeping cpus show it without disturbing the DU
    for cpu in sorted(cpulist(read("/sys/devices/system/cpu/online"))):
        if cpu not in isolated or CPUFREQ_ISOLATED:
            khz = read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq")
            if khz and khz.isdigit():
                o.add("rt_cpu_frequency_hertz", "gauge", "Current cpu frequency (isolated cpus only with CPUFREQ_ON_ISOLATED_CPUS=true)",
                      {"cpu": cpu, "isolated": str(cpu in isolated).lower()}, int(khz) * 1000)

    for path, metric, help_ in (("/proc/interrupts", "rt_cpu_interrupts_total", "Interrupts and IPIs on RAN cpus, by source"),
                                ("/proc/softirqs", "rt_cpu_softirqs_total", "Softirqs on RAN cpus, by type")):
        ncpu, rows = irq_table(path)
        for name, (desc, counts) in rows.items():
            for cpu in cpus:
                if cpu < len(counts) and counts[cpu]:
                    o.add(metric, "counter", help_, {"cpu": cpu, "source": name, "description": desc}, counts[cpu])


def node(o):
    o.add("rt_node_info", "gauge", "Kernel, command line and cpu isolation of the node",
          {"kernel": os.uname().release, "cmdline": read("/proc/cmdline") or "",
           "isolated": read("/sys/devices/system/cpu/isolated") or "", "nohz_full": read("/sys/devices/system/cpu/nohz_full") or "",
           "thp": read("/sys/kernel/mm/transparent_hugepage/enabled") or ""}, 1)
    for s in SYSCTLS:
        v = read(f"/proc/sys/{s}")
        if v is not None and re.fullmatch(r"-?\d+", v):
            o.add("rt_node_sysctl", "gauge", "Kernel tunables that affect real-time behaviour", {"name": s.replace("/", ".")}, v)
    for h in glob.glob("/sys/kernel/mm/hugepages/hugepages-*"):
        size = h.rsplit("-", 1)[1]
        o.add("rt_node_hugepages", "gauge", "Huge pages by size", {"size": size, "kind": "total"}, read(f"{h}/nr_hugepages") or 0)
        o.add("rt_node_hugepages", "gauge", "Huge pages by size", {"size": size, "kind": "free"}, read(f"{h}/free_hugepages") or 0)
    for p in sorted(os.listdir("/sys/bus/event_source/devices")) if os.path.isdir("/sys/bus/event_source/devices") else []:
        o.add("rt_node_pmu_info", "gauge", "Performance monitoring units the kernel exposes (e.g. nvidia_scf_pmu for memory bandwidth on Grace)", {"pmu": p}, 1)
    pcie(o)


def gts(v):
    """'32.0 GT/s PCIe' -> 32e9 transfers/s; None when unknown."""
    m = re.match(r"([\d.]+) GT/s", v or "")
    return float(m.group(1)) * 1e9 if m else None


def pcie(o):
    """Link and AER counters of NICs (02), GPUs (03), accelerators such as FEC (12) and NVMe (0108)
    physical functions, from world-readable sysfs files. VFs share their PF's link."""
    for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
        cls = read(f"{d}/class") or ""
        if not re.match(r"0x(02|03|12|0108)", cls) or os.path.exists(f"{d}/physfn"):
            continue
        lab = {"pci_address": os.path.basename(d), "class": cls,
               "driver": os.path.basename(os.path.realpath(f"{d}/driver")) if os.path.exists(f"{d}/driver") else ""}
        for kind in ("current", "max"):
            speed, width = gts(read(f"{d}/{kind}_link_speed")), read(f"{d}/{kind}_link_width")
            if speed:
                o.add("rt_pcie_link_speed_transfers_per_second", "gauge", "PCIe link speed per lane, now and maximum",
                      {**lab, "kind": kind}, speed)
            if width and width.isdigit() and width not in ("0", "255"):  # integrated devices: no link
                o.add("rt_pcie_link_width_lanes", "gauge", "PCIe link width, now and maximum", {**lab, "kind": kind}, width)
        for sev in ("correctable", "nonfatal", "fatal"):
            m = re.search(r"^TOTAL_ERR_\w+ (\d+)", read(f"{d}/aer_dev_{sev}") or "", re.M)
            if m:
                o.add("rt_pcie_aer_errors_total", "counter", "PCIe errors reported by the device (AER), since boot",
                      {**lab, "severity": sev}, m.group(1))


# ---------------------------------------------------------------- pmu collector

PMU_DIR = "/sys/bus/event_source/devices"
perf_fds = {}  # (pmu, cpu) -> (group leader fd, [event names]); opened once, then only read
perf_lock = threading.Lock()
libc = ctypes.CDLL(None, use_errno=True)


def event_config(pmu, event, extra=""):
    """(config, config1) of a sysfs event such as "event=0x2e,umask=0x41", placed by the PMU's format files.
    extra: more terms, e.g. "root_port=0x1"."""
    spec = read(f"{PMU_DIR}/{pmu}/events/{event}")
    if spec is None:
        return None
    spec += "," + extra if extra else ""
    conf = {"config": 0, "config1": 0}
    for term in spec.split(","):
        key, _, val = term.partition("=")
        fmt = read(f"{PMU_DIR}/{pmu}/format/{key.strip()}")  # e.g. "config:0-7"
        if fmt is None:
            return None
        field, bits = fmt.split(":")
        if field not in conf:
            return None
        conf[field] |= int(val or "1", 0) << int(bits.split("-")[0].split(",")[0])
    return conf["config"], conf["config1"]


def perf_open(ptype, config, cpu, group_fd):
    # perf_event_attr, PERF_ATTR_SIZE_VER0 (64 bytes): type, size, config, sample_period, sample_type,
    # read_format (TOTAL_TIME_ENABLED | TOTAL_TIME_RUNNING | GROUP), flags (0: enabled, user + kernel),
    # wakeup_events, bp_type, config1. Counting only, no sampling, no buffer.
    attr = ctypes.create_string_buffer(struct.pack("IIQQQQQIIQ", ptype, 64, config[0], 0, 0, 1 | 2 | 8, 0, 0, 0, config[1]))
    nr = {"aarch64": 241, "x86_64": 298}[os.uname().machine]
    fd = libc.syscall(nr, attr, -1, cpu, group_fd, 8)  # pid -1 + cpu: everything on that cpu; FD_CLOEXEC
    if fd < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return fd


def perf_group(pmu, events, cpu, extra=""):
    """One group per (pmu, cpu): counted together, read with one read() (one IPI)."""
    ptype = int(read(f"{PMU_DIR}/{pmu}/type"))
    leader, names = -1, []
    for ev in events:
        conf = event_config(pmu, ev, extra)
        if conf is None:
            continue
        fd = perf_open(ptype, conf, cpu, leader)
        leader = fd if leader < 0 else leader
        names.append(ev)
    return leader, names


def group_values(fd, n):
    """Counts of a group read, scaled to the time enabled; None while the group never got counters."""
    nr, enabled, running, *vals = struct.unpack(f"{3 + n}Q", os.read(fd, 8 * (3 + n)))
    if not running:
        return None
    return [v * enabled / running for v in vals[:nr]]


def pmu(o, isolated):
    groups = []
    core_cpus = cpulist(PMU_CPUS or read(f"{PMU_DIR}/{PMU_CORE}/cpus") or read("/sys/devices/system/cpu/online"))
    if not PMU_CPUS and not PMU_ISOLATED:
        core_cpus -= isolated  # reading a cpu's counters is an IPI into it
    groups += [(PMU_CORE, PMU_EVENTS, cpu, None) for cpu in sorted(core_cpus)] if os.path.isdir(f"{PMU_DIR}/{PMU_CORE}") else []
    for pattern, events in PMU_UNCORE:
        for d in sorted(glob.glob(f"{PMU_DIR}/{pattern}")):
            # uncore counters are not per cpu: open them on the cpu the driver handles them on
            groups += [(os.path.basename(d), [ev], min(cpulist(read(f"{d}/cpumask")) or {0}), None) for ev in events]
    for name, port, lab in nic_root_ports() if PCIE_DMA else []:
        cpu = min(cpulist(read(f"{PMU_DIR}/{name}/cpumask")) or {0})
        groups += [(name, [ev], cpu, (port, lab)) for ev in ("rd_bytes_loc", "wr_bytes_loc")]
    for name, events, cpu, rp in groups:
        key = (name, cpu, events[0] if name != PMU_CORE else "", rp and rp[0])
        with perf_lock:
            if key not in perf_fds:
                try:
                    perf_fds[key] = perf_group(name, events, cpu, f"root_port={1 << rp[0]:#x}" if rp else "")
                except (OSError, ValueError, TypeError, KeyError) as e:
                    perf_fds[key] = (-1, [])
                    read_errors["perf_event_open"] = read_errors.get("perf_event_open", 0) + 1
                    # EPERM: seccomp or no CAP_PERFMON; EACCES: SELinux or perf_event_paranoid; ENOENT/EINVAL: event
                    if not any(k[0] == name and v[0] < 0 for k, v in perf_fds.items() if k != key):
                        print(f"perf_event_open {name} cpu {cpu}: {e!r}", file=sys.stderr, flush=True)
        fd, names = perf_fds[key]
        if fd < 0 or not names:
            continue
        vals = group_values(fd, len(names))
        if vals is None:
            read_errors["perf_not_counting"] = read_errors.get("perf_not_counting", 0) + 1
            continue
        for ev, v in zip(names, vals):
            if rp:
                o.add("rt_pcie_dma_bytes_total", "counter",
                      "Bytes the PCIe devices behind a root port read from (read: e.g. NIC transmit) or wrote to (write: NIC receive) memory, CPU or GPU",
                      dict(rp[1], direction="read" if ev.startswith("rd") else "write"), int(v))
            elif name == PMU_CORE:
                o.add("rt_pmu_cpu_events_total", "counter", "Core PMU events on a cpu, everything running there",
                      {"cpu": cpu, "isolated": str(cpu in isolated).lower(), "event": ev}, int(v))
            else:
                o.add("rt_pmu_uncore_events_total", "counter",
                      "Uncore PMU events (Grace SCF: cmem_rd_data in 32-byte beats, *_bytes* in bytes)",
                      {"pmu": name, "event": ev}, int(v))


def nic_root_ports(pci="/sys/bus/pci/devices"):
    """(PCIe PMU, root port, labels) for each root port with a NIC (PCI class 0x02) behind it. Grace gives
    each root port its own PCI domain: domain N = root port N (the 10 root_port bits match domains
    0000-0009 on a GH200). ponytail: only that mapping; a domain past the port bits is skipped."""
    ports = {}
    for d in sorted(glob.glob(f"{pci}/*")):
        if not (read(f"{d}/class") or "").startswith("0x02") or os.path.exists(f"{d}/physfn"):
            continue  # not a NIC, or an SR-IOV VF (same root port as its PF)
        addr = os.path.basename(d)
        numa = read(f"{d}/numa_node") or "0"
        pmu_name = f"nvidia_pcie_pmu_{max(int(numa), 0)}"
        fmt = read(f"{PMU_DIR}/{pmu_name}/format/root_port")  # "config1:0-9"
        port = int(addr.split(":")[0], 16)
        if fmt is None or port > int(fmt.rsplit("-", 1)[-1]):
            continue
        driver = os.path.basename(os.readlink(f"{d}/driver")) if os.path.islink(f"{d}/driver") else ""
        ports.setdefault((pmu_name, port), {"root_port": str(port), "pci_address": addr, "driver": driver})
    return [(n, p, lab) for (n, p), lab in ports.items()]


def resctrl(o, base=RESCTRL):
    """Cache occupancy and memory bandwidth per resctrl group and cache domain. The kernel reads the
    counter on a cpu of that domain: the reading cpu when it is in it (one socket), else another one
    (kernels since about 6.7 prefer a housekeeping cpu)."""
    mons = (glob.glob(f"{base}/mon_data") + glob.glob(f"{base}/*/mon_data")
            + glob.glob(f"{base}/mon_groups/*/mon_data") + glob.glob(f"{base}/*/mon_groups/*/mon_data"))
    for mon in sorted(mons):
        group = os.path.dirname(os.path.relpath(mon, base)) or "default"
        for d in sorted(glob.glob(f"{mon}/mon_L3_*")):
            lab = {"group": group, "domain": d.rsplit("_", 1)[1]}
            v = read(f"{d}/llc_occupancy")
            if v and v.isdigit():  # "Unavailable" / "Error" when the hardware has no value
                o.add("rt_resctrl_llc_occupancy_bytes", "gauge", "Last-level cache bytes held by the group's tasks in this cache domain", lab, int(v))
            for scope in ("total", "local"):
                v = read(f"{d}/mbm_{scope}_bytes")
                if v and v.isdigit():
                    o.add("rt_resctrl_memory_bandwidth_bytes_total", "counter",
                          "Bytes between the last-level cache and memory for the group (local: this domain's memory)",
                          dict(lab, scope=scope), int(v))


# ---------------------------------------------------------------- nic collector

def nla(buf):
    """Netlink attributes of buf: (type, payload)."""
    i = 0
    while i + 4 <= len(buf):
        ln, ty = struct.unpack_from("HH", buf, i)
        if ln < 4:
            break
        yield ty & 0x3FFF, buf[i + 4:i + ln]
        i += (ln + 3) & ~3


def vf_stats():
    """{pf: [(vf, mac, {stat: value})]} from an RTM_GETLINK dump with the VF info, like ip -s link."""
    RTM_GETLINK, RTM_NEWLINK, NLMSG_DONE, NLMSG_ERROR = 18, 16, 3, 2
    IFLA_IFNAME, IFLA_VFINFO_LIST, IFLA_EXT_MASK = 3, 22, 29
    IFLA_VF_MAC, IFLA_VF_STATS = 1, 16
    STATS = {0: "rx_packets", 1: "tx_packets", 2: "rx_bytes", 3: "tx_bytes", 7: "rx_dropped", 8: "tx_dropped"}
    out = {}
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)
        body = struct.pack("BxHiII", 0, 0, 0, 0, 0) + struct.pack("HHI", 8, IFLA_EXT_MASK, 1)  # RTEXT_FILTER_VF
        s.send(struct.pack("IHHII", 16 + len(body), RTM_GETLINK, 0x301, 1, 0) + body)  # REQUEST | DUMP
        done = False
        while not done:
            data = s.recv(1 << 22)
            i = 0
            while i + 16 <= len(data):
                ln, ty = struct.unpack_from("IH", data, i)
                if ty in (NLMSG_DONE, NLMSG_ERROR) or ln < 16:
                    done = True
                    break
                if ty == RTM_NEWLINK:
                    a = dict(nla(data[i + 32:i + ln]))
                    name = a.get(IFLA_IFNAME, b"").rstrip(b"\0").decode()
                    for _, info in nla(a.get(IFLA_VFINFO_LIST, b"")):
                        v = dict(nla(info))
                        if IFLA_VF_MAC not in v:
                            continue
                        vf = struct.unpack_from("I", v[IFLA_VF_MAC])[0]
                        mac = ":".join(f"{b:02x}" for b in v[IFLA_VF_MAC][4:10])
                        st = {STATS[t]: struct.unpack("Q", p)[0] for t, p in nla(v.get(IFLA_VF_STATS, b"")) if t in STATS}
                        out.setdefault(name, []).append((vf, mac, st))
                i += (ln + 3) & ~3
    return out


def ethtool(ifname, buf):
    """SIOCETHTOOL on ifname with the request in buf (a ctypes buffer the kernel fills in)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s.fileno(), 0x8946, struct.pack("16sP16x", ifname.encode(), ctypes.addressof(buf)))


def port_stats(ifname):
    """ethtool -S: {name: value}. ETHTOOL_GSTATS needs no capability."""
    info = ctypes.create_string_buffer(struct.pack("IIQI", 0x37, 0, 1 << 1, 0))  # GSSET_INFO, ETH_SS_STATS
    ethtool(ifname, info)
    n = struct.unpack_from("I", info, 16)[0]
    names = ctypes.create_string_buffer(struct.pack("III", 0x1B, 1, n) + bytes(32 * n))  # GSTRINGS
    ethtool(ifname, names)
    vals = ctypes.create_string_buffer(struct.pack("II", 0x1D, n) + bytes(8 * n))  # GSTATS
    ethtool(ifname, vals)
    keys = [names.raw[12 + 32 * k:12 + 32 * (k + 1)].split(b"\0")[0].decode() for k in range(n)]
    return dict(zip(keys, struct.unpack_from(f"{n}Q", vals, 8)))


def module_eeprom(ifname):
    """ethtool -m raw: (sff type, bytes) or None. Needs CAP_NET_ADMIN."""
    mi = ctypes.create_string_buffer(struct.pack("III", 0x42, 0, 0) + bytes(32))  # GMODULEINFO
    ethtool(ifname, mi)
    typ, ln = struct.unpack_from("II", mi, 4)
    ln = min(ln, 640)
    ee = ctypes.create_string_buffer(struct.pack("IIII", 0x43, 0, 0, ln) + bytes(ln))  # GMODULEEEPROM
    ethtool(ifname, ee)
    return typ, ee.raw[16:16 + ln]


def optics(typ, e):
    """Diagnostics of an SFF-8472 (SFP) or SFF-8636/8436 (QSFP) module, in base units."""
    s16 = lambda o: struct.unpack_from(">h", e, o)[0]
    u16 = lambda o: struct.unpack_from(">H", e, o)[0]
    txt = lambda a, b: e[a:b].decode("ascii", "replace").strip()
    if typ == 2 and len(e) >= 512:  # SFP: page A0h, then A2h at 256; DDM implemented and internally calibrated
        if (e[92] & 0x60) != 0x60:
            return None
        d = 256
        return {"vendor": txt(20, 36), "part": txt(40, 56), "temperature": s16(d + 96) / 256, "voltage": u16(d + 98) / 1e4,
                "bias": [u16(d + 100) * 2e-6], "tx_power": [u16(d + 102) * 1e-7], "rx_power": [u16(d + 104) * 1e-7]}
    if typ in (3, 4) and len(e) >= 256:  # QSFP: lower page 0 monitors, upper page 0 identification
        return {"vendor": txt(148, 164), "part": txt(168, 184), "temperature": s16(22) / 256, "voltage": u16(26) / 1e4,
                "rx_power": [u16(34 + 2 * k) * 1e-7 for k in range(4)], "bias": [u16(42 + 2 * k) * 2e-6 for k in range(4)],
                "tx_power": [u16(50 + 2 * k) * 1e-7 for k in range(4)]}
    return None


def nic(o):
    ifs = sorted(os.listdir("/sys/class/net"))
    pfs = [i for i in ifs if (re.fullmatch(NIC_INTERFACES, i) if NIC_INTERFACES
                              else (read(f"/sys/class/net/{i}/device/sriov_numvfs") or "0") != "0")]
    for pf in pfs:
        d = f"/sys/class/net/{pf}"
        o.add("rt_nic_port_info", "gauge", "Port: driver, PCI address, state and speed (Mb/s)",
              {"interface": pf, "driver": os.path.basename(os.path.realpath(f"{d}/device/driver")),
               "pci_address": os.path.basename(os.path.realpath(f"{d}/device")), "operstate": read(f"{d}/operstate") or "",
               "speed": read(f"{d}/speed") or ""}, 1)
        o.add("rt_nic_carrier_changes_total", "counter", "Link up/down transitions", {"interface": pf},
              read(f"{d}/carrier_changes") or 0)
        try:
            for k, v in port_stats(pf).items():
                if PORT_STATS.fullmatch(k):
                    o.add("rt_nic_port_stat_total", "counter", "Port counters (ethtool -S), e.g. rx_discards_phy = dropped by the NIC",
                          {"interface": pf, "stat": k}, v)
        except OSError:
            read_errors["ethtool_stats"] = read_errors.get("ethtool_stats", 0) + 1
        if OPTICS:
            try:
                m = optics(*module_eeprom(pf))
            except OSError:
                m = None
                read_errors["module_eeprom"] = read_errors.get("module_eeprom", 0) + 1
            if m:
                lab = {"interface": pf}
                o.add("rt_nic_optics_info", "gauge", "Optical module", {**lab, "vendor": m["vendor"], "part_number": m["part"]}, 1)
                o.add("rt_nic_optics_temperature_celsius", "gauge", "Module temperature", lab, m["temperature"])
                o.add("rt_nic_optics_voltage_volts", "gauge", "Module supply voltage", lab, m["voltage"])
                for key, metric, help_ in (("bias", "rt_nic_optics_tx_bias_amperes", "Laser bias current"),
                                           ("tx_power", "rt_nic_optics_tx_power_watts", "Transmitted optical power"),
                                           ("rx_power", "rt_nic_optics_rx_power_watts", "Received optical power")):
                    for lane, v in enumerate(m[key]):
                        o.add(metric, "gauge", help_, {**lab, "lane": lane}, v)
    try:
        vfs = vf_stats()
    except OSError:
        vfs = {}
        read_errors["netlink"] = read_errors.get("netlink", 0) + 1
    for pf in pfs:
        for vf, mac, st in vfs.get(pf, []):
            pci = os.path.basename(os.path.realpath(f"/sys/class/net/{pf}/device/virtfn{vf}"))
            lab = {"interface": pf, "vf": vf, "pci_address": pci}
            o.add("rt_nic_vf_info", "gauge", "VF of a PF, with its PCI address (as in the DU config) and MAC", {**lab, "mac": mac}, 1)
            for direction in ("rx", "tx"):
                for kind, metric in (("packets", "rt_nic_vf_packets_total"), ("bytes", "rt_nic_vf_bytes_total"),
                                     ("dropped", "rt_nic_vf_dropped_total")):
                    if f"{direction}_{kind}" in st:
                        o.add(metric, "counter", f"VF {kind} counted by the PF", {**lab, "direction": direction}, st[f"{direction}_{kind}"])


# ---------------------------------------------------------------- nvme collector

NVME_IOCTL_ADMIN_CMD = 0xC0484E41  # _IOWR('N', 0x41, struct nvme_admin_cmd), 72 bytes


def smart_log(dev):
    """SMART / health information log page (02h) of a controller, 512 bytes. Needs CAP_SYS_ADMIN."""
    buf = ctypes.create_string_buffer(512)
    # opcode 02h Get Log Page, nsid all, data pointer and length, cdw10 = log id 02h | (dwords - 1) << 16
    cmd = bytearray(struct.pack("BBHIIIQQII6III", 0x02, 0, 0, 0xFFFFFFFF, 0, 0, 0, ctypes.addressof(buf), 0, 512,
                                0x02 | (127 << 16), 0, 0, 0, 0, 0, 0, 0))
    fd = os.open(dev, os.O_RDONLY)
    try:
        fcntl.ioctl(fd, NVME_IOCTL_ADMIN_CMD, cmd)
    finally:
        os.close(fd)
    return buf.raw


def smart_fields(b):
    """Decoded fields of a SMART log page, in base units (NVMe base specification, figure "SMART / Health")."""
    u128 = lambda o: int.from_bytes(b[o:o + 16], "little")
    return {"critical_warning": b[0], "temperature_celsius": struct.unpack_from("<H", b, 1)[0] - 273.15,
            "available_spare_ratio": b[3] / 100, "available_spare_threshold_ratio": b[4] / 100,
            "percentage_used_ratio": b[5] / 100,
            "data_read_bytes_total": u128(32) * 512000, "data_written_bytes_total": u128(48) * 512000,
            "power_on_seconds_total": u128(128) * 3600, "unsafe_shutdowns_total": u128(144),
            "media_errors_total": u128(160), "error_log_entries_total": u128(176)}


def nvme(o):
    for n in sorted(glob.glob("/sys/class/nvme/nvme*")):
        name = os.path.basename(n)
        lab = {"device": name, "pci_address": os.path.basename(os.path.realpath(f"{n}/device")),
               "model": (read(f"{n}/model") or "").strip(), "firmware": read(f"{n}/firmware_rev") or ""}
        try:
            f = smart_fields(smart_log(f"/dev/{name}"))
        except OSError:
            read_errors["nvme_smart"] = read_errors.get("nvme_smart", 0) + 1
            continue
        o.add("rt_nvme_info", "gauge", "NVMe controller: PCI address, model and firmware", lab, 1)
        lab = {"device": name}
        for k, v in f.items():
            kind = "counter" if k.endswith("_total") else "gauge"
            o.add(f"rt_nvme_{k}", kind, "NVMe SMART / health log (critical_warning: bit field, 0 is healthy)", lab, v)


# ---------------------------------------------------------------- redfish collector

REDFISH_URL = os.environ.get("REDFISH_URL", "")              # https://<bmc>
REDFISH_NODE = os.environ.get("REDFISH_NODE", "")            # node the BMC belongs to (the "node" label)
REDFISH_CA_FILE = os.environ.get("REDFISH_CA_FILE", "")      # BMC certificate or its CA: verified, host name not checked
REDFISH_TLS_VERIFY = os.environ.get("REDFISH_TLS_VERIFY", "true") == "true"
REDFISH_TIMEOUT = float(os.environ.get("REDFISH_TIMEOUT", "10"))   # per request
REDFISH_BUDGET = float(os.environ.get("REDFISH_BUDGET", "40"))     # per walk: stay under the scrape timeout (50 s)
REDFISH_CACHE = float(os.environ.get("REDFISH_CACHE", "50"))       # reuse a walk this long (two Prometheus replicas scrape)
redfish_cache = {"t": -1e9, "out": None, "up": 0}
redfish_lock = threading.Lock()


def warn(msg):
    sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    sys.stderr.flush()
HEALTH = {"OK": 0, "Warning": 1, "Critical": 2}


def redfish_get_fn():
    """GET of a Redfish path as a dict, over one keep-alive HTTPS connection per scrape. Basic auth with a
    read-only BMC account (REDFISH_USERNAME / REDFISH_PASSWORD)."""
    import base64, http.client, json, ssl, urllib.parse
    u = urllib.parse.urlsplit(REDFISH_URL)
    if REDFISH_CA_FILE:
        ctx = ssl.create_default_context(cafile=REDFISH_CA_FILE)
        ctx.check_hostname = False  # BMC certificates rarely name the BMC's address; the pinned certificate is checked
    elif REDFISH_TLS_VERIFY:
        ctx = ssl.create_default_context()
    else:
        ctx = ssl._create_unverified_context()  # explicit opt-out only (REDFISH_TLS_VERIFY=false)
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=REDFISH_TIMEOUT, context=ctx)
    auth = base64.b64encode(f"{os.environ.get('REDFISH_USERNAME', '')}:{os.environ.get('REDFISH_PASSWORD', '')}".encode()).decode()

    deadline = time.monotonic() + REDFISH_BUDGET

    def get(path):
        if time.monotonic() > deadline:
            raise OSError(f"{path}: walk budget of {REDFISH_BUDGET:.0f} s used up (REDFISH_BUDGET)")
        t0 = time.monotonic()
        try:
            conn.request("GET", path, headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
            r = conn.getresponse()
            body = r.read()
        except (OSError, http.client.HTTPException) as e:
            conn.close()  # the next request reconnects
            raise OSError(f"{path}: {e!r} after {time.monotonic() - t0:.1f} s")
        if r.status != 200:
            raise OSError(f"{path}: HTTP {r.status}")
        if time.monotonic() - t0 > 3:
            warn(f"redfish: {path} took {time.monotonic() - t0:.1f} s")
        return json.loads(body)
    return get, conn.close


def members(get, path):
    try:
        return [m["@odata.id"] for m in get(path).get("Members", [])]
    except (OSError, ValueError, KeyError) as e:
        warn(f"redfish: {e}")
        return []


def health(o, kind, name, st, lab):
    """Status of a component, skipped when absent or disabled (an empty PSU bay is not a failure)."""
    st = st or {}
    if st.get("State", "Enabled") in ("Absent", "Disabled", "StandbyOffline") or st.get("Health") not in HEALTH:
        return
    o.add("rt_bmc_health", "gauge", "Component health reported by the BMC (0 OK, 1 Warning, 2 Critical)",
          {**lab, "kind": kind, "name": name}, HEALTH[st["Health"]])


def redfish(o, get):
    """Inlet and component temperatures, fans, power supplies, overall health, firmware and event logs,
    from the DMTF Redfish resources a Supermicro (or other) BMC serves. Read-only GETs."""
    node = {"node": REDFISH_NODE} if REDFISH_NODE else {}
    for sp in members(get, "/redfish/v1/Systems"):
        s = get(sp)
        o.add("rt_bmc_system_info", "gauge", "Server seen by the BMC: model, BIOS version, power state",
              {**node, "system": s.get("Id", sp), "model": s.get("Model", ""), "bios": s.get("BiosVersion", ""),
               "power_state": s.get("PowerState", "")}, 1)
        health(o, "system", s.get("Id", sp), {"Health": (s.get("Status") or {}).get("HealthRollup") or (s.get("Status") or {}).get("Health")}, node)
    for mp in members(get, "/redfish/v1/Managers"):
        m = get(mp)
        o.add("rt_bmc_manager_info", "gauge", "BMC firmware", {**node, "manager": m.get("Id", mp), "firmware": m.get("FirmwareVersion", "")}, 1)
    for cp in members(get, "/redfish/v1/Chassis"):
        c = get(cp)
        lab = {**node, "chassis": c.get("Id", cp)}
        health(o, "chassis", lab["chassis"], c.get("Status"), node)
        if "Thermal" in c:
            t = get(c["Thermal"]["@odata.id"])
            for x in t.get("Temperatures", []):
                if x.get("ReadingCelsius") is None:
                    continue
                tl = {**lab, "sensor": x.get("Name", ""), "context": x.get("PhysicalContext", "")}
                if "TempLimit" in tl["sensor"]:
                    # NVIDIA Grace / Hopper "TempLimit": degrees left before thermal throttling, not a temperature
                    # (it reads below the average temperature it relates to), like nvidia-smi's "T.Limit Temp"
                    o.add("rt_bmc_temperature_headroom_celsius", "gauge", "Degrees left before the CPU / GPU throttles (NVIDIA TempLimit)", tl, x["ReadingCelsius"])
                    continue
                o.add("rt_bmc_temperature_celsius", "gauge", "Temperature sensor of the BMC (inlet air: sensor named Inlet or context Intake)", tl, x["ReadingCelsius"])
                if x.get("UpperThresholdCritical") is not None:
                    o.add("rt_bmc_temperature_critical_celsius", "gauge", "Critical threshold of the sensor, set by the vendor", tl, x["UpperThresholdCritical"])
                health(o, "temperature", x.get("Name", ""), x.get("Status"), lab)
            for x in t.get("Fans", []):
                if x.get("Reading") is not None:
                    unit = "ratio" if x.get("ReadingUnits") == "Percent" else "rpm"
                    o.add(f"rt_bmc_fan_speed_{unit}", "gauge", "Fan speed", {**lab, "fan": x.get("Name", "")},
                          x["Reading"] / 100 if unit == "ratio" else x["Reading"])
                health(o, "fan", x.get("Name", ""), x.get("Status"), lab)
        if "Power" in c:
            p = get(c["Power"]["@odata.id"])
            for x in p.get("PowerControl", []):
                if x.get("PowerConsumedWatts") is not None:
                    o.add("rt_bmc_power_consumed_watts", "gauge", "Power drawn by the chassis", {**lab, "control": x.get("Name", "")}, x["PowerConsumedWatts"])
            for x in p.get("PowerSupplies", []):
                pl = {**lab, "psu": x.get("Name", "")}
                for k, metric in (("PowerInputWatts", "input"), ("LastPowerOutputWatts", "output")):
                    if x.get(k) is not None:
                        o.add("rt_bmc_psu_power_watts", "gauge", "Power supply input / output power", {**pl, "direction": metric}, x[k])
                health(o, "psu", x.get("Name", ""), x.get("Status"), lab)
    # event logs (SEL): entries by severity; a new Critical entry is a hardware event the OS may not log
    for base in ("/redfish/v1/Managers", "/redfish/v1/Systems"):
        for owner in members(get, base):
            for lp in members(get, owner + "/LogServices"):
                count, path, pages = {}, lp + "/Entries", 0
                while path and pages < 20:  # ponytail: first 20 pages; a full SEL is a few hundred entries
                    try:
                        e = get(path)
                    except (OSError, ValueError) as err:
                        warn(f"redfish: {err}")
                        break
                    for x in e.get("Members", []):
                        sev = x.get("Severity", "")
                        count[sev] = count.get(sev, 0) + 1
                    path, pages = e.get("Members@odata.nextLink"), pages + 1
                for sev, n in count.items():
                    o.add("rt_bmc_log_entries", "gauge", "Entries in a BMC event log, by severity (level; Critical: a hardware fault)",
                          {**node, "owner": "/".join(owner.rstrip("/").split("/")[-2:]), "log": lp.rstrip("/").split("/")[-1],
                           "level": sev}, n)


def redfish_walk():
    o, up, t0 = Out(), 0, time.monotonic()
    if not REDFISH_URL:
        log("redfish: REDFISH_URL is not set")
    else:
        try:
            get, close = redfish_get_fn()
            try:
                get("/redfish/v1/")  # service root: reachable and the account accepted, else down
                redfish(o, get)
                up = 1
            finally:
                close()
        except (OSError, ValueError, KeyError) as e:
            read_errors["redfish"] = read_errors.get("redfish", 0) + 1
            warn(f"redfish: walk failed: {e!r}")
    dt = time.monotonic() - t0
    if not redfish_cache["out"] or up != redfish_cache["up"]:  # first walk and every change of state
        warn(f"redfish: {'up' if up else 'DOWN'}, {len(o.lines)} series in {dt:.1f} s from {REDFISH_URL}")
    node = {"node": REDFISH_NODE} if REDFISH_NODE else {}
    o.add("rt_bmc_up", "gauge", "1 if the BMC answered the last Redfish walk", node, up)
    o.add("rt_bmc_walk_seconds", "gauge", "Duration of the last Redfish walk", node, round(dt, 2))
    return o, up


def redfish_collect(o):
    """One walk at a time; scrapes within REDFISH_CACHE seconds of the last walk get its result."""
    with redfish_lock:
        if time.monotonic() - redfish_cache["t"] > REDFISH_CACHE:
            redfish_cache["out"], redfish_cache["up"] = redfish_walk()
            redfish_cache["t"] = time.monotonic()
        c = redfish_cache["out"]
    for name, meta in c.meta.items():
        o.meta.setdefault(name, meta)
    o.lines += c.lines


def collect():
    t0 = time.monotonic()
    o = Out()
    if "node" in COLLECTORS:
        node(o)
        isolated = cpulist(read("/sys/devices/system/cpu/isolated")) | cpulist(read("/sys/devices/system/cpu/nohz_full"))
        cpus = threads(o) | isolated
        per_cpu(o, cpus, isolated)
    if "nic" in COLLECTORS:
        nic(o)
    if "nvme" in COLLECTORS:
        nvme(o)
    if "redfish" in COLLECTORS:
        redfish_collect(o)
    if "pmu" in COLLECTORS:
        pmu(o, cpulist(read("/sys/devices/system/cpu/isolated")) | cpulist(read("/sys/devices/system/cpu/nohz_full")))
        resctrl(o)
    for what, n in read_errors.items():
        o.add("rt_observer_read_errors_total", "counter", "Files the exporter could not read (SELinux or permissions)", {"what": what}, n)
    o.add("rt_observer_scrape_seconds", "gauge", "Time to collect the metrics", {}, round(time.monotonic() - t0, 4))
    return o.text()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/metrics", "/"):
            self.send_error(404)
            return
        body = collect().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if "--once" in sys.argv:
        assert cpulist("0-2,5") == {0, 1, 2, 5}
        sfp = bytearray(512)
        sfp[92] = 0x68
        sfp[20:36] = b"FINISAR CORP.   "
        struct.pack_into(">hHHHH", sfp, 256 + 96, 40 * 256, 33000, 3000, 5000, 4000)
        m = optics(2, bytes(sfp))
        assert (m["temperature"], m["voltage"], m["vendor"]) == (40.0, 3.3, "FINISAR CORP.")
        assert abs(m["bias"][0] - 6e-3) < 1e-12 and abs(m["tx_power"][0] - 5e-4) < 1e-12 and abs(m["rx_power"][0] - 4e-4) < 1e-12
        r, w = os.pipe()  # a group read: nr, time enabled, time running, values
        os.write(w, struct.pack("5Q", 2, 200, 100, 10, 30))
        assert group_values(r, 2) == [20, 60]
        import tempfile
        with tempfile.TemporaryDirectory() as rd:  # a resctrl tree: default group and one monitoring group
            for p, v in (("mon_data/mon_L3_00/llc_occupancy", "1048576"), ("mon_data/mon_L3_00/mbm_total_bytes", "Unavailable"),
                         ("mon_groups/du/mon_data/mon_L3_01/mbm_local_bytes", "4096")):
                os.makedirs(os.path.dirname(f"{rd}/{p}"), exist_ok=True)
                with open(f"{rd}/{p}", "w") as f:
                    f.write(v + "\n")
            rc = Out()
            resctrl(rc, rd)
            t = rc.text()
            assert 'rt_resctrl_llc_occupancy_bytes{group="default",domain="00"} 1048576' in t, t
            assert 'rt_resctrl_memory_bandwidth_bytes_total{group="mon_groups/du",domain="01",scope="local"} 4096' in t, t
            assert "Unavailable" not in t and 'scope="total"' not in t
        assert gts("32.0 GT/s PCIe") == 32e9 and gts("Unknown") is None
        with tempfile.TemporaryDirectory() as td:  # a GH200: NIC PF + VF on domain 0000, NVMe on 0004, PCIe PMU
            for p, v in (("pci/0000:01:00.0/class", "0x020000"), ("pci/0000:01:00.0/numa_node", "0"),
                         ("pci/0000:01:00.2/class", "0x020000"), ("pci/0000:01:00.2/physfn", ""),
                         ("pci/0004:01:00.0/class", "0x010802"), ("pci/000a:01:00.0/class", "0x020000"),
                         ("pmu/nvidia_pcie_pmu_0/format/root_port", "config1:0-9"),
                         ("pmu/nvidia_pcie_pmu_0/format/event", "config:0-32"),
                         ("pmu/nvidia_pcie_pmu_0/events/wr_bytes_loc", "event=0x2")):
                os.makedirs(os.path.dirname(f"{td}/{p}"), exist_ok=True)
                with open(f"{td}/{p}", "w") as f:
                    f.write(v + "\n")
            PMU_DIR, saved = f"{td}/pmu", PMU_DIR
            try:
                ports = nic_root_ports(f"{td}/pci")
                assert ports == [("nvidia_pcie_pmu_0", 0, {"root_port": "0", "pci_address": "0000:01:00.0", "driver": ""})], ports
                assert event_config("nvidia_pcie_pmu_0", "wr_bytes_loc", "root_port=0x4") == (2, 4)
            finally:
                PMU_DIR = saved
        log = bytearray(512)
        log[0:6] = bytes([0, 0x3C, 0x01, 100, 10, 3])  # 316 K, 100 % spare, 10 % threshold, 3 % used
        log[48:50] = (1000).to_bytes(2, "little")
        log[160] = 2
        f = smart_fields(bytes(log))
        assert abs(f["temperature_celsius"] - 42.85) < 1e-9 and f["percentage_used_ratio"] == 0.03
        assert f["data_written_bytes_total"] == 512000000 and f["media_errors_total"] == 2
        rf = {  # a minimal Supermicro-like Redfish tree
            "/redfish/v1/Systems": {"Members": [{"@odata.id": "/redfish/v1/Systems/1"}]},
            "/redfish/v1/Systems/1": {"Id": "1", "Model": "ARS-111GL-NHR", "BiosVersion": "2.1", "PowerState": "On",
                                      "Status": {"Health": "OK", "HealthRollup": "Warning"}},
            "/redfish/v1/Systems/1/LogServices": {"Members": []},
            "/redfish/v1/Managers": {"Members": [{"@odata.id": "/redfish/v1/Managers/1"}]},
            "/redfish/v1/Managers/1": {"Id": "1", "FirmwareVersion": "01.04"},
            "/redfish/v1/Managers/1/LogServices": {"Members": [{"@odata.id": "/redfish/v1/Managers/1/LogServices/Log1"}]},
            "/redfish/v1/Managers/1/LogServices/Log1/Entries": {"Members": [{"Severity": "Critical"}, {"Severity": "OK"}],
                                                                "Members@odata.nextLink": "/next"},
            "/next": {"Members": [{"Severity": "Critical"}]},
            "/redfish/v1/Chassis": {"Members": [{"@odata.id": "/redfish/v1/Chassis/1"}]},
            "/redfish/v1/Chassis/1": {"Id": "1", "Status": {"State": "Enabled", "Health": "OK"},
                                      "Thermal": {"@odata.id": "/t"}, "Power": {"@odata.id": "/p"}},
            "/t": {"Temperatures": [{"Name": "CPU_0_TempLimit_0", "ReadingCelsius": 36.688, "PhysicalContext": "CPU"},
                                    {"Name": "Inlet Temp", "ReadingCelsius": 24, "PhysicalContext": "Intake",
                                     "UpperThresholdCritical": 45, "Status": {"State": "Enabled", "Health": "OK"}},
                                    {"Name": "Empty", "ReadingCelsius": None}],
                   "Fans": [{"Name": "FAN1", "Reading": 6300, "ReadingUnits": "RPM", "Status": {"Health": "Critical"}}]},
            "/p": {"PowerControl": [{"Name": "System", "PowerConsumedWatts": 712}],
                   "PowerSupplies": [{"Name": "PSU2", "PowerInputWatts": 380, "Status": {"State": "Absent"}}]},
        }
        def fake_get(path):
            if path not in rf:
                raise OSError(path)
            return rf[path]
        ro, saved, REDFISH_NODE = Out(), REDFISH_NODE, ""
        redfish(ro, fake_get)
        REDFISH_NODE = saved
        t = ro.text()
        for want in ('rt_bmc_temperature_celsius{chassis="1",sensor="Inlet Temp",context="Intake"} 24',
                     'rt_bmc_temperature_critical_celsius{chassis="1",sensor="Inlet Temp",context="Intake"} 45',
                     'rt_bmc_fan_speed_rpm{chassis="1",fan="FAN1"} 6300',
                     'rt_bmc_temperature_headroom_celsius{chassis="1",sensor="CPU_0_TempLimit_0",context="CPU"} 36.688', 'rt_bmc_health{chassis="1",kind="fan",name="FAN1"} 2',
                     'rt_bmc_health{kind="system",name="1"} 1', 'rt_bmc_power_consumed_watts{chassis="1",control="System"} 712',
                     'rt_bmc_psu_power_watts{chassis="1",psu="PSU2",direction="input"} 380',
                     'rt_bmc_log_entries{owner="Managers/1",log="Log1",level="Critical"} 2', 'rt_bmc_manager_info{manager="1",firmware="01.04"} 1'):
            assert want in t, want
        assert 'rt_bmc_temperature_celsius{chassis="1",sensor="CPU_0_TempLimit_0"' not in t
        assert "PSU2\",kind" not in t and 'name="PSU2"' not in t  # absent PSU: no health series
        text = collect()
        assert text.endswith("\n")
        sys.stdout.write(text)
    else:
        ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
