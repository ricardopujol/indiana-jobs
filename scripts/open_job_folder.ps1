<#
.SYNOPSIS
  The jobhunt:// link handler: opens one job's folder (CV, PDF, cover letter) in File Explorer.

.DESCRIPTION
  The dashboard's "Open folder" link is jobhunt://open/<url-encoded job folder name>. A browser won't open file://
  from a web page, so register_job_folder_link.ps1 registers this script, for this Windows user only, as the
  handler of jobhunt:// links. Any web page can start a jobhunt:// link, so the link is checked hard:

  - it must be jobhunt://open/<one name> (one trailing "/" is allowed, browsers add it);
  - the name, URL-decoded once, must not be empty, "." or "..", hold any of \ / : * ? " < > |, a control character
    or a reserved device name (NUL, COM1, CONIN$, ..., with or without an extension), and must be at most 200
    characters;
  - the folder is -Root\<name>: directly under -Root, nowhere else, and a folder, never a file or a link.

  Anything else is refused with a short message and nothing is opened. If the folder isn't on this PC yet and
  -SshHost is given, sync_applications.ps1 runs once first, unless a link started one less than
  -SyncCooldownSeconds ago (a page firing links with made-up names can't start sync after sync). If it's still
  missing, -Root is opened instead. It never starts or opens a file: only a folder, in explorer.exe.

  -WhatIf prints the decision ("open <path>", "sync then open <path>", "recently synced: open <Root>",
  "not synced: open <Root>", "reject: <reason>") and does nothing else.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/open_job_folder.ps1 -Url "jobhunt://open/001%20-%20Acme" -Root "D:\resume-adapter\applications" -WhatIf
#>
param(
    [Parameter(Mandatory = $true, Position = 0)][AllowEmptyString()][string]$Url,
    [Parameter(Mandatory = $true)][string]$Root,
    [string]$SshHost = "",
    [int]$SyncCooldownSeconds = 30,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
$MaxName = 200
$StampName = ".last-link-sync"   # in Root: its time is when a link last started a sync
$Title = "Job Hunt folder"

if ($WhatIf) {
    # The decision lines carry job names (Cyrillic and all): print them as UTF-8.
    try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
}

function Show-Note([string]$Text) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($Text, $Title)
}

function Stop-Rejected([string]$Reason) {
    # Straight to the console: this can run inside a function whose output is its return value.
    if ($WhatIf) { [Console]::Out.WriteLine("reject: $Reason") }
    else { Show-Note "This link can't be opened ($Reason). Nothing was opened." }
    exit 1
}

# The job name from the link, or the reason it's refused.
function Get-JobName([string]$Link) {
    $m = [regex]::Match($Link, '^jobhunt://open/(.*)$', 'IgnoreCase')
    if (-not $m.Success) { return @{ Reason = "not a jobhunt://open/ link" } }
    $raw = $m.Groups[1].Value
    if ($raw.EndsWith("/")) { $raw = $raw.Substring(0, $raw.Length - 1) }   # exactly one trailing slash
    if ($raw.Contains("/")) { return @{ Reason = "extra path parts" } }
    $name = [Uri]::UnescapeDataString($raw)                                 # decoded once, never twice
    if ([string]::IsNullOrWhiteSpace($name)) { return @{ Reason = "empty name" } }
    if ($name -match '[\x00-\x1F\x7F]') { return @{ Reason = "control character" } }
    if ($name.IndexOfAny([char[]]'\/:*?"<>|') -ge 0) { return @{ Reason = "bad character" } }
    if ($name -match '^\.+$') { return @{ Reason = "dot name" } }
    if ($name.Length -gt $MaxName) { return @{ Reason = "too long" } }
    # Windows device names, also with superscript digits, trailing spaces or an extension ("NUL .txt" is NUL).
    $device = '^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9\xB9\xB2\xB3]|LPT[1-9\xB9\xB2\xB3])\s*(\..*)?$'
    if ($name -match $device) { return @{ Reason = "reserved name" } }
    return @{ Name = $name }
}

# True: a plain folder is there. False: nothing is there. A file or a link there is refused.
function Test-JobFolder([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $reason = ""
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { $reason = "not a folder" }
    elseif ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        $reason = "not a plain folder"
    }
    if ($reason) { Stop-Rejected $reason }
    return $true
}

function Open-Folder([string]$Path) {
    # The path holds no quote (checked above), so it is one argument. A drive root ("D:\") has no space and goes
    # unquoted: its "\" before a closing quote would escape the quote.
    $arg = if ($Path.EndsWith("\")) { $Path } else { '"' + $Path + '"' }
    Start-Process -FilePath "explorer.exe" -ArgumentList $arg
}

# A full path without a trailing separator, except a drive root ("D:\"; "D:" is the drive's current folder).
function Get-FullFolder([string]$Path) {
    $trimmed = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
    if ($trimmed -match '^[A-Za-z]:\z') { return $trimmed + "\" }
    return $trimmed
}

$job = Get-JobName $Url
if ($job.Reason) { Stop-Rejected $job.Reason }
$name = $job.Name

$rootFull = Get-FullFolder $Root
try { $target = [IO.Path]::GetFullPath([IO.Path]::Combine($rootFull, $name)) } catch { Stop-Rejected "bad path" }
# Directly under Root, under exactly this name (Windows drops a trailing dot or space: that's a different name).
if (-not ([IO.Path]::GetDirectoryName($target) -ieq $rootFull) -or -not ([IO.Path]::GetFileName($target) -ceq $name)) {
    Stop-Rejected "not directly under the root"
}

if (Test-JobFolder $target) {
    if ($WhatIf) { Write-Output "open $target" } else { Open-Folder $target }
    exit 0
}

$syncError = ""
if ($SshHost) {
    $stamp = Join-Path $rootFull $StampName
    $recent = (Test-Path -LiteralPath $stamp -PathType Leaf) -and
        (((Get-Date) - (Get-Item -LiteralPath $stamp).LastWriteTime).TotalSeconds -lt $SyncCooldownSeconds)
    if ($recent) {
        if ($WhatIf) { Write-Output "recently synced: open $rootFull"; exit 0 }
        $syncError = " A sync ran less than $SyncCooldownSeconds s ago; try again in a moment."
    }
    else {
        if ($WhatIf) { Write-Output "sync then open $target"; exit 0 }
        New-Item -ItemType Directory -Force -Path $rootFull | Out-Null
        [IO.File]::WriteAllText($stamp, "")          # before the sync: a second click meanwhile sees it
        try { & (Join-Path $PSScriptRoot "sync_applications.ps1") -SshHost $SshHost -Dest $rootFull | Out-Null }
        catch { $syncError = " The sync failed: $($_.Exception.Message)" }
        if (Test-JobFolder $target) { Open-Folder $target; exit 0 }
    }
}

if ($WhatIf) { Write-Output "not synced: open $rootFull"; exit 0 }
if (Test-Path -LiteralPath $rootFull -PathType Container) { Open-Folder $rootFull }
Show-Note ("This job's folder isn't on this PC yet: $name.$syncError")
exit 0
