"""Flatbed-only fit classification — operator directive Dec 31: all outreach leads
must carry a positive flatbed/step-deck signal. Anti-signals and ambiguous cargo
never qualify. Regression: Jefferson Logistics (cargo=General Freight only) was
classified qualified and emailed 5x despite zero flatbed evidence."""
import ingest


_CARGO_KEY = {
    "General Freight": "crgo_genfreight", "Household Goods": "crgo_household",
    "Metal Sheets": "crgo_metalsheet", "Building Materials": "crgo_bldgmat",
    "Beverages": "crgo_beverages", "Refrigerated Food": "crgo_coldfood",
}


def _row(name="", cargo=""):
    row = {"legal_name": name, "dba_name": "", "email_address": "x@example.com", "power_units": "1"}
    for label in [c.strip() for c in cargo.split("|") if c.strip()]:
        row[_CARGO_KEY[label]] = "X"
    return row


def test_jefferson_regression_general_freight_only_unclassified():
    tags, exc, fit = ingest.classify(_row("JEFFERSON LOGISTICS LLC", "General Freight"))
    assert fit == "unclassified"
    assert "cargo_power_only_or_dry_van" in tags  # signal still recorded, just not qualifying


def test_power_only_name_not_high_confidence():
    tags, exc, fit = ingest.classify(_row("POWER ONLY EXPRESS LLC", "General Freight"))
    assert fit == "unclassified"


def test_reefer_name_not_qualified():
    tags, exc, fit = ingest.classify(_row("COLD CHAIN REEFER TRANSPORT", "Refrigerated Food"))
    assert fit == "unclassified"


def test_dry_van_cargo_not_qualified():
    tags, exc, fit = ingest.classify(_row("ABC TRUCKING", "Beverages"))
    assert fit == "unclassified"


def test_flatbed_strong_cargo_qualified():
    tags, exc, fit = ingest.classify(_row("ABC TRUCKING", "Metal Sheets"))
    assert fit == "qualified"


def test_flatbed_general_cargo_qualified():
    tags, exc, fit = ingest.classify(_row("ABC TRUCKING", "Building Materials"))
    assert fit == "qualified"


def test_flatbed_name_high_confidence():
    tags, exc, fit = ingest.classify(_row("MIDWEST FLATBED SERVICES", "General Freight"))
    assert fit == "high_confidence"


def test_stepdeck_name_high_confidence():
    tags, exc, fit = ingest.classify(_row("STEP DECK PROS LLC", ""))
    assert fit == "high_confidence"


def test_mixed_flatbed_and_reefer_still_qualified():
    tags, exc, fit = ingest.classify(_row("ABC TRUCKING", "Metal Sheets|Refrigerated Food"))
    assert fit in ("qualified", "high_confidence")


def test_excluded_still_wins():
    tags, exc, fit = ingest.classify(_row("FLATBED HOUSEHOLD MOVERS", "Household Goods"))
    assert fit == "excluded"


def test_no_signals_unclassified():
    tags, exc, fit = ingest.classify(_row("PLAIN TRUCKING LLC", ""))
    assert fit == "unclassified"


def test_reclassify_script_derivation_matches_classify():
    import sys
    sys.path.insert(0, "scripts")
    from reclassify_flatbed_fit import derive_fit
    # same truth table as ingest.classify fit derivation
    assert derive_fit([], ["x"]) == "excluded"
    assert derive_fit(["name_flatbed"], []) == "high_confidence"
    assert derive_fit(["cargo_flatbed_strong"], []) == "qualified"
    assert derive_fit(["cargo_flatbed_general"], []) == "qualified"
    assert derive_fit(["cargo_flatbed_general", "cargo_power_only_or_dry_van"], []) == "qualified"
    assert derive_fit(["cargo_power_only_or_dry_van"], []) == "unclassified"
    assert derive_fit(["cargo_reefer"], []) == "unclassified"
    assert derive_fit(["name_power_only"], []) == "unclassified"
    assert derive_fit(["name_reefer"], []) == "unclassified"
    assert derive_fit([], []) == "unclassified"
