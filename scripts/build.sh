#!/usr/bin/env bash
# Builds the firmware with the nRF Connect SDK toolchain, or the native Zephyr SDK on
# Linux aarch64 (run scripts/setup.sh once first).
#
# Usage: scripts/build.sh [variant] [extra CMake arguments...]
#
# Variants:
#   battery       Production firmware: sleepy end device, updates over USB and over Thread.
#                 Output in application/build (where the update scripts look). Default.
#   usb-logging   Adds the console and logs on a second USB serial port.
#   rtt-logging   The logs (OpenThread's too) over SEGGER RTT, read through the SWD connector.
#   uart-console  Adds the console and logs on the J4 UART.
#   debug         Adds asserts, -Og and thread info, for a debugger.
# Other variants are built in application/build_<variant>. Every build starts from a clean
# build directory, so stale settings never carry over.
#
# Example: scripts/build.sh battery -DCONFIG_HACOAP_SENSOR_SAMPLE_PERIOD_S=900

set -euo pipefail

NCS_VERSION="${NCS_VERSION:-v2.4.3}"
ZEPHYR_SDK_VERSION="${ZEPHYR_SDK_VERSION:-0.16.1}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VARIANT="${1:-battery}"
shift || true

case "$VARIANT" in
    battery)
        VARIANT_ARGS=()
        ;;
    usb-logging)
        VARIANT_ARGS=("-DEXTRA_CONF_FILE=overlay-logging.conf;overlay-usb.conf" "-DEXTRA_DTC_OVERLAY_FILE=boards/usb-console.overlay")
        ;;
    rtt-logging)
        VARIANT_ARGS=("-DEXTRA_CONF_FILE=overlay-logging.conf;overlay-rtt.conf")
        ;;
    uart-console)
        VARIANT_ARGS=("-DEXTRA_CONF_FILE=overlay-uart.conf;overlay-logging.conf" "-DEXTRA_DTC_OVERLAY_FILE=boards/uart.overlay")
        ;;
    debug)
        VARIANT_ARGS=("-DEXTRA_CONF_FILE=overlay-debug.conf")
        ;;
    *)
        echo "Unknown variant '$VARIANT' (battery, usb-logging, rtt-logging, uart-console or debug)" >&2
        exit 1
        ;;
esac

if [ "$VARIANT" = "battery" ]; then
    BUILD_DIR="application/build"
else
    BUILD_DIR="application/build_${VARIANT//-/_}"
fi

if [ "$(uname -s)-$(uname -m)" = "Linux-aarch64" ]; then
    VENV="$REPO/.venv"
    ZEPHYR_SDK="${ZEPHYR_SDK_INSTALL_DIR:-$REPO/external/zephyr-sdk-$ZEPHYR_SDK_VERSION}"
    HOSTTOOLS_BIN="$ZEPHYR_SDK/sysroots/aarch64-pokysdk-linux/usr/bin"
    if [ ! -x "$VENV/bin/west" ] || [ ! -x "$ZEPHYR_SDK/arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc" ] || [ ! -d "$REPO/external/zephyr" ]; then
        echo "ARM64 build environment not set up (.venv, $ZEPHYR_SDK or external/zephyr missing). Run scripts/setup.sh first." >&2
        exit 1
    fi
    if [ ! -x "$HOSTTOOLS_BIN/dtc" ] && ! command -v dtc > /dev/null; then
        echo "dtc not found (neither in $HOSTTOOLS_BIN nor on PATH). Run scripts/setup.sh first." >&2
        exit 1
    fi
    run_west() {
        (
            cd "$REPO"
            if [ -d "$HOSTTOOLS_BIN" ]; then
                export PATH="$VENV/bin:$HOSTTOOLS_BIN:$PATH"
            else
                export PATH="$VENV/bin:$PATH"
            fi
            export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
            export ZEPHYR_SDK_INSTALL_DIR="$ZEPHYR_SDK"
            export ZEPHYR_BASE="$REPO/external/zephyr"
            west "$@"
        )
    }
else
    if command -v nrfutil > /dev/null; then
        NRFUTIL="$(command -v nrfutil)"
    elif [ -x "$HOME/.local/bin/nrfutil" ]; then
        NRFUTIL="$HOME/.local/bin/nrfutil"
    else
        echo "nrfutil not found. Run scripts/setup.sh first." >&2
        exit 1
    fi
    run_west() {
        "$NRFUTIL" toolchain-manager launch --ncs-version "$NCS_VERSION" --chdir "$REPO" -- west "$@"
    }
fi

# Reproducible: the compiler's __DATE__ and __TIME__ (in OpenThread's version string) are the
# firmware's last commit's, not the clock's, so the same sources and settings always make the
# same image. The firmware's own last commit (as in application/CMakeLists.txt, FIRMWARE_PATHS):
# a commit to the fleet manager alone doesn't change the image.
FIRMWARE_PATHS=(application ":(exclude)application/tests" scripts/build.sh scripts/build.ps1)
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    if SOURCE_DATE_EPOCH="$(git -C "$REPO" log -1 --format=%ct -- "${FIRMWARE_PATHS[@]}" 2>/dev/null)" && [ -n "$SOURCE_DATE_EPOCH" ]; then
        export SOURCE_DATE_EPOCH
    else
        unset SOURCE_DATE_EPOCH
    fi
fi

run_west build -p always -d "$BUILD_DIR" application -- ${VARIANT_ARGS[@]+"${VARIANT_ARGS[@]}"} "$@"

echo
# MCUboot (swap using move) starts an image only if the slot keeps a free sector and its status
# area at the end: a bigger one is refused, and the board stays in the bootloader
SLOT=$((0x79000)); SPARE=$((0x2000))
IMAGE=$(wc -c < "$REPO/$BUILD_DIR/zephyr/app_update.bin")
if [ "$IMAGE" -gt $((SLOT - SPARE)) ]; then
    echo "The image is too big for MCUboot: $IMAGE bytes, at most $((SLOT - SPARE)) (the slot less a sector and the swap status). A board wouldn't start it. Turn something off (asserts, logs)." >&2
    exit 1
fi
echo "Firmware update image: $BUILD_DIR/zephyr/app_update.bin"
echo "Full image for SWD:    $BUILD_DIR/zephyr/merged.hex"
