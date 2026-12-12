# FiberOps API load test with Locust (everything runs in Docker).
#
# It starts a separate copy of the API in a container (fiberops-api-loadtest, port 8002) that writes to
# its own DynamoDB table "OltTelemetry-loadtest", so your normal API and data are not touched.
#
# Web UI (you start/stop the test in the browser at http://localhost:8089):
#   powershell -ExecutionPolicy Bypass -File perf\run_locust.ps1
# Headless (runs a fixed test, prints a summary, saves CSV + HTML report to perf\results):
#   powershell -ExecutionPolicy Bypass -File perf\run_locust.ps1 -Users 50 -SpawnRate 5 -Duration 3m -Label "50 users"
# Bigger payloads (whole OLT snapshot with N ONTs per POST; ~3000 hits DynamoDB's 400 KB limit):
#   ... -PayloadOnts 1000
# Stop Locust and the load-test API:      ... -Stop
# Empty the load-test table:              ... -Clean
# Rebuild images after changing the API:  ... -Rebuild

param(
    [int]$Users = 20,
    [double]$SpawnRate = 2,
    [string]$Duration = "",          # e.g. 60s, 3m, 1h. Empty = web UI mode
    [int]$PayloadOnts = 100,
    [double]$MinWait = 1,
    [double]$MaxWait = 3,
    [string]$Label = "",
    [switch]$Stop,
    [switch]$Clean,
    [switch]$Rebuild
)

$ErrorActionPreference = 'Continue'
$root     = Split-Path $PSScriptRoot -Parent
$locustDir = Join-Path $PSScriptRoot 'locust'
$results  = Join-Path $PSScriptRoot 'results'
$python   = Join-Path $root '.venv\Scripts\python.exe'
$apiName  = 'fiberops-api-loadtest'
$table    = 'OltTelemetry-loadtest'

function Write-Ok($msg)  { Write-Host "    OK  $msg" -ForegroundColor Green }
function Stop-WithError($msg) { Write-Host "    ERROR  $msg" -ForegroundColor Red; exit 1 }
function Test-Container($name) { return ((docker ps -a --format '{{.Names}}') -contains $name) }
function Test-Running($name) { return ((docker ps --format '{{.Names}}') -contains $name) }
function Test-Image($name) { docker image inspect $name *> $null; return ($LASTEXITCODE -eq 0) }

docker info --format '{{.ServerVersion}}' *> $null
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Docker is not running - run start-all.ps1 first.' }

if ($Stop) {
    docker rm -f locust *> $null
    docker stop $apiName *> $null
    Write-Ok "Stopped Locust and $apiName"
    exit 0
}

if (-not (Test-Running 'dynamodb-local')) { Stop-WithError 'dynamodb-local is not running - run start-all.ps1 first.' }
docker network inspect monitoring *> $null
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Docker network "monitoring" missing - run start-all.ps1 first.' }

# ---------------------------------------------------------------- images
if ($Rebuild -or -not (Test-Image 'fiberops-api')) {
    Write-Host '==> Building fiberops-api image'
    docker build -t fiberops-api (Join-Path $root 'FastAPI')
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Building fiberops-api failed' }
}
if ($Rebuild -or -not (Test-Image 'fiberops-locust')) {
    Write-Host '==> Building fiberops-locust image'
    docker build -t fiberops-locust $locustDir
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Building fiberops-locust failed' }
}

# ---------------------------------------------------------------- empty the table
if ($Clean) {
    & $python -c "import boto3; t=boto3.resource('dynamodb', endpoint_url='http://localhost:8001', region_name='us-east-1', aws_access_key_id='dummy', aws_secret_access_key='dummy').Table('$table'); t.delete(); t.wait_until_not_exists(); print('deleted')" 2>$null
    if (Test-Container $apiName) { docker rm -f $apiName | Out-Null }  # recreated below, which recreates the table
    Write-Ok "Table $table emptied"
}

# ---------------------------------------------------------------- load-test API container
if ($Rebuild -and (Test-Container $apiName)) { docker rm -f $apiName | Out-Null }
if (-not (Test-Container $apiName)) {
    docker run -d --name $apiName --network monitoring -p 8002:8000 `
        -e DYNAMODB_ENDPOINT=http://host.docker.internal:8001 -e TABLE_NAME=$table fiberops-api | Out-Null
} else {
    docker start $apiName | Out-Null
}
$apiOk = $false
for ($i = 0; $i -lt 30; $i++) {
    try { if ((Invoke-WebRequest -UseBasicParsing 'http://localhost:8002/olt-telemetry?limit=1' -TimeoutSec 3).StatusCode -eq 200) { $apiOk = $true; break } } catch {}
    Start-Sleep -Seconds 1
}
if (-not $apiOk) { Stop-WithError "$apiName did not answer - check: docker logs $apiName" }
Write-Ok "$apiName is up (localhost:8002, table $table)"

# ---------------------------------------------------------------- Locust
docker rm -f locust *> $null
$common = @('--name', 'locust', '--network', 'monitoring',
            '-v', "${locustDir}:/mnt/locust",
            '-e', "PAYLOAD_ONTS=$PayloadOnts", '-e', "MIN_WAIT=$MinWait", '-e', "MAX_WAIT=$MaxWait")
$locustArgs = @('-f', '/mnt/locust/locustfile.py', '--host', "http://${apiName}:8000",
                '-u', "$Users", '-r', "$SpawnRate")

if (-not $Duration) {
    docker run -d -p 8089:8089 @common fiberops-locust @locustArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not start Locust' }
    Write-Ok "Locust web UI: http://localhost:8089  (users=$Users, spawn rate=$SpawnRate, payload=$PayloadOnts ONTs)"
    Write-Host '    Press Start there, watch Grafana, then stop it with:  perf\run_locust.ps1 -Stop'
    exit 0
}

New-Item -ItemType Directory -Force $results | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Write-Host "==> Headless test: $Users users, spawn $SpawnRate/s, $Duration, payload $PayloadOnts ONTs"
docker run --rm -v "${results}:/mnt/results" @common fiberops-locust @locustArgs `
    --headless -t $Duration --only-summary `
    --csv "/mnt/results/locust_$stamp" --html "/mnt/results/locust_$stamp.html"
# Locust exits with 1 when any request failed - that's a test result, not a script error

# One summary line per run in perf\results\locust_runs.csv
$statsFile = Join-Path $results "locust_${stamp}_stats.csv"
if (Test-Path $statsFile) {
    $agg = Import-Csv $statsFile | Where-Object { $_.Name -eq 'Aggregated' }
    $runs = Join-Path $results 'locust_runs.csv'
    [pscustomobject]@{
        time = (Get-Date -Format 'yyyy-MM-dd HH:mm'); label = $Label; users = $Users; spawn_rate = $SpawnRate
        duration = $Duration; payload_onts = $PayloadOnts; requests = $agg.'Request Count'
        failures = $agg.'Failure Count'; req_per_s = [math]::Round([double]$agg.'Requests/s', 2)
        avg_ms = [math]::Round([double]$agg.'Average Response Time'); p50_ms = $agg.'50%'
        p95_ms = $agg.'95%'; p99_ms = $agg.'99%'; max_ms = [math]::Round([double]$agg.'Max Response Time')
        report = "locust_$stamp.html"
    } | Export-Csv $runs -NoTypeInformation -Append
    Write-Ok "Summary added to $runs, full report: $(Join-Path $results "locust_$stamp.html")"
}
