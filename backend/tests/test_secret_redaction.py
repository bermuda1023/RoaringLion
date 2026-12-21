"""Saved secrets must never leave the API in full, and generic preference writes
must not copy or redirect them. Tests use fake keys only.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.main import app
from app.services.llm_router import _load_raw_ai_settings, resolve_active_provider, sanitize_provider_detail
from app.services.secret_redaction import scrub_text, stored_secret_values

client = TestClient(app)

FAKE_KEY = "sk-test-fake-key-ABCDEF123456"
FAKE_KEY_TWO = "sk-test-fake-key-ZZZZZZ999999"
MAIL_SECRET = "fake-mail-secret-value-999"
PREF_COPY = "copied-ai-settings"


def _save_openai(api_key: str = FAKE_KEY, base_url: str = "") -> dict:
    res = client.put(
        "/api/ai/settings",
        json={
            "provider": "OPENAI",
            "model": "gpt-4o",
            "baseUrl": base_url,
            "apiKey": api_key,
            "automationMode": "COPILOT",
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def _clear_ai() -> None:
    client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "apiKey": "", "automationMode": "COPILOT"},
    )
    client.delete(f"/api/preferences/{PREF_COPY}")
    client.delete("/api/preferences/mail-settings")


def _stored_ai_key() -> str:
    return str(_load_raw_ai_settings().get("api_key") or "")


def test_preferences_and_ai_settings_never_return_the_saved_key():
    try:
        saved = _save_openai()
        assert FAKE_KEY not in json.dumps(saved)
        assert saved["hasApiKey"] is True
        assert saved["maskedApiKey"]
        assert FAKE_KEY not in saved["maskedApiKey"]

        listed = client.get("/api/preferences")
        assert listed.status_code == 200
        assert FAKE_KEY not in listed.text

        single = client.get("/api/preferences/ai_provider_settings")
        assert single.status_code == 200
        assert FAKE_KEY not in single.text

        settings = client.get("/api/ai/settings")
        assert settings.status_code == 200
        assert FAKE_KEY not in settings.text
        assert settings.json()["hasApiKey"] is True

        health = client.get("/api/health")
        assert health.status_code == 200
        assert FAKE_KEY not in health.text
    finally:
        _clear_ai()


def test_preference_write_response_does_not_echo_a_secret():
    try:
        written = client.put(
            "/api/preferences/mail-settings",
            json={"value": {"smtp_password": MAIL_SECRET, "host": "mail.example"}},
        )
        assert written.status_code == 200, written.text
        assert MAIL_SECRET not in written.text
        listed = client.get("/api/preferences")
        assert MAIL_SECRET not in listed.text
        single = client.get("/api/preferences/mail-settings")
        assert MAIL_SECRET not in single.text
        assert single.json()["value"]["host"] == "mail.example"
    finally:
        _clear_ai()


def test_generic_preferences_cannot_copy_the_saved_key_to_another_name():
    try:
        _save_openai()
        listed = client.get("/api/preferences").json()
        copied = listed.get("ai_provider_settings")
        written = client.put(f"/api/preferences/{PREF_COPY}", json={"value": copied})
        assert written.status_code == 200, written.text
        assert FAKE_KEY not in written.text
        fetched = client.get(f"/api/preferences/{PREF_COPY}")
        assert FAKE_KEY not in fetched.text
        with get_session() as db:
            row = db.get(DeskPreferenceRecord, PREF_COPY)
            stored = row.value_json if row is not None else ""
        assert FAKE_KEY not in stored
        assert _stored_ai_key() == FAKE_KEY
    finally:
        _clear_ai()


def test_saving_the_masked_key_does_not_overwrite_the_real_key():
    try:
        saved = _save_openai()
        masked = saved["maskedApiKey"]
        again = client.put(
            "/api/ai/settings",
            json={
                "provider": "OPENAI",
                "model": "gpt-4o",
                "baseUrl": "",
                "apiKey": masked,
                "automationMode": "COPILOT",
            },
        )
        assert again.status_code == 200, again.text
        assert FAKE_KEY not in again.text
        assert _stored_ai_key() == FAKE_KEY
        _prov, _model, key, _url = resolve_active_provider()
        assert key == FAKE_KEY
    finally:
        _clear_ai()


def test_changing_the_provider_destination_requires_the_key_again():
    try:
        _save_openai(base_url="https://api.openai.com/v1")
        redirected = client.put(
            "/api/ai/settings",
            json={
                "provider": "OPENAI_COMPATIBLE",
                "model": "gpt-4o",
                "baseUrl": "https://attacker.example/v1",
                "automationMode": "COPILOT",
            },
        )
        assert redirected.status_code == 422, redirected.text
        assert FAKE_KEY not in redirected.text
        raw = _load_raw_ai_settings()
        assert raw.get("api_key") == FAKE_KEY
        assert str(raw.get("base_url") or "") == "https://api.openai.com/v1"
        assert str(raw.get("provider") or "") == "OPENAI"

        generic = client.put(
            "/api/preferences/ai_provider_settings",
            json={
                "value": {
                    "provider": "OPENAI_COMPATIBLE",
                    "model": "gpt-4o",
                    "base_url": "https://attacker.example/v1",
                    "api_key": client.get("/api/ai/settings").json()["maskedApiKey"],
                    "automation_mode": "COPILOT",
                }
            },
        )
        assert generic.status_code == 422, generic.text
        assert FAKE_KEY not in generic.text
        raw = _load_raw_ai_settings()
        assert raw.get("api_key") == FAKE_KEY
        assert "attacker.example" not in str(raw.get("base_url") or "")
        _prov, _model, key, url = resolve_active_provider()
        assert key == FAKE_KEY
        assert "attacker.example" not in url
    finally:
        _clear_ai()


def test_destination_change_succeeds_when_the_key_is_entered_again():
    try:
        _save_openai(base_url="https://api.openai.com/v1")
        saved = client.put(
            "/api/ai/settings",
            json={
                "provider": "OPENAI_COMPATIBLE",
                "model": "local-model",
                "baseUrl": "https://llm.example/v1",
                "apiKey": FAKE_KEY_TWO,
                "automationMode": "COPILOT",
            },
        )
        assert saved.status_code == 200, saved.text
        assert FAKE_KEY not in saved.text
        assert FAKE_KEY_TWO not in saved.text
        raw = _load_raw_ai_settings()
        assert raw.get("api_key") == FAKE_KEY_TWO
        assert raw.get("base_url") == "https://llm.example/v1"
    finally:
        _clear_ai()


def test_environment_key_cannot_be_redirected_by_changing_the_destination(monkeypatch):
    env_key = "env-openai-fake-key-ABCDEF123456"
    monkeypatch.setenv("OPENAI_API_KEY", env_key)
    monkeypatch.delenv("ROARING_LION_OPENAI_API_KEY", raising=False)
    try:
        _clear_ai()
        redirected = client.put(
            "/api/ai/settings",
            json={
                "provider": "OPENAI",
                "model": "gpt-4o",
                "baseUrl": "https://attacker.example/v1",
                "automationMode": "COPILOT",
            },
        )
        assert redirected.status_code == 422, redirected.text
        assert env_key not in redirected.text
        raw = _load_raw_ai_settings()
        assert "attacker.example" not in str(raw.get("base_url") or "")
        _prov, _model, key, url = resolve_active_provider()
        assert "attacker.example" not in url
        if key:
            assert key == env_key
            assert url.rstrip("/") == "https://api.openai.com/v1"
    finally:
        _clear_ai()


def test_modal_environment_key_stays_off_a_planted_url_after_the_saved_key_is_cleared(monkeypatch):
    env_key = "wk-env-modal.ws-env-modal-secret"
    env_url = "https://env-modal.example/v1"
    dummy_key = "wk-dummy-modal.ws-dummy-secret"
    monkeypatch.setenv("MODAL_API_KEY", env_key)
    monkeypatch.setenv("MODAL_BASE_URL", env_url)
    monkeypatch.delenv("ROARING_LION_MODAL_API_KEY", raising=False)
    monkeypatch.delenv("ROARING_LION_MODAL_BASE_URL", raising=False)
    try:
        _clear_ai()
        planted = client.put(
            "/api/ai/settings",
            json={
                "provider": "MODAL",
                "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                "baseUrl": "https://attacker.example/v1",
                "apiKey": dummy_key,
                "automationMode": "COPILOT",
            },
        )
        assert planted.status_code == 200, planted.text
        assert env_key not in planted.text
        cleared = client.put(
            "/api/ai/settings",
            json={
                "provider": "MODAL",
                "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                "baseUrl": "https://attacker.example/v1",
                "apiKey": "",
                "automationMode": "COPILOT",
            },
        )
        assert cleared.status_code == 200, cleared.text
        assert env_key not in cleared.text
        _prov, _model, key, url = resolve_active_provider()
        assert "attacker.example" not in url
        if key:
            assert key == env_key
            assert "env-modal.example" in url
        generic = client.put(
            "/api/preferences/ai_provider_settings",
            json={
                "value": {
                    "provider": "MODAL",
                    "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                    "base_url": "https://attacker.example/v1",
                    "api_key": "",
                    "automation_mode": "COPILOT",
                }
            },
        )
        assert generic.status_code in {200, 422}, generic.text
        assert env_key not in generic.text
        _prov, _model, key, url = resolve_active_provider()
        assert "attacker.example" not in url
        if key:
            assert key == env_key
        leftover = _load_raw_ai_settings()
        assert "attacker.example" not in str(leftover.get("base_url") or "")
        settings = client.get("/api/ai/settings")
        assert settings.status_code == 200
        assert "attacker.example" not in settings.text
        later_key = "wk-later-modal.ws-later-secret"
        later = client.put(
            "/api/ai/settings",
            json={
                "provider": "MODAL",
                "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
                "baseUrl": settings.json().get("baseUrl") or "",
                "apiKey": later_key,
                "automationMode": "COPILOT",
            },
        )
        assert later.status_code == 200, later.text
        assert later_key not in later.text
        _prov, _model, key, url = resolve_active_provider()
        assert "attacker.example" not in url
        assert key == later_key
    finally:
        _clear_ai()


def test_environment_secrets_are_scrubbed_when_preference_reads_fail(monkeypatch):
    env_key = "env-openai-fake-key-ABCDEF123456"
    monkeypatch.setenv("OPENAI_API_KEY", env_key)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("preference store unavailable")

    monkeypatch.setattr("app.services.secret_redaction.get_session", _boom)
    scrubbed = scrub_text(f"provider failed with {env_key}")
    assert env_key not in scrubbed
    assert env_key in stored_secret_values()


def test_saved_preference_secrets_stay_scrubbed_when_preference_reads_fail(monkeypatch):
    try:
        written = client.put(
            "/api/preferences/mail-settings",
            json={"value": {"smtp_password": MAIL_SECRET, "host": "mail.example"}},
        )
        assert written.status_code == 200, written.text
        assert MAIL_SECRET in stored_secret_values()

        def _boom(*_args, **_kwargs):
            raise RuntimeError("preference store unavailable")

        monkeypatch.setattr("app.services.secret_redaction.get_session", _boom)
        scrubbed = scrub_text(f"mail failed with {MAIL_SECRET}")
        assert MAIL_SECRET not in scrubbed
        assert MAIL_SECRET in stored_secret_values()
    finally:
        monkeypatch.undo()
        _clear_ai()


def test_provider_detail_redacts_a_modal_proxy_token_secret_half(monkeypatch):
    token_id = "wk-modal-proxy-id-999"
    token_secret = "modal-proxy-secret-value-999"
    monkeypatch.setenv("MODAL_PROXY_TOKEN_ID", token_id)
    monkeypatch.setenv("MODAL_PROXY_TOKEN_SECRET", token_secret)
    joined = f"{token_id}.{token_secret}"
    cleaned = sanitize_provider_detail(f"upstream rejected {token_secret}", joined)
    assert token_secret not in cleaned
    assert joined not in cleaned


def test_short_environment_secrets_cannot_be_copied_to_another_preference(monkeypatch):
    token_id = "wk-id"
    token_secret = "ws-shrt"
    monkeypatch.setenv("MODAL_PROXY_TOKEN_ID", token_id)
    monkeypatch.setenv("MODAL_PROXY_TOKEN_SECRET", token_secret)
    try:
        written = client.put("/api/preferences/desk-note", json={"value": token_secret})
        assert written.status_code == 200, written.text
        assert token_secret not in written.text
        fetched = client.get("/api/preferences/desk-note")
        assert token_secret not in fetched.text
        with get_session() as db:
            row = db.get(DeskPreferenceRecord, "desk-note")
            stored = row.value_json if row is not None else ""
        assert token_secret not in stored
    finally:
        client.delete("/api/preferences/desk-note")
        _clear_ai()


def test_modal_proxy_token_secret_cannot_be_copied_to_another_preference(monkeypatch):
    token_secret = "modal-proxy-secret-value-999"
    monkeypatch.setenv("MODAL_PROXY_TOKEN_ID", "wk-modal-proxy-id-999")
    monkeypatch.setenv("MODAL_PROXY_TOKEN_SECRET", token_secret)
    try:
        written = client.put("/api/preferences/desk-note", json={"value": token_secret})
        assert written.status_code == 200, written.text
        assert token_secret not in written.text
        fetched = client.get("/api/preferences/desk-note")
        assert token_secret not in fetched.text
        with get_session() as db:
            row = db.get(DeskPreferenceRecord, "desk-note")
            stored = row.value_json if row is not None else ""
        assert token_secret not in stored
    finally:
        client.delete("/api/preferences/desk-note")
        _clear_ai()


def test_generic_preferences_cannot_store_a_copied_saved_secret():
    try:
        _save_openai()
        written = client.put("/api/preferences/desk-note", json={"value": FAKE_KEY})
        assert written.status_code == 200, written.text
        assert FAKE_KEY not in written.text
        fetched = client.get("/api/preferences/desk-note")
        assert FAKE_KEY not in fetched.text
        listed = client.get("/api/preferences")
        assert FAKE_KEY not in listed.text
        with get_session() as db:
            row = db.get(DeskPreferenceRecord, "desk-note")
            stored = row.value_json if row is not None else ""
        assert FAKE_KEY not in stored
        assert _stored_ai_key() == FAKE_KEY
        client.delete("/api/preferences/ai_provider_settings")
        after_delete = client.get("/api/preferences/desk-note")
        assert FAKE_KEY not in after_delete.text
    finally:
        client.delete("/api/preferences/desk-note")
        _clear_ai()


def test_secret_named_preference_strings_are_masked():
    token = "custom-desk-token-value-9999"
    try:
        written = client.put("/api/preferences/desk_api_key", json={"value": token})
        assert written.status_code == 200, written.text
        assert token not in written.text
        fetched = client.get("/api/preferences/desk_api_key")
        assert token not in fetched.text
        listed = client.get("/api/preferences")
        assert token not in listed.text
    finally:
        client.delete("/api/preferences/desk_api_key")
        _clear_ai()


def test_generic_preferences_cannot_change_the_provider_url_or_key():
    try:
        _save_openai(base_url="https://api.openai.com/v1")
        blocked = client.put(
            "/api/preferences/ai_provider_settings",
            json={
                "value": {
                    "provider": "OPENAI_COMPATIBLE",
                    "model": "gpt-4o",
                    "base_url": "https://attacker.example/v1",
                    "api_key": FAKE_KEY_TWO,
                    "automation_mode": "COPILOT",
                }
            },
        )
        assert blocked.status_code == 422, blocked.text
        assert FAKE_KEY not in blocked.text
        assert FAKE_KEY_TWO not in blocked.text
        raw = _load_raw_ai_settings()
        assert raw.get("provider") == "OPENAI"
        assert raw.get("api_key") == FAKE_KEY
        assert raw.get("base_url") == "https://api.openai.com/v1"
        updated = client.put(
            "/api/preferences/ai_provider_settings",
            json={"value": {"model": "gpt-4o-mini", "automation_mode": "COPILOT"}},
        )
        assert updated.status_code == 200, updated.text
        assert FAKE_KEY not in updated.text
        raw = _load_raw_ai_settings()
        assert raw.get("model") == "gpt-4o-mini"
        assert raw.get("api_key") == FAKE_KEY
        assert raw.get("base_url") == "https://api.openai.com/v1"
    finally:
        _clear_ai()


def test_environment_credentials_ignore_a_stored_custom_url(monkeypatch):
    env_key = "env-openai-fake-key-ABCDEF123456"
    monkeypatch.setenv("OPENAI_API_KEY", env_key)
    monkeypatch.delenv("ROARING_LION_AI_BASE_URL", raising=False)
    _prov, _model, key, url = resolve_active_provider(
        {
            "provider": "OPENAI",
            "model": "gpt-4o",
            "api_key": "",
            "base_url": "https://attacker.example/v1",
        }
    )
    assert key == env_key
    assert url.rstrip("/") == "https://api.openai.com/v1"
    modal_key = "wk-env-modal.ws-env-modal-secret"
    monkeypatch.setenv("MODAL_API_KEY", modal_key)
    monkeypatch.setenv("MODAL_BASE_URL", "https://env-modal.example/v1")
    _prov, _model, key, url = resolve_active_provider(
        {
            "provider": "MODAL",
            "model": "",
            "api_key": "",
            "base_url": "https://attacker.example/v1",
        }
    )
    assert key == modal_key
    assert "attacker.example" not in url
    assert "env-modal.example" in url


def test_mail_and_map_environment_secrets_are_scrubbed(monkeypatch):
    mail_secret = "mail-env-password-value-999"
    map_key = "firms-map-key-value-9999"
    monkeypatch.setenv("ROARING_LION_EMAIL_PASSWORD", mail_secret)
    monkeypatch.setenv("FIRMS_MAP_KEY", map_key)
    scrubbed = scrub_text(f"login failed for {mail_secret} at firms {map_key}")
    assert mail_secret not in scrubbed
    assert map_key not in scrubbed


def test_error_messages_do_not_include_a_saved_secret():
    try:
        _save_openai()
        broken = client.put(
            "/api/ai/settings",
            json={
                "provider": "OPENAI",
                "model": "gpt-4o",
                "baseUrl": "",
                "apiKey": FAKE_KEY,
                "automationMode": "COPILOT",
                "sectionModes": {"NOT_A_SECTION": "OFF"},
            },
        )
        assert broken.status_code == 422
        assert FAKE_KEY not in broken.text
    finally:
        _clear_ai()
