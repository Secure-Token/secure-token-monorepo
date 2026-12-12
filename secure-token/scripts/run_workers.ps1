# Run N harness workers and restart any that exit, with backoff. Usage:
#   pwsh scripts/run_workers.ps1                 # 3 workers
#   pwsh scripts/run_workers.ps1 -Count 6 -Prefix w
# Workers claim tasks with SKIP LOCKED (never the same task twice) and each project runs at most 3 steps at once,
# so adding workers raises throughput across projects safely. Logs: logs/<prefix><n>.log. Ctrl+C stops all.
param(
  [int]$Count = 3,
  [string]$Prefix = "w",
  [int]$MaxBackoffSeconds = 60
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = Join-Path (Get-Location) ".venv/Scripts/python.exe"
New-Item -ItemType Directory -Force logs | Out-Null

$workers = @{}
function Start-StWorker([string]$id) {
  $log = "logs/$id.log"
  $process = Start-Process -FilePath $py -ArgumentList @("-m", "src.st_app.worker", "--worker-id", $id) `
    -RedirectStandardOutput $log -RedirectStandardError "logs/$id.err.log" -NoNewWindow -PassThru
  Write-Host "started $id (pid $($process.Id))"
  return $process
}

for ($i = 1; $i -le $Count; $i++) {
  $id = "$Prefix$i"
  $workers[$id] = @{ Process = (Start-StWorker $id); Backoff = 1; StartedAt = Get-Date }
}

try {
  while ($true) {
    Start-Sleep -Seconds 2
    foreach ($id in @($workers.Keys)) {
      $entry = $workers[$id]
      if ($entry.Process.HasExited) {
        # a worker that ran for a minute or more gets a fresh backoff; a crash loop backs off exponentially
        if (((Get-Date) - $entry.StartedAt).TotalSeconds -ge 60) { $entry.Backoff = 1 }
        Write-Warning "$id exited with code $($entry.Process.ExitCode); restarting in $($entry.Backoff)s"
        Start-Sleep -Seconds $entry.Backoff
        $entry.Backoff = [Math]::Min($entry.Backoff * 2, $MaxBackoffSeconds)
        $entry.Process = Start-StWorker $id
        $entry.StartedAt = Get-Date
      }
    }
  }
}
finally {
  foreach ($entry in $workers.Values) {
    if (-not $entry.Process.HasExited) { Stop-Process -Id $entry.Process.Id -ErrorAction SilentlyContinue }
  }
  Write-Host "all workers stopped"
}
