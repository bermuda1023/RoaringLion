"""One shared check for addresses this server is asked to call.

Settings let a signed-in user name a URL or host that the server then connects
to. Every such value goes through here first, on save and again before the call.

The check looks a name up and then the HTTP client looks it up again, so a name
that changes its answer in between (DNS rebinding) is not fully closed here.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit

ALLOW_INSECURE_ENV = "KRAKEN_ALLOW_INSECURE_OUTBOUND"

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class OutboundUrlError(ValueError):
    """The address is refused. The message is plain and safe to show."""


def insecure_outbound_allowed() -> bool:
    """Development override. Off unless the deployment sets it."""
    return (os.environ.get(ALLOW_INSECURE_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}


# Names that answer with instance credentials on the big clouds. The addresses
# behind them are refused too; the names matter when a lookup is not run.
_METADATA_NAMES = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
    "metadata.tencentyun.com",
})
_METADATA_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "169.254.169.254/32",  # AWS, GCP, Azure and most others
        "169.254.170.2/32",  # AWS container credentials
        "100.100.100.200/32",  # Alibaba Cloud
        "168.63.129.16/32",  # Azure wire server
        "192.0.0.192/32",  # Oracle Cloud
        "fd00:ec2::/32",  # AWS over IPv6
        "fd20:ce::254/128",  # GCP over IPv6
    )
)
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_HOST_NAME = re.compile(r"^[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?$")
_NUMBER_LABEL = re.compile(r"^(0x[0-9a-f]*|[0-9]+)$")
_ACCOUNT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")


def _is_loopback(ip: IpAddress) -> bool:
    inner = ip.ipv4_mapped if ip.version == 6 else None
    return (inner or ip).is_loopback


def _address_problem(ip: IpAddress, *, allow_internal: bool) -> str:
    """What is wrong with calling this address, or an empty string."""
    if ip.version == 6:
        # An IPv4 address carried inside an IPv6 one is judged as the IPv4 address.
        if ip.ipv4_mapped is not None:
            return _address_problem(ip.ipv4_mapped, allow_internal=allow_internal)
        if ip in _NAT64:
            return _address_problem(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF), allow_internal=allow_internal)
        for inner in (ip.sixtofour, *(ip.teredo or ())):
            if inner is not None:
                problem = _address_problem(inner, allow_internal=allow_internal)
                if problem:
                    return problem
    if any(ip.version == net.version and ip in net for net in _METADATA_NETWORKS):
        return "a cloud metadata address"
    if ip.is_loopback:
        if allow_internal and insecure_outbound_allowed():
            return ""
        return "this server itself (a loopback address)"
    if (
        ip.is_unspecified
        or ip.is_multicast
        or ip.is_link_local
        or ip.is_reserved
        or (ip.version == 4 and ip in _THIS_NETWORK)
    ):
        return "a link-local, multicast or reserved address"
    if ip.is_global:
        return ""
    if allow_internal and (ip.is_private or (ip.version == 4 and ip in _CGNAT)):
        return ""
    return "a private network address"


def _literal_address(host: str) -> IpAddress | None:
    """The address a host string spells out, including the old decimal, hex and octal forms."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if ":" in host:
        return None
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _lookup(host: str) -> list[IpAddress]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    found: list[IpAddress] = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except (ValueError, IndexError):
            continue
    return found


def _vet_host(
    host: str,
    *,
    field: str,
    allow_internal: bool,
    resolve: bool,
    unresolved_ok: bool,
) -> list[IpAddress]:
    """Refuse a bad host. Returns the addresses it is known to reach (none when not looked up)."""
    name = (host or "").strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    name = name.rstrip(".")
    if not name:
        raise OutboundUrlError(f"{field} has no host name.")
    if name in _METADATA_NAMES:
        raise OutboundUrlError(f"{field} points at a cloud metadata address, which is not allowed.")

    literal = _literal_address(name)
    if literal is None:
        if not _HOST_NAME.match(name) or ".." in name or len(name) > 253:
            raise OutboundUrlError(f"{field} does not have a valid host name.")
        # A name that ends in a number is an address to some clients. Refuse what did not parse as one.
        if _NUMBER_LABEL.match(name.rsplit(".", 1)[-1]):
            raise OutboundUrlError(f"{field} does not have a valid host name.")
        if name == "localhost" or name.endswith(".localhost"):
            addresses: list[IpAddress] = [ipaddress.IPv4Address("127.0.0.1")]
        elif resolve:
            addresses = _lookup(name)
            if not addresses and not unresolved_ok:
                raise OutboundUrlError(f"{field} host name could not be looked up.")
        else:
            addresses = []
    else:
        addresses = [literal]

    for ip in addresses:
        problem = _address_problem(ip, allow_internal=allow_internal)
        if problem:
            raise OutboundUrlError(f"{field} points at {problem}, which is not allowed.")
    return addresses


def check_outbound_host(
    host: str,
    *,
    field: str = "Host",
    allow_internal: bool = False,
    resolve: bool = True,
    unresolved_ok: bool = False,
) -> None:
    """Refuse a bare host name or address this server must not connect to.

    ``allow_internal`` is for servers that live on the company network by design:
    private ranges pass, and loopback passes only with the development override.
    Metadata, link-local, multicast and unspecified addresses never pass.
    ``unresolved_ok`` lets a save go through for a name that does not resolve yet;
    the check before the connection must leave it off.
    """
    _vet_host(host, field=field, allow_internal=allow_internal, resolve=resolve, unresolved_ok=unresolved_ok)


def check_outbound_url(
    url: str,
    *,
    field: str = "URL",
    allow_internal: bool = False,
    resolve: bool = True,
    unresolved_ok: bool = False,
    extra_schemes: tuple[str, ...] = (),
    allow_username: bool = False,
    allow_http_host: bool = False,
) -> str:
    """Refuse a URL this server must not call. Returns the trimmed URL.

    https only. Plain http needs the insecure-outbound override, and then passes
    only for a loopback host, or for a host the caller vouches for with
    ``allow_http_host`` (one the deployment named exactly).
    No user name or password in the URL. ``allow_username``
    lets a plain account name through for an ``extra_schemes`` address (a SQL
    connection address names its read-only account); a password never passes.
    """
    clean = (url or "").strip()
    if not clean:
        raise OutboundUrlError(f"{field} is empty.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in clean):
        raise OutboundUrlError(f"{field} is not a valid URL.")
    try:
        parts = urlsplit(clean)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - a bad port raises here
    except ValueError as exc:
        raise OutboundUrlError(f"{field} is not a valid URL.") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in {"https", "http", *extra_schemes}:
        raise OutboundUrlError(f"{field} must start with https://.")
    if scheme == "http" and not insecure_outbound_allowed():
        raise OutboundUrlError(f"{field} must use https://.")
    if "@" in parts.netloc:
        if not (allow_username and scheme in extra_schemes):
            raise OutboundUrlError(f"{field} must not contain a user name or password.")
        if parts.password is not None:
            raise OutboundUrlError(f"{field} must not contain a password. Enter the password in its own field.")
        if not _ACCOUNT_NAME.match(parts.username or ""):
            raise OutboundUrlError(f"{field} has a user name that is not a plain account name.")
    addresses = _vet_host(
        host, field=field, allow_internal=allow_internal, resolve=resolve, unresolved_ok=unresolved_ok
    )
    if scheme == "http" and not allow_http_host and not (addresses and all(_is_loopback(ip) for ip in addresses)):
        raise OutboundUrlError(f"{field} must use https://.")
    return clean
