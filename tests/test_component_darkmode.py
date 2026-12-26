from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def read_src(name: str) -> str:
    return (ROOT / "static" / name).read_text(encoding="utf-8")


def dark_rule_for_selector(src: str, selector: str) -> bool:
    return f"html.dark {selector}{{" in src.replace(" ", "") or f"html.dark {selector}" in src


def test_components_use_app_dark_mode_mechanism():
    app_css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    assert "html.dark" in app_css
    for name in ("mobile_preview.js", "audience_filter_panel.js"):
        src = read_src(name)
        assert "html.dark .qwen" in src


def test_mobile_preview_has_dark_variants_for_key_surfaces():
    src = read_src("mobile_preview.js")
    for selector in [
        ".qwen010-root",
        ".qwen010-toolbar-label",
        ".qwen010-width-btn",
        ".qwen010-width-btn[aria-pressed=\"true\"]",
        ".qwen010-status",
        ".qwen010-frame",
        ".qwen010-notice",
        ".qwen010-subject-label",
        ".qwen010-subject",
        ".qwen010-body",
        ".qwen010-unsub-wrap",
        ".qwen010-unsub",
    ]:
        assert f"html.dark {selector}" in src, selector


def test_audience_filter_panel_has_dark_variants_for_key_surfaces():
    src = read_src("audience_filter_panel.js")
    for selector in [
        ".qwen013-root",
        ".qwen013-group",
        ".qwen013-title",
        ".qwen013-help",
        ".qwen013-tag",
        ".qwen013-tag[aria-pressed=\"true\"]",
        ".qwen013-tag[aria-disabled=\"true\"]",
        ".qwen013-empty",
        ".qwen013-status",
    ]:
        assert f"html.dark {selector}" in src, selector


def _light_rules_with_white_background(src: str):
    # parse single-quoted CSS rule strings from the injected style array
    rules = re.findall(r"'(\.qwen[^']+)'", src)
    white_rules = []
    for rule in rules:
        if rule.startswith("html.dark "):
            continue
        compact = rule.replace(" ", "").lower()
        if "background:#fff" in compact or "background:#ffffff" in compact:
            m = re.match(r"([^{]+)\{", rule)
            if m:
                white_rules.append(m.group(1).strip())
    return white_rules


def test_no_hardcoded_white_background_lacks_dark_counterpart():
    for name in ("mobile_preview.js", "audience_filter_panel.js"):
        src = read_src(name)
        white_selectors = _light_rules_with_white_background(src)
        assert white_selectors, f"expected white-background rules in {name}"
        for selector in white_selectors:
            assert f"html.dark {selector}" in src, f"{name} missing dark counterpart for {selector}"