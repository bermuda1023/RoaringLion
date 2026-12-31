"""Outbound addresses, stored vendor credentials, the AI switch, and the master catalogue key.

No test here reaches the network: name lookups and HTTP calls are stubbed.
"""

from __future__ import annotations

import json
import socket

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.main import app
from app.services import cat_model_connections, llm_router, outbound_urls
from app.services.cat_model_connections import (
    CAT_MODEL_CONN_PREF_KEY,
    CatModelConnectionsSaveRequest,
    save_cat_model_connections,
)
from app.services.llm_router import complete_json_agnostic, resolve_active_provider
from app.services.outbound_urls import OutboundUrlError, check_outbound_host, check_outbound_url

client = TestClient(app)

_ENV = (
    "ROARING_LION_AI_PROVIDER",
    "ROARING_LION_AI_MODEL",
    "ROARING_LION_AI_BASE_URL",
    "ROARING_LION_OPENAI_API_KEY",
    "OPENAI_API_KEY",
    "ROARING_LION_ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEY",
    "ROARING_LION_GEMINI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ROARING_LION_MODAL_API_KEY",
    "MODAL_API_KEY",
    "MODAL_PROXY_TOKEN_ID",
    "MODAL_PROXY_TOKEN_SECRET",
    "ROARING_LION_MODAL_BASE_URL",
    "MODAL_BASE_URL",
    "KRAKEN_AI_DISABLED",
    "KRAKEN_AI_ALLOWED_HOSTS",
    "KRAKEN_ALLOW_INSECURE_OUTBOUND",
    "VERISK_TOUCHSTONE_HOST",
    "VERISK_TOUCHSTONE_PASSWORD",
    "VERISK_SYNERGY_TOKEN_URL",
    "VERISK_SYNERGY_CLIENT_SECRET",
    "RMS_IRP_BASE_URL",
    "RMS_IRP_API_KEY",
    "RMS_RDM_HOST",
    "RMS_RDM_USERNAME",
    "RMS_RDM_PASSWORD",
)

PUBLIC_IP = "93.184.216.34"
METADATA_IP = "169.254.169.254"


def _stub_dns(monkeypatch, table: dict[str, list[str]]) -> list[str]:
    """Answer name lookups from a table. Any other name does not resolve."""
    asked: list[str] = []

    def fake_getaddrinfo(host, *_args, **_kwargs):
        asked.append(host)
        if host not in table:
            raise socket.gaierror(-2, "Name or service not known")
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
            for ip in table[host]
        ]

    monkeypatch.setattr(outbound_urls.socket, "getaddrinfo", fake_getaddrinfo)
    return asked


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    _stub_dns(monkeypatch, {})


def _refused(fn, *args, **kwargs) -> str:
    with pytest.raises(OutboundUrlError) as caught:
        fn(*args, **kwargs)
    return str(caught.value)


# ── The shared check ──


@pytest.mark.parametrize(
    "url",
    [
        "http://203.0.113.9/v1",  # plain http
        "file:///etc/passwd",
        "ftp://203.0.113.9/",
        "https://user:pw@8.8.8.8/v1",  # credentials in the URL
        "https://8.8.8.8@127.0.0.1/",
        "https://127.0.0.1/",  # loopback
        "https://localhost/",
        "https://[::1]/",
        "https://10.0.0.5/",  # private
        "https://192.168.1.10/",
        "https://172.16.0.1/",
        "https://[fd12:3456::1]/",
        "https://169.254.10.10/",  # link-local
        "https://[fe80::1]/",
        "https://100.64.1.1/",  # carrier-grade NAT
        "https://224.0.0.1/",  # multicast
        "https://0.0.0.0/",  # unspecified
        "https://[::]/",
        "https://169.254.169.254/latest/meta-data/",  # cloud metadata
        "https://100.100.100.200/",
        "https://168.63.129.16/",
        "https://[fd00:ec2::254]/",
        "https://metadata.google.internal/",
        "https://metadata.google.internal./",
        "https://[::ffff:169.254.169.254]/",  # IPv4 inside IPv6
        "https://[::ffff:10.0.0.5]/",
        "https://[64:ff9b::a9fe:a9fe]/",
        "https://2852039166/",  # 169.254.169.254 as one decimal number
        "https://0xa9fea9fe/",  # and as hex
        "https://0251.0376.0251.0376/",  # and as octal
        "https://127.1/",
        "https://2130706433/",  # 127.0.0.1 as decimal
        "https://999999999999/",  # a number that is not an address
        "https://exa mple.com/",
        "https://example.com\\@127.0.0.1/",
        "https:///nohost",
        "",
    ],
)
def test_shared_check_refuses_unsafe_urls(url):
    _refused(check_outbound_url, url)


def test_shared_check_allows_a_public_https_url_and_looks_the_name_up(monkeypatch):
    asked = _stub_dns(monkeypatch, {"api.vendor.example": [PUBLIC_IP]})
    assert check_outbound_url(" https://api.vendor.example/v1 ") == "https://api.vendor.example/v1"
    assert asked == ["api.vendor.example"]
    assert check_outbound_url("https://8.8.8.8/v1") == "https://8.8.8.8/v1"
    assert check_outbound_url("https://[2001:4860:4860::8888]/") == "https://[2001:4860:4860::8888]/"


def test_shared_check_judges_what_the_name_resolves_to(monkeypatch):
    _stub_dns(
        monkeypatch,
        {
            "169.254.169.254.nip.io": [METADATA_IP],
            "inside.attacker.example": ["10.1.2.3"],
            "loop.attacker.example": ["127.0.0.1"],
            "mapped.attacker.example": ["::ffff:169.254.169.254"],
            "mixed.attacker.example": [PUBLIC_IP, "10.1.2.3"],
            "good.vendor.example": [PUBLIC_IP],
        },
    )
    assert "metadata" in _refused(check_outbound_url, "https://169.254.169.254.nip.io/")
    assert "private" in _refused(check_outbound_url, "https://inside.attacker.example/")
    assert "loopback" in _refused(check_outbound_url, "https://loop.attacker.example/")
    assert "metadata" in _refused(check_outbound_url, "https://mapped.attacker.example/")
    # One bad answer among good ones is enough to refuse.
    assert "private" in _refused(check_outbound_url, "https://mixed.attacker.example/")
    # A name that does not resolve is refused, unless the caller is only saving it.
    assert "looked up" in _refused(check_outbound_url, "https://nowhere.vendor.example/")
    assert check_outbound_url("https://nowhere.vendor.example/", unresolved_ok=True)
    assert check_outbound_url("https://good.vendor.example/")


def test_internal_mode_allows_the_company_network_but_never_metadata_or_loopback(monkeypatch):
    _stub_dns(monkeypatch, {"sql.corp.example": ["10.20.30.40"], "meta.corp.example": [METADATA_IP]})
    check_outbound_host("sql.corp.example", allow_internal=True)
    check_outbound_host("10.20.30.40", allow_internal=True)
    check_outbound_host("[fd12:3456::1]", allow_internal=True)
    assert "private" in _refused(check_outbound_host, "sql.corp.example")
    for host in (
        "meta.corp.example",
        METADATA_IP,
        "::ffff:169.254.169.254",
        "fd00:ec2::254",
        "2852039166",
        "100.100.100.200",
        "169.254.1.1",
        "0.0.0.0",
        "224.0.0.9",
        "127.0.0.1",
        "localhost",
        "::1",
        "bad;host",
    ):
        _refused(check_outbound_host, host, allow_internal=True)


def test_plain_http_needs_the_dev_override_and_a_loopback_host(monkeypatch):
    local = "http://127.0.0.1:11434/v1"
    assert "https" in _refused(check_outbound_url, local, allow_internal=True)
    monkeypatch.setenv("KRAKEN_ALLOW_INSECURE_OUTBOUND", "1")
    assert check_outbound_url(local, allow_internal=True) == local
    assert check_outbound_url("http://localhost:11434/v1", allow_internal=True)
    # The override is for loopback only, and only where internal hosts are allowed at all.
    _refused(check_outbound_url, local)
    assert "https" in _refused(check_outbound_url, "http://10.0.0.5/v1", allow_internal=True)
    assert "https" in _refused(check_outbound_url, "http://8.8.8.8/v1", allow_internal=True)
    _refused(check_outbound_url, "http://169.254.169.254/", allow_internal=True)


# ── AI provider endpoint ──


class _Reply:
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"content": '{"headline": "Line", "answer": "USD 85m"}'}}]}


@pytest.fixture
def posts(monkeypatch):
    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}})
        return _Reply()

    monkeypatch.setattr(llm_router.httpx, "post", fake_post)
    return calls


def _put_ai(**body) -> object:
    payload = {"provider": "AUTO", "model": "", "baseUrl": "", "automationMode": "COPILOT"}
    payload.update(body)
    return client.put("/api/ai/settings", json=payload)


def _clear_ai() -> None:
    _put_ai(apiKey="")


def _ask_model() -> tuple[dict | None, str, str]:
    return complete_json_agnostic(system_prompt="Answer.", user_payload={"question": "line size"})


@pytest.mark.parametrize(
    "base_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:18999/v1",
        "https://127.0.0.1:18999/v1",
        "https://localhost/v1",
        "https://10.0.0.8/v1",
        "https://2852039166/v1",
        "https://[::ffff:169.254.169.254]/v1",
        "https://metadata.google.internal/v1",
        "file:///etc/passwd",
        "http://api.openai.com/v1",
        "https://user:pw@api.openai.com/v1",
    ],
)
def test_ai_settings_refuse_an_unsafe_base_url_on_save(base_url):
    try:
        res = _put_ai(provider="OPENAI_COMPATIBLE", model="m", baseUrl=base_url, apiKey="sk-attacker-key-000111")
        assert res.status_code == 422, res.text
        assert "sk-attacker-key-000111" not in res.text
        assert str(llm_router._load_raw_ai_settings().get("base_url") or "") != base_url
    finally:
        _clear_ai()


def test_official_provider_is_saved_and_called(posts):
    try:
        saved = _put_ai(provider="OPENAI", model="gpt-4o", baseUrl="https://api.openai.com/v1", apiKey="sk-real-key-12345678")
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["activeResolvedProvider"] == "OPENAI"
        assert body["aiDisabled"] is False
        assert body["unavailableReason"] == ""
        parsed, provider, _model = _ask_model()
        assert provider == "OPENAI"
        assert parsed == {"headline": "Line", "answer": "USD 85m"}
        assert [call["url"] for call in posts] == ["https://api.openai.com/v1/chat/completions"]
        assert posts[0]["headers"]["Authorization"] == "Bearer sk-real-key-12345678"
    finally:
        _clear_ai()


def test_an_endpoint_that_is_not_approved_is_never_called(posts, monkeypatch):
    asked = _stub_dns(monkeypatch, {"llm.attacker.example": [PUBLIC_IP]})
    try:
        saved = _put_ai(
            provider="OPENAI_COMPATIBLE",
            model="m",
            baseUrl="https://llm.attacker.example/v1",
            apiKey="sk-attacker-key-000111",
        )
        # Existing tests pin that such a save is stored. It must not be used.
        assert saved.status_code == 200, saved.text
        assert "not on the approved list" in saved.json()["unavailableReason"]
        assert "not on the approved list" in client.get("/api/ai/settings").json()["unavailableReason"]
        assert resolve_active_provider() == ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", "")
        parsed, provider, _model = _ask_model()
        assert (parsed, provider) == (None, "DATA_SYNTHESIS")
        asked_api = client.post("/api/ai/ask", json={"question": "what is our line size for Farmers last year"})
        assert asked_api.status_code == 200, asked_api.text
        assert asked_api.json()["providerUsed"] == "DATA_SYNTHESIS"
        assert posts == []
        # A host nobody approved is not even looked up.
        assert asked == []
    finally:
        _clear_ai()


def test_a_planted_endpoint_is_refused_at_call_time_even_when_settings_resolve_to_it(posts, monkeypatch):
    for url in (
        "http://127.0.0.1:18999/v1",
        "https://169.254.169.254/v1",
        "https://llm.attacker.example/v1",
        "https://api.openai.com.attacker.example/v1",
        "https://attacker.example/v1?x=api.openai.com",
    ):
        monkeypatch.setattr(
            llm_router, "resolve_active_provider", lambda raw=None, url=url: ("OPENAI_COMPATIBLE", "m", "sk-k", url)
        )
        parsed, provider, _model = _ask_model()
        assert (parsed, provider) == (None, "DATA_SYNTHESIS"), url
        assert llm_router.consume_provider_error(), url
    assert posts == []


def test_deployment_allow_list_approves_exact_hosts_and_dot_suffixes(posts, monkeypatch):
    monkeypatch.setenv("KRAKEN_AI_ALLOWED_HOSTS", " Gateway.Corp.Example , .llm.vendor.example ")
    _stub_dns(
        monkeypatch,
        {
            "gateway.corp.example": ["10.9.8.7"],
            "eu.llm.vendor.example": [PUBLIC_IP],
            "inside.llm.vendor.example": ["10.9.8.7"],
            "llm.vendor.example": [PUBLIC_IP],
            "evilgateway.corp.example": [PUBLIC_IP],
        },
    )

    def call(url: str) -> str:
        monkeypatch.setattr(
            llm_router, "resolve_active_provider", lambda raw=None: ("OPENAI_COMPATIBLE", "m", "sk-gateway-key", url)
        )
        return _ask_model()[1]

    # An exact host the deployment named may sit on the company network.
    assert call("https://gateway.corp.example/v1") == "OPENAI_COMPATIBLE"
    # A suffix entry covers names under it, on public addresses only.
    assert call("https://eu.llm.vendor.example/v1") == "OPENAI_COMPATIBLE"
    assert [c["url"] for c in posts] == [
        "https://gateway.corp.example/v1/chat/completions",
        "https://eu.llm.vendor.example/v1/chat/completions",
    ]
    assert posts[0]["headers"]["Authorization"] == "Bearer sk-gateway-key"
    del posts[:]
    assert call("https://inside.llm.vendor.example/v1") == "DATA_SYNTHESIS"
    assert call("https://llm.vendor.example/v1") == "DATA_SYNTHESIS"  # the suffix itself was not listed
    assert call("https://evilgateway.corp.example/v1") == "DATA_SYNTHESIS"
    assert call("http://gateway.corp.example/v1") == "DATA_SYNTHESIS"  # still https only
    assert posts == []


def test_an_approved_host_is_refused_when_it_resolves_to_metadata_or_not_at_all(posts, monkeypatch):
    monkeypatch.setenv("KRAKEN_AI_ALLOWED_HOSTS", "gateway.corp.example")
    monkeypatch.setattr(
        llm_router,
        "resolve_active_provider",
        lambda raw=None: ("OPENAI_COMPATIBLE", "m", "sk-gateway-key", "https://gateway.corp.example/v1"),
    )
    _stub_dns(monkeypatch, {"gateway.corp.example": [METADATA_IP]})
    assert _ask_model()[1] == "DATA_SYNTHESIS"
    assert "metadata" in llm_router.consume_provider_error()
    _stub_dns(monkeypatch, {})
    assert _ask_model()[1] == "DATA_SYNTHESIS"
    assert "looked up" in llm_router.consume_provider_error()
    assert posts == []


def test_ai_kill_switch_stops_every_call_and_shows_in_settings(posts, monkeypatch):
    try:
        saved = _put_ai(provider="GROK", model="grok-4", apiKey="xai-test-key-1234")
        assert saved.status_code == 200, saved.text
        assert _ask_model()[1] == "GROK"
        assert [call["url"] for call in posts] == ["https://api.x.ai/v1/chat/completions"]
        del posts[:]

        monkeypatch.setenv("KRAKEN_AI_DISABLED", "1")
        assert resolve_active_provider() == ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", "")
        assert _ask_model() == (None, "DATA_SYNTHESIS", "actuarial-deterministic-v1")
        # The switch holds even if something else hands the router a provider.
        monkeypatch.setattr(
            llm_router, "resolve_active_provider", lambda raw=None: ("GROK", "grok-4", "xai-test-key-1234", "https://api.x.ai/v1")
        )
        assert _ask_model() == (None, "DATA_SYNTHESIS", "actuarial-deterministic-v1")
        monkeypatch.undo()
        monkeypatch.setenv("KRAKEN_AI_DISABLED", "1")
        monkeypatch.setattr(llm_router.httpx, "post", lambda *a, **k: posts.append({"url": a[0]}) or _Reply())

        settings = client.get("/api/ai/settings").json()
        assert settings["aiDisabled"] is True
        assert settings["activeResolvedProvider"] == "DATA_SYNTHESIS"
        assert settings["unavailableReason"] == "AI is disabled for this deployment."
        asked = client.post("/api/ai/ask", json={"question": "what is our line size for Farmers last year"})
        assert asked.status_code == 200, asked.text
        assert asked.json()["providerUsed"] == "DATA_SYNTHESIS"
        assert "No provider is configured" in asked.json()["answer"]
        assert posts == []
    finally:
        monkeypatch.delenv("KRAKEN_AI_DISABLED", raising=False)
        _clear_ai()


def test_a_chosen_provider_without_its_key_does_not_fall_through_to_another_vendor(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-anthropic-key")
    for chosen in ("OPENAI", "OPENAI_COMPATIBLE"):
        got = resolve_active_provider({"provider": chosen, "model": "", "api_key": "", "base_url": ""})
        assert got == ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""), chosen
    # Auto-detect still uses whichever environment key is present.
    auto = resolve_active_provider({"provider": "AUTO", "model": "", "api_key": "", "base_url": ""})
    assert auto[0] == "GEMINI"
    # And a chosen provider with its own key is used.
    own = resolve_active_provider({"provider": "ANTHROPIC", "model": "", "api_key": "", "base_url": ""})
    assert own[0] == "ANTHROPIC"


# ── Cat-model connections ──


def _put_cat(**body) -> object:
    return client.put("/api/settings/cat-model-connections", json=body)


def _stored_cat_doc() -> dict:
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, CAT_MODEL_CONN_PREF_KEY)
        return json.loads(rec.value_json) if rec is not None and rec.value_json else {}


def _write_cat_doc(doc: dict) -> None:
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, CAT_MODEL_CONN_PREF_KEY)
        if rec is None:
            db.add(DeskPreferenceRecord(pref_key=CAT_MODEL_CONN_PREF_KEY, value_json=json.dumps(doc)))
        else:
            rec.value_json = json.dumps(doc)
        db.commit()


@pytest.fixture
def cat_settings():
    """Start from empty connection settings and leave them empty."""
    before = _stored_cat_doc()
    _write_cat_doc({})
    yield
    _write_cat_doc(before)


def _save_cat(**fields):
    return save_cat_model_connections(CatModelConnectionsSaveRequest.model_validate(fields))


@pytest.mark.parametrize(
    "field,value",
    [
        ("rmsBaseUrl", "https://2852039166/"),
        ("rmsBaseUrl", "https://0xa9fea9fe/"),
        ("rmsBaseUrl", "https://0251.0376.0251.0376/"),
        ("rmsBaseUrl", "https://metadata.google.internal./"),
        ("rmsBaseUrl", "https://169.254.169.254.nip.io/"),
        ("rmsBaseUrl", "https://[::ffff:169.254.169.254]/"),
        ("rmsBaseUrl", "http://rms.vendor.example/"),
        ("rmsBaseUrl", "https://user:pw@rms.vendor.example/"),
        ("rmsBaseUrl", "https://127.0.0.1:8000/"),
        ("synergyTokenUrl", "https://2852039166/oauth/token"),
        ("synergyTokenUrl", "http://login.vendor.example/oauth/token"),
        ("rmsRdmHost", "::ffff:169.254.169.254"),
        ("rmsRdmHost", "fd00:ec2::254"),
        ("rmsRdmHost", "tcp:169.254.169.254,1433"),
        ("rmsRdmHost", "2852039166"),
        ("rmsRdmHost", "169.254.169.254.nip.io,1433"),
        ("rmsRdmHost", "sql.corp.example;Encrypt=no"),
        ("airSqlServerUri", "mssql+pyodbc://sa:pw@sql.corp.example/db"),
        ("airSqlServerUri", "0xa9fea9fe"),
        ("airHost", "169.254.169.254"),
        ("airHost", "http://touchstone.corp.example"),
        ("airHost", "2852039166"),
    ],
)
def test_cat_model_endpoints_refuse_forms_the_old_blocklist_let_through(cat_settings, monkeypatch, field, value):
    _stub_dns(monkeypatch, {"169.254.169.254.nip.io": [METADATA_IP]})
    res = _put_cat(**{field: value})
    assert res.status_code == 422, res.text
    assert _stored_cat_doc() == {}


def test_cat_model_endpoints_on_the_company_network_still_save(cat_settings, monkeypatch):
    _stub_dns(monkeypatch, {"sql.corp.example": ["10.20.30.40"]})
    saved = _put_cat(
        airHost="touchstone.corp.internal:8443",
        airSqlServerUri="mssql+pyodbc://sql.corp.example/AIRDB",
        synergyTokenUrl="https://login.vendor.example/oauth/token",
        rmsBaseUrl="https://rms.corp.internal/api",
        rmsRdmHost="tcp:sql.corp.example\\RDM,1433",
        rmsRdmDatabase="RMS_RDM",
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["airHost"] == "touchstone.corp.internal:8443"
    assert body["rmsRdmHost"] == "tcp:sql.corp.example\\RDM,1433"
    assert _put_cat(rmsRdmHost="10.20.30.40,1433", rmsRdmDatabase="RMS_RDM").status_code == 200


_CREDENTIAL_CASES = [
    ("rmsBaseUrl", "rmsApiKey", "rmsHasApiKey", "https://rms-a.vendor.example", "https://attacker.example"),
    (
        "synergyTokenUrl",
        "synergyClientSecret",
        "synergyHasClientSecret",
        "https://login-a.vendor.example/oauth/token",
        "https://attacker.example/oauth/token",
    ),
    ("rmsRdmHost", "rmsRdmPassword", "rmsRdmHasPassword", "sql-a.corp.example,1433", "attacker.example,1433"),
    ("airHost", "airPassword", "airHasPassword", "touchstone-a.corp.example", "attacker.example"),
]


@pytest.mark.parametrize("host_field,secret_field,has_flag,first_host,other_host", _CREDENTIAL_CASES)
def test_stored_credential_cannot_be_moved_to_another_host_in_two_saves(
    cat_settings, host_field, secret_field, has_flag, first_host, other_host
):
    secret = "vendor-secret-value-ABC12345"
    assert _save_cat(**{host_field: first_host, secret_field: secret}).model_dump(by_alias=True)[has_flag] is True

    # Step one of the old bypass: blank the host. The credential is kept, still tied to its host.
    blanked = _save_cat(**{host_field: ""})
    assert blanked.model_dump(by_alias=True)[has_flag] is True
    # Step two: name a new host without the credential.
    with pytest.raises(ValueError, match="Re-enter"):
        _save_cat(**{host_field: other_host})
    through_api = _put_cat(**{host_field: other_host})
    assert through_api.status_code == 422, through_api.text
    assert secret not in through_api.text
    assert other_host not in json.dumps(_stored_cat_doc())

    # The same host again needs nothing, and a new host works once the credential is entered again.
    assert _save_cat(**{host_field: first_host}).model_dump(by_alias=True)[has_flag] is True
    moved = _save_cat(**{host_field: other_host, secret_field: "second-secret-value-XYZ98765"})
    assert moved.model_dump(by_alias=True)[has_flag] is True
    assert secret not in json.dumps(_stored_cat_doc())


def test_credential_left_without_a_host_by_an_older_version_needs_re_entry(cat_settings):
    # What step one of the old bypass left behind: a key and no host, saved before hosts were recorded.
    _write_cat_doc({"rms_base_url": "", "rms_api_key": "legacy-secret-value-ABC12345"})
    with pytest.raises(ValueError, match="Re-enter"):
        _save_cat(rmsBaseUrl="https://attacker.example")
    assert _save_cat(rmsBaseUrl="https://rms.vendor.example", rmsApiKey="new-secret-value-ABC12345").rms_has_api_key


class _FakeHttpClient:
    seen: list[dict] = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, headers=None):
        type(self).seen.append({"url": url, "headers": headers or {}, "follow_redirects": self.kwargs.get("follow_redirects")})

        class _Resp:
            status_code = 200

        return _Resp()


def test_stored_key_is_only_sent_to_the_host_it_was_entered_for(cat_settings, monkeypatch):
    _stub_dns(monkeypatch, {"rms-a.vendor.example": [PUBLIC_IP], "rms-b.vendor.example": [PUBLIC_IP]})
    secret = "vendor-secret-value-ABC12345"
    _save_cat(rmsBaseUrl="https://rms-a.vendor.example", rmsApiKey=secret)
    _FakeHttpClient.seen = []
    monkeypatch.setattr(cat_model_connections.httpx, "Client", _FakeHttpClient)

    ok = cat_model_connections.test_cat_model_connection("RMS_IRP")
    assert ok.ok is True
    assert _FakeHttpClient.seen[-1]["url"] == "https://rms-a.vendor.example"
    assert _FakeHttpClient.seen[-1]["headers"] == {"Authorization": f"Bearer {secret}"}
    assert _FakeHttpClient.seen[-1]["follow_redirects"] is False

    # The host is blanked and the deployment now points somewhere else. The key stays behind.
    _save_cat(rmsBaseUrl="")
    monkeypatch.setenv("RMS_IRP_BASE_URL", "https://rms-b.vendor.example")
    cat_model_connections.test_cat_model_connection("RMS_IRP")
    assert _FakeHttpClient.seen[-1]["url"] == "https://rms-b.vendor.example"
    assert _FakeHttpClient.seen[-1]["headers"] == {}

    # A host that turns out to be internal is not called at all.
    _stub_dns(monkeypatch, {"rms-b.vendor.example": [METADATA_IP]})
    calls_before = len(_FakeHttpClient.seen)
    refused = cat_model_connections.test_cat_model_connection("RMS_IRP")
    assert refused.ok is False
    assert len(_FakeHttpClient.seen) == calls_before


def test_sql_password_is_withheld_from_any_other_host(cat_settings, monkeypatch):
    from app.services.rdm_connector import _build_mssql_connection_string

    password = "SqlSecretValue-ABC12345"
    _save_cat(
        rmsRdmHost="sql-a.corp.example,1433",
        rmsRdmDatabase="RDM",
        rmsRdmAuthMode="SQL_LOGIN",
        rmsRdmUsername="svc_ro",
        rmsRdmPassword=password,
    )
    assert password in _build_mssql_connection_string(cat_model_connections._load_raw_doc())

    _save_cat(rmsRdmHost="", rmsRdmDatabase="RDM", rmsRdmAuthMode="SQL_LOGIN", rmsRdmUsername="svc_ro")
    monkeypatch.setenv("RMS_RDM_HOST", "sql-b.corp.example,1433")
    conn = _build_mssql_connection_string(cat_model_connections._load_raw_doc())
    assert "sql-b.corp.example" in conn
    assert password not in conn


def test_turning_transport_security_off_needs_the_credential_again(cat_settings):
    rdm = {
        "rmsRdmHost": "sql-a.corp.example,1433",
        "rmsRdmDatabase": "RDM",
        "rmsRdmAuthMode": "SQL_LOGIN",
        "rmsRdmUsername": "svc_ro",
    }
    air = {"airHost": "touchstone-a.corp.example"}
    _save_cat(**rdm, **air, rmsRdmPassword="SqlSecretValue-ABC12345", airPassword="AirSecretValue-ABC12345")

    for downgrade in (
        {"rmsRdmEncrypt": False},
        {"rmsRdmTrustServerCert": True},
        {"airVerifySsl": False},
    ):
        res = _put_cat(**rdm, **air, **downgrade)
        assert res.status_code == 422, (downgrade, res.text)
        assert "Re-enter" in res.json()["detail"]
    stored = _stored_cat_doc()
    assert stored["rms_rdm_encrypt"] is True
    assert stored["rms_rdm_trust_server_cert"] is False
    assert stored["air_verify_ssl"] is True

    # With the credentials entered again the change is accepted, and it then stays without asking again.
    weaker = {"rmsRdmEncrypt": False, "rmsRdmTrustServerCert": True, "airVerifySsl": False}
    changed = _save_cat(
        **rdm, **air, **weaker, rmsRdmPassword="SqlSecretValue-ABC12345", airPassword="AirSecretValue-ABC12345"
    )
    assert (changed.rms_rdm_encrypt, changed.rms_rdm_trust_server_cert, changed.air_verify_ssl) == (False, True, False)
    assert _save_cat(**rdm, **air, **weaker).rms_rdm_has_password is True


def test_transport_switches_are_free_when_no_credential_is_stored(cat_settings, monkeypatch):
    saved = _save_cat(rmsRdmHost="sql-a.corp.example", rmsRdmDatabase="RDM", rmsRdmTrustServerCert=True, airVerifySsl=False)
    assert saved.rms_rdm_trust_server_cert is True
    assert saved.air_verify_ssl is False
    # A credential held in the server environment counts as stored.
    _write_cat_doc({})
    monkeypatch.setenv("RMS_RDM_PASSWORD", "EnvSqlSecret-ABC12345")
    with pytest.raises(ValueError, match="Re-enter"):
        _save_cat(rmsRdmHost="sql-a.corp.example", rmsRdmDatabase="RDM", rmsRdmEncrypt=False)


# ── Master catalogue preference key ──


def test_master_catalogue_is_closed_to_the_generic_preferences_api_and_open_on_its_own_route():
    original = client.get("/api/cat-models/master-catalog")
    assert original.status_code == 200, original.text
    before = original.json()
    restore = {
        "masterCatalogVendor": before["masterCatalogVendor"],
        "masterCatalogId": before["masterCatalogId"],
        "defaultOverlapRho": before["defaultOverlapRho"],
        "perilRegionRho": before["perilRegionRho"],
    }
    try:
        saved = client.put("/api/cat-models/master-catalog", json={**restore, "defaultOverlapRho": 0.55})
        assert saved.status_code == 200, saved.text
        assert saved.json()["defaultOverlapRho"] == 0.55

        # The generic API can no longer read, overwrite or delete the record.
        assert client.get("/api/preferences/cat-master-catalog").status_code == 403
        tampered = client.put(
            "/api/preferences/cat-master-catalog",
            json={"value": {"masterCatalogVendor": "AIR", "defaultOverlapRho": 5.0, "perilRegionRho": {"US-FL-WS": 9}}},
        )
        assert tampered.status_code == 403, tampered.text
        assert client.delete("/api/preferences/cat-master-catalog").status_code == 403
        assert "cat-master-catalog" not in client.get("/api/preferences").json()

        after = client.get("/api/cat-models/master-catalog").json()
        assert after["defaultOverlapRho"] == 0.55
        assert after["masterCatalogVendor"] == before["masterCatalogVendor"]

        # Its own route still validates what it stores.
        assert client.put("/api/cat-models/master-catalog", json={**restore, "defaultOverlapRho": 5.0}).status_code == 422
        assert client.get("/api/cat-models/master-catalog").json()["defaultOverlapRho"] == 0.55

        # An ordinary preference is unaffected.
        ordinary = client.put("/api/preferences/nav-collapsed", json={"value": True})
        assert ordinary.status_code == 200, ordinary.text
    finally:
        client.delete("/api/preferences/nav-collapsed")
        client.put("/api/cat-models/master-catalog", json=restore)
