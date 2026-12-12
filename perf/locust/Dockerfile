# Locust + prometheus-client, so the locustfile can publish metrics for Prometheus/Grafana.
# The locustfile itself is mounted at run time (perf\run_locust.ps1), so editing it needs no rebuild.
FROM locustio/locust
RUN pip install --no-cache-dir prometheus-client
