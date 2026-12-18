<#
.SYNOPSIS
  What the "job-hunt micro1 fetch" scheduled task runs: `hunt fetch-micro1`, with a log.

.DESCRIPTION
  - Appends a timestamped log (stdout and stderr) to <RepoPath>\state\job_hunt\micro1-fetch.log and keeps
    its last 500 lines.
  - Skips, with a logged line and exit code 3, if the checkout is not on the `develop` branch (the command
    may not exist there, or the code may be unreviewed work in progress).
  - Runs `<Python> -m src.cli hunt fetch-micro1` from the repo and exits with its code.

  register_micro1_task.ps1 bakes the Python path in as -Python. Run it by hand to test:
  powershell -NoProfile -File scripts\run_micro1_fetch.ps1 -Python (Get-Command python).Source
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Python,
    [string]$RepoPath = "",
    [int]$KeepLines = 500
)

$ErrorActionPreference = "Continue"

# Windows PowerShell 5.1 leaves $PSScriptRoot empty inside param() defaults, so resolve it here.
if (-not $RepoPath) {
    $RepoPath = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}

$logDir = Join-Path $RepoPath "state\job_hunt"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir "micro1-fetch.log"

function Write-Log([string]$Message) {
    Add-Content -Path $log -Encoding UTF8 -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message)
}

function Limit-Log {
    $lines = @(Get-Content -Path $log -Encoding UTF8)
    if ($lines.Count -gt $KeepLines) {
        $lines | Select-Object -Last $KeepLines | Set-Content -Path $log -Encoding UTF8
    }
}

$code = 0
try {
    $branch = ((& git -C $RepoPath branch --show-current 2>&1) | Out-String).Trim()
    if ($branch -ne "develop") {
        Write-Log "skipped: $RepoPath is on branch '$branch', not 'develop'"
        $code = 3
    }
    else {
        Write-Log "start: $Python -m src.cli hunt fetch-micro1"
        Push-Location $RepoPath
        try {
            & $Python -m src.cli hunt fetch-micro1 2>&1 | ForEach-Object { Write-Log ("$_") }
            $code = $LASTEXITCODE
        }
        finally {
            Pop-Location
        }
        Write-Log "exit code $code"
    }
}
catch {
    Write-Log "error: $($_.Exception.Message)"
    $code = 1
}
Limit-Log
exit $code
