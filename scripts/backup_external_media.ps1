# Mirror the STS backup sets to external media and verify them by SHA-256.
#
# The dumps are GPG-encrypted, so this copy is safe to store, but keep the
# disk (and the passphrase) under the owner's physical control.
#
# Usage (PowerShell):
#   .\scripts\backup_external_media.ps1                     # auto-detect a USB disk
#   .\scripts\backup_external_media.ps1 -DestRoot E:\backups\sts
#
# Exit codes: 0 ok, 1 no usable destination, 2 robocopy failure, 3 checksum mismatch.
param(
    [string]$DestRoot
)

$ErrorActionPreference = 'Stop'
$Sources = @(
    'C:\Users\bevin\sts-backups',
    'D:\backups\sts'
)

if (-not $DestRoot) {
    $usbVolumes = Get-CimInstance Win32_DiskDrive -Filter 'BusType = "USB"' |
        Get-CimAssociatedInstance -ResultClassName Win32_DiskPartition |
        Get-CimAssociatedInstance -ResultClassName Win32_LogicalDisk |
        Select-Object -ExpandProperty DeviceID -Unique
    if ($usbVolumes.Count -ne 1) {
        Write-Host "Found $($usbVolumes.Count) USB volumes. Plug in ONE external disk"
        Write-Host 'or pass -DestRoot <letter>:\backups\sts explicitly.'
        exit 1
    }
    $DestRoot = Join-Path ($usbVolumes[0] + '\') 'backups\sts'
}

if (-not (Test-Path $DestRoot)) {
    New-Item -ItemType Directory -Path $DestRoot -Force | Out-Null
}

foreach ($src in $Sources) {
    if (-not (Test-Path $src)) {
        Write-Host "SKIP (missing): $src"
        continue
    }
    $driveLetter = (Split-Path $src -Qualifier) -replace '[:\\]', ''
    $dest = Join-Path $DestRoot "from-$driveLetter"
    Write-Host "MIRROR $src -> $dest"
    robocopy $src $dest /E /NP /NDL /R:2 /W:2 | Out-Null
    if ($LASTEXITCODE -ge 8) {
        Write-Host "robocopy FAILED for $src (exit $LASTEXITCODE)"
        exit 2
    }
    $mismatch = 0
    foreach ($file in Get-ChildItem -Path $src -File -Recurse) {
        $rel = $file.FullName.Substring($src.Length).TrimStart('\')
        $mirror = Join-Path $dest $rel
        if (-not (Test-Path $mirror)) {
            Write-Host "MISSING in mirror: $rel"
            $mismatch++
            continue
        }
        $a = (Get-FileHash -Algorithm SHA256 -Path $file.FullName).Hash
        $b = (Get-FileHash -Algorithm SHA256 -Path $mirror).Hash
        if ($a -ne $b) {
            Write-Host "CHECKSUM MISMATCH: $rel"
            $mismatch++
        }
    }
    if ($mismatch -gt 0) {
        Write-Host "$mismatch file(s) failed verification from $src"
        exit 3
    }
    Write-Host "VERIFIED all files from $src (SHA-256 from the copies)."
}

Write-Host "External mirror complete: $DestRoot"
exit 0
