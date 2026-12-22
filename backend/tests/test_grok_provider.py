"""xAI Grok is a settings provider. Tests never call the live API."""

from __future__ import annotations

import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import llm_router
from app.services.llm_router import GROK_BASE_URL, complete_json_agnostic, resolve_active_provider

client = TestClient(app)


@pytest.fixture(autouse=True)
def _remove_programmes_created_here():
    before = {row["programmeId"] for row in client.get("/api/contracts").json()}
    yield
    for row in client.get("/api/contracts").json():
        if row["programmeId"] not in before:
            client.delete(
                f"/api/contracts/{row['programmeId']}",
                params={"purgeCompletely": True, "forceBound": True},
            )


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
        assert isinstance(captured[0]["timeout"], httpx.Timeout)
        assert captured[0]["timeout"].read is None
        assert captured[0]["timeout"].connect == 30.0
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


def test_unstored_figure_runs_the_programme_layer_calculation(monkeypatch):
    import json

    _forbid_location_reads(monkeypatch)
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Engine Cedar Re",
            "programmeName": "Engine Cedar XL",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 8.0,
            "rol": 0.2,
            "writtenLine": 0.5,
            "signedLine": 0.4,
            "brokeragePct": 0.1,
            "currency": "USD",
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    programme = created.json()
    programme_id = programme["programmeId"]
    calls: list[dict] = []

    class Response:
        def __init__(self, content: str):
            self.status_code = 200
            self._content = content

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        import json as json_lib

        calls.append({"url": url, "body": json, "auth": (headers or {}).get("Authorization")})
        if len(calls) == 1:
            return Response(
                '{"calculation":"programme_dag","programmeId":"%s","view":"ADJUSTED"}' % programme_id
            )
        user = json_lib.loads(json["messages"][1]["content"])
        nodes = user["calculationResult"]["result"]["views"]["ADJUSTED"]
        expected_loss = next(node["el"] for node in nodes if node["nodeId"] == f"out-{programme_id}")
        return Response(f"The layer calculation gives an expected loss of {expected_loss} million.")

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        _put(apiKey="xai-test-key-1234", model="grok-4")
        asked = client.post(
            "/api/ai/ask",
            json={"question": "what expected loss does the engine give for engine cedar"},
        )
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert len(calls) == 2
        first = json.loads(calls[0]["body"]["messages"][1]["content"])
        second = json.loads(calls[1]["body"]["messages"][1]["content"])
        cedar = next(row for row in first["book"] if row["programmeId"] == programme_id)
        assert "storedCalcs" not in cedar
        assert "calculationResult" not in first
        assert "tools" not in calls[0]["body"]
        assert "tools" not in calls[1]["body"]
        assert calls[0]["url"] == "https://api.x.ai/v1/chat/completions"
        assert calls[1]["url"] == "https://api.x.ai/v1/chat/completions"
        assert calls[0]["auth"] == "Bearer xai-test-key-1234"
        result = second["calculationResult"]
        assert result["calculation"] == "programme_dag"
        assert "missing" not in result
        assert "epByRegion" not in json.dumps(result)
        assert "locationRows" not in json.dumps(second)
        sent_loss = next(
            node["el"] for node in result["result"]["views"]["ADJUSTED"] if node["nodeId"] == f"out-{programme_id}"
        )
        evaluated = client.post(f"/api/programmes/{programme_id}/evaluate")
        assert evaluated.status_code == 200, evaluated.text
        engine_loss = next(
            node["el"] for node in evaluated.json()["views"]["ADJUSTED"] if node["nodeId"] == f"out-{programme_id}"
        )
        assert abs(sent_loss - engine_loss) < 1e-5
        assert body["providerUsed"] == "GROK"
        assert body["sourcedFallback"] is False
        assert body["answer"] == f"The layer calculation gives an expected loss of {sent_loss} million."
        assert "Data-only" not in body["answer"]
        assert str(sent_loss) in body["answer"]
    finally:
        _clear_settings()


def test_missing_programme_is_named_and_no_figure_is_invented(monkeypatch):
    import json

    calls: list[dict] = []

    class Response:
        def __init__(self, content: str):
            self.status_code = 200
            self._content = content

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        import json as json_lib

        calls.append(json)
        if len(calls) == 1:
            return Response('{"calculation":"programme_dag","programmeId":null}')
        user = json_lib.loads(json["messages"][1]["content"])
        missing = user["calculationResult"]["missing"]
        assert missing
        assert "result" not in user["calculationResult"]
        return Response("The programme id is missing, so the layer calculation was not run.")

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        _put(apiKey="xai-test-key-1234", model="grok-4")
        asked = client.post("/api/ai/ask", json={"question": "what is the modelled loss"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert len(calls) == 2
        assert body["providerUsed"] == "GROK"
        assert body["sourcedFallback"] is False
        assert body["answer"] == "The programme id is missing, so the layer calculation was not run."
        assert "Data-only" not in body["answer"]
    finally:
        _clear_settings()


def test_rollup_without_a_bound_book_names_the_missing_input():
    from app.services.kraken_calcs import run_platform_calculation

    class EmptyBook:
        def list_contracts(self):
            return []

        def get_contract(self, programme_id):
            return None

    result = run_platform_calculation(EmptyBook(), {"calculation": "portfolio_rollup"})
    assert result["calculation"] == "portfolio_rollup"
    assert "result" not in result
    assert "bound" in result["missing"][0].lower()

    unknown = run_platform_calculation(EmptyBook(), {"calculation": "line_size"})
    assert "result" not in unknown
    assert "portfolio_rollup" in unknown["missing"][0]
    assert "programme_dag" in unknown["missing"][0]
    assert "deal_analytics" in unknown["missing"][0]


def test_auto_detect_uses_a_saved_key_from_its_prefix_or_model(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-should-not-win")
    cases = [
        ("sk-openai-1234", "", "OPENAI", "sk-openai-1234"),
        ("sk-ant-anthropic-1234", "", "ANTHROPIC", "sk-ant-anthropic-1234"),
        ("AIza-gemini-1234", "", "GEMINI", "AIza-gemini-1234"),
        ("xai-grok-1234", "", "GROK", "xai-grok-1234"),
        ("sk-openai-1234", "grok-4", "GROK", "sk-openai-1234"),
        ("xai-grok-1234", "claude-sonnet", "ANTHROPIC", "xai-grok-1234"),
    ]
    for key, model, provider, used in cases:
        got = resolve_active_provider({"provider": "AUTO", "model": model, "api_key": key, "base_url": ""})
        assert got[0] == provider, key
        assert got[2] == used
    mystery = resolve_active_provider({"provider": "AUTO", "model": "", "api_key": "mystery-key", "base_url": ""})
    assert mystery[0] == "GEMINI"
    assert mystery[2] == "env-gemini-should-not-win"
    explicit = resolve_active_provider(
        {"provider": "OPENAI", "model": "", "api_key": "xai-not-grok", "base_url": ""}
    )
    assert explicit[0] == "OPENAI"
    assert explicit[2] == "xai-not-grok"


def test_saved_auto_key_is_reported_as_the_key_that_will_be_used(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    try:
        saved = _put(provider="AUTO", model="", apiKey="sk-test-key-9876")
        assert saved["provider"] == "AUTO"
        assert saved["hasApiKey"] is True
        assert saved["activeResolvedProvider"] == "OPENAI"
        assert saved["maskedApiKey"].endswith("9876")
        assert "sk-test-key-9876" not in saved["maskedApiKey"]
        unused = _put(provider="AUTO", model="", baseUrl="", apiKey="mystery-key-zzzz")
        assert unused["activeResolvedProvider"] == "GEMINI"
        assert unused["hasApiKey"] is True
        assert "zzzz" not in unused["maskedApiKey"]
        assert unused["maskedApiKey"].endswith("-key")
    finally:
        _clear_settings()


def test_grok_keeps_structured_json_that_is_not_an_answer(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"executive_summary": "Gulf wind."}'}}]}

    monkeypatch.setattr("app.services.llm_router.httpx.post", lambda *args, **kwargs: Response())
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4", "xai-test-key", GROK_BASE_URL),
    )
    parsed, provider, _model = complete_json_agnostic(system_prompt="Return JSON.", user_payload={"text": "slip"})
    assert provider == "GROK"
    assert parsed == {"executive_summary": "Gulf wind."}


def test_grok_wraps_prose_that_is_not_json(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "Plain words about the slip."}}]}

    monkeypatch.setattr("app.services.llm_router.httpx.post", lambda *args, **kwargs: Response())
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4", "xai-test-key", GROK_BASE_URL),
    )
    parsed, _provider, _model = complete_json_agnostic(system_prompt="Answer.", user_payload={"text": "slip"})
    assert parsed == {"headline": "", "answer": "Plain words about the slip."}


def test_gemini_key_is_sent_as_a_header(monkeypatch):
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"answer": "ok"}'}]}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers or {}
        return Response()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GEMINI", "gemini-2.5-flash", "AIza-header-key", "https://generativelanguage.googleapis.com"),
    )
    parsed, provider, _model = complete_json_agnostic(system_prompt="Return JSON.", user_payload={"text": "slip"})
    assert provider == "GEMINI"
    assert parsed == {"answer": "ok"}
    assert "key=" not in captured["url"]
    assert "AIza-header-key" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == "AIza-header-key"


def test_failed_provider_calls_are_logged_without_the_key(monkeypatch, caplog):
    secret = "sk-do-not-log-this-key"
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("OPENAI", "gpt-4o", secret, "https://api.openai.com/v1"),
    )

    class Denied:
        status_code = 401

        def json(self):
            return {"error": secret}

    monkeypatch.setattr("app.services.llm_router.httpx.post", lambda *args, **kwargs: Denied())
    with caplog.at_level(logging.WARNING, logger="app.services.llm_router"):
        parsed, provider, _model = complete_json_agnostic(system_prompt="Return JSON.", user_payload={"text": "slip"})
    assert parsed is None
    assert provider == "DATA_SYNTHESIS"
    assert "HTTP 401" in caplog.text
    assert secret not in caplog.text

    def explode(*_args, **_kwargs):
        raise RuntimeError(f"request failed for {secret}")

    monkeypatch.setattr("app.services.llm_router.httpx.post", explode)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.llm_router"):
        complete_json_agnostic(system_prompt="Return JSON.", user_payload={"text": "slip"})
    assert "RuntimeError" in caplog.text
    assert secret not in caplog.text


def test_vision_failure_is_sanitized_and_uses_the_longer_timeout(monkeypatch):
    secret = "xai-do-not-show-key"
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("GROK", "grok-4", secret, "https://api.x.ai/v1"),
    )
    captured: dict = {}

    class BadRequest:
        status_code = 400
        text = secret

        def json(self):
            return {"error": {"message": f"model overloaded {secret}"}}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["timeout"] = timeout
        captured["body"] = json or {}
        captured["headers"] = headers or {}
        if captured.get("mode") == "timeout":
            raise httpx.TimeoutException("timed out")
        return BadRequest()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    parsed, provider, _model = complete_json_agnostic(
        system_prompt="Read the page.",
        user_payload={"pages": [1]},
        timeout_s=30.0,
        images=[("image/jpeg", b"\xff\xd8\xff" + b"x" * 32)],
    )
    assert parsed is None
    assert provider == "DATA_SYNTHESIS"
    assert isinstance(captured["timeout"], httpx.Timeout)
    assert captured["timeout"].read is None
    assert captured["timeout"].connect == 30.0
    assert captured["timeout"].write == 60.0
    assert captured["timeout"].pool == 30.0
    assert "temperature" not in captured["body"]
    assert "response_format" not in captured["body"]
    image = next(part for part in captured["body"]["messages"][1]["content"] if part.get("type") == "image_url")
    assert set(image["image_url"]) == {"url"}
    assert secret not in captured["headers"].get("Authorization", "").replace(f"Bearer {secret}", "")
    reason = llm_router.consume_provider_error()
    assert reason == "HTTP 400: model overloaded [redacted]"
    assert secret not in reason

    captured["mode"] = "timeout"
    complete_json_agnostic(
        system_prompt="Read the page.",
        user_payload={"pages": [1]},
        timeout_s=30.0,
        images=[("image/jpeg", b"\xff\xd8\xff" + b"y" * 32)],
    )
    timed_out = llm_router.consume_provider_error()
    assert timed_out == "the provider timed out"
    assert "22s" not in timed_out and "120s" not in timed_out
    assert secret not in timed_out


def test_pcs_matching_uses_a_saved_grok_key_and_omits_temperature(monkeypatch):
    from app.services.pcs_catalog import PcsMatchInputRow, match_pcs_events, reset_pcs_ai_rate_limit

    reset_pcs_ai_rate_limit()
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"matches": [{"index": 0, "pcsSerial": "PCS 2258", "confidence": 0.91, "rationale": "Ian"}]}'
                        }
                    }
                ]
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["body"] = json or {}
        return Response()

    monkeypatch.setattr("app.services.llm_router.httpx.post", fake_post)
    try:
        _put(provider="GROK", model="grok-4", apiKey="xai-pcs-key")
        result = match_pcs_events(
            [
                PcsMatchInputRow(
                    occurrence_date="2022-09-29",
                    year=2022,
                    description="SW FL Cat 4 Landfall",
                    peril_cause="Windstorm",
                )
            ],
            use_ai=True,
        )
    finally:
        _clear_settings()
        reset_pcs_ai_rate_limit()
    assert result.provider == "GROK"
    assert result.matches[0] is not None
    assert result.matches[0].pcs_serial == "PCS 2258"
    assert "temperature" not in captured["body"]
    assert captured["url"] == f"{GROK_BASE_URL}/chat/completions"
