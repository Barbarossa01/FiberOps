r"""
FiberOps infrastructure tests - network, disk and CPU/RAM benchmarks, all in Docker containers.

  network : iperf3 between two containers on the "monitoring" network (TCP throughput, optional UDP loss/jitter)
  disk    : fio on a Docker volume (sequential MB/s, random 4k IOPS, latency)
  stress  : stress-ng CPU + memory pressure (run it while another test runs to see the effect)
  all     : network, disk and stress one after another

Examples (run from the FiberOps folder):
  .venv\Scripts\python.exe perf\infra_tests.py network
  .venv\Scripts\python.exe perf\infra_tests.py network --duration 30 --parallel 4 --udp 500M
  .venv\Scripts\python.exe perf\infra_tests.py disk --size 1G --duration 30
  .venv\Scripts\python.exe perf\infra_tests.py stress --cpu 2 --vm 1 --vm-bytes 1G --duration 120
  .venv\Scripts\python.exe perf\infra_tests.py all --label "baseline"

While a test runs, its containers (perf-*) show up in Grafana's container panels (CPU, RAM, network).
The final results are pushed to the Prometheus Pushgateway (dashboard row "Infrastructure tests")
and appended to perf\results\infra_tests.csv.
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results" / "infra_tests.csv"
IMAGE = "fiberops-perf-tools"
NETWORK = "monitoring"
PUSHGATEWAY = "http://localhost:9091"


# ---------------------------------------------------------------- helpers
def docker(*args, check=True, capture=True):
    r = subprocess.run(["docker", *args], capture_output=capture, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        sys.exit(f"docker {' '.join(args[:6])} ... failed:\n{(r.stderr or r.stdout or '').strip()[-1500:]}")
    return r


def ensure_ready():
    if docker("info", "--format", "{{.ServerVersion}}", check=False).returncode != 0:
        sys.exit("Docker is not running - run start-all.ps1 first.")
    if docker("network", "inspect", NETWORK, check=False).returncode != 0:
        sys.exit(f'Docker network "{NETWORK}" missing - run start-all.ps1 first.')
    if docker("image", "inspect", IMAGE, check=False).returncode != 0:
        print(f"Building {IMAGE} image ...")
        docker("build", "-t", IMAGE, str(HERE / "tools"), capture=False)


def push(test, metrics):
    """metrics: list of (name, labels-dict, value, help). Replaces this test's group in the Pushgateway."""
    lines, seen = [], set()
    for name, labels, value, help_ in metrics:
        if name not in seen:
            lines += [f"# HELP {name} {help_}", f"# TYPE {name} gauge"]
            seen.add(name)
        lbl = ",".join(f'{k}="{v}"' for k, v in labels.items())
        lines.append(f"{name}{{{lbl}}} {value}" if lbl else f"{name} {value}")
    body = ("\n".join(lines) + "\n").encode()
    req = urllib.request.Request(f"{PUSHGATEWAY}/metrics/job/fiberops_perf/test/{test}", data=body, method="PUT")
    try:
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        print(f"   (could not push to the Pushgateway at {PUSHGATEWAY}: {e} - results are still saved to CSV)")


def set_running(test, on):
    req = urllib.request.Request(f"{PUSHGATEWAY}/metrics/job/fiberops_perf_running/test/{test}",
                                 data=(f"# TYPE perf_test_running gauge\nperf_test_running {1 if on else 0}\n").encode(),
                                 method="PUT")
    try:
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass


def save(label, test, rows):
    """rows: list of (metric, value, unit)"""
    RESULTS.parent.mkdir(exist_ok=True)
    new = not RESULTS.exists()
    with RESULTS.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "label", "test", "metric", "value", "unit"])
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        for metric, value, unit in rows:
            w.writerow([now, label, test, metric, value, unit])


def parse_json(text):
    return json.loads(text[text.index("{"):])  # tools sometimes print warnings before the JSON


def fmt_bits(bps):
    return f"{bps / 1e9:.2f} Gbit/s" if bps >= 1e9 else f"{bps / 1e6:.1f} Mbit/s"


# ---------------------------------------------------------------- network (iperf3)
def test_network(args):
    print(f"\n== Network: iperf3 container -> container, {args.duration}s, {args.parallel} parallel stream(s)")
    docker("rm", "-f", "perf-iperf-server", check=False)
    docker("run", "-d", "--rm", "--name", "perf-iperf-server", "--network", NETWORK, IMAGE, "iperf3", "-s")
    time.sleep(2)
    rows, metrics = [], []
    try:
        print(f"   TCP running for {args.duration}s ...", flush=True)
        r = docker("run", "--rm", "--name", "perf-iperf-client", "--network", NETWORK, IMAGE,
                   "iperf3", "-c", "perf-iperf-server", "-t", str(args.duration), "-P", str(args.parallel), "-J")
        end = parse_json(r.stdout)["end"]
        sent, recv = end["sum_sent"]["bits_per_second"], end["sum_received"]["bits_per_second"]
        retr = end["sum_sent"].get("retransmits", 0)
        print(f"   TCP: {fmt_bits(recv)} received, {fmt_bits(sent)} sent, {retr} retransmits")
        rows += [("tcp_received_bps", round(recv), "bit/s"), ("tcp_sent_bps", round(sent), "bit/s"),
                 ("tcp_retransmits", retr, "count")]
        h = "iperf3 throughput between two containers"
        metrics += [("perf_network_bits_per_second", {"protocol": "tcp", "direction": "received"}, recv, h),
                    ("perf_network_bits_per_second", {"protocol": "tcp", "direction": "sent"}, sent, h),
                    ("perf_network_tcp_retransmits", {}, retr, "TCP retransmits during the iperf3 test")]

        if args.udp:
            print(f"   UDP at {args.udp} running for {args.duration}s ...", flush=True)
            r = docker("run", "--rm", "--name", "perf-iperf-client", "--network", NETWORK, IMAGE,
                       "iperf3", "-c", "perf-iperf-server", "-u", "-b", args.udp, "-t", str(args.duration), "-J")
            s = parse_json(r.stdout)["end"]["sum"]
            print(f"   UDP at {args.udp}: {fmt_bits(s['bits_per_second'])}, jitter {s['jitter_ms']:.3f} ms, "
                  f"loss {s['lost_percent']:.2f}%")
            rows += [("udp_bps", round(s["bits_per_second"]), "bit/s"), ("udp_jitter_ms", s["jitter_ms"], "ms"),
                     ("udp_lost_percent", s["lost_percent"], "%")]
            metrics += [("perf_network_bits_per_second", {"protocol": "udp", "direction": "received"},
                         s["bits_per_second"], h),
                        ("perf_network_udp_jitter_ms", {}, s["jitter_ms"], "UDP jitter in the iperf3 test"),
                        ("perf_network_udp_lost_percent", {}, s["lost_percent"], "UDP packet loss in the iperf3 test")]
    finally:
        docker("rm", "-f", "perf-iperf-client", "perf-iperf-server", check=False)
    return rows, metrics


# ---------------------------------------------------------------- disk (fio)
FIO_JOBS = [  # name, rw, block size, queue depth
    ("seq-write-1M", "write", "1M", 16),
    ("seq-read-1M", "read", "1M", 16),
    ("rand-write-4k", "randwrite", "4k", 32),
    ("rand-read-4k", "randread", "4k", 32),
]


def test_disk(args):
    print(f"\n== Disk: fio on a Docker volume, {args.size} file, {args.duration}s per pattern "
          f"({len(FIO_JOBS)} patterns, ~{len(FIO_JOBS) * args.duration + 10}s)")
    cmd = ["fio", "--directory=/data", f"--size={args.size}", f"--runtime={args.duration}", "--time_based",
           "--direct=1", "--ioengine=libaio", "--output-format=json", "--filename=fio-test.bin"]
    for i, (name, rw, bs, depth) in enumerate(FIO_JOBS):
        cmd += [f"--name={name}", f"--rw={rw}", f"--bs={bs}", f"--iodepth={depth}"]
        if i:
            cmd.append("--stonewall")  # run the patterns one after another, not at the same time
    docker("volume", "rm", "-f", "perf-disk", check=False)
    rows, metrics = [], []
    try:
        r = docker("run", "--rm", "--name", "perf-fio", "-v", "perf-disk:/data", IMAGE, *cmd)
        for job in parse_json(r.stdout)["jobs"]:
            side = job["write"] if job["write"]["io_bytes"] > 0 else job["read"]
            clat = side["clat_ns"]
            p99 = clat.get("percentile", {}).get("99.000000", 0) / 1e9
            name = job["jobname"]
            print(f"   {name:14} {side['bw_bytes'] / 1e6:9.1f} MB/s  {side['iops']:10.0f} IOPS  "
                  f"latency avg {clat['mean'] / 1e6:7.2f} ms, p99 {p99 * 1000:7.2f} ms")
            rows += [(f"{name}_MBps", round(side["bw_bytes"] / 1e6, 1), "MB/s"),
                     (f"{name}_iops", round(side["iops"]), "IOPS"),
                     (f"{name}_lat_avg_ms", round(clat["mean"] / 1e6, 3), "ms"),
                     (f"{name}_lat_p99_ms", round(p99 * 1000, 3), "ms")]
            metrics += [("perf_disk_bytes_per_second", {"pattern": name}, side["bw_bytes"], "fio bandwidth"),
                        ("perf_disk_iops", {"pattern": name}, side["iops"], "fio I/O operations per second"),
                        ("perf_disk_latency_seconds", {"pattern": name, "stat": "avg"}, clat["mean"] / 1e9,
                         "fio completion latency"),
                        ("perf_disk_latency_seconds", {"pattern": name, "stat": "p99"}, p99,
                         "fio completion latency")]
    finally:
        docker("volume", "rm", "-f", "perf-disk", check=False)
    return rows, metrics


# ---------------------------------------------------------------- CPU / RAM (stress-ng)
METRIC_LINE = re.compile(r"metrc:\s*\[\d+\]\s+(\S+)\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)")


def test_stress(args):
    cpu_workers = args.cpu
    if cpu_workers == 0:
        # "all cores": leave one core per memory worker, otherwise the memory workers get starved
        cores = int(docker("info", "--format", "{{.NCPU}}").stdout.strip() or 1)
        cpu_workers = max(1, cores - args.vm)
    print(f"\n== CPU/RAM: stress-ng, {cpu_workers} CPU worker(s), {args.vm} memory worker(s) x {args.vm_bytes}, "
          f"{args.duration}s")
    limits = []
    if args.limit_cpus:
        limits += ["--cpus", str(args.limit_cpus)]
    if args.limit_memory:
        limits += ["--memory", args.limit_memory]
    r = docker("run", "--rm", "--name", "perf-stress", *limits, IMAGE, "stress-ng",
               "--cpu", str(cpu_workers), "--vm", str(args.vm), "--vm-bytes", args.vm_bytes,
               "--timeout", f"{args.duration}s", "--metrics-brief", check=False)
    out = (r.stdout or "") + (r.stderr or "")
    rows, metrics = [], []
    for m in METRIC_LINE.finditer(out):
        name, ops, real, usr, sys_, ops_real, ops_cpu = m.groups()
        print(f"   {name:6} {int(ops):>12,} bogo ops  {float(ops_real):12,.1f} ops/s  (user {usr}s, system {sys_}s)")
        rows += [(f"{name}_bogo_ops_per_s", float(ops_real), "ops/s")]
        metrics.append(("perf_stress_bogo_ops_per_second", {"stressor": name}, float(ops_real),
                        "stress-ng throughput (higher = more CPU/memory work done)"))
    if r.returncode != 0 or not rows:
        print("   stress-ng reported a problem:\n" + "\n".join(out.strip().splitlines()[-8:]))
    if "failed: 0" not in out:
        rows.append(("stress_failed", 1, "flag"))
    return rows, metrics


# ---------------------------------------------------------------- main
TESTS = {"network": test_network, "disk": test_disk, "stress": test_stress}


def run(test, args):
    set_running(test, True)
    start = time.time()
    try:
        rows, metrics = TESTS[test](args)
    finally:
        set_running(test, False)
    metrics.append(("perf_test_duration_seconds", {}, round(time.time() - start, 1), "How long the test took"))
    push(test, metrics)
    save(args.label, test, rows)


def main():
    ap = argparse.ArgumentParser(description="Network, disk and CPU/RAM tests in Docker")
    ap.add_argument("test", choices=["network", "disk", "stress", "all"])
    ap.add_argument("--duration", type=int, default=30, help="seconds per test (disk: per pattern; default 30)")
    ap.add_argument("--label", default="", help="note saved with the results")
    ap.add_argument("--parallel", type=int, default=4, help="iperf3 parallel TCP streams (default 4)")
    ap.add_argument("--udp", default="", help="also run a UDP test at this rate, e.g. 500M or 1G")
    ap.add_argument("--size", default="512M", help="fio test file size (default 512M)")
    ap.add_argument("--cpu", type=int, default=0,
                    help="stress-ng CPU workers, 0 = all cores minus one per memory worker (default)")
    ap.add_argument("--vm", type=int, default=1, help="stress-ng memory workers (default 1)")
    ap.add_argument("--vm-bytes", default="512M", help="memory per stress-ng memory worker (default 512M)")
    ap.add_argument("--limit-cpus", type=float, default=0, help="limit the stress container, e.g. 1.5 cores")
    ap.add_argument("--limit-memory", default="", help="limit the stress container, e.g. 1g")
    args = ap.parse_args()

    ensure_ready()
    tests = list(TESTS) if args.test == "all" else [args.test]
    for i, t in enumerate(tests):
        run(t, args)
        if i < len(tests) - 1:
            time.sleep(15)  # gap between tests so they are separate on the graphs
    print(f"\nResults appended to {RESULTS}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped (Ctrl+C). Test containers were removed; results of finished tests are saved.")
        sys.exit(130)
