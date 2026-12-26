from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "mobile_preview.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def test_mobile_preview_file_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderTemplateMobilePreview(container, input)" in SRC
    assert "global.renderTemplateMobilePreview = renderTemplateMobilePreview" in SRC
    assert "module.exports = api" in SRC


def test_mobile_preview_uses_safe_dom_api_no_innerhtml():
    assert "textContent" in SRC
    assert "innerHTML" not in SRC
    assert "outerHTML" not in SRC
    assert "insertAdjacentHTML" not in SRC
    assert "document.write" not in SRC
    assert "eval(" not in SRC
    assert "Function(" not in SRC


def test_mobile_preview_has_no_remote_or_network_patterns():
    forbidden = ["<img", "fetch(", "XMLHttpRequest", "new Image", "WebSocket", "src=", "href="]
    for token in forbidden:
        assert token not in SRC, token
    assert "://" not in SRC
    assert "url(" not in SRC.lower()


def test_mobile_preview_has_required_accessibility_hooks():
    assert 'aria-pressed' in SRC
    assert 'aria-live' in SRC
    assert 'polite' in SRC
    assert 'aria-disabled' in SRC
    assert 'role="status"' in SRC or "setAttribute('role', 'status')" in SRC


def test_mobile_preview_supports_required_widths_and_frame_limit():
    for width in ("320", "390", "768"):
        assert width in SRC
    assert "WIDTHS" in SRC
    assert "PHONE_MAX_WIDTH" in SRC
    src_low = SRC.lower()
    assert "viewport" in src_low and "padding" in src_low
    assert "viewport_padding" in src_low
    assert "frame.style.width" in SRC
    assert "overflow:hidden" in SRC.replace(" ", "")
    assert "overflow-wrap:anywhere" in SRC.replace(" ", "")


def test_mobile_preview_has_missing_personalization_notice_and_placeholder_handling():
    assert "Missing personalization: " in SRC
    assert "company_name" in SRC
    assert "missing_fields" in SRC
    assert "PLACEHOLDER_RE" in SRC
    assert "[missing:" in SRC
    assert "LEFTOVER_RE" in SRC


def test_mobile_preview_unsubscribe_is_inert_span():
    assert "inert preview link" in SRC
    assert "createElement('span')" in SRC
    assert "setAttribute('aria-disabled', 'true')" in SRC
    assert "createElement('a')" not in SRC


def test_mobile_preview_styles_are_scoped_and_self_injected():
    assert "qwen010-" in SRC
    assert "qwen010-styles" in SRC
    assert "createElement('style')" in SRC
    assert "appendChild(style)" in SRC
    assert "addEventListener('click'" in SRC
    assert "addEventListener('resize'" in SRC


def test_mobile_preview_has_no_inline_event_handler_attributes():
    for token in ["onclick=", "onchange=", "onload=", "onerror=", "onmouseover="]:
        assert token.lower() not in SRC.lower()


def test_mobile_preview_avoids_time_and_randomness():
    for token in ["Date(", "Math.random", "setInterval(", "setTimeout("]:
        assert token not in SRC