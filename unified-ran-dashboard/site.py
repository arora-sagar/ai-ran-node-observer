#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright AI-RAN-Node-Observer Authors
# SPDX-License-Identifier: Apache-2.0
"""Unified RAN dashboard: the DU server, its pods and their radios, and the CU site, with the state of each
part from the cluster's Prometheus (Thanos querier).

GET /             the page (index.html)
GET /api/status   {"config": ..., "data": {query name: [{"labels": {...}, "value": float}]}, "time": ..., "errors": [...]}

Only the fixed queries below are run (no PromQL from the browser), at most once every CACHE_SECONDS,
with the pod's service account token (bound to cluster-monitoring-view: read-only).
Local test without a cluster: site.py --mock mock-status.json, then open http://localhost:8080
Python standard library only.
"""
import json
import math
import os
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("SITE_CONFIG", os.path.join(HERE, "site-config.json"))
PROM_URL = os.environ.get("PROM_URL", "https://thanos-querier.openshift-monitoring.svc:9091")
TOKEN_FILE = os.environ.get("TOKEN_FILE", "/var/run/secrets/kubernetes.io/serviceaccount/token")
CA_FILE = os.environ.get("CA_FILE", "/etc/site-ca/service-ca.crt")
PORT = int(os.environ.get("PORT", "8080"))
CACHE_SECONDS = float(os.environ.get("CACHE_SECONDS", "15"))


def queries(node):
    """Name -> PromQL. The node is the only value taken from the configuration (quoted, no regex)."""
    n = json.dumps(node)  # a valid PromQL string literal
    # port counters for a packet lost or damaged at the port or the optics (mlx5 names)
    PORT_DROPS = ("rx_crc_errors_phy|rx_symbol_err_phy|rx_pcs_symbol_err_phy|rx_discards_phy|tx_discards_phy|tx_errors_phy"
                  "|rx_out_of_buffer|rx_oversize_pkts_phy|rx_undersize_pkts_phy|rx_fragments_phy|rx_jabbers_phy")
    on_node = f'kube_pod_info{{node={n}}}'
    return {
        # server, from the BMC (redfish-observer.yaml) and the node collector
        "bmc_up": f"max(rt_bmc_up{{node={n}}})",
        "inlet_c": f'max(rt_bmc_temperature_celsius{{node={n},sensor=~"(?i).*inlet.*"}})',
        "inlet_limit_c": f'min(rt_bmc_temperature_critical_celsius{{node={n},sensor=~"(?i).*inlet.*"}})',
        "cpu_c": f'max(rt_bmc_temperature_celsius{{node={n},context="CPU"}})',
        "gpu_c": f'max(rt_bmc_temperature_celsius{{node={n},context="GPU"}})',
        "headroom_c": f"min(rt_bmc_temperature_headroom_celsius{{node={n}}})",
        "power_w": f"sum(rt_bmc_power_consumed_watts{{node={n}}})",
        "parts_not_ok": f"count(rt_bmc_health{{node={n}}} > 0) or (max(rt_bmc_up{{node={n}}}) * 0)",
        "ptp_state": f"min by (process) (openshift_ptp_clock_state{{node={n}}})",
        "ptp_offset_ns": f"max(max_over_time(abs(openshift_ptp_offset_ns{{node={n}}})[5m:15s]))",
        "cpu_ghz": f"avg(rt_cpu_frequency_hertz{{node={n}}}) / 1e9",
        # the server's fronthaul port and its optical module (nic-observer): weakest lane, and packets the
        # port dropped or received damaged in the last 15 minutes, per counter
        "fh_rx_dbm": f"min by (interface) (10 * log10(rt_nic_optics_rx_power_watts{{node={n}}} * 1000))",
        "fh_port_drops": f'sum by (interface, stat) (increase(rt_nic_port_stat_total{{node={n},stat=~"{PORT_DROPS}"}}[15m]))',
        "fh_link_flaps": f"sum by (interface) (increase(rt_nic_carrier_changes_total{{node={n}}}[15m]))",
        # pods on the node, their GPU / MIG slice and how busy it is
        "pods": f'max by (namespace, pod) (kube_pod_status_phase{{phase="Running"}} == 1) and on (namespace, pod) {on_node}',
        "gpu_request": f'max by (namespace, pod, resource) (kube_pod_container_resource_requests{{resource=~"nvidia_com_(mig_.+|gpu)"}}) and on (namespace, pod) {on_node}',
        "gpu_busy": 'max by (gpu, GPU_I_ID, GPU_I_PROFILE, exported_pod) ({__name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_GR_ENGINE_ACTIVE"})',
        # DU outcome, from the DUs' own metrics (the same as the ran_du:* rules of alerts.yaml, which need
        # the namespacesWithoutLabelEnforcement exemption; the page does not)
        "du_margin": '1 - histogram_quantile(0.99, sum by (pod, le) (rate(oai_l1_slot_tick_to_done_seconds_bucket{direction="dl"}[2m]))) / on (pod) max by (pod) (oai_du_slot_budget_seconds{direction="dl"})',
        "du_late_slots": 'sum by (pod) (rate(oai_l1_slots_over_budget_total{direction="dl"}[2m]))',
        "du_slot_p99_s": 'histogram_quantile(0.99, sum by (pod, le) (rate(aerial_cuphycp_slot_tick_to_done_seconds_bucket{direction="dl"}[2m])))',
        "du_outside_window": 'sum by (pod) (rate(oai_fh_rx_packets_total{timing=~"late|early"}[2m])) or sum by (pod) (rate(aerial_cuphycp_late_uplane_rx_packets_total[2m]) + rate(aerial_cuphycp_early_uplane_rx_packets_total[2m]))',
        "du_on_time": 'sum by (pod) (rate(oai_fh_rx_packets_total{timing="on_time"}[2m])) / sum by (pod) (rate(oai_fh_rx_packets_total[2m]))'
                      ' or sum by (pod) (rate(aerial_cuphycp_on_time_uplane_rx_packets_total[2m])) / sum by (pod) (rate(aerial_cuphycp_on_time_uplane_rx_packets_total[2m])'
                      ' + rate(aerial_cuphycp_early_uplane_rx_packets_total[2m]) + rate(aerial_cuphycp_late_uplane_rx_packets_total[2m]))',
        # traffic on the pod's kernel interfaces (F1-U / N3; the DPDK fronthaul is not counted), Mb/s, over
        # the last two cAdvisor samples (irate), so the page follows a test within one scrape, not 2 minutes
        "du_mbps": f'(label_replace(sum by (namespace, pod) (irate(container_network_receive_bytes_total[2m])), "direction", "rx", "", "") or label_replace(sum by (namespace, pod) (irate(container_network_transmit_bytes_total[2m])), "direction", "tx", "", "")) * 8 / 1e6 and on (namespace, pod) {on_node}',
        # Aerial PHY (cuphycontroller, per pod; MAC and RLC above FAPI are OAI L2's, the mac_* queries below)
        "aer_crc": "sum by (pod) (rate(aerial_cuphycp_pusch_rx_tb_crc_error_total[2m])) / sum by (pod) (rate(aerial_cuphycp_pusch_rx_tb_total[2m]))",
        "aer_mbps": '(label_replace(sum by (pod) (irate(aerial_cuphy_pdsch_tx_tb_bytes_total[2m])), "direction", "dl", "", "") or label_replace(sum by (pod) (irate(aerial_cuphycp_pusch_rx_tb_bytes_total[2m])), "direction", "ul", "", "")) * 8 / 1e6',
        "aer_lost_prb": 'sum by (pod) (rate(aerial_cuphycp_uplane_lost_prb_total{channel="pusch"}[2m]))',
        "aer_prach": "sum by (pod) (rate(aerial_cuphy_prach_rx_preambles_total[2m]))",
        # users and radio link, MAC and RLC (OAI endpoint, per DU pod)
        "mac_ues": "sum by (pod) (oai_mac_cell_ues)",
        "mac_mbps": "sum by (pod, direction) (irate(oai_mac_ue_bytes_total[2m])) * 8 / 1e6",
        "mac_mcs": "avg by (pod, direction) (oai_mac_ue_mcs)",
        "mac_bler": "avg by (pod, direction) (oai_mac_ue_bler)",
        "mac_cqi": "avg by (pod) (oai_mac_ue_cqi)",
        "mac_rank": "avg by (pod) (oai_mac_ue_dl_rank)",
        "mac_snr_db": 'avg by (pod) (oai_mac_ue_snr_db{channel="pusch"})',
        "mac_lost": "sum by (pod, direction) (rate(oai_mac_ue_harq_failures_total[2m]))",
        "rlc_retx": "sum by (pod) (rate(oai_rlc_retransmitted_pdus_total[2m]))",
        "rlc_dropped": "sum by (pod) (rate(oai_rlc_dropped_total[2m]))",
        # the same from OCUDU (ocudu-metrics.yaml: Telegraf in the DU's namespace, so keyed by namespace);
        # OCUDU reports per 1 s period, so its values are already per second
        "ocu_ues": "count by (namespace) (ocudu_ue_cqi)",
        "ocu_mbps": '(label_replace(sum by (namespace) (ocudu_ue_dl_brate), "direction", "dl", "", "") or label_replace(sum by (namespace) (ocudu_ue_ul_brate), "direction", "ul", "", "")) / 1e6',
        "ocu_mcs": 'label_replace(avg by (namespace) (ocudu_ue_dl_mcs), "direction", "dl", "", "") or label_replace(avg by (namespace) (ocudu_ue_ul_mcs), "direction", "ul", "", "")',
        "ocu_bler": 'label_replace(sum by (namespace) (ocudu_ue_dl_nof_nok) / sum by (namespace) (ocudu_ue_dl_nof_ok + ocudu_ue_dl_nof_nok), "direction", "dl", "", "") or label_replace(sum by (namespace) (ocudu_ue_ul_nof_nok) / sum by (namespace) (ocudu_ue_ul_nof_ok + ocudu_ue_ul_nof_nok), "direction", "ul", "", "")',
        "ocu_cqi": "avg by (namespace) (ocudu_ue_cqi)",
        "ocu_rank": "avg by (namespace) (ocudu_ue_dl_ri)",
        "ocu_snr_db": "avg by (namespace) (ocudu_ue_pusch_snr_db)",
        "ocu_pusch_ms": "max by (namespace) (ocudu_du_low_ul_max_latency_us) / 1e3",
        "ocu_dl_slot_ms": "max by (namespace) (ocudu_du_low_dl_slot_max_latency_us) / 1e3",
        "ocu_on_time": "sum by (namespace) (ocudu_ofh_ul_received_packets_on_time) / sum by (namespace) (ocudu_ofh_ul_received_packets_total)",
        "ocu_late_dl": "sum by (namespace) (ocudu_ofh_dl_transmitter_stats_late_dl_slots)",
        "du_metrics_oai": "count by (pod) (oai_du_info)",
        "du_metrics_aerial": "count by (pod) (aerial_cuphycp_slot_processing_duration_us_count)",
        "llm_requests": 'sum by (pod) ({__name__=~"vllm:num_requests_running"})',
        # resources of each pod on the node: cAdvisor (usage) and kube-state-metrics (limits, huge pages)
        "pod_cpu_cores": f'sum by (namespace, pod) (rate(container_cpu_usage_seconds_total{{container!="",container!="POD"}}[2m])) and on (namespace, pod) {on_node}',
        "pod_cpu_limit": f'sum by (namespace, pod) (kube_pod_container_resource_limits{{resource="cpu"}}) and on (namespace, pod) {on_node}',
        "pod_mem_bytes": f'sum by (namespace, pod) (container_memory_working_set_bytes{{container!="",container!="POD"}}) and on (namespace, pod) {on_node}',
        "pod_mem_limit": f'sum by (namespace, pod) (kube_pod_container_resource_limits{{resource="memory"}}) and on (namespace, pod) {on_node}',
        "pod_hugepages": f'sum by (namespace, pod) (kube_pod_container_resource_requests{{resource=~"hugepages.*"}}) and on (namespace, pod) {on_node}',
        "pod_disk_bytes": f'(pod:container_fs_usage_bytes:sum or sum by (namespace, pod) (container_fs_usage_bytes{{container!="",container!="POD"}})) and on (namespace, pod) {on_node}',
        # GPU memory of each MIG slice (MiB), with the pod using it
        "gpu_mem_used_mib": 'max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_USED_BYTES) / 1048576 or max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_USED)',
        "gpu_mem_free_mib": 'max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_FREE_BYTES) / 1048576 or max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_FREE)',
        # what this project collects: series per metric name (observer, DU endpoints, recording rules)
        "series_by_name": 'count by (__name__) ({__name__=~"rt_.+|ran_.+|oai_.+|ocudu_.+|aerial_.+"})',
    }


def prom_query(q, token, ctx):
    url = f"{PROM_URL}/api/v1/query?" + urllib.parse.urlencode({"query": q})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
        body = json.load(r)
    # drop NaN / ±Inf (a 0/0 ratio without traffic): json.dumps writes them as bare NaN, which browsers
    # refuse to parse, and the whole page fails; a dropped value shows as "–"
    vals = ((s["metric"], float(s["value"][1])) for s in body["data"]["result"])
    return [{"labels": m, "value": v} for m, v in vals if math.isfinite(v)]


cache = {"t": -1e9, "body": b""}
lock = threading.Lock()
MOCK = None


def status():
    with lock:
        if time.monotonic() - cache["t"] < CACHE_SECONDS:
            return cache["body"]
        cfg = json.load(open(CONFIG))
        if MOCK is not None:
            res = {"config": cfg, "data": json.load(open(MOCK))["data"], "errors": []}
        else:
            data, errors = {}, []
            try:
                token = open(TOKEN_FILE).read().strip()
                ctx = ssl.create_default_context(cafile=CA_FILE if os.path.exists(CA_FILE) else None)
                for name, q in queries(cfg["node"]).items():
                    try:
                        data[name] = prom_query(q, token, ctx)
                    except Exception as e:  # one failing query must not blank the page
                        errors.append(f"{name}: {e}")
            except OSError as e:
                errors.append(f"prometheus: {e}")
            if errors:
                sys.stderr.write(f"{time.strftime('%H:%M:%S')} {len(errors)} query errors, first: {errors[0]}\n")
            res = {"config": cfg, "data": data, "errors": errors}
        res["time"] = time.time()
        cache["body"], cache["t"] = json.dumps(res).encode(), time.monotonic()
        return cache["body"]


class Handler(BaseHTTPRequestHandler):
    def send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; script-src 'self' 'unsafe-inline'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self.send(200, "text/html; charset=utf-8", open(os.path.join(HERE, "index.html"), "rb").read())
        elif path == "/api/status":
            self.send(200, "application/json", status())
        elif path == "/healthz":
            self.send(200, "text/plain", b"ok\n")
        else:
            self.send(404, "text/plain", b"not found\n")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if "--check" in sys.argv:  # self-check: queries are built and quoted
        q = queries('node"x')
        assert 'node="node\\"x"' in q["inlet_c"] and len(q) == 60, q["inlet_c"]
        print("ok")
        sys.exit(0)
    if "--mock" in sys.argv:
        MOCK = sys.argv[sys.argv.index("--mock") + 1]
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
