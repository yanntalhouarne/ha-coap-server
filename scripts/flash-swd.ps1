<#
.SYNOPSIS
    Flashes boards over SWD, one after the other, with a J-Link (an nRF52840 DK's Debug out), hands-free.

.DESCRIPTION
    First it checks the image: the application signed with your key
    (application\keys\mcuboot-signing-key.pem), the bootloader holding your public key, and nothing
    written over the settings (0xFE000). Then, for each board:

      1. It waits for a board on the connector (no key to press): hold the Tag-Connect on it.
      2. It shows the board (ha-coap-<chip ID>, its name with -NamesFrom) and what its flash holds.
      3. y flashes it (n skips it); with -NoConfirm, a board of your fleet is flashed at once.
      4. While it erases, writes and verifies: a progress bar. Keep holding the connector.
      5. A beep: done, release it. If the connector slipped, a low beep: r tries again.
      6. Release the connector and press a key: it waits for the next board. q quits.

    Only the sectors the image covers are erased: the board keeps its settings (its Thread network,
    its board settings), so it rejoins by itself. A board left half-written (the connector removed
    while it wrote) doesn't start: flash it again.

    Build the image first: scripts\build.ps1 battery (with your key in application\keys).
    Needs nrfjprog (nRF Command Line Tools) and nrfutil with the toolchain (scripts\setup.ps1).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\flash-swd.ps1
    powershell -ExecutionPolicy Bypass -File scripts\flash-swd.ps1 -NamesFrom hacoap
    powershell -ExecutionPolicy Bypass -File scripts\flash-swd.ps1 -NamesFrom hacoap -NoConfirm
#>
param(
    [string]$Hex = "",          # default: application\build\zephyr\merged.hex
    [string]$Snr = "",          # the J-Link's serial number; default: the only one plugged in
    [string]$NamesFrom = "",    # an SSH host running the fleet manager: the boards' names, and which are yours
    [switch]$NoConfirm,         # flash a board of the fleet as soon as it's on the connector (needs -NamesFrom)
    [int]$ClockKHz = 1000,      # the SWD clock: slower is surer through a hand-held Tag-Connect (the default
                                # lost the probe after erasing, on ha-coap-9)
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

function Say($text, $color = "Gray") { Write-Host $text -ForegroundColor $color }
function Fail($text) { Say $text "Red"; exit 1 }
function Beep($high) { try { if ($high) { [console]::Beep(1200, 150); [console]::Beep(1600, 250) } else { [console]::Beep(300, 600) } } catch { } }

if (-not (Get-Command nrfjprog -ErrorAction SilentlyContinue)) { Fail "nrfjprog not found: install the nRF Command Line Tools." }
foreach ($file in $Hex, $app, $key) { if (-not (Test-Path $file)) { Fail "Missing: $file" } }
if ($NoConfirm -and -not $NamesFrom) { Fail "-NoConfirm needs -NamesFrom: only boards of your fleet are flashed without asking." }

# nrfjprog through cmd, so its stderr is plain text, without the J-Link library's noise
function Nrf([string]$arguments) {
    $out = cmd /c "nrfjprog $arguments 2>&1"
    $code = $LASTEXITCODE
    return @{ code = $code; lines = @($out | Where-Object { $_ -and $_ -notmatch 'SeggerBackend|JLinkARM\.dll|^\s*$' }) }
}

# ------------------------------------------------------------------ the image

$nrfutil = (Get-Command nrfutil -ErrorAction SilentlyContinue).Source
if (-not $nrfutil) { $nrfutil = Join-Path $env:LOCALAPPDATA "Programs\nrfutil\nrfutil.exe" }
if (-not (Test-Path $nrfutil)) { Fail "nrfutil not found: run scripts\setup.ps1 first." }
$imgtool = Join-Path $repo "external\bootloader\mcuboot\scripts\imgtool.py"
Say "Checking the image..."
$check = & $nrfutil toolchain-manager launch --ncs-version $NcsVersion -- python $imgtool verify -k $key $app 2>&1
if (-not ($check -match "correctly validated")) { Fail "The application isn't signed with your key:`n$($check -join "`n")" }
# The image's SHA-256 (what the board reports, and the library's name for it), and the build's commit
$digest = (($check | Select-String 'Image digest: ([0-9a-fA-F]{64})').Matches | Select-Object -First 1).Groups[1].Value.ToLower()
$versionHeader = Join-Path (Split-Path -Parent $zephyr) "include\version.h"
$commit = if (Test-Path $versionHeader) { ((Select-String -Path $versionHeader -Pattern 'GIT_COMMIT_HASH "([0-9a-f]+)"').Matches | Select-Object -First 1).Groups[1].Value } else { "" }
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

# ------------------------------------------------------------------ the J-Link, the fleet's names

if (-not $Snr) {
    $ids = @((Nrf "--ids").lines | Where-Object { $_ -match '^\d+$' })
    if ($ids.Count -ne 1) { Fail "Found $($ids.Count) J-Links: give one with -Snr <serial> ($($ids -join ', '))." }
    $Snr = $ids[0]
}
$names = @{}
if ($NamesFrom) {
    try {
        $devices = ssh $NamesFrom "curl -s 127.0.0.1:8710/api/devices" | ConvertFrom-Json
        foreach ($d in $devices) { $names[$d.device_id.ToLower()] = $(if ($d.plant) { $d.plant } else { $d.name }) }
        Say "Your fleet: $(($names.Values | Sort-Object) -join ', ')"
    } catch { Fail "Couldn't read the boards from $NamesFrom ($($_.Exception.Message))." }
    # The image in the fleet manager's library, so it knows which key the boards flashed with it take
    $library = ssh $NamesFrom "curl -s 127.0.0.1:8710/api/images" | ConvertFrom-Json
    if ($digest -and -not ($library | Where-Object { $_.hash -eq $digest })) {
        scp -q $app "${NamesFrom}:/tmp/flash-swd-image.bin"
        $notes = [uri]::EscapeDataString("Production (battery, your key), $commit, flashed over SWD from $env:COMPUTERNAME")
        $added = ssh $NamesFrom "curl -s -X POST -H 'X-HACoap: 1' -H 'Content-Type: application/octet-stream' --data-binary @/tmp/flash-swd-image.bin '127.0.0.1:8710/api/images?filename=app_update.bin&notes=$notes'; rm -f /tmp/flash-swd-image.bin"
        if ("$added" -match $digest) { Say "The image is now in the fleet manager's library." } else { Say "Couldn't add the image to the fleet manager's library: $added" "Yellow" }
    }
}

# Tells the fleet manager what a board now runs: its firmware and key badge before it can read the board
function Report-Flashed($device) {
    if (-not $NamesFrom -or -not $digest -or -not $names.ContainsKey($device)) { return }
    $json = @{ image_hash = $digest; git_commit = $commit; by = $env:COMPUTERNAME } | ConvertTo-Json -Compress
    $answer = $json | ssh $NamesFrom "curl -s -X POST -H 'X-HACoap: 1' -H 'Content-Type: application/json' --data-binary @- 127.0.0.1:8710/api/devices/$device/flashed"
    if ("$answer" -match '"boot_key"') { Say "  Recorded in the fleet manager (its key badge, its timeline)." "DarkGray" }
    else { Say "  Not recorded in the fleet manager: $answer" "Yellow" }
}

function Chip-Id() {
    $r = Nrf "-f NRF52 --snr $Snr --memrd 0x10000060 --w 32 --n 4"
    $line = $r.lines | Where-Object { $_ -match '^0x10000060' } | Select-Object -First 1
    if (-not $line) { return $null }
    return ($line -split '\s+')[1].ToLower()
}
function First-Word($address) {
    $r = Nrf "-f NRF52 --snr $Snr --memrd $address --w 32 --n 4"
    $line = $r.lines | Where-Object { $_ -match '^0x' } | Select-Object -First 1
    if (-not $line) { return $null }
    return ($line -split '\s+')[1]
}
function Quit-Pressed() {
    try { while ([console]::KeyAvailable) { if ([console]::ReadKey($true).Key -eq 'Q') { return $true } } }
    catch { }  # no console (input redirected): Ctrl+C then
    return $false
}

# ------------------------------------------------------------------ flashing one, with a progress bar

# nrfjprog's steps, and the share of the whole each one takes
$steps = @(@{ match = 'Erase file'; from = 0; to = 35; label = 'Erasing' },
           @{ match = 'Program file'; from = 35; to = 70; label = 'Writing' },
           @{ match = 'Verify file'; from = 70; to = 100; label = 'Verifying' })

function Flash-Board($device) {
    $log = [System.IO.Path]::GetTempFileName()
    $started = Get-Date
    $process = Start-Process -FilePath "cmd.exe" -ArgumentList "/c nrfjprog -f NRF52 --snr $Snr --clockspeed $ClockKHz --program `"$Hex`" --sectorerase --verify > `"$log`" 2>&1" `
        -NoNewWindow -PassThru
    $null = $process.Handle  # Windows PowerShell only keeps the exit code of a process whose handle was taken
    Say "  HOLD THE CONNECTOR: erasing, writing and verifying (about 45 s)..." "Yellow"
    while (-not $process.HasExited) {
        Start-Sleep -Milliseconds 250
        $text = Get-Content $log -Raw -ErrorAction SilentlyContinue
        $percent = 0; $label = 'Starting'
        if ($text) {
            foreach ($step in $steps) {
                $at = $text.LastIndexOf($step.match)
                if ($at -lt 0) { continue }
                # nrfjprog's own bar for the step: [ ######     ] (20 wide)
                $bar = [regex]::Matches($text.Substring([Math]::Max(0, $at - 60)), '\[ (#*) *\]') | Select-Object -Last 1
                $inside = if ($bar) { $bar.Groups[1].Value.Length / 20 } else { 0 }
                $percent = [int]($step.from + ($step.to - $step.from) * $inside)
                $label = $step.label
            }
        }
        $seconds = [int]((Get-Date) - $started).TotalSeconds
        Write-Progress -Activity "Flashing ha-coap-$device - hold the connector" -Status "$label ($seconds s)" -PercentComplete ([Math]::Min(99, $percent))
    }
    Write-Progress -Activity "Flashing ha-coap-$device" -Completed
    $process.WaitForExit()
    # nrfjprog's own word decides: it verified what it wrote (a passing J-Link timeout before that doesn't matter)
    $text = Get-Content $log -Raw -ErrorAction SilentlyContinue
    $ok = $text -match 'Verify successful'
    if (-not $ok) {
        $lines = @(Get-Content $log | ForEach-Object { ($_ -replace '^\s*\[ [# ]+\]\s*', '').Trim() } |
            Where-Object { $_ -and $_ -notmatch 'SeggerBackend|JLinkARM\.dll|^NOTE|^ERROR: (If|argument|log\.log)' })
        $errors = @($lines | Where-Object { $_ -match 'error|ERROR|failed|Failed' })
        $last = @($lines | Select-Object -Last 1)
        $why = (@($errors | Select-Object -Last 3) + $(if ($last -and $errors -notcontains $last[0]) { "last step: $($last[0])" })) -join ' / '
        if (-not $why) { $why = "nrfjprog stopped (exit code $($process.ExitCode)) without saying why" }
        Remove-Item $log -ErrorAction SilentlyContinue
        return $why
    }
    Remove-Item $log -ErrorAction SilentlyContinue
    Nrf "-f NRF52 --snr $Snr --reset" | Out-Null
    return $null
}

# ------------------------------------------------------------------ board after board

$done = @()
:boards while ($true) {
    Say ""
    Say "Waiting for a board: hold the Tag-Connect on it, the board powered (q quits)." "Cyan"
    $device = $null
    while (-not $device) {
        if (Quit-Pressed) { break boards }
        $device = Chip-Id
        if (-not $device) { Start-Sleep -Milliseconds 400 }
    }
    $name = if ($names.ContainsKey($device)) { $names[$device] } else { $null }
    $header = First-Word 0xC000
    # The settings are two 4 KB pages: either can hold them, the other erased
    $settingsKept = @((First-Word $settingsStart), (First-Word ($settingsStart + 0x1000))) | Where-Object { $_ -and $_ -ne 'FFFFFFFF' }
    Say ("Board ha-coap-{0}{1}" -f $device, $(if ($name) { " ($name)" } elseif ($names.Count) { "  NOT ONE OF YOUR BOARDS" } else { "" })) $(if ($name -or -not $names.Count) { "White" } else { "Yellow" })
    Say ("  bootloader and application: {0}" -f $(if ($header -eq '96F3B83D') { 'present' } else { 'none (a new, erased or half-written chip)' }))
    Say ("  settings (its network): {0}" -f $(if ($settingsKept) { 'kept' } else { 'none: it will need a joining window' }))
    if ($done -contains $device) { Say "  (already flashed in this run)" "Yellow" }
    if (-not $names.Count) { Say "  The dev kit's own chip answers when it doesn't see a board: check this is an ID you expect." "DarkGray" }

    $flash = $false
    if ($NoConfirm -and $name -and $done -notcontains $device) { $flash = $true }
    else {
        Say "  Flash it with your key? y = yes, n = no" "White"
        while ($true) {
            $k = [console]::ReadKey($true).Key
            if ($k -eq 'Y') { $flash = $true; break }
            if ($k -eq 'N' -or $k -eq 'Q') { break }
        }
    }
    if ($flash) {
        while ($true) {
            if ((Chip-Id) -ne $device) { $why = "the chip stopped answering, or changed" }
            else { $why = Flash-Board $device }
            if (-not $why) {
                $done += $device
                Beep $true
                Report-Flashed $device
                Say "  Done: ha-coap-$device flashed, verified and restarted. RELEASE THE CONNECTOR now (held on, its reads would trip its watchdog). It rejoins by itself in a minute or two." "Green"
                break
            }
            Beep $false
            Say "  Not flashed: $why" "Red"
            Say "  Hold the connector on it again, then r to retry, or s to skip (a half-written board doesn't start: retry it)." "Yellow"
            $k = $null
            while ($k -ne 'R' -and $k -ne 'S') { $k = [console]::ReadKey($true).Key }
            if ($k -eq 'S') { break }
        }
    } else { Say "  Skipped." }

    # Not watching for the board to be removed: each read over SWD stops its processor for a moment,
    # and a board read every 0.4 s right after it starts can't feed its watchdog (ha-coap-7 and -11
    # restarted by it). A key once it's off the connector instead.
    Say "Release the connector, then press a key for the next board (q quits)." "Cyan"
    try { if ([console]::ReadKey($true).Key -eq 'Q') { break boards } } catch { break boards }
}
Say ""
if ($done.Count) {
    Say "Flashed: $(($done | ForEach-Object { if ($names.ContainsKey($_)) { "$($names[$_]) (ha-coap-$_)" } else { "ha-coap-$_" } }) -join ', ')" "Green"
} else { Say "Nothing flashed." }
