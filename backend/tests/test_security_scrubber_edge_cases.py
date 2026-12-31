"""Security: the response scrubber on unusual bodies.

Companion to test_security_scrubber.py (audit findings c-secrets-2, c-api-3,
c-secrets-12). Covers very deep nesting, streamed lines, number literals that
are not strict JSON, and text that used to slip past the pattern masks.
Tests use fake keys only and call the service directly.
"""

from __future__ import annotations

import json

import pytest

from app.services import secret_redaction as sr
from app.services.secret_redaction import redact_secrets, scrub_response_body, scrub_text

JSON = "application/json"
PASSWORD = "Winter-Storm-Cover-77!"
VENDOR_KEY = "sk-proj-Zx81kQp02LmNv77TyUi3OaB5cD9eF6gH"


@pytest.fixture(autouse=True)
def _operator_password(monkeypatch):
    monkeypatch.setenv("RMS_RDM_PASSWORD", PASSWORD)


@pytest.mark.parametrize("depth", [3000, 20000])
def test_a_secret_in_very_deep_json_is_removed_and_the_structure_is_kept(depth):
    leak = b"[" * depth + b'"' + PASSWORD.encode() + b'"' + b"]" * depth
    assert scrub_response_body(leak, JSON) == b"[" * depth + b'"[redacted]"' + b"]" * depth
    clean = b"[" * depth + b'"prog-ws-florida-27"' + b"]" * depth
    assert scrub_response_body(clean, JSON) == clean


def test_number_literals_outside_strict_json_are_kept_as_written():
    body = f'{{"ratio": NaN, "cap": Infinity, "floor": -Infinity, "note": "pw {PASSWORD}"}}'.encode()
    out = scrub_response_body(body, JSON).decode()
    assert out == '{"ratio": NaN, "cap": Infinity, "floor": -Infinity, "note": "pw [redacted]"}'
    untouched = b'{"ratio": NaN, "cap": Infinity, "year": 2025}'
    assert scrub_response_body(untouched, JSON) is untouched


def test_streamed_lines_keep_their_line_endings():
    line = b'{"step":3,"loss":1012.5}\n'
    assert scrub_response_body(line, "application/x-ndjson") is line
    leaky_line = f'{{"step":4,"msg":"pw {PASSWORD}"}}\n'.encode()
    out = scrub_response_body(leaky_line, "application/x-ndjson")
    assert out.endswith(b"}\n")
    assert json.loads(out) == {"step": 4, "msg": "pw [redacted]"}
    two_lines = f'{{"step":1,"msg":"ok"}}\n{{"step":2,"msg":"pw {PASSWORD}"}}\n'.encode()
    assert scrub_response_body(two_lines, "application/x-ndjson") == (
        b'{"step":1,"msg":"ok"}\n{"step":2,"msg":"pw [redacted]"}\n'
    )
    event = f'data: {{"msg":"pw {PASSWORD}","loss":1012.5}}\n\n'.encode()
    assert scrub_response_body(event, "text/event-stream") == b'data: {"msg":"pw [redacted]","loss":1012.5}\n\n'


def test_html_and_non_ascii_bodies_lose_the_secret_and_nothing_else():
    html = f"<p>Layer 1 of 11, year 2025, WS-US-FL-MIAMI, bearer of risk</p><p>{PASSWORD}</p>".encode()
    assert scrub_response_body(html, "text/html; charset=utf-8") == (
        b"<p>Layer 1 of 11, year 2025, WS-US-FL-MIAMI, bearer of risk</p><p>[redacted]</p>"
    )
    body = ('{"city":"Zürich","note":"pw %s — refused","loss":1012.5}' % PASSWORD).encode("utf-8")
    assert json.loads(scrub_response_body(body, JSON)) == {
        "city": "Zürich",
        "note": "pw [redacted] — refused",
        "loss": 1012.5,
    }
    clean = '{"city":"Zürich","cedent":"İstanbul Re","loss":1012.5}'.encode("utf-8")
    assert scrub_response_body(clean, JSON) == clean


def test_lists_and_bare_strings_are_scrubbed():
    body = json.dumps(["a", PASSWORD, 3, None, [PASSWORD, 2.5]]).encode()
    assert json.loads(scrub_response_body(body, JSON)) == ["a", "[redacted]", 3, None, ["[redacted]", 2.5]]
    assert json.loads(scrub_response_body(json.dumps(PASSWORD).encode(), JSON)) == "[redacted]"
    assert scrub_response_body(b"2025", JSON) == b"2025"
    assert scrub_response_body(b"true", JSON) == b"true"


def test_an_ellipsis_in_the_text_no_longer_hides_a_key():
    assert VENDOR_KEY not in redact_secrets(f"retrying... key {VENDOR_KEY} refused")
    assert redact_secrets("retrying... no key here") == "retrying... no key here"
    assert VENDOR_KEY not in json.dumps(redact_secrets({"log": [f"wait… {VENDOR_KEY}"]}))
    assert sr.collect_secret_values({"note": f"retrying... {VENDOR_KEY}"}) == [VENDOR_KEY]
    out = json.loads(scrub_response_body(json.dumps({"apiKey": f"abc...{PASSWORD}"}).encode(), JSON))
    assert PASSWORD not in json.dumps(out)


def test_empty_and_missing_text_is_safe():
    assert scrub_text(None) == ""
    assert scrub_text("") == ""
    assert scrub_text("Layer 1 of 11", []) == "Layer 1 of 11"
    assert scrub_response_body(b"", JSON) == b""
    assert scrub_response_body(b"   ", JSON) == b"   "
