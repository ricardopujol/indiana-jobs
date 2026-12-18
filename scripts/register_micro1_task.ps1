<#
.SYNOPSIS
  Registers the Windows Task Scheduler task "job-hunt micro1 fetch".

.DESCRIPTION
  micro1 answers 403 to the VPS, so this PC fetches the listing every day at 14:00 local time and
  writes the vault file "Job Hunt/_sources/micro1.json". Obsidian Git then carries it to the VPS.

  The task runs, hidden, `scripts\run_micro1_fetch.ps1` from the repo, which logs to
  state\job_hunt\micro1-fetch.log and skips when the checkout isn't on `develop`. It runs as the
  current user while logged on; it starts on battery, waits for the network, retries 3 times
  10 minutes apart, and StartWhenAvailable runs it at the next opportunity if the PC was off at 14:00.

  Before registering, this checks that the repo exists and that the Python can import src.job_hunt.cli
  from it (it refuses the Microsoft Store stub). Re-running replaces the task (idempotent).
  Register it on ONE machine only: if several PCs share the vault, two tasks would write the same file.
  -RepoPath defaults to the checkout this script sits in.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/register_micro1_task.ps1
  Start-ScheduledTask -TaskName "job-hunt micro1 fetch"   # test once, then read the log
#>
[CmdletBinding()]
param(
    [string]$TaskName = "job-hunt micro1 fetch",
    [string]$RepoPath = "",
    [string]$Python = "",
    [string]$At = "14:00"
)

$ErrorActionPreference = "Stop"

# Windows PowerShell 5.1 leaves $PSScriptRoot empty inside param() defaults, so resolve the default here.
if (-not $RepoPath) {
    $RepoPath = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}

# A trailing "\" would escape the closing quote in the task's -RepoPath "..." argument.
$RepoPath = $RepoPath.TrimEnd('\', '/')

if (-not (Test-Path -LiteralPath $RepoPath -PathType Container)) {
    throw "RepoPath does not exist: $RepoPath"
}
$runner = Join-Path $RepoPath "scripts\run_micro1_fetch.ps1"
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
    throw "Missing $runner. Is the checkout on develop with this change merged?"
}

if (-not $Python) {
    $Python = (Get-Command python -ErrorAction Stop).Source
}
if ($Python -like "*\WindowsApps\*") {
    throw "Refusing the Microsoft Store python stub ($Python). Pass -Python <path to a real python.exe>."
}
Push-Location $RepoPath
try {
    & $Python -c "import src.job_hunt.cli" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "$Python cannot import src.job_hunt.cli from $RepoPath (missing packages, or the checkout lacks this change). Pass -Python <a python with the project's requirements installed>."
    }
}
finally {
    Pop-Location
}

$arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`" -Python `"$Python`" -RepoPath `"$RepoPath`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $RepoPath
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 10) `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

# -Force replaces an existing task of the same name.
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "Fetches micro1 jobs from this PC (the VPS gets 403) and writes the vault file." -Force | Out-Null

Write-Host "Registered '$TaskName': daily at $At, python = $Python, repo = $RepoPath"
Write-Host "Test it: Start-ScheduledTask -TaskName '$TaskName'   then read $RepoPath\state\job_hunt\micro1-fetch.log"
