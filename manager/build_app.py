"""Packages the fleet manager into one executable for this OS, in manager/dist/.

    python build_app.py

Needs the packages in requirements-dev.txt. Then check it with: dist/hacoap-manager --self-test
"""

import os
import sys
from pathlib import Path

import PyInstaller.__main__
from PyInstaller.utils.hooks import collect_submodules

HERE = Path(__file__).resolve().parent

# The MCP SDK (/mcp, loaded at its first request), without its command-line tool (mcp.cli), which
# stops the collection when typer isn't installed (it's mcp[cli]'s, not ours)
MCP_MODULES = collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"))

PyInstaller.__main__.run([
    str(HERE / "run_manager.py"),
    "--name", "hacoap-manager",
    "--onefile",
    "--console",  # the window shows the address, and closing it stops the app
    "--noconfirm",
    "--clean",
    "--distpath", str(HERE / "dist"),
    "--workpath", str(HERE / "build"),
    "--specpath", str(HERE / "build"),
    "--add-data", f"{HERE / 'hacoap_manager' / 'static'}{os.pathsep}hacoap_manager/static",
    # The ha-coap logo; PyInstaller turns the PNG into Windows' .ico and macOS' .icns (with Pillow)
    "--icon", str(HERE / "packaging" / "app-icon.png"),
    "--collect-submodules", "uvicorn",
    "--collect-submodules", "websockets",
    "--collect-submodules", "smpclient",
    "--collect-submodules", "smp",
    "--collect-submodules", "anthropic",  # imported when the assistant first asks Claude
    "--collect-submodules", "mcp_types",
    "--exclude-module", "mcp.cli",
    *[arg for name in MCP_MODULES for arg in ("--hidden-import", name)],
])
print(f"Built {HERE / 'dist' / ('hacoap-manager.exe' if sys.platform == 'win32' else 'hacoap-manager')}")
