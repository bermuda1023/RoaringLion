"""Who made a business change.

The optional name arrives in one header, so a later Microsoft sign-in can
replace the sidebar value without each form changing. The address is read
from the connection. A caller cannot choose it by adding a header. A scheduled
job, or email or folder intake, records System and the job name instead.
"""

from __future__ import annotations

import ipaddress
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable

NAME_HEADER = "x-kraken-actor-name"
MAX_NAME_LENGTH = 80


class ActorNameError(ValueError):
    """The optional name is present and is not a usable name."""


@dataclass(frozen=True)
class ActorIdentity:
    name: str | None = None
    address: str | None = None
    system_job: str | None = None
    # True only when the name came from the sign-in proxy or an API key.
    # A name typed into the sidebar or a form is never verified.
    verified: bool = False


_current: ContextVar[ActorIdentity | None] = ContextVar("kraken_actor", default=None)


def current_identity() -> ActorIdentity | None:
    return _current.get()


def verified_actor_name(identity: ActorIdentity | None = None) -> str | None:
    """The signed-in name for this request, or None when nobody is signed in."""
    ident = identity if identity is not None else _current.get()
    if ident is None or not ident.verified or ident.system_job:
        return None
    return (ident.name or "").strip() or None


def verified_actor_source(name: str) -> str:
    """How a verified name signed in. Only an API key name starts with 'api:'."""
    return "api_key" if name.startswith("api:") else "sso"


def set_request_identity(identity: ActorIdentity) -> Token:
    return _current.set(identity)


def reset_request_identity(token: Token) -> None:
    _current.reset(token)


@contextmanager
def system_actor(job_name: str):
    """The server is making this change. No address is recorded."""
    job = " ".join((job_name or "").split())
    if not job:
        raise ValueError("A system change needs a job name.")
    token = _current.set(ActorIdentity(system_job=job[:80]))
    try:
        yield
    finally:
        _current.reset(token)


def as_system(job_name: str) -> Callable:
    def decorate(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            with system_actor(job_name):
                return fn(*args, **kwargs)

        return wrapped

    return decorate


def validate_actor_name(raw: str | None) -> str | None:
    """Accept a person's name, or nothing. Never invent one."""
    name = " ".join((raw or "").split())
    if not name:
        return None
    if len(name) > MAX_NAME_LENGTH:
        raise ActorNameError(f"A name can be at most {MAX_NAME_LENGTH} characters.")
    if not any(ch.isalpha() for ch in name):
        raise ActorNameError("Enter a name, not only numbers or punctuation.")
    for ch in name:
        if ch.isalpha() or ch.isdigit() or ch in " .'-":
            continue
        raise ActorNameError("A name can use letters, numbers, spaces, apostrophes, hyphens, and periods.")
    return name


def _parse_ip(raw: str | None) -> str | None:
    text = (raw or "").strip().strip('"')
    if not text or text.lower() == "unknown":
        return None
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    elif text.count(":") == 1 and "." in text:
        text = text.split(":", 1)[0]
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        return str(mapped)
    return str(addr)


def _is_trusted_proxy(peer: str | None) -> bool:
    """Render connects from a private address. Loopback is the local machine."""
    ip = _parse_ip(peer)
    if ip is None:
        return False
    addr = ipaddress.ip_address(ip)
    if addr.is_loopback:
        return False
    return bool(addr.is_private or addr.is_link_local)


def client_address(
    *,
    peer: str | None,
    forwarded_for: str | None = None,
    connecting_ip: str | None = None,
) -> str | None:
    """The caller address, or None when it cannot be determined.

    A header the caller adds is ignored unless the socket peer is the trusted
    proxy in front of the app. Render's proxy connects from a private address.
    Cloudflare, in front of Render, overwrites CF-Connecting-IP, so that value
    is the client when the peer is the proxy. Otherwise the rightmost public
    address in X-Forwarded-For is the hop the proxy appended. A prefix the
    caller added is not used. A direct connection uses the socket address and
    ignores both headers.
    """
    peer_ip = _parse_ip(peer)
    if not _is_trusted_proxy(peer):
        return peer_ip
    connecting = _parse_ip(connecting_ip)
    if connecting is not None:
        return connecting
    parts = [part.strip() for part in (forwarded_for or "").split(",") if part.strip()]
    for part in reversed(parts):
        ip = _parse_ip(part)
        if ip is None:
            continue
        addr = ipaddress.ip_address(ip)
        if addr.is_private or addr.is_loopback or addr.is_link_local:
            continue
        return ip
    return None
