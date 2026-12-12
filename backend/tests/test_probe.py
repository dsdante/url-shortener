"""Offline tests for shortener.probe: fake DNS, sockets, and streams."""

from __future__ import annotations

import asyncio
import asyncio.selector_events
import ipaddress
import socket
import ssl
from collections.abc import Sequence
from typing import Any
from urllib.parse import SplitResult

import pytest

from shortener import probe

# --- address filtering ---------------------------------------------------

NON_PUBLIC = [
    "127.0.0.1",  # loopback
    "10.0.0.1",  # private
    "172.16.5.4",  # private
    "192.168.0.1",  # private
    "169.254.10.1",  # link-local
    "100.64.1.1",  # CGNAT
    "224.0.0.1",  # multicast (reports as global!)
    "240.0.0.1",  # reserved
    "::1",  # loopback
    "fe80::1",  # link-local
    "fc00::1",  # unique local
    "fd12:3456::1",  # unique local
    "64:ff9b::1",  # NAT64
    "2002:c0a8:102::1",  # 6to4
    "3ffe::1",  # 6bone (reports as global!)
    "2001:20::1",  # ORCHID (reports as global!)
    "::ffff:127.0.0.1",  # IPv4-mapped loopback
    "::ffff:8.8.8.8",  # IPv4-mapped public (reports as global!)
]

PUBLIC = [
    "8.8.8.8",
    "93.184.216.34",
    "2001:4860:4860::8888",
    "2606:4700::1111",
]


@pytest.mark.parametrize("address", NON_PUBLIC)
def test_is_public_unicast_rejects(address: str) -> None:
    assert not probe._is_public_unicast(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", PUBLIC)
def test_is_public_unicast_accepts(address: str) -> None:
    assert probe._is_public_unicast(ipaddress.ip_address(address))


@pytest.mark.parametrize("host", ["example.com", "example.com."])
def test_resolve_filters_dedupes_and_adds_port(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    infos = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            6,
            "",
            ("2001:4860:4860::8888", 80, 0, 0),
        ),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
    ]
    calls: list[tuple[str, int]] = []

    def fake_getaddrinfo(
        host: str, port: int, family: int, type_: int, proto: int, flags: int
    ) -> list[tuple[Any, ...]]:
        calls.append((host, port))
        return infos

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    result = asyncio.run(probe._resolve(host, 80))
    # Non-literal hosts are resolved as absolute DNS names (trailing dot).
    assert calls == [("example.com.", 80)]
    assert result == [
        (socket.AF_INET, ("93.184.216.34", 80)),
        (socket.AF_INET6, ("2001:4860:4860::8888", 80)),
    ]


def test_resolve_ip_literal_bypasses_dns() -> None:
    # IP literals are parsed locally; no resolver call happens.
    assert asyncio.run(probe._resolve("93.184.216.34", 80)) == [
        (socket.AF_INET, ("93.184.216.34", 80))
    ]
    assert asyncio.run(probe._resolve("2001:4860:4860::8888", 443)) == [
        (socket.AF_INET6, ("2001:4860:4860::8888", 443))
    ]
    # Non-public literals are vetted out just like DNS results.
    assert asyncio.run(probe._resolve("127.0.0.1", 80)) == []


# --- fake connection/stream plumbing ------------------------------------


class FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        self.chunks.append(bytes(data))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeReader:
    def __init__(
        self, lines: Sequence[bytes], error: BaseException | None = None
    ) -> None:
        self._lines = list(lines)
        self._error = error
        self.reads = 0

    async def readline(self) -> bytes:
        self.reads += 1
        if self._error is not None:
            raise self._error
        return self._lines.pop(0) if self._lines else b""


class FakeSock:
    """Records close() so socket-cleanup tests can assert on it."""

    def __init__(self) -> None:
        self.closed = False

    def setblocking(self, value: bool) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class Harness:
    """Installs fakes for DNS, sock_connect, and open_connection."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        candidates: list[tuple[socket.AddressFamily, probe._Address]],
        status_lines: Sequence[bytes] = [b"HTTP/1.1 200 OK\r\n"],
        connect_fail: set[str] | None = None,
        open_error: BaseException | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        self.connects: list[str] = []
        self.open_kwargs: list[dict[str, Any]] = []
        self.writer = FakeWriter()
        self.reader = FakeReader(status_lines, read_error)
        connect_fail = connect_fail or set()

        async def fake_resolve(host: str, port: int) -> list[Any]:
            return candidates

        # The first parameter receives the event loop (method binding); it is
        # not named `self` so that `self` below resolves to the Harness.
        async def fake_sock_connect(_loop: Any, sock: Any, address: Any) -> None:
            self.connects.append(address[0])
            if address[0] in connect_fail:
                raise OSError("connection refused")

        async def fake_open_connection(*args: Any, **kwargs: Any) -> tuple[Any, Any]:
            self.open_kwargs.append(kwargs)
            if open_error is not None:
                raise open_error
            return self.reader, self.writer

        monkeypatch.setattr(probe, "_resolve", fake_resolve)
        # sock_connect lives on BaseSelectorEventLoop in Python 3.13.
        monkeypatch.setattr(
            asyncio.selector_events.BaseSelectorEventLoop,
            "sock_connect",
            fake_sock_connect,
        )
        monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)


def test_probe_http_success_pinned_address_and_request_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 80))])
    result = asyncio.run(probe.probe_url("http://example.com/"))
    assert result is True
    # TCP connect went to the vetted numeric address, not the hostname.
    assert harness.connects == ["93.184.216.34"]
    assert harness.writer.chunks == [
        b"HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"
    ]
    assert harness.writer.closed


def test_probe_target_has_path_and_query_but_no_fragment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 80))])
    assert asyncio.run(probe.probe_url("http://example.com/p?q=1#frag")) is True
    request = harness.writer.chunks[0]
    assert request.startswith(b"HEAD /p?q=1 HTTP/1.1\r\n")
    assert b"frag" not in request


def test_probe_https_verifies_certificate_against_original_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 443))])
    assert asyncio.run(probe.probe_url("https://example.com/x")) is True
    kwargs = harness.open_kwargs[0]
    assert isinstance(kwargs.get("ssl"), ssl.SSLContext)
    assert kwargs.get("server_hostname") == "example.com"
    assert harness.connects == ["93.184.216.34"]


def test_probe_host_header_includes_non_default_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only ports 80/443 are probed; a port that is non-default for the
    # scheme (http on 443) still appears in the Host header.
    harness = Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 443))])
    assert asyncio.run(probe.probe_url("http://example.com:443/")) is True
    assert b"Host: example.com:443\r\n" in harness.writer.chunks[0]


def test_probe_ipv6_host_header_is_bracketed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, [(socket.AF_INET6, ("2001:db8::1", 80))])
    assert asyncio.run(probe.probe_url("https://[2001:db8::1]:80/")) is True
    assert b"Host: [2001:db8::1]:80\r\n" in harness.writer.chunks[0]


def test_probe_rejects_ports_other_than_80_443(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 8080))])
    assert asyncio.run(probe.probe_url("http://example.com:8080/")) is False
    assert harness.connects == []
    assert harness.writer.chunks == []


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (b"HTTP/1.1 200 OK\r\n", True),
        (b"HTTP/1.0 200 OK\r\n", True),
        (b"HTTP/1.1 301 Moved\r\n", True),
        (b"HTTP/1.1 404 Not Found\r\n", True),
        (b"HTTP/1.1 199 No\r\n", False),
        (b"HTTP/1.1 600 No\r\n", False),
        (b"HTTP/2 599 weird\r\n", False),  # not an HTTP/1.x response
        (b"HTTP/1.1 200 OK", False),  # incomplete: no CRLF terminator
        (b"HTTP/1.1\r\n", False),  # no status code
        (b"garbage\r\n", False),
        (b"", False),
    ],
)
def test_probe_status_codes(
    monkeypatch: pytest.MonkeyPatch, line: bytes, expected: bool
) -> None:
    Harness(monkeypatch, [(socket.AF_INET, ("93.184.216.34", 80))], status_lines=[line])
    assert asyncio.run(probe.probe_url("http://example.com/")) is expected


def test_probe_does_not_follow_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(
        monkeypatch,
        [(socket.AF_INET, ("93.184.216.34", 80))],
        status_lines=[b"HTTP/1.1 301 Moved\r\n", b"Location: http://other/\r\n"],
    )
    assert asyncio.run(probe.probe_url("http://example.com/")) is True
    # Only one request was made and only the status line was consumed.
    assert len(harness.writer.chunks) == 1
    assert harness.reader.reads == 1


def test_probe_tries_next_candidate_after_connect_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(
        monkeypatch,
        [
            (socket.AF_INET, ("93.184.216.34", 80)),
            (socket.AF_INET, ("1.1.1.1", 80)),
        ],
        connect_fail={"93.184.216.34"},
    )
    assert asyncio.run(probe.probe_url("http://example.com/")) is True
    assert harness.connects == ["93.184.216.34", "1.1.1.1"]


def test_probe_no_candidates_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    Harness(monkeypatch, [])
    assert asyncio.run(probe.probe_url("http://example.com/")) is False


@pytest.mark.parametrize(
    "open_error",
    [
        ssl.SSLCertVerificationError("bad cert"),
        OSError("tls fail"),
    ],
)
def test_probe_connection_failures_are_false(
    monkeypatch: pytest.MonkeyPatch, open_error: BaseException
) -> None:
    Harness(
        monkeypatch,
        [(socket.AF_INET, ("93.184.216.34", 443))],
        open_error=open_error,
    )
    assert asyncio.run(probe.probe_url("https://example.com/")) is False


def test_probe_programming_errors_propagate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only ordinary failures are swallowed; genuine bugs must surface.
    Harness(
        monkeypatch,
        [(socket.AF_INET, ("93.184.216.34", 443))],
        open_error=ValueError("unexpected"),
    )
    with pytest.raises(ValueError):
        asyncio.run(probe.probe_url("https://example.com/"))


@pytest.mark.parametrize(
    "read_error",
    [
        ValueError("stream limit exceeded"),  # >64 KiB status line
        OSError("reset"),
    ],
)
def test_probe_read_failures_are_false(
    monkeypatch: pytest.MonkeyPatch, read_error: BaseException
) -> None:
    Harness(
        monkeypatch,
        [(socket.AF_INET, ("93.184.216.34", 80))],
        read_error=read_error,
    )
    assert asyncio.run(probe.probe_url("http://example.com/")) is False


def test_probe_timeout_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    # asyncio.timeout(0) cancels the first suspension deterministically;
    # no real waiting is involved.
    monkeypatch.setattr(probe, "PROBE_TIMEOUT", 0.0)

    async def never_returns(host: str, port: int) -> list[Any]:
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(probe, "_resolve", never_returns)
    result = asyncio.run(probe.probe_url("http://example.com/"))
    assert result is False


def test_probe_cancellation_closes_raw_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    # If the probe is cancelled while connecting, the raw socket must be
    # closed before the cancellation propagates.
    created: list[FakeSock] = []
    started = asyncio.Event()

    class StubSocketModule:
        AF_INET = socket.AF_INET
        AF_INET6 = socket.AF_INET6
        SOCK_STREAM = socket.SOCK_STREAM

        @staticmethod
        def socket(family: int, type_: int) -> FakeSock:
            sock = FakeSock()
            created.append(sock)
            return sock

    async def never_connects(_loop: Any, sock: Any, address: Any) -> None:
        started.set()
        await asyncio.Event().wait()

    async def fake_resolve(host: str, port: int) -> list[Any]:
        return [(socket.AF_INET, ("93.184.216.34", 80))]

    monkeypatch.setattr(probe, "socket", StubSocketModule())
    monkeypatch.setattr(probe, "_resolve", fake_resolve)
    monkeypatch.setattr(
        asyncio.selector_events.BaseSelectorEventLoop,
        "sock_connect",
        never_connects,
    )

    async def scenario() -> None:
        task = asyncio.create_task(probe.probe_url("http://example.com/"))
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))
    assert created
    assert all(sock.closed for sock in created)


def test_probe_url_without_host_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    Harness(monkeypatch, [])
    assert asyncio.run(probe.probe_url("http:///")) is False


def test_probe_target_helper() -> None:
    parts = SplitResult("https", "example.com", "/p", "q=1", "frag")
    assert probe._target(parts) == "/p?q=1"
    assert probe._target(SplitResult("https", "example.com", "", "", "")) == "/"
