r"""
FiberOps NETCONF load test - hammer the fake OLT (netopeer2) with parallel NETCONF clients.

Each client is a thread with its own NETCONF session doing <get> of /pon:olt in a loop, the same
request the collector makes. The test runs in steps (e.g. 1, 5, 10, 20 clients) so you can see
where latency starts to climb and how netopeer2's CPU/RAM react in Grafana.

Examples (run from the FiberOps folder):
  .venv\Scripts\python.exe perf\netconf_load.py                                # 1,5,10 clients, 60s each
  .venv\Scripts\python.exe perf\netconf_load.py --clients 1,5,10,20 --step 120 --label "1000 ONTs"
  .venv\Scripts\python.exe perf\netconf_load.py --clients 5 --rate 1           # 5 clients, 1 get/s each
  .venv\Scripts\python.exe perf\netconf_load.py --clients 10 --reconnect       # new SSH session per get

While running it serves metrics on http://localhost:9102/metrics (Prometheus scrapes them),
and at the end it prints a summary and appends it to perf\results\netconf_load.csv.
"""
import argparse
import csv
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path

from ncclient import manager
from prometheus_client import Counter, Gauge, Histogram, start_http_server

NS = {"pon": "urn:fiberops:pon-olt"}
RESULTS = Path(__file__).resolve().parent / "results" / "netconf_load.csv"

REQUESTS = Counter("netconf_load_requests", "NETCONF get requests sent by the load test", ["result"])
LATENCY = Histogram("netconf_load_latency_seconds", "NETCONF get latency",
                    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 20, 30, 60))
BYTES = Counter("netconf_load_bytes", "Bytes received in NETCONF replies")
CLIENTS = Gauge("netconf_load_active_clients", "Load-test clients currently running")
STEP = Gauge("netconf_load_step", "Current step number of the load test (0 = idle)")
ONTS = Gauge("netconf_load_onts_in_reply", "ONTs in the last reply")


def connect(args):
    return manager.connect(host=args.host, port=args.port, username=args.user, password=args.password,
                           hostkey_verify=False, look_for_keys=False, allow_agent=False, timeout=60)


def client_loop(args, stop, latencies, errors, lock):
    session = None
    while not stop.is_set():
        start = time.perf_counter()
        try:
            if session is None or args.reconnect:
                session = connect(args)
            xml = session.get(filter=("xpath", (NS, "/pon:olt"))).data_xml
            took = time.perf_counter() - start
            REQUESTS.labels("ok").inc()
            LATENCY.observe(took)
            BYTES.inc(len(xml))
            ONTS.set(xml.count("<ont>") + xml.count("<ont "))
            with lock:
                latencies.append(took)
            if args.reconnect:
                session.close_session()
                session = None
        except Exception as e:  # count it, reconnect, keep going
            REQUESTS.labels("error").inc()
            with lock:
                errors.append(f"{type(e).__name__}: {e}")
            try:
                if session:
                    session.close_session()
            except Exception:
                pass
            session = None
            stop.wait(0.5)
            continue
        if args.rate > 0:  # limit each client to --rate gets per second
            stop.wait(max(0.0, 1.0 / args.rate - (time.perf_counter() - start)))
    if session:
        try:
            session.close_session()
        except Exception:
            pass


def pct(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * (len(values) - 1))))
    return values[k]


def run_step(args, n_clients, step_no):
    stop, lock = threading.Event(), threading.Lock()
    latencies, errors = [], []
    threads = [threading.Thread(target=client_loop, args=(args, stop, latencies, errors, lock), daemon=True)
               for _ in range(n_clients)]
    STEP.set(step_no)
    CLIENTS.set(n_clients)
    print(f"\n-- step {step_no}: {n_clients} client(s) for {args.step:g}s ...", flush=True)
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    try:
        while time.perf_counter() - t0 < args.step:
            time.sleep(min(5, args.step))
            with lock:
                done, errs = len(latencies), len(errors)
            print(f"   {time.perf_counter() - t0:5.0f}s  {done} ok, {errs} errors", flush=True)
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=70)
        CLIENTS.set(0)
    elapsed = time.perf_counter() - t0
    return {
        "clients": n_clients, "seconds": round(elapsed, 1), "ok": len(latencies), "errors": len(errors),
        "rps": round(len(latencies) / elapsed, 2),
        "avg_s": round(statistics.mean(latencies), 3) if latencies else 0,
        "p50_s": round(pct(latencies, 50), 3), "p95_s": round(pct(latencies, 95), 3),
        "p99_s": round(pct(latencies, 99), 3), "max_s": round(max(latencies), 3) if latencies else 0,
        "first_error": errors[0][:120] if errors else "",
    }


def main():
    ap = argparse.ArgumentParser(description="NETCONF load test against the FiberOps OLT")
    ap.add_argument("--clients", default="1,5,10", help="client counts per step, e.g. 1,5,10,20 (default 1,5,10)")
    ap.add_argument("--step", type=float, default=60, help="seconds per step (default 60)")
    ap.add_argument("--rate", type=float, default=0, help="gets per second per client, 0 = as fast as possible")
    ap.add_argument("--reconnect", action="store_true", help="open a new NETCONF/SSH session for every get")
    ap.add_argument("--pause", type=float, default=20, help="idle seconds between steps, so graphs separate")
    ap.add_argument("--label", default="", help="note saved with the results, e.g. '1000 ONTs'")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=830)
    ap.add_argument("--user", default="netconf")
    ap.add_argument("--password", default="netconf")
    ap.add_argument("--metrics-port", type=int, default=9102)
    args = ap.parse_args()
    steps = [int(c) for c in args.clients.split(",") if c.strip()]

    start_http_server(args.metrics_port)
    print(f"Metrics on http://localhost:{args.metrics_port}/metrics")
    # Check the OLT answers before starting, and count its ONTs
    with connect(args) as m:
        xml = m.get(filter=("xpath", (NS, "/pon:olt"))).data_xml
    onts = xml.count("<ont>") + xml.count("<ont ")
    mode = "reconnect" if args.reconnect else "persistent"
    print(f"OLT answers: {onts} ONTs, {len(xml) / 1024:.0f} KB per get. Steps: {steps} clients, "
          f"{args.step:g}s each, {mode} sessions, rate {'max' if not args.rate else f'{args.rate:g}/s per client'}")

    results = []
    try:
        for i, n in enumerate(steps, 1):
            results.append(run_step(args, n, i))
            if i < len(steps):
                STEP.set(0)
                time.sleep(args.pause)
    except KeyboardInterrupt:
        print("\nStopped early.")
    STEP.set(0)

    print(f"\n{'clients':>7} {'ok':>7} {'err':>5} {'req/s':>7} {'avg':>7} {'p50':>7} {'p95':>7} {'p99':>7} {'max':>7}")
    for r in results:
        print(f"{r['clients']:>7} {r['ok']:>7} {r['errors']:>5} {r['rps']:>7} {r['avg_s']:>6}s "
              f"{r['p50_s']:>6}s {r['p95_s']:>6}s {r['p99_s']:>6}s {r['max_s']:>6}s")
        if r["first_error"]:
            print(f"        first error: {r['first_error']}")

    if results:
        RESULTS.parent.mkdir(exist_ok=True)
        new = not RESULTS.exists()
        with RESULTS.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "label", "onts", "reply_kb", "mode", "rate_per_client", "clients", "seconds",
                            "ok", "errors", "req_per_s", "avg_s", "p50_s", "p95_s", "p99_s", "max_s"])
            for r in results:
                w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M"), args.label, onts, round(len(xml) / 1024),
                            mode, args.rate, r["clients"], r["seconds"], r["ok"], r["errors"], r["rps"],
                            r["avg_s"], r["p50_s"], r["p95_s"], r["p99_s"], r["max_s"]])
        print(f"\nSaved to {RESULTS}")
    # stay up for one more scrape so Prometheus sees the final values
    time.sleep(6)


if __name__ == "__main__":
    main()
