# FiberOps - start the whole local lab with one command.
#
#   powershell -ExecutionPolicy Bypass -File .\start-all.ps1
#
# What it does, in order:
#   1. Makes sure Docker Desktop is running (starts it if not).
#   2. Starts the netopeer2 and dynamodb-local containers (creates them if they were deleted).
#   3. Makes sure the C operational provider (/tmp/oper_provider) runs inside netopeer2
#      (copies, installs and compiles everything first if the container is brand new).
#   4. Waits for DynamoDB, then opens the FastAPI server in a new PowerShell window.
#   5. Starts Prometheus, Grafana and the Pushgateway (creates them, and their 'monitoring' network, if missing).
#   6. Opens the collector (python_collector\main.py) in a new PowerShell window.
# Each step is skipped if that part is already running, so it is safe to run again.

$ErrorActionPreference = 'Continue'

$root      = $PSScriptRoot
$collector = Join-Path $root 'python_collector'
$apiDir    = Join-Path $root 'FastAPI'
$python    = Join-Path $root '.venv\Scripts\python.exe'
$promConf  = Join-Path $root 'monitoring\prometheus.yml'

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "    OK  $msg" -ForegroundColor Green }
function Stop-WithError($msg) { Write-Host "    ERROR  $msg" -ForegroundColor Red; exit 1 }

function Test-Port($port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { $client.Connect('localhost', $port); return $true } catch { return $false } finally { $client.Close() }
}

function Wait-Port($port, $seconds) {
    for ($i = 0; $i -lt $seconds; $i++) {
        if (Test-Port $port) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Test-DockerReady {
    docker info --format '{{.ServerVersion}}' *> $null
    return ($LASTEXITCODE -eq 0)
}

function Test-ContainerExists($name) {
    $names = docker ps -a --format '{{.Names}}'
    return ($names -contains $name)
}

if (-not (Test-Path $python)) { Stop-WithError "Python venv not found at $python" }

# ---------------------------------------------------------------- 1. Docker
Write-Step 'Checking Docker Desktop'
if (-not (Test-DockerReady)) {
    $dockerExe = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $dockerExe)) { Stop-WithError 'Docker Desktop is not running and was not found. Start it manually.' }
    Write-Host '    Starting Docker Desktop (this can take a minute)...'
    Start-Process $dockerExe
    $ready = $false
    for ($i = 0; $i -lt 120; $i += 3) {
        Start-Sleep -Seconds 3
        if (Test-DockerReady) { $ready = $true; break }
    }
    if (-not $ready) { Stop-WithError 'Docker engine did not become ready within 2 minutes.' }
}
Write-Ok 'Docker engine is running'

# ---------------------------------------------------------------- 2. Containers
Write-Step 'Starting dynamodb-local'
if (-not (Test-ContainerExists 'dynamodb-local')) {
    Write-Host '    Container missing - creating a new one (old data is gone, the API recreates the table).' -ForegroundColor Yellow
    docker run -d --name dynamodb-local -p 8001:8000 amazon/dynamodb-local -jar DynamoDBLocal.jar -sharedDb | Out-Null
} else {
    docker start dynamodb-local | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start dynamodb-local' }
Write-Ok 'dynamodb-local is up (localhost:8001)'

Write-Step 'Starting netopeer2'
$freshNetopeer = $false
if (-not (Test-ContainerExists 'netopeer2')) {
    Write-Host '    Container missing - creating a new one and setting it up.' -ForegroundColor Yellow
    docker run -d --name netopeer2 -p 830:830 sysrepo/sysrepo-netopeer2:latest | Out-Null
    $freshNetopeer = $true
    Start-Sleep -Seconds 5
} else {
    docker start netopeer2 | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start netopeer2' }
Write-Ok 'netopeer2 is up (localhost:830)'

# ---------------------------------------------------------------- 3. OLT setup + provider
Write-Step 'Checking OLT model and telemetry provider inside netopeer2'
docker exec netopeer2 test -x /tmp/oper_provider
if ($freshNetopeer -or $LASTEXITCODE -ne 0) {
    Write-Host '    Provider binary missing - copying files, installing YANG and compiling...'
    foreach ($f in 'pon_olt.yang', 'running-config.xml', 'operational-state.xml', 'oper_provider.c') {
        docker cp (Join-Path $collector $f) "netopeer2:/tmp/$f" | Out-Null
        if ($LASTEXITCODE -ne 0) { Stop-WithError "docker cp failed for $f" }
    }
    # "already in sysrepo" is fine here, so the exit code is ignored
    docker exec netopeer2 sysrepoctl -i /tmp/pon_olt.yang
    docker exec netopeer2 sysrepocfg --import=/tmp/running-config.xml -d running -m pon-olt
    docker exec netopeer2 sysrepocfg --copy-from=running -d startup -m pon-olt
    docker exec netopeer2 gcc /tmp/oper_provider.c -o /tmp/oper_provider -lsysrepo -lyang
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Compiling oper_provider.c failed' }
}

docker exec netopeer2 sh -c "ps aux | grep -v grep | grep -q /tmp/oper_provider"
if ($LASTEXITCODE -ne 0) {
    docker exec -d netopeer2 /tmp/oper_provider
    Start-Sleep -Seconds 2
    docker exec netopeer2 sh -c "ps aux | grep -v grep | grep -q /tmp/oper_provider"
    if ($LASTEXITCODE -ne 0) { Stop-WithError '/tmp/oper_provider did not start' }
    Write-Ok '/tmp/oper_provider started'
} else {
    Write-Ok '/tmp/oper_provider was already running'
}

# ---------------------------------------------------------------- 4. FastAPI
Write-Step 'Waiting for DynamoDB to accept connections'
if (-not (Wait-Port 8001 30)) { Stop-WithError 'DynamoDB did not open port 8001' }
Write-Ok 'DynamoDB is reachable'

Write-Step 'Starting FastAPI'
if (Test-Port 8000) {
    Write-Ok 'Something is already listening on port 8000 - assuming the API is running'
} else {
    $apiCmd = "`$host.UI.RawUI.WindowTitle = 'FiberOps API'; & '$python' -m uvicorn main:app --reload --port 8000"
    Start-Process powershell -WorkingDirectory $apiDir -ArgumentList '-NoExit', '-Command', $apiCmd
    if (-not (Wait-Port 8000 30)) { Stop-WithError 'FastAPI did not start - check the "FiberOps API" window for the error' }
    Write-Ok 'FastAPI is running in its own window'
}

# ---------------------------------------------------------------- 5. Prometheus + Grafana
Write-Step 'Starting Prometheus and Grafana'
docker network inspect monitoring *> $null
if ($LASTEXITCODE -ne 0) {
    docker network create monitoring | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not create the "monitoring" Docker network' }
}

if (-not (Test-ContainerExists 'prometheus')) {
    if (-not (Test-Path $promConf)) { Stop-WithError "Prometheus config not found at $promConf" }
    Write-Host '    Prometheus container missing - creating it.' -ForegroundColor Yellow
    docker run -d --name prometheus --network monitoring -p 9090:9090 `
        -v "${promConf}:/etc/prometheus/prometheus.yml" `
        -v prometheus-data:/prometheus prom/prometheus | Out-Null
} else {
    docker start prometheus | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start prometheus' }
if (-not (Wait-Port 9090 30)) { Stop-WithError 'Prometheus did not open port 9090 - check: docker logs prometheus' }
Write-Ok 'Prometheus is up (localhost:9090)'

if (-not (Test-ContainerExists 'grafana')) {
    Write-Host '    Grafana container missing - creating it (first login: admin / admin).' -ForegroundColor Yellow
    # Provisioning: data source + dashboards are loaded from monitoring\grafana on every start
    $gfProv = Join-Path $root 'monitoring\grafana\provisioning'
    $gfDash = Join-Path $root 'monitoring\grafana\dashboards'
    docker run -d --name grafana --network monitoring -p 3000:3000 `
        -v grafana-data:/var/lib/grafana `
        -v "${gfProv}\datasources:/etc/grafana/provisioning/datasources" `
        -v "${gfProv}\dashboards:/etc/grafana/provisioning/dashboards" `
        -v "${gfDash}:/var/lib/grafana-dashboards" grafana/grafana | Out-Null
} else {
    docker start grafana | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start grafana' }

# Pushgateway: holds the last results of perf\infra_tests.py (kept in memory until the container stops)
if (-not (Test-ContainerExists 'pushgateway')) {
    docker run -d --name pushgateway --network monitoring -p 9091:9091 prom/pushgateway | Out-Null
} else {
    docker start pushgateway | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start pushgateway' }
if (-not (Wait-Port 3000 60)) { Stop-WithError 'Grafana did not open port 3000 - check: docker logs grafana' }
Write-Ok 'Grafana is up (localhost:3000)'

# ---------------------------------------------------------------- 6. Collector
Write-Step 'Starting the collector'
if (Test-Port 9101) {
    Write-Ok 'Something is already listening on port 9101 - assuming the collector is running'
} else {
    $collCmd = "`$host.UI.RawUI.WindowTitle = 'FiberOps Collector'; & '$python' main.py"
    Start-Process powershell -WorkingDirectory $collector -ArgumentList '-NoExit', '-Command', $collCmd
    if (-not (Wait-Port 9101 30)) { Stop-WithError 'Collector did not start - check the "FiberOps Collector" window for the error' }
    Write-Ok 'Collector is running in its own window (metrics on localhost:9101)'
}

Write-Host "`nAll set." -ForegroundColor Green
Write-Host '  API data           : http://localhost:8000/olt-telemetry'
Write-Host '  API docs           : http://localhost:8000/docs'
Write-Host '  Collector metrics  : http://localhost:9101/metrics'
Write-Host '  Prometheus targets : http://localhost:9090/targets'
Write-Host '  Grafana            : http://localhost:3000'
