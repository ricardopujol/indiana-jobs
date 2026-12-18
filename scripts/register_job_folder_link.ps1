<#
.SYNOPSIS
  Registers open_job_folder.ps1 as this Windows user's handler of jobhunt:// links (the dashboard's "Open folder").

.DESCRIPTION
  Writes HKCU:\Software\Classes\jobhunt, for the current user only (no admin, nothing machine-wide):
    (default)             = "URL:Job Hunt folder"
    URL Protocol          = ""
    shell\open\command    = powershell.exe ... -File "<this folder>\open_job_folder.ps1" -Root "<Root>" -SshHost <host> -Url "%1"

  A handler is "ours" when its command runs a file named open_job_folder.ps1, from any folder: registering again
  from a moved repo or another checkout updates it, and -Unregister removes it. A jobhunt handler that runs anything
  else is left alone (it says so). Registering the same command twice changes nothing and says so. -WhatIf prints
  what it would write or remove and changes nothing.

  -Root is the folder of synced job folders (default: this repo's applications\). -SshHost is the ssh host or alias
  the handler syncs from when a job's folder isn't there yet. -ClassName is the key under HKCU:\Software\Classes
  (default jobhunt; tests use a throwaway name).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/register_job_folder_link.ps1 -SshHost <your ssh host alias> -WhatIf
  powershell -ExecutionPolicy Bypass -File scripts/register_job_folder_link.ps1 -Unregister
#>
param(
    [string]$SshHost = "",
    [string]$Root = "",
    [string]$ClassName = "jobhunt",
    [switch]$Unregister,
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"
# Windows PowerShell 5.1 can leave $PSScriptRoot empty inside param() defaults, so resolve the default here.
if (-not $Root) { $Root = Join-Path ([IO.Path]::GetDirectoryName($PSScriptRoot)) "applications" }
$HandlerFile = "open_job_folder.ps1"
$Handler = Join-Path $PSScriptRoot $HandlerFile

if ($ClassName -notmatch '^[A-Za-z][A-Za-z0-9.+-]*\z') {
    throw "ClassName must be a URL scheme name (a letter, then letters, digits, . + -), not: $ClassName"
}
$KeyPath = "Software\Classes\$ClassName"
$Shown = "HKCU:\$KeyPath"

function Get-HandlerCommand {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("$KeyPath\shell\open\command")
    if ($null -eq $key) { return $null }
    try { return [string]$key.GetValue("") } finally { $key.Close() }
}

# Ours: the command's -File runs a file named open_job_folder.ps1 (any folder: a moved repo, another checkout, the
# C:\Users junction or an 8.3 short path all spell the same script differently).
function Test-Ours([string]$Command) {
    if (-not $Command) { return $false }
    $m = [regex]::Match($Command, '-File\s+"([^"]+)"', 'IgnoreCase')
    return $m.Success -and ([IO.Path]::GetFileName($m.Groups[1].Value) -ieq $HandlerFile)
}

$existing = Get-HandlerCommand
$keyThere = $null -ne [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($KeyPath)

if ($Unregister) {
    if (-not $keyThere) { Write-Output "not registered: nothing to remove"; exit 0 }
    if (-not (Test-Ours $existing)) {
        throw "$Shown runs another handler ($existing), not $HandlerFile. I didn't remove it."
    }
    if ($WhatIf) { Write-Output "remove $Shown"; exit 0 }
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($KeyPath)
    Write-Output "Removed $Shown"
    exit 0
}

if ($SshHost -notmatch '^[A-Za-z0-9][A-Za-z0-9._@-]*\z') {
    throw "SshHost is needed: a host name or an ssh alias (letters, digits, . _ @ -), not: '$SshHost'"
}
if ($Root.IndexOfAny([char[]]'"%') -ge 0) {
    throw "Root can't hold a quote or a percent sign: $Root"
}
$Root = [IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
# Before a closing quote a single "\" escapes the quote, so a drive root is written "D:\\" (read back as "D:\").
$rootArg = if ($Root -match '^[A-Za-z]:\z') { $Root + "\\" } else { $Root }

$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
# "%1" is the URL the browser passes. A '"' inside it could end the quote and add parameters, but every parameter
# the handler has is already given here, and PowerShell refuses one given twice, so such a URL only fails to bind.
# Keep it that way: give the handler no parameter that takes the rest of the line.
$command = "`"$powershell`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Handler`" " +
    "-Root `"$rootArg`" -SshHost $SshHost -Url `"%1`""

if ($existing -and -not (Test-Ours $existing)) {
    throw "$Shown already runs another handler ($existing), not $HandlerFile. I didn't change it."
}

if ($WhatIf) {
    Write-Output "set $Shown (default) = URL:Job Hunt folder"
    Write-Output "set $Shown URL Protocol = "
    Write-Output "set $Shown\shell\open\command (default) = $command"
    if ($existing -eq $command) { Write-Output "(already registered with this command)" }
    exit 0
}

if ($existing -eq $command) {
    Write-Output "Already registered: $Shown"
    exit 0
}

$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($KeyPath)
try {
    $key.SetValue("", "URL:Job Hunt folder")
    $key.SetValue("URL Protocol", "")
}
finally { $key.Close() }
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("$KeyPath\shell\open\command")
try { $key.SetValue("", $command) } finally { $key.Close() }
$verb = if ($existing) { "Updated" } else { "Registered" }
Write-Output "$verb $Shown -> $Handler (Root: $Root)"
