#!/usr/bin/env bash
# Prepares this repository for building on Linux and macOS (also used by CI).
#
# On Linux x86_64 and macOS:
#   1. Finds nrfutil, or downloads it to ~/.local/bin (Linux x86_64 only).
#   2. Installs the nrfutil toolchain-manager command and the nRF Connect SDK toolchain.
#   3. Fetches the pinned SDK (application/west.yml) into external/ with 'west update'.
#
# On Linux aarch64 (where Nordic does not publish nrfutil toolchain-manager bundles):
#   1. Creates a Python 3.8-3.11 virtual environment in .venv/ with west, cmake<4 and ninja.
#   2. Installs the ARM64 Zephyr SDK (arm-zephyr-eabi + host tools) into external/.
#   3. Fetches the pinned SDK into external/ and installs its Python build requirements.
#
# Safe to run again, for example after the SDK pin in application/west.yml changes.
# Usage: scripts/setup.sh            (NCS_VERSION=v2.4.3, ZEPHYR_SDK_VERSION=0.16.1 by default)

set -euo pipefail

NCS_VERSION="${NCS_VERSION:-v2.4.3}"
ZEPHYR_SDK_VERSION="${ZEPHYR_SDK_VERSION:-0.16.1}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NRFUTIL_URL="https://files.nordicsemi.com/ui/api/v1/download?repoKey=swtools&path=external/nrfutil/executables/x86_64-unknown-linux-gnu/nrfutil&isNativeBrowsing=false"
NRFUTIL_LOCAL="$HOME/.local/bin/nrfutil"
TMP_DIR=""

cleanup_tmp() {
    if [ -n "${TMP_DIR:-}" ]; then
        rm -rf "$TMP_DIR"
    fi
}

setup_linux_aarch64() {
    local venv="$REPO/.venv"
    local sdk="${ZEPHYR_SDK_INSTALL_DIR:-$REPO/external/zephyr-sdk-$ZEPHYR_SDK_VERSION}"
    local sdk_parent hosttools_bin sdk_url cmd py candidate archive
    sdk_parent="$(dirname "$sdk")"
    hosttools_bin="$sdk/sysroots/aarch64-pokysdk-linux/usr/bin"
    sdk_url="https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v${ZEPHYR_SDK_VERSION}"

    for cmd in curl tar xz; do
        if ! command -v "$cmd" > /dev/null; then
            echo "'$cmd' is required on Linux aarch64. Install it and run this again." >&2
            exit 1
        fi
    done

    pip_install() {
        if command -v uv > /dev/null; then
            uv pip install --python "$venv/bin/python" "$@"
        elif "$venv/bin/python" -m pip --version > /dev/null 2>&1; then
            "$venv/bin/python" -m pip install "$@"
        else
            echo "Neither 'uv' nor pip in $venv is available. Install uv or recreate $venv with pip." >&2
            exit 1
        fi
    }

    ensure_tmp() {
        if [ -z "$TMP_DIR" ]; then
            mkdir -p "$sdk_parent"
            TMP_DIR="$(mktemp -d "$sdk_parent/.zephyr-sdk-tmp.XXXXXX")"
            trap cleanup_tmp EXIT
        fi
    }

    # 1. Python virtual environment (NCS v2.4.3 / Zephyr v3.3.99 expects Python 3.8-3.11)
    if [ -x "$venv/bin/python" ]; then
        echo "==> Python virtual environment already exists: $venv"
    elif command -v uv > /dev/null; then
        echo "==> Creating Python 3.11 virtual environment in $venv"
        uv venv --python 3.11 "$venv"
    else
        py=""
        for candidate in python3.11 python3.10 python3.9 python3.8 python3; do
            if command -v "$candidate" > /dev/null &&
               "$candidate" -c 'import sys; sys.exit(0 if (3, 8) <= sys.version_info < (3, 12) else 1)' > /dev/null 2>&1; then
                py="$(command -v "$candidate")"
                break
            fi
        done
        if [ -z "$py" ]; then
            echo "Python 3.8-3.11 or 'uv' is required on Linux aarch64 (nRF Connect SDK $NCS_VERSION)." >&2
            exit 1
        fi
        echo "==> Creating virtual environment in $venv with $py"
        "$py" -m venv "$venv"
    fi

    if [ ! -x "$venv/bin/west" ] || [ ! -x "$venv/bin/cmake" ] || [ ! -x "$venv/bin/ninja" ]; then
        echo "==> Installing west, cmake and ninja into $venv"
        pip_install west "cmake<4" ninja
    fi

    # 2. Zephyr SDK (arm-zephyr-eabi toolchain + host tools)
    if [ -f "$sdk/sdk_version" ]; then
        echo "==> Zephyr SDK $ZEPHYR_SDK_VERSION already installed in $sdk"
    else
        if [ -e "$sdk" ]; then
            echo "$sdk already exists without sdk_version; remove it and run this again." >&2
            exit 1
        fi
        echo "==> Downloading Zephyr SDK $ZEPHYR_SDK_VERSION minimal bundle (linux-aarch64)"
        ensure_tmp
        archive="$TMP_DIR/zephyr-sdk-${ZEPHYR_SDK_VERSION}_linux-aarch64_minimal.tar.xz"
        curl -fSL -o "$archive" "$sdk_url/zephyr-sdk-${ZEPHYR_SDK_VERSION}_linux-aarch64_minimal.tar.xz"
        mkdir -p "$TMP_DIR/sdk"
        tar -xJf "$archive" -C "$TMP_DIR/sdk"
        mv "$TMP_DIR/sdk/zephyr-sdk-${ZEPHYR_SDK_VERSION}" "$sdk"
        rm -f "$archive"
    fi

    if [ -x "$sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc" ]; then
        echo "==> arm-zephyr-eabi toolchain already installed"
    else
        echo "==> Downloading arm-zephyr-eabi toolchain (linux-aarch64)"
        ensure_tmp
        archive="$TMP_DIR/toolchain_linux-aarch64_arm-zephyr-eabi.tar.xz"
        curl -fSL -o "$archive" "$sdk_url/toolchain_linux-aarch64_arm-zephyr-eabi.tar.xz"
        mkdir -p "$TMP_DIR/tc"
        tar -xJf "$archive" -C "$TMP_DIR/tc"
        rm -rf "$sdk/arm-zephyr-eabi"
        mv "$TMP_DIR/tc/arm-zephyr-eabi" "$sdk/arm-zephyr-eabi"
        rm -f "$archive"
    fi

    if [ -x "$hosttools_bin/dtc" ]; then
        echo "==> Zephyr SDK host tools already installed"
    else
        echo "==> Installing Zephyr SDK host tools"
        set -- "$sdk"/zephyr-sdk-aarch64-hosttools-standalone-*.sh
        if [ ! -x "$1" ]; then
            echo "Host tools installer not found in $sdk" >&2
            exit 1
        fi
        "$1" -y -d "$sdk"
    fi

    # 3. SDK and Python build requirements (setuptools<81 keeps pkg_resources for older tools)
    echo "==> Fetching the SDK into external/ (west update)"
    (cd "$REPO" && "$venv/bin/west" update --narrow -o=--depth=1)

    echo "==> Installing SDK Python build requirements into $venv"
    pip_install \
        -r "$REPO/external/zephyr/scripts/requirements-base.txt" \
        -r "$REPO/external/nrf/scripts/requirements-build.txt" \
        -r "$REPO/external/bootloader/mcuboot/scripts/requirements.txt" \
        "setuptools<81"
}

if [ "$(uname -s)-$(uname -m)" = "Linux-aarch64" ]; then
    setup_linux_aarch64
else
    # 1. nrfutil
    if command -v nrfutil > /dev/null; then
        NRFUTIL="$(command -v nrfutil)"
    elif [ -x "$NRFUTIL_LOCAL" ]; then
        NRFUTIL="$NRFUTIL_LOCAL"
    elif [ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ]; then
        echo "==> Downloading nrfutil to $NRFUTIL_LOCAL"
        mkdir -p "$(dirname "$NRFUTIL_LOCAL")"
        curl -fsSL -o "$NRFUTIL_LOCAL" "$NRFUTIL_URL"
        chmod +x "$NRFUTIL_LOCAL"
        NRFUTIL="$NRFUTIL_LOCAL"
    else
        echo "nrfutil not found. Install it from https://www.nordicsemi.com/Products/Development-tools/nRF-Util and run this again." >&2
        exit 1
    fi
    echo "Using nrfutil: $NRFUTIL"

    # 2. Toolchain
    if ! "$NRFUTIL" list | grep -q toolchain-manager; then
        echo "==> Installing the nrfutil toolchain-manager command"
        "$NRFUTIL" install toolchain-manager
    fi
    if "$NRFUTIL" toolchain-manager list | grep -qF "$NCS_VERSION"; then
        echo "==> Toolchain $NCS_VERSION already installed"
    else
        echo "==> Installing the nRF Connect SDK $NCS_VERSION toolchain (large download)"
        "$NRFUTIL" toolchain-manager install --ncs-version "$NCS_VERSION"
    fi

    # 3. SDK
    echo "==> Fetching the SDK into external/ (west update)"
    "$NRFUTIL" toolchain-manager launch --ncs-version "$NCS_VERSION" --chdir "$REPO" -- west update --narrow -o=--depth=1
fi

echo
echo "Setup done."
if [ ! -e "$REPO/application/keys/mcuboot-signing-key.pem" ]; then
    echo "For boards you deploy, create your signing key (scripts/keygen.sh) and your PSKd"
    echo "(copy application/local.conf.example to application/local.conf). See the README."
fi
echo "Build the firmware with: scripts/build.sh"
