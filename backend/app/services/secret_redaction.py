"""Keep stored secrets out of API responses and stop masked writes from replacing them.

Field names that look like credentials are masked wherever they appear in JSON.
A later preference that stores a password, token, or key is covered by the same
rule. Values that are already masks are left alone.

Three rules keep the scrubber from changing business data:

- A stored value is only searched for inside other text when it could be a real
  credential (see ``is_credible_secret``). A password of ``1`` or ``2025`` is
  still masked where it is stored, by field name, but it is never searched for.
- A JSON body is parsed and only its strings are rewritten. Numbers, booleans
  and structure are never touched, and a body with nothing to hide is returned
  byte for byte.
- Pattern masking only matches text shaped like a credential: a known prefix at
  the start of a token, followed by key material. ``prog-ws-florida-27``,
  ``WS-US-FL-MIAMI`` and "bearer of risk" are not credentials.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlsplit

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
# A credential shape starts a token (so "prog-ws-..." and "Risk-Bearer" do not match) and its
# prefix is case-sensitive (so the windstorm code "WS-" does not match). The bearer and vendor
# branches also need key material, checked by _is_credential.
_SECRET_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])(?:"
    r"[Bb][Ee][Aa][Rr][Ee][Rr]\s+(?P<bearer>[A-Za-z0-9._~+/\-]{12,}=*)"
    r"|KRL1\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"
    r"|AIza[A-Za-z0-9_\-]{30,}"
    r"|(?:sk-|xai-|wk-|ws-|krk_)(?P<key>[A-Za-z0-9_\-]{16,})"
    r")"
)
_PATTERN_TRIGGERS = ("sk-", "xai-", "wk-", "ws-", "krk_", "AIza", "KRL1.")
_KEY_RUN = re.compile(r"[A-Za-z0-9]{10,}")
# Stored values shorter or plainer than this are never searched for inside other text.
_MIN_SECRET_LEN = 8
_MIN_DISTINCT_CHARS = 5
_LONG_SECRET_LEN = 20
_NUMBER_LIKE = re.compile(r"[\d\s.,:/+\-]+")
_REDACTED = "[redacted]"
_FULL_MASK = "••••"
_MASK_MARKERS = ("…", "...", "••••", "****", "[redacted]")
_ENV_SECRET_NAMES = (
    "OPENAI_API_KEY",
    "ROARING_LION_OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "ROARING_LION_ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ROARING_LION_GEMINI_API_KEY",
    "XAI_API_KEY",
    "ROARING_LION_XAI_API_KEY",
    "MODAL_API_KEY",
    "ROARING_LION_MODAL_API_KEY",
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "ROARING_LION_MODAL_TOKEN_ID",
    "ROARING_LION_MODAL_TOKEN_SECRET",
    "MODAL_PROXY_TOKEN_ID",
    "MODAL_PROXY_TOKEN_SECRET",
    "ROARING_LION_MODAL_PROXY_TOKEN_ID",
    "ROARING_LION_MODAL_PROXY_TOKEN_SECRET",
    "ROARING_LION_EMAIL_PASSWORD",
    "ROARING_LION_INTAKE_POLL_SECRET",
    "FIRMS_MAP_KEY",
    "DATABASE_URL",
    "ROARING_LION_DB_URL",
    "POSTGRES_PASSWORD",
    "KRAKEN_LICENSE_KEY",
    "KRAKEN_LICENSE_PRIVATE_KEY",
    "KRAKEN_WORKER_SECRET",
    "KRAKEN_AUTH_PROXY_SECRET",
    "RMS_RDM_PASSWORD",
    "RMS_IRP_API_KEY",
    "VERISK_TOUCHSTONE_PASSWORD",
    "VERISK_SYNERGY_CLIENT_SECRET",
)
_ENV_FINGERPRINT_NAMES = (
    *_ENV_SECRET_NAMES,
    "KRAKEN_API_KEYS_JSON",
    "KRAKEN_API_KEYS_FILE",
)
_CACHED_PREFERENCE_SECRETS: list[str] = []
_PREF_SECRETS_CACHE_TS: float = 0.0
_PREF_SECRETS_TTL_S: float = 2.0
_ENV_SECRETS_CACHE: tuple[tuple[Any, ...], list[str]] | None = None
_SEARCH_CACHE: tuple[tuple[str, ...], list[str], list[tuple[str, tuple[bytes, ...]]]] | None = None
_ORIG_GET_SESSION = get_session
_SAFE_SECRET_FIELDS = frozenset(
    {
        "hasapikey",
        "maskedapikey",
        "maskedkey",
        "haskey",
    }
)


def _norm_field(name: str) -> str:
    return _NON_ALNUM.sub("", str(name or "").lower())


def is_secret_field(name: str) -> bool:
    """True when a JSON field name is a stored credential rather than a flag or mask.

    A new name accepted here must also be covered by ``_NAME_HINTS``, which lets
    ``scrub_response_body`` skip a body that cannot hold such a field.
    """
    norm = _norm_field(name)
    if not norm or norm in _SAFE_SECRET_FIELDS:
        return False
    if norm.startswith("masked") or norm.startswith("has"):
        return False
    if "password" in norm or "passwd" in norm or "secret" in norm:
        return True
    if norm in {
        "apikey",
        "licensekey",
        "token",
        "accesstoken",
        "refreshtoken",
        "privatekey",
        "authorization",
        "credential",
        "credentials",
    }:
        return True
    if norm.endswith("apikey") or norm.endswith("licensekey") or norm.endswith("password") or norm.endswith("secret"):
        return True
    if norm.endswith("token") and norm not in {"nextpagetoken"}:
        return True
    return False


def _is_password_field(name: str) -> bool:
    norm = _norm_field(name)
    return "password" in norm or "passwd" in norm or "secret" in norm


def is_credible_secret(value: str) -> bool:
    """True when a stored value is strong enough to be searched for inside other text.

    The value must be at least 8 characters, use at least 5 different characters,
    and not read as a number, date or time. Under 20 characters it must also mix
    two of letters, digits and symbols, so one plain word does not qualify.
    Anything weaker would turn ordinary numbers and words into ``[redacted]``.
    """
    text = (value or "").strip()
    if len(text) < _MIN_SECRET_LEN or len(set(text)) < _MIN_DISTINCT_CHARS:
        return False
    if _NUMBER_LIKE.fullmatch(text):
        return False
    if len(text) >= _LONG_SECRET_LEN:
        return True
    kinds = (
        any(ch.isalpha() for ch in text)
        + any(ch.isdigit() for ch in text)
        + any(not ch.isalnum() for ch in text)
    )
    return kinds >= 2


def _has_key_material(token: str) -> bool:
    """True when a token holds a run of random-looking key text.

    Real keys carry at least 10 letters and digits mixed together, or 20 in a row.
    Identifiers made of words and numbers joined by hyphens do not.
    """
    for run in _KEY_RUN.findall(token):
        if len(run) >= _LONG_SECRET_LEN or not (run.isalpha() or run.isdigit()):
            return True
    return False


def _is_credential(match: re.Match[str]) -> bool:
    token = match.group("bearer") or match.group("key")
    return token is None or _has_key_material(token)


def _may_hold_credential_shape(text: str) -> bool:
    return any(trigger in text for trigger in _PATTERN_TRIGGERS) or "bearer" in text.lower()


def _replace_credential_shapes(text: str, mask: Callable[[str], str]) -> str:
    """Swap each credential-shaped token for ``mask(token)``. Other text is kept."""
    if not _may_hold_credential_shape(text):
        return text
    return _SECRET_VALUE_RE.sub(
        lambda match: mask(match.group(0)) if _is_credential(match) else match.group(0),
        text,
    )


def _credential_shapes(text: str) -> list[str]:
    if not _may_hold_credential_shape(text):
        return []
    return [
        match.group("bearer") or match.group(0)
        for match in _SECRET_VALUE_RE.finditer(text)
        if _is_credential(match)
    ]


def mask_secret(value: str) -> str:
    """Mask for display. Shows nothing under 12 characters and the last 4 from there."""
    text = (value or "").strip()
    if not text:
        return ""
    if looks_masked(text):
        return text
    if len(text) < 12:
        return _FULL_MASK
    if len(text) < 24:
        return f"{_FULL_MASK}{text[-4:]}"
    # The leading 4 are kept for long keys: tests/test_modal_provider.py expects the vendor prefix.
    return f"{text[:4]}…{text[-4:]}"


def _mask_field_value(name: str, value: str) -> str:
    """Mask for a secret-named field. A password or secret never shows any of its characters."""
    if value.strip() and _is_password_field(name):
        return _FULL_MASK
    return mask_secret(value)


def looks_masked(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    if text in {"••••", "[redacted]"}:
        return True
    return any(marker in text for marker in _MASK_MARKERS)


def redact_preference(pref_key: str, value: Any) -> Any:
    """Mask a preference value, including a bare string stored under a secret name."""
    if is_secret_field(pref_key):
        if isinstance(value, str):
            return _mask_field_value(pref_key, value)
        return redact_secrets(value)
    return redact_secrets(value)


def redact_secrets(value: Any) -> Any:
    """Return a copy of ``value`` with secret fields and secret-shaped strings masked."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if is_secret_field(str(key)) and isinstance(item, str):
                out[key] = _mask_field_value(str(key), item)
            else:
                out[key] = redact_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, str):
        return _replace_credential_shapes(value, mask_secret)
    return value


def restore_stored_secrets(incoming: Any, stored: Any) -> Any:
    """Keep a stored secret when the writer sends a blank or the mask of that secret."""
    if isinstance(incoming, dict):
        stored_dict = stored if isinstance(stored, dict) else {}
        out = dict(incoming)
        for key, item in incoming.items():
            stored_item = stored_dict.get(key)
            if is_secret_field(str(key)) and isinstance(item, str):
                stored_text = stored_item.strip() if isinstance(stored_item, str) else ""
                incoming_text = item.strip()
                if stored_text and (
                    not incoming_text
                    or looks_masked(incoming_text)
                    or incoming_text == mask_secret(stored_text)
                ):
                    out[key] = stored_text
                else:
                    out[key] = item
            else:
                out[key] = restore_stored_secrets(item, stored_item)
        for key, stored_item in stored_dict.items():
            if key in out:
                continue
            if is_secret_field(str(key)):
                out[key] = stored_item
        return out
    if isinstance(incoming, list) and isinstance(stored, list):
        restored = []
        for index, item in enumerate(incoming):
            stored_item = stored[index] if index < len(stored) else None
            restored.append(restore_stored_secrets(item, stored_item))
        return restored
    return incoming


def collect_secret_values(value: Any, field_name: str = "") -> list[str]:
    found: list[str] = []
    if field_name and is_secret_field(field_name) and isinstance(value, str):
        text = value.strip()
        if text and not looks_masked(text):
            found.append(text)
        return found
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(collect_secret_values(item, str(key)))
    elif isinstance(value, list):
        for item in value:
            found.extend(collect_secret_values(item))
    elif isinstance(value, str):
        found.extend(_credential_shapes(value))
    return found


def strip_secret_values(value: Any, secrets: list[str]) -> Any:
    """Replace known secret strings so a copied value is not stored in full.

    A credible secret is removed wherever it appears. A weak one is only removed
    when it was set by the operator in the environment and the whole string is
    that secret, so a short password cannot rewrite unrelated settings.
    """
    if not secrets:
        return value
    strong = [secret for secret in secrets if secret and is_credible_secret(secret)]
    operator_set = set(_environment_secret_values())
    weak = {secret for secret in secrets if secret and secret in operator_set} - set(strong)
    return _strip_secret_values(value, strong, weak)


def _strip_secret_values(value: Any, strong: list[str], weak: set[str]) -> Any:
    if isinstance(value, dict):
        return {key: _strip_secret_values(item, strong, weak) for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_secret_values(item, strong, weak) for item in value]
    if isinstance(value, str):
        if value.strip() in weak:
            return mask_secret(value)
        cleaned = value
        for secret in strong:
            if secret in cleaned:
                cleaned = cleaned.replace(secret, mask_secret(secret))
        return cleaned
    return value


def _environment_fingerprint() -> tuple[Any, ...]:
    """Everything the environment secret list is built from, cheap enough to check per call."""
    keys_file = (os.environ.get("KRAKEN_API_KEYS_FILE") or "").strip()
    stamp: tuple[int, int] | None = None
    if keys_file:
        try:
            stat = os.stat(keys_file)
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
    return (*(os.environ.get(name) for name in _ENV_FINGERPRINT_NAMES), stamp)


def _environment_secret_values() -> list[str]:
    """Secrets set in the environment. Re-read only when the environment or keys file changes."""
    global _ENV_SECRETS_CACHE
    fingerprint = _environment_fingerprint()
    cached = _ENV_SECRETS_CACHE
    if cached is None or cached[0] != fingerprint:
        cached = (fingerprint, _read_environment_secret_values())
        _ENV_SECRETS_CACHE = cached
    return list(cached[1])


def _read_environment_secret_values() -> list[str]:
    values: list[str] = []
    for name in _ENV_SECRET_NAMES:
        text = (os.environ.get(name) or "").strip()
        if len(text) >= 4:
            values.append(text)
            if name in ("DATABASE_URL", "ROARING_LION_DB_URL") and "://" in text:
                try:
                    parsed_url = urlsplit(text)
                    if parsed_url.password:
                        for pw_variant in (parsed_url.password, unquote(parsed_url.password)):
                            if len(pw_variant) >= 4:
                                values.append(pw_variant)
                except Exception:
                    pass
    token_id = (
        os.environ.get("ROARING_LION_MODAL_PROXY_TOKEN_ID") or os.environ.get("MODAL_PROXY_TOKEN_ID") or ""
    ).strip()
    token_secret = (
        os.environ.get("ROARING_LION_MODAL_PROXY_TOKEN_SECRET")
        or os.environ.get("MODAL_PROXY_TOKEN_SECRET")
        or ""
    ).strip()
    if token_id and token_secret:
        joined = f"{token_id}.{token_secret}"
        values.append(joined)
    for raw_api_source in (
        os.environ.get("KRAKEN_API_KEYS_JSON") or "",
        _read_optional_file(os.environ.get("KRAKEN_API_KEYS_FILE") or ""),
    ):
        if not raw_api_source.strip():
            continue
        try:
            parsed_keys = json.loads(raw_api_source)
        except Exception:
            continue
        if isinstance(parsed_keys, list):
            for entry in parsed_keys:
                if not isinstance(entry, dict):
                    continue
                for k_field in ("key", "secret"):
                    raw_k = str(entry.get(k_field) or "").strip()
                    if len(raw_k) >= 6:
                        values.append(raw_k)
    return values


def _read_optional_file(path_str: str) -> str:
    clean = path_str.strip()
    if not clean:
        return ""
    try:
        from pathlib import Path

        p = Path(clean)
        if p.is_file():
            return p.read_text(encoding="utf-8")
    except OSError:
        pass
    return ""


def invalidate_preference_secret_cache() -> None:
    """Force the next `stored_secret_values()` call to reload preference secrets from SQL."""
    global _PREF_SECRETS_CACHE_TS
    _PREF_SECRETS_CACHE_TS = 0.0


def stored_secret_values() -> list[str]:
    """Secret strings currently saved in desk preferences. Callers must not log them."""
    global _CACHED_PREFERENCE_SECRETS, _PREF_SECRETS_CACHE_TS
    now_mono = time.monotonic()
    # Bypass TTL if `get_session` was monkeypatched in fault-injection tests.
    use_cache = (
        get_session is _ORIG_GET_SESSION
        and _PREF_SECRETS_CACHE_TS > 0.0
        and (now_mono - _PREF_SECRETS_CACHE_TS) < _PREF_SECRETS_TTL_S
    )
    if use_cache:
        values = list(_CACHED_PREFERENCE_SECRETS)
    else:
        values = []
        try:
            with get_session() as db:
                rows = db.query(DeskPreferenceRecord).all()
                for row in rows:
                    try:
                        parsed = json.loads(row.value_json)
                    except Exception:
                        continue
                    values.extend(collect_secret_values(parsed, row.pref_key))
            _CACHED_PREFERENCE_SECRETS = list(values)
            _PREF_SECRETS_CACHE_TS = now_mono
        except Exception:
            values = list(_CACHED_PREFERENCE_SECRETS)
    values.extend(_environment_secret_values())
    # Longest first so a key is replaced before any substring of it.
    unique = sorted(set(values), key=len, reverse=True)
    return unique


_BINARY_MEDIA_PREFIXES = (
    "application/vnd.openxmlformats",
    "application/vnd.ms-excel",
    "application/octet-stream",
    "application/parquet",
    "application/x-parquet",
    "application/pdf",
    "application/zip",
    "image/",
    "audio/",
    "video/",
)


def is_binary_content_type(content_type: str) -> bool:
    lowered = (content_type or "").strip().lower()
    return any(lowered.startswith(p) for p in _BINARY_MEDIA_PREFIXES)


def _searchable_secrets() -> tuple[list[str], list[tuple[str, tuple[bytes, ...]]]]:
    """Credible stored secrets, longest first, each with the byte forms it can take in a body.

    Rebuilt only when the stored list changes, so a response does not pay for it.
    """
    global _SEARCH_CACHE
    key = tuple(stored_secret_values())
    cached = _SEARCH_CACHE
    if cached is None or cached[0] != key:
        secrets = [value for value in key if is_credible_secret(value)]
        cached = (key, secrets, [(secret, _byte_forms(secret)) for secret in secrets])
        _SEARCH_CACHE = cached
    return cached[1], cached[2]


def _byte_forms(secret: str) -> tuple[bytes, ...]:
    """How a secret is written in a UTF-8 body: as it is, and with JSON's short escapes."""
    forms: list[bytes] = []
    for form in (secret, json.dumps(secret, ensure_ascii=False)[1:-1]):
        try:
            raw = form.encode("utf-8")
        except UnicodeEncodeError:
            continue
        if raw not in forms:
            forms.append(raw)
    return tuple(forms)


def _scrub_string(text: str, secrets: list[str]) -> str:
    """Remove credible stored secrets and credential shapes. Returns ``text`` itself when clean."""
    cleaned = text
    for secret in secrets:
        if secret in cleaned:
            cleaned = cleaned.replace(secret, _REDACTED)
    cleaned = _replace_credential_shapes(cleaned, lambda _token: _REDACTED)
    return text if cleaned == text else cleaned


def scrub_text(text: str, secrets: list[str] | None = None) -> str:
    """Remove secrets from free text such as an error message.

    Only credible secrets are searched for (see ``is_credible_secret``), whether
    they come from the store or from ``secrets``.
    """
    cleaned = str(text or "")
    if secrets is None:
        searchable = _searchable_secrets()[0]
    else:
        searchable = [secret for secret in secrets if secret and is_credible_secret(secret)]
    return _scrub_string(cleaned, searchable)


# Pattern prefixes as they read once a body is cut down to letters, "-" and "_".
_REDUCED_TRIGGERS = (
    (b"sk-", "sk-"),
    (b"xai-", "xai-"),
    (b"wk-", "wk-"),
    (b"ws-", "ws-"),
    (b"krk_", "krk_"),
    (b"AIza", "AIza"),
    (b"KRL", "KRL1."),
)
# Every name is_secret_field accepts contains one of these once it is lower-cased and
# stripped to letters and digits. Keep the two in step.
_NAME_HINTS = (b"password", b"passwd", b"secret", b"key", b"token", b"authorization", b"credential")
_NOT_TRIGGER_BYTES = bytes(b for b in range(256) if not (65 <= b <= 90 or 97 <= b <= 122 or b in b"-_"))
_NOT_LETTER_BYTES = bytes(b for b in range(256) if not 97 <= b <= 122)
_ESCAPE_PAIR = re.compile(rb"\\.", re.DOTALL)
_SPELLING_ESCAPE = re.compile(rb"\\[u/]")
# The only characters outside ASCII that lower-case to an ASCII letter ("İ" and the Kelvin sign).
_ODD_CASE_BYTES = ("\u0130".encode("utf-8"), "\u212a".encode("utf-8"))
_JSON_SPACE = " \t\r\n"
_Scrub = Callable[[str], str] | None


def _body_plan(body: bytes) -> tuple[bool, tuple[str, ...], bool, list[str]]:
    """Read from the raw bytes what a body could need, so a clean body costs a few scans.

    Returns whether a secret field name may be present, which pattern prefixes
    are present, whether the word bearer is present, and which stored secrets
    are present. It may report something that is not there, never miss something
    that is.
    """
    secrets, needles = _searchable_secrets()
    escaped = b"\\" in body
    if escaped and _SPELLING_ESCAPE.search(body):
        # \uXXXX and \/ can spell a name or a secret that the raw bytes do not show.
        return True, _PATTERN_TRIGGERS, True, secrets
    # Dropping bytes that no prefix or name contains can add a match but never lose one,
    # and it leaves far less to search in a body that is mostly numbers.
    reduced = body.translate(None, _NOT_TRIGGER_BYTES)
    literals = tuple(text for raw, text in _REDUCED_TRIGGERS if raw in reduced)
    lowered = reduced.lower()
    bearer = b"bearer" in lowered
    present = [secret for secret, forms in needles if any(form in body for form in forms)]
    if not body.isascii() and any(odd in body for odd in _ODD_CASE_BYTES):
        names = True
    else:
        if escaped:
            # A short escape such as \n sits between letters in the bytes but not in the name.
            lowered = _ESCAPE_PAIR.sub(b"", body).lower()
        letters = lowered.translate(None, _NOT_LETTER_BYTES)
        names = any(hint in letters for hint in _NAME_HINTS)
    return names, literals, bearer, present


def _string_scrubber(literals: tuple[str, ...], bearer: bool, secrets: list[str]) -> _Scrub:
    """A per-string scrub that first checks only for what the body is known to hold.

    None means there is nothing to look for in any string.
    """
    probes = (*literals, *secrets)
    if not probes and not bearer:
        return None

    def scrub(text: str) -> str:
        for probe in probes:
            if probe in text:
                break
        else:
            if not bearer or "bearer" not in text.lower():
                return text
        return _scrub_string(text, secrets)

    return scrub


def _unused_key(name: str, *taken: dict[str, Any]) -> str:
    candidate, count = name, 1
    while any(candidate in keys for keys in taken):
        count += 1
        candidate = f"{name} ({count})"
    return candidate


def _scrub_parsed(parsed: Any, names: bool, scrub: _Scrub) -> Any:
    """Scrub the strings of parsed JSON. Returns ``parsed`` itself when nothing changed.

    Numbers, booleans and nulls are never read or rewritten. A key is only
    renamed when the key itself holds a secret.
    """
    key_plan: dict[str, tuple[bool, str]] = {}

    def walk(node: Any) -> Any:
        kind = type(node)
        if kind is str:
            return scrub(node) if scrub else node
        if kind is list:
            new_list = None
            for index, item in enumerate(node):
                kind = type(item)
                if kind is str:
                    if not scrub:
                        continue
                    new_item = scrub(item)
                elif kind is dict or kind is list:
                    new_item = walk(item)
                else:
                    continue
                if new_item is not item:
                    if new_list is None:
                        new_list = list(node)
                    new_list[index] = new_item
            return node if new_list is None else new_list
        if kind is not dict:
            return node
        new_dict = None
        for key, item in node.items():
            plan = key_plan.get(key)
            if plan is None:
                plan = key_plan[key] = (names and is_secret_field(key), scrub(key) if scrub else key)
            named, new_key = plan
            kind = type(item)
            if kind is str:
                new_item = _mask_field_value(key, item) if named else item
                if scrub:
                    new_item = scrub(new_item)
                if new_item == item:
                    new_item = item
            elif kind is dict or kind is list:
                new_item = walk(item)
            else:
                new_item = item
            if new_dict is None:
                if new_item is item and new_key is key:
                    continue
                new_dict = {}
                for earlier in node:
                    if earlier is key:
                        break
                    new_dict[earlier] = node[earlier]
            if new_key is not key:
                new_key = _unused_key(new_key, node, new_dict)
            new_dict[new_key] = new_item
        return node if new_dict is None else new_dict

    return walk(parsed)


class _RawNumber:
    """A number that is not a finite float in Python, such as 1e400, kept as it was written."""

    __slots__ = ("literal",)

    def __init__(self, literal: str) -> None:
        self.literal = literal


def _dump_keeping_odd_numbers(text: str, names: bool, scrub: _Scrub) -> str:
    """Re-encode a scrubbed body without turning a number like 1e400 into ``Infinity``."""

    def parse_float(literal: str) -> Any:
        number = float(literal)
        return number if math.isfinite(number) else _RawNumber(literal)

    parsed = json.loads(text, parse_float=parse_float, parse_constant=_RawNumber)
    cleaned = _scrub_parsed(parsed, names, scrub)
    mark = f"raw-number-{os.urandom(8).hex()}:"
    dumped = json.dumps(cleaned, allow_nan=False, default=lambda odd: f"{mark}{odd.literal}{mark}")
    return dumped.replace(f'"{mark}', "").replace(f'{mark}"', "")


def _scrub_json_text(text: str, names: bool, scrub: _Scrub) -> str | None:
    """Scrubbed JSON, ``text`` itself when nothing changed, or None when ``text`` is not JSON."""
    try:
        parsed = json.loads(text)
        cleaned = _scrub_parsed(parsed, names, scrub)
        if cleaned is parsed:
            return text
        try:
            dumped = json.dumps(cleaned, allow_nan=False)
        except ValueError:
            dumped = _dump_keeping_odd_numbers(text, names, scrub)
    except (ValueError, RecursionError):
        return None
    # Whitespace around the value is kept: a streamed line ends with its newline.
    head = len(text) - len(text.lstrip(_JSON_SPACE))
    tail = len(text.rstrip(_JSON_SPACE))
    return text[:head] + dumped + text[tail:]


def scrub_response_body(body: bytes, content_type: str) -> bytes:
    """Remove secrets from a response body. A body with nothing to hide is returned as it is."""
    if not body or is_binary_content_type(content_type):
        return body
    names, literals, bearer, secrets = _body_plan(body)
    scrub = _string_scrubber(literals, bearer, secrets)
    lowered = (content_type or "").lower()
    looks_json = "json" in lowered or body[:1] in (b"{", b"[")
    if scrub is None and not (names and looks_json):
        return body
    try:
        text = body.decode("utf-8")
    except Exception:
        return body
    if looks_json:
        scrubbed = _scrub_json_text(text, names, scrub)
        if scrubbed is not None:
            return body if scrubbed is text else scrubbed.encode("utf-8")
    # Not JSON after all, or too deeply nested to walk: scrub it as plain text.
    scrubbed = _scrub_string(text, secrets)
    return body if scrubbed is text else scrubbed.encode("utf-8")
