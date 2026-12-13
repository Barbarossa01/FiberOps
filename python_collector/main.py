import xml.etree.ElementTree as ET
from ncclient import manager
import json
import os
import requests
import time
import docker
from prometheus_client import Counter, Gauge, start_http_server

HOST = "localhost"
PORT = 830
USER = "netconf"
PASS = "netconf"
API_URL = "http://localhost:8000/olt-telemetry"
NS = {"pon": "urn:fiberops:pon-olt"}

# Settings you can change without editing the code, e.g. in PowerShell:
#   $env:POLL_INTERVAL = "5"; $env:POST_TO_API = "0"; ..\.venv\Scripts\python.exe main.py
POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "15"))  # seconds between polls
POST_TO_API = os.getenv("POST_TO_API", "1") != "0"         # 0 = don't send data to FastAPI/DynamoDB

# ---------------------------------------------------------------- Collector self-metrics
# These measure the collector and the OLT themselves - the numbers that matter in load tests.
COL_POLL_SECONDS  = Gauge("collector_poll_duration_seconds", "Time of the last NETCONF connect + get")
COL_PARSE_SECONDS = Gauge("collector_parse_duration_seconds", "Time to parse the last NETCONF reply")
COL_XML_BYTES     = Gauge("collector_payload_xml_bytes", "Size of the last NETCONF reply (XML)")
COL_JSON_BYTES    = Gauge("collector_payload_json_bytes", "Size of the last JSON sent to the API")
COL_ONTS          = Gauge("collector_onts_total", "Number of ONTs in the last poll")
COL_PORTS         = Gauge("collector_pon_ports_total", "Number of PON ports in the last poll")
COL_LAST_POLL     = Gauge("collector_last_poll_timestamp_seconds", "Unix time of the last successful OLT poll")
COL_LOOP_SECONDS  = Gauge("collector_loop_duration_seconds", "Time of one full loop (docker + OLT + API)")
COL_DOCKER_SECONDS = Gauge("collector_docker_stats_duration_seconds", "Time to read all Docker container stats")
COL_API_SECONDS   = Gauge("collector_api_post_duration_seconds", "Time of the last POST to the API")
COL_INTERVAL      = Gauge("collector_poll_interval_seconds", "Configured poll interval")
COL_POLL_ERRORS   = Counter("collector_poll_errors", "Failed OLT polls")
COL_API_ERRORS    = Counter("collector_api_errors", "Failed POSTs to the API", ["reason"])
COL_INTERVAL.set(POLL_INTERVAL)


def poll_olt():
    """Connect to the OLT over NETCONF, parse ports/ONTs/alarms, return them as a list."""
    t0 = time.perf_counter()
    with manager.connect(
        host=HOST,
        port=PORT,
        username=USER,
        password=PASS,
        hostkey_verify=False,
        look_for_keys=False,
        allow_agent=False,
    ) as m:
        response = m.get(filter=("xpath", (NS, "/pon:olt")))
        xml_data = response.data_xml
    COL_POLL_SECONDS.set(time.perf_counter() - t0)
    COL_XML_BYTES.set(len(xml_data.encode("utf-8")))
    t_parse = time.perf_counter()

    # Save raw XML snapshot
    with open(f"{HOST}_olt.xml", "w", encoding="utf-8") as f:
        f.write(xml_data)

    root = ET.fromstring(xml_data)
    pon_list = []
    for port in root.findall(".//pon:pon-port", NS):
        port_id = port.findtext("pon:port-id", default="", namespaces=NS)
        oper = port.findtext("pon:oper-status", default="unknown", namespaces=NS)
        current_PON_port = {"PON Port": port_id, "Status": oper, "ONT_list": []}

        for ont in port.findall("pon:ont", NS):
            current_ont = {
                "ONT_ID": ont.findtext("pon:ont-id", default="", namespaces=NS),
                "SN": ont.findtext("pon:serial-number", default="", namespaces=NS),
                "Status": ont.findtext("pon:status", default="unknown", namespaces=NS),
                "Rx Power (dBm)": ont.findtext("pon:rx-optical-power", default="N/A", namespaces=NS),
                "alarm_list": [],
            }
            for alarm in ont.findall("pon:active-alarm", NS):
                current_ont["alarm_list"].append({"ALARM": {
                    "Severity": alarm.findtext("pon:severity", default="", namespaces=NS),
                    "Type": alarm.findtext("pon:alarm-type", default="", namespaces=NS),
                    "Description": alarm.findtext("pon:description", default="", namespaces=NS),
                }})
            current_PON_port["ONT_list"].append(current_ont)
        pon_list.append(current_PON_port)

    COL_PARSE_SECONDS.set(time.perf_counter() - t_parse)
    COL_PORTS.set(len(pon_list))
    COL_ONTS.set(sum(len(p["ONT_list"]) for p in pon_list))
    return pon_list


# ---------------------------------------------------------------- Docker container metrics
# Cumulative values (CPU seconds, network bytes, disk I/O bytes) only ever grow.
# In Grafana use rate(...) on them, e.g. rate(container_network_receive_bytes_total[1m]) * 8 = bits/s.
C_LABELS = ["name"]
NET_LABELS = ["name", "interface"]

C_UP          = Gauge("container_up", "1 if the container is running, 0 if stopped", ["name", "image"])
C_CPU_PERCENT = Gauge("container_cpu_percent", "CPU usage in % of one core (like 'docker stats')", C_LABELS)
C_CPU_SECONDS = Gauge("container_cpu_usage_seconds_total", "Total CPU time used, in seconds", C_LABELS)
C_CPUS        = Gauge("container_cpus_online", "CPU cores available to the container", C_LABELS)
C_MEM_USAGE   = Gauge("container_memory_usage_bytes", "Memory used (without file cache)", C_LABELS)
C_MEM_LIMIT   = Gauge("container_memory_limit_bytes", "Memory limit of the container", C_LABELS)
C_MEM_PERCENT = Gauge("container_memory_percent", "Memory used in % of the limit", C_LABELS)
C_PIDS        = Gauge("container_pids", "Number of processes in the container", C_LABELS)
C_DISK_RW     = Gauge("container_disk_writable_bytes", "Size of files the container created/changed", C_LABELS)
C_DISK_ROOTFS = Gauge("container_disk_rootfs_bytes", "Total size of the container filesystem (image + changes)", C_LABELS)
C_DISK_READ   = Gauge("container_disk_read_bytes_total", "Total bytes read from block devices", C_LABELS)
C_DISK_WRITE  = Gauge("container_disk_write_bytes_total", "Total bytes written to block devices", C_LABELS)
C_NET_RX      = Gauge("container_network_receive_bytes_total", "Total bytes received", NET_LABELS)
C_NET_TX      = Gauge("container_network_transmit_bytes_total", "Total bytes sent", NET_LABELS)
C_NET_RX_PKT  = Gauge("container_network_receive_packets_total", "Total packets received", NET_LABELS)
C_NET_TX_PKT  = Gauge("container_network_transmit_packets_total", "Total packets sent", NET_LABELS)
C_NET_ERRORS  = Gauge("container_network_errors_total", "Total network errors", NET_LABELS + ["direction"])
C_NET_DROPPED = Gauge("container_network_dropped_total", "Total dropped packets", NET_LABELS + ["direction"])

CONTAINER_GAUGES = [C_UP, C_CPU_PERCENT, C_CPU_SECONDS, C_CPUS, C_MEM_USAGE, C_MEM_LIMIT, C_MEM_PERCENT,
                    C_PIDS, C_DISK_RW, C_DISK_ROOTFS, C_DISK_READ, C_DISK_WRITE, C_NET_RX, C_NET_TX,
                    C_NET_RX_PKT, C_NET_TX_PKT, C_NET_ERRORS, C_NET_DROPPED]

docker_client = docker.from_env()
_prev_cpu = {}  # name -> (container CPU ns, host CPU ns) from the previous poll, to compute CPU %


def poll_containers():
    """Read CPU, RAM, disk and network stats of every Docker container into the gauges above."""
    for g in CONTAINER_GAUGES:
        g.clear()  # forget containers that were removed

    # One call lists every container (running and stopped) with its disk size
    for info in docker_client.api.containers(all=True, size=True):
        name = info["Names"][0].lstrip("/")
        running = info["State"] == "running"
        C_UP.labels(name, info["Image"]).set(1 if running else 0)
        C_DISK_RW.labels(name).set(info.get("SizeRw", 0))
        C_DISK_ROOTFS.labels(name).set(info.get("SizeRootFs", 0))
        if not running:
            _prev_cpu.pop(name, None)
            continue

        s = docker_client.containers.get(info["Id"]).stats(stream=False, one_shot=True)

        # CPU
        cpu = s["cpu_stats"]
        cont_ns = cpu["cpu_usage"]["total_usage"]
        host_ns = cpu.get("system_cpu_usage", 0)
        cores = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
        C_CPU_SECONDS.labels(name).set(cont_ns / 1e9)
        C_CPUS.labels(name).set(cores)
        if name in _prev_cpu:
            d_cont = cont_ns - _prev_cpu[name][0]
            d_host = host_ns - _prev_cpu[name][1]
            if d_host > 0 and d_cont >= 0:
                C_CPU_PERCENT.labels(name).set(d_cont / d_host * cores * 100)
        _prev_cpu[name] = (cont_ns, host_ns)

        # Memory (same formula as 'docker stats': usage minus page cache)
        mem = s.get("memory_stats", {})
        if "usage" in mem:
            ms = mem.get("stats", {})
            cache = ms.get("total_inactive_file", ms.get("inactive_file", 0))
            used = mem["usage"] - cache
            C_MEM_USAGE.labels(name).set(used)
            C_MEM_LIMIT.labels(name).set(mem.get("limit", 0))
            if mem.get("limit"):
                C_MEM_PERCENT.labels(name).set(used / mem["limit"] * 100)

        C_PIDS.labels(name).set(s.get("pids_stats", {}).get("current", 0))

        # Disk I/O (empty on Docker Desktop for Windows; filled on Linux hosts)
        read = write = 0
        for entry in (s.get("blkio_stats", {}).get("io_service_bytes_recursive") or []):
            op = entry.get("op", "").lower()
            if op == "read":
                read += entry["value"]
            elif op == "write":
                write += entry["value"]
        C_DISK_READ.labels(name).set(read)
        C_DISK_WRITE.labels(name).set(write)

        # Network, per interface
        for iface, n in (s.get("networks") or {}).items():
            C_NET_RX.labels(name, iface).set(n["rx_bytes"])
            C_NET_TX.labels(name, iface).set(n["tx_bytes"])
            C_NET_RX_PKT.labels(name, iface).set(n["rx_packets"])
            C_NET_TX_PKT.labels(name, iface).set(n["tx_packets"])
            C_NET_ERRORS.labels(name, iface, "rx").set(n["rx_errors"])
            C_NET_ERRORS.labels(name, iface, "tx").set(n["tx_errors"])
            C_NET_DROPPED.labels(name, iface, "rx").set(n["rx_dropped"])
            C_NET_DROPPED.labels(name, iface, "tx").set(n["tx_dropped"])


# Prometheus metrics
ONT_RX  = Gauge("ont_rx_power_dbm", "ONT received optical power", ["port", "ont", "sn"])
ONT_UP  = Gauge("ont_up", "1 if ONT status is active", ["port", "ont", "sn"])
PORT_UP = Gauge("pon_port_up", "1 if PON port is up", ["port"])
ALARMS  = Gauge("ont_active_alarms", "Active alarms on an ONT", ["port", "ont", "severity", "type"])

start_http_server(9101)  # http://localhost:9101/metrics
print(f"Metrics on http://localhost:9101/metrics - polling every {POLL_INTERVAL:g}s, "
      f"API posting {'on' if POST_TO_API else 'off'} (Ctrl+C to stop)")

while True:
    loop_start = time.perf_counter()
    try:
        t0 = time.perf_counter()
        poll_containers()
        COL_DOCKER_SECONDS.set(time.perf_counter() - t0)
    except Exception as e:
        print("Docker stats failed:", e)

    try:
        pon_list = poll_olt()
        COL_LAST_POLL.set(time.time())
    except Exception as e:
        COL_POLL_ERRORS.inc()
        print("OLT poll failed:", e)
        time.sleep(POLL_INTERVAL)
        continue

    ONT_RX.clear(); ONT_UP.clear(); PORT_UP.clear(); ALARMS.clear()
    for port in pon_list:
        PORT_UP.labels(port["PON Port"]).set(1 if port["Status"] == "up" else 0)
        for ont in port["ONT_list"]:
            labels = (port["PON Port"], ont["ONT_ID"], ont["SN"])
            ONT_UP.labels(*labels).set(1 if ont["Status"] == "active" else 0)
            if ont["Rx Power (dBm)"] != "N/A":
                ONT_RX.labels(*labels).set(float(ont["Rx Power (dBm)"]))
            for a in ont["alarm_list"]:
                al = a["ALARM"]
                ALARMS.labels(port["PON Port"], ont["ONT_ID"], al["Severity"], al["Type"]).inc()

    onts = sum(len(p["ONT_list"]) for p in pon_list)
    if POST_TO_API:
        body = json.dumps(pon_list)
        COL_JSON_BYTES.set(len(body.encode("utf-8")))
        try:
            t0 = time.perf_counter()
            r = requests.post(API_URL, data=body, headers={"Content-Type": "application/json"}, timeout=10)
            COL_API_SECONDS.set(time.perf_counter() - t0)
            if r.status_code >= 400:
                COL_API_ERRORS.labels(f"http_{r.status_code}").inc()
            print(time.strftime("%H:%M:%S"), f"{onts} ONTs, API: {r.status_code}")
        except requests.RequestException as e:
            COL_API_ERRORS.labels("connection").inc()
            print("API post failed:", e)
    else:
        print(time.strftime("%H:%M:%S"), f"{onts} ONTs (API posting off)")

    loop_time = time.perf_counter() - loop_start
    COL_LOOP_SECONDS.set(loop_time)
    time.sleep(max(0.0, POLL_INTERVAL - loop_time))