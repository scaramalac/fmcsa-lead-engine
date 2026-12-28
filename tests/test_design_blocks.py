from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "design_blocks.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def test_design_blocks_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderDesignBlocksPalette(container, input)" in SRC
    assert "global.renderDesignBlocksPalette = renderDesignBlocksPalette" in SRC
    assert "module.exports = api" in SRC


def test_design_blocks_has_required_block_types_and_tokens():
    for label in ["Header", "CTA button", "Divider", "Footer / compliance", "Bullet list"]:
        assert label in SRC
    for token in ["{{officer_first_name}}", "{{company_name}}", "{{sender_name}}", "{{sender_postal_address}}", "{{unsubscribe_url}}", "{{state}}", "{{power_units}}", "{{dot_number}}"]:
        assert token in SRC


def test_design_blocks_uses_safe_dom_and_no_network():
    assert "textContent" in SRC
    assert "innerHTML" not in SRC
    assert "outerHTML" not in SRC
    assert "insertAdjacentHTML" not in SRC
    assert "eval(" not in SRC
    forbidden = ["<img", "fetch(", "XMLHttpRequest", "new Image", "WebSocket", "src=", "href=", "<iframe"]
    for token in forbidden:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_design_blocks_accessibility_and_keyboard():
    assert "aria-pressed" in SRC
    assert "aria-live" in SRC
    assert "aria-label" in SRC
    assert "createElement('button')" in SRC
    assert "addEventListener('click'" in SRC
    assert "addEventListener('keydown'" in SRC
    assert "Enter" in SRC
    assert "preventDefault()" in SRC
    assert "focus-visible" in SRC


def test_design_blocks_targets_parameterized_textarea():
    assert "target_id" in SRC
    assert "getElementById(targetId)" in SRC
    assert "selectionStart" in SRC
    assert "selectionEnd" in SRC
    assert "setSelectionRange" in SRC
    assert "dispatchEvent" in SRC
    assert "input" in SRC
    assert "getElementById('templateBody')" not in SRC


def test_design_blocks_dark_mode_variants_present():
    assert "html.dark .qwen030-root" in SRC
    assert "html.dark .qwen030-card" in SRC
    assert "html.dark .qwen030-card[aria-pressed=\"true\"]" in SRC
    assert "html.dark .qwen030-label" in SRC
    assert "html.dark .qwen030-desc" in SRC
    assert "html.dark .qwen030-status" in SRC


def test_design_blocks_scoped_styles_and_deterministic():
    assert "qwen030-" in SRC
    assert "qwen030-styles" in SRC
    assert "createElement('style')" in SRC
    assert "appendChild(style)" in SRC
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout("]:
        assert token not in SRC


def test_design_blocks_has_no_inline_handlers():
    for token in ["onclick=", "onchange=", "onload=", "onerror=", "onkeydown="]:
        assert token.lower() not in SRC.lower()