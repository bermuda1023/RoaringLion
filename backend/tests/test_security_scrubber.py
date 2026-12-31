"""Security: the response scrubber hides real secrets and leaves business data alone.

Covers audit findings c-secrets-2, c-api-3, c-secrets-12 and c-secrets-15.
Each test shows the bad case is fixed and the real secret is still removed.
Tests use fake keys only and call the service directly, so they are fast.
"""

from __future__ import annotations

import json
import sys

import pytest

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.services import secret_redaction as sr
from app.services.secret_redaction import (
    is_credible_secret,
    is_secret_field,
    mask_secret,
    redact_preference,
    redact_secrets,
    scrub_response_body,
    scrub_text,
    stored_secret_values,
    strip_secret_values,
)

JSON = "application/json"
PREF_PREFIX = "sec-scrub-"

# A stored key with no vendor prefix, so only the stored-value search can find it.
API_KEY = "kraken-desk-9f8e7d6c5b4a39281706"
PASSWORD = "Winter-Storm-Cover-77!"
SHORT_PASSWORD = "Tr0ub4dor&3x"  # 12 characters

BUSINESS_TEXT = [
    "prog-ws-florida-27",
    "WS-US-FL-MIAMI",
    "WS-Florida 50m xs 50m",
    "wk-2027-01",
    "Risk-Bearer Re",
    "The reinsurer is the bearer of risk above the retention.",
    "bearer of risk",
    "sk-bratislava-windstorm-2027",
    "ws-us-fl-miami-dade-county-2027",
    "risk-transfer-programme-2027-florida",
]

REAL_SHAPES = [
    "sk-proj-Zx81kQp02LmNv77TyUi3OaB5cD9eF6gH",
    "sk-ant-api03-Qw3rTy8uIo1pAs5dFg7hJk9lZx2cVb4n",
    "xai-Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv1Wx2Yz3",
    "AIzaSyA-1234567890abcdefghijklmnopqrstu",
    "wk-Ab12Cd34Ef56Gh78Ij90Kl",
    "ws-Zy98Xw76Vu54Ts32Rq10Po",
    "krk_read_test_token_0123456789abcdef",
    "KRL1.eyJsaWNlbnNlZSI6IkFjbWUgUmUifQ.c2lnbmF0dXJlLXNpZ25hdHVyZS1zaWc",
]
BEARER_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF123456ghiJKL"


def _set_pref(key: str, value: object) -> None:
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, PREF_PREFIX + key)
        if row is None:
            db.add(DeskPreferenceRecord(pref_key=PREF_PREFIX + key, value_json=json.dumps(value)))
        else:
            row.value_json = json.dumps(value)
        db.commit()
    sr.invalidate_preference_secret_cache()


@pytest.fixture(autouse=True)
def _clean_prefs():
    yield
    with get_session() as db:
        for row in db.query(DeskPreferenceRecord).all():
            if row.pref_key.startswith(PREF_PREFIX):
                db.delete(row)
        db.commit()
    sr.invalidate_preference_secret_cache()


@pytest.fixture
def stored_secrets(monkeypatch):
    """A realistic set: a saved API key, a saved password and an operator password."""
    _set_pref("ai", {"provider": "OPENAI", "api_key": API_KEY})
    _set_pref("mail", {"smtp_password": PASSWORD, "host": "mail.example"})
    monkeypatch.setenv("RMS_RDM_PASSWORD", SHORT_PASSWORD)
    assert {API_KEY, PASSWORD, SHORT_PASSWORD} <= set(stored_secret_values())


def _body(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


# --- c-secrets-2: a short or numeric stored secret must not rewrite business data ---


def test_a_one_character_stored_secret_does_not_break_json_numbers():
    _set_pref("demo_password", "1")
    assert "1" in stored_secret_values()
    body = b'{"grossLoss": 1012.5, "layers": 11, "share": 0.1, "code": "1", "label": "Layer 1 of 11"}'
    out = scrub_response_body(body, JSON)
    assert out == body
    assert json.loads(out) == {"grossLoss": 1012.5, "layers": 11, "share": 0.1, "code": "1", "label": "Layer 1 of 11"}


def test_a_numeric_database_password_does_not_redact_a_year(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "2025")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://kraken:2025@db.internal:5432/kraken")
    assert "2025" in stored_secret_values()
    body = b'{"inceptionYear": 2025, "expiry": "2025-12-31", "uwYear": "2025", "premium": 120250.0}'
    out = scrub_response_body(body, JSON)
    assert out == body
    assert json.loads(out)["inceptionYear"] == 2025
    assert scrub_text("Policy year 2025 bound at 20:25") == "Policy year 2025 bound at 20:25"
    # The full connection string is still a credible secret and is still removed.
    leaked = scrub_text("could not connect to postgresql+psycopg://kraken:2025@db.internal:5432/kraken")
    assert "kraken:2025@" not in leaked


@pytest.mark.parametrize(
    "weak",
    ["1", "2025", "12345678", "2026-12-31", "20:25:00", "password", "hurricane", "aaaaaaaa1", "abc123", ""],
)
def test_weak_values_are_never_searched_for(weak):
    assert is_credible_secret(weak) is False
    text = f"Bound {weak} on the hurricane password page 12345678 at 2026-12-31 20:25:00 abc123 aaaaaaaa1"
    assert scrub_text(text, [weak]) == text


@pytest.mark.parametrize(
    "strong",
    [API_KEY, PASSWORD, SHORT_PASSWORD, "UltraSecretPgPass99!", "fake-mail-secret-value-999", "correct horse battery staple"],
)
def test_real_credentials_are_still_searched_for(strong):
    assert is_credible_secret(strong) is True
    assert strong not in scrub_text(f"login failed for {strong} on host", [strong])


def test_a_weak_saved_secret_cannot_rewrite_other_settings(monkeypatch):
    _set_pref("demo_password", "1")
    _set_pref("theme_secret", "dark")
    foreign = stored_secret_values()
    value = {"layout": "grid-12", "theme": "dark", "columns": "1", "count": 1}
    assert strip_secret_values(value, foreign) == value
    # A short secret set by the operator still cannot be copied whole into a setting.
    monkeypatch.setenv("MODAL_PROXY_TOKEN_SECRET", "ws-shrt")
    foreign = stored_secret_values()
    assert strip_secret_values("ws-shrt", foreign) == "••••"
    assert strip_secret_values("laws-shrted", foreign) == "laws-shrted"


def test_a_credible_saved_secret_is_stripped_from_a_copied_setting(stored_secrets):
    foreign = stored_secret_values()
    copied = strip_secret_values({"note": f"use {API_KEY} today", "n": 3}, foreign)
    assert API_KEY not in json.dumps(copied)
    assert copied["n"] == 3
    assert copied["note"].startswith("use ") and copied["note"].endswith(" today")


# --- c-api-3: ordinary identifiers and wording pass through unchanged ---


@pytest.mark.parametrize("text", BUSINESS_TEXT)
def test_business_identifiers_and_wording_are_unchanged(text, stored_secrets):
    assert scrub_text(text) == text
    assert redact_secrets(text) == text
    assert redact_secrets({"programmeId": text, "nodes": [{"label": text}]}) == {
        "programmeId": text,
        "nodes": [{"label": text}],
    }
    assert redact_preference("desk-note", text) == text
    body = _body({"programmeId": text, "nodes": [{"label": text, "limit": 50000000.0}], text: 1})
    assert scrub_response_body(body, JSON) == body
    csv = f"programme_id,label\n{text},{text}\n".encode("utf-8")
    assert scrub_response_body(csv, "text/csv") == csv
    assert sr.collect_secret_values({"label": text}) == []


@pytest.mark.parametrize("secret", REAL_SHAPES)
def test_real_credential_shapes_are_still_masked_without_being_stored(secret):
    assert secret not in scrub_text(f"upstream rejected key {secret}.")
    assert scrub_text(f"upstream rejected key {secret}.") == "upstream rejected key [redacted]."
    assert secret not in redact_secrets(f"key={secret}")
    assert secret not in json.dumps(redact_secrets({"detail": [f"bad key {secret}", {"msg": secret}]}))
    body = _body({"detail": f"bad key {secret} for host", "items": [{"msg": secret, "limit": 2500000.5}]})
    out = json.loads(scrub_response_body(body, JSON))
    assert out == {"detail": "bad key [redacted] for host", "items": [{"msg": "[redacted]", "limit": 2500000.5}]}
    assert secret.encode() not in scrub_response_body(f"error: {secret}\n".encode(), "text/plain")
    assert sr.collect_secret_values({"note": f"copied {secret}"}) == [secret]


def test_bearer_tokens_are_masked_and_the_word_bearer_is_not():
    header = f"Authorization: Bearer {BEARER_TOKEN}"
    assert scrub_text(header) == "Authorization: [redacted]"
    assert scrub_text(f"authorization: bearer {BEARER_TOKEN}") == "authorization: [redacted]"
    assert BEARER_TOKEN not in redact_secrets(header)
    out = scrub_response_body(_body({"echo": header, "wording": "bearer of risk"}), JSON)
    assert json.loads(out) == {"echo": "Authorization: [redacted]", "wording": "bearer of risk"}
    wording = "The bearer acknowledges the obligations of the Risk-Bearer under clause 12."
    assert scrub_text(wording) == wording


def test_a_modal_token_pair_is_masked_in_both_halves():
    pair = "wk-Ab12Cd34Ef56Gh78Ij90Kl.ws-Zy98Xw76Vu54Ts32Rq10Po"
    assert scrub_text(f"proxy said no to {pair}") == "proxy said no to [redacted].[redacted]"


# --- stored secrets are still removed from every kind of body ---


def test_stored_key_and_password_are_removed_from_json_strings_and_nested_objects(stored_secrets):
    payload = {
        "detail": f"provider refused key {API_KEY} for desk",
        "plain": API_KEY,
        "nested": {"deep": {"msg": f"smtp login failed: {PASSWORD}", "tries": 3}},
        "rows": [["ok", 1.5], [f"rdm password {SHORT_PASSWORD} rejected", 2]],
        "grossLoss": 1012.5,
        "inceptionYear": 2025,
        "bound": True,
        "broker": None,
    }
    out = scrub_response_body(_body(payload), JSON)
    for secret in (API_KEY, PASSWORD, SHORT_PASSWORD):
        assert secret.encode() not in out
    assert json.loads(out) == {
        "detail": "provider refused key [redacted] for desk",
        "plain": "[redacted]",
        "nested": {"deep": {"msg": "smtp login failed: [redacted]", "tries": 3}},
        "rows": [["ok", 1.5], ["rdm password [redacted] rejected", 2]],
        "grossLoss": 1012.5,
        "inceptionYear": 2025,
        "bound": True,
        "broker": None,
    }


def test_stored_secrets_are_removed_from_plain_text_bodies(stored_secrets):
    text = f"smtp: 535 auth failed for {PASSWORD}\nkey {API_KEY} refused\nyear 2025, loss 1012.5\n"
    out = scrub_response_body(text.encode(), "text/plain; charset=utf-8").decode()
    assert out == "smtp: 535 auth failed for [redacted]\nkey [redacted] refused\nyear 2025, loss 1012.5\n"
    csv = f"id,note\n1,{SHORT_PASSWORD}\n".encode()
    assert scrub_response_body(csv, "text/csv") == b"id,note\n1,[redacted]\n"
    assert scrub_text(f"login failed for {PASSWORD}") == "login failed for [redacted]"


def test_a_secret_written_with_json_escapes_is_still_removed(monkeypatch):
    tricky = 'Pa"ss\\word/2291-é'
    monkeypatch.setenv("RMS_RDM_PASSWORD", tricky)
    for ensure_ascii in (False, True):
        body = json.dumps({"detail": f"refused {tricky} twice", "n": 2}, ensure_ascii=ensure_ascii).encode("utf-8")
        out = json.loads(scrub_response_body(body, JSON))
        assert out == {"detail": "refused [redacted] twice", "n": 2}
    slashed = b'{"detail":"refused Pa\\"ss\\\\word\\/2291-\\u00e9 twice"}'
    assert json.loads(scrub_response_body(slashed, JSON)) == {"detail": "refused [redacted] twice"}


def test_secret_named_fields_are_masked_and_other_fields_are_kept(stored_secrets):
    payload = {
        "settings": {"apiKey": API_KEY, "smtp_password": PASSWORD, "host": "mail.example", "port": 587},
        "hasApiKey": True,
        "maskedApiKey": mask_secret(API_KEY),
        "nextPageToken": "page-2",
    }
    out = json.loads(scrub_response_body(_body(payload), JSON))
    assert out["settings"]["apiKey"] == mask_secret(API_KEY)
    assert out["settings"]["smtp_password"] == "••••"
    assert out["settings"]["host"] == "mail.example"
    assert out["settings"]["port"] == 587
    assert out["hasApiKey"] is True
    assert out["maskedApiKey"] == mask_secret(API_KEY)
    assert out["nextPageToken"] == "page-2"


def test_a_secret_used_as_a_json_key_is_removed_without_losing_entries(stored_secrets):
    body = _body({API_KEY: {"scopes": ["read"]}, "[redacted]": 2, "count": 2})
    out = scrub_response_body(body, JSON)
    assert API_KEY.encode() not in out
    parsed = json.loads(out)
    assert len(parsed) == 3
    assert parsed["count"] == 2
    assert parsed["[redacted]"] == 2
    assert {"scopes": ["read"]} in parsed.values()


# --- a body is never made worse ---


def test_clean_json_is_returned_byte_for_byte(stored_secrets):
    body = b'{ "a" : 1.50, "b":[1,2 ,3], "big": 1e400, "exact": 12345678901234567890.123456789, "u": "Z\xc3\xbcrich" }\n'
    assert scrub_response_body(body, JSON) is body


def test_a_rewritten_body_stays_valid_json_and_keeps_out_of_range_numbers(stored_secrets):
    body = f' {{"big": 1e400, "neg": -1E999, "n": 7, "note": "pw {PASSWORD}"}}\n'.encode()
    out = scrub_response_body(body, JSON).decode()
    assert PASSWORD not in out
    assert "Infinity" not in out and "NaN" not in out
    assert '"big": 1e400' in out and '"neg": -1E999' in out
    assert out.startswith(" {") and out.endswith("}\n")
    assert json.loads(out, parse_float=str) == {"big": "1e400", "neg": "-1E999", "n": 7, "note": "pw [redacted]"}


def test_bodies_that_cannot_be_parsed_are_not_made_worse(stored_secrets):
    broken = b'{"grossLoss": 1012.5, "inceptionYear": 2025,'
    assert scrub_response_body(broken, JSON) == broken
    leaky = f'{{"detail": "{PASSWORD}", '.encode()
    assert scrub_response_body(leaky, JSON) == b'{"detail": "[redacted]", '
    not_utf8 = b'{"name": "\xff\xfe"}'
    assert scrub_response_body(not_utf8, JSON) == not_utf8
    binary = b"%PDF-1.7 " + API_KEY.encode()
    assert scrub_response_body(binary, "application/pdf") is binary
    assert scrub_response_body(b"", JSON) == b""
    deep = b"[" * 20000 + b"]" * 20000
    assert scrub_response_body(deep, JSON) == deep


# --- c-secrets-12: the early exit is cheap and never changes the answer ---


def test_a_clean_body_is_not_parsed_and_the_secret_list_is_cached(stored_secrets, monkeypatch):
    rows = [{"layerId": f"layer-{i}", "grossLoss": i * 1.5, "inceptionYear": 2025} for i in range(2000)]
    body = _body({"items": rows})
    first = sr._searchable_secrets()
    assert sr._searchable_secrets()[0] is first[0]

    def no_parse(*_args, **_kwargs):
        raise AssertionError("a clean body must not be parsed")

    def no_query(*_args, **_kwargs):
        raise AssertionError("the secret list must come from the cache")

    monkeypatch.setattr(sr.json, "loads", no_parse)
    monkeypatch.setattr(sr, "collect_secret_values", no_query)
    monkeypatch.setattr(sr, "_read_environment_secret_values", no_query)
    assert scrub_response_body(body, JSON) is body
    assert scrub_response_body(b"date,loss\n2025-01-01,1012.5\n", "text/csv") == b"date,loss\n2025-01-01,1012.5\n"


def test_the_cache_follows_saved_settings_and_the_environment(monkeypatch):
    fresh = "fresh-desk-token-5521-qq"
    body = _body({"detail": f"refused {fresh}"})
    assert scrub_response_body(body, JSON) == body
    monkeypatch.setenv("KRAKEN_WORKER_SECRET", fresh)
    assert fresh.encode() not in scrub_response_body(body, JSON)
    monkeypatch.delenv("KRAKEN_WORKER_SECRET")
    assert scrub_response_body(body, JSON) == body
    _set_pref("desk", {"access_token": fresh})
    assert fresh.encode() not in scrub_response_body(body, JSON)


def test_the_keys_file_is_read_again_when_it_changes(tmp_path, monkeypatch):
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps([{"name": "a", "key": "first-service-key-0001"}]), encoding="utf-8")
    monkeypatch.setenv("KRAKEN_API_KEYS_FILE", str(keys_file))
    assert scrub_text("presented first-service-key-0001") == "presented [redacted]"
    keys_file.write_text(json.dumps([{"name": "b", "key": "second-service-key-000002"}]), encoding="utf-8")
    assert scrub_text("presented second-service-key-000002") == "presented [redacted]"


EARLY_EXIT_BODIES = [
    b'{"pass_word":"hunter2hunter2","n":1}',
    b'{"pass word":"hunter2hunter2"}',
    b'{"api\\tkey":"zzzzzzzzzzzzzzzzzzzz1234"}',
    b'{"api\\u004bey":"zzzzzzzzzzzzzzzzzzzz1234"}',
    '{"api\u212aey":"zzzzzzzzzzzzzzzzzzzz1234"}'.encode(),
    '{"AP\u0130KEY":"zzzzzzzzzzzzzzzzzzzz1234"}'.encode(),
    b'{"a.p.i.k.e.y":"zzzzzzzzzzzzzzzzzzzz1234","Access-Token":"abcdefgh12345678"}',
    b'{"k3y":"not a secret field","monkey":"banana","keyMetrics":[1,2]}',
    b'{"note":"line\\nsk-proj-Zx81kQp02LmNv77TyUi3OaB5cD9eF6gH"}',
    b'{"note":"\\u0073k-proj-Zx81kQp02LmNv77TyUi3OaB5cD9eF6gH"}',
    b'{"note":"Bearer\\teyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"}',
    b'{"note":"BEARER eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"}',
    b'{"note":"quote \\"kraken-desk-9f8e7d6c5b4a39281706\\" end","loss":-12.5e3}',
    b'{"note":"kraken-desk-9f8e7d6c5b4a39281706"}',
    b'{"region":"WS-US-FL-MIAMI","programmeId":"prog-ws-florida-27","loss":1012.5}',
    b'[1,2,3,{"x":null}]',
    b'"kraken-desk-9f8e7d6c5b4a39281706"',
    b"null",
]


@pytest.mark.parametrize("body", EARLY_EXIT_BODIES)
def test_the_early_exit_gives_the_same_answer_as_a_full_scrub(body, stored_secrets):
    everything = sr._string_scrubber(sr._PATTERN_TRIGGERS, True, sr._searchable_secrets()[0])
    text = body.decode("utf-8")
    full = sr._scrub_json_text(text, True, everything)
    assert full is not None
    assert scrub_response_body(body, JSON) == full.encode("utf-8")
    json.loads(scrub_response_body(body, JSON))


def test_every_secret_field_name_is_seen_by_the_early_exit():
    names = [
        "password", "smtp_password", "Passwd", "clientSecret", "apiKey", "api_key", "API-KEY", "licenseKey",
        "token", "accessToken", "refresh_token", "privateKey", "Authorization", "credential", "credentials",
        "desk_api_key", "x-auth-token", "db.password", "VERISK_SYNERGY_CLIENT_SECRET",
    ]
    for name in names:
        assert is_secret_field(name), name
        body = _body({name: "hunter2hunter2-hunter2"})
        assert sr._body_plan(body)[0] is True, name
        assert b"hunter2hunter2-hunter2" not in scrub_response_body(body, JSON), name
    # The only characters outside ASCII whose lower case holds an ASCII letter or digit.
    odd = [
        chr(cp)
        for cp in range(128, sys.maxunicode + 1)
        if any(ch.isascii() and ch.isalnum() for ch in chr(cp).lower())
    ]
    assert sorted(ch.encode("utf-8", "surrogatepass") for ch in odd) == sorted(sr._ODD_CASE_BYTES)


def test_a_400_kb_body_is_scrubbed_quickly(stored_secrets):
    import time

    rows = [
        {
            "layerId": f"layer-{i:05d}",
            "region": "WS-US-FL-MIAMI",
            "programmeId": f"prog-ws-florida-{i % 40}",
            "grossLoss": i * 1.25,
            "returnPeriods": [i * 0.5, i * 1.5, i * 2.5, i * 3.5],
            "note": "The reinsurer is the bearer of risk above the retention.",
        }
        for i in range(2200)
    ]
    body = _body({"items": rows, "detail": f"key {API_KEY} refused"})
    assert len(body) > 400_000
    best = float("inf")
    for _ in range(3):
        started = time.perf_counter()
        out = scrub_response_body(body, JSON)
        best = min(best, time.perf_counter() - started)
    parsed = json.loads(out)
    assert parsed["detail"] == "key [redacted] refused"
    assert parsed["items"] == rows
    # About 12 ms on a development machine. The bound only catches a return to whole-body rescans.
    assert best < 1.0


# --- c-secrets-15: masks show the last 4 characters at most, and nothing under 12 ---


@pytest.mark.parametrize("length", range(1, 24))
def test_masks_show_nothing_under_12_characters_and_only_the_last_4_under_24(length):
    secret = "".join("abcdefghijklmnopqrstuvwxyz"[i] for i in range(length))
    masked = mask_secret(secret)
    if length <= 12:
        assert masked == "••••"
    else:
        assert masked == "••••" + secret[-4:]
        assert secret[-5:] not in masked
        assert secret[:2] not in masked
    assert sr.looks_masked(masked)
    assert mask_secret(masked) == masked


def test_a_sixteen_character_password_no_longer_shows_half_of_itself():
    assert mask_secret("CorrectHorse1234") == "••••1234"
    assert "Corr" not in mask_secret("CorrectHorse1234")


def test_password_and_secret_fields_show_no_characters_at_all():
    long_password = "CorrectHorseBatteryStaple-2027"
    value = {
        "smtp_password": long_password,
        "clientSecret": long_password,
        "db": {"passwd": "CorrectHorse1234"},
        "apiKey": "kraken-desk-9f8e7d6c5b4a39281706",
        "host": "mail.example",
    }
    masked = redact_secrets(value)
    assert masked["smtp_password"] == "••••"
    assert masked["clientSecret"] == "••••"
    assert masked["db"]["passwd"] == "••••"
    assert masked["apiKey"].endswith("1706") and "kraken-desk-9f8e" not in masked["apiKey"]
    assert masked["host"] == "mail.example"
    assert redact_preference("vendor_password", long_password) == "••••"
    assert redact_preference("vendor_password", "") == ""
    out = json.loads(scrub_response_body(_body(value), JSON))
    assert out["smtp_password"] == "••••" and out["clientSecret"] == "••••" and out["db"]["passwd"] == "••••"
