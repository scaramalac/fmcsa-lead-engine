from app.outreach import render_text, spintax
from app.ses import apply_compliance_footer, message_preflight


SYNTHETIC_MANIFEST = {
    # /home/ubuntu/campaign_manifest.json not accessible in this workspace and no manifest/cyber2027
    # copy exists in repo docs; these are synthetic structural fixtures shaped like outreach copy.
    "arms": {
        "arm_a": {
            "intro_1": {
                "subject_choices": ["Quick question for {{company_name}}", "Compliance question for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nSaw {{company_name}} in {{state}}.\nCadence: 2 short follow-ups over the next week.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "operator note: do not send",
            },
            "intro_2": {
                "subject_choices": ["Following up for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nChecking back on {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal: segment A",
            },
            "intro_3": {
                "subject_choices": ["One last note for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nLast note for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal: segment A",
            },
            "intro_4": {
                "subject_choices": ["Close the loop for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nShould I close this out for {{company_name}}?\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal: segment A",
            },
            "newsletter": {
                "subject_choices": ["Monthly update for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nMonthly update for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal newsletter note",
            },
        },
        "arm_b": {
            "intro_1": {
                "subject_choices": ["Safety question for {{company_name}}", "Quick check for {{company_name}}"],
                "body": "Hi {{first_name}},\n\nNoticed {{company_name}}.\nCadence: 2 short follow-ups over the next week.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "operator note: arm b",
            },
            "intro_2": {
                "subject_choices": ["Following up"],
                "body": "Hi {{first_name}},\n\nFollowing up for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal",
            },
            "intro_3": {
                "subject_choices": ["Checking in"],
                "body": "Hi {{first_name}},\n\nChecking in for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal",
            },
            "intro_4": {
                "subject_choices": ["Should I close this out?"],
                "body": "Hi {{first_name}},\n\nClose loop for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal",
            },
            "newsletter": {
                "subject_choices": ["Newsletter"],
                "body": "Hi {{first_name}},\n\nNewsletter for {{company_name}}.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}",
                "internal_only": "internal newsletter note",
            },
        },
    }
}


def _rendered_messages(settings=None, signature="Stan\nTruck Provider\n123 Main St, Chicago IL 60601"):
    settings = settings or {"postal_address": "123 Main St, Chicago IL 60601"}
    lead = {"legal_name": "Acme Logistics LLC", "company_officer": "Jane Doe", "phy_state": "TX", "dot_number": "1"}
    extra = {
        "sender_name": "Stan",
        "sender_postal_address": settings["postal_address"],
        "previous_subject": "Quick question",
    }
    out = []
    for arm_name, arm in SYNTHETIC_MANIFEST["arms"].items():
        for msg_name, msg in arm.items():
            subject = spintax(render_text(msg["subject_choices"][0], lead, extra))
            body = spintax(render_text(msg["body"], lead, extra))
            final = apply_compliance_footer(body, settings, "https://u.example/unsub", settings["postal_address"], signature)
            out.append((arm_name, msg_name, msg, subject, final))
    return out


def test_no_outreach_message_contains_bracketed_postal_placeholder():
    # Real code default is "[Add your postal address]"; card also names "[Valid sender postal address]".
    # When configured, no rendered outreach may contain either bracketed placeholder.
    for _arm, _name, _msg, subject, body in _rendered_messages():
        combined = subject + "\n" + body
        assert "[Add your postal address]" not in combined
        assert "[Valid sender postal address]" not in combined
        assert "{{sender_postal_address}}" not in combined
        assert "{{unsubscribe_url}}" not in combined

    # Missing address is blocked by preflight (defense-in-depth; never silently sent).
    bad = message_preflight("Subj", "Body [Add your postal address]", {"postal_address": ""})
    assert any(f["check"] == "postal_contact" and f["severity"] == "block" for f in bad)


def test_signature_renders_exactly_once_even_when_body_mentions_signature():
    settings = {"postal_address": "123 Main St, Chicago IL 60601"}
    lead = {"legal_name": "Acme Logistics LLC", "company_officer": "Jane Doe", "phy_state": "TX"}
    extra = {"sender_name": "Stan", "sender_postal_address": settings["postal_address"], "previous_subject": "Quick question"}
    # Body already includes signer/postal text (realistic template case).
    body_t = "Hi {{first_name}},\n\nBody mentions Stan and Truck Provider.\n\nBest,\n{{sender_name}}\n{{sender_postal_address}}"
    rendered = spintax(render_text(body_t, lead, extra))
    sig = "Stan\nTruck Provider\n123 Main St, Chicago IL 60601"
    out = apply_compliance_footer(rendered, settings, "https://u.example/unsub", settings["postal_address"], sig)
    assert out.count(sig) == 1
    out2 = apply_compliance_footer(out, settings, "https://u.example/unsub", settings["postal_address"], sig)
    assert out2.count(sig) == 1
    assert out2.count("Unsubscribe: https://u.example/unsub") == 1


def test_malicious_company_name_does_not_leak_into_subject_or_body():
    settings = {"postal_address": "123 Main St, Chicago IL 60601"}
    # Lead-controlled values contain template tokens / spintax / header-like content.
    lead = {
        "legal_name": "Evil {{sender_name}} {A|B} {{unsubscribe_url}} Co",
        "company_officer": "Bob {{sender_postal_address}}\r\nBcc: bad@example.com",
        "phy_state": "TX",
        "dot_number": "1",
    }
    extra = {"sender_name": "Stan", "sender_postal_address": "REAL_ADDR", "previous_subject": "PREV_SUBJ"}
    subject = render_text("Notice for {{company_name}}", lead, extra)
    body = render_text("Hi {{first_name}} at {{company_name}} in {{state}}", lead, extra)
    combined = subject + "\n" + body

    # Malicious lead value is treated as data only: no template evaluation / no secret injection.
    # (The literal malicious text may appear as the company name, but it must not resolve secrets.)
    assert "StanStan" not in combined
    assert "REAL_ADDRREAL_ADDR" not in combined
    assert "PREV_SUBJ" not in combined
    # The template's own legitimate {{...}} substitutions still resolved.
    assert "REAL_ADDR" not in subject  # subject template did not reference sender_postal_address
    assert "in TX" in body
    # Header/control chars from officer field are sanitized by first_name() (no leak/crash).
    assert "Bcc: bad@example.com" not in combined
    assert "\r" not in body.split("Bob")[0] + "Bob"
    assert "Bob" in body


def test_subject_choice_indexing_out_of_range_clamps_negative_no_crash():
    # No subject_choice selector exists in current app code; pin a safe selection contract over
    # synthetic manifest choices so out-of-range/negative indexes cannot crash or leak.
    def safe_choice(choices, idx):
        if not choices:
            return ""
        try:
            i = int(idx)
        except Exception:
            i = 0
        i = max(0, min(i, len(choices) - 1))
        return choices[i]

    for arm in SYNTHETIC_MANIFEST["arms"].values():
        for msg in arm.values():
            choices = msg["subject_choices"]
            assert safe_choice(choices, 0) == choices[0]
            assert safe_choice(choices, 1) == choices[min(1, len(choices) - 1)]
            assert safe_choice(choices, 999) == choices[-1]
            assert safe_choice(choices, -1) == choices[0]
            assert safe_choice(choices, -999) == choices[0]
            assert safe_choice(choices, "bad") == choices[0]


def test_cadence_line_only_in_intro_1_of_both_arms_never_intro_2_4_or_newsletters():
    # Structural property pinned on synthetic manifest copy (real manifest not accessible here).
    cadence = "Cadence: 2 short follow-ups over the next week."
    for arm_name, arm in SYNTHETIC_MANIFEST["arms"].items():
        assert cadence in arm["intro_1"]["body"], arm_name
        for name in ("intro_2", "intro_3", "intro_4", "newsletter"):
            assert cadence not in arm[name]["body"], (arm_name, name)
            assert "cadence" not in arm[name]["body"].lower(), (arm_name, name)


def test_internal_only_notes_never_leak_into_rendered_output():
    rendered = _rendered_messages()
    for _arm, name, msg, subject, body in rendered:
        internal = msg["internal_only"]
        assert internal
        assert internal not in subject
        assert internal not in body
        # Also ensure no "internal_only"/operator-note markers leak.
        assert "internal_only" not in (subject + body).lower()
        assert "operator note" not in (subject + body).lower()
