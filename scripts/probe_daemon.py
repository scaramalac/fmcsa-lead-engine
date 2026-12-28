"""Mailbox probe daemon — runs on the probe VPS, NOT the main server.

Verifies whether a specific mailbox exists by opening an SMTP conversation with the
recipient domain's MX host and stopping after RCPT TO. Never sends a message (no DATA).
Also detects catch-all domains by probing a random nonexistent local part once per domain.

Exposes one endpoint: POST /probe  {"secret":..., "domain":..., "email":...}
  -> {"status": "valid"|"invalid"|"catchall"|"unknown", "detail": "...", "mx": "..."}

Run:  PROBE_SECRET=<shared> python3 probe_daemon.py  (stdlib only — no dependencies)
"""
import json
import logging
import os
import random
import smtplib
import socket
import string
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)

SECRET = os.environ.get("PROBE_SECRET", "")
PORT = int(os.environ.get("PROBE_PORT", "8787"))
BIND = os.environ.get("PROBE_BIND", "0.0.0.0")
HELO_DOMAIN = os.environ.get("PROBE_HELO", "probe.truckproviderdirect.com")
MAIL_FROM = os.environ.get("PROBE_MAIL_FROM", "probe@truckproviderdirect.com")
TIMEOUT = float(os.environ.get("PROBE_TIMEOUT", "9"))

_catchall_cache: dict[str, tuple[bool, float]] = {}
_cache_lock = threading.Lock()
CATCHALL_TTL = 7 * 86400


def _mx_hosts(domain: str) -> list[str]:
    try:
        import dns.resolver  # type: ignore
        try:
            answers = dns.resolver.resolve(domain, "MX")
            hosts = sorted([(r.preference, str(r.exchange).rstrip(".")) for r in answers])
            return [h for _, h in hosts]
        except Exception:
            pass
        try:
            answers = dns.resolver.resolve(domain, "A")
            return [str(r) for r in answers][:1]
        except Exception:
            return []
    except ImportError:
        # stdlib fallback: no MX lookup available — try the domain itself
        try:
            socket.gethostbyname(domain)
            return [domain]
        except Exception:
            return []


def _rcpt_status(smtp: smtplib.SMTP, addr: str) -> int:
    try:
        code, _ = smtp.rcpt(addr)
        return int(code)
    except smtplib.SMTPServerDisconnected:
        return -1
    except Exception:
        return -2


def probe_one(domain: str, email: str) -> dict:
    domain = (domain or "").strip().lower()
    email = (email or "").strip().lower()
    if not domain or "@" not in email:
        return {"status": "invalid", "detail": "malformed input", "mx": ""}
    hosts = _mx_hosts(domain)
    if not hosts:
        return {"status": "invalid", "detail": "no mx/a records", "mx": ""}
    mx = hosts[0]
    try:
        smtp = smtplib.SMTP(timeout=TIMEOUT)
        smtp.connect(mx, 25)
        try:
            smtp.ehlo(HELO_DOMAIN)
            smtp.mail(MAIL_FROM)
            # catch-all detection cached per domain: probe a random local part once
            with _cache_lock:
                cached = _catchall_cache.get(domain)
            if cached and time.time() - cached[1] < CATCHALL_TTL:
                is_catchall = cached[0]
            else:
                fake = "zz" + "".join(random.choice(string.ascii_lowercase) for _ in range(14)) + "@" + domain
                fake_code = _rcpt_status(smtp, fake)
                is_catchall = fake_code in (250, 251, 252)
                with _cache_lock:
                    _catchall_cache[domain] = (is_catchall, time.time())
                # greylisting sometimes 4xxs the first unknown rcpt — re-issue MAIL FROM state
                if fake_code in (450, 451, 452):
                    try:
                        smtp.rset()
                        smtp.mail(MAIL_FROM)
                    except Exception:
                        pass
            target_code = _rcpt_status(smtp, email)
            try:
                smtp.quit()
            except Exception:
                pass
        except Exception:
            try:
                smtp.close()
            except Exception:
                pass
            raise
    except Exception as exc:
        return {"status": "unknown", "detail": f"connect/handshake error: {type(exc).__name__}", "mx": mx}
    if target_code in (550, 551, 552, 553, 554):
        return {"status": "invalid", "detail": f"rcpt rejected {target_code}", "mx": mx}
    if target_code in (250, 251, 252):
        if is_catchall:
            return {"status": "catchall", "detail": "domain accepts any local part", "mx": mx}
        return {"status": "valid", "detail": f"rcpt accepted {target_code}", "mx": mx}
    return {"status": "unknown", "detail": f"rcpt code {target_code}", "mx": mx}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path.rstrip("/") != "/probe":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self.send_response(400)
            self.end_headers()
            return
        if not SECRET or body.get("secret") != SECRET:
            self.send_response(403)
            self.end_headers()
            return
        result = probe_one(body.get("domain", ""), body.get("email", ""))
        payload = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/health":
            payload = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_response(404)
            self.end_headers()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Usage: PROBE_SECRET=... python probe_daemon.py")
        raise SystemExit(0)
    if not SECRET:
        raise SystemExit("PROBE_SECRET env var required")
    logger.info("probe daemon on %s:%s", BIND, PORT)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
