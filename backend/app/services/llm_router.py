"""LLM-agnostic provider router and embedded domain AI agents.

Supports OpenAI, Anthropic Claude, Google Gemini, xAI Grok, Modal Model APIs,
and any OpenAI-compatible endpoint (local Ollama, vLLM, LiteLLM, Azure OpenAI,
enterprise gateways) via httpx. Provider settings are stored in SQLite/Postgres.
A deterministic actuarial synthesis fallback is used when no external API key
is configured.
"""

from __future__ import annotations

import base64
import contextvars
from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)
from pydantic import Field

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord, SubmissionDraftRecord
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep
from app.models.enums import ProgrammeStatus, is_hedge_direction
from app.services.as_if_burn import load_as_if_burn_events
from app.services.business_planning import BusinessPlanStore
from app.services.cat_model_recipes import get_or_init_programme_recipe
from app.services.contracts import ContractStore, contract_layers
from app.services.our_share import programme_our_amount
from app.services.lineage import LineageRegistry
from app.services.outbound_urls import OutboundUrlError, check_outbound_url
from app.services.secret_redaction import looks_masked, mask_secret

AiProviderType = Literal["AUTO", "OPENAI", "ANTHROPIC", "GEMINI", "GROK", "MODAL", "OPENAI_COMPATIBLE"]
AutomationMode = Literal["COPILOT", "AUTO_PIPELINE"]
AgentRole = Literal[
    "SUBMISSIONS_INTAKE",
    "CAT_MODEL_QC",
    "BURN_CURVE_ADVISOR",
    "STRUCTURING_COPILOT",
    "DEAL_DOSSIER_ANALYST",
    "PORTFOLIO_PLAN_ANALYST",
]

AI_SETTINGS_PREF_KEY = "ai_provider_settings"

DEFAULT_MODELS: dict[str, str] = {
    "OPENAI": "gpt-4o",
    "ANTHROPIC": "claude-sonnet-4-20250514",
    "GEMINI": "gemini-2.5-flash",
    "GROK": "grok-4",
    "MODAL": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "OPENAI_COMPATIBLE": "llama3.1:70b",
}
GROK_BASE_URL = "https://api.x.ai/v1"
# Modal publishes no single shared LLM host. Each Model API or Endpoint has its
# own URL (dashboard or `modal endpoint info`), and chat completions live at
# `{that URL}/v1`. A self-hosted vLLM or SGLang app on Modal uses the same shape.
# Model IDs below are the ones Modal's own docs tell you to pass to
# `modal endpoint create --model`. vision=False models accept text only.
MODAL_MODEL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        "label": "DeepSeek V4.1 Flash 1017",
        "vision": True,
    },
    {
        "id": "deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast",
        "label": "DeepSeek V4.1 Flash 1017 Fast",
        "vision": True,
    },
    {
        "id": "deepseek-ai/DeepSeek-V4.1-Flash",
        "label": "DeepSeek V4.1 Flash",
        "vision": True,
    },
    {
        "id": "deepseek-ai/DeepSeek-V4.1-Flash-1017-EU",
        "label": "DeepSeek V4.1 Flash 1017 EU",
        "vision": True,
    },
    {
        "id": "zai-org/GLM-5.3-Flash",
        "label": "GLM 5.3 Flash",
        "vision": True,
    },
    {
        "id": "zai-org/GLM-5.4",
        "label": "GLM 5.4",
        "vision": True,
    },
    {
        "id": "moonshotai/Kimi-K3",
        "label": "Kimi K3",
        "vision": True,
    },
    {
        "id": "Qwen/Qwen3.8-Max-VL-Thinking",
        "label": "Qwen3.8-Max VL",
        "vision": True,
    },
    {
        "id": "Qwen/Qwen3.8-Flash-Next",
        "label": "Qwen3.8 Flash Next",
        "vision": True,
    },
    {
        "id": "Qwen/Qwen3.8-2.4T-A95B",
        "label": "Qwen3.8-Max",
        "vision": False,
    },
)
_MODAL_TEXT_ONLY_MODELS = frozenset(
    str(row["id"]).lower() for row in MODAL_MODEL_CATALOG if not row.get("vision")
)
_KNOWN_PROVIDERS = ("AUTO", "OPENAI", "ANTHROPIC", "GEMINI", "GROK", "MODAL", "OPENAI_COMPATIBLE")
_provider_error: contextvars.ContextVar[str] = contextvars.ContextVar("llm_provider_error", default="")
_SECRET_RE = re.compile(r"(?i)bearer\s+\S+|\b(?:sk-|xai-|AIza|wk-|ws-)[A-Za-z0-9_\-]{6,}")
# A slow reasoning model is not cut off mid-answer. Connect still fails fast.
AI_HTTP_TIMEOUT = httpx.Timeout(connect=30.0, read=None, write=60.0, pool=30.0)


SECTION_KEYS: tuple[str, ...] = (
    "EXECUTIVE_SUMMARY",
    "EXPOSURE_TIV",
    "LOSS_EXPERIENCE",
    "STRUCTURE_PRICING",
    "KEY_TERMS",
    "LINE_SIZING",
)
DRAFT_MODES: tuple[str, ...] = ("OFF", "ON_NEW_FILES")
# Older settings used two switches for the same idea. Both mean the section
# refreshes when a new submission file arrives, and stays put until then.
_LEGACY_SECTION_MODES = {"MANUAL": "ON_NEW_FILES", "DRAFT_ON_RENEWAL": "ON_NEW_FILES"}


class AiSettingsOut(CamelModel):
    provider: AiProviderType = "AUTO"
    model: str = ""
    base_url: str = ""
    has_api_key: bool = False
    masked_api_key: str = ""
    automation_mode: AutomationMode = "COPILOT"
    active_resolved_provider: str = "DATA_SYNTHESIS"
    section_modes: dict[str, str] = Field(default_factory=dict)
    section_instructions: dict[str, str] = Field(default_factory=dict)
    # True when the deployment has switched AI off (KRAKEN_AI_DISABLED).
    ai_disabled: bool = False
    # Why no model call will be made with these settings. Empty when calls can go out.
    unavailable_reason: str = ""


class AiSettingsUpdateRequest(CamelModel):
    provider: AiProviderType = "AUTO"
    model: str = ""
    base_url: str = ""
    api_key: str | None = None  # None = keep existing stored key; "" = clear stored key
    automation_mode: AutomationMode = "COPILOT"
    section_modes: dict[str, str] | None = None  # None = keep stored map
    section_instructions: dict[str, str] | None = None  # None = keep stored map


class AgentActionItem(CamelModel):
    title: str
    detail: str
    priority: Literal["HIGH", "MEDIUM", "INFO"] = "MEDIUM"


class AiAgentRunRequest(CamelModel):
    agent_role: AgentRole
    programme_id: str | None = None
    plan_id: str | None = None
    user_prompt: str = ""


class AiAgentRunResponse(CamelModel):
    agent_role: AgentRole
    programme_id: str | None = None
    headline: str
    summary: str
    risk_flags: list[str] = Field(default_factory=list)
    recommendations: list[AgentActionItem] = Field(default_factory=list)
    provider_used: str
    model_used: str
    manifest_id: str | None = None
    generated_at: str


def _mask_key(key: str) -> str:
    return mask_secret(key)


_DEFAULT_PROVIDER_URLS = {
    "OPENAI": "https://api.openai.com/v1",
    "ANTHROPIC": "https://api.anthropic.com",
    "GEMINI": "https://generativelanguage.googleapis.com",
    "GROK": GROK_BASE_URL,
    "DATA_SYNTHESIS": "",
}


AI_DISABLED_ENV = "KRAKEN_AI_DISABLED"
AI_ALLOWED_HOSTS_ENV = "KRAKEN_AI_ALLOWED_HOSTS"
AI_PROXY_DNS_ENV = "KRAKEN_AI_HOSTS_RESOLVED_BY_PROXY"
AI_DISABLED_MESSAGE = "AI is disabled for this deployment."
# Vendor hosts the built-in providers call. Modal gives each endpoint its own
# name under modal.direct (dashboard endpoints) or modal.run (self-hosted vLLM or
# SGLang apps), so those entries are suffixes.
_OFFICIAL_AI_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.x.ai",
    ".modal.direct",
    ".modal.run",
)
# Providers whose call goes to a URL taken from settings or the environment.
_URL_PROVIDERS = frozenset({"OPENAI", "OPENAI_COMPATIBLE", "GROK", "MODAL"})
_UNCONFIGURED = ("DATA_SYNTHESIS", "actuarial-deterministic-v1", "", "")


def ai_disabled() -> bool:
    """Deployment switch. When set, no model call leaves this server."""
    return (os.environ.get(AI_DISABLED_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}


def _url_host(url: str) -> str:
    try:
        return (urlsplit((url or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _host_matches(host: str, entry: str) -> bool:
    """An entry is an exact host, or a suffix when it starts with a dot."""
    if entry.startswith("."):
        return len(host) > len(entry) and host.endswith(entry)
    return host == entry


def _allowed_host_entry(item: str) -> str:
    """One entry of the allowed list as a bare host. A URL or a host:port is cut down to its host."""
    entry = item.strip().lower()
    if "://" in entry:
        return _url_host(entry)
    entry = entry.split("/", 1)[0]
    # host:port, but not a bare IPv6 address (more than one colon).
    if entry.count(":") == 1:
        entry = entry.split(":", 1)[0]
    return entry.rstrip(".")


def _operator_ai_hosts() -> tuple[str, ...]:
    """Hosts approved in deployment config: the allowed list and the endpoint URLs set in the environment."""
    listed = [_allowed_host_entry(item) for item in (os.environ.get(AI_ALLOWED_HOSTS_ENV) or "").split(",")]
    from_urls = [_url_host(os.environ.get("ROARING_LION_AI_BASE_URL") or ""), _url_host(modal_env_base_url())]
    return tuple(item for item in (*listed, *from_urls) if item.strip("."))


def _proxy_resolves_ai_hosts() -> bool:
    """Deployment switch for servers that reach the network only through an egress proxy.

    The proxy does the name lookup there, so a name this server cannot resolve is still
    called. It applies only to a host the deployment named exactly. Off unless set.
    """
    return (os.environ.get(AI_PROXY_DNS_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}


def ai_endpoint_problem(url: str, *, resolve: bool = True) -> str:
    """Why this endpoint may not receive model calls, in plain words. Empty when it may.

    The host must be a built-in vendor host or one the deployment approved. Only
    an exact host the deployment named may sit on the company network. Vendor
    names are not looked up: a user cannot change where they point.

    A name that does not resolve here is refused. The one exception is an exact
    host the deployment named, on a deployment that says its egress proxy does
    the lookup (KRAKEN_AI_HOSTS_RESOLVED_BY_PROXY). Plain http passes only for an
    exact named host and only with KRAKEN_ALLOW_INSECURE_OUTBOUND set.
    """
    host = _url_host(url)
    operator = _operator_ai_hosts()
    official = any(_host_matches(host, entry) for entry in _OFFICIAL_AI_HOSTS)
    named = bool(host) and host in operator
    approved = official or named or any(_host_matches(host, entry) for entry in operator)
    try:
        check_outbound_url(
            url,
            field="The AI endpoint",
            allow_internal=named,
            resolve=resolve and approved and not official,
            unresolved_ok=named and _proxy_resolves_ai_hosts(),
            allow_http_host=named,
        )
    except OutboundUrlError as exc:
        reason = str(exc)
        if named and "could not be looked up" in reason:
            reason += (
                f" If this server reaches the network through an egress proxy, "
                f"an administrator can set {AI_PROXY_DNS_ENV}=1."
            )
        return reason
    if not approved:
        return (
            f"The AI endpoint host {host} is not on the approved list for this deployment. "
            f"An administrator can approve it with {AI_ALLOWED_HOSTS_ENV}."
        )
    return ""


def _destination_fingerprint(raw: dict[str, Any]) -> tuple[str, str]:
    """Provider and outbound URL a saved key would be sent to."""
    probe = dict(raw)
    if not str(probe.get("api_key") or "").strip():
        probe["api_key"] = "sk-destination-probe"
    provider, _model, _key, url = _resolve_configured_provider(probe)
    return provider, (url or "").rstrip("/")


def _secret_in_use(raw: dict[str, Any]) -> str:
    """The credential the router would send for these settings, if any."""
    _provider, _model, key, _url = _resolve_configured_provider(raw)
    if not key or key == "local":
        return ""
    return key


def _custom_destination(provider: str, url: str) -> bool:
    if provider in {"MODAL", "OPENAI_COMPATIBLE"}:
        return bool((url or "").strip())
    default = _DEFAULT_PROVIDER_URLS.get(provider, "")
    cleaned = (url or "").rstrip("/")
    return bool(cleaned) and cleaned != default.rstrip("/")


def _environment_address(provider: str) -> str:
    """The only URL an environment credential may be sent to."""
    if provider == "MODAL":
        return normalize_modal_base_url(modal_env_base_url())
    if provider == "OPENAI":
        return (os.environ.get("ROARING_LION_AI_BASE_URL") or "").strip() or "https://api.openai.com/v1"
    if provider == "ANTHROPIC":
        return "https://api.anthropic.com"
    if provider == "GEMINI":
        return "https://generativelanguage.googleapis.com"
    if provider == "GROK":
        return GROK_BASE_URL
    if provider == "OPENAI_COMPATIBLE":
        return (os.environ.get("ROARING_LION_AI_BASE_URL") or "").strip()
    return ""


def _deliver_provider(
    provider: str, model: str, key: str, url: str, stored_key: str
) -> tuple[str, str, str, str]:
    """Environment credentials never follow a settings URL."""
    if key and key != "local" and key != (stored_key or ""):
        pinned = _environment_address(provider)
        if not pinned:
            return "DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""
        url = pinned
    return provider, model, key, url


def _real_api_key(value: str | None) -> str | None:
    """None means keep the stored key. Empty string clears it. A mask also keeps it."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return ""
    if looks_masked(text):
        return None
    return text


def _load_raw_ai_settings() -> dict[str, Any]:
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY)
        if rec and rec.value_json:
            try:
                data = json.loads(rec.value_json)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def _provider_from_model(model: str) -> str | None:
    name = (model or "").strip().lower()
    if name.startswith("grok"):
        return "GROK"
    if name.startswith("claude"):
        return "ANTHROPIC"
    if name.startswith("gemini"):
        return "GEMINI"
    if name.startswith("gpt"):
        return "OPENAI"
    return None


def _provider_from_key(key: str) -> str | None:
    token = (key or "").strip()
    if token.startswith("xai-"):
        return "GROK"
    if token.startswith("sk-ant-"):
        return "ANTHROPIC"
    if token.startswith("AIza"):
        return "GEMINI"
    if token.startswith("sk-"):
        return "OPENAI"
    return None


def _route_saved_key(model: str, stored_key: str, base_url: str) -> tuple[str, str, str, str] | None:
    """Use a key saved on Auto-detect. A model prefix wins, then the key prefix, then a base URL."""
    guessed = _provider_from_model(model) or (_provider_from_key(stored_key) if stored_key else None)
    if guessed == "GROK" and stored_key:
        return "GROK", (model or DEFAULT_MODELS["GROK"]), stored_key, GROK_BASE_URL
    if guessed == "ANTHROPIC" and stored_key:
        return "ANTHROPIC", (model or DEFAULT_MODELS["ANTHROPIC"]), stored_key, "https://api.anthropic.com"
    if guessed == "GEMINI" and stored_key:
        return "GEMINI", (model or DEFAULT_MODELS["GEMINI"]), stored_key, "https://generativelanguage.googleapis.com"
    if guessed == "OPENAI" and stored_key:
        return "OPENAI", (model or DEFAULT_MODELS["OPENAI"]), stored_key, (base_url or "https://api.openai.com/v1")
    if base_url:
        return "OPENAI_COMPATIBLE", (model or DEFAULT_MODELS["OPENAI_COMPATIBLE"]), (stored_key or "local"), base_url
    return None


def normalize_modal_base_url(url: str) -> str:
    """Turn a Modal hostname or OpenAI base URL into the `/v1` root we post under.

    Dashboard URLs look like ``https://<name>.<region>.modal.direct``. Chat
    completions are at ``{url}/v1/chat/completions``. A value that already ends
    in ``/v1`` is left alone so a self-hosted vLLM or SGLang URL is not doubled.
    """
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
        lowered = cleaned.lower()
    if lowered.endswith("/v1"):
        return cleaned
    return f"{cleaned}/v1"


def modal_env_api_key() -> str:
    """Proxy token from the environment. A saved settings key wins over this.

    Modal's documented credential is ``MODAL_PROXY_TOKEN_ID`` and
    ``MODAL_PROXY_TOKEN_SECRET``, sent as ``Bearer {id}.{secret}``.
    ``MODAL_API_KEY`` (and the ``ROARING_LION_`` prefix) accepts that joined
    value when it is already stored as one secret.
    """
    direct = (
        os.environ.get("ROARING_LION_MODAL_API_KEY") or os.environ.get("MODAL_API_KEY") or ""
    ).strip()
    if direct:
        return direct
    token_id = (os.environ.get("MODAL_PROXY_TOKEN_ID") or "").strip()
    token_secret = (os.environ.get("MODAL_PROXY_TOKEN_SECRET") or "").strip()
    if token_id and token_secret:
        return f"{token_id}.{token_secret}"
    return ""


def modal_env_base_url() -> str:
    return (os.environ.get("ROARING_LION_MODAL_BASE_URL") or os.environ.get("MODAL_BASE_URL") or "").strip()


def modal_chat_target(base_url: str, api_key: str) -> tuple[str, dict[str, str]]:
    """OpenAI-compatible chat URL and headers for a Modal Model API or endpoint."""
    root = normalize_modal_base_url(base_url)
    url = f"{root}/chat/completions" if root else ""
    headers = {"Content-Type": "application/json"}
    secret = (api_key or "").strip()
    if secret and secret != "local":
        headers["Authorization"] = f"Bearer {secret}"
    return url, headers


def modal_model_accepts_images(model: str) -> bool:
    """Whether to attach page images. Unknown model IDs try images once.

    Modal's API accepts images as ``image_url`` parts on vision models. It does
    not accept PDF bytes. Text-only IDs in the catalog skip the image parts;
    the extracted document text is still in the user payload. Any other ID,
    including a self-hosted model, tries images and drops them if the API
    refuses that content.
    """
    name = (model or "").strip().lower()
    if not name:
        return False
    return name not in _MODAL_TEXT_ONLY_MODELS


def modal_rejects_images(reason: str) -> bool:
    """True when a 400 says this model will not take image parts."""
    text = (reason or "").lower()
    if not any(token in text for token in ("image", "image_url", "vision", "multimodal")):
        return False
    return any(
        token in text
        for token in (
            "not support",
            "unsupported",
            "invalid",
            "unrecognized",
            "unknown",
            "only accept",
            "text only",
            "must be a string",
            "expected text",
        )
    )


def resolve_active_provider(raw: dict[str, Any] | None = None) -> tuple[str, str, str, str]:
    """Return (provider, model, api_key, base_url). Falls back to DATA_SYNTHESIS if unconfigured.

    A deployment with AI switched off, or an endpoint that is not approved,
    reads as unconfigured here so no caller sends anything.
    """
    if ai_disabled():
        return _UNCONFIGURED
    resolved = _resolve_configured_provider(raw)
    if resolved[0] in _URL_PROVIDERS and ai_endpoint_problem(resolved[3], resolve=False):
        return _UNCONFIGURED
    return resolved


def _resolve_configured_provider(raw: dict[str, Any] | None = None) -> tuple[str, str, str, str]:
    """What the saved settings and environment name, before the deployment rules are applied."""
    cfg = raw if raw is not None else _load_raw_ai_settings()
    pref_prov = str(cfg.get("provider") or os.environ.get("ROARING_LION_AI_PROVIDER") or "AUTO").upper()
    pref_model = str(cfg.get("model") or os.environ.get("ROARING_LION_AI_MODEL") or "").strip()
    pref_url = str(cfg.get("base_url") or os.environ.get("ROARING_LION_AI_BASE_URL") or "").strip()
    stored_key = str(cfg.get("api_key") or "").strip()

    openai_key = stored_key if pref_prov == "OPENAI" and stored_key else (os.environ.get("ROARING_LION_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    anth_key = stored_key if pref_prov == "ANTHROPIC" and stored_key else (os.environ.get("ROARING_LION_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    gem_key = stored_key if pref_prov == "GEMINI" and stored_key else (os.environ.get("ROARING_LION_GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()

    if pref_prov == "OPENAI_COMPATIBLE" and pref_url:
        return _deliver_provider(
            "OPENAI_COMPATIBLE",
            (pref_model or DEFAULT_MODELS["OPENAI_COMPATIBLE"]),
            (stored_key or "local"),
            pref_url,
            stored_key,
        )
    # Modal is used only when it is the selected provider. An environment key
    # must not take over Auto-detect or another provider's saved settings.
    # No key or no Model API URL means the provider is not configured.
    if pref_prov == "MODAL":
        saved_url = str(cfg.get("base_url") or "").strip()
        if stored_key:
            modal_key = stored_key
            modal_url = normalize_modal_base_url(saved_url or modal_env_base_url() or pref_url)
        else:
            # Environment credentials stay on the process Modal URL. A settings
            # URL alone must not receive the environment key.
            modal_key = modal_env_api_key()
            modal_url = normalize_modal_base_url(modal_env_base_url())
        # A generic ROARING_LION_AI_MODEL must not replace a blank Modal model.
        # The documented default is used unless this provider was chosen in the
        # environment and that variable names a model.
        modal_model = str(cfg.get("model") or "").strip()
        if not modal_model and str(os.environ.get("ROARING_LION_AI_PROVIDER") or "").upper() == "MODAL":
            modal_model = str(os.environ.get("ROARING_LION_AI_MODEL") or "").strip()
        if modal_key and modal_url:
            return _deliver_provider(
                "MODAL", (modal_model or DEFAULT_MODELS["MODAL"]), modal_key, modal_url, stored_key
            )
        return "DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""
    # Grok uses only the key saved in AI settings. No saved key means the provider
    # is not configured, even when another provider's environment key is present.
    if pref_prov == "GROK":
        if stored_key:
            return _deliver_provider("GROK", (pref_model or DEFAULT_MODELS["GROK"]), stored_key, GROK_BASE_URL, stored_key)
        return "DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""
    if pref_prov == "OPENAI" and (stored_key or openai_key):
        return _deliver_provider(
            "OPENAI",
            (pref_model or DEFAULT_MODELS["OPENAI"]),
            (stored_key or openai_key),
            (pref_url or "https://api.openai.com/v1"),
            stored_key,
        )
    if pref_prov == "ANTHROPIC" and (stored_key or anth_key):
        return _deliver_provider(
            "ANTHROPIC",
            (pref_model or DEFAULT_MODELS["ANTHROPIC"]),
            (stored_key or anth_key),
            "https://api.anthropic.com",
            stored_key,
        )
    if pref_prov == "GEMINI" and (stored_key or gem_key):
        return _deliver_provider(
            "GEMINI",
            (pref_model or DEFAULT_MODELS["GEMINI"]),
            (stored_key or gem_key),
            "https://generativelanguage.googleapis.com",
            stored_key,
        )
    # A chosen provider is the only one used. Without its key or URL it is not
    # configured, and the call must not go to another vendor's environment key.
    if pref_prov in {"OPENAI", "ANTHROPIC", "GEMINI", "OPENAI_COMPATIBLE"}:
        return "DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""

    # Auto-detect uses a saved key. The model name wins, then the key prefix.
    # An unrecognized saved key is left unused so an environment key can still match.
    if pref_prov == "AUTO" and stored_key:
        routed = _route_saved_key(pref_model, stored_key, pref_url)
        if routed is not None:
            return _deliver_provider(*routed, stored_key)

    # AUTO resolution across configured environment keys
    if gem_key:
        return _deliver_provider(
            "GEMINI", (pref_model or DEFAULT_MODELS["GEMINI"]), gem_key, "https://generativelanguage.googleapis.com", stored_key
        )
    if anth_key:
        return _deliver_provider(
            "ANTHROPIC", (pref_model or DEFAULT_MODELS["ANTHROPIC"]), anth_key, "https://api.anthropic.com", stored_key
        )
    if openai_key:
        return _deliver_provider(
            "OPENAI", (pref_model or DEFAULT_MODELS["OPENAI"]), openai_key, "https://api.openai.com/v1", stored_key
        )
    if pref_url:
        return _deliver_provider(
            "OPENAI_COMPATIBLE",
            (pref_model or DEFAULT_MODELS["OPENAI_COMPATIBLE"]),
            (stored_key or "local"),
            pref_url,
            stored_key,
        )

    return "DATA_SYNTHESIS", "actuarial-deterministic-v1", "", ""


def _canonical_section_mode(value: object) -> str | None:
    mode = str(value or "").strip().upper()
    mapped = _LEGACY_SECTION_MODES.get(mode, mode)
    if mapped in DRAFT_MODES:
        return mapped
    return None


def _stored_section_modes(raw: dict[str, Any]) -> dict[str, str]:
    stored = raw.get("section_modes")
    modes = {key: "OFF" for key in SECTION_KEYS}
    if isinstance(stored, dict):
        for key, value in stored.items():
            mode = _canonical_section_mode(value)
            if key in modes and mode is not None:
                modes[key] = mode
    return modes


def _stored_section_instructions(raw: dict[str, Any]) -> dict[str, str]:
    stored = raw.get("section_instructions")
    if not isinstance(stored, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key, value in stored.items():
        text = str(value or "").strip()
        if key in SECTION_KEYS and text:
            cleaned[key] = text[:2000]
    return cleaned


def _replace_section_modes(incoming: dict[str, str]) -> dict[str, str]:
    modes = {key: "OFF" for key in SECTION_KEYS}
    for key, value in incoming.items():
        if key not in modes:
            raise ValueError(f"Unknown section: {key}")
        mode = _canonical_section_mode(value)
        if mode is None:
            raise ValueError(f"Invalid section mode: {key}")
        modes[key] = mode
    return modes


def _replace_section_instructions(incoming: dict[str, str]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for key, value in incoming.items():
        if key not in SECTION_KEYS:
            raise ValueError(f"Unknown section: {key}")
        text = str(value or "").strip()
        if not text:
            continue
        if len(text) > 2000:
            raise ValueError(f"Section instruction is too long: {key}")
        cleaned[key] = text
    return cleaned


def get_ai_settings() -> AiSettingsOut:
    raw = _load_raw_ai_settings()
    resolved_prov, _, resolved_key, resolved_url = _resolve_configured_provider(raw)
    disabled = ai_disabled()
    unavailable = ""
    if disabled:
        unavailable = AI_DISABLED_MESSAGE
    elif resolved_prov in _URL_PROVIDERS:
        unavailable = ai_endpoint_problem(resolved_url, resolve=False)
    # Report the key the router will actually send. "local" means an endpoint with no secret.
    report_key = "" if resolved_key == "local" else resolved_key
    prov_val = str(raw.get("provider") or "AUTO").upper()
    if prov_val not in _KNOWN_PROVIDERS:
        prov_val = "AUTO"
    stored_key = str(raw.get("api_key") or "").strip()
    # A Modal key saved before the Model API URL is filled in still has to show
    # as saved. Calls stay on the deterministic path until both exist.
    if prov_val == "MODAL" and stored_key:
        report_key = stored_key
    mode_val = str(raw.get("automation_mode") or "COPILOT").upper()
    has_key = resolved_prov != "DATA_SYNTHESIS" and bool(resolved_key)
    if prov_val == "MODAL" and stored_key:
        has_key = True
    return AiSettingsOut(
        provider=prov_val,  # type: ignore[arg-type]
        model=str(raw.get("model") or ""),
        base_url=str(raw.get("base_url") or ""),
        has_api_key=has_key,
        masked_api_key=_mask_key(report_key),
        automation_mode="AUTO_PIPELINE" if mode_val == "AUTO_PIPELINE" else "COPILOT",
        active_resolved_provider="DATA_SYNTHESIS" if disabled else resolved_prov,
        section_modes=_stored_section_modes(raw),
        section_instructions=_stored_section_instructions(raw),
        ai_disabled=disabled,
        unavailable_reason=unavailable,
    )


def save_ai_settings(req: AiSettingsUpdateRequest) -> AiSettingsOut:
    raw = _load_raw_ai_settings()
    _public_ai_keys = ("provider", "model", "base_url", "automation_mode")
    before_public = {key: raw.get(key) for key in _public_ai_keys}
    stored_key = str(raw.get("api_key") or "").strip()
    before = _destination_fingerprint(raw)
    incoming_key = _real_api_key(req.api_key)
    raw["provider"] = req.provider
    raw["model"] = req.model.strip()
    raw["base_url"] = req.base_url.strip()
    if raw["base_url"]:
        # The URL must be well formed and must not point inside this network. Whether
        # its host is approved is decided when a call is about to be made.
        operator_named = _url_host(raw["base_url"]) in _operator_ai_hosts()
        check_outbound_url(
            raw["base_url"],
            field="Endpoint base URL",
            allow_internal=operator_named,
            resolve=False,
            allow_http_host=operator_named,
        )
    raw["automation_mode"] = req.automation_mode
    if incoming_key is not None:
        raw["api_key"] = incoming_key
    if req.section_modes is not None:
        raw["section_modes"] = _replace_section_modes(req.section_modes)
    if req.section_instructions is not None:
        raw["section_instructions"] = _replace_section_instructions(req.section_instructions)

    after = _destination_fingerprint(raw)
    destination_changed = before != after
    new_key_supplied = bool(incoming_key)
    stored_after = str(raw.get("api_key") or "").strip()
    if destination_changed and not new_key_supplied:
        # A saved key must be entered again for any destination change. An
        # environment key must not follow settings onto a custom endpoint.
        if stored_after or (_secret_in_use(raw) and _custom_destination(*after)):
            raise ValueError("Enter the API key again when the provider destination changes.")

    if incoming_key == "":
        # A cleared key must not leave a caller-chosen URL for the next saved key.
        provider_after = str(raw.get("provider") or "").upper()
        url_after = str(raw.get("base_url") or "").strip()
        if provider_after == "MODAL":
            env_url = normalize_modal_base_url(modal_env_base_url())
            saved_url = normalize_modal_base_url(url_after)
            if saved_url and saved_url != env_url:
                raw["base_url"] = ""
        elif _custom_destination(provider_after, url_after):
            raw["base_url"] = ""

    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, AI_SETTINGS_PREF_KEY)
        if rec is None:
            rec = DeskPreferenceRecord(pref_key=AI_SETTINGS_PREF_KEY)
            db.add(rec)
        rec.value_json = json.dumps(raw)
        rec.updated_at = datetime.now(timezone.utc)
        from app.services.audit_trail import record_settings_change

        record_settings_change(
            db,
            summary="AI settings saved",
            before=before_public,
            after={key: raw.get(key) for key in _public_ai_keys},
        )
        db.commit()
    from app.services.secret_redaction import invalidate_preference_secret_cache

    invalidate_preference_secret_cache()
    return get_ai_settings()


def save_ai_settings_preference(value: Any) -> dict[str, Any]:
    """Write AI settings from the generic preferences API without echoing the key."""
    if not isinstance(value, dict):
        raise ValueError("AI provider settings must be an object")
    raw = _load_raw_ai_settings()

    def _field(*names: str, default: Any = "") -> Any:
        for name in names:
            if name in value:
                return value[name]
        return default

    provider = str(_field("provider", default=raw.get("provider") or "AUTO") or "AUTO").upper()
    if provider not in _KNOWN_PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}")
    stored_provider = str(raw.get("provider") or "AUTO").upper()
    stored_url = str(raw.get("base_url") or "").strip()
    incoming_url = str(_field("base_url", "baseUrl", default=stored_url) or "").strip()
    api_key_in = _field("api_key", "apiKey", default=None)
    if api_key_in is not None:
        api_key_in = str(api_key_in)
    # Preferences can change models and section settings. The provider, URL, and key
    # can change only through AI settings, where a destination change asks for the key again.
    key_change = _real_api_key(api_key_in) if api_key_in is not None else None
    if provider != stored_provider or incoming_url != stored_url or key_change is not None:
        raise ValueError("Change the provider, endpoint, or API key from AI settings.")
    req = AiSettingsUpdateRequest(
        provider=stored_provider,  # type: ignore[arg-type]
        model=str(_field("model", default=raw.get("model") or "") or ""),
        base_url=stored_url,
        api_key=api_key_in,
        automation_mode=(
            "AUTO_PIPELINE"
            if str(_field("automation_mode", "automationMode", default=raw.get("automation_mode") or "COPILOT")).upper()
            == "AUTO_PIPELINE"
            else "COPILOT"
        ),
        section_modes=_field("section_modes", "sectionModes", default=None),
        section_instructions=_field("section_instructions", "sectionInstructions", default=None),
    )
    save_ai_settings(req)
    saved = _load_raw_ai_settings()
    from app.services.secret_redaction import redact_secrets

    return redact_secrets(saved)


def consume_provider_error() -> str:
    """Sanitized reason from the last provider call on this task. Cleared after it is read."""
    reason = _provider_error.get()
    _provider_error.set("")
    return reason


def sanitize_provider_detail(text: str, secret: str = "") -> str:
    """Short provider text safe to show on a file or a note. API keys are removed."""
    from app.services.secret_redaction import scrub_text

    cleaned = " ".join(str(text or "").split())
    if secret:
        cleaned = cleaned.replace(secret, "[redacted]")
        if "." in secret:
            for part in secret.split("."):
                if part:
                    cleaned = cleaned.replace(part, "[redacted]")
    cleaned = scrub_text(cleaned)
    cleaned = _SECRET_RE.sub("[redacted]", cleaned)
    return cleaned[:180]


def _remember_provider_error(reason: str) -> None:
    _provider_error.set(" ".join((reason or "").split())[:220])


def _grok_rejects_max_tokens(reason: str) -> bool:
    """True when Grok refused max_tokens and named the replacement field."""
    text = (reason or "").lower()
    if "max_tokens" not in text:
        return False
    return "max_completion_tokens" in text or "not supported" in text or "unsupported" in text or "unknown" in text


def _http_failure_reason(resp: Any, *, secret: str) -> str:
    snippet = ""
    payload: Any = None
    try:
        payload = resp.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            snippet = str(err.get("message") or err.get("code") or err.get("type") or "")
        elif isinstance(err, str):
            snippet = err
        elif payload.get("message"):
            snippet = str(payload.get("message"))
    elif isinstance(payload, str):
        snippet = payload
    if not snippet:
        raw = getattr(resp, "text", "")
        snippet = raw if isinstance(raw, str) else ""
    snippet = sanitize_provider_detail(snippet, secret)
    status = getattr(resp, "status_code", "?")
    if snippet and snippet != "[redacted]":
        return f"HTTP {status}: {snippet}"[:220]
    return f"HTTP {status}"


def _image_parts_openai(images: list[tuple[str, bytes]]) -> list[dict[str, Any]]:
    """OpenAI-compatible vision parts. xAI Grok accepts this data-URI shape and rejects extra fields."""
    parts: list[dict[str, Any]] = []
    for mime, data in images:
        if not data:
            continue
        encoded = base64.b64encode(data).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
    return parts


def complete_json_agnostic(
    *,
    system_prompt: str,
    user_payload: dict[str, Any],
    timeout_s: float = 22.0,
    images: list[tuple[str, bytes]] | None = None,
    read_timeout_s: float | None = None,
    max_output_tokens: int | None = None,
) -> tuple[dict[str, Any] | None, str, str]:
    """Call whichever LLM provider is configured and parse structured JSON output.

    ``images`` are page pictures ``(mime, bytes)`` already extracted by the
    platform. Grok, Modal vision models, and the other chat providers receive
    them as image parts. Modal does not accept PDF bytes; spreadsheets, Word
    files, and email stay in the extracted text. A Modal text-only model, or a
    model that refuses images, is called again with that text only. No image
    means the user message stays text, as before. A failed call leaves a
    sanitized reason for ``consume_provider_error``. The reason never includes
    an API key.
    """
    _provider_error.set("")
    if ai_disabled():
        return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"
    prov, model, api_key, base_url = resolve_active_provider()
    if prov == "DATA_SYNTHESIS":
        return None, prov, model

    user_str = json.dumps(user_payload, default=str)
    page_images = [(mime, data) for mime, data in (images or []) if data]
    # timeout_s and read_timeout_s stay in the signature so existing callers type-check.
    # Neither one limits the read. grok-4 is allowed to finish. Connect, write, and pool still time out.
    del timeout_s, read_timeout_s
    secret = api_key if api_key and api_key != "local" else ""
    request_timeout = AI_HTTP_TIMEOUT

    def _fail_http(resp: Any) -> None:
        reason = _http_failure_reason(resp, secret=secret)
        _remember_provider_error(reason)
        logger.warning("AI provider %s returned %s", prov, reason)

    try:
        if prov in ("OPENAI", "OPENAI_COMPATIBLE", "GROK", "MODAL"):
            if prov == "MODAL":
                url, headers = modal_chat_target(base_url, secret)
            else:
                url = f"{base_url.rstrip('/')}/chat/completions"
                headers = {"Content-Type": "application/json"}
                if secret:
                    headers["Authorization"] = f"Bearer {secret}"
            # Checked again here, with a name lookup, because this is the address that is called.
            refused = ai_endpoint_problem(url)
            if refused:
                _remember_provider_error(refused)
                logger.warning("AI provider %s endpoint refused (%s)", prov, refused)
                return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"
            # Grok answers in its own words. Do not demand JSON and do not attach tools.
            # Modal follows the same JSON instruction as the other chat providers.
            # response_format is left off: some open models reject it and that used
            # to discard the whole call. The reply is parsed as JSON afterwards.
            instruction = system_prompt if prov == "GROK" else system_prompt + " Respond strictly with valid JSON."
            attach_images = bool(page_images) and (prov != "MODAL" or modal_model_accepts_images(model))
            user_content: str | list[dict[str, Any]] = user_str
            if attach_images:
                user_content = [{"type": "text", "text": user_str}, *_image_parts_openai(page_images)]
            body: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": user_content},
                ],
            }
            # Grok rejects temperature and response_format on current models, including
            # grok-4 and grok-4-fast-non-reasoning, and a rejection used to discard the
            # whole call. Leave those fields off. A long extraction may set max_tokens;
            # if that model wants max_completion_tokens instead, retry once.
            if prov != "GROK":
                body["temperature"] = 0.2
            if prov == "OPENAI":
                body["response_format"] = {"type": "json_object"}
            if max_output_tokens and max_output_tokens > 0:
                body["max_tokens"] = int(max_output_tokens)

            def _post(payload: dict[str, Any]) -> Any:
                # httpx.post does not follow redirects, so an approved host cannot pass the call on.
                return httpx.post(url, headers=headers, json=payload, timeout=request_timeout)

            resp = _post(body)
            if resp.status_code == 400 and prov == "GROK" and body.get("max_tokens"):
                reason = _http_failure_reason(resp, secret=secret)
                if _grok_rejects_max_tokens(reason):
                    body.pop("max_tokens", None)
                    body["max_completion_tokens"] = int(max_output_tokens or 0)
                    resp = _post(body)
            if (
                prov == "MODAL"
                and attach_images
                and resp.status_code == 400
                and modal_rejects_images(_http_failure_reason(resp, secret=secret))
            ):
                text_only = {
                    **body,
                    "messages": [
                        body["messages"][0],
                        {**body["messages"][1], "content": user_str},
                    ],
                }
                resp = _post(text_only)
            if resp.status_code == 200:
                message = (resp.json().get("choices") or [{}])[0].get("message") or {}
                return _provider_reply(message, keep_prose=prov == "GROK"), prov, model
            _fail_http(resp)

        elif prov == "ANTHROPIC":
            resp = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": int(max_output_tokens) if max_output_tokens and max_output_tokens > 0 else 1800,
                    "system": system_prompt + " Respond strictly with a raw JSON object (no markdown fences).",
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                [
                                    {"type": "text", "text": user_str},
                                    *[
                                        {
                                            "type": "image",
                                            "source": {
                                                "type": "base64",
                                                "media_type": mime,
                                                "data": base64.b64encode(data).decode("ascii"),
                                            },
                                        }
                                        for mime, data in page_images
                                    ],
                                ]
                                if page_images
                                else user_str
                            ),
                        }
                    ],
                },
                timeout=request_timeout,
            )
            if resp.status_code == 200:
                txt = resp.json()["content"][0]["text"]
                return _extract_json_dict(txt), prov, model
            _fail_http(resp)

        elif prov == "GEMINI":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            resp = httpx.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json={
                    "systemInstruction": {"parts": [{"text": system_prompt + " Return strictly valid JSON."}]},
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": user_str},
                                *[
                                    {
                                        "inline_data": {
                                            "mime_type": mime,
                                            "data": base64.b64encode(data).decode("ascii"),
                                        }
                                    }
                                    for mime, data in page_images
                                ],
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                        **(
                            {"maxOutputTokens": int(max_output_tokens)}
                            if max_output_tokens and max_output_tokens > 0
                            else {}
                        ),
                    },
                },
                timeout=request_timeout,
            )
            if resp.status_code == 200:
                candidates = resp.json().get("candidates") or []
                if candidates:
                    txt = candidates[0]["content"]["parts"][0]["text"]
                    return _extract_json_dict(txt), prov, model
            else:
                _fail_http(resp)
    except httpx.ConnectTimeout:
        reason = "timed out connecting to the provider"
        _remember_provider_error(reason)
        logger.warning("AI provider %s %s", prov, reason)
    except httpx.TimeoutException:
        reason = "the provider timed out"
        _remember_provider_error(reason)
        logger.warning("AI provider %s %s", prov, reason)
    except Exception as exc:
        detail = sanitize_provider_detail(str(exc), secret)
        reason = type(exc).__name__ if not detail or detail == "[redacted]" else f"{type(exc).__name__}: {detail}"
        _remember_provider_error(reason)
        logger.warning("AI provider %s call failed (%s)", prov, reason)

    return None, "DATA_SYNTHESIS", "actuarial-deterministic-v1"


def _message_text(message: Any) -> str:
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or part.get("content") or ""))
            else:
                parts.append(str(part or ""))
        content = "".join(parts)
    text = str(content or "").strip()
    if text:
        return text
    return str(message.get("reasoning_content") or "").strip()


def _provider_reply(message: Any, *, keep_prose: bool) -> dict[str, Any] | None:
    """Use a JSON answer when the model returned one. A Grok prose reply is still an answer."""
    text = _message_text(message)
    parsed = _extract_json_dict(text)
    if isinstance(parsed, dict):
        answer = str(parsed.get("answer") or parsed.get("summary") or "").strip()
        headline = str(parsed.get("headline") or "").strip()
        if parsed.get("calculation") and not answer:
            return parsed
        if answer or headline:
            if not answer:
                parsed = {**parsed, "answer": headline}
            return parsed
        return parsed
    if keep_prose and text:
        return {"headline": "", "answer": text}
    return None


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def _json_candidates(text: str) -> list[str]:
    """Fenced blocks first, then the raw reply. A fence may sit after a sentence."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    found: list[str] = []
    for match in _JSON_FENCE_RE.finditer(cleaned):
        block = match.group(1).strip()
        if block:
            found.append(block)
    if cleaned.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", cleaned, count=1, flags=re.I)
        stripped = re.sub(r"\s*```\s*$", "", stripped).strip()
        if stripped and stripped not in found:
            found.append(stripped)
    if cleaned not in found:
        found.append(cleaned)
    return found


def _salvage_truncated_json(fragment: str) -> Any:
    """Keep complete objects when a long claims list was cut off mid-row.

    The fragment must start with ``{`` or ``[``. An unfinished trailing element
    is dropped and the containers that were still open are closed.
    """
    if not fragment or fragment[0] not in "{[":
        return None
    in_string = False
    escape = False
    stack: list[str] = []
    last_good = -1
    stack_at_good: list[str] = []
    index = 0
    while index < len(fragment):
        char = fragment[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            index += 1
            continue
        if char in "{[":
            stack.append(char)
            index += 1
            continue
        if char in "}]":
            if not stack:
                break
            opener = stack.pop()
            if (char == "}" and opener != "{") or (char == "]" and opener != "["):
                break
            if not stack:
                try:
                    return json.loads(fragment[: index + 1])
                except json.JSONDecodeError:
                    return None
            last_good = index
            stack_at_good = list(stack)
            index += 1
            continue
        index += 1
    if last_good < 0 or not stack_at_good:
        return None
    closing = "".join("}" if opener == "{" else "]" for opener in reversed(stack_at_good))
    try:
        return json.loads(fragment[: last_good + 1] + closing)
    except json.JSONDecodeError:
        return None


def _parse_json_value(candidate: str) -> Any:
    """A complete JSON value, or the longest complete prefix of a cut-off value."""
    stripped = (candidate or "").strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char not in "{[":
            continue
        try:
            value, _end = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            salvaged = _salvage_truncated_json(stripped[index:])
            if salvaged is not None:
                return salvaged
            continue
        return value
    return None


def _extract_json_value(text: str) -> Any:
    """JSON object or array from a reply, including fenced, wrapped, or truncated JSON."""
    for candidate in _json_candidates(text):
        value = _parse_json_value(candidate)
        if isinstance(value, (dict, list)):
            return value
    return None


def _extract_json_dict(text: str) -> dict[str, Any] | None:
    value = _extract_json_value(text)
    if isinstance(value, dict):
        return value
    return None


def _gather_agent_context(
    req: AiAgentRunRequest,
    contract_store: ContractStore,
    plan_store: BusinessPlanStore,
) -> dict[str, Any]:
    all_contracts = contract_store.list_contracts()
    ctx: dict[str, Any] = {
        "agentRole": req.agent_role,
        "userPrompt": req.user_prompt,
        "bookTotalDeals": len(all_contracts),
        "boundDeals": sum(1 for c in all_contracts if c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)),
    }
    if req.programme_id:
        c = contract_store.get_contract(req.programme_id)
        if c:
            layers = contract_layers(c, all_contracts=all_contracts)
            recipe = get_or_init_programme_recipe(c, all_contracts)
            burns = load_as_if_burn_events(c.programme_id)
            in_use = programme_our_amount(c)
            ctx["programme"] = {
                "programmeId": c.programme_id,
                "cedentName": c.cedent_name,
                "programmeName": c.programme_name,
                "status": c.status.value,
                "structure": c.structure.value,
                "limitM": c.limit,
                "attachmentM": c.attachment,
                "depositPremiumM": c.deposit_premium,
                "rolPct": round((c.rol or 0.0) * 100.0, 2),
                "signedLinePct": round((c.signed_line or 0.0) * 100.0, 2),
                "estimatedSignedLinePct": None if c.estimated_signed_line is None else round(c.estimated_signed_line * 100.0, 2),
                "writtenLinePct": round((c.written_line or 0.0) * 100.0, 2),
                # Empty when the layers have different lines.
                "lineInUsePct": None if in_use.share is None else round(in_use.share * 100.0, 2),
                "lineInUseBasis": in_use.basis_label,
                "perils": [p.value for p in c.perils],
                "regionPerils": c.region_perils,
                "simSetId": c.sim_set_id,
                "upliftRuleCount": len(c.uplift_set.rules),
                "layerCount": len(layers),
                "layers": [
                    {
                        "code": l.layer_code,
                        "name": l.label,
                        "type": l.node_type,
                        "limitM": l.limit,
                        "attM": l.attachment,
                        "rolPct": round((l.rol or 0.0) * 100.0, 2),
                        "lineInUsePct": None if l.our_share is None else round(l.our_share * 100.0, 2),
                    }
                    for l in layers
                ],
                "catRecipeStatus": recipe.status,
                "catPerilRuns": [r.model_dump() for r in recipe.peril_runs],
                "burnEventCount": len(burns),
                "maxHistBurnM": max((float(b.trended_ground_up_m or 0.0) for b in burns), default=0.0),
            }

    if req.agent_role == "SUBMISSIONS_INTAKE":
        with get_session() as db:
            drafts = (
                db.query(SubmissionDraftRecord)
                .order_by(SubmissionDraftRecord.created_at.desc())
                .limit(8)
                .all()
            )
            ctx["recentDrafts"] = [
                {
                    "draftId": d.draft_id,
                    "filename": d.source_filename,
                    "status": d.status,
                    "confidence": round(float(d.overall_confidence or 0.0) * 100.0, 1),
                }
                for d in drafts
            ]

    if req.agent_role == "PORTFOLIO_PLAN_ANALYST":
        plans = plan_store.list_plans()
        ctx["savedPlans"] = [{"planId": p.plan_id, "name": p.name, "targetDate": p.target_date} for p in plans[:5]]
        bound_gwp = sum(
            float(c.deposit_premium) * float(c.signed_line or 0.0)
            for c in all_contracts
            if c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS) and not is_hedge_direction(c.direction)
        )
        pipe_gwp = sum(
            float(programme_our_amount(c).our_premium or 0.0)
            for c in all_contracts
            if c.status in (ProgrammeStatus.QUOTED, ProgrammeStatus.FIRM_ORDER) and not is_hedge_direction(c.direction)
        )
        ctx["boundOurGwpM"] = round(bound_gwp, 2)
        ctx["pipelineOurGwpM"] = round(pipe_gwp, 2)

    return ctx


def _deterministic_agent_fallback(req: AiAgentRunRequest, ctx: dict[str, Any]) -> dict[str, Any]:
    p = ctx.get("programme") or {}
    pname = f"{p.get('cedentName', 'Book')} — {p.get('programmeName', '')}".strip(" —")
    role = req.agent_role

    if role == "SUBMISSIONS_INTAKE":
        drafts = ctx.get("recentDrafts") or []
        pending = [d for d in drafts if d.get("status") == "PENDING_REVIEW"]
        low_conf = [d for d in pending if float(d.get("confidence") or 0) < 75]
        return {
            "headline": f"Intake Queue Audit: {len(pending)} pending draft(s) ready for triage",
            "summary": (
                f"Scanned {len(drafts)} recent submission artifact(s). "
                + (
                    f"{len(low_conf)} draft(s) have extraction confidence below 75% and should have attachment/hours-clause fields verified before Confirm."
                    if low_conf
                    else "All pending drafts scored high extraction confidence and have sketched DAG towers ready to confirm into CMS."
                )
            ),
            "riskFlags": [f"Verify hours clause & loss-history currency on {d['filename']}" for d in low_conf[:3]],
            "recommendations": [
                {
                    "title": "Save Draft Edits Before Switching",
                    "detail": "Review extracted layer ROLs & reinstatements, click Save Draft, then Confirm Draft into CMS.",
                    "priority": "HIGH" if pending else "INFO",
                },
                {
                    "title": "Link Renewal Chain Automatically",
                    "detail": "Attach renewal SOVs/loss runs to existing cedents so YoY RARC and exposure deltas populate immediately.",
                    "priority": "MEDIUM",
                },
            ],
        }

    if role == "CAT_MODEL_QC":
        runs = p.get("catPerilRuns") or []
        perils = p.get("perils") or ["WS"]
        status = p.get("catRecipeStatus") or "DRAFT"
        return {
            "headline": f"Cat Modeling & EDM/CEDE Recipe QC — {pname} ({status})",
            "summary": (
                f"Deal covers {', '.join(perils)} across {len(runs)} configured Peril × Portfolio run(s). "
                + (
                    "Bind Snapshot is LOCKED with cryptographic lineage hashes — ready for repeatable book-wide model-update reruns."
                    if status == "LOCKED_AT_BIND"
                    else "Recipe is currently in DRAFT; verify split-portfolio mapping (e.g. Portfolios 1–3 for Hurricane, Portfolio 4 for Inland SCS) before binding."
                )
            ),
            "riskFlags": (
                ["Secondary peril (CS/WF) present: confirm roof-age / hail-deductible schedule in Portfolio 4 and Demand Surge ON."]
                if any(x in perils for x in ("CS", "WF"))
                else []
            ),
            "recommendations": [
                {
                    "title": "Test Warm-SST & Model Version Sensitivity",
                    "detail": "Run Book-Wide Model Revaluation (v23.0 → v24.0 + Medium-Term Warm SST) to measure 1-in-250 TVaR sensitivity before signing.",
                    "priority": "HIGH",
                },
                {
                    "title": "Lock Recipe Snapshot at Bind",
                    "detail": "Binding the deal freezes exact EDM/CEDE portfolio IDs and settings so Exposure Map and model upgrades stay 100% repeatable.",
                    "priority": "MEDIUM",
                },
            ],
        }

    if role == "BURN_CURVE_ADVISOR":
        b_cnt = int(p.get("burnEventCount") or 0)
        max_b = float(p.get("maxHistBurnM") or 0.0)
        att = float(p.get("attachmentM") or 0.0)
        is_agg = p.get("structure") == "AGG_XL"
        return {
            "headline": f"Experience & Tail-Curve Advisor — {pname} ({b_cnt} historical events)",
            "summary": (
                f"Largest trended historical event is ${max_b:.1f}M against a ${att:.1f}M programme attachment. "
                + (
                    "Because this is an Aggregate XL structure, verify multi-event annual clustering rather than relying solely on single-event Pareto severity."
                    if is_agg
                    else "Compare Type-I Pareto vs. Hosking–Wallis GPD above the lowest layer attachment and inspect KS goodness-of-fit before blending."
                )
            ),
            "riskFlags": (
                ["Aggregate structure detected: vendor cat models frequently understate SCS/wildfire annual event counts."]
                if is_agg
                else []
            ),
            "recommendations": [
                {
                    "title": "Apply Exposure & Inflation Trending First",
                    "detail": "Ensure historical losses are trended to current TIV + 3.5–4.5% social/claims inflation before fitting GPD or Pareto.",
                    "priority": "HIGH",
                },
                {
                    "title": "Use Clustered NegBin + AEP Targets if Model Lacks Frequency",
                    "detail": "In Structuring Studio → Skew Adjusted View, set Frequency Mode to Clustered (NegBin, D=2.5–3.0) so burst seasons erode aggregate retention realistically.",
                    "priority": "HIGH" if is_agg else "MEDIUM",
                },
            ],
        }

    if role == "STRUCTURING_COPILOT":
        l_cnt = int(p.get("layerCount") or 0)
        rol = float(p.get("rolPct") or 0.0)
        sim_id = str(p.get("simSetId") or "")
        is_custom_yelt = sim_id.startswith("sim-reshaped-") or sim_id.startswith("sim-recipe-")
        return {
            "headline": f"Structuring & Curve-Shaper Co-Pilot — {pname} ({l_cnt} layers · {rol:.1f}% avg ROL)",
            "summary": (
                f"Active Deal YELT is `{sim_id}` ({'deal-specific modified modeling' if is_custom_yelt else 'standard base vendor YELT'}) "
                f"with {p.get('upliftRuleCount', 0)} Adjusted View uplift rule(s). Layer nodes remain pure structural primitives so multi-year Pricing Output nodes can compare renewals cleanly."
            ),
            "riskFlags": (
                ["ROL below 8% on catastrophe excess layer — check tail Co-TVaR margin in Deal Analytics."]
                if 0 < rol < 8.0
                else []
            ),
            "recommendations": [
                {
                    "title": "Check Standalone vs. Marginal Co-TVaR in Deal Analytics",
                    "detail": "Verify whether the deal diversifies the peak US-FL-WS tail or adds concentrated 1-in-250 AEP TVaR.",
                    "priority": "HIGH",
                },
                {
                    "title": "Preview Unified OEP & AEP Curve Before Committing Skew",
                    "detail": "Use Severity Curve (UpliftSet) for Occurrence XL severity tweaks, or Frequency × (NegBin) + AEP Targets for Aggregate XL.",
                    "priority": "MEDIUM",
                },
            ],
        }

    if role == "PORTFOLIO_PLAN_ANALYST":
        b_gwp = float(ctx.get("boundOurGwpM") or 0.0)
        p_gwp = float(ctx.get("pipelineOurGwpM") or 0.0)
        return {
            "headline": f"Portfolio & Business Plan Drift Analyst — ${b_gwp:.1f}M Bound + ${p_gwp:.1f}M Pipeline",
            "summary": (
                f"Live book holds {ctx.get('boundDeals', 0)} bound programmes (${b_gwp:.1f}M our-share GWP) with ${p_gwp:.1f}M in active quoted/firm-order pipeline. "
                "Use Current vs. Planned (Live Drift) to monitor GWP achievement and 1-in-250 TVaR consumption against your pinned Target Plan."
            ),
            "riskFlags": [],
            "recommendations": [
                {
                    "title": "Pin Your Approved Target Business Plan",
                    "detail": "Open Portfolio Returns → Current vs. Planned (Live Drift) and pin your target plan to track deal-by-deal line variances.",
                    "priority": "HIGH",
                },
                {
                    "title": "Run Joint Inwards + Outwards Optimizer on Remaining Headroom",
                    "detail": "Solve the Charnes–Cooper Sharpe / RoC frontier to size open pipeline lines alongside UNL retro and binary ILW hedges.",
                    "priority": "MEDIUM",
                },
            ],
        }

    # DEAL_DOSSIER_ANALYST
    return {
        "headline": f"Underwriting Sign-Off Analyst — {pname} ({p.get('status', 'REVIEW')})",
        "summary": (
            f"${float(p.get('limitM') or 0):.1f}M limit at {float(p.get('rolPct') or 0):.1f}% ROL "
            f"({float(p.get('writtenLinePct') or 0):.1f}% written / {float(p.get('signedLinePct') or 0):.1f}% signed). "
            "Ready to synthesize deal documents, EDM/CEDE exposure movements, historical burns, and EP curves into the 6-section Underwriting Memo."
        ),
        "riskFlags": [],
        "recommendations": [
            {
                "title": "Generate / Refresh 6-Section AI Underwriting Memo",
                "detail": "Open Underwriting Notes in the Deal Dossier to draft or update the full sign-off memo.",
                "priority": "HIGH",
            },
            {
                "title": "Confirm EDM Portfolio Recipe Before Binding",
                "detail": "Ensure Cat Modeling Peril × Portfolio settings are saved so Bind automatically freezes the repeatable breadcrumb snapshot.",
                "priority": "MEDIUM",
            },
        ],
    }


def run_embedded_ai_agent(
    req: AiAgentRunRequest,
    *,
    contract_store: ContractStore,
    plan_store: BusinessPlanStore,
    lineage: LineageRegistry,
) -> AiAgentRunResponse:
    ctx = _gather_agent_context(req, contract_store, plan_store)
    system_prompt = (
        "You are an expert catastrophe reinsurance actuary and underwriting co-pilot embedded inside RoaringLion. "
        "Given the live JSON context (and any user question in userPrompt), return a JSON object with keys: "
        "headline (concise string), summary (2-4 crisp data-grounded sentences), "
        "riskFlags (array of 0-4 short strings), and recommendations (array of 2-3 objects with "
        "title, detail, and priority in ['HIGH','MEDIUM','INFO'])."
    )
    llm_json, prov, model = complete_json_agnostic(system_prompt=system_prompt, user_payload=ctx)
    data = llm_json if (llm_json and "headline" in llm_json and "summary" in llm_json) else _deterministic_agent_fallback(req, ctx)

    recs_raw = data.get("recommendations") or []
    recs: list[AgentActionItem] = []
    for item in recs_raw[:4]:
        if isinstance(item, dict):
            pr = str(item.get("priority") or "MEDIUM").upper()
            recs.append(
                AgentActionItem(
                    title=str(item.get("title") or "Action"),
                    detail=str(item.get("detail") or ""),
                    priority=pr if pr in ("HIGH", "MEDIUM", "INFO") else "MEDIUM",  # type: ignore[arg-type]
                )
            )

    flags = [str(x) for x in (data.get("riskFlags") or []) if str(x).strip()][:5]
    now_iso = datetime.now(timezone.utc).isoformat()

    manifest = lineage.record_manifest(
        run_type="AI_AGENT_RUN",
        input_hashes={"agent_role": req.agent_role, "programme_id": req.programme_id or "BOOK"},
        parameters={"agent_role": req.agent_role, "provider": prov, "model": model, "user_prompt": req.user_prompt},
        output_payload={"headline": str(data.get("headline") or "")},
        breadcrumb=[
            BreadcrumbStep(
                entity_type="AI_AGENT",
                entity_id=f"{req.agent_role}:{prov}",
                label=f"{req.agent_role} ({prov} · {model})",
            )
        ],
    )

    return AiAgentRunResponse(
        agent_role=req.agent_role,
        programme_id=req.programme_id,
        headline=str(data.get("headline") or f"{req.agent_role} Analysis"),
        summary=str(data.get("summary") or ""),
        risk_flags=flags,
        recommendations=recs,
        provider_used=prov,
        model_used=model,
        manifest_id=manifest.manifest_id,
        generated_at=now_iso,
    )
