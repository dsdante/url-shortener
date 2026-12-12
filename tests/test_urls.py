"""Tests for URL validation, canonicalisation, and scheme selection."""

import asyncio

import pytest

from backend import probe
from backend.urls import InvalidURL, normalize_url, parse_url

ACCEPTED = [
    ("http://example.com", "http://example.com"),
    ("http://example.com/", "http://example.com/"),
    ("HTTP://Example.COM/Path", "http://example.com/Path"),
    ("https://example.com:443/x", "https://example.com/x"),
    ("http://example.com:80/x", "http://example.com/x"),
    ("http://example.com:8080/x", "http://example.com:8080/x"),
    ("http://example.com/a%2Fb", "http://example.com/a%2Fb"),
    ("http://example.com/a%2fb", "http://example.com/a%2Fb"),
    ("http://example.com/%25", "http://example.com/%25"),
    ("http://example.com/pä?q=ü#fä", "http://example.com/p%C3%A4?q=%C3%BC#f%C3%A4"),
    ("http://münchen.de", "http://xn--mnchen-3ya.de"),
    ("http://EXAMPLE.münchen.de/x", "http://example.xn--mnchen-3ya.de/x"),
    ("http://localhost:3000", "http://localhost:3000"),
    ("http://1.2.3.4", "http://1.2.3.4"),
    ("http://[2001:DB8::1]/x", "http://[2001:db8::1]/x"),
    ("http://[2001:db8::1]:8080", "http://[2001:db8::1]:8080"),
    ("http://example.com.", "http://example.com"),
    ("http://123.0x7f.example.com", "http://123.0x7f.example.com"),
    ("http://example.com/?q=1&b=2", "http://example.com/?q=1&b=2"),
]

REJECTED = [
    "",
    "ftp://example.com",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "data:text/html,x",
    "http://user:pw@example.com",
    "http://user@example.com",
    "mailto:someone@example.com",
    "http://",
    "http:///path",
    "//example.com",
    "http://exa mple.de",
    "http://example.com/a b",
    "http://example.com\t/x",
    "http://example.com/\n",
    "http://example.com/\x00",
    "http://example.com/\x7f",
    "http://example.com/\\x",
    "http://example.com/%zz",
    "http://example.com/%2",
    "http://example.com/%",
    "http://2130706433",
    "http://3232235777",
    "http://0177.0.0.1",
    "http://0x7f.1",
    "http://0x",
    "http://1.2.3",
    "http://[fe80::1%eth0]",
    "http://[::1",
    "http://2001:db8::1/x",
    "http://example.com:",
    "http://example.com:0",
    "http://example.com:99999",
    "http://example.com:abc",
    "http://example.com:" + "9" * 5000,
    "http://example.com/\ud800",
    "http://-foo.de",
    "http://ex_ample.de",
    "http://ex..de",
    "http://.",
    "http://example..com",
    "http://" + "a" * 64 + ".de",
    # IDNA mapping turns these into plain digits or hex tokens, which
    # parsers may read as IPv4 candidates.
    "http://３.５",
    "http://３",
    "http://０x7f.1",
    "http://example.３",
]


@pytest.mark.parametrize(("raw", "expected"), ACCEPTED)
async def test_normalize_accepts(raw: str, expected: str) -> None:
    assert await normalize_url(raw) == expected


@pytest.mark.parametrize("raw", REJECTED)
async def test_normalize_rejects(raw: str) -> None:
    with pytest.raises(InvalidURL):
        await normalize_url(raw)


def test_invalid_url_is_value_error() -> None:
    assert issubclass(InvalidURL, ValueError)


async def test_non_string_rejected() -> None:
    with pytest.raises(InvalidURL):
        await normalize_url(123)  # type: ignore[arg-type]


def test_scheme_less_keeps_scheme_less() -> None:
    parsed = parse_url("example.com/x")
    assert parsed.scheme is None
    assert parsed.host == "example.com"
    assert parsed.port is None
    assert parsed.path == "/x"


def test_components_split() -> None:
    parsed = parse_url("https://example.com:8443/a/b?q=1#frag")
    assert parsed.scheme == "https"
    assert parsed.host == "example.com"
    assert parsed.port == 8443
    assert parsed.path == "/a/b"
    assert parsed.query == "q=1"
    assert parsed.fragment == "frag"


async def test_no_double_escaping_of_valid_escapes() -> None:
    assert await normalize_url("http://x/%20%2F%2f") == "http://x/%20%2F%2F"


async def test_unicode_query_and_fragment_encoded() -> None:
    assert await normalize_url("http://x/?q=é#tä") == "http://x/?q=%C3%A9#t%C3%A4"


async def test_existing_percent_escapes_not_rejected_when_valid() -> None:
    assert await normalize_url("http://x/%41") == "http://x/%41"


# --- scheme selection -------------------------------------------------------


def install_fake_probe(monkeypatch: pytest.MonkeyPatch, results: dict[str, bool]) -> list[str]:
    """Make every probed URL return the canned result; record probe order."""
    probed: list[str] = []

    async def fake_is_available(url: str) -> bool:
        probed.append(url)
        return results[url]

    monkeypatch.setattr(probe, "is_available", fake_is_available)
    return probed


@pytest.mark.parametrize(
    ("http_ok", "https_ok", "expected"),
    [
        (True, True, "https://example.com/x"),
        (True, False, "http://example.com/x"),
        (False, True, "https://example.com/x"),
        (False, False, "https://example.com/x"),
    ],
)
async def test_scheme_less_truth_table_returns_url(
    monkeypatch: pytest.MonkeyPatch, http_ok: bool, https_ok: bool, expected: str
) -> None:
    probed = install_fake_probe(
        monkeypatch,
        {"http://example.com/x": http_ok, "https://example.com/x": https_ok},
    )
    assert await normalize_url("example.com/x") == expected
    assert sorted(probed) == ["http://example.com/x", "https://example.com/x"]


async def test_scheme_less_keeps_port_path_and_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_probe(
        monkeypatch,
        {"http://example.com:8080/a?b=1": False, "https://example.com:8080/a?b=1": True},
    )
    assert await normalize_url("example.com:8080/a?b=1") == "https://example.com:8080/a?b=1"


@pytest.mark.parametrize(
    "url", ["http://example.com/x", "https://example.com/x", "HTTP://Example.COM"]
)
async def test_explicit_scheme_never_probes(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    async def forbidden(_: str) -> bool:
        raise AssertionError("explicit-scheme URLs must not be probed")

    monkeypatch.setattr(probe, "is_available", forbidden)
    assert await normalize_url(url)  # canonicalisation happens without probing


async def test_scheme_less_probes_both_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each probe waits until the other has started. Sequential probing would
    # deadlock here, so the barrier can only be passed by a concurrent run.
    both_started = asyncio.Event()
    started = 0

    async def fake_is_available(_: str) -> bool:
        nonlocal started
        started += 1
        if started == 2:
            both_started.set()
        await both_started.wait()
        return True

    monkeypatch.setattr(probe, "is_available", fake_is_available)
    task = asyncio.create_task(normalize_url("example.com/x"))
    try:
        # The wait is a deadlock guard, not a timing assertion: a sequential
        # implementation fails here instead of hanging the suite.
        await asyncio.wait_for(both_started.wait(), timeout=5.0)
        assert await task == "https://example.com/x"
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
