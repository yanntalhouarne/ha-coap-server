<#
.SYNOPSIS
    Flashes boards over SWD, one after the other, with a J-Link (an nRF52840 DK's Debug out).

.DESCRIPTION
    For each board: reads its chip ID (the board's device ID: ha-coap-<id>) and what its flash holds,
    asks you to confirm, then writes MCUboot and the application (merged.hex) with a sector erase,
    verifies and restarts it. Only the sectors the image covers are erased: the board's settings
    (its Thread network, its board settings, at 0xFE000) stay, so it rejoins by itself.

    Before the first board, it checks the image: the application signed with your key
    (application\keys\mcuboot-signing-key.pem), the bootloader holding your public key, and the
    image clear of the settings. A board flashed with it only takes updates signed with your key.

    Build the image first: scripts\build.ps1 battery (with your key in application\keys).
    Needs nrfjprog (nRF Command Line Tools) and nrfutil with the toolchain (scripts\setup.ps1).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\flash-swd.ps1
    powershell -ExecutionPolicy Bypass -File scripts\flash-swd.ps1 -Snr 683095361
#>
param(
    [string]$Hex = "",          # default: application\build\zephyr\merged.hex
    [string]$Snr = "",          # the J-Link's serial number; default: the only one plugged in
    [string]$NcsVersion = "v2.4.3"
)

# Continue: nrfjprog prints harmless J-Link errors on stderr, which Windows PowerShell would make
# fatal; every result is checked here instead
$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Hex) { $Hex = Join-Path $repo "application\build\zephyr\merged.hex" }
$zephyr = Split-Path -Parent $Hex
$app = Join-Path $zephyr "app_update.bin"
$key = Join-Path $repo "application\keys\mcuboot-signing-key.pem"
$settingsStart = 0xFE000

function Fail($text) { Write-Host $text -ForegroundColor Red; exit 1 }
function Say($text, $color = "Gray") { Write-Host $text -ForegroundColor $color }

if (-not (Get-Command nrfjprog -ErrorAction SilentlyContinue)) { Fail "nrfjprog not found: install the nRF Command Line Tools." }
foreach ($file in $Hex, $app, $key) { if (-not (Test-Path $file)) { Fail "Missing: $file" } }

# The image: your key on the application and in the bootloader, clear of the settings
$nrfutil = (Get-Command nrfutil -ErrorAction SilentlyContinue).Source
if (-not $nrfutil) { $nrfutil = Join-Path $env:LOCALAPPDATA "Programs\nrfutil\nrfutil.exe" }
if (-not (Test-Path $nrfutil)) { Fail "nrfutil not found: run scripts\setup.ps1 first." }
$imgtool = Join-Path $repo "external\bootloader\mcuboot\scripts\imgtool.py"
Say "Checking the image..."
$check = & $nrfutil toolchain-manager launch --ncs-version $NcsVersion -- python $imgtool verify -k $key $app 2>&1
if (-not ($check -match "correctly validated")) { Fail "The application isn't signed with your key:`n$($check -join "`n")" }
$public = & $nrfutil toolchain-manager launch --ncs-version $NcsVersion -- python $imgtool getpub -k $key 2>&1
$bytes = { param($text) (($text | Select-String -AllMatches '0x[0-9a-fA-F]{2}').Matches.Value -join '').ToLower() }
$pubkeyFile = Get-ChildItem -Recurse (Split-Path -Parent $zephyr) -Filter autogen-pubkey.c -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $pubkeyFile) { Fail "The bootloader's key isn't in the build (autogen-pubkey.c): build again with scripts\build.ps1." }
if ((& $bytes $public) -ne (& $bytes (Get-Content $pubkeyFile.FullName))) { Fail "The bootloader in this build doesn't hold your key." }
$end = 0; $base = 0
foreach ($line in Get-Content $Hex) {
    $kind = [Convert]::ToInt32($line.Substring(7, 2), 16)
    if ($kind -eq 4) { $base = [Convert]::ToInt32($line.Substring(9, 4), 16) * 65536 }
    elseif ($kind -eq 0) {
        $last = $base + [Convert]::ToInt32($line.Substring(3, 4), 16) + [Convert]::ToInt32($line.Substring(1, 2), 16)
        if ($last -gt $end) { $end = $last }
    }
}
if ($end -gt $settingsStart) { Fail ("The image reaches 0x{0:x5}: it would erase the settings at 0x{1:x5}." -f $end, $settingsStart) }
Say ("Image OK: signed with your key, your key in the bootloader, writes 0x00000-0x{0:x5}, built {1}." -f $end, (Get-Item $Hex).LastWriteTime) "Green"

# The J-Link
if (-not $Snr) {
    $ids = @(nrfjprog --ids 2>$null | Where-Object { $_ -match '^\d+$' })
    if ($ids.Count -ne 1) { Fail "Found $($ids.Count) J-Links: give one with -Snr <serial> ($($ids -join ', '))." }
    $Snr = $ids[0]
}

function Read-Words($address, $count) {
    $line = nrfjprog -f NRF52 --snr $Snr --memrd $address --w 32 --n ($count * 4) 2>$null | Select-String '^0x'
    if (-not $line) { return $null }
    return ("$line" -split '\s+')[1..$count]
}

$done = @()
while ($true) {
    Say ""
    $answer = Read-Host "Connect a board (Debug out to its Tag-Connect, the board powered), then Enter (q to quit)"
    if ($answer -match '^[qQ]') { break }
    $id = Read-Words 0x10000060 1
    if (-not $id) { Say "No answer from a chip: reseat the Tag-Connect and check the board is powered." "Yellow"; continue }
    $device = $id[0].ToLower()
    $header = Read-Words 0xC000 1
    $settings = Read-Words $settingsStart 1
    Say "Board ha-coap-$device"
    Say ("  bootloader and application: {0}" -f $(if ($header -and $header[0] -eq '96F3B83D') { 'present' } else { 'none (a new or erased chip)' }))
    Say ("  settings (its network): {0}" -f $(if ($settings -and $settings[0] -ne 'FFFFFFFF') { 'kept' } else { 'none: it will need a joining window' }))
    if ($done -contains $device) { Say "  (already flashed in this run)" "Yellow" }
    Say "  The dev kit's own chip answers when it doesn't see a board: check this is the ID you expect." "DarkGray"
    $go = Read-Host "Flash ha-coap-$device with your key? (y/N)"
    if ($go -notmatch '^[yY]') { Say "Skipped."; continue }
    # The same chip still there, just before writing
    $again = Read-Words 0x10000060 1
    if (-not $again -or $again[0].ToLower() -ne $device) { Say "The chip changed or stopped answering: not flashed." "Red"; continue }
    $out = nrfjprog -f NRF52 --snr $Snr --program $Hex --sectorerase --verify 2>&1
    if ($LASTEXITCODE -ne 0) { Say "Flashing failed:`n$(($out | Where-Object { $_ -notmatch 'SeggerBackend' }) -join "`n")" "Red"; continue }
    nrfjprog -f NRF52 --snr $Snr --reset 2>$null | Out-Null
    $done += $device
    Say "ha-coap-$device flashed, verified and restarted: it rejoins by itself in a minute or so." "Green"
}
if ($done.Count) { Say "`nFlashed: $(($done | ForEach-Object { "ha-coap-$_" }) -join ', ')" "Green" }
