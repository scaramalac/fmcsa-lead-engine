"""Kit tests preserved from FleetScore v2 (tests/test_gate.py), adapted to the
integrated router. Every behavior pinned by the kit is pinned here. Synthetic only —
every real outbound HTTP request is intercepted."""
import asyncio
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI

from app.fleetscore import routes as s, policy as p

BASE = dict(domain='fleet-score-fixture.co.uk', consent=True, consentVersion=s.CONSENT)


def make_test_app(cfg):
    """Minimal app mounting the integrated router with env-driven config pointing at
    the test settings — the same resolution path production uses."""
    import os
    os.environ["SCORE_ORIGIN"] = cfg.origin
    os.environ["TURNSTILE_SITE_KEY"] = cfg.site_key
    os.environ["TURNSTILE_SECRET"] = cfg.secret
    os.environ["SCORE_LIMIT_KEY"] = cfg.salt
    os.environ["SCORE_DB"] = cfg.database
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(s.router)
    return app


class Gate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.cfg = s.Settings('https://score.invalid', 'site_' + 'a' * 20, 'secret_' + 'b' * 24,
                              'key_' + 'c' * 40, str(Path(d.name) / 'guard.db'))
        self.app = make_test_app(self.cfg)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                      base_url=self.cfg.origin, headers={'Origin': self.cfg.origin})
        self.addAsyncCleanup(self.http.aclose)
        self.calls = []
        self.override = {}
        self.bad = None
        self.ref = ''
        ac = httpx.AsyncClient
        mock = patch.object(httpx, 'AsyncClient', side_effect=lambda **kw: ac(transport=httpx.MockTransport(self.respond), **kw))
        mock.start()
        self.addCleanup(mock.stop)

    def respond(self, req):
        self.calls.append(req.url.host)
        if req.url.host == 'challenges.cloudflare.com':
            assert str(req.url) == s.VERIFY and req.method == 'POST'
            body = parse_qs(req.content.decode())
            assert body['secret'] == [self.cfg.secret]
            if self.bad == 'cf':
                raise httpx.ReadTimeout('simulated')
            result = dict(success=True, hostname=self.cfg.host, cdata=self.ref, action=s.ACTION,
                          challenge_ts=datetime.now(timezone.utc).isoformat())
            result.update(self.override)
            return httpx.Response(200, json=result)
        assert req.url.host == 'dns.google' and req.method == 'GET'
        key = req.url.params['name']
        t = int(req.url.params['type'])
        assert key in [x + BASE['domain'] for x in ['', '_dmarc.', '_mta-sts.', '_smtp._tls.']]
        assert t in (6, 16, 257)
        val = {16: 'v=spf1 -all', 257: '0 issue "ca.example"', 6: 'ns.example. dns.example. 1 2 3 4 5'}[t]
        if key.startswith('_dmarc'):
            val = '"v=DMARC1;" " p=reject"'
        if key.startswith('_mta'):
            val = 'v=STSv1;id=232'
        if key.startswith('_smtp'):
            val = 'v=TLSRPTv1;rua=mailto:post@fleet.example'
        data = dict(Question=[dict(type=t, name=key + '.')], Answer=[dict(type=t, name=key + '.', data=val)], AD=True, Status=0)
        if self.bad == 'dns' and t == 257:
            data['Status'] = 2
        if self.bad == 'alias':
            data['Answer'][0]['type'] = 5
        if self.bad == 'nxdomain':
            data['Status'] = 3
            data.pop('Answer')
        if self.bad == 'mismatch':
            data['Question'][0]['name'] = 'different.invalid.'
        if self.bad == 'malformed':
            return httpx.Response(200, text='invalid json')
        if self.bad == 'empty':
            data['AD'] = False
            if t != 6:
                data.pop('Answer')
        return httpx.Response(200, json=data)

    async def prepare(self, token='synthetic-one-use'):
        r = await self.http.post('/score/api/prepare', json=BASE)
        assert r.status_code == 200, r.text
        data = r.json()
        assert self.cfg.secret not in r.text and 'HttpOnly' in r.headers['set-cookie']
        self.ref = data['ref']
        return dict(BASE, ref=self.ref, token=token)

    async def submit(self, payload):
        return await self.http.post('/score/api/check', json=payload)

    async def test_no_side_effects_or_old_route(self):
        for path in ['/score', '/score/', '/score/assets/score.css', '/score/assets/score.js', '/score/api/prepare', '/score/api/check', '/score/assets/psl.json']:
            for m in ('GET', 'HEAD'):
                r = await self.http.request(m, path)
                if 'api' in path or 'psl' in path:
                    self.assertGreaterEqual(r.status_code, 400)
                self.assertNotIn(self.cfg.secret, r.text)
                self.assertNotIn('dns.google/resolve', r.text)
        self.assertFalse(self.calls)

    async def test_non_boolean_or_missing_consent(self):
        for val in (None, 'true', 0, 1, False, [], {}):
            for path in ['prepare', 'check']:
                payload = dict(BASE, consent=val)
                if path == 'check':
                    payload.update(ref='bad', token='bad')
                r = await self.http.post('/score/api/' + path, json=payload)
                self.assertEqual(r.status_code, 403)
        self.assertFalse(self.calls)

    async def test_cross_origin_and_body_limit(self):
        for headers in [{'origin': 'https://wrong.invalid'}, {'content-type': 'text/plain'}]:
            r = await self.http.post('/score/api/prepare', headers=headers, json=BASE)
            self.assertIn(r.status_code, [403, 415])
        r = await self.http.post('/score/api/prepare', json=dict(BASE, extra='x' * 5000))
        self.assertEqual(r.status_code, 413)
        self.assertFalse(self.calls)

    async def test_consent_bound_to_cookie_domain_and_version(self):
        v = await self.prepare()
        for updates in [dict(domain='changed-fixture.us'), dict(consentVersion='old'), dict(token=''), dict(token='t' * 2049), dict(consent=False), dict(ref='0' * 32)]:
            self.assertEqual((await self.submit({**v, **updates})).status_code, 403)
        self.http.cookies.clear()
        self.assertEqual((await self.submit(v)).status_code, 403)
        self.assertFalse(self.calls)

    async def test_expiration_before_contact(self):
        v = await self.prepare()
        with sqlite3.connect(self.cfg.database) as db:
            db.execute("UPDATE challenge SET expires=1")
        self.assertEqual((await self.submit(v)).status_code, 403)
        self.assertFalse(self.calls)

    async def test_fails_closed_on_cf_errors(self):
        incorrect = [dict(success=False), dict(success=1), dict(hostname='other.invalid'), dict(action='wrong'),
                     dict(cdata='wrong'), dict(challenge_ts='bad'),
                     dict(challenge_ts=(datetime.now(timezone.utc) - timedelta(seconds=301)).isoformat())]
        for i, change in enumerate(incorrect):
            self.override = change
            self.assertEqual((await self.submit(await self.prepare(str(i)))).status_code, 403)
        self.bad = 'cf'
        self.assertEqual((await self.submit(await self.prepare('x'))).status_code, 403)
        self.assertNotIn('dns.google', self.calls)

    async def test_concurrent_single_use(self):
        v = await self.prepare()
        results = await asyncio.gather(self.submit(v), self.submit(v))
        self.assertEqual(sorted(r.status_code for r in results), [200, 403])
        self.assertEqual(self.calls, ['challenges.cloudflare.com'] + ['dns.google'] * 6)
        r = next(i for i in results if i.status_code == 200)
        self.assertEqual(r.json()['score'], 100)
        self.assertNotIn('post@', r.text)
        self.assertIn('no-store', r.headers['cache-control'])
        self.assertEqual((await self.submit(await self.prepare(v['token']))).status_code, 403)
        self.assertEqual(len(self.calls), 7)
        with sqlite3.connect(self.cfg.database) as db:
            content = ' '.join(db.iterdump())
            self.assertNotIn(v['token'], content)
            self.assertNotIn(v['domain'], content)
            self.assertNotIn(self.cfg.secret, content)
            self.assertEqual(db.execute("SELECT count(*) FROM approvals").fetchone()[0], 1)

    async def test_unavailable_does_not_score(self):
        for k in ('dns', 'nxdomain', 'malformed', 'mismatch'):
            self.bad = k
            r = await self.submit(await self.prepare(k))
            self.assertEqual(r.status_code, 503)
            self.assertNotIn('score', r.json())

    async def test_alias_requires_review(self):
        self.bad = 'alias'
        self.assertEqual((await self.submit(await self.prepare())).status_code, 503)

    async def test_verified_zero_and_rate(self):
        self.bad = 'empty'
        for n in range(4):
            r = await self.submit(await self.prepare(str(n)))
            self.assertEqual(r.json()['score'], 0)
        r = await self.submit(await self.prepare('last'))
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.calls.count('dns.google'), 24)

    async def test_site_configuration(self):
        for cfg in [dict(origin='http://score.invalid')]:
            import os
            old = os.environ.get("SCORE_ORIGIN", "")
            os.environ["SCORE_ORIGIN"] = cfg['origin']
            self.assertIsNone(s.load_settings())
            os.environ["SCORE_ORIGIN"] = old
        self.assertIsNotNone(s.load_settings())
        for value in ('example.com', 'co.uk', 'a.b.example', 'foo.github.io', 'a@b.com', 'http://site.us', '127.0.0.1', 'foo.invalid', 'a.co;foo.com', 'test.gmail.com', 'ftp.company.co.uk'):
            with self.assertRaises(ValueError):
                p.domain_name(value)
        self.assertEqual(p.domain_name(' WWW.Fleet-score-Fixture.co.UK. '), BASE['domain'])

    async def test_mixed_scores(self):
        data = dict(signed=True, spf=['v=spf1 ~all'], dmarc=['v=DMARC1; p=quarantine'], sts=[], tls=[], caa=['0 issue "ca.example"'])
        self.assertEqual(sum(r['value'] for r in p.calculate(**data)), 70)
        data.update(spf=['v=spf1 +all'], dmarc=['v=DMARC1;p=none'] * 2)
        self.assertEqual([r['value'] for r in p.calculate(**data)][:2], [0, 0])


if __name__ == '__main__':
    unittest.main()
