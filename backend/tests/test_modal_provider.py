"""Modal is an optional settings provider. Tests never call the live API."""

from __future__ import annotations

import base64

from fastapi.testclient import TestClient

from app.main import app
from app.services import llm_router
from app.services.llm_router import (
    DEFAULT_MODELS,
    complete_json_agnostic,
    modal_chat_target,
    modal_model_accepts_images,
    normalize_modal_base_url,
    resolve_active_provider,
)

client = TestClient(app)

ENDPOINT = "https://example.us-west.modal.direct"
TOKEN = "wk-test-token.ws-test-secret"
FLASH = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
TEXT_ONLY = "Qwen/Qwen3.8-2.4T-A95B"


def _clear_settings() -> None:
    client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "apiKey": "", "automationMode": "COPILOT"},
    )


def _section_modes() -> dict[str, str]:
    return {key: "OFF" for key in llm_router.SECTION_KEYS} | {"EXPOSURE_TIV": "ON_NEW_FILES"}


def test_modal_url_normalization_appends_v1_once():
    assert normalize_modal_base_url(ENDPOINT) == f"{ENDPOINT}/v1"
    assert normalize_modal_base_url(f"{ENDPOINT}/v1") == f"{ENDPOINT}/v1"
    assert normalize_modal_base_url(f"{ENDPOINT}/v1/") == f"{ENDPOINT}/v1"
    assert normalize_modal_base_url(f"{ENDPOINT}/v1/chat/completions") == f"{ENDPOINT}/v1"
    assert normalize_modal_base_url("") == ""
    url, headers = modal_chat_target(ENDPOINT, TOKEN)
    assert url == f"{ENDPOINT}/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"] == "application/json"


def test_modal_catalog_default_accepts_images_and_qwen_max_does_not():
    assert DEFAULT_MODELS["MODAL"] == FLASH
    assert modal_model_accepts_images(FLASH) is True
    assert modal_model_accepts_images("zai-org/GLM-5.4") is True
    assert modal_model_accepts_images(TEXT_ONLY) is False
    assert modal_model_accepts_images("my-own-vllm") is True
    ids = [row["id"] for row in llm_router.MODAL_MODEL_CATALOG]
    assert ids[0] == FLASH
    assert TEXT_ONLY in ids


def test_saved_modal_key_and_url_do_not_use_another_providers_model(monkeypatch):
    monkeypatch.setenv("ROARING_LION_AI_MODEL", "grok-4")
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    provider, model, key, url = resolve_active_provider(
        {
            "provider": "MODAL",
            "model": "zai-org/GLM-5.4",
            "api_key": TOKEN,
            "base_url": ENDPOINT,
        }
    )
    assert (provider, model, key, url) == ("MODAL", "zai-org/GLM-5.4", TOKEN, f"{ENDPOINT}/v1")


def test_blank_modal_model_uses_the_documented_default_not_a_generic_env_model(monkeypatch):
    monkeypatch.setenv("ROARING_LION_AI_MODEL", "grok-4")
    monkeypatch.setenv("MODAL_API_KEY", "wk-from-env.ws-from-env")
    monkeypatch.setenv("MODAL_BASE_URL", ENDPOINT)
    provider, model, key, url = resolve_active_provider(
        {"provider": "MODAL", "model": "", "api_key": "", "base_url": f"{ENDPOINT}/v1"}
    )
    assert provider == "MODAL"
    assert model == FLASH
    assert key == "wk-from-env.ws-from-env"
    assert url == f"{ENDPOINT}/v1"


def test_proxy_token_pair_and_modal_base_url_env(monkeypatch):
    monkeypatch.delenv("MODAL_API_KEY", raising=False)
    monkeypatch.delenv("ROARING_LION_MODAL_API_KEY", raising=False)
    monkeypatch.setenv("MODAL_PROXY_TOKEN_ID", "wk-id")
    monkeypatch.setenv("MODAL_PROXY_TOKEN_SECRET", "ws-secret")
    monkeypatch.setenv("MODAL_BASE_URL", ENDPOINT)
    provider, model, key, url = resolve_active_provider(
        {"provider": "MODAL", "model": "", "api_key": "", "base_url": ""}
    )
    assert (provider, model, key, url) == ("MODAL", FLASH, "wk-id.ws-secret", f"{ENDPOINT}/v1")


def test_saved_key_beats_env_and_a_missing_url_stays_unconfigured(monkeypatch):
    monkeypatch.setenv("MODAL_API_KEY", "wk-env.ws-env")
    monkeypatch.setenv("MODAL_BASE_URL", "https://env.modal.direct")
    provider, model, key, url = resolve_active_provider(
        {"provider": "MODAL", "model": FLASH, "api_key": TOKEN, "base_url": ENDPOINT}
    )
    assert key == TOKEN
    assert url == f"{ENDPOINT}/v1"
    assert model == FLASH
    assert provider == "MODAL"

    monkeypatch.delenv("MODAL_BASE_URL", raising=False)
    monkeypatch.delenv("ROARING_LION_MODAL_BASE_URL", raising=False)
    monkeypatch.delenv("ROARING_LION_AI_BASE_URL", raising=False)
    unconfigured = resolve_active_provider(
        {"provider": "MODAL", "model": FLASH, "api_key": TOKEN, "base_url": ""}
    )
    assert unconfigured[0] == "DATA_SYNTHESIS"


def test_modal_env_does_not_replace_the_configured_provider_or_model(monkeypatch):
    monkeypatch.setenv("MODAL_API_KEY", TOKEN)
    monkeypatch.setenv("MODAL_BASE_URL", ENDPOINT)
    monkeypatch.setenv("ROARING_LION_AI_PROVIDER", "MODAL")
    monkeypatch.setenv("ROARING_LION_AI_MODEL", FLASH)
    provider, model, key, url = resolve_active_provider(
        {
            "provider": "GEMINI",
            "model": "gemini-2.5-flash",
            "api_key": "AIza-saved-key",
            "base_url": "",
        }
    )
    assert provider == "GEMINI"
    assert model == "gemini-2.5-flash"
    assert key == "AIza-saved-key"
    assert "modal" not in url

    auto = resolve_active_provider({"provider": "AUTO", "model": "", "api_key": "", "base_url": ""})
    assert auto[0] != "MODAL"


def test_modal_chat_posts_openai_compatible_json_with_page_images(monkeypatch):
    captured: list[dict] = []

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"headline": "Slip", "answer": "USD 85m"}'}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.append({"url": url, "headers": headers, "body": json, "timeout": timeout})
        return Response()

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("MODAL", FLASH, TOKEN, f"{ENDPOINT}/v1"),
    )
    png = b"\x89PNG\r\n" + b"x" * 16
    parsed, provider, model = complete_json_agnostic(
        system_prompt="Read the page.",
        user_payload={"text": "layer limit 85"},
        images=[("image/png", png)],
    )
    assert (provider, model, parsed) == ("MODAL", FLASH, {"headline": "Slip", "answer": "USD 85m"})
    assert len(captured) == 1
    call = captured[0]
    assert call["url"] == f"{ENDPOINT}/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    body = call["body"]
    assert body["model"] == FLASH
    assert body["temperature"] == 0.2
    assert "response_format" not in body
    assert "Respond strictly with valid JSON." in body["messages"][0]["content"]
    image = next(part for part in body["messages"][1]["content"] if part.get("type") == "image_url")
    assert set(image["image_url"]) == {"url"}
    encoded = base64.b64encode(png).decode("ascii")
    assert image["image_url"]["url"] == f"data:image/png;base64,{encoded}"


def test_text_only_modal_model_keeps_extracted_text_and_drops_images(monkeypatch):
    captured: list[dict] = []

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"answer": "from the sheet"}'}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.append(json)
        return Response()

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("MODAL", TEXT_ONLY, TOKEN, f"{ENDPOINT}/v1"),
    )
    parsed, provider, model = complete_json_agnostic(
        system_prompt="Read the workbook.",
        user_payload={"text": "TIV 1200"},
        images=[("image/png", b"\x89PNG")],
    )
    assert provider == "MODAL"
    assert model == TEXT_ONLY
    assert parsed == {"answer": "from the sheet"}
    assert captured[0]["messages"][1]["content"] == '{"text": "TIV 1200"}'
    assert captured[0]["model"] == TEXT_ONLY


def test_modal_retries_without_images_when_the_model_refuses_them(monkeypatch):
    calls: list[dict] = []

    class Response:
        def __init__(self, status: int, payload: dict):
            self.status_code = status
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        if len(calls) == 1:
            return Response(400, {"error": {"message": "image input is not supported for this model"}})
        return Response(200, {"choices": [{"message": {"content": '{"answer": "text only"}'}}]})

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("MODAL", "custom/endpoint-model", TOKEN, f"{ENDPOINT}/v1"),
    )
    parsed, provider, _model = complete_json_agnostic(
        system_prompt="Read.",
        user_payload={"text": "slip text"},
        images=[("image/jpeg", b"\xff\xd8\xff")],
    )
    assert provider == "MODAL"
    assert parsed == {"answer": "text only"}
    assert len(calls) == 2
    assert isinstance(calls[0]["messages"][1]["content"], list)
    assert calls[1]["messages"][1]["content"] == '{"text": "slip text"}'
    assert llm_router.consume_provider_error() == ""


def test_settings_api_persists_modal_without_changing_an_existing_provider(monkeypatch):
    monkeypatch.setenv("MODAL_API_KEY", "wk-should-not-win.ws-should-not-win")
    monkeypatch.setenv("MODAL_BASE_URL", "https://env-should-not-win.modal.direct")
    modes = _section_modes()
    try:
        saved_gemini = client.put(
            "/api/ai/settings",
            json={
                "provider": "GEMINI",
                "model": "gemini-2.5-flash",
                "baseUrl": "",
                "apiKey": "AIza-saved-key-9999",
                "automationMode": "COPILOT",
                "sectionModes": modes,
            },
        )
        assert saved_gemini.status_code == 200, saved_gemini.text
        current = client.get("/api/ai/settings")
        assert current.status_code == 200
        body = current.json()
        assert body["provider"] == "GEMINI"
        assert body["model"] == "gemini-2.5-flash"
        assert body["activeResolvedProvider"] == "GEMINI"
        assert body["sectionModes"]["EXPOSURE_TIV"] == "ON_NEW_FILES"

        saved_modal = client.put(
            "/api/ai/settings",
            json={
                "provider": "MODAL",
                "model": "zai-org/GLM-5.3-Flash",
                "baseUrl": ENDPOINT,
                "apiKey": TOKEN,
                "automationMode": "COPILOT",
            },
        )
        assert saved_modal.status_code == 200, saved_modal.text
        modal = saved_modal.json()
        assert modal["provider"] == "MODAL"
        assert modal["model"] == "zai-org/GLM-5.3-Flash"
        assert modal["baseUrl"] == ENDPOINT
        assert modal["hasApiKey"] is True
        assert modal["activeResolvedProvider"] == "MODAL"
        assert modal["maskedApiKey"].startswith("wk-t")
        assert TOKEN not in modal["maskedApiKey"]
        assert modal["sectionModes"]["EXPOSURE_TIV"] == "ON_NEW_FILES"
        assert "sectionInstructions" in modal

        again = client.get("/api/ai/settings").json()
        assert again["provider"] == "MODAL"
        assert again["model"] == "zai-org/GLM-5.3-Flash"
        assert again["baseUrl"] == ENDPOINT
    finally:
        _clear_settings()


def test_modal_key_stays_visible_when_the_url_is_still_blank(monkeypatch):
    monkeypatch.delenv("MODAL_BASE_URL", raising=False)
    monkeypatch.delenv("ROARING_LION_MODAL_BASE_URL", raising=False)
    monkeypatch.delenv("ROARING_LION_AI_BASE_URL", raising=False)
    try:
        saved = client.put(
            "/api/ai/settings",
            json={
                "provider": "MODAL",
                "model": FLASH,
                "baseUrl": "",
                "apiKey": TOKEN,
                "automationMode": "COPILOT",
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["provider"] == "MODAL"
        assert body["model"] == FLASH
        assert body["hasApiKey"] is True
        assert body["activeResolvedProvider"] == "DATA_SYNTHESIS"
        assert body["maskedApiKey"]
    finally:
        _clear_settings()
