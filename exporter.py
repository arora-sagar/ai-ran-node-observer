#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only Prometheus exporter for what decides a DU's slot deadline on a node, and that the
platform exporters (node-exporter, cAdvisor, DCGM, PTP, SR-IOV) do not show:
  - per-thread scheduling of the RAN processes: policy/priority, pinning, involuntary context
    switches, run-queue wait, page faults, joined to the pod by its UID
  - per-cpu noise on the cpus those threads may use: interrupts and IPIs by source, softirqs,
    idle state residency, frequency
  - node facts that change behaviour: isolation, sysctls, huge pages, THP, kernel, the PMUs
    available for memory bandwidth / cache counters

With COLLECTORS=nic (a second DaemonSet, in the host network namespace) it reports the NICs
instead:
  - per-VF packets, bytes and drops, as the PF counts them (what `ip -s link show <pf>` shows)
  - physical port counters of the PFs (ethtool -S: *_phy, discards, out_of_buffer, pause, crc)
  - SFP/QSFP optics (ethtool -m: temperature, voltage, laser bias, TX and RX optical power)

With COLLECTORS=pmu (a third DaemonSet, CAP_PERFMON) it reports hardware counters:
  - per cpu: cycles, instructions, L1D/L2D refills, last-level cache reads and read misses, i.e.
    IPC and misses per kilo-instruction of whatever runs there (on the DU's exclusive cores, the
    DU container); counters of the core PMU (PMU_CORE), events by their sysfs names
  - per socket on Grace (nvidia_scf_pmu_*): memory read/write traffic and system-level cache
    requests and refills, shared by everything on the socket
  Counters are opened once and only read afterwards. Reading a cpu's counters makes the kernel run
  a short function on that cpu (an IPI), once per scrape; PMU_CPUS limits the cpus counted.

Only reads: /proc and /sys, netlink link dumps, ethtool "get" requests and perf counters. The node collector needs
no capability (hostPID makes the other pods' processes visible, the files read are world-readable);
the nic collector needs CAP_NET_ADMIN for the optics only (the kernel requires it to read a module
EEPROM). Metrics are computed on each scrape (no background work).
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
# (empty: all cpus of the core PMU), and "pmu glob:event,event;..." for uncore PMUs. Defaults: Grace (Neoverse V2)
# and, on Grace Hopper, the GPU's reads and writes of CPU memory over NVLink-C2C (c2c0: ATS-translated, c2c1: not).
# Neoverse V2 has 6 programmable counters plus the cycle counter: at most 6 events besides cpu_cycles.
PMU_CORE = os.environ.get("PMU_CORE", "armv8_pmuv3_0")
PMU_EVENTS = os.environ.get("PMU_EVENTS",
    "cpu_cycles,inst_retired,l1d_cache_refill,l2d_cache_refill,ll_cache_rd,ll_cache_miss_rd").split(",")
PMU_CPUS = os.environ.get("PMU_CPUS", "")
PMU_UNCORE = [(g, evs.split(",")) for g, _, evs in (x.partition(":") for x in os.environ.get("PMU_UNCORE",
    "nvidia_scf_pmu_*:cmem_rd_data,cmem_wr_total_bytes,scf_cache,scf_cache_refill;"
    "nvidia_nvlink_c2c*_pmu_*:rd_bytes_loc,wr_bytes_loc").split(";") if x)]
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
            o.add("ran_thread_info", "gauge", "Thread of a RAN process, with its scheduling policy and allowed cpus",
                  {**lab, "policy": POLICY.get(int(f[38]), f[38]), "cpus_allowed": allowed}, 1)
            o.add("ran_thread_rt_priority", "gauge", "Real-time priority (0 for non-RT policies)", lab, f[37])
            o.add("ran_thread_last_cpu", "gauge", "Cpu the thread last ran on", lab, f[36])
            o.add("ran_thread_context_switches_total", "counter", "Context switches; involuntary = preempted",
                  {**lab, "kind": "voluntary"}, st.get("voluntary_ctxt_switches", "0").strip())
            o.add("ran_thread_context_switches_total", "counter", "Context switches; involuntary = preempted",
                  {**lab, "kind": "involuntary"}, st.get("nonvoluntary_ctxt_switches", "0").strip())
            o.add("ran_thread_page_faults_total", "counter", "Page faults", {**lab, "kind": "minor"}, f[7])
            o.add("ran_thread_page_faults_total", "counter", "Page faults", {**lab, "kind": "major"}, f[9])
            if sched:
                run_ns, wait_ns = sched.split()[:2]
                o.add("ran_thread_cpu_seconds_total", "counter", "Time on a cpu", lab, int(run_ns) / 1e9)
                o.add("ran_thread_runqueue_wait_seconds_total", "counter",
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
        o.add("ran_cpu_info", "gauge", "Cpu settings: isolation, governor, driver, PM QoS resume latency",
              {"cpu": cpu, "isolated": str(cpu in isolated).lower(),
               "governor": read(f"{d}/cpufreq/scaling_governor") or "", "driver": read(f"{d}/cpufreq/scaling_driver") or "",
               "pm_qos_resume_latency_us": read(f"{d}/power/pm_qos_resume_latency_us") or ""}, 1)
        if cpu not in isolated or CPUFREQ_ISOLATED:
            khz = read(f"{d}/cpufreq/scaling_cur_freq")
            if khz and khz.isdigit():
                o.add("ran_cpu_frequency_hertz", "gauge", "Current cpu frequency", {"cpu": cpu}, int(khz) * 1000)
        for s in sorted(glob.glob(f"{d}/cpuidle/state[0-9]*")):
            lab = {"cpu": cpu, "state": read(f"{s}/name") or s[-1]}
            o.add("ran_cpu_idle_state_seconds_total", "counter", "Time in the idle state", lab, int(read(f"{s}/time") or 0) / 1e6)
            o.add("ran_cpu_idle_state_disabled", "gauge", "1 when the idle state is disabled", lab, read(f"{s}/disable") or 0)

    for path, metric, help_ in (("/proc/interrupts", "ran_cpu_interrupts_total", "Interrupts and IPIs on RAN cpus, by source"),
                                ("/proc/softirqs", "ran_cpu_softirqs_total", "Softirqs on RAN cpus, by type")):
        ncpu, rows = irq_table(path)
        for name, (desc, counts) in rows.items():
            for cpu in cpus:
                if cpu < len(counts) and counts[cpu]:
                    o.add(metric, "counter", help_, {"cpu": cpu, "source": name, "description": desc}, counts[cpu])


def node(o):
    o.add("ran_node_info", "gauge", "Kernel, command line and cpu isolation of the node",
          {"kernel": os.uname().release, "cmdline": read("/proc/cmdline") or "",
           "isolated": read("/sys/devices/system/cpu/isolated") or "", "nohz_full": read("/sys/devices/system/cpu/nohz_full") or "",
           "thp": read("/sys/kernel/mm/transparent_hugepage/enabled") or ""}, 1)
    for s in SYSCTLS:
        v = read(f"/proc/sys/{s}")
        if v is not None and re.fullmatch(r"-?\d+", v):
            o.add("ran_node_sysctl", "gauge", "Kernel tunables that affect real-time behaviour", {"name": s.replace("/", ".")}, v)
    for h in glob.glob("/sys/kernel/mm/hugepages/hugepages-*"):
        size = h.rsplit("-", 1)[1]
        o.add("ran_node_hugepages", "gauge", "Huge pages by size", {"size": size, "kind": "total"}, read(f"{h}/nr_hugepages") or 0)
        o.add("ran_node_hugepages", "gauge", "Huge pages by size", {"size": size, "kind": "free"}, read(f"{h}/free_hugepages") or 0)
    for p in sorted(os.listdir("/sys/bus/event_source/devices")) if os.path.isdir("/sys/bus/event_source/devices") else []:
        o.add("ran_node_pmu_info", "gauge", "Performance monitoring units the kernel exposes (e.g. nvidia_scf_pmu for memory bandwidth on Grace)", {"pmu": p}, 1)


# ---------------------------------------------------------------- pmu collector

PMU_DIR = "/sys/bus/event_source/devices"
perf_fds = {}  # (pmu, cpu) -> (group leader fd, [event names]); opened once, then only read
perf_lock = threading.Lock()
libc = ctypes.CDLL(None, use_errno=True)


def event_config(pmu, event):
    """(config, config1) of a sysfs event such as "event=0x2e,umask=0x41", placed by the PMU's format files."""
    spec = read(f"{PMU_DIR}/{pmu}/events/{event}")
    if spec is None:
        return None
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


def perf_group(pmu, events, cpu):
    """One group per (pmu, cpu): counted together, read with one read() (one IPI)."""
    ptype = int(read(f"{PMU_DIR}/{pmu}/type"))
    leader, names = -1, []
    for ev in events:
        conf = event_config(pmu, ev)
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
    groups += [(PMU_CORE, PMU_EVENTS, cpu) for cpu in sorted(core_cpus)] if os.path.isdir(f"{PMU_DIR}/{PMU_CORE}") else []
    for pattern, events in PMU_UNCORE:
        for d in sorted(glob.glob(f"{PMU_DIR}/{pattern}")):
            # uncore counters are not per cpu: open them on the cpu the driver handles them on
            groups += [(os.path.basename(d), [ev], min(cpulist(read(f"{d}/cpumask")) or {0})) for ev in events]
    for name, events, cpu in groups:
        key = (name, cpu, events[0] if name != PMU_CORE else "")
        with perf_lock:
            if key not in perf_fds:
                try:
                    perf_fds[key] = perf_group(name, events, cpu)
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
            if name == PMU_CORE:
                o.add("ran_pmu_cpu_events_total", "counter", "Core PMU events on a cpu, everything running there",
                      {"cpu": cpu, "isolated": str(cpu in isolated).lower(), "event": ev}, int(v))
            else:
                o.add("ran_pmu_uncore_events_total", "counter",
                      "Uncore PMU events (Grace SCF: cmem_rd_data in 32-byte beats, *_bytes* in bytes)",
                      {"pmu": name, "event": ev}, int(v))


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
        o.add("ran_nic_port_info", "gauge", "Port: driver, PCI address, state and speed (Mb/s)",
              {"interface": pf, "driver": os.path.basename(os.path.realpath(f"{d}/device/driver")),
               "pci_address": os.path.basename(os.path.realpath(f"{d}/device")), "operstate": read(f"{d}/operstate") or "",
               "speed": read(f"{d}/speed") or ""}, 1)
        o.add("ran_nic_carrier_changes_total", "counter", "Link up/down transitions", {"interface": pf},
              read(f"{d}/carrier_changes") or 0)
        try:
            for k, v in port_stats(pf).items():
                if PORT_STATS.fullmatch(k):
                    o.add("ran_nic_port_stat_total", "counter", "Port counters (ethtool -S), e.g. rx_discards_phy = dropped by the NIC",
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
                o.add("ran_nic_optics_info", "gauge", "Optical module", {**lab, "vendor": m["vendor"], "part_number": m["part"]}, 1)
                o.add("ran_nic_optics_temperature_celsius", "gauge", "Module temperature", lab, m["temperature"])
                o.add("ran_nic_optics_voltage_volts", "gauge", "Module supply voltage", lab, m["voltage"])
                for key, metric, help_ in (("bias", "ran_nic_optics_tx_bias_amperes", "Laser bias current"),
                                           ("tx_power", "ran_nic_optics_tx_power_watts", "Transmitted optical power"),
                                           ("rx_power", "ran_nic_optics_rx_power_watts", "Received optical power")):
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
            o.add("ran_nic_vf_info", "gauge", "VF of a PF, with its PCI address (as in the DU config) and MAC", {**lab, "mac": mac}, 1)
            for direction in ("rx", "tx"):
                for kind, metric in (("packets", "ran_nic_vf_packets_total"), ("bytes", "ran_nic_vf_bytes_total"),
                                     ("dropped", "ran_nic_vf_dropped_total")):
                    if f"{direction}_{kind}" in st:
                        o.add(metric, "counter", f"VF {kind} counted by the PF", {**lab, "direction": direction}, st[f"{direction}_{kind}"])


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
    if "pmu" in COLLECTORS:
        pmu(o, cpulist(read("/sys/devices/system/cpu/isolated")) | cpulist(read("/sys/devices/system/cpu/nohz_full")))
    for what, n in read_errors.items():
        o.add("ran_observer_read_errors_total", "counter", "Files the exporter could not read (SELinux or permissions)", {"what": what}, n)
    o.add("ran_observer_scrape_seconds", "gauge", "Time to collect the metrics", {}, round(time.monotonic() - t0, 4))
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
        text = collect()
        assert text.endswith("\n")
        sys.stdout.write(text)
    else:
        ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
