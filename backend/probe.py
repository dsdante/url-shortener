"""Availability probing for the shortener.

``is_available`` decides whether an explicit, normalised HTTP(S) URL's
origin currently answers a HEAD request. It probes that URL's scheme once;
scheme selection is the caller's job. Probing is DNS-pinned: hostnames
resolve to globally routable unicast addresses only, connections go
straight to the validated numeric address, and TLS is verified against the
original host. This module deliberately imports nothing from the rest of
the backend so it can parse already-validated URLs on its own.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import ssl
from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Protocol
from urllib.parse import urlsplit

import dns.asyncresolver
import dns.exception

__all__ = ["is_available"]

PROBE_TIMEOUT_SECONDS = 10.0
STATUS_LINE_TIMEOUT_SECONDS = 5.0
_DNS_LIFETIME_SECONDS = 5.0
_LINE_LIMIT_BYTES = 8192
_NAT64_NETWORKS = (IPv6Network("64:ff9b::/96"), IPv6Network("64:ff9b:1::/48"))
_LEGACY_ANYCAST_NETWORK = IPv4Network("192.88.99.0/24")
_STATUS_VERSIONS = (b"HTTP/1.0", b"HTTP/1.1", b"HTTP/2", b"HTTP/3")
_LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9\-]*[a-z0-9])?")


class _Resolver(Protocol):
    """Minimal async resolver interface used for DNS lookups."""

    async def resolve(
        self,
        qname: str,
        rdtype: str,
        *,
        lifetime: float | None,
        search: bool | None,
    ) -> Iterable[object]: ...


@dataclass(frozen=True)
class _Target:
    """An explicit, normalised probe target."""

    scheme: str
    host: str
    port: int | None
    request_target: str


async def is_available(url: str) -> bool:
    """Return whether an explicit HTTP(S) ``url`` is reachable right now.

    Raises :class:`ValueError` for URLs without an explicit ``http`` or
    ``https`` scheme or that cannot be parsed. Non-public targets are never
    contacted. DNS, sockets, TLS, and malformed responses all count as
    unavailable; only 2xx/3xx status lines count as available.
    """
    target = _parse_target(url)
    try:
        return await asyncio.wait_for(_probe(target), PROBE_TIMEOUT_SECONDS)
    except TimeoutError:
        return False


def _parse_target(url: str) -> _Target:
    if not isinstance(url, str):
        raise TypeError("URL must be a string")
    for char in url:
        code = ord(char)
        if char.isspace() or code < 0x20 or 0x7F <= code <= 0x9F:
            raise ValueError("whitespace or control characters are not allowed")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"malformed URL: {url!r}") from exc
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"explicit http or https scheme required: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("credentials in URLs are not allowed")
    if not host:
        raise ValueError("missing hostname")
    if _parse_literal(host) is None:
        for label in host.split("."):
            if _LABEL_RE.fullmatch(label) is None:
                raise ValueError(f"invalid hostname: {host!r}")
    request_target = parts.path or "/"
    if parts.query:
        request_target += "?" + parts.query
    return _Target(scheme=parts.scheme, host=host, port=port, request_target=request_target)


def _make_resolver() -> dns.asyncresolver.Resolver:
    resolver = dns.asyncresolver.Resolver()
    resolver.search = []
    resolver.use_search_by_default = False
    return resolver


async def _resolve_public_addresses(
    host: str, resolver: _Resolver | None = None
) -> list[IPv4Address | IPv6Address]:
    """Resolve ``host`` to at most one globally routable address per family."""
    literal = _parse_literal(host)
    if literal is not None:
        return [literal] if is_public_address(literal) else []
    if resolver is None:
        try:
            resolver = _make_resolver()
        except dns.exception.DNSException:
            return []
    answers = await asyncio.gather(
        _resolve_family(resolver, host, "A"),
        _resolve_family(resolver, host, "AAAA"),
    )
    addresses: list[IPv4Address | IPv6Address] = []
    for rdtype, answer in zip(("A", "AAAA"), answers, strict=True):
        for record in answer:
            record_address = _address_from_rdata(rdtype=rdtype, rdata=record)
            if record_address is not None and is_public_address(record_address):
                addresses.append(record_address)
                break
    return addresses


async def _resolve_family(resolver: _Resolver, host: str, rdtype: str) -> list[object]:
    try:
        answer = await resolver.resolve(host, rdtype, lifetime=_DNS_LIFETIME_SECONDS, search=False)
    except dns.exception.DNSException:
        return []
    return list(answer)


def _parse_literal(host: str) -> IPv4Address | IPv6Address | None:
    try:
        return ipaddress.IPv4Address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv6Address(host)
    except ValueError:
        return None


def _address_from_rdata(rdtype: str, rdata: object) -> IPv4Address | IPv6Address | None:
    try:
        if rdtype == "A":
            return IPv4Address(str(rdata))
        if rdtype == "AAAA":
            return IPv6Address(str(rdata))
    except ValueError:
        return None
    return None


def is_public_address(address: IPv4Address | IPv6Address) -> bool:
    """Whether ``address`` is a globally routable unicast address."""
    if (
        address.is_private
        or address.is_reserved
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or not address.is_global
    ):
        return False
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None or address.is_site_local:
            return False
        return not any(address in network for network in _NAT64_NETWORKS)
    return address not in _LEGACY_ANYCAST_NETWORK


async def _probe(target: _Target) -> bool:
    addresses = await _resolve_public_addresses(target.host)
    if not addresses:
        return False
    for address in addresses:
        try:
            if await _head_once(target, address):
                return True
        except (OSError, dns.exception.DNSException):
            continue
    return False


def _port_for(target: _Target) -> int:
    if target.port is not None:
        return target.port
    return 443 if target.scheme == "https" else 80


async def _head_once(target: _Target, address: IPv4Address | IPv6Address) -> bool:
    port = _port_for(target)
    ssl_context = ssl.create_default_context() if target.scheme == "https" else None
    reader, writer = await _open_connection(str(address), port, target.host, ssl_context)
    line = b""
    try:
        writer.write(_build_request(target, port))
        await writer.drain()
        try:
            line = await asyncio.wait_for(reader.readline(), STATUS_LINE_TIMEOUT_SECONDS)
        except ValueError:
            # Status line exceeded the stream reader's limit: unusable.
            line = b""
    finally:
        writer.close()
    code = _status_code(line)
    return code is not None and 200 <= code < 400


async def _open_connection(
    ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(
        ip,
        port,
        ssl=ssl_context,
        server_hostname=host if ssl_context else None,
        limit=_LINE_LIMIT_BYTES,
    )


def _build_request(target: _Target, port: int) -> bytes:
    host_header = target.host
    if ":" in target.host:
        host_header = f"[{target.host}]"
    default_port = 443 if target.scheme == "https" else 80
    if port != default_port:
        host_header += f":{port}"
    request = (
        f"HEAD {target.request_target} HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        "User-Agent: url-shortener-probe\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    return request.encode("ascii")


def _status_code(line: bytes) -> int | None:
    if not line.endswith(b"\r\n"):
        return None
    parts = line.split()
    if len(parts) < 2 or parts[0] not in _STATUS_VERSIONS:
        return None
    code = parts[1]
    if len(code) != 3 or not code.isdigit():
        return None
    return int(code)
