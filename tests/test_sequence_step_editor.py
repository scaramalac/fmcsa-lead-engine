from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "sequence_step_editor.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def test_sequence_step_editor_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderSequenceStepEditor(container, input)" in SRC
    assert "global.renderSequenceStepEditor = renderSequenceStepEditor" in SRC
    assert "module.exports = api" in SRC


def test_sequence_step_editor_has_required_controls_and_getsteps():
    for token in ["Add step", "Remove", "Up", "Down", "getSteps", "delay_days", "template_name"]:
        assert token in SRC
    assert "step" in SRC.lower()
    assert "moveStep" in SRC
    assert "removeStep" in SRC
    assert "addStep" in SRC


def test_sequence_step_editor_uses_safe_dom_and_no_network():
    assert "textContent" in SRC
    assert "innerHTML" not in SRC
    assert "outerHTML" not in SRC
    assert "insertAdjacentHTML" not in SRC
    assert "eval(" not in SRC
    for token in ["fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<img", "src=", "href="]:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_sequence_step_editor_accessibility_and_keyboard():
    assert "aria-label" in SRC
    assert "aria-live" in SRC
    assert "polite" in SRC
    assert "createElement('button')" in SRC
    assert "type = 'button'" in SRC or "type','button'" in SRC
    assert "focus-visible" in SRC
    assert "min-height:30px" in SRC.replace(" ", "")
    assert "min-width:44px" in SRC.replace(" ", "")


def test_sequence_step_editor_announces_reorder_and_remove():
    assert "moved up" in SRC or "moved ' + (direction < 0 ? 'up' : 'down')" in SRC
    assert "moved down" in SRC or "moved ' + (direction < 0 ? 'up' : 'down')" in SRC
    assert "removed" in SRC
    assert "announce(" in SRC
    assert "status.textContent" in SRC


def test_sequence_step_editor_dark_mode_variants_present():
    assert "html.dark .qwen033-root" in SRC
    assert "html.dark .qwen033-step" in SRC
    assert "html.dark .qwen033-input" in SRC
    assert "html.dark .qwen033-btn" in SRC
    assert "html.dark .qwen033-status" in SRC


def test_sequence_step_editor_scoped_and_deterministic():
    assert "qwen033-" in SRC
    assert "qwen033-styles" in SRC
    assert "createElement('style')" in SRC
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout("]:
        assert token not in SRC
    for token in ["onclick=", "onchange=", "onkeydown="]:
        assert token.lower() not in SRC.lower()