"""URL validation and normalization for the URL shortener.

``normalize_url`` accepts absolute ``http``/``https`` URLs and schemeless
``host[:port][/path][?query][#fragment]`` references, rejects everything
else, and returns the normalized URL to store/redirect to.

Schemeless URLs are probed for reachability: both schemes are tried at the
same time (on the given port when it is 80 or 443), HTTPS wins ties and is
also the fallback when neither scheme answers. Any other explicit port is
not probed and is assumed HTTPS. Explicit-scheme URLs are never probed.

All ``ValueError`` messages are static: user input is never echoed back.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import unicodedata
from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlsplit

from shortener.probe import probe_url

# A '%' that is not the start of a valid two-hex-digit escape (or is the
# last character of the string).
_PERCENT_BAD = re.compile(r"%$|%(?![0-9A-Fa-f]{2})")

# Characters kept as-is when percent-encoding path/query/fragment; '%' is
# included so already-valid escapes survive untouched.
_PATH_SAFE = "/%:@!$&'()*+,;="
_QUERY_SAFE = "/%:?@!$&'()*+,;="
_FRAGMENT_SAFE = "/%:?@!$&'()*+,;="

# Unicode categories rejected inside a URL: control, format (soft hyphen,
# zero-width space, bidi marks), surrogate, and all space separators.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zs", "Zl", "Zp"})


def _reject_unsafe_characters(text: str) -> None:
    if "\\" in text:
        raise ValueError("URL must not contain backslashes")
    for ch in text:
        if ch.isspace() or unicodedata.category(ch) in _UNSAFE_CATEGORIES:
            # Covers CRLF, tabs, Unicode whitespace, format characters,
            # and surrogates (which quote() could not encode anyway).
            raise ValueError("URL must not contain whitespace or control characters")


def _host_charset_ok(host: str) -> bool:
    if not host:
        return False
    for ch in host:
        if not ch.isascii():
            # Only a heuristic for scheme detection; the authoritative
            # charset check happens after IDNA conversion.
            continue
        if not (ch.isalnum() or ch in "-."):
            return False
    return True


def _port_like(remainder: str) -> bool:
    """True if ``remainder`` starts with a port (all digits or empty)."""
    end = len(remainder)
    for i, ch in enumerate(remainder):
        if ch in "/?#":
            end = i
            break
    port_str = remainder[:end]
    return port_str == "" or (port_str.isascii() and port_str.isdigit())


def _detect_scheme(text: str) -> str:
    """Return ``http``/``https`` for explicit schemes, ``""`` if schemeless.

    Raises ``ValueError`` for any other or malformed scheme.
    """
    if text.startswith("["):
        # Bracketed IPv6 without a scheme; colons belong to the address.
        return ""
    colon = -1
    for i, ch in enumerate(text):
        if ch in "/?#":
            break
        if ch == ":" and colon == -1:
            colon = i
    if colon == -1:
        return ""
    prefix = text[:colon]
    if prefix.lower() in ("http", "https"):
        return prefix.lower()
    remainder = text[colon + 1 :]
    if remainder.startswith("//") or not (
        _host_charset_ok(prefix) and _port_like(remainder)
    ):
        raise ValueError("URL scheme must be http or https")
    return ""


def _validate_ipv6_literal(literal: str) -> None:
    # ipaddress accepts '%' scope IDs (e.g. fe80::1%eth0) since 3.13; scope
    # IDs are not valid in URLs, so reject them explicitly.
    if "%" in literal:
        raise ValueError("invalid host in URL")
    try:
        ipaddress.IPv6Address(literal)
    except ValueError:
        raise ValueError("invalid host in URL") from None


def _validate_domain(host: str) -> None:
    # ``host`` is ASCII here (IDNA output or plain ASCII input).
    if not _host_charset_ok(host):
        raise ValueError("invalid host in URL")
    if "." in host and host.replace(".", "").isdigit():
        # IPv4-like dotted quad: it must actually be a valid IPv4 address.
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError("invalid host in URL") from None
        return
    for label in host.split("."):
        if not label or len(label) > 63:
            raise ValueError("invalid host in URL")
        if label.startswith("-") or label.endswith("-"):
            raise ValueError("invalid host in URL")


def _normalize_host(host: str) -> str:
    host = host.lower()
    if ":" in host:
        # Bracketed IPv6 literal; _parse_authority already validated it.
        return host
    if any(ord(ch) > 127 for ch in host):
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise ValueError("invalid host in URL") from None
    # The optional trailing DNS root dot is kept but excluded from the
    # 253-character total-length limit.
    body = host.removesuffix(".")
    if not body or len(body) > 253:
        raise ValueError("invalid host in URL")
    _validate_domain(body)
    return host


def _parse_port_str(port_str: str) -> int:
    if not (port_str.isascii() and port_str.isdigit()):
        raise ValueError("invalid port in URL")
    port = int(port_str)
    if not 1 <= port <= 65535:
        raise ValueError("invalid port in URL")
    return port


def _parse_authority(authority: str) -> tuple[str, int | None]:
    """Split ``host[:port]`` (bracketed IPv6 allowed) into host and port.

    Syntax only: an empty port (``host:``) is rejected here rather than
    silently treated as "no port".
    """
    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            raise ValueError("invalid URL syntax")
        literal = authority[1:end]
        tail = authority[end + 1 :]
        _validate_ipv6_literal(literal)
        port: int | None = None
        if tail:
            if not tail.startswith(":"):
                # Malformed bracket: nothing but :port may follow ']'.
                raise ValueError("invalid URL syntax")
            port = _parse_port_str(tail[1:])
        return literal, port
    host, sep, port_str = authority.partition(":")
    if not host:
        raise ValueError("URL host is empty")
    if not sep:
        return host, None
    return host, _parse_port_str(port_str)


def _parse_netloc(netloc: str) -> tuple[str, int | None]:
    """Validate a urlsplit netloc; return the normalized host and port."""
    if "@" in netloc:
        raise ValueError("URL must not contain userinfo")
    host, port = _parse_authority(netloc)
    return _normalize_host(host), port


def _check_percent_escapes(text: str) -> None:
    if _PERCENT_BAD.search(text):
        raise ValueError("invalid percent-escape in URL")


def _encode_component(text: str, safe: str) -> str:
    _check_percent_escapes(text)
    # quote() percent-encodes non-ASCII (UTF-8) and characters outside
    # ``safe``; valid existing escapes are preserved because '%' is safe.
    return quote(text, safe=safe)


def _assemble(
    scheme: str,
    host: str,
    port: int | None,
    path: str,
    query: str,
    fragment: str,
    has_query: bool,
    has_fragment: bool,
) -> str:
    default = 443 if scheme == "https" else 80
    net = f"[{host}]" if ":" in host else host
    if port is not None and port != default:
        net = f"{net}:{port}"
    url = f"{scheme}://{net}{path}"
    # Empty delimiters are preserved: a URL with an empty fragment must not
    # inherit the fragment of a later request, and an empty query must stay
    # distinguishable from no query at all.
    if has_query:
        url = f"{url}?{query}"
    if has_fragment:
        url = f"{url}#{fragment}"
    return url


def _split_rest(rest: str) -> tuple[str, str, str, bool, bool]:
    """Split ``/path?query#fragment``; report which delimiters were present."""
    fragment = ""
    has_fragment = False
    if "#" in rest:
        rest, _, fragment = rest.partition("#")
        has_fragment = True
    query = ""
    has_query = False
    if "?" in rest:
        rest, _, query = rest.partition("?")
        has_query = True
    return rest, query, fragment, has_query, has_fragment


def _rest_after_authority(raw: str, offset: int) -> str:
    """Return ``raw`` from the end of the authority onwards.

    The netloc cannot contain ``/``, ``?``, or ``#``, so the first of
    those characters after the authority ends the authority.
    """
    for i in range(offset, len(raw)):
        if raw[i] in "/?#":
            return raw[i:]
    return ""


async def normalize_url(
    value: str,
    *,
    probe: Callable[[str], Awaitable[bool]] = probe_url,
) -> str:
    """Validate ``value`` and return the normalized URL to use.

    Raises ``ValueError`` with a static, input-free message for anything
    that is not an absolute http(s) URL or a schemeless host reference.
    Schemeless URLs are resolved by probing ``probe`` (default: the real
    network probe); explicit-scheme URLs are returned without probing.
    """
    # Trim ASCII spaces only: leading/trailing control characters (tabs,
    # newlines) are part of the input and must be rejected, not trimmed.
    text = value.strip(" ")
    _reject_unsafe_characters(text)
    if text.startswith("//"):
        raise ValueError("URL must be absolute")
    scheme = _detect_scheme(text)
    # Schemeless references are parsed with a temporary https:// prefix so
    # that both modes share one urlsplit-based parsing flow.
    raw = text if scheme else f"https://{text}"
    try:
        parts = urlsplit(raw)
    except ValueError:
        # e.g. malformed bracketed IPv6 authority
        raise ValueError("invalid URL syntax") from None
    host, port = _parse_netloc(parts.netloc)
    rest = _rest_after_authority(raw, len(parts.scheme) + 3)
    path_raw, query_raw, fragment_raw, has_query, has_fragment = _split_rest(rest)
    path = _encode_component(path_raw, _PATH_SAFE)
    query = _encode_component(query_raw, _QUERY_SAFE)
    fragment = _encode_component(fragment_raw, _FRAGMENT_SAFE)
    if scheme:
        return _assemble(
            scheme, host, port, path, query, fragment, has_query, has_fragment
        )
    if not path:
        # Schemeless references without a path normalize to the root path.
        path = "/"
    if port is not None and port not in (80, 443):
        # Non-standard port: no probing, assume HTTPS.
        return _assemble(
            "https", host, port, path, query, fragment, has_query, has_fragment
        )
    https_url = _assemble(
        "https", host, port, path, query, fragment, has_query, has_fragment
    )
    http_url = _assemble(
        "http", host, port, path, query, fragment, has_query, has_fragment
    )
    # Both schemes are tried at the same time on this port.
    https_ok, http_ok = await asyncio.gather(probe(https_url), probe(http_url))
    if https_ok:
        return https_url
    if http_ok:
        return http_url
    # Neither answered: prefer HTTPS anyway.
    return https_url
