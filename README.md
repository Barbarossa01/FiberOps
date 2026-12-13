# FiberOps

**Monitoring and load-testing platform for a simulated GPON fibre network.**

FiberOps simulates a fibre access network (an OLT with thousands of ONTs) and builds the operations tooling around it: a NETCONF/YANG device, a Python collector, a REST API backed by DynamoDB, Prometheus and Grafana monitoring, and a performance lab that finds where each part breaks. Everything runs locally in Docker. The next phase moves the platform to AWS with Terraform.

![Python](https://img.shields.io/badge/Python-3.13+-3776AB?logo=python&logoColor=white)
![NETCONF/YANG](https://img.shields.io/badge/NETCONF-YANG-0A5CFF)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![DynamoDB](https://img.shields.io/badge/DynamoDB-Local-4053D6?logo=amazondynamodb&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-E6522C?logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-F46800?logo=grafana&logoColor=white)
![Locust](https://img.shields.io/badge/Locust-load%20testing-2E7D32)
![Terraform](https://img.shields.io/badge/Terraform-planned-7B42BC?logo=terraform&logoColor=white)

![FiberOps Performance & Load dashboard in Grafana](images/grafana-dashboard.png)

---

## Contents
- [Key findings](#key-findings)
- [Architecture](#architecture)
- [How it works](#how-it-works)
- [Performance results](#performance-results)
- [Design decisions and known limits](#design-decisions-and-known-limits)
- [Getting started](#getting-started)
- [Running the tests](#running-the-tests)
- [Project structure](#project-structure)
- [Roadmap](#roadmap)

---

## Key findings

| Area | Result |
|---|---|
| **NETCONF device** | At 100 ONTs the OLT served **34 requests/s** with a p95 of 0.43 s and no errors. At 5,000 ONTs, each reply is 812 KB and throughput is capped at **~1.4 requests/s**, no matter how many clients connect. |
| **Session limit** | Past ~40 concurrent clients, new SSH sessions to the OLT time out (`Error reading SSH protocol banner`). That is a denial of service caused by load alone. |
| **API and database** | The single-process API saturated one CPU core (~100%) while ramping to 4,000 simulated users. p95 latency rose from under 1 s to over 45 s, while throughput stayed at 4 to 10 requests/s. |
| **Platform** | Docker networking is fast (9.4 Gbit/s between containers), but the virtual disk handles only ~4,200 random-write IOPS. That limits DynamoDB Local under write-heavy load. |

---

## Architecture

![FiberOps architecture](images/architecture.png)

*Red arrows are NETCONF traffic to the simulated OLT. An interactive version with a description of every component is in [`docs/architecture.html`](docs/architecture.html).*

| Component | Technology | Role |
|---|---|---|
| **Simulated OLT** | netopeer2, sysrepo, a custom `pon-olt` YANG model, a C operational-data provider | A NETCONF server over SSH (port 830) that exposes PON ports, ONTs, Rx optical power and alarms |
| **ONT simulator** | Python | Scales the OLT from 100 to 10,000 ONTs and injects live faults: LOS, low Rx power, dying gasp, flapping ONTs and whole-port fibre cuts |
| **Collector** | Python, ncclient, prometheus-client, Docker SDK | Polls the OLT over NETCONF, exports ONT and per-container metrics, posts snapshots to the API |
| **API** | FastAPI, uvicorn, boto3 | Stores and serves OLT telemetry snapshots |
| **Database** | DynamoDB Local | Telemetry storage; production and load-test data are kept in separate tables |
| **Monitoring** | Prometheus, Pushgateway, Grafana | Scraping every 5 s and a provisioned "Performance & Load" dashboard with 58 panels |
| **Load testing** | Locust, a custom NETCONF load generator, iperf3, fio, stress-ng | Find the limits of the device, the API, the database and the host |

---

## How it works

Every 15 seconds:

1. The **collector** opens a NETCONF session to the OLT and requests the full `/pon:olt` tree.
2. **sysrepo** calls the C **operational-data provider**, which reads the current state written by the ONT simulator.
3. The collector parses ports, ONTs, Rx power and alarms. It turns them into Prometheus metrics, together with CPU, memory, disk and network figures for every container.
4. It posts the snapshot as JSON to the **API**, which writes it to **DynamoDB**.
5. **Prometheus** scrapes the metrics and **Grafana** shows them. Annotations mark load tests, ONT-count changes and injected fibre cuts on every graph.

### Fault simulation

The simulator changes the network every 5 seconds and exports what it injected. Grafana can then compare **injected faults** with **faults the collector detected**.

![ONT simulator injecting faults and fibre cuts](images/ont-simulator.png)

---

## Performance results

All tests ran on a laptop: Docker Desktop on WSL2, with 4 vCPUs and 4 GB RAM given to Docker. Raw results are in [`perf/results/`](perf/results).

### 1. NETCONF scalability: how many clients can one OLT serve?

`perf/netconf_load.py` runs steps of parallel NETCONF sessions, each repeatedly requesting the full OLT state.

| ONTs on the OLT | Reply size | Clients | Requests/s | p50 latency | p95 latency | Errors |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 14 KB | 1 | 4.19 | 0.23 s | 0.26 s | 0 |
| 100 | 14 KB | 10 | **34.29** | 0.28 s | 0.43 s | 0 |
| 5,000 | 812 KB | 1 | 0.83 | 1.16 s | 1.75 s | 0 |
| 5,000 | 812 KB | 10 | **1.43** | 6.44 s | 9.74 s | 0 |
| 5,000 | 812 KB | 20 | 1.22 | 15.50 s | 18.65 s | 0 |
| 5,000 | 812 KB | 40 | 1.25 | 22.95 s | 34.14 s | **33** |
| 5,000 | 812 KB | 50 | 1.31 | 18.43 s | 21.81 s | **108** |
| 10,000 | 1.5 MB | 1 | 0.37 | 2.43 s | 4.03 s | 0 |
| 10,000 | 1.5 MB | 5 | 0.58 | 7.13 s | 11.48 s | **4** |

**What this shows**
- Throughput depends on **reply size**, not on the number of clients. Once the server is busy, more clients only add queueing time: latency grows linearly while requests/s stays flat. This is the classic sign of a saturated server.
- The errors are **failed SSH handshakes**, not failed queries. The few netopeer2 worker threads are busy building large replies, so new sessions wait past the client's banner timeout. The server log showed 340 `SSH key exchange error` entries in one run.
- **Takeaway for production:** collectors should keep one persistent session per device and request **subtrees** (for example one PON port), not the whole device state.

### 2. API and database load (Locust)

Locust simulates collectors and dashboard users hitting a **separate copy** of the API in Docker, which writes to its own `OltTelemetry-loadtest` table. The traffic mix is:
- 2 in 6 requests: `POST /olt-telemetry`, a full 100-ONT snapshot
- 3 in 6: `GET ?limit=10`
- 1 in 6: `GET ?limit=1`

![Locust: requests/s, response times and user ramp up to 4,000 users](images/locust-ui.png)

| Run | Users | Requests/s | Failures | p50 | p95 |
|---|---:|---:|---:|---:|---:|
| Baseline, 60 s | 20 | 5.4 | 0 | 0.58 s | 6.3 s |
| Ramp, at the moment captured above | 1,920 | 4.4 | 0.5/s | 34 s | 45 s |

![Locust metrics in Grafana, including API and DynamoDB CPU](images/locust-grafana.png)

**What this shows**
- Throughput never rose above ~10 requests/s. Adding users only increased waiting time, up to a p95 of ~150 s at 4,000 users.
- The API container ran at **~100% CPU**, one full core, because uvicorn runs a single worker process. DynamoDB Local peaked at 83% in the same run. In the 20-user baseline, DynamoDB Local was the hotter process.
- **Next steps:** run several uvicorn workers or replicas behind a load balancer (planned for ECS in Phase 2), and store ONTs as separate items instead of one large item per OLT.

![DynamoDB Local CPU during the load test](images/dynamodb-cpu.png)

### 3. Platform baseline: network, disk, CPU and RAM

`perf/infra_tests.py` starts short-lived containers from a small Alpine image (`perf/tools/Dockerfile`). It runs **iperf3** between two containers, **fio** against a temporary Docker volume, and **stress-ng** on the CPU and RAM. Results are pushed to the Prometheus Pushgateway and appended to a CSV file.

![Infrastructure test results in Grafana](images/infrastructure-tests.png)

| Test | Result |
|---|---|
| TCP, container to container (4 streams) | **9.40 Gbit/s**, 4,206 retransmits |
| UDP at 500 Mbit/s | 465 Mbit/s delivered, **29.2% packet loss**, 0.014 ms jitter |
| Sequential read, 1 MB blocks | 273 MB/s, p99 latency 198 ms |
| Sequential write, 1 MB blocks | 61 MB/s, p99 latency 1.35 s |
| Random write, 4 KB blocks | **4,196 IOPS**, p99 latency 33 ms |
| Random read, 4 KB blocks | 1,781 IOPS, p99 latency 94 ms |
| CPU, 3 stress-ng workers | 527 bogo ops/s |

**What this shows**
- Container networking runs in memory, so its speed depends on **free CPU**: TCP throughput fell to 6.8 Gbit/s while a Locust test was running.
- UDP loses packets well below the TCP rate because the VM's socket buffers are small. Real UDP telemetry (syslog, SNMP traps, IPFIX) would need tuning.
- The **virtual disk is the weakest resource**. It explains why a database emulator on a laptop saturates long before the API logic does.
- In this run, the stress-ng memory worker made no progress (0 ops, 22.8 s of kernel time). With the full lab running, the 4 GB Docker VM did not have 512 MB of free RAM for it. In an earlier run with more free memory, the same worker reached ~4,700 ops/s.

---

## Design decisions and known limits

| Decision | Why | Limit / next step |
|---|---|---|
| **Own simplified YANG model** (`pon-olt`) | Independent of any vendor, small enough to read in one sitting | Could later align with the public Broadband Forum xPON models |
| **Operational data from a file** that the provider re-reads on every request | The simulator can change thousands of ONTs with one atomic file write | Not how a real OLT works; a real device generates state internally |
| **Whole-OLT snapshot as one DynamoDB item** | Simple to write and read for a prototype | DynamoDB's **400 KB item limit** is reached at roughly 3,000 ONTs. Next step: one item per ONT or PON port. |
| **Collector exposes metrics; Prometheus pulls them** | Standard pull model; the collector stays stateless | Short-lived test jobs use the **Pushgateway**, which keeps results only in memory |
| **Separate API container and table for load tests** | Load tests never pollute real telemetry | none |
| **Everything starts with one script** (`start-all.ps1`) | The lab can be rebuilt from scratch reliably | Windows/PowerShell only; Docker Compose is a candidate replacement |

---

## Getting started

### Prerequisites
- Windows 10/11 with **Docker Desktop**, using the WSL2 backend
- **Python 3.13+**
- Git

### Setup
```powershell
git clone https://github.com/Barbarossa01/FiberOps.git
cd FiberOps
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Start the lab
```powershell
powershell -ExecutionPolicy Bypass -File start-all.ps1
```

The script starts Docker Desktop, creates or starts every container, installs the YANG model and compiles the operational-data provider on first run, and opens the API and collector in their own windows. It skips anything that is already running.

| Service | URL |
|---|---|
| Grafana: "FiberOps - Performance & Load" dashboard | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| API docs (Swagger) | http://localhost:8000/docs |
| Collector metrics | http://localhost:9101/metrics |
| Pushgateway | http://localhost:9091 |
| NETCONF (SSH) | `localhost:830` |

---

## Running the tests

```powershell
# Scale the OLT and inject live faults (Ctrl+C keeps the last state; --reset restores the original 3 ONTs)
.venv\Scripts\python.exe lab\ont_simulator.py --onts 1000 --live

# NETCONF load: steps of parallel clients, 60 s each
.venv\Scripts\python.exe perf\netconf_load.py --clients 1,5,10,20 --step 60 --label "1000 ONTs"

# API and database load: Locust web UI at http://localhost:8089
powershell -ExecutionPolicy Bypass -File perf\run_locust.ps1 -Users 50 -SpawnRate 5
powershell -ExecutionPolicy Bypass -File perf\run_locust.ps1 -Stop

# Network, disk and CPU/RAM baseline (about 3 minutes)
.venv\Scripts\python.exe perf\infra_tests.py all --udp 500M --label "baseline"
```

Every test is marked on the Grafana graphs and appends its results to `perf/results/*.csv`. For clean numbers, run one test at a time.

---

## Project structure

```
FiberOps/
├── start-all.ps1                  # one-command lab start-up
├── requirements.txt
├── python_collector/
│   ├── main.py                    # NETCONF collector + Prometheus exporter
│   ├── pon_olt.yang               # YANG model: PON ports, ONTs, optics, alarms
│   ├── oper_provider.c            # sysrepo operational-data provider
│   └── running-config.xml
├── FastAPI/                       # telemetry REST API + Dockerfile
├── lab/
│   └── ont_simulator.py           # scales ONTs, injects faults
├── perf/
│   ├── netconf_load.py            # NETCONF load generator
│   ├── run_locust.ps1, locust/    # API load test in Docker
│   ├── infra_tests.py, tools/     # iperf3, fio, stress-ng in Docker
│   └── results/                   # CSV results of every run
├── monitoring/
│   ├── prometheus.yml
│   └── grafana/                   # provisioned data source + dashboard JSON
├── iam/                           # least-privilege IAM policy for Terraform
├── infra/                         # Terraform (Phase 2, in progress)
├── docs/architecture.html         # interactive architecture page
└── images/                        # screenshots used in this README
```

---

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| **1. Fibre lab and collector** | NETCONF/YANG OLT, fault simulator, collector, API, Prometheus and Grafana | ✅ Done |
| **1b. Performance lab** | NETCONF, API, network, disk and CPU load tests with a dashboard | ✅ Done |
| **2. AWS with Terraform** | VPC, ECR, ECS Fargate, load balancer, DynamoDB, Secrets Manager, least-privilege IAM, S3 remote state, GitHub Actions with OIDC, Checkov and Trivy | 🚧 In progress |
| **3. Alerting and automation** | SQS → Lambda → SNS, alarm correlation (many ONTs down on one PON port = one "probable fibre cut" incident), auto-ticketing, ONT provisioning over NETCONF with rollback | Planned |
| **4. Security and incidents** | CloudTrail, GuardDuty, VPC flow logs into Wazuh, detection rules, three postmortems and runbooks | Planned |
| **5. Kubernetes** | EKS or k3s, Helm, Argo CD | Planned |

---

## Notes

This is a personal learning and portfolio project. The YANG model, configurations and data are original and simulated. No vendor code, configuration or customer data is used.
