"""BUG 9: retry classification tests."""
import importlib
ses = importlib.import_module("app.ses")


def test_permanent_recipient_never_retries():
    for err in ["550 5.1.1 mailbox not found", "user unknown", "No such user here",
                "recipient rejected by server", "unrouteable address", "host unknown"]:
        cls, retryable, backoff = ses.classify_send_error(err)
        assert cls == "permanent_recipient", (err, cls)
        assert not retryable, err


def test_throttle_retries_with_long_backoff():
    cls, retryable, backoff = ses.classify_send_error("Throttling failure: rate exceeded")
    assert cls == "provider_throttle" and retryable and backoff >= 60


def test_auth_errors_not_retryable():
    cls, retryable, _ = ses.classify_send_error("535 authentication failed")
    assert cls == "auth_config" and not retryable


def test_temporary_network_retries():
    # spec 02.3: timeouts are UNCERTAIN handoffs — bytes may have reached the provider —
    # so they quarantine for reconciliation rather than auto-retrying into duplicates.
    # behavioral proof: tests/test_review.py::test_retry_after_provider_acceptance_uncertain
    cls, retryable, backoff = ses.classify_send_error("connection timed out")
    assert cls == "uncertain_handoff" and not retryable, ("timeout must quarantine", cls)
    # provably pre-submission temporary failures remain retryable with backoff
    for err in ["temporary failure", "connection refused", "host unreachable"]:
        cls, retryable, backoff = ses.classify_send_error(err)
        assert cls == "temporary" and retryable, (err, cls)
    # 450/421 soft failures are retryable regardless of transient vs throttle labeling
    for err in ["450 mailbox busy", "421 try again later"]:
        cls, retryable, _b = ses.classify_send_error(err)
        assert retryable and cls in ("temporary", "provider_throttle"), (err, cls)


def test_database_errors_short_backoff():
    cls, retryable, backoff = ses.classify_send_error("database is locked")
    assert cls == "database" and retryable and backoff <= 5


def test_unknown_defaults_retryable():
    cls, retryable, backoff = ses.classify_send_error("something bizarre happened")
    assert retryable


def test_exponential_backoff_in_queue_processor():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "2 ** max(0, attempts - 1)" in src
    assert "min(240," in src


def test_permanent_failure_suppresses_recipient():
    src = open("app/ses.py", encoding="utf-8").read()
    i = src.find('if err_class == "permanent_recipient"')
    assert i > 0
    assert "suppress_email" in src[i:i + 400]

def test_bug3_worker_errors_recorded():
    src = open("app/ses.py", encoding="utf-8").read()
    assert "def record_worker_error" in src
    assert "worker_errors" in src
    i = src.find("def staggered_sender_loop")
    body = src[i:i + 3000]
    assert body.count("_log_worker_error") >= 4, body.count("_log_worker_error")
    # no more bare except-pass in the critical send path of the loop
    assert "process_send_queue, 3)\n        except Exception:\n            pass" not in body
