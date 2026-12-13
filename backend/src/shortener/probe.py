"""Reachability probe for already-validated absolute URLs.

The probe is internal: it is only ever called with URLs that
:func:`shortener.urls.normalize_url` has validated, and it reports every
ordinary failure (DNS, TCP, TLS, protocol, timeout) as ``False``. Genuine
programming errors are allowed to propagate.

Design constraints:

- Bounded by a single overall timeout that includes DNS resolution.
- No environment proxies and no redirects are involved: we speak raw HTTP
  over a socket we opened ourselves.
- Hosts are resolved as absolute DNS names (a trailing dot is appended to
  non-literal hostnames); IP literals are parsed locally and never sent to
  the resolver. The TCP connection is pinned to the exact canonical
  numeric address that survived vetting; the name is never resolved again
  during connect.
- TLS (when probing https) verifies the certificate against the original
  hostname using the default trust store, with SNI.
- Only public unicast IPv4/IPv6 addresses are contacted: multicast,
  loopback, private, reserved, link-local, IPv4-mapped IPv6, ORCHID,
  6bone, NAT64, and 6to4 ranges are excluded. ``is_public_unicast``
  implements that policy and is shared with URL validation, which
  rejects non-public IP literals in submitted URLs.
- Only the well-known ports 80 and 443 are probed; anything else is
  refused at the probe boundary.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from urllib.parse import SplitResult, urlsplit

# Total wall-clock budget for one probe, DNS resolution included.
PROBE_TIMEOUT = 2.0

# Special IPv6 ranges that report as global but are not public unicast.
_ORCHID = ipaddress.IPv6Network("2001:20::/28")
_6BONE = ipaddress.IPv6Network("3ffe::/16")

_Address = tuple[str, int]


def is_public_unicast(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # is_global is False for loopback, private, link-local, CGNAT,
    # 6to4/NAT64-mapped and other transition space; is_reserved catches
    # NAT64 (64:ff9b::/96) and other special-use blocks; multicast must be
    # excluded explicitly because some multicast addresses report as global.
    if not (ip.is_global and not ip.is_multicast and not ip.is_reserved):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4-mapped and transition-range addresses report as global but
        # are not reachable as-is.
        if ip.ipv4_mapped is not None:
            return False
        if ip in _ORCHID or ip in _6BONE:
            return False
    return True


def _parse_ip_literal(
    host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


async def _resolve(host: str, port: int) -> list[tuple[socket.AddressFamily, _Address]]:
    """Return vetted public (family, address) candidates for ``host``.

    IP literals are parsed locally; everything else is looked up as an
    absolute DNS name (trailing dot) and vetted. Addresses are canonicalised
    so the TCP connect uses the exact numeric form.
    """
    literal = _parse_ip_literal(host)
    if literal is not None:
        if not is_public_unicast(literal):
            return []
        family = (
            socket.AF_INET
            if isinstance(literal, ipaddress.IPv4Address)
            else socket.AF_INET6
        )
        return [(family, (str(literal), port))]
    loop = asyncio.get_running_loop()
    try:
        absolute_host = host if host.endswith(".") else f"{host}."
        infos = await loop.getaddrinfo(absolute_host, port, type=socket.SOCK_STREAM)
    except OSError:
        # DNS failures (NXDOMAIN, servfail, ...) are ordinary failures.
        return []
    candidates: list[tuple[socket.AddressFamily, _Address]] = []
    seen: set[tuple[socket.AddressFamily, str]] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        try:
            ip = ipaddress.ip_address(str(sockaddr[0]))
        except ValueError:
            continue
        if not is_public_unicast(ip):
            continue
        address = str(ip)
        key = (family, address)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((family, (address, port)))
    return candidates


def _target(parts: SplitResult) -> str:
    """Request target: path + query only; the fragment is never sent."""
    target = parts.path or "/"
    if parts.query:
        target = f"{target}?{parts.query}"
    return target


def _host_header(host: str, port: int, tls: bool) -> str:
    name = f"[{host}]" if ":" in host else host
    default = 443 if tls else 80
    if port != default:
        name = f"{name}:{port}"
    return name


async def _request_available(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host_header: str,
    target: str,
) -> bool:
    request = (
        f"HEAD {target} HTTP/1.1\r\nHost: {host_header}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(request)
    await writer.drain()
    # readline() is bounded by the stream's 64 KiB limit and raises
    # ValueError if the peer never sends a newline.
    try:
        line = await reader.readline()
    except ValueError:
        return False
    if not line.endswith(b"\r\n"):
        # Incomplete status line: the peer never terminated the line.
        return False
    fields = line[:-2].split()
    if len(fields) < 2:
        return False
    version, code = fields[0], fields[1]
    if (
        len(version) != 8
        or not version.startswith(b"HTTP/1.")
        or not version[7:].isdigit()
    ):
        return False
    if len(code) != 3 or not code.isdigit():
        return False
    status = int(code)
    return 200 <= status <= 599


async def _attempt(
    loop: asyncio.AbstractEventLoop,
    family: socket.AddressFamily,
    address: _Address,
    host: str,
    tls: bool,
    target: str,
    host_header: str,
) -> bool:
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setblocking(False)
    try:
        await loop.sock_connect(sock, address)
    except OSError:
        # Connect failures and connect timeouts are ordinary failures; the
        # socket was never handed to a writer, so close it ourselves.
        sock.close()
        return False
    except BaseException:
        # Cancellation (or a programming error): clean up, then propagate.
        sock.close()
        raise
    try:
        if tls:
            reader, writer = await asyncio.open_connection(
                sock=sock,
                ssl=ssl.create_default_context(),
                server_hostname=host.removesuffix("."),
            )
        else:
            reader, writer = await asyncio.open_connection(sock=sock)
    except OSError:
        # TLS handshake or stream setup failures: the raw socket is still
        # ours to close (no writer exists yet).
        sock.close()
        return False
    except BaseException:
        sock.close()
        raise
    try:
        return await _request_available(reader, writer, host_header, target)
    finally:
        # From here the writer owns the socket; closing it releases both.
        writer.close()


async def _probe(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        return False
    tls = parts.scheme == "https"
    port = parts.port if parts.port is not None else (443 if tls else 80)
    if port not in (80, 443):
        # The probe boundary only speaks on the well-known ports.
        return False
    candidates = await _resolve(host, port)
    if not candidates:
        return False
    target = _target(parts)
    host_header = _host_header(host, port, tls)
    loop = asyncio.get_running_loop()
    for family, address in candidates:
        result = await _attempt(loop, family, address, host, tls, target, host_header)
        if result:
            return True
    return False


async def probe_url(url: str) -> bool:
    """Return whether ``url`` answers a read-only HEAD request.

    Only call this with URLs that passed ``normalize_url`` validation and
    use ports 80 or 443. Ordinary failures (DNS, TCP, TLS, protocol,
    overall timeout) are reported as ``False``; programming errors
    propagate.
    """
    try:
        async with asyncio.timeout(PROBE_TIMEOUT):
            return await _probe(url)
    except OSError:
        # DNS/socket/TLS errors and the overall timeout all mean
        # "not available". (asyncio.TimeoutError is a builtin OSError
        # subclass since Python 3.11.)
        return False
