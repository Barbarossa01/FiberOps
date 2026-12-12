r"""
FiberOps ONT simulator - scale the fake OLT (netopeer2) to any number of ONTs and inject faults.

How it works: oper_provider (inside netopeer2) re-reads /tmp/operational-state.xml on every
NETCONF request. This script generates that file (plus the matching running config) and copies
it into the container, so no C code changes or recompiling are needed.

Examples (run from the FiberOps folder):
  .venv\Scripts\python.exe lab\ont_simulator.py --onts 100            # load 100 healthy ONTs once
  .venv\Scripts\python.exe lab\ont_simulator.py --onts 100 --live     # keep values moving + random faults
  .venv\Scripts\python.exe lab\ont_simulator.py --onts 1000 --ports 16 --live --interval 5
  .venv\Scripts\python.exe lab\ont_simulator.py --reset               # back to the original 3-ONT lab

In --live mode it also serves its own metrics on http://localhost:9103/metrics
(what it injected), so Grafana can compare "faults injected" with "alarms the collector saw".
"""
import argparse
import math
import random
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATED = Path(__file__).resolve().parent / "generated"
ORIGINAL_RUNNING = ROOT / "python_collector" / "running-config.xml"
ORIGINAL_OPER = ROOT / "python_collector" / "operational-state.xml"

NS = "urn:fiberops:pon-olt"
OLT_NAME = "OLT-FIBEROPS-01"
VENDORS = ["HWTC", "ALCL", "ZTEG", "FHTT", "NOKA"]
MAX_ONTS_PER_PORT = 128  # ont-id range in pon_olt.yang

# fault type -> (ONT status, alarm type, severity, description)
FAULTS = {
    "low-rx-power": ("active", "low-rx-power", "major", "Optical signal degraded below -27.00 dBm"),
    "los": ("los", "los", "critical", "Loss of optical signal on fiber drop"),
    "dying-gasp": ("dying-gasp", "dying-gasp", "major", "ONT reported power failure (dying gasp)"),
    "flapping": ("offline", "los", "major", "ONT repeatedly losing and regaining signal"),
    "fiber-cut": ("los", "los", "critical", "Loss of optical signal"),
}
# How likely each single-ONT fault is, when one happens
ONT_FAULT_WEIGHTS = {"low-rx-power": 40, "los": 20, "dying-gasp": 15, "flapping": 25}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Ont:
    def __init__(self, port_id, ont_id, rng):
        self.port_id = port_id
        self.ont_id = ont_id
        self.sn = rng.choice(VENDORS) + f"{rng.getrandbits(32):08X}"
        self.base_rx = rng.uniform(-24.0, -15.0)  # healthy range for GPON class B+
        self.rx = self.base_rx
        self.fault = None          # fault type or None
        self.fault_until = 0       # tick when the fault clears
        self.fault_since = ""      # raised-time for the alarm
        self.flap_offline = False


class Olt:
    def __init__(self, onts, ports, seed):
        self.rng = random.Random(seed)
        per_port = math.ceil(onts / ports)
        if per_port > MAX_ONTS_PER_PORT:
            sys.exit(f"{onts} ONTs on {ports} ports = {per_port} per port, but the YANG model allows "
                     f"max {MAX_ONTS_PER_PORT}. Use more --ports (at least {math.ceil(onts / MAX_ONTS_PER_PORT)}).")
        self.ports = {}            # port_id -> list of Ont
        self.cut_until = {}        # port_id -> tick when a fiber cut ends
        remaining = onts
        for p in range(ports):
            port_id = f"{p // 16}/{p % 16 + 1}"   # 0/1 .. 0/16, 1/1 ..
            count = min(per_port, remaining)
            self.ports[port_id] = [Ont(port_id, i + 1, self.rng) for i in range(count)]
            remaining -= count
        self.ports = {k: v for k, v in self.ports.items() if v}
        self.tick = 0

    def all_onts(self):
        for onts in self.ports.values():
            yield from onts

    # ------------------------------------------------------------ simulation step
    def step(self, fault_chance, cut_chance):
        self.tick += 1
        rng = self.rng
        for port_id, onts in self.ports.items():
            # fiber cut: every ONT on the port loses signal at once
            if port_id in self.cut_until and self.tick >= self.cut_until[port_id]:
                del self.cut_until[port_id]
                for o in onts:
                    if o.fault == "fiber-cut":
                        o.fault = None
            elif port_id not in self.cut_until and rng.random() < cut_chance:
                self.cut_until[port_id] = self.tick + rng.randint(6, 12)
                since = now_iso()
                for o in onts:
                    o.fault, o.fault_since, o.fault_until = "fiber-cut", since, self.cut_until[port_id]

            for o in onts:
                # slow random drift of the healthy level + small noise
                o.base_rx = min(-12.0, max(-25.5, o.base_rx + rng.gauss(0, 0.05)))
                o.rx = o.base_rx + rng.gauss(0, 0.15)
                if o.fault and o.fault != "fiber-cut" and self.tick >= o.fault_until:
                    o.fault = None
                if o.fault is None and rng.random() < fault_chance:
                    o.fault = rng.choices(list(ONT_FAULT_WEIGHTS), weights=ONT_FAULT_WEIGHTS.values())[0]
                    o.fault_since = now_iso()
                    o.fault_until = self.tick + rng.randint(3, 12)
                if o.fault == "flapping":
                    o.flap_offline = not o.flap_offline

    def active_faults(self):
        counts = {f: 0 for f in FAULTS}
        for o in self.all_onts():
            if o.fault and not (o.fault == "flapping" and not o.flap_offline):
                counts[o.fault] += 1
        return counts

    # ------------------------------------------------------------ XML output
    def running_xml(self):
        out = [f'<olt xmlns="{NS}">', f"  <name>{OLT_NAME}</name>"]
        for port_id, onts in self.ports.items():
            out += ["  <pon-port>", f"    <port-id>{port_id}</port-id>", "    <admin-state>enabled</admin-state>"]
            for o in onts:
                out += ["    <ont>", f"      <ont-id>{o.ont_id}</ont-id>",
                        f"      <serial-number>{o.sn}</serial-number>", "    </ont>"]
            out.append("  </pon-port>")
        out.append("</olt>")
        return "\n".join(out) + "\n"

    def oper_xml(self):
        out = [f'<olt xmlns="{NS}">', f"  <name>{OLT_NAME}</name>"]
        for port_id, onts in self.ports.items():
            out += ["  <pon-port>", f"    <port-id>{port_id}</port-id>",
                    "    <admin-state>enabled</admin-state>", "    <oper-status>up</oper-status>"]
            for o in onts:
                status, alarm = "active", None
                rx = o.rx
                if o.fault == "low-rx-power":
                    rx = self.rng.uniform(-29.5, -27.2)
                    alarm = FAULTS["low-rx-power"]
                elif o.fault == "flapping" and not o.flap_offline:
                    pass  # this tick the flapping ONT is back online
                elif o.fault:
                    status, _, _, _ = FAULTS[o.fault]
                    alarm = FAULTS[o.fault]
                    rx = -40.0
                out += ["    <ont>", f"      <ont-id>{o.ont_id}</ont-id>",
                        f"      <serial-number>{o.sn}</serial-number>",
                        f"      <status>{status}</status>",
                        f"      <rx-optical-power>{max(-40.0, min(5.0, rx)):.2f}</rx-optical-power>"]
                if alarm:
                    _, a_type, sev, desc = alarm
                    out += ["      <active-alarm>", f"        <alarm-type>{a_type}</alarm-type>",
                            f"        <severity>{sev}</severity>",
                            f"        <raised-time>{o.fault_since}</raised-time>",
                            f"        <description>{desc}</description>", "      </active-alarm>"]
                out.append("    </ont>")
            out.append("  </pon-port>")
        out.append("</olt>")
        return "\n".join(out) + "\n"


# ---------------------------------------------------------------- docker helpers
def docker(*args, check=True):
    r = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"docker {' '.join(args)} failed:\n{r.stderr.strip() or r.stdout.strip()}")
    return r


def load_running(container, path):
    docker("cp", str(path), f"{container}:/tmp/sim-running-config.xml")
    docker("exec", container, "sysrepocfg", "--import=/tmp/sim-running-config.xml", "-d", "running", "-m", "pon-olt")


def load_oper(container, path):
    # copy under a temp name, then rename: oper_provider never reads a half-written file
    docker("cp", str(path), f"{container}:/tmp/operational-state.xml.new")
    docker("exec", container, "mv", "-f", "/tmp/operational-state.xml.new", "/tmp/operational-state.xml")


def write(name, text):
    GENERATED.mkdir(exist_ok=True)
    path = GENERATED / name
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Scale the FiberOps OLT to many ONTs and simulate faults.")
    ap.add_argument("--onts", type=int, default=100, help="number of ONTs (default 100)")
    ap.add_argument("--ports", type=int, default=0, help="PON ports (default: 32 ONTs per port)")
    ap.add_argument("--live", action="store_true", help="keep updating values and injecting faults")
    ap.add_argument("--interval", type=float, default=5, help="seconds between live updates (default 5)")
    ap.add_argument("--fault-chance", type=float, default=0.01,
                    help="chance per ONT per update that a fault starts (default 0.01)")
    ap.add_argument("--cut-chance", type=float, default=0.005,
                    help="chance per port per update of a fiber cut (default 0.005)")
    ap.add_argument("--seed", type=int, default=42, help="random seed, same seed = same serial numbers")
    ap.add_argument("--container", default="netopeer2")
    ap.add_argument("--metrics-port", type=int, default=9103)
    ap.add_argument("--reset", action="store_true", help="restore the original 3-ONT lab and exit")
    args = ap.parse_args()

    if docker("inspect", "-f", "{{.State.Running}}", args.container, check=False).stdout.strip() != "true":
        sys.exit(f"Container '{args.container}' is not running - run start-all.ps1 first.")

    if args.reset:
        load_running(args.container, ORIGINAL_RUNNING)
        load_oper(args.container, ORIGINAL_OPER)
        print("Restored the original lab (3 ONTs on 2 ports).")
        return

    ports = args.ports or max(1, math.ceil(args.onts / 32))
    olt = Olt(args.onts, ports, args.seed)
    t0 = time.perf_counter()
    load_running(args.container, write("running-config.xml", olt.running_xml()))
    load_oper(args.container, write("operational-state.xml", olt.oper_xml()))
    print(f"Loaded {args.onts} ONTs on {len(olt.ports)} PON ports into {args.container} "
          f"in {time.perf_counter() - t0:.1f}s (files in {GENERATED})")

    if not args.live:
        print("Static mode: values stay fixed. Use --live for changing values and faults, --reset to undo.")
        return

    from prometheus_client import Gauge, start_http_server
    g_onts = Gauge("sim_onts_total", "ONTs the simulator is serving")
    g_ports = Gauge("sim_pon_ports_total", "PON ports the simulator is serving")
    g_faults = Gauge("sim_active_faults", "Faults currently injected, by type", ["type"])
    g_cuts = Gauge("sim_fiber_cuts_active", "PON ports with an injected fiber cut")
    g_update = Gauge("sim_update_duration_seconds", "Time to generate and load one update")
    g_last = Gauge("sim_last_update_timestamp_seconds", "Unix time of the last update")
    g_onts.set(args.onts)
    g_ports.set(len(olt.ports))
    start_http_server(args.metrics_port)
    print(f"Live mode: updating every {args.interval:g}s, metrics on http://localhost:{args.metrics_port}/metrics "
          f"(Ctrl+C to stop; the last state stays loaded - use --reset to undo)")

    try:
        while True:
            start = time.perf_counter()
            olt.step(args.fault_chance, args.cut_chance)
            load_oper(args.container, write("operational-state.xml", olt.oper_xml()))
            faults = olt.active_faults()
            for f, n in faults.items():
                g_faults.labels(f).set(n)
            g_cuts.set(len(olt.cut_until))
            took = time.perf_counter() - start
            g_update.set(took)
            g_last.set(time.time())
            active = {f: n for f, n in faults.items() if n}
            print(time.strftime("%H:%M:%S"), f"tick {olt.tick}: faults {active or 'none'}"
                  + (f", fiber cut on {', '.join(olt.cut_until)}" if olt.cut_until else ""))
            time.sleep(max(0.0, args.interval - took))
    except KeyboardInterrupt:
        print("\nStopped. The last generated state is still loaded in netopeer2.")


if __name__ == "__main__":
    main()
