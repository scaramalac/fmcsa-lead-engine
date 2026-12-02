#!/usr/bin/env python3
"""Basic HTTP smoke checks for a running local FMCSA Lead Engine instance."""
import json
import sys
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as response:
        body = response.read()
        assert response.status == 200, (path, response.status)
        return body


def get_json(path):
    return json.loads(get(path))


def main():
    assert b"FMCSA Lead Engine" in get("/")
    stats = get_json("/api/stats")
    assert stats["total_leads"] > 1_000_000, stats["total_leads"]
    assert stats["new_3m"] > 10_000, stats["new_3m"]
    filters = get_json("/api/filters")
    assert "TX" in filters["states"]
    leads = get_json("/api/leads?months=3&fleet_min=1&fleet_max=5&country=US&authority=active&contact=email_phone&fit=target&page_size=5")
    assert leads["total"] > 5_000, leads["total"]
    assert leads["rows"], "no rows returned"
    first = leads["rows"][0]
    detail = get_json("/api/leads/" + first["dot_number"])
    assert detail["dot_number"] == first["dot_number"]
    csv_body = get("/api/export.csv?months=3&fleet_min=1&fleet_max=5&country=US&authority=active&contact=email_phone")
    assert b"dot_number" in csv_body[:500]
    meta = get_json("/api/outreach/meta")
    assert len(meta["templates"]) >= 3
    assert meta["sequences"], "no outreach sequences seeded"
    preview = get_json(f"/api/outreach/preview?template_id={meta['templates'][0]['id']}&dot_number={first['dot_number']}")
    assert first["legal_name"].lower() in preview["body"].lower()
    assert "Truck Provider" in preview["body"]
    assert len(preview["body"]) > 100
    ses_settings = get_json("/api/ses/settings")
    assert "sender_email" in ses_settings
    messages = get_json("/api/ses/messages")
    assert "rows" in messages
    print("smoke checks passed", {"total_leads": stats["total_leads"], "target_3m": leads["total"], "templates": len(meta["templates"])})


if __name__ == "__main__":
    main()
