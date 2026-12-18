<#
.SYNOPSIS
  Copies the job hunt's CV drafts (one folder per job) from the VPS into this repo's applications\ folder.

.DESCRIPTION
  The VPS keeps every job's CV, PDF and cover letter under "<vault>/Job Hunt/CV drafts/<job folder>". This script
  streams that whole folder as one tar archive over ssh (BatchMode: a key, never a password prompt) and extracts it
  into -Dest with extract_applications.py (Python's tarfile: Windows tar.exe skips names outside the ANSI code
  page, such as Cyrillic ones). -Python is the Python 3.11.4+ to run it with; by default the repo's .venv, else
  "py -3".

  It never deletes and never overwrites a file edited on this PC: a file changed only on the VPS is replaced, a file
  edited only here is kept, and a file changed on both sides is kept with the VPS version saved beside it as
  "<name> (VPS)<ext>". It prints the counts (new, updated, unchanged, kept local, conflicts, skipped). A file open in
  another program (a CV open in Word) can't be replaced: it is reported, the rest still syncs, and the script ends
  with exit code 2.

  The archive is pax format, so folder names with spaces, commas and Cyrillic arrive intact. Windows PowerShell 5.1
  re-encodes bytes piped between programs and would corrupt the archive, so ssh writes it straight to a temp file
  (Start-Process -RedirectStandardOutput), which is deleted afterwards. If the VPS's tar says a file changed while it
  was read (its exit code 1), the archive is still whole: it is extracted, with a warning.

  One sync at a time: a second one waits up to -LockWaitSeconds for the first, then gives up. A stalled ssh is
  stopped after -TimeoutSeconds and the sync fails.

  The CV editor's private state files (adapted.json, .adapted.rendered.json, their .versions/ copies, its .tmp-* and
  .rerender-* work files) stay on the VPS: they are root-only there and the PC doesn't need them. Any other file
  the VPS user can't read is skipped with a warning.

  -WhatIf prints the ssh and extract commands and does nothing else. -SshExe is the ssh program (tests use a
  stand-in).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/sync_applications.ps1 -SshHost <your ssh host alias>
#>
param(
    [Parameter(Mandatory = $true)][string]$SshHost,
    [string]$Dest = "",
    [string]$RemoteDir = "/var/lib/job-hunt/vault/Job Hunt/CV drafts",
    [string]$SshExe = "ssh",
    [string]$Python = "",
    [int]$TimeoutSeconds = 120,
    [string]$LockName = "Local\JobHuntApplicationsSync",
    [int]$LockWaitSeconds = 60,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

# Windows PowerShell 5.1 leaves $PSScriptRoot empty inside param() defaults, so resolve the default here.
if (-not $Dest) { $Dest = Join-Path ([IO.Path]::GetDirectoryName($PSScriptRoot)) "applications" }

# The host and the folder end up on a command line and in a remote shell: plain values only (\z: no final newline).
if ($SshHost -notmatch '^[A-Za-z0-9][A-Za-z0-9._@-]*\z') {
    throw "SshHost must be a host name or an ssh alias (letters, digits, . _ @ -), not: $SshHost"
}
if ($RemoteDir -notmatch '^/' -or $RemoteDir -match "['`"\x00-\x1F\x7F]") {
    throw "RemoteDir must be an absolute path with no quotes or control characters, not: $RemoteDir"
}
if ($LockName -notmatch '^Local\\[A-Za-z0-9._-]+\z') {
    throw "LockName must be Local\<letters, digits, . _ ->, not: $LockName"
}

# A full path without a trailing separator, except a drive root ("D:\"; "D:" is the drive's current folder).
function Get-FullFolder([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    $trimmed = $full.TrimEnd('\', '/')
    if ($trimmed -match '^[A-Za-z]:\z') { return $trimmed + "\" }
    return $trimmed
}
$Dest = Get-FullFolder $Dest

$extractor = Join-Path $PSScriptRoot "extract_applications.py"
$pythonArgs = "-I"
if (-not $Python) {
    $venv = Join-Path ([IO.Path]::GetDirectoryName($PSScriptRoot)) ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venv -PathType Leaf) { $Python = $venv }
    elseif (Get-Command py -ErrorAction SilentlyContinue) { $Python = "py"; $pythonArgs = "-3 -I" }
    else { throw "No Python 3 found: pass -Python <path to python.exe> (3.11.4 or newer)." }
}

# The CV editor's state files are private by design on the VPS (root-only, 0600: adapted.json, its rendered copy,
# their .versions/ copies, and the editor's .tmp-* / .rerender-* work files), and the PC doesn't need them.
# --ignore-failed-read: any other unreadable file is skipped with a warning instead of failing the whole sync.
$excludes = "--exclude='adapted.json' --exclude='adapted.*.json' --exclude='.adapted.rendered*.json' " +
    "--exclude='.tmp-*' --exclude='.rerender-*'"
$remoteCommand = "tar --format=pax --ignore-failed-read $excludes -C '$RemoteDir' -cf - ."
$sshArgs = "-n -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=2 " +
    "$SshHost `"$remoteCommand`""
# A Dest ending in "\" (a drive root) would escape the closing quote: double that backslash.
$destArg = if ($Dest.EndsWith("\")) { $Dest + "\" } else { $Dest }
if ($WhatIf) {
    Write-Output "$SshExe $sshArgs"
    Write-Output "extract into $Dest with $Python $pythonArgs $extractor"
    exit 0
}

function Read-Tail([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return "" }
    return ((Get-Content -LiteralPath $Path -Tail 5 -Encoding UTF8) -join " ").Trim()
}

function Remove-Quietly([string]$Path) {
    try { if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force } }
    catch { Write-Warning "Couldn't delete the temp file $Path ($($_.Exception.Message))." }
}

$lock = New-Object System.Threading.Mutex($false, $LockName)
$held = $false
try {
    try { $held = $lock.WaitOne([TimeSpan]::FromSeconds($LockWaitSeconds)) }
    catch [System.Threading.AbandonedMutexException] { $held = $true }   # the last sync died: the lock is ours
    if (-not $held) {
        throw "Another sync is still running after $LockWaitSeconds s of waiting. Try again when it has finished."
    }

    $stamp = "job-applications-" + [guid]::NewGuid().ToString("N")
    $temp = [IO.Path]::GetTempPath()
    $archive = Join-Path $temp "$stamp.tar"
    $sshErr = Join-Path $temp "$stamp.ssh.err"
    $outFile = Join-Path $temp "$stamp.extract.out"
    $errFile = Join-Path $temp "$stamp.extract.err"
    try {
        $ssh = Start-Process -FilePath $SshExe -ArgumentList $sshArgs -RedirectStandardOutput $archive `
            -RedirectStandardError $sshErr -NoNewWindow -PassThru
        $null = $ssh.Handle                          # Windows PowerShell 5.1 loses ExitCode without this
        if (-not $ssh.WaitForExit($TimeoutSeconds * 1000)) {
            & taskkill.exe /PID $ssh.Id /T /F | Out-Null
            $ssh.WaitForExit(5000) | Out-Null
            throw "ssh to $SshHost took longer than $TimeoutSeconds s and was stopped. Nothing was extracted."
        }
        $ssh.WaitForExit()
        $sshExit = $ssh.ExitCode
        if ($sshExit -ne 0 -and $sshExit -ne 1) {
            throw "ssh to $SshHost failed (exit $sshExit): $(Read-Tail $sshErr)"
        }
        if (-not (Test-Path -LiteralPath $archive) -or (Get-Item -LiteralPath $archive).Length -eq 0) {
            throw "ssh to $SshHost sent nothing. Is '$RemoteDir' there? $(Read-Tail $sshErr)"
        }
        if ($sshExit -eq 0 -and (Read-Tail $sshErr)) {
            Write-Warning "Some files on the VPS were skipped: $(Read-Tail $sshErr)"
        }
        if ($sshExit -eq 1) {
            # GNU tar's exit 1: a file changed while it was read. The archive is whole; that file may be mid-write.
            Write-Warning "A file on the VPS changed while it was read; sync again for its final version. $(Read-Tail $sshErr)"
        }

        New-Item -ItemType Directory -Force -Path $Dest | Out-Null
        $unpack = Start-Process -FilePath $Python -ArgumentList "$pythonArgs `"$extractor`" `"$archive`" `"$destArg`"" `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile -NoNewWindow -Wait -PassThru
        if (Test-Path -LiteralPath $outFile) { Get-Content -LiteralPath $outFile -Encoding UTF8 | Write-Output }
        $jobs = @(Get-ChildItem -LiteralPath $Dest -Directory).Count
        if ($unpack.ExitCode -eq 2) {
            $problems = @(Get-Content -LiteralPath $errFile -Encoding UTF8 | Where-Object { $_.Trim() })
            Write-Warning "Some files couldn't be replaced (open in another program? Close it and sync again):"
            $problems | ForEach-Object { Write-Warning "  $_" }
            Write-Output "Synced the rest: $jobs job folders in $Dest"
            exit 2
        }
        if ($unpack.ExitCode -ne 0) {
            throw "Extracting into $Dest failed (exit $($unpack.ExitCode)): $(Read-Tail $errFile)"
        }
        Write-Output "Synced: $jobs job folders in $Dest"
    }
    finally {
        foreach ($f in @($archive, $sshErr, $outFile, $errFile)) { Remove-Quietly $f }
    }
}
finally {
    if ($held) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
