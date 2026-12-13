"""
FiberOps API load test (Locust).

Simulated users call the FastAPI service like collectors and dashboards would:
  - POST /olt-telemetry  : a whole OLT snapshot (PAYLOAD_ONTS ONTs) -> one DynamoDB item
  - GET  /olt-telemetry  : the latest 10 / latest 1 snapshots       -> DynamoDB query

Settings (environment variables, set by perf\run_locust.ps1):
  PAYLOAD_ONTS  ONTs in each POSTed snapshot (default 100). ~3000 goes over DynamoDB's 400 KB item limit.
  MIN_WAIT / MAX_WAIT  seconds each user waits between requests (default 1 / 3)

Metrics for Prometheus are served on port 9646 (scraped as job "locust").
"""
import os
import random

import gevent
from locust import HttpUser, between, events, task
from prometheus_client import Counter, Gauge, Histogram, start_http_server

PAYLOAD_ONTS = int(os.getenv("PAYLOAD_ONTS", "100"))
MIN_WAIT = float(os.getenv("MIN_WAIT", "1"))
MAX_WAIT = float(os.getenv("MAX_WAIT", "3"))

REQUESTS = Counter("locust_requests", "Requests sent by Locust", ["method", "name", "result"])
LATENCY = Histogram("locust_response_seconds", "Response time seen by Locust", ["name"],
                    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30))
RESP_BYTES = Counter("locust_response_bytes", "Bytes received by Locust", ["name"])
USERS = Gauge("locust_users", "Simulated users currently running")
RUNNING = Gauge("locust_running", "1 while a Locust test is running")
PAYLOAD = Gauge("locust_payload_onts", "ONTs in each POSTed snapshot")
PAYLOAD.set(PAYLOAD_ONTS)


def _track_users(environment):
    while True:
        runner = environment.runner
        USERS.set(runner.user_count if runner else 0)
        gevent.sleep(1)


@events.init.add_listener
def on_init(environment, **_kwargs):
    start_http_server(9646)
    gevent.spawn(_track_users, environment)


@events.test_start.add_listener
def on_start(**_kwargs):
    RUNNING.set(1)


@events.test_stop.add_listener
def on_stop(**_kwargs):
    RUNNING.set(0)


@events.request.add_listener
def on_request(request_type, name, response_time, response_length, exception, **_kwargs):
    REQUESTS.labels(request_type, name, "error" if exception else "ok").inc()
    LATENCY.labels(name).observe(response_time / 1000.0)
    RESP_BYTES.labels(name).inc(response_length or 0)


def make_snapshot(onts):
    """A whole-OLT snapshot in the same JSON shape the collector sends."""
    ports, per_port = [], 32
    for p in range((onts + per_port - 1) // per_port):
        ont_list = []
        for i in range(min(per_port, onts - p * per_port)):
            down = random.random() < 0.03
            ont = {"ONT_ID": str(i + 1),
                   "SN": random.choice(["HWTC", "ALCL", "ZTEG"]) + f"{random.getrandbits(32):08X}",
                   "Status": "los" if down else "active",
                   "Rx Power (dBm)": "-40.00" if down else f"{random.uniform(-24, -15):.2f}",
                   "alarm_list": []}
            if down:
                ont["alarm_list"].append({"ALARM": {"Severity": "critical", "Type": "los",
                                                    "Description": "Loss of optical signal on fiber drop"}})
            ont_list.append(ont)
        ports.append({"PON Port": f"0/{p + 1}", "Status": "up", "ONT_list": ont_list})
    return ports


class ApiUser(HttpUser):
    wait_time = between(MIN_WAIT, MAX_WAIT)

    def on_start(self):
        self.snapshot = make_snapshot(PAYLOAD_ONTS)

    @task(2)
    def post_telemetry(self):
        with self.client.post("/olt-telemetry", json=self.snapshot, name="POST /olt-telemetry",
                              catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}: {r.text[:150]}")

    @task(3)
    def get_latest_10(self):
        self.client.get("/olt-telemetry?limit=10", name="GET /olt-telemetry?limit=10")

    @task(1)
    def get_latest_1(self):
        self.client.get("/olt-telemetry?limit=1", name="GET /olt-telemetry?limit=1")
