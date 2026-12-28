from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "version_history.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def run_node(script: str):
    import json, subprocess
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError("node failed\nSTDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr)
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def test_version_history_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderVersionHistory(mount, input)" in SRC
    assert "global.renderVersionHistory = renderVersionHistory" in SRC
    assert "module.exports = api" in SRC
    assert "diffLines" in SRC
    assert "splitLines" in SRC


def test_version_history_safe_dom_no_network_no_rollback_execution():
    assert "innerHTML" not in SRC
    assert "textContent" in SRC
    for token in ["fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<img", "src=", "href="]:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()
    lowered = SRC.lower()
    assert "rollback" not in lowered.replace("on_rollback_compare", "")


def test_version_history_renders_required_fields_and_accessibility():
    for token in ["Version ", "created_at", "body_len", "Active", "Inactive", "Compare", "aria-label", "aria-live", "aria-pressed", "role", "listitem", "createElement('button')", "focus-visible", "min-height:30px"]:
        assert token in SRC
    assert "on_preview" in SRC
    assert "on_rollback_compare" in SRC
    assert "getSelectedVersions" in SRC


def test_version_history_diff_correctness_via_pure_functions():
    script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync('static/version_history.js', 'utf8');
const sandbox = { module: { exports: {} }, globalThis: {}, console, process };
sandbox.global = sandbox.globalThis; sandbox.window = sandbox.globalThis; sandbox.self = sandbox.globalThis;
vm.runInNewContext(src, sandbox);
const api = sandbox.module.exports;
const diff = api.diffLines('a\nb\nc', 'a\nc\nd');
const same = api.diffLines('same', 'same');
const empty = api.diffLines('', '');
const norm = api.normalizeVersions([{version:1,created_at:'2026-01-01T00:00:00Z',body_len:1,active:false,body:'x'},{version:2,created_at:'2026-01-02T00:00:00Z',body_len:2,active:true,body:'y'}]);
process.stdout.write(JSON.stringify({diff,same,empty,norm:norm.map(v=>({version:v.version,active:v.active,body_len:v.body_len,created_at:v.created_at}))}));
"""
    data = run_node(script)
    assert data["diff"] == [
        {"type": "same", "line": "a", "left_line": 1, "right_line": 1},
        {"type": "del", "line": "b", "left_line": 2, "right_line": None},
        {"type": "same", "line": "c", "left_line": 3, "right_line": 2},
        {"type": "add", "line": "d", "left_line": None, "right_line": 3},
    ]
    assert data["same"] == [{"type": "same", "line": "same", "left_line": 1, "right_line": 1}]
    assert data["empty"] == []
    assert data["norm"] == [
        {"version": 2, "active": True, "body_len": 2, "created_at": "2026-01-02T00:00:00Z"},
        {"version": 1, "active": False, "body_len": 1, "created_at": "2026-01-01T00:00:00Z"},
    ]


def test_version_history_dark_mode_and_scoping():
    assert "qwen038-" in SRC
    assert "qwen038-styles" in SRC
    assert "html.dark .qwen038-root" in SRC
    assert "html.dark .qwen038-row" in SRC
    assert "html.dark .qwen038-diff-wrap" in SRC
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout("]:
        assert token not in SRC