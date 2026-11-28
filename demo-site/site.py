#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Lab overview page: the DU server, its pods and their radios, and the CU site, with the state of each
part from the cluster's Prometheus (Thanos querier).

GET /             the page (index.html)
GET /api/status   {"config": ..., "data": {query name: [{"labels": {...}, "value": float}]}, "time": ..., "errors": [...]}

Only the fixed queries below are run (no PromQL from the browser), at most once every CACHE_SECONDS,
with the pod's service account token (bound to cluster-monitoring-view: read-only).
Local test without a cluster: site.py --mock mock-status.json, then open http://localhost:8080
Python standard library only.
"""
import json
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
    on_node = f'kube_pod_info{{node={n}}}'
    return {
        # server, from the BMC (redfish-observer.yaml) and the node collector
        "bmc_up": f"max(ran_bmc_up{{node={n}}})",
        "inlet_c": f'max(ran_bmc_temperature_celsius{{node={n},sensor=~"(?i).*inlet.*"}})',
        "cpu_c": f'max(ran_bmc_temperature_celsius{{node={n},context="CPU"}})',
        "gpu_c": f'max(ran_bmc_temperature_celsius{{node={n},context="GPU"}})',
        "headroom_c": f"min(ran_bmc_temperature_headroom_celsius{{node={n}}})",
        "power_w": f"sum(ran_bmc_power_consumed_watts{{node={n}}})",
        "parts_not_ok": f"count(ran_bmc_health{{node={n}}} > 0) or (max(ran_bmc_up{{node={n}}}) * 0)",
        "ptp_state": f"min by (process) (openshift_ptp_clock_state{{node={n}}})",
        "ptp_offset_ns": f"max(abs(openshift_ptp_max_offset_ns{{node={n}}}))",
        "cpu_ghz": f"avg(ran_cpu_frequency_hertz{{node={n}}}) / 1e9",
        # pods on the node, their GPU / MIG slice and how busy it is
        "pods": f'max by (namespace, pod) (kube_pod_status_phase{{phase="Running"}} == 1) and on (namespace, pod) {on_node}',
        "gpu_request": f'max by (namespace, pod, resource) (kube_pod_container_resource_requests{{resource=~"nvidia_com_(mig_.+|gpu)"}}) and on (namespace, pod) {on_node}',
        "gpu_busy": 'max by (gpu, GPU_I_ID, GPU_I_PROFILE, exported_pod, pod) ({__name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_GR_ENGINE_ACTIVE"})',
        # DU outcome, from the DUs' own metrics (the same as the ran_du:* rules of alerts.yaml, which need
        # the namespacesWithoutLabelEnforcement exemption; the page does not)
        "du_margin": '1 - histogram_quantile(0.99, sum by (pod, le) (rate(oai_l1_slot_tick_to_done_seconds_bucket{direction="dl"}[2m]))) / on (pod) max by (pod) (oai_du_slot_budget_seconds{direction="dl"})',
        "du_late_slots": 'sum by (pod) (rate(oai_l1_slots_over_budget_total{direction="dl"}[2m]))',
        "du_slot_p99_s": "max by (pod) (histogram_quantile(0.99, sum by (pod, channel, le) (rate(aerial_cuphycp_slot_processing_duration_us_bucket[2m])))) / 1e6",
        "du_outside_window": 'sum by (pod) (rate(oai_fh_rx_packets_total{timing=~"late|early"}[2m])) or sum by (pod) (rate(aerial_cuphycp_late_uplane_rx_packets_total[2m]) + rate(aerial_cuphycp_early_uplane_rx_packets_total[2m]))',
        "du_on_time": 'sum by (pod) (rate(oai_fh_rx_packets_total{timing="on_time"}[2m])) / sum by (pod) (rate(oai_fh_rx_packets_total[2m]))',
        # traffic on the pod's kernel interfaces (F1-U / N3; the DPDK fronthaul is not counted), Mb/s
        "du_mbps": f'(label_replace(sum by (namespace, pod) (rate(container_network_receive_bytes_total[2m])), "direction", "rx", "", "") or label_replace(sum by (namespace, pod) (rate(container_network_transmit_bytes_total[2m])), "direction", "tx", "", "")) * 8 / 1e6 and on (namespace, pod) {on_node}',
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
        "gpu_mem_used_mib": 'max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_USED)',
        "gpu_mem_free_mib": 'max by (gpu, GPU_I_ID, exported_pod, pod) (DCGM_FI_DEV_FB_FREE)',
        # what this project collects: series per metric name (observer, DU endpoints, recording rules)
        "series_by_name": 'count by (__name__) ({__name__=~"ran_.+|oai_.+"})',
    }


def prom_query(q, token, ctx):
    url = f"{PROM_URL}/api/v1/query?" + urllib.parse.urlencode({"query": q})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
        body = json.load(r)
    return [{"labels": s["metric"], "value": float(s["value"][1])} for s in body["data"]["result"]]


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
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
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
        assert 'node="node\\"x"' in q["inlet_c"] and len(q) == 31, q["inlet_c"]
        print("ok")
        sys.exit(0)
    if "--mock" in sys.argv:
        MOCK = sys.argv[sys.argv.index("--mock") + 1]
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
