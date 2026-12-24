"""Where a person's OpenAI-compatible connection may send to (H13-6a, ``decisions/608.md``).

The address is typed by a person, and the server (its worker) is what calls it, so it could be
pointed at what only the server can reach: the cloud's metadata service, the database, Redis.
The rule:

- a link-local, multicast, reserved or unspecified address (169.254.169.254 among them), and the
  cloud metadata names, are always refused;
- a loopback or private address (``localhost``, ``10.x``, a compose service) only when its host
  name is in ``LITERATE_MODEL_HOSTS``, the server admin's list of the organisation's own model
  servers; such a connection without prices costs nothing (:attr:`ModelConnection.local`);
- a public address is allowed.

Every address the name resolves to must pass. It is checked when the connection is saved and again
when a run builds its runtime (so a name that later resolves elsewhere is caught then).
"""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

HOSTS_ENV = "LITERATE_MODEL_HOSTS"
METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata", "instance-data"})
METADATA_IPS = frozenset({ipaddress.ip_address("fd00:ec2::254")})  # AWS's IPv6 metadata

resolve: Callable[[str, int], list[str]] = lambda host, port: [  # noqa: E731
    str(info[4][0]) for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
]
"""The addresses ``host`` resolves to; tests put in their own (no DNS)."""


class AddressError(ValueError):
    """The address may not be used: the message says why and what the admin can do."""


def allowed_hosts() -> frozenset[str]:
    """The host names in ``LITERATE_MODEL_HOSTS`` (comma-separated, any case)."""
    raw = os.environ.get(HOSTS_ENV, "")
    return frozenset(h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip())


def host_of(url: str) -> str:
    """The host name of ``url``, lower case."""
    return (urlsplit(url).hostname or "").lower().rstrip(".")


NAT64 = ipaddress.ip_network("64:ff9b::/96")
"""The well-known NAT64 prefix (RFC 6052): its last 32 bits are an IPv4 address."""


def check_address(url: str) -> None:
    """Refuse ``url`` unless the rule of this module allows it.

    Raises:
        AddressError: not an http(s) URL, unresolvable, or a refused address.
    """
    parts = urlsplit(url)
    host = host_of(url)
    if parts.scheme not in ("http", "https") or not host:
        raise AddressError(
            "the address is not an http(s) URL"
        )  # never echo it: it may hold a token
    if host in METADATA_HOSTS:
        raise AddressError(f"{host} is a cloud metadata service, never a model server")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:  # an address typed as such is not looked up
            found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [
                ipaddress.ip_address(host)
            ]
        except ValueError:
            found = [ipaddress.ip_address(a.split("%", 1)[0]) for a in resolve(host, port)]
    except (OSError, ValueError, UnicodeError):
        raise AddressError(f"the host {host} cannot be found") from None
    if not found:
        raise AddressError(f"the host {host} cannot be found")
    for ip in found:
        if isinstance(ip, ipaddress.IPv6Address):  # an IPv4 address carried inside IPv6
            if ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            elif ip.sixtofour is not None:  # 6to4, 2002::/16
                ip = ip.sixtofour
            elif ip in NAT64:  # 64:ff9b::/96 carries the IPv4 address in its last 32 bits
                ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if (
            ip in METADATA_IPS
            or ip.is_link_local
            or ip.is_multicast
            or (ip.is_reserved and not ip.is_loopback)  # ::1 is in IPv6's reserved ::/8
            or ip.is_unspecified
        ):
            raise AddressError(
                f"{host} is at a reserved or link-local address, never a model server"
            )
        if not ip.is_global and host not in allowed_hosts():
            raise AddressError(
                f"{host} is an address inside this server's network; the server's admin can allow"
                f" it as a model server of your organisation by adding it to {HOSTS_ENV}"
            )
