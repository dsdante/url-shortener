"""URL validation and canonicalisation for the shortener.

``normalize_url`` accepts absolute HTTP(S) URLs and scheme-less
``host[:port][/path][?query][#fragment]`` references, validates them
strictly, and returns a canonical ASCII-safe string. Anything else raises
``InvalidURL``.

Scheme-less input needs scheme selection: the explicit ``http`` and
``https`` forms are probed concurrently and HTTPS is returned unless HTTP
is the only scheme that answers. Explicit HTTP(S) URLs are never probed.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from dataclasses import dataclass, replace
from urllib.parse import quote

from . import probe

__all__ = ["InvalidURL", "ParsedURL", "normalize_url", "parse_url"]

_ALLOWED_SCHEMES = ("http", "https")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):\/\/")
_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9\-]*[a-z0-9])?$")
_HEX_LABEL_RE = re.compile(r"0x[0-9a-f]*")
_PATH_SAFE = "/%@:=&+$,;~*!()'"
_QUERY_SAFE = "/?%@:=&+$,;~*!()'"


class InvalidURL(ValueError):
    """Raised when a URL cannot be accepted or canonicalised."""


@dataclass(frozen=True)
class ParsedURL:
    """Canonical components of a URL.

    ``scheme`` is ``None`` for scheme-less input. ``host`` never carries
    brackets; ``port`` is ``None`` when absent.
    """

    scheme: str | None
    host: str
    port: int | None
    path: str
    query: str
    fragment: str


async def normalize_url(raw: str) -> str:
    """Validate ``raw`` and return its canonical ASCII-safe form.

    Explicit HTTP(S) input is canonicalised without probing. Scheme-less
    input is validated, then both explicit schemes are probed concurrently;
    the HTTPS form is returned unless HTTP is the only scheme that answers.
    Raises :class:`InvalidURL` for anything unacceptable.
    """
    parsed = parse_url(raw)
    if parsed.scheme is not None:
        return _format(parsed)
    http_url = _format(replace(parsed, scheme="http"))
    https_url = _format(replace(parsed, scheme="https"))
    http_ok, https_ok = await asyncio.gather(
        probe.is_available(http_url),
        probe.is_available(https_url),
    )
    return http_url if http_ok and not https_ok else https_url


def parse_url(raw: str) -> ParsedURL:
    """Validate ``raw`` and return its canonical components."""
    if not isinstance(raw, str):
        raise InvalidURL("URL must be a string")
    _reject_bad_characters(raw)
    scheme, rest = _split_scheme(raw)
    netloc, path, query, fragment = _split_components(rest)
    host, port = _split_host_port(netloc)
    return ParsedURL(
        scheme=scheme,
        host=_canonical_host(host),
        port=_canonical_port(port),
        path=_encode_component(path, _PATH_SAFE),
        query=_encode_component(query, _QUERY_SAFE),
        fragment=_encode_component(fragment, _QUERY_SAFE),
    )


def _reject_bad_characters(raw: str) -> None:
    for char in raw:
        code = ord(char)
        if char.isspace() or code < 0x20 or 0x7F <= code <= 0x9F:
            raise InvalidURL("whitespace or control characters are not allowed")
        if 0xD800 <= code <= 0xDFFF:
            raise InvalidURL("surrogate characters are not allowed")
        if char == "\\":
            raise InvalidURL("backslashes are not allowed")


def _split_scheme(raw: str) -> tuple[str | None, str]:
    match = _SCHEME_RE.match(raw)
    if match is None:
        return None, raw
    scheme = match.group(1).lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise InvalidURL(f"unsupported scheme: {scheme!r}")
    return scheme, raw[match.end() :]


def _split_components(rest: str) -> tuple[str, str, str, str]:
    if not rest:
        raise InvalidURL("missing host")
    fragment = ""
    authority_and_target = rest
    if "#" in rest:
        authority_and_target, _, fragment = rest.partition("#")
    query = ""
    if "?" in authority_and_target:
        authority_and_target, _, query = authority_and_target.partition("?")
    netloc = authority_and_target
    path = ""
    if "/" in authority_and_target:
        netloc, _, path = authority_and_target.partition("/")
        path = "/" + path
    _check_percent_escapes(path)
    _check_percent_escapes(query)
    _check_percent_escapes(fragment)
    return netloc, path, query, fragment


def _check_percent_escapes(text: str) -> None:
    index = 0
    while (index := text.find("%", index)) != -1:
        if _PCT_RE.match(text, index) is None:
            raise InvalidURL(f"malformed percent escape in {text!r}")
        index += 3


def _split_host_port(netloc: str) -> tuple[str, str]:
    if "@" in netloc:
        raise InvalidURL("credentials in URLs are not allowed")
    host, port = netloc, ""
    if netloc.startswith("["):
        end = netloc.find("]")
        if end == -1:
            raise InvalidURL("unterminated IPv6 literal in host")
        host = netloc[: end + 1]
        remainder = netloc[end + 1 :]
        if remainder and not remainder.startswith(":"):
            raise InvalidURL(f"junk after IPv6 literal: {remainder!r}")
        if remainder == ":":
            raise InvalidURL("empty port")
        port = remainder[1:]
    elif ":" in netloc:
        host, _, port = netloc.partition(":")
        if ":" in port:
            raise InvalidURL(f"malformed port in host {netloc!r}")
        if not port:
            raise InvalidURL("empty port")
    if not host:
        raise InvalidURL("missing hostname")
    if "%" in host:
        raise InvalidURL("IPv6 scope IDs are not allowed")
    return host, port


def _canonical_port(port: str) -> int | None:
    if not port:
        return None
    if not port.isascii() or not port.isdigit():
        raise InvalidURL(f"malformed port: {port!r}")
    if len(port) > 5:
        raise InvalidURL(f"port out of range: {port!r}")
    value = int(port)
    if not 1 <= value <= 65535:
        raise InvalidURL(f"port out of range: {port!r}")
    return value


def _canonical_host(host: str) -> str:
    if host.startswith("["):
        try:
            literal = ipaddress.IPv6Address(host[1:-1])
        except ValueError as exc:
            raise InvalidURL(f"invalid IPv6 literal: {host!r}") from exc
        return str(literal)
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        pass
    else:
        return str(address)
    return _canonical_dns_host(host)


def _canonical_dns_host(host: str) -> str:
    host = host.removesuffix(".")
    if not host:
        raise InvalidURL("missing hostname")
    labels: list[str] = []
    for label in host.lower().split("."):
        try:
            encoded = label.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise InvalidURL(f"invalid hostname label: {label!r}") from exc
        if len(encoded) > 63 or _LABEL_RE.match(encoded) is None:
            raise InvalidURL(f"invalid hostname label: {label!r}")
        labels.append(encoded)
    # Browsers treat hosts ending in a numeric label as IPv4 candidates.
    if labels[-1].isdigit() or _HEX_LABEL_RE.fullmatch(labels[-1]):
        raise InvalidURL("invalid IPv4 address")
    result = ".".join(labels)
    if len(result) > 253:
        raise InvalidURL("hostname too long")
    return result


def _encode_component(text: str, safe: str) -> str:
    upper = re.sub(r"%([0-9A-Fa-f]{2})", lambda m: "%" + m.group(1).upper(), text)
    return quote(upper, safe=safe)


def _format(parsed: ParsedURL) -> str:
    authority = parsed.host
    if ":" in parsed.host:
        authority = f"[{parsed.host}]"
    if parsed.scheme is not None:
        authority = f"{parsed.scheme}://{authority}"
        if parsed.port is not None and parsed.port != _DEFAULT_PORTS[parsed.scheme]:
            authority += f":{parsed.port}"
    elif parsed.port is not None:
        authority += f":{parsed.port}"
    result = authority + parsed.path
    if parsed.query:
        result += "?" + parsed.query
    if parsed.fragment:
        result += "#" + parsed.fragment
    return result
