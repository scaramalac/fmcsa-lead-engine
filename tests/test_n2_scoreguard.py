"""n2-07 /score guard-chain adversarial re-probe (OC-4).
Verify-only, synthetic fixtures. No real network; Turnstile/DNS intercepted by mock transport.
"""
import asyncio
import json
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile

import httpx
import pytest

from app.fleetscore import routes as s, policy as p

BASE = dict(domain="fleet-score-fixture.co.uk", consent=True, consentVersion=s.CONSENT)


def make_test_app(cfg):
    import os
    os.environ["SCORE_ORIGIN"] = cfg.origin
    os.environ["TURNSTILE_SITE_KEY"] = cfg.site_key
    os.environ["TURNSTILE_SECRET"] = cfg.secret
    os.environ["SCORE_LIMIT_KEY"] = cfg.salt
    os.environ["SCORE_DB"] = cfg.database
    from fastapi import FastAPI
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(s.router)
    return app


class Harness:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []
        self.override = {}
        self.bad = None
        self.ref = ""

    def respond(self, req):
        self.calls.append(req.url.host)
        if req.url.host == "challenges.cloudflare.com":
            assert str(req.url) == s.VERIFY and req.method == "POST"
            from urllib.parse import parse_qs
            body = parse_qs(req.content.decode())
            assert body["secret"] == [self.cfg.secret]
            if self.bad == "cf":
                raise httpx.ReadTimeout("simulated")
            result = dict(success=True, hostname=self.cfg.host, cdata=self.ref, action=s.ACTION,
                          challenge_ts=datetime.now(timezone.utc).isoformat())
            result.update(self.override)
            return httpx.Response(200, json=result)
        assert req.url.host == "dns.google" and req.method == "GET"
        key = req.url.params["name"]
        t = int(req.url.params["type"])
        assert key in [x + BASE["domain"] for x in ["", "_dmarc.", "_mta-sts.", "_smtp._tls."]]
        assert t in (6, 16, 257)
        val = {16: "v=spf1 -all", 257: "0 issue \"ca.example\"", 6: "ns.example. dns.example. 1 2 3 4 5"}[t]
        if key.startswith("_dmarc"):
            val = '"v=DMARC1;" " p=reject"'
        if key.startswith("_mta"):
            val = "v=STSv1;id=232"
        if key.startswith("_smtp"):
            val = "v=TLSRPTv1;rua=mailto:post@fleet.example"
        data = dict(Question=[dict(type=t, name=key + ".")], Answer=[dict(type=t, name=key + ".", data=val)], AD=True, Status=0)
        if self.bad == "nxdomain":
            data["Status"] = 3
            data.pop("Answer")
        return httpx.Response(200, json=data)


async def _mk():
    d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    cfg = s.Settings("https://score.invalid", "site_" + "a" * 20, "secret_" + "b" * 24,
                     "key_" + "c" * 40, str(Path(d.name) / "guard.db"))
    app = make_test_app(cfg)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=cfg.origin, headers={"Origin": cfg.origin})
    h = Harness(cfg)
    import unittest.mock as um
    ac = httpx.AsyncClient
    patch = um.patch.object(httpx, "AsyncClient", side_effect=lambda **kw: ac(transport=httpx.MockTransport(h.respond), **kw))
    patch.start()
    return d, cfg, app, http, h, patch


async def _prepare(http, h, domain=None):
    payload = dict(BASE)
    if domain:
        payload["domain"] = domain
    r = await http.post("/score/api/prepare", json=payload)
    assert r.status_code == 200, r.text
    data = r.json()
    h.ref = data["ref"]
    return dict(payload, ref=data["ref"], token="synthetic-one-use")


async def _submit(http, payload):
    return await http.post("/score/api/check", json=payload)


def run(coro):
    return asyncio.run(coro)


def test_reused_challenge_fails_and_no_double_score():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            v = await _prepare(http, h)
            r1 = await _submit(http, v)
            assert r1.status_code == 200
            assert r1.json()["score"] == 100
            r2 = await _submit(http, v)  # replay
            assert r2.status_code == 403
            assert r2.json()["detail"] == s.DENIED
            # only one turnstile + one DNS batch
            assert h.calls.count("challenges.cloudflare.com") == 1
            assert h.calls.count("dns.google") == 6
            with sqlite3.connect(cfg.database) as db:
                assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 1
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_challenge_for_domain_a_cannot_check_domain_b():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            v = await _prepare(http, h, domain="fleet-score-fixture.co.uk")
            v2 = dict(v, domain="other-score-fixture.co.uk")  # swap domain, keep ref/token/cookie
            r = await _submit(http, v2)
            assert r.status_code == 403
            assert r.json()["detail"] == s.DENIED
            assert "dns.google" not in h.calls  # never reached scoring
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_consent_version_drift_rejected():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            # prepare with wrong consent version
            bad = dict(BASE, consentVersion="domain-policy-1.0")
            r = await http.post("/score/api/prepare", json=bad)
            assert r.status_code == 403
            assert "confirm domain authorization" in r.json()["detail"].lower()
            # check with wrong consent version after valid prepare
            v = await _prepare(http, h)
            v["consentVersion"] = "domain-policy-9.9"
            r2 = await _submit(http, v)
            assert r2.status_code == 403
            assert "dns.google" not in h.calls
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_expired_bucket_and_expired_challenge_fail_closed():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            v = await _prepare(http, h)
            # expire challenge
            with sqlite3.connect(cfg.database) as db:
                db.execute("UPDATE challenge SET expires=1")
                db.commit()
            r = await _submit(http, v)
            assert r.status_code == 403
            assert r.json()["detail"] == s.DENIED
            assert "dns.google" not in h.calls

            # expired rate-limit bucket should not block (purged) but challenge still one-shot
            v2 = await _prepare(http, h)
            with sqlite3.connect(cfg.database) as db:
                db.execute("UPDATE limits SET expires=1, hits=999")
                db.commit()
            # should succeed because purge removes expired limits
            r2 = await _submit(http, v2)
            assert r2.status_code == 200
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_concurrent_single_challenge_race_one_wins():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            v = await _prepare(http, h)
            results = await asyncio.gather(_submit(http, v), _submit(http, v), _submit(http, v))
            codes = sorted(r.status_code for r in results)
            assert codes == [200, 403, 403]
            # only one verification + one scoring batch
            assert h.calls.count("challenges.cloudflare.com") == 1
            assert h.calls.count("dns.google") == 6
            with sqlite3.connect(cfg.database) as db:
                assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 1
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_malformed_json_shapes_and_oversized_body_rejected():
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            # wrong content-type
            r = await http.post("/score/api/prepare", content=json.dumps(BASE), headers={"Content-Type": "text/plain", "Origin": cfg.origin})
            assert r.status_code == 415

            # malformed json
            r = await http.post("/score/api/prepare", content=b"{not json", headers={"Content-Type": "application/json", "Origin": cfg.origin})
            assert r.status_code == 400

            # wrong shape: array
            r = await http.post("/score/api/prepare", json=[BASE])
            assert r.status_code == 400

            # extra key
            bad = dict(BASE, extra="x")
            r = await http.post("/score/api/prepare", json=bad)
            assert r.status_code == 400

            # missing key
            bad = {"domain": BASE["domain"], "consent": True}
            r = await http.post("/score/api/prepare", json=bad)
            assert r.status_code == 400

            # non-boolean consent
            for val in ("true", 1, 0, None, [], {}):
                bad = dict(BASE, consent=val)
                r = await http.post("/score/api/prepare", json=bad)
                assert r.status_code in (400, 403)

            # oversized body
            huge = dict(BASE, domain="a" * 5000 + ".example.com")
            r = await http.post("/score/api/prepare", json=huge)
            assert r.status_code in (400, 413)

            # bad ref/token shape on check
            v = await _prepare(http, h)
            r = await _submit(http, {**v, "ref": "short"})
            assert r.status_code == 403
            r = await _submit(http, {**v, "token": "bad token with space"})
            assert r.status_code == 403
            r = await _submit(http, {**v, "ref": "A" * 33})  # wrong length
            assert r.status_code == 403

            assert "dns.google" not in h.calls
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())


def test_no_domain_enumeration_oracle_on_error_paths():
    """Same observable response class for unseen vs previously-assessed domain on guard failures."""
    async def body():
        d, cfg, app, http, h, patch = await _mk()
        try:
            # complete one valid assessment for domain A
            v = await _prepare(http, h, domain="fleet-score-fixture.co.uk")
            ok = await _submit(http, v)
            assert ok.status_code == 200

            # Now probe with bad/missing challenge for assessed domain vs never-seen domain.
            # No active challenge exists for either; both should get identical DENIED.
            seen = dict(BASE, domain="fleet-score-fixture.co.uk", ref="A" * 32, token="tok_" + "x" * 40)
            unseen = dict(BASE, domain="never-seen-fixture.co.uk", ref="A" * 32, token="tok_" + "x" * 40)
            r_seen = await _submit(http, seen)
            r_unseen = await _submit(http, unseen)
            assert r_seen.status_code == r_unseen.status_code == 403
            assert r_seen.json() == r_unseen.json() == {"detail": s.DENIED}
            assert r_seen.headers.get("content-type", "").startswith("application/json")
            assert r_unseen.headers.get("content-type", "").startswith("application/json")

            # Wrong consent version also same shape
            r_seen_cv = await http.post("/score/api/prepare", json=dict(BASE, domain="fleet-score-fixture.co.uk", consentVersion="v-old"))
            r_unseen_cv = await http.post("/score/api/prepare", json=dict(BASE, domain="never-seen-fixture.co.uk", consentVersion="v-old"))
            assert r_seen_cv.status_code == r_unseen_cv.status_code == 403
            assert r_seen_cv.json() == r_unseen_cv.json()

            # Unconfigured/error-shape path also does not echo domain
            for resp in (r_seen, r_unseen, r_seen_cv, r_unseen_cv):
                assert "fleet-score-fixture.co.uk" not in resp.text
                assert "never-seen-fixture.co.uk" not in resp.text
        finally:
            patch.stop()
            await http.aclose()
            d.cleanup()
    run(body())
