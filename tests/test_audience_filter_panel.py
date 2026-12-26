from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "audience_filter_panel.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def test_audience_filter_panel_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderAudienceFilterPanel(container, input)" in SRC
    assert "global.renderAudienceFilterPanel = renderAudienceFilterPanel" in SRC
    assert "module.exports = api" in SRC


def test_audience_filter_panel_uses_safe_dom_api_no_innerhtml():
    assert "textContent" in SRC
    assert "innerHTML" not in SRC
    assert "outerHTML" not in SRC
    assert "insertAdjacentHTML" not in SRC
    assert "document.write" not in SRC
    assert "eval(" not in SRC


def test_audience_filter_panel_has_no_network_or_images():
    forbidden = ["<img", "fetch(", "XMLHttpRequest", "new Image", "WebSocket", "src=", "href="]
    for token in forbidden:
        assert token not in SRC, token
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_audience_filter_panel_has_required_accessibility_hooks():
    assert "aria-pressed" in SRC
    assert "aria-disabled" in SRC
    assert "aria-live" in SRC
    assert "polite" in SRC
    assert "role', 'group'" in SRC or 'role="group"' in SRC
    assert "focus-visible" in SRC


def test_audience_filter_panel_mutual_exclusion_logic_present():
    assert "selected_include" in SRC
    assert "selected_exclude" in SRC
    assert "contains(selectedExclude" in SRC
    assert "contains(selectedInclude" in SRC
    assert "btn.disabled = iBlocked" in SRC or "disabled = iBlocked" in SRC
    assert "btn.disabled = eBlocked" in SRC or "disabled = eBlocked" in SRC


def test_audience_filter_panel_on_change_payload_normalized():
    assert "tags_include" in SRC
    assert "tags_exclude" in SRC
    assert "join(',')" in SRC
    assert "trim().toLowerCase()" in SRC
    assert "normalizeTags" in SRC
    assert "indexOf(tag) < 0" in SRC


def test_audience_filter_panel_styles_scoped_and_injected():
    assert "qwen013-" in SRC
    assert "qwen013-styles" in SRC
    assert "createElement('style')" in SRC
    assert "appendChild(style)" in SRC
    assert "addEventListener('click'" in SRC


def test_audience_filter_panel_has_no_inline_handlers_and_is_deterministic():
    for token in ["onclick=", "onchange=", "onload=", "onerror="]:
        assert token.lower() not in SRC.lower()
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout("]:
        assert token not in SRC


def test_audience_filter_panel_renders_two_groups_and_toggle_buttons():
    assert "Include tags" in SRC
    assert "Exclude tags" in SRC
    assert "createElement('button')" in SRC
    assert "btn.type = 'button'" in SRC or "type', 'button'" in SRC