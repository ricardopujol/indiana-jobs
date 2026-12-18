<#
.SYNOPSIS
  Makes the CV drafts reachable on this PC: a Desktop shortcut "Job Applications" and a Quick Access pin.

.DESCRIPTION
  The Telegram buttons make CV drafts, PDFs and cover letters on the VPS. They reach this PC through
  Obsidian Git, in the vault folder "Job Hunt\CV drafts" (one folder per job). This script puts a shortcut
  named "Job Applications" on the Desktop that opens that folder, and pins the folder to Quick Access in
  File Explorer.

  It is idempotent: a shortcut that already points at the folder and a folder that is already pinned are
  left alone, and it says so. It deletes nothing, and it refuses to overwrite a shortcut of that name that points somewhere else (it says so). It refuses to run if the folder doesn't exist yet (pull
  the vault first). -WhatIf shows what it would do and changes nothing.

  The folder is -Target, or else the JOB_HUNT_CV_DRAFTS environment variable (your vault's "Job Hunt\CV drafts").

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts/setup_job_applications_shortcut.ps1 -Target "D:\MyVault\Job Hunt\CV drafts"
  powershell -ExecutionPolicy Bypass -File scripts/setup_job_applications_shortcut.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Target = $env:JOB_HUNT_CV_DRAFTS,
    [string]$Name = "Job Applications",
    [string]$ShortcutFolder = [Environment]::GetFolderPath("Desktop"),
    [switch]$NoPin   # make the shortcut only: leave Quick Access alone
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($Target)) {
    throw "No folder given. Pass -Target `"<your vault>\Job Hunt\CV drafts`" or set the JOB_HUNT_CV_DRAFTS environment variable."
}
$Target = $Target.TrimEnd('\', '/')

if (-not (Test-Path -LiteralPath $Target -PathType Container)) {
    throw "The folder doesn't exist yet: $Target. Pull the vault (Obsidian Git) first, then run this again."
}

# --- the Desktop shortcut -----------------------------------------------------------------------------------------
$linkPath = Join-Path $ShortcutFolder "$Name.lnk"
$shell = New-Object -ComObject WScript.Shell
$needsLink = $true
if (Test-Path -LiteralPath $linkPath -PathType Leaf) {
    $existing = $shell.CreateShortcut($linkPath)
    if ($existing.TargetPath.TrimEnd('\', '/') -ieq $Target) {
        Write-Output "Shortcut already points at the folder: $linkPath"
        $needsLink = $false
    }
    else {
        throw "A shortcut named '$Name' already exists at $linkPath and points to $($existing.TargetPath), not to $Target. I didn't change it. Rename or delete it, then run this again."
    }
}
if ($needsLink -and $PSCmdlet.ShouldProcess($linkPath, "Create or update the shortcut to $Target")) {
    $link = $shell.CreateShortcut($linkPath)
    $link.TargetPath = $Target
    $link.Description = "CV drafts, PDFs and cover letters made by the job hunt"
    $link.Save()
    Write-Output "Shortcut ready: $linkPath"
}

# --- the Quick Access pin -------------------------------------------------------------------------------------------
if ($NoPin) { return }
$app = New-Object -ComObject Shell.Application
$quickAccess = $app.Namespace("shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}")
$pinned = $false
if ($quickAccess) {
    foreach ($item in $quickAccess.Items()) {
        if ($item.Path -and ($item.Path.TrimEnd('\', '/') -ieq $Target)) { $pinned = $true; break }
    }
}
if ($pinned) {
    Write-Output "Quick Access already has the folder pinned."
}
elseif ($PSCmdlet.ShouldProcess($Target, "Pin to Quick Access")) {
    # Windows PowerShell 5.1 rejects Split-Path -LiteralPath with -Parent (no such parameter set).
    $folderItem = $app.Namespace([IO.Path]::GetDirectoryName($Target)).ParseName([IO.Path]::GetFileName($Target))
    if ($null -eq $folderItem) { throw "Couldn't find the folder in File Explorer's namespace: $Target" }
    $folderItem.InvokeVerb("pintohome")
    Write-Output "Pinned to Quick Access: $Target"
}
