import shutil
import subprocess
from pathlib import Path

import pytest

MODULES = sorted((Path(__file__).resolve().parents[1] / "hacoap_manager" / "static" / "js").glob("*.js"))


@pytest.mark.parametrize("module", MODULES, ids=[m.name for m in MODULES])
def test_page_modules_parse(module, tmp_path):
    """A syntax error in a page module would leave the page blank. Checked with Node.js (CI has it),
    as an ES module; skipped where it isn't installed (the browser test still loads them all)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js isn't installed")
    copy = tmp_path / (module.stem + ".mjs")  # .mjs: Node reads it as a module, with import and export
    copy.write_text(module.read_text(encoding="utf-8"), encoding="utf-8")
    result = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_every_import_exists():
    """Each module imports names the other module exports (a typo would only show in the browser)."""
    import re
    exported = {}
    for module in MODULES:
        text = module.read_text(encoding="utf-8")
        exported[module.name] = set(re.findall(r"^export (?:async function|function|const|let|class) (\w+)", text, re.M))
    for module in MODULES:
        for names, source in re.findall(r"^import \{ ([^}]+) \} from '\./([\w.]+)';", module.read_text(encoding="utf-8"), re.M):
            for name in (n.strip() for n in names.split(",")):
                assert name in exported[source], f"{module.name} imports {name}, which {source} doesn't export"


def test_page_ids_are_unique():
    """Two elements with one ID: the script finds the wrong one (it once wiped a Settings card)."""
    import re
    page = (Path(__file__).resolve().parents[1] / "hacoap_manager" / "static" / "index.html").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert not {i for i in ids if ids.count(i) > 1}


def test_no_browser_dialogs():
    """Questions use the app's own dialogs (js/dialog.js), not the browser's confirm() and prompt(), which
    look out of place, can't say what their button does, and are blocked in some embedded views."""
    import re
    for module in MODULES:
        if module.name == "dialog.js":
            continue
        found = re.findall(r".*(?<![\w.])(?:confirm|prompt|alert)\(.*", module.read_text(encoding="utf-8"))
        assert not found, f"{module.name}: {found}"


def test_the_claude_setup_files_are_plain():
    """The setup files for Claude Code (js/mcpsetup.js) are read by cmd and Windows PowerShell 5.1 in the
    system's code page: ASCII only. And nothing in them may end the JS template early or be filled in by it."""
    import re
    source = (Path(__file__).resolve().parents[1] / "hacoap_manager" / "static" / "js" / "mcpsetup.js").read_text(encoding="utf-8")
    templates = re.findall(r"String\.raw`(.*?)`;", source, re.S)
    assert len(templates) == 2
    for template in templates:
        assert template.isascii(), [line for line in template.splitlines() if not line.isascii()]
        assert "${" not in template
        assert all(f"__{name}__" in template for name in ("URL", "KEY", "INITIALIZE"))
