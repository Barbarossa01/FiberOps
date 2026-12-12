# One small image with the three infrastructure benchmark tools, from Alpine's own packages:
#   iperf3    - network bandwidth between containers
#   fio       - disk throughput, IOPS and latency
#   stress-ng - CPU and memory pressure
# Built and used by perf\infra_tests.py
FROM alpine:3
RUN apk add --no-cache iperf3 fio stress-ng
