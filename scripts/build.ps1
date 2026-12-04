<#
.SYNOPSIS
    Builds the firmware with the nRF Connect SDK toolchain (run scripts\setup.ps1 once first).

.DESCRIPTION
    Variants:
      battery       Production firmware: sleepy end device, updates over USB and over Thread.
                    Output in application\build (where the update scripts look).
      usb-logging   Adds the console and logs on a second USB serial port.
      rtt-logging   The logs (OpenThread's too) over SEGGER RTT, read through the SWD connector:
                    for a board whose USB doesn't work.
      uart-console  Adds the console and logs on the J4 UART.
      debug         Adds asserts, -Og and thread info, for a debugger.
    Other variants are built in application\build_<variant>. Every build starts from a clean
    build directory, so stale settings never carry over. Extra arguments are passed to CMake
    (quote any that contain a dot or a semicolon).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build.ps1
    powershell -ExecutionPolicy Bypass -File scripts\build.ps1 usb-logging
    powershell -ExecutionPolicy Bypass -File scripts\build.ps1 battery -DCONFIG_HACOAP_SENSOR_SAMPLE_PERIOD_S=900
#>
param(
    [ValidateSet("battery", "usb-logging", "rtt-logging", "uart-console", "debug")]
    [string]$Variant = "battery",
    [string]$NcsVersion = "v2.4.3",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CMakeArgs = @()
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

$variants = @{
    "battery"      = @()
    "usb-logging"  = @("-DEXTRA_CONF_FILE=overlay-logging.conf;overlay-usb.conf", "-DEXTRA_DTC_OVERLAY_FILE=boards/usb-console.overlay")
    "rtt-logging"  = @("-DEXTRA_CONF_FILE=overlay-logging.conf;overlay-rtt.conf")
    "uart-console" = @("-DEXTRA_CONF_FILE=overlay-uart.conf;overlay-logging.conf", "-DEXTRA_DTC_OVERLAY_FILE=boards/uart.overlay")
    "debug"        = @("-DEXTRA_CONF_FILE=overlay-debug.conf")
}
$buildDir = if ($Variant -eq "battery") { "application/build" } else { "application/build_" + $Variant.Replace("-", "_") }

$nrfutil = (Get-Command nrfutil -ErrorAction SilentlyContinue).Source
if (-not $nrfutil) {
    $nrfutil = Join-Path $env:LOCALAPPDATA "Programs\nrfutil\nrfutil.exe"
}
if (-not (Test-Path $nrfutil)) {
    throw "nrfutil not found. Run scripts\setup.ps1 first."
}

# Reproducible: the compiler's __DATE__ and __TIME__ (in OpenThread's version string) are the
# firmware's last commit's, not the clock's, so the same sources and settings always make the
# same image. The firmware's own last commit (as in application/CMakeLists.txt, FIRMWARE_PATHS):
# a commit to the fleet manager alone doesn't change the image.
$firmwarePaths = @("application", ":(exclude)application/tests", "scripts/build.sh", "scripts/build.ps1")
if (-not $env:SOURCE_DATE_EPOCH) {
    $commitTime = git -C $repo log -1 --format=%ct -- @firmwarePaths 2>$null
    if ($LASTEXITCODE -eq 0 -and $commitTime) { $env:SOURCE_DATE_EPOCH = $commitTime.Trim() }
}

$westArgs = @("build", "-p", "always", "-d", $buildDir, "application", "--") + $variants[$Variant] + $CMakeArgs
& $nrfutil toolchain-manager launch --ncs-version $NcsVersion --chdir $repo -- west @westArgs
if ($LASTEXITCODE -ne 0) {
    throw "Build failed (exit code $LASTEXITCODE)"
}

# MCUboot (swap using move) starts an image only if the slot keeps a free sector and its status
# area at the end: a bigger one is refused, and the board stays in the bootloader
$slot = 0x79000; $spare = 0x1000 + 0x1000
$image = (Get-Item (Join-Path $repo "$buildDir/zephyr/app_update.bin")).Length
if ($image -gt $slot - $spare) {
    throw (("The image is too big for MCUboot: {0} bytes, at most {1} (the slot, 0x{2:x}, less a sector and the swap status). " +
            "A board wouldn't start it. Turn something off (asserts, logs).") -f $image, ($slot - $spare), $slot)
}

Write-Host ""
Write-Host "Firmware update image: $buildDir/zephyr/app_update.bin"
Write-Host "Full image for SWD:    $buildDir/zephyr/merged.hex"
