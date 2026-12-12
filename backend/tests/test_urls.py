"""Offline tests for shortener.urls: validation, normalization, probing."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from shortener.urls import normalize_url

# --- helpers -------------------------------------------------------------


class RecordingProbe:
    """Fake probe that records URLs and returns scripted results."""

    def __init__(self, results: dict[str, bool] | None = None, default: bool = False):
        self.calls: list[str] = []
        self._results = results or {}
        self._default = default

    async def __call__(self, url: str) -> bool:
        self.calls.append(url)
        return self._results.get(url, self._default)


def run(value: str, probe: Any = None) -> str:
    return asyncio.run(normalize_url(value, probe=probe or RecordingProbe()))


def rejects(value: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        run(value)
    # Static messages only: the rejected input is never echoed back.
    stripped = value.strip()
    if stripped:
        assert stripped not in str(excinfo.value)


# --- explicit schemes: never probed ---------------------------------------


def test_explicit_https_passes_through_without_probe() -> None:
    probe = RecordingProbe()
    assert asyncio.run(normalize_url("https://example.com", probe=probe)) == (
        "https://example.com"
    )
    assert probe.calls == []


def test_explicit_lowercases_host_and_drops_default_port() -> None:
    assert run("HTTP://Example.COM:80/a") == "http://example.com/a"
    assert run("https://Example.COM:443/a") == "https://example.com/a"


def test_explicit_keeps_non_default_port() -> None:
    assert run("https://example.com:8443/x") == "https://example.com:8443/x"


def test_explicit_preserves_query_and_fragment() -> None:
    assert run("https://example.com/p?q=1#frag") == "https://example.com/p?q=1#frag"


def test_explicit_percent_encodes_non_ascii_path() -> None:
    assert run("https://example.com/caf\u00e9") == "https://example.com/caf%C3%A9"


def test_explicit_idna_host() -> None:
    assert run("https://B\u00fccher.Example.COM/p") == (
        "https://xn--bcher-kva.example.com/p"
    )


def test_explicit_ipv6_host_stays_bracketed() -> None:
    assert run("http://[2001:db8::1]:8080/x") == "http://[2001:db8::1]:8080/x"


def test_explicit_keeps_valid_percent_escapes() -> None:
    assert run("https://example.com/a%20b") == "https://example.com/a%20b"


def test_explicit_trims_surrounding_spaces() -> None:
    assert run("  https://example.com  ") == "https://example.com"


# --- explicit-scheme rejections -------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "mailto:someone@example.com",
        "/relative/path",
        "",
        "   ",
        "http://",
        "https:///path",
        "//example.com/x",  # protocol-relative
        "http://user:pass@example.com/",  # userinfo
        "http://example.com\r\nX-Injected: 1",  # CRLF
        "http://exa mple.com/",  # inner space
        "http://example.com/a\u00a0b",  # Unicode space
        "http://example.com\\path",  # backslash
        "http://example.com:0/",
        "http://example.com:70000/",
        "http://example.com:abc/",
        "http://example.com:8x/",
        "http://example.com/%zz",  # malformed escape
        "http://example.com/%",  # trailing percent
        "http://[fe80::1%25eth0]/",  # IPv6 scope id
        "http://example..com/",  # empty label
        "http://-example.com/",  # edge hyphen
    ],
)
def test_invalid_urls_rejected(value: str) -> None:
    rejects(value)


def test_overlong_label_rejected() -> None:
    rejects("http://" + "a" * 64 + ".com/")


def test_idna_label_overlong_rejected() -> None:
    # 64 non-ASCII characters encode to a punycode label over 63 chars.
    rejects("https://" + "\u00e9" * 64 + ".com/")


def test_malformed_bracket_suffix_rejected() -> None:
    # Characters after ']' other than :port are invalid, explicit and
    # schemeless alike.
    rejects("https://[::1]x/")
    rejects("https://[2001:db8::1]junk")
    rejects("[::1]x")


def test_empty_port_rejected() -> None:
    # "host:" parses as no port in urlsplit; it must be rejected instead.
    rejects("https://example.com:/x")
    rejects("http://example.com:")


def test_valid_fqdn_with_root_dot_accepted() -> None:
    assert run("https://example.com./x") == "https://example.com./x"


def test_domain_length_limit_253_excluding_root_dot() -> None:
    # 3 x 63 + 61 = 253 characters: at the limit, allowed.
    ok = ".".join(["a" * 63] * 3 + ["d" * 61])
    assert run("https://" + ok + "/x") == "https://" + ok + "/x"
    # With an optional trailing root dot the total may exceed 253.
    assert run("https://" + ok + "./x") == "https://" + ok + "./x"
    # 254 characters: over the limit, rejected.
    rejects("https://" + ".".join(["a" * 63] * 3 + ["d" * 62]) + "/x")


def test_empty_query_and_fragment_delimiters_preserved() -> None:
    # An empty fragment must stay present so a redirect cannot inherit the
    # fragment of a later request; same for an empty query.
    assert run("https://example.com/?#") == "https://example.com/?#"
    assert run("https://example.com?") == "https://example.com?"
    assert run("https://example.com/#") == "https://example.com/#"


# --- schemeless: probing and scheme selection ------------------------------


def test_schemeless_https_available() -> None:
    probe = RecordingProbe({"https://example.com/": True, "http://example.com/": False})
    assert run("example.com", probe) == "https://example.com/"
    assert probe.calls == ["https://example.com/", "http://example.com/"]


def test_schemeless_only_http_available() -> None:
    probe = RecordingProbe({"https://example.com/": False, "http://example.com/": True})
    assert run("example.com", probe) == "http://example.com/"


def test_schemeless_both_available_prefers_https() -> None:
    probe = RecordingProbe(default=True)
    assert run("example.com", probe) == "https://example.com/"


def test_schemeless_neither_available_prefers_https() -> None:
    assert run("example.com", RecordingProbe(default=False)) == "https://example.com/"


def test_schemeless_probes_concurrently() -> None:
    started = asyncio.Event()
    gate = asyncio.Event()
    in_flight = 0

    async def fake_probe(url: str) -> bool:
        nonlocal in_flight
        in_flight += 1
        if in_flight == 2:
            started.set()
        await asyncio.wait_for(gate.wait(), timeout=5)
        return url.startswith("https")

    async def scenario() -> str:
        task = asyncio.create_task(normalize_url("example.com", probe=fake_probe))
        # Both probes must be running before either may finish.
        await asyncio.wait_for(started.wait(), timeout=5)
        gate.set()
        return await task

    assert asyncio.run(asyncio.wait_for(scenario(), timeout=10)) == (
        "https://example.com/"
    )


def test_schemeless_non_standard_port_not_probed() -> None:
    probe = RecordingProbe(default=True)
    assert run("example.com:8080/x", probe) == "https://example.com:8080/x"
    assert probe.calls == []


def test_schemeless_port_80_probes_both_schemes_concurrently() -> None:
    # Port 80: both schemes are tried at the same time on that port.
    probe = RecordingProbe(default=False)
    assert run("example.com:80/x", probe) == "https://example.com:80/x"
    # The http probe URL omits the default port; the https one keeps it.
    assert sorted(probe.calls) == [
        "http://example.com/x",
        "https://example.com:80/x",
    ]

    probe_ok = RecordingProbe({"http://example.com/x": True})
    assert run("example.com:80/x", probe_ok) == "http://example.com/x"


def test_schemeless_port_443_probes_both_schemes_concurrently() -> None:
    # Port 443: both schemes are tried at the same time on that port.
    probe = RecordingProbe(default=True)
    assert run("example.com:443/x", probe) == "https://example.com/x"
    assert sorted(probe.calls) == [
        "http://example.com:443/x",
        "https://example.com/x",
    ]


def test_schemeless_preserves_path_query_fragment() -> None:
    probe = RecordingProbe(default=True)
    assert run("example.com/p?q=1#frag", probe) == "https://example.com/p?q=1#frag"


def test_schemeless_percent_encodes_non_ascii() -> None:
    probe = RecordingProbe(default=True)
    assert run("example.com/caf\u00e9", probe) == "https://example.com/caf%C3%A9"


def test_schemeless_idna_and_case() -> None:
    probe = RecordingProbe(default=True)
    assert run("B\u00fccher.DE", probe) == "https://xn--bcher-kva.de/"


def test_schemeless_ipv6() -> None:
    probe = RecordingProbe(default=True)
    assert run("[2001:db8::1]:8080/x", probe) == "https://[2001:db8::1]:8080/x"


def test_schemeless_ipv4_host() -> None:
    probe = RecordingProbe(default=False)
    assert run("93.184.216.34", probe) == "https://93.184.216.34/"


# --- schemeless rejections --------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "example.com:0",
        "example.com:70000",
        "example.com:abc",
        "example.com:",
        "[fe80::1%25eth0]",  # scope id
        "[2001:db8::1",  # unterminated bracket
        "example..com",
        "-example.com",
        "192.168.1",  # IPv4-like but not a valid IPv4 address
        "example.com/%zz",
        "user@example.com",  # userinfo
    ],
)
def test_invalid_schemeless_rejected(value: str) -> None:
    rejects(value)


def test_inner_whitespace_and_control_rejected_everywhere() -> None:
    for value in [
        "ht\ntp://example.com",
        "http://exa\r/mp.com",
        "example.com/a\tb",
        "http://example.com\x7f",
    ]:
        with pytest.raises(ValueError):
            run(value)


def test_controls_and_unicode_format_chars_at_edges_rejected() -> None:
    # Only ASCII spaces are trimmed; leading/trailing control characters,
    # Unicode format characters, and surrogates are rejected, not trimmed.
    for value in [
        "\thttps://example.com",
        "https://example.com\n",
        "https://example.com\x00",
        " https://example.com\x0b ",
        "https://ex\u00adample.com",  # soft hyphen (Cf)
        "https://ex\u200bample.com",  # zero-width space (Cf)
        "https://ex\ud800ample.com",  # lone surrogate (Cs)
        "https://example.com\u00a0",  # trailing NBSP (Zs)
    ]:
        with pytest.raises(ValueError):
            run(value)


def test_ascii_spaces_trimmed_but_not_controls() -> None:
    assert run("  https://example.com  ") == "https://example.com"
    # A tab is not a space: it must be rejected, not trimmed.
    with pytest.raises(ValueError):
        run("\thttps://example.com")


def test_default_probe_is_real_probe() -> None:
    # The signature default must be the network probe, not a stub.
    import inspect

    from shortener.probe import probe_url

    sig = inspect.signature(normalize_url)
    assert sig.parameters["probe"].default is probe_url
