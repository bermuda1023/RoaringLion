"""xAI Grok is a settings provider. Tests never call the live API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.services import llm_router
from app.services.llm_router import GROK_BASE_URL, complete_json_agnostic, resolve_active_provider

client = TestClient(app)


def _put(**extra) -> dict:
    body = {
        "provider": "GROK",
        "model": "grok-4",
        "baseUrl": "https://example.invalid/v1",
        "automationMode": "COPILOT",
    }
    body.update(extra)
    res = client.put("/api/ai/settings", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def test_grok_without_a_saved_key_is_not_configured(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    monkeypatch.setenv("OPENAI_API_KEY", "env-openai-key")
    monkeypatch.setenv("ROARING_LION_AI_PROVIDER", "GROK")
    provider, model, key, url = resolve_active_provider(
        {"provider": "GROK", "model": "", "api_key": "", "base_url": "https://example.invalid/v1"}
    )
    assert (provider, model, key, url) == ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", "")


def test_grok_with_a_saved_key_uses_the_xai_chat_endpoint(monkeypatch):
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"headline": "Line", "answer": "USD 85m"}'}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = json
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4", "xai-test-key-1234", GROK_BASE_URL),
    )
    parsed, provider, model = complete_json_agnostic(system_prompt="Answer.", user_payload={"question": "line size"})
    assert provider == "GROK"
    assert model == "grok-4"
    assert parsed == {"headline": "Line", "answer": "USD 85m"}
    assert captured["url"] == "https://api.x.ai/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer xai-test-key-1234"
    assert captured["body"]["model"] == "grok-4"
    assert "temperature" not in captured["body"]
    assert "response_format" not in captured["body"]
    assert "example.invalid" not in captured["url"]


def _clear_settings() -> None:
    client.put(
        "/api/ai/settings",
        json={"provider": "AUTO", "model": "", "baseUrl": "", "apiKey": "", "automationMode": "COPILOT"},
    )


def test_saved_grok_key_is_sent_on_ask_and_a_prose_reply_is_kept(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    captured: list[dict] = []

    class Response:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "Your line on Farmers is USD 85m."},
                            ],
                            "reasoning_content": "not the answer",
                        }
                    }
                ]
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.append(
            {
                "url": url,
                "auth": (headers or {}).get("Authorization"),
                "model": (json or {}).get("model"),
                "temperature": (json or {}).get("temperature", "ABSENT"),
                "timeout": timeout,
            }
        )
        return Response()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        saved = _put(apiKey="xai-test-key-1234", model="grok-4")
        assert saved["provider"] == "GROK"
        assert saved["hasApiKey"] is True
        assert saved["activeResolvedProvider"] == "GROK"
        asked = client.post("/api/ai/ask", json={"question": "whats my line on farmers"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["providerUsed"] == "GROK"
        assert body["modelUsed"] == "grok-4"
        assert body["sourcedFallback"] is False
        assert body["answer"] == "Your line on Farmers is USD 85m."
        assert "No provider response was available" not in body["answer"]
        assert len(captured) == 1
        assert captured[0]["url"] == "https://api.x.ai/v1/chat/completions"
        assert captured[0]["auth"] == "Bearer xai-test-key-1234"
        assert captured[0]["model"] == "grok-4"
        assert captured[0]["temperature"] == "ABSENT"
        assert captured[0]["timeout"] >= 60
        assert "generativelanguage" not in captured[0]["url"]
    finally:
        _clear_settings()


def test_auto_detect_uses_a_saved_key_when_the_model_is_grok(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    captured: list[str] = []

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"headline": "Farmers", "answer": "Signed line USD 85m."}'}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.append(url)
        assert (headers or {}).get("Authorization") == "Bearer xai-test-key-1234"
        return Response()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        _put(provider="AUTO", model="grok-4", apiKey="xai-test-key-1234")
        asked = client.post("/api/ai/ask", json={"question": "whats my line on farmers"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["providerUsed"] == "GROK"
        assert body["sourcedFallback"] is False
        assert body["answer"] == "Signed line USD 85m."
        assert captured == ["https://api.x.ai/v1/chat/completions"]
    finally:
        _clear_settings()


def test_blank_key_keeps_the_saved_grok_key_and_a_missing_key_stays_on_platform_data(monkeypatch):
    calls: list[str] = []

    def refuse_live_call(*_args, **_kwargs):
        calls.append("post")
        raise AssertionError("the live Grok API must not be called")

    monkeypatch.setattr("app.services.llm_router.httpx.post", refuse_live_call)
    try:
        saved = _put(apiKey="xai-test-key-1234")
        assert saved["provider"] == "GROK"
        assert saved["hasApiKey"] is True
        assert saved["maskedApiKey"].endswith("1234")
        assert "xai-test-key-1234" not in saved["maskedApiKey"]

        kept = _put(apiKey=None, model="grok-4")
        assert kept["hasApiKey"] is True
        assert kept["provider"] == "GROK"
        provider, model, key, url = resolve_active_provider()
        assert provider == "GROK"
        assert model == "grok-4"
        assert key == "xai-test-key-1234"
        assert url == GROK_BASE_URL

        cleared = _put(apiKey="")
        assert cleared["hasApiKey"] is False
        assert cleared["activeResolvedProvider"] == "DATA_SYNTHESIS"
        asked = client.post("/api/ai/ask", json={"question": "what is our line size for Farmers last year"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["providerUsed"] == "DATA_SYNTHESIS"
        assert body["sourcedFallback"] is True
        assert "No provider is configured" in body["answer"]
        assert calls == []
    finally:
        client.put(
            "/api/ai/settings",
            json={"provider": "AUTO", "model": "", "baseUrl": "", "apiKey": "", "automationMode": "COPILOT"},
        )


def _forbid_location_reads(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("location rows were read")

    monkeypatch.setattr("app.exposure.overlays.industry_rows_by_state", _boom)
    monkeypatch.setattr("app.exposure.hurricane_impact.county_geo", _boom)
    monkeypatch.setattr("app.exposure.catalog.anchor_state_tiv", _boom)
    monkeypatch.setattr("app.services.kraken_ask.anchor_state_tiv", _boom)


def test_book_row_keeps_stored_calcs_and_leaves_location_nodes_out():
    import json

    from app.models.domain import GraphNodeSpec
    from app.models.phase1 import ContractFull
    from app.services.kraken_platform_ask import _book_row

    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Calc Cedar Re",
            "programmeName": "Calc Cedar XL",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 77.0,
            "attachment": 20.0,
            "depositPremium": 8.0,
            "rol": 0.125,
            "writtenLine": 0.4,
            "signedLine": 0.33,
            "brokeragePct": 0.1,
            "currency": "USD",
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    programme = ContractFull.model_validate(created.json())
    programme.graph.nodes.append(
        GraphNodeSpec(
            node_id="price-1",
            node_type="PRICING_OUTPUT",
            label="Stored price",
            params={"expectedLoss": 4.2, "technicalPrice": 9.1, "counties": ["FL"]},
        )
    )
    programme.graph.nodes.append(
        GraphNodeSpec(
            node_id="loc-1",
            node_type="LOSS_SOURCE",
            label="Locations",
            params={"limit": 999, "counties": ["Miami"]},
        )
    )
    row = _book_row(programme)
    dumped = json.dumps(row)
    assert row["status"] == "QUOTED"
    assert row["limitM"] == 77.0
    assert row["signedLine"] == 0.33
    assert row["rateOnLine"] == 0.125
    calc = next(item for item in row["storedCalcs"] if item.get("label") == "Stored price")
    assert calc["expectedLoss"] == 4.2
    assert calc["technicalPrice"] == 9.1
    assert "counties" not in dumped
    assert "Miami" not in dumped
    assert "999" not in dumped


def test_free_form_question_returns_grok_prose_not_a_tool_trace(monkeypatch):
    import json

    _forbid_location_reads(monkeypatch)
    prose = "Cedar sits on the book as a quoted programme. A figure that is not in the book is not stored."
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": prose}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["body"] = json
        captured["auth"] = (headers or {}).get("Authorization")
        return Response()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        _put(apiKey="xai-test-key-1234", model="grok-4")
        created = client.post(
            "/api/contracts",
            json={
                "cedentName": "Freeform Cedar Re",
                "programmeName": "Freeform Cedar XL",
                "treatyYear": 2027,
                "renewalPeriod": "J27",
                "office": "BDA",
                "underwriter": "Lead Underwriter",
                "broker": "Broker A",
                "status": "QUOTED",
                "direction": "ASSUMED",
                "structure": "OCC_XL",
                "limit": 77.0,
                "attachment": 20.0,
                "depositPremium": 8.0,
                "rol": 0.125,
                "writtenLine": 0.4,
                "signedLine": 0.33,
                "brokeragePct": 0.1,
                "currency": "USD",
                "regionPerils": ["US-FL-WS"],
                "perils": ["WS"],
            },
        )
        assert created.status_code == 200, created.text
        asked = client.post(
            "/api/ai/ask",
            json={"question": "how should we think about the cedar submission this year"},
        )
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["providerUsed"] == "GROK"
        assert body["modelUsed"] == "grok-4"
        assert body["sourcedFallback"] is False
        assert body["answer"] == prose
        assert "Data-only" not in body["answer"]
        assert "Portfolio contribution" not in body["answer"]
        assert "line_size" not in body["answer"]
        assert "tool" not in body["answer"].lower()
        sent = captured["body"]
        assert captured["url"] == "https://api.x.ai/v1/chat/completions"
        assert captured["auth"] == "Bearer xai-test-key-1234"
        assert "tools" not in sent
        assert "tool_choice" not in sent
        system = sent["messages"][0]["content"]
        assert "own words" in system
        assert "not stored" in system
        assert "Respond strictly with valid JSON" not in system
        user = json.loads(sent["messages"][1]["content"])
        assert "facts" not in user
        assert "lineSizeM" not in sent["messages"][1]["content"]
        assert "locationRows" not in sent["messages"][1]["content"]
        match = next(row for row in user["book"] if row["programmeName"] == "Freeform Cedar XL")
        assert match["status"] == "QUOTED"
        assert match["limitM"] == 77.0
        assert match["signedLine"] == 0.33
        assert match["rateOnLine"] == 0.125
        assert "storedCalcResults" in user
    finally:
        _clear_settings()


def test_grok_tool_call_is_not_returned_as_the_answer(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "line_size", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            }

    monkeypatch.setattr(
        "app.services.llm_router.httpx.post",
        lambda *args, **kwargs: Response(),
    )
    try:
        _put(apiKey="xai-test-key-1234", model="grok-4")
        asked = client.post("/api/ai/ask", json={"question": "what is the 100 year loss on the book"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["providerUsed"] == "GROK"
        assert body["sourcedFallback"] is False
        assert "line_size" not in body["answer"]
        assert "tool_calls" not in body["answer"]
        assert "Data-only" not in body["answer"]
        assert "No figure was invented" in body["answer"]
    finally:
        _clear_settings()
